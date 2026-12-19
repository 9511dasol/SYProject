import logging
import math
import re
from contextlib import contextmanager
from datetime import datetime
from urllib.parse import quote

import pandas as pd
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.ai_budget import require_tenant_ai_budget
from app.core.database import SessionLocal
from app.core.errors import server_error
from app.core.feature_flags import CHANGE_FACTOR_FLAG, USUAL_RANGE_FLAG, is_feature_enabled
from app.core.security import get_current_user
from app.core.settings import settings
from app.core.tenant import VIEW_READ_ONLY_DETAIL, TenantContext, get_tenant_context, view_safe
from app.core.uploads import (
    CSV_EXTENSIONS,
    REPORT_EXTENSIONS,
    check_content_length,
    read_data_upload,
    read_data_uploads,
)
from app.models.marketing_model import derived_kpis, month_bounds, resolve_total_conv
from app.repositories import marketing_repo
from app.repositories.marketing_repo import MarketingRepository
from app.schemas.excel_report_schema import ExcelPeriodListResponse, ExcelReportBundle
from app.schemas.marketing_schema import (
    ComparePeriod,
    Decomposition,
    MediaDailyRow,
    MediaSummary,
    MetricUsualRange,
    ReportResponse,
    RowDiff,
    RowUpsertBody,
    SeasonalOut,
    TaskStatus,
    TaskStatusResponse,
    UploadTaskResponse,
)
from app.services import comment_cache, storage_service, task_store
from app.services.ai_usage import AI_TOOL_MARKETING_COMMENT, log_ai_usage
from app.services.analysis_service import AnalysisService
from app.services.comment_service import CommentService
from app.services.token_usage import TokenUsage
from app.services.excel_service import ExcelService, resolve_period
from app.services.report_formats import detect as detect_report_format
from app.services.llm import build_llm
from app.services.mail import MailSendError, build_mail_sender, mail_config_error
from app.services.marketing_service import FileEntry, MarketingService
from app.services.insight.wording import base_month_text
from app.services.usual_range_service import (
    account_data_end,
    partial_months,
    base_month_spans,
    query_daily_totals,
    query_revenue_not_collected_months,
    seasonal_adjustments,
    usual_ranges,
)

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/marketing",
    tags=["Marketing"],
    dependencies=[Depends(get_current_user)],
)

# 백그라운드 작업 상태는 app.services.task_store를 통해 DB에 저장한다 (kind로 구분).
# 예전에는 모듈 전역 dict였는데, Cloud Run에서 인스턴스가 늘거나 재시작하면
# 폴링이 404를 받거나 진행 중이던 작업이 사라졌다.
_KIND_UPLOAD = "marketing_upload"
_KIND_EXPORT = "marketing_export"
_KIND_SAVE = "marketing_save"

# 엑셀을 메일로 보내는 경로(export-db-task?deliver_by=email)를 막아둔다.
# 다시 열 때 이 값만 False 로 되돌리면 된다 — 프론트 쪽 스위치는
# DbDashboard.tsx 의 EXPORT_EMAIL_UNDER_MAINTENANCE.
# (리포트 메일 /api/report-mail 은 별개이며 영향을 받지 않는다)
EXPORT_EMAIL_UNDER_MAINTENANCE: bool = True


def _safe(v) -> float:
    if v is None:
        return 0.0
    f = float(v)
    return 0.0 if (math.isnan(f) or math.isinf(f)) else f


def _df_to_summary(label: str, df: pd.DataFrame) -> MediaSummary:
    imp = _safe(df["impressions"].sum())
    clk = _safe(df["clicks"].sum())
    cost = _safe(df["cost"].sum())
    revenue = _safe(df["revenue"].sum())
    kpis = derived_kpis(impressions=imp, clicks=clk, cost=cost, revenue=revenue)
    return MediaSummary(
        label=label,
        impressions=imp,
        clicks=clk,
        cost=cost,
        ctr=kpis.ctr,
        cpc=kpis.cpc,
        total_conv=_safe(df["total_conv"].sum()),
        signup=_safe(df["signup"].sum()),
        purchase=_safe(df["purchase"].sum()),
        revenue=revenue,
        apply=_safe(df["apply"].sum()) if "apply" in df.columns else 0.0,
        roas=kpis.roas,
    )


def _df_to_daily(df: pd.DataFrame) -> list[MediaDailyRow]:
    rows = []
    for _, r in df.iterrows():
        rows.append(MediaDailyRow(
            date=str(r["date"])[:10],
            impressions=_safe(r.get("impressions")),
            clicks=_safe(r.get("clicks")),
            cost=_safe(r.get("cost")),
            ctr=_safe(r.get("ctr")),
            cpc=_safe(r.get("cpc")),
            total_conv=_safe(r.get("total_conv")),
            conv_rate=_safe(r.get("conv_rate")),
            conv_cost=_safe(r.get("conv_cost")),
            signup=_safe(r.get("signup")),
            purchase=_safe(r.get("purchase")),
            revenue=_safe(r.get("revenue")),
            apply=_safe(r.get("apply")),
            roas=_safe(r.get("roas")),
        ))
    return rows


def _enrich_daily_df(daily: pd.DataFrame) -> pd.DataFrame:
    daily = daily.copy()
    imp = daily["impressions"].replace(0, float("nan"))
    clk = daily["clicks"].replace(0, float("nan"))
    tc = daily["total_conv"].replace(0, float("nan"))
    cst = daily["cost"].replace(0, float("nan"))
    for col in ("signup", "purchase", "apply"):
        if col not in daily.columns:
            daily[col] = 0.0
    daily["ctr"] = (daily["clicks"] / imp).fillna(0)
    daily["cpc"] = (daily["cost"] / clk).fillna(0)
    daily["conv_rate"] = (daily["total_conv"] / clk).fillna(0)
    daily["conv_cost"] = (daily["cost"] / tc).fillna(0)
    daily["roas"] = (daily["revenue"] / cst).fillna(0)
    daily["date"] = daily["date"].astype(str).str[:10]
    return daily


def _db_rows_to_media_kpis(rows: list) -> dict[str, pd.DataFrame]:
    if not rows:
        return {}

    records = [
        {
            "date": r.report_date,
            "campaign_type": r.campaign_type,
            "impressions": r.impressions or 0,
            "clicks": r.clicks or 0,
            "cost": float(r.cost or 0),
            "total_conv": resolve_total_conv(
                r.conversions,
                getattr(r, "signup", 0),
                getattr(r, "purchase", 0),
                getattr(r, "apply", 0),
            ),
            "revenue": float(r.conversion_revenue or 0),
            "signup": float(getattr(r, "signup", 0) or 0),
            "purchase": float(getattr(r, "purchase", 0) or 0),
            "apply": float(getattr(r, "apply", 0) or 0),
        }
        for r in rows
    ]
    df = pd.DataFrame(records)
    media_kpis: dict[str, pd.DataFrame] = {}
    for label, grp in df.groupby("campaign_type"):
        daily = grp.groupby("date", as_index=False)[
            ["impressions", "clicks", "cost", "total_conv", "revenue", "signup", "purchase", "apply"]
        ].sum()
        media_kpis[label] = _enrich_daily_df(daily)
    return media_kpis


def _period_label(year: int, month: int) -> str:
    return f"{year % 100}년 {month}월"


def _periods_in_df(df: pd.DataFrame) -> list[tuple[int, int]]:
    """DataFrame에 실제로 담긴 (연, 월) 목록. 한 파일에 5월·6월이 같이 오면 둘 다 나온다."""
    dt = pd.to_datetime(df["report_date"])
    return sorted({(int(y), int(m)) for y, m in zip(dt.dt.year, dt.dt.month)})


def _excel_to_df(
    content: bytes, periods: list[str] | None, filename: str = ""
) -> tuple[pd.DataFrame, list[str], dict[tuple[int, int], str]]:
    """업로드된 엑셀 → (DB 저장용 DataFrame, 읽은 기간 목록, 연월별 코멘트).

    양식은 services/report_formats 레지스트리가 파일을 보고 고른다 — 월간 템플릿
    (`summary_*` 시트)과 대행사 주간 리포트(`RAW` 시트)를 같은 길로 받는다.

    periods 를 주면 그 기간만, 없으면 파일 안의 모든 기간을 읽는다.

    코멘트는 기간별로 따로 모은다. 기간 라벨에 연도가 빠져 있는 경우가 있어서("3월")
    실제 연월은 라벨이 아니라 데이터의 날짜 값에서 가져온다.
    """
    try:
        svc = detect_report_format(content, filename)
        reports = svc.read_reports(content, periods=periods or None)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    frames: list[pd.DataFrame] = []
    comments: dict[tuple[int, int], str] = {}
    for report in reports:
        frame = svc.to_db_dataframe(report)
        if frame.empty:
            continue
        frame["report_date"] = pd.to_datetime(frame["report_date"])
        frames.append(frame)

        text = (report.get("comment") or "").strip()
        if text:
            first = frame["report_date"].min()
            comments[(int(first.year), int(first.month))] = text

    if not frames:
        raise HTTPException(status_code=422, detail="저장할 데이터가 없습니다.")

    return pd.concat(frames, ignore_index=True), [r["period"] for r in reports], comments


def _save_period_comments(comments: dict[tuple[int, int], str], company_id: int) -> int:
    """엑셀에서 읽은 기간 코멘트를 marketing_period_meta 에 반영하고 저장한 기간 수를 돌려준다.

    코멘트의 출처는 양식마다 다르다 — 월간 템플릿은 summary 시트 B32, 주간 리포트는
    review 시트의 주차 코멘트다. 어느 쪽이든 리더가 report["comment"] 로 돌려준다.

    빈 코멘트는 건너뛴다 — 파일에 코멘트가 없다고 해서 이미 저장돼 있는 코멘트를
    지울 이유는 없다. (엑셀 내보내기가 이 값을 B32 에 다시 써 넣으므로, 저장하지 않으면
    업로드 → 내보내기를 한 바퀴 돌 때마다 코멘트가 사라진다.)
    """
    filled = {key: text.strip() for key, text in comments.items() if text and text.strip()}
    if not filled:
        return 0

    db = SessionLocal()
    try:
        repo = MarketingRepository(db, company_id)
        for (year, month), text in filled.items():
            repo.upsert_period_meta(year, month, comment=text)
        db.commit()
        return len(filled)
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _empty_report(period: str) -> ReportResponse:
    empty = MediaSummary(
        label="TOTAL",
        impressions=0,
        clicks=0,
        cost=0,
        ctr=0,
        cpc=0,
        total_conv=0,
        signup=0,
        purchase=0,
        revenue=0,
        apply=0,
        roas=0,
    )
    return ReportResponse(period=period, total=empty, by_media=[], daily={})


def _compare_period(repo: MarketingRepository, year: int, month: int) -> ComparePeriod | None:
    """MoM·YoY 비교 블록 — 해당 연월 합계를 MediaSummary 모양으로. 데이터가 없으면 None.

    파생지표(CTR·CPC·ROAS)는 derived_kpis 단일 출처를 쓴다 — 전환수도
    get_period_totals 가 resolve_total_conv 를 거치므로 당월 리포트와 기준이 일치한다.
    """
    t = repo.get_period_totals(year, month)
    if t is None:
        return None
    imp, clk, cost = t["impressions"], t["clicks"], t["cost"]
    kpis = derived_kpis(impressions=imp, clicks=clk, cost=cost, revenue=t["revenue"])
    total = MediaSummary(
        label=_period_label(year, month),
        impressions=imp,
        clicks=clk,
        cost=cost,
        ctr=kpis.ctr,
        cpc=kpis.cpc,
        total_conv=t["conversions"],
        signup=t["signup"],
        purchase=t["purchase"],
        revenue=t["revenue"],
        apply=t["apply"],
        roas=kpis.roas,
    )
    return ComparePeriod(year=year, month=month, label=_period_label(year, month), total=total)


def _build_report(
    media_kpis: dict[str, pd.DataFrame],
    period: str,
    diff: dict | None = None,
    undo_id: str = "",
) -> ReportResponse:
    if not media_kpis:
        return _empty_report(period)

    by_media = [_df_to_summary(label, df) for label, df in media_kpis.items()]

    all_df = pd.concat(list(media_kpis.values()), ignore_index=True)
    total_df = all_df.groupby("date", as_index=False).sum(numeric_only=True)
    total = _df_to_summary("TOTAL", total_df)

    daily = {label: _df_to_daily(df) for label, df in media_kpis.items()}

    row_diff = {
        ct: RowDiff(added=v.get("added", []), updated=v.get("updated", []))
        for ct, v in (diff or {}).items()
    }
    return ReportResponse(period=period, total=total, by_media=by_media, daily=daily, diff=row_diff, undo_id=undo_id)


def _run_analysis(task_id: str, files: list[FileEntry], company_id: int) -> None:
    """동기 함수 → FastAPI BackgroundTasks가 스레드풀에서 실행 (_run_export_task 와 같은 이유).

    예전에는 `async def` 였다. BackgroundTasks 는 async 함수를 스레드풀이 아니라
    이벤트 루프에서 돌리기 때문에, CSV 파싱이 끝날 때까지 다른 모든 요청과
    진행률 폴링까지 멈춰 있었다.
    """
    db = SessionLocal()
    try:
        task_store.update_task(task_id, status=TaskStatus.PROCESSING.value)
        svc = MarketingService(MarketingRepository(db, company_id))
        conv_files, media_files = svc._classify(files)
        result = svc.process_and_analyze(conv_files, media_files)
        task_store.update_task(
            task_id,
            status=TaskStatus.COMPLETED.value,
            progress=100,
            result_patch={
                "processed_rows": result["processed_rows"],
                "ai_comment": result["ai_comment"],
            },
        )
    except Exception as exc:
        task_store.update_task(task_id, status=TaskStatus.FAILED.value, error=str(exc))
    finally:
        db.close()


_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_MAX_RECIPIENTS = 10


def _clean_recipients(raw: list[str] | None, fallback: str) -> list[str]:
    """쉼표로 붙여 보내든 반복 파라미터로 보내든 받아 정리한다.

    빈 목록이면 로그인한 사용자 본인에게 보낸다(기존 동작).
    """
    parts: list[str] = []
    for item in raw or []:
        parts.extend(p.strip() for p in item.split(","))

    seen: list[str] = []
    for addr in parts:
        if addr and addr not in seen:
            seen.append(addr)

    if not seen:
        if not fallback:
            raise HTTPException(status_code=400, detail="받는 사람 이메일을 지정해 주세요.")
        return [fallback]

    invalid = [a for a in seen if not _EMAIL_RE.match(a)]
    if invalid:
        raise HTTPException(
            status_code=400, detail=f"이메일 형식이 올바르지 않습니다: {', '.join(invalid)}"
        )
    if len(seen) > _MAX_RECIPIENTS:
        raise HTTPException(
            status_code=400, detail=f"받는 사람은 최대 {_MAX_RECIPIENTS}명까지 지정할 수 있습니다."
        )
    return seen


def _send_export_email(recipients: list[str], period: str, filename: str, download_url: str) -> None:
    html = f"""
    <p>{period} 마케팅 데이터 엑셀 파일이 준비되었습니다.</p>
    <p><a href="{download_url}">{filename} 다운로드</a></p>
    <p style="color:#888;font-size:12px;">이 링크는 3일 후 만료됩니다.</p>
    """
    build_mail_sender().send(
        to=recipients, subject=f"[마케팅 AI] {period} 엑셀 파일 다운로드", html=html
    )


def _store_export_bytes(task_id: str, year: int, month: int, excel_bytes: bytes) -> dict:
    """완성된 엑셀을 보관하고 result에 넣을 패치를 반환한다.

    Supabase Storage가 설정돼 있으면 그쪽에 올리고 경로만 DB에 남긴다(인스턴스가 바뀌어도
    다운로드 가능). 스토리지가 없는 로컬 개발 환경에서는 작업 행의 바이너리 컬럼에 담는다.
    """
    if settings.SUPABASE_URL:
        path = storage_service.upload_bytes(f"exports/{year:04d}/{month:02d}/{task_id}.xlsx", excel_bytes)
        return {"storage_path": path}

    task_store.set_result_blob(task_id, excel_bytes)
    return {"storage_path": None}


def _export_context(year: int, month: int, company_id: int) -> dict:
    """엑셀의 일별 실적 외 나머지 칸을 채우는 데 필요한 DB 값을 한 번에 읽는다.

    템플릿은 어느 달의 데이터도 갖고 있지 않은 빈 파일이므로, 비교 행·예산·코멘트까지
    전부 여기서 넘겨줘야 한다. 넘기지 않은 칸은 0/빈칸으로 남는다.
    """
    prev_year, prev_month = (year - 1, 12) if month == 1 else (year, month - 1)
    db = SessionLocal()
    try:
        repo = MarketingRepository(db, company_id)
        budgets, _ = repo.get_media_budgets(year, month)
        comment, _ = repo.get_comment_meta(year, month)
        return {
            "prev_totals": repo.get_period_totals(prev_year, prev_month),
            "prev_media_totals": repo.get_media_totals(prev_year, prev_month),
            "yoy_media_totals": repo.get_media_totals(year - 1, month),
            "media_budgets": budgets,
            "comment": comment or None,
        }
    finally:
        db.close()


def _build_excel(
    media_kpis: dict, period: str, year: int, month: int, company_id: int
) -> bytes:
    ctx = _export_context(year, month, company_id)
    return ExcelService().fill_template(
        media_kpis,
        period,
        year,
        month,
        ctx["prev_totals"],
        ctx["yoy_media_totals"],
        prev_media_totals=ctx["prev_media_totals"],
        media_budgets=ctx["media_budgets"],
        comment=ctx["comment"],
    )


def _run_export_task(
    task_id: str,
    rows: list,
    period: str,
    year: int,
    month: int,
    company_id: int,
    deliver_by: str = "download",
    recipients: list[str] | None = None,
) -> None:
    """동기 함수 → FastAPI BackgroundTasks가 스레드풀에서 실행.

    실패 메시지 앞에 어느 단계에서 깨졌는지를 붙인다 — 예전에는 메일 발송이 실패해도
    프론트가 'Excel 생성 실패'로만 보여줘서, 엑셀은 멀쩡히 만들어졌는데도 원인을
    엉뚱한 곳에서 찾게 됐다.
    """
    stage = "Excel 생성"
    try:
        if task_store.is_cancelled(task_id):
            task_store.update_task(task_id, status="cancelled")
            return
        task_store.update_task(task_id, status="processing", progress=15)
        media_kpis = _db_rows_to_media_kpis(rows)

        if task_store.is_cancelled(task_id):
            task_store.update_task(task_id, status="cancelled")
            return
        task_store.update_task(task_id, progress=45)
        excel_bytes = _build_excel(media_kpis, period, year, month, company_id)

        if task_store.is_cancelled(task_id):
            task_store.update_task(task_id, status="cancelled")
            return
        filename = f"마케팅분석_{period.replace(' ', '')}.xlsx"

        if deliver_by == "email" and recipients:
            task_store.update_task(task_id, progress=70)
            stage = "파일 업로드"
            path = storage_service.upload_bytes(f"exports/{year:04d}/{month:02d}/{task_id}.xlsx", excel_bytes)
            download_url = storage_service.create_signed_url(path)

            task_store.update_task(task_id, progress=85)
            stage = "메일 발송"
            _send_export_email(recipients, period, filename, download_url)
            task_store.update_task(
                task_id,
                status="done",
                progress=100,
                message=f"{', '.join(recipients)} 으로 보냈습니다.",
                result_patch={
                    "filename": filename,
                    "delivered_by": "email",
                    "storage_path": path,
                    "recipients": recipients,
                },
            )
        else:
            stage = "파일 보관"
            patch = _store_export_bytes(task_id, year, month, excel_bytes)
            task_store.update_task(
                task_id,
                status="done",
                progress=100,
                result_patch={"filename": filename, "delivered_by": "download", **patch},
            )
    except MailSendError as exc:
        # 원인별 안내 문구가 이미 담겨 있으므로 그대로 노출한다
        logger.warning("export 메일 발송 실패 (task=%s): %s", task_id, exc)
        task_store.update_task(task_id, status="error", progress=0, error=f"메일 발송 실패: {exc}")
    except Exception as exc:
        logger.exception("export 태스크 실패 (task=%s, 단계=%s)", task_id, stage)
        task_store.update_task(task_id, status="error", progress=0, error=f"{stage} 실패: {exc}")


def _delete_periods(
    periods: list[tuple[int, int]], company_id: int
) -> tuple[int, str, list[dict]]:
    """여러 (연, 월)의 기존 행을 한 트랜잭션으로 삭제. (삭제 건수, undo_id, 삭제 전 행) 반환.

    삭제는 먼저 커밋되고 저장은 뒤따르므로(커넥션 분리로 데드락을 피하려는 구조),
    저장이 실패하면 지운 데이터가 돌아올 곳이 없었다. 지우기 전 상태를 함께 돌려줘
    호출자가 되돌릴 수 있게 한다.
    """
    db_del = SessionLocal()
    try:
        repo = MarketingRepository(db_del, company_id)
        undo_id, snapshot = repo.snapshot_periods(periods)
        deleted = sum(repo.delete_rows_by_period(y, m) for y, m in periods)
        db_del.commit()
        return deleted, undo_id, snapshot
    except Exception:
        db_del.rollback()
        raise
    finally:
        db_del.close()


# 같은 기업의 "삭제 → 저장" 은 한 번에 하나씩 — 두 저장이 겹치면 한쪽의 삭제가 다른 쪽이
# 막 넣은 행을 지우거나 되돌리기 스냅샷이 어긋난다. 잠금은 저장소의 기업별 쓰기 잠금과 같은
# 것이라(같은 스레드는 재진입), CSV 업로드·행 수정처럼 저장소만 부르는 경로와도 서로 기다린다.
_company_save_lock = marketing_repo.company_write_lock


@contextmanager
def _interactive_write(company_id: int, timeout: float | None = None):
    """요청이 기다리는 쓰기(행 수정·삭제·되돌리기·엑셀 동기 저장) — 다른 저장이 오래 걸리면 409.

    끝없이 기다리면 요청마다 작업 스레드와 DB 커넥션을 붙잡아 다른 기업 요청까지 막힌다.
    잠금을 잡은 뒤 블록 안에서 나는 CompanyBusyError 도 409 다(재진입이라 실제로는 안 난다).
    """
    try:
        wait = marketing_repo.INTERACTIVE_WAIT_SECONDS if timeout is None else timeout
        with _company_save_lock(company_id).hold(wait):
            yield
    except marketing_repo.CompanyBusyError as exc:
        logger.warning("저장 잠금 대기 시간 초과 (company=%s)", exc.company_id)
        raise HTTPException(status_code=409, detail=str(exc)) from exc


def _run_save_task(
    task_id: str,
    df: pd.DataFrame,
    periods: list[tuple[int, int]],
    replace: bool,
    company_id: int,
    comments: dict[tuple[int, int], str] | None = None,
) -> None:
    """Excel DataFrame → DB UPSERT 백그라운드 작업.

    periods 는 파일에 담긴 모든 (연, 월) — 5월·6월이 한 파일에 있으면 두 기간 모두
    덮어쓰기 대상이 된다.

    delete_rows_by_period(Session) 와 save_mapped_dataframe(_upsert 내부의 engine.begin())이
    서로 다른 커넥션을 사용하므로, 삭제를 먼저 커밋해 락을 해제한 뒤 저장해야 데드락을 피할 수 있다.
    """
    try:
        task_store.update_task(task_id, status="processing", progress=10)

        # ── 1단계: replace 시 기존 행 삭제 (독립 트랜잭션으로 먼저 커밋) ──────────
        with _company_save_lock(company_id):
            deleted, delete_undo_id, pre_delete_rows = 0, "", []
            # 합칠 수 없는 같은 날짜·매체 행은 기간을 지우기 전에 거절한다
            marketing_repo.check_duplicate_keys(df)
            if replace:
                deleted, delete_undo_id, pre_delete_rows = _delete_periods(periods, company_id)

            task_store.update_task(task_id, progress=50)

            # ── 2단계: 새 데이터 저장 (_upsert 내부에서 engine.begin() 사용) ─────────
            # 1단계 삭제가 이미 커밋됐으므로, 여기서 실패하면 지운 기간을 되돌려 놓아야
            # 한 달치 데이터가 통째로 사라지지 않는다.
            try:
                saved, _, undo_id = MarketingRepository(None, company_id).save_mapped_dataframe(df)
            except marketing_repo.SaveConflictError as exc:
                # 새 데이터는 들어갔고 일부 키만 다른 쓰기의 값으로 남았다 — 지운 기간을 되돌리면
                # 그 쓰기의 행까지 지우므로 그대로 알린다. 교체 전 상태는 삭제 스냅샷으로 되돌릴 수 있다.
                if pre_delete_rows:
                    exc.undo_id = delete_undo_id
                logger.error("엑셀 저장 겹침 — 교체 전 상태는 undo_id=%s (task=%s)", exc.undo_id, task_id)
                raise
            except Exception:
                if pre_delete_rows:
                    logger.exception(
                        "엑셀 저장 실패 — 삭제했던 %d개 행을 되돌립니다 (task=%s)", len(pre_delete_rows), task_id
                    )
                    try:
                        marketing_repo.restore_rows(pre_delete_rows, company_id=company_id)
                    except Exception:
                        logger.exception(
                            "되돌리기 실패 — undo_id=%s 로 수동 복구가 필요합니다 (task=%s)",
                            delete_undo_id, task_id,
                        )
                raise

        # replace 저장에서는 1단계 삭제가 되돌림의 기준이다. save_mapped_dataframe 이
        # 만든 undo_id 는 이미 비워진 기간을 읽어 스냅샷이 비어 있어 아무것도 복원하지
        # 못한다 — 삭제 직전에 떠 둔 스냅샷을 돌려줘야 "되돌리기"가 실제로 동작한다.
        if pre_delete_rows:
            undo_id = delete_undo_id

        task_store.update_task(task_id, progress=90)

        # ── 3단계: 코멘트 — 실패해도 데이터 저장까지 실패로 만들지 않는다 ──────────
        saved_comments = 0
        if comments:
            try:
                saved_comments = _save_period_comments(comments, company_id)
            except Exception:
                logger.exception("코멘트 저장 실패 (데이터는 저장됨, task=%s)", task_id)

        scope = ", ".join(_period_label(y, m) for y, m in periods)
        if replace:
            msg = f"{scope}: 기존 {deleted}개 행을 삭제하고 {saved}개 행으로 교체했습니다."
        else:
            msg = f"{scope}: {saved}개 행을 저장했습니다."
        if saved_comments:
            msg += f" 코멘트 {saved_comments}개 기간도 함께 저장했습니다."

        task_store.update_task(
            task_id,
            status="done",
            progress=100,
            message=msg,
            result_patch={
                "saved_rows": saved,
                "deleted_rows": deleted if replace else 0,
                "saved_comments": saved_comments,
                "undo_id": undo_id,
            },
        )
    except Exception as exc:
        task_store.update_task(task_id, status="error", progress=0, error=str(exc))


@router.post("/save-excel-task")
async def start_save_excel_task(
    request: Request,
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    replace: bool = Query(False),
    period: list[str] | None = Query(
        None, description="저장할 기간 시트 (예: period=26년 5월&period=26년 6월). 생략 시 전체"
    ),
    save_comment: bool = Query(True, description="파일에 담긴 기간 코멘트도 함께 저장"),
    ctx: TenantContext = Depends(get_tenant_context),
) -> dict:
    """Excel DB 저장을 백그라운드로 시작하고 task_id 반환.

    period 를 주면 고른 달만, 없으면 파일에 담긴 모든 달을 저장한다.
    replace=true 이면 저장 대상 달들의 기존 행을 각각 지우고 교체한다.
    save_comment=true 이면 파일에 담긴 기간 코멘트도 marketing_period_meta 에 반영한다.
    """
    check_content_length(request)
    content = await read_data_upload(file, allowed_extensions=REPORT_EXTENSIONS)
    # 파싱(수 초~수 분)과 작업 행 생성(DB 커밋)은 블로킹이다 — 이벤트 루프에서 돌리면
    # 그동안 다른 고객사 요청과 /healthz 까지 전부 멈춘다.
    df, _, comments = await run_in_threadpool(
        _excel_to_df, content, period, file.filename or ""
    )
    periods = _periods_in_df(df)

    task_id = await run_in_threadpool(
        task_store.create_task, _KIND_SAVE, user_id=ctx.user.id, company_id=ctx.company_id
    )
    background_tasks.add_task(
        _run_save_task,
        task_id,
        df,
        periods,
        replace,
        ctx.company_id,
        comments if save_comment else None,
    )

    return {"task_id": task_id}


@router.get("/save-excel-task/{task_id}")
def get_save_excel_task_status(
    task_id: str, ctx: TenantContext = Depends(get_tenant_context)
) -> dict:
    task = task_store.get_task(task_id, kind=_KIND_SAVE, company_id=ctx.company_id)
    if task is None:
        raise HTTPException(status_code=404, detail="작업을 찾을 수 없습니다.")
    return {
        "status": task["status"],
        "progress": task["progress"],
        "message": task["message"] or None,
        "error": task["error"],
        **task["result"],
    }


@router.post("/export-db-task")
@view_safe
def start_export_db_task(
    year: int = Query(...),
    month: int = Query(...),
    deliver_by: str = Query("download", pattern="^(download|email)$"),
    recipient: list[str] | None = Query(
        None, description="받는 사람 이메일. 반복 지정하거나 쉼표로 묶을 수 있고, 생략 시 로그인 계정"
    ),
    background_tasks: BackgroundTasks = ...,
    ctx: TenantContext = Depends(get_tenant_context),
) -> dict:
    """DB 데이터 → Excel 변환을 백그라운드로 시작하고 task_id 반환.

    deliver_by="email"이면 완료된 파일을 메모리로 내려주는 대신 Supabase Storage에 올리고
    지정한 받는 사람(기본값: 로그인한 사용자)에게 다운로드 링크를 보낸다.
    """
    recipients: list[str] = []
    if deliver_by == "email":
        # 열람 중인 남의 기업 데이터를 메일로 내보내는 건 읽기가 아니다 — 내려받기만 연다
        if ctx.is_view:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=VIEW_READ_ONLY_DETAIL)
        if EXPORT_EMAIL_UNDER_MAINTENANCE:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="엑셀 이메일 발송 기능은 현재 서비스 준비중입니다.",
            )
        # 엑셀을 다 만든 뒤에 설정 문제로 실패하면 시간만 버린다 — 시작 전에 걸러낸다
        config_error = mail_config_error()
        if config_error:
            raise HTTPException(status_code=400, detail=config_error)
        recipients = _clean_recipients(recipient, ctx.user.email)

    db = SessionLocal()
    try:
        rows = MarketingRepository(db, ctx.company_id).get_rows_by_period(year, month)
    finally:
        db.close()

    if not rows:
        raise HTTPException(status_code=404, detail="해당 기간의 데이터가 없습니다.")

    period = _period_label(year, month)
    task_id = task_store.create_task(
        _KIND_EXPORT,
        progress=5,
        user_id=ctx.user.id,
        company_id=ctx.company_id,
        result={"delivered_by": deliver_by},
    )
    background_tasks.add_task(
        _run_export_task, task_id, rows, period, year, month, ctx.company_id,
        deliver_by, recipients,
    )

    return {
        "task_id": task_id,
        "filename": f"마케팅분석_{period.replace(' ', '')}.xlsx",
        "deliver_by": deliver_by,
        "recipients": recipients,
    }


@router.get("/export-db-task/{task_id}")
def get_export_task_status(
    task_id: str, ctx: TenantContext = Depends(get_tenant_context)
) -> dict:
    """백그라운드 export 진행률 조회"""
    task = task_store.get_task(task_id, kind=_KIND_EXPORT, company_id=ctx.company_id)
    if task is None:
        raise HTTPException(status_code=404, detail="작업을 찾을 수 없습니다.")
    return {
        "status": task["status"],
        "progress": task["progress"],
        "message": task["message"] or None,
        "error": task["error"],
        "delivered_by": task["result"].get("delivered_by"),
        "recipients": task["result"].get("recipients", []),
    }


@router.delete("/export-db-task/{task_id}")
@view_safe  # 내려받기 작업의 취소 플래그만 세운다 — 업로드·저장 작업은 아래에서 거른다
def cancel_export_task(
    task_id: str, ctx: TenantContext = Depends(get_tenant_context)
) -> dict:
    """진행 중인 export 태스크를 취소 요청.

    작업 행은 지우지 않고 취소 플래그만 세운다 — 워커가 단계마다 이 플래그를 읽어
    스스로 멈춰야 하기 때문이다. 행 자체는 TTL 정리 잡이 나중에 삭제한다.
    """
    # 이 경로로는 내려받기(export) 작업만 취소한다 — 같은 기업의 저장·업로드 작업 id 를
    # 넘겨도 멈추지 않는다(기업 열람 중에도 열어 둔 엔드포인트라 더 좁게 둔다).
    if task_store.get_task(task_id, kind=_KIND_EXPORT, company_id=ctx.company_id) is None:
        raise HTTPException(status_code=404, detail="작업을 찾을 수 없습니다.")
    if not task_store.cancel_task(task_id, company_id=ctx.company_id):
        raise HTTPException(status_code=404, detail="작업을 찾을 수 없습니다.")
    return {"message": "취소되었습니다."}


@router.get("/export-db-result/{task_id}")
def get_export_task_result(
    task_id: str, ctx: TenantContext = Depends(get_tenant_context)
) -> StreamingResponse:
    """완료된 export 파일 다운로드 (1회용 — 내려준 뒤 보관본을 제거)"""
    task = task_store.get_task(task_id, kind=_KIND_EXPORT, company_id=ctx.company_id)
    if task is None or task["status"] != "done":
        raise HTTPException(status_code=404, detail="아직 완료되지 않았거나 작업을 찾을 수 없습니다.")

    result = task["result"]
    if result.get("delivered_by") != "download":
        # 이메일 전달 건은 3일짜리 서명 URL로 이미 발송됐다. 여기서 내려주면서 파일을
        # 지워버리면 메일 안의 링크가 죽으므로 다운로드 경로로는 서비스하지 않는다.
        raise HTTPException(status_code=404, detail="다운로드용 작업이 아닙니다.")

    storage_path = result.get("storage_path")
    if storage_path:
        excel_bytes = storage_service.download_bytes(storage_path)
        if excel_bytes is not None:
            try:
                storage_service.delete_object(storage_path)
            except Exception:
                logger.exception("export 임시 파일 삭제 실패: %s", storage_path)
    else:
        excel_bytes = task_store.pop_result_blob(task_id, company_id=ctx.company_id)

    if excel_bytes is None:
        raise HTTPException(status_code=404, detail="이미 내려받았거나 파일이 만료되었습니다.")

    task_store.delete_task(task_id, company_id=ctx.company_id)
    filename = result.get("filename", "마케팅분석.xlsx")

    return StreamingResponse(
        iter([excel_bytes]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@router.get("/export-db")
def export_db_excel(
    year: int = Query(...),
    month: int = Query(...),
    ctx: TenantContext = Depends(get_tenant_context),
) -> StreamingResponse:
    """DB에 저장된 연월 데이터를 Excel 템플릿으로 내려받기"""
    db = SessionLocal()
    try:
        repo = MarketingRepository(db, ctx.company_id)
        rows = repo.get_rows_by_period(year, month)
    finally:
        db.close()

    media_kpis = _db_rows_to_media_kpis(rows)
    period = _period_label(year, month)

    if not media_kpis:
        raise HTTPException(status_code=404, detail="해당 기간의 데이터가 없습니다.")

    excel_bytes = _build_excel(media_kpis, period, year, month, ctx.company_id)
    filename = f"마케팅분석_{period.replace(' ', '')}.xlsx"
    return StreamingResponse(
        iter([excel_bytes]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )


@router.get("/periods")
def get_periods(ctx: TenantContext = Depends(get_tenant_context)) -> list[dict]:
    """저장된 연월 목록 반환"""
    db = SessionLocal()
    try:
        return MarketingRepository(db, ctx.company_id).get_available_periods()
    finally:
        db.close()


@router.get("/summary", response_model=ReportResponse)
def get_summary(
    year: int = Query(...),
    month: int = Query(...),
    ctx: TenantContext = Depends(get_tenant_context),
) -> ReportResponse:
    """특정 연월 DB 데이터를 preview 리포트와 동일한 형태로 반환"""
    db = SessionLocal()
    try:
        repo = MarketingRepository(db, ctx.company_id)
        rows = repo.get_rows_by_period(year, month)
        report = _build_report(_db_rows_to_media_kpis(rows), _period_label(year, month))
        report_dict = report.model_dump()
        report_dict['comment'], report_dict['comment_updated_at'] = repo.get_comment_meta(year, month)

        # 기간 비교 블록 — 전월(MoM)·전년동월(YoY). 해당 달 데이터가 없으면 None 그대로.
        mom_year, mom_month = (year - 1, 12) if month == 1 else (year, month - 1)
        analysis = AnalysisService(
            db, ctx.company_id, breakdown_enabled=is_feature_enabled(db, CHANGE_FACTOR_FLAG)
        )
        for key, (cy, cm) in (("compare_mom", (mom_year, mom_month)), ("compare_yoy", (year - 1, month))):
            block = _compare_period(repo, cy, cm)
            if block is not None:
                # 기여도 분해 — '평소 매출 매체' 목록(analysis.usual_revenue_media, 리포트 달까지)으로
                # 매출 미수집 달을 가린다(A9). 계산은 코멘트·메일과 같은 함수 한 곳.
                # 분석은 부가 정보라 실패해도 비교 블록·대시보드는 그대로 낸다(_isolated_analysis).
                with _isolated_analysis(db, "기여도 분해", ctx.company_id):
                    breakdown = analysis.breakdown(year, month, cy, cm)
                    if breakdown is not None:
                        block.decomposition = Decomposition.from_breakdown(breakdown)
            report_dict[key] = block

        # 평소 범위·계절 보정(기능 B) — 계정 전체만. 일별 이력 한 번 읽어 둘 다 계산한다.
        if is_feature_enabled(db, USUAL_RANGE_FLAG) and rows:
            with _isolated_analysis(db, "평소 범위·계절 보정", ctx.company_id) as failed:
                _attach_usual_range(
                    db, ctx.company_id, year, month, mom_year, mom_month, report_dict
                )
            if failed:
                report_dict["usual_range"] = []
                if report_dict["compare_mom"] is not None:
                    report_dict["compare_mom"].seasonal = []
        return ReportResponse(**report_dict)
    except HTTPException:
        raise
    except Exception as exc:
        raise server_error("리포트를 집계하지 못했습니다. 잠시 후 다시 시도해 주세요.", exc)
    finally:
        db.close()


class _AnalysisFailure:
    """_isolated_analysis 가 돌려주는 표시 — 블록 안에서 예외가 났으면 참."""

    def __init__(self) -> None:
        self.failed = False

    def __bool__(self) -> bool:
        return self.failed


@contextmanager
def _isolated_analysis(db: Session, what: str, company_id: int):
    """분석(기능 A·B)은 대시보드의 부가 정보다 — 실패해도 KPI·기간 비교는 그대로 낸다.

    예외는 로그로만 남기고 삼킨다. DB 오류였으면 세션을 되돌린다 — PostgreSQL 은 오류 난
    트랜잭션의 다음 쿼리를 모두 거부해서, 그대로 두면 뒤따르는 조회까지 실패한다(이 경로는
    읽기만 하므로 되돌려도 잃는 것이 없다).
    """
    outcome = _AnalysisFailure()
    try:
        yield outcome
    except Exception as exc:
        outcome.failed = True
        logger.exception("%s 계산 실패 — 그 부분만 빼고 응답합니다 (company=%s)", what, company_id)
        if isinstance(exc, SQLAlchemyError):
            db.rollback()


def _attach_usual_range(
    db: Session, company_id: int, year: int, month: int, mom_year: int, mom_month: int, report_dict: dict
) -> None:
    """평소 범위(usual_range)와 전월 비교의 계절 보정(compare_mom.seasonal)을 report_dict 에 채운다."""
    month_end = month_bounds(year, month)[1]
    # 계정 합계를 믿을 수 있는 마지막 날 — 늦게 올라온 매체 앞에서 자르고, 지난달이
    # "진행 중인 달"인지도 이 날로 가린다
    data_end = account_data_end(db, company_id)
    daily = query_daily_totals(db, company_id, month_end, data_end=data_end)
    # 매출 미수집 달(B10) — ROAS 판정과 매출 계절 보정이 같이 쓴다
    not_collected = query_revenue_not_collected_months(db, company_id, month_end)
    report_dict["usual_range"] = [
        MetricUsualRange.from_range(r)
        for r in usual_ranges(daily, year, month, revenue_not_collected=not_collected)
    ]
    if report_dict["compare_mom"] is not None:
        report_dict["compare_mom"].seasonal = [
            SeasonalOut.from_adjustment(metric, s)
            for metric, s in seasonal_adjustments(
                daily,
                (year, month),
                (mom_year, mom_month),
                # 매출 미수집 달은 매출 표본에서 뺀다 (B10)
                revenue_not_collected=not_collected,
                data_end=data_end,
            ).items()
        ]

    # 비교 기준 달 자체가 평소 범위 밖이었는지(A12) — "매출이 왜 변했나" 카드 첫 줄 안내.
    # 안내 한 줄이라 실패해도 평소 범위·계절 보정은 그대로 둔다(따로 격리).
    in_progress = (year, month) in partial_months(daily, data_end)
    for key, base in (("compare_mom", (mom_year, mom_month)), ("compare_yoy", (year - 1, month))):
        block = report_dict[key]
        d = block.decomposition if block is not None else None
        if d is None:
            continue
        with _isolated_analysis(db, "비교 기준 달 평소 범위", company_id):
            spans = base_month_spans(
                daily,
                d.target,
                *base,
                # 기준 달 말까지의 기록으로 판정 — 그 달 리포트의 매출 배지와 같은 판정
                revenue_not_collected=query_revenue_not_collected_months(
                    db, company_id, month_bounds(*base)[1]
                ),
            )
            if spans:
                metric = "revenue" if d.target == "revenue" else "total_conv"
                d.base_note = base_month_text(
                    metric, block.label, spans, d.change, in_progress=in_progress
                )


@router.post("/comment", dependencies=[Depends(require_tenant_ai_budget)])
async def update_comment(
    year: int = Query(...),
    month: int = Query(...),
    force: bool = Query(False, description="데이터가 그대로여도 새로 생성한다"),
    ctx: TenantContext = Depends(get_tenant_context),
) -> dict:
    """해당 연월 vs 직전월 누적 DB 데이터를 비교해 AI 코멘트를 생성하고 저장.

    LLM 호출이므로 다른 AI 도구와 똑같이 월 예산 게이트를 지나고, 쓴 토큰을
    ai_tool_usage_logs 에 남긴다. 예전에는 둘 다 없어서 이 버튼으로 쓴 토큰이
    관리자 화면의 사용량과 예산 집계에서 통째로 빠져 있었다.

    실적이 그대로인데 버튼을 다시 누르면 AI 에게 글자 하나까지 같은 질문을 하는
    셈이라, 저장된 코멘트를 그대로 돌려준다(`cached: true`). 문구가 마음에 들지
    않아 다른 답을 받고 싶을 때는 force=true 로 다시 뽑는다.

    비교 대상은 전월과 **전년 동월**이다 — 광고는 계절성이 강해 전월 비교만으로는
    판단이 왜곡된다. 달력상 그 달에 데이터가 없으면 가장 가까운 보유 월로 대신하고,
    대신한 사실은 프롬프트에 그대로 밝힌다.
    """

    def _resolve() -> tuple[str, TokenUsage | None, datetime | None, bool]:
        db = SessionLocal()
        try:
            analysis = AnalysisService(
                db, ctx.company_id, breakdown_enabled=is_feature_enabled(db, CHANGE_FACTOR_FLAG)
            )
            periods = analysis.resolve_comment_periods(year, month)
            comparison = analysis.compare(
                year,
                month,
                periods.prev_year,
                periods.prev_month,
                yoy_year=periods.yoy_year,
                yoy_month=periods.yoy_month,
            )
            service = CommentService(llm=build_llm())
            prompt_hash = comment_cache.fingerprint(service.build_prompt(comparison))
        except Exception as exc:
            raise server_error("리포트를 집계하지 못했습니다. 잠시 후 다시 시도해 주세요.", exc)
        finally:
            db.close()

        if not force:
            cached = comment_cache.lookup(
                year, month, prompt_hash, company_id=ctx.company_id
            )
            if cached is not None:
                _, updated_at = _read_comment_meta(year, month, ctx.company_id)
                return cached, None, updated_at, True

        try:
            result = service.generate_with_usage(comparison)
        except Exception as exc:
            raise server_error("코멘트를 생성하지 못했습니다. 잠시 후 다시 시도해 주세요.", exc)

        saved_at = comment_cache.save(
            year, month, prompt_hash, result.text, company_id=ctx.company_id
        )
        return result.text, result.usage, saved_at, False

    # LLM 호출은 수 초가 걸리는 블로킹 작업이라 이벤트 루프에서 돌리면 안 된다.
    comment, usage, comment_updated_at, cached = await run_in_threadpool(_resolve)

    # 재사용한 코멘트는 토큰을 쓰지 않았다 — 사용량 로그에 호출로 남기면 집계가 부풀고
    # 월 예산이 쓰지도 않은 분량만큼 줄어든다.
    if not cached:
        await run_in_threadpool(
            log_ai_usage,
            user=ctx.user,
            tool=AI_TOOL_MARKETING_COMMENT,
            label=_period_label(year, month),
            usage=usage,
            company_id=ctx.company_id,
        )

    return {"comment": comment, "comment_updated_at": comment_updated_at, "cached": cached}


def _read_comment_meta(year: int, month: int, company_id: int) -> tuple[str, datetime | None]:
    db = SessionLocal()
    try:
        return MarketingRepository(db, company_id).get_comment_meta(year, month)
    finally:
        db.close()


@router.post("/upload", response_model=UploadTaskResponse)
async def upload_files(
    request: Request,
    background_tasks: BackgroundTasks,
    files: list[UploadFile] = File(...),
    ctx: TenantContext = Depends(get_tenant_context),
) -> UploadTaskResponse:
    check_content_length(request)
    file_data: list[FileEntry] = await read_data_uploads(files, allowed_extensions=CSV_EXTENSIONS)

    task_id = await run_in_threadpool(
        task_store.create_task,
        _KIND_UPLOAD,
        status=TaskStatus.PENDING.value,
        user_id=ctx.user.id,
        company_id=ctx.company_id,
    )
    background_tasks.add_task(_run_analysis, task_id, file_data, ctx.company_id)

    return UploadTaskResponse(
        task_id=task_id,
        status=TaskStatus.PENDING,
        message=f"{len(file_data)}개 파일 수신 완료. 백그라운드 분석을 시작합니다.",
    )


@router.get("/status/{task_id}", response_model=TaskStatusResponse)
def get_task_status(
    task_id: str, ctx: TenantContext = Depends(get_tenant_context)
) -> TaskStatusResponse:
    task = task_store.get_task(task_id, kind=_KIND_UPLOAD, company_id=ctx.company_id)
    if task is None:
        raise HTTPException(status_code=404, detail="태스크를 찾을 수 없습니다.")
    return TaskStatusResponse(
        task_id=task_id,
        status=TaskStatus(task["status"]),
        processed_rows=task["result"].get("processed_rows"),
        ai_comment=task["result"].get("ai_comment"),
        error=task["error"],
    )


@router.post("/preview", response_model=ReportResponse)
async def preview_report(
    request: Request,
    files: list[UploadFile] = File(...),
    ctx: TenantContext = Depends(get_tenant_context),
) -> ReportResponse:
    """CSV → DB 저장 + KPI 계산 후 JSON 리포트 반환"""
    check_content_length(request)
    file_data: list[FileEntry] = await read_data_uploads(files, allowed_extensions=CSV_EXTENSIONS)

    def _analyze() -> dict:
        db = SessionLocal()
        try:
            svc = MarketingService(MarketingRepository(db, ctx.company_id))
            conv_files, media_files = svc._classify(file_data)
            # 미리보기도 DB 에 저장한다 — 사람이 기다리는 요청이라 다른 저장이 길면 짧게 기다리고 409
            with _interactive_write(ctx.company_id):
                return svc.process_and_analyze(conv_files, media_files)
        finally:
            db.close()

    # 파싱·집계·DB 쓰기는 전부 블로킹이라 이벤트 루프 밖에서 돌린다.
    result = await run_in_threadpool(_analyze)

    return _build_report(result["media_kpis"], result["period"], result.get("diff"), result.get("undo_id", ""))


@router.post("/undo/{undo_id}")
def undo_upload(undo_id: str, ctx: TenantContext = Depends(get_tenant_context)) -> dict:
    """CSV 업로드 되돌리기 — 이전 DB 상태로 복원 (자기 기업 스냅샷만)"""
    db = SessionLocal()
    try:
        with _interactive_write(ctx.company_id):
            ok, msg = MarketingRepository(db, ctx.company_id).restore_undo(undo_id)
            db.commit()
    except HTTPException:
        db.rollback()
        raise
    except Exception as exc:
        db.rollback()
        # 예외 문구(SQL·내부 경로)는 응답에 싣지 않는다 — 로그에만
        raise server_error("되돌리지 못했습니다. 잠시 후 다시 시도해 주세요.", exc)
    finally:
        db.close()
    if not ok:
        raise HTTPException(status_code=404, detail=msg)
    return {"message": msg}


@router.post("/excel-periods", response_model=ExcelPeriodListResponse)
async def list_excel_periods(
    request: Request,
    file: UploadFile = File(...),
) -> ExcelPeriodListResponse:
    """파일에 담긴 기간 목록만 돌려준다 — 업로드 모달의 기간 선택 화면 전용.

    /load-excel 은 기간마다 매체 시트까지 전부 파싱하느라 큰 파일에서 수 분이 걸린다.
    고르는 단계에는 기간 이름·일수·코멘트만 있으면 되므로 그 비용을 치르지 않는다.
    """
    check_content_length(request)
    content = await read_data_upload(file, allowed_extensions=REPORT_EXTENSIONS)

    def _summaries() -> list[dict]:
        svc = detect_report_format(content, file.filename or "")
        return svc.list_period_summaries(content)

    try:
        summaries = await run_in_threadpool(_summaries)
        return ExcelPeriodListResponse.model_validate({"periods": summaries})
    except Exception as exc:
        raise HTTPException(status_code=422, detail=str(exc))


@router.post("/load-excel", response_model=ExcelReportBundle)
async def load_excel(
    request: Request,
    file: UploadFile = File(...),
    period: list[str] | None = Query(
        None, description="읽을 기간 시트 (예: period=26년 5월&period=26년 6월). 생략 시 전체"
    ),
) -> dict:
    """Excel 파일(.xlsx)을 읽어 기간별 리포트 데이터 JSON 반환.

    한 파일에 5월·6월처럼 여러 달이 들어 있으면 달마다 하나씩 reports 에 담아 준다.
    period 를 주면 그 달만 읽는다 — 기간이 18개 담긴 파일에서 한 달만 열어 보려고
    나머지 17개를 파싱할 이유가 없다.

    response_model 을 붙여 파서가 돌려준 dict 모양을 여기서 검증한다. 예전에는 순수
    dict 를 그대로 흘려보내서, 파서가 키를 바꾸면 프론트에서 조용히 undefined 가 됐다.
    """
    check_content_length(request)
    content = await read_data_upload(file, allowed_extensions=REPORT_EXTENSIONS)

    def _read() -> list[dict]:
        svc = detect_report_format(content, file.filename or "")
        return svc.read_reports(content, periods=period or None)

    try:
        reports = await run_in_threadpool(_read)
    except Exception as exc:
        raise HTTPException(status_code=422, detail=str(exc))

    return {"periods": [r["period"] for r in reports], "reports": reports}


@router.post("/save-excel-data")
async def save_excel_data(
    request: Request,
    file: UploadFile = File(...),
    replace: bool = Query(False),
    period: list[str] | None = Query(
        None, description="저장할 기간 시트 (예: period=26년 5월&period=26년 6월). 생략 시 전체"
    ),
    save_comment: bool = Query(True, description="파일에 담긴 기간 코멘트도 함께 저장"),
    ctx: TenantContext = Depends(get_tenant_context),
) -> dict:
    """Excel 파일 매체 시트 데이터를 DB에 저장.

    period 를 주면 고른 달만, 없으면 파일에 담긴 모든 달을 저장한다.
    replace=true 이면 저장 대상 달들의 기존 데이터를 각각 먼저 삭제하고 교체.
    save_comment=true 이면 파일에 담긴 기간 코멘트도 marketing_period_meta 에 반영한다.
    """
    check_content_length(request)
    content = await read_data_upload(file, allowed_extensions=REPORT_EXTENSIONS)
    # 파싱·삭제·저장이 전부 블로킹이라(대용량에서 수 분) 통째로 이벤트 루프 밖에서 돌린다.
    return await run_in_threadpool(
        _save_excel_sync, content, file.filename or "", period, replace, save_comment, ctx.company_id
    )


def _save_excel_sync(
    content: bytes,
    filename: str,
    period: list[str] | None,
    replace: bool,
    save_comment: bool,
    company_id: int,
) -> dict:
    df, _, comments = _excel_to_df(content, period, filename)
    periods = _periods_in_df(df)

    # 요청이 응답을 기다리는 동기 저장 — 앞선 저장이 오래 걸리면 409 로 돌려보낸다
    with _interactive_write(company_id):
        deleted, delete_undo_id, pre_delete_rows = 0, "", []
        try:
            # 합칠 수 없는 같은 날짜·매체 행은 기간을 지우기 전에 거절한다(400)
            marketing_repo.check_duplicate_keys(df)
        except marketing_repo.DuplicateRowsError as exc:
            raise server_error("저장하지 못했습니다.", exc)
        if replace:
            try:
                deleted, delete_undo_id, pre_delete_rows = _delete_periods(
                    periods, company_id
                )
            except Exception as exc:
                raise server_error("기존 데이터를 삭제하지 못했습니다. 잠시 후 다시 시도해 주세요.", exc)

        try:
            saved, _, _undo_id = MarketingRepository(None, company_id).save_mapped_dataframe(df)
        except marketing_repo.SaveConflictError as exc:
            # 새 데이터는 들어갔고 일부 키만 다른 쓰기의 값으로 남았다 — 되돌리지 않고 알린다(409).
            # 교체 전 상태는 삭제 스냅샷으로 되돌릴 수 있다
            if pre_delete_rows:
                exc.undo_id = delete_undo_id
            logger.error("엑셀 저장 겹침 — 교체 전 상태는 undo_id=%s", exc.undo_id)
            raise server_error("일부 행을 저장하지 못했습니다.", exc)
        except Exception as exc:
            # 삭제는 이미 커밋됐다 — 되돌리지 않으면 해당 기간이 통째로 비어버린다.
            if pre_delete_rows:
                logger.exception("엑셀 저장 실패 — 삭제했던 %d개 행을 되돌립니다", len(pre_delete_rows))
                try:
                    marketing_repo.restore_rows(pre_delete_rows, company_id=company_id)
                except Exception:
                    logger.exception("되돌리기 실패 — undo_id=%s 로 수동 복구가 필요합니다", delete_undo_id)
            raise server_error("저장하지 못했습니다. 잠시 후 다시 시도해 주세요.", exc)

    # 코멘트 저장이 실패해도 이미 들어간 데이터를 되돌리지는 않는다 — 부가 정보라서
    # 여기서 500을 던지면 "저장이 안 됐다"로 읽히고 사용자가 같은 파일을 다시 올린다.
    saved_comments = 0
    if save_comment:
        try:
            saved_comments = _save_period_comments(comments, company_id)
        except Exception:
            logger.exception("코멘트 저장 실패 (데이터는 저장됨)")

    scope = ", ".join(_period_label(y, m) for y, m in periods)
    if replace:
        msg = f"{scope}: 기존 {deleted}개 행을 삭제하고 {saved}개 행으로 교체했습니다."
    else:
        msg = f"{scope}: {saved}개 행을 저장했습니다."
    if saved_comments:
        msg += f" 코멘트 {saved_comments}개 기간도 함께 저장했습니다."
    return {
        "saved_rows": saved,
        "deleted_rows": deleted if replace else 0,
        "saved_comments": saved_comments,
        "periods": [_period_label(y, m) for y, m in periods],
        "message": msg,
    }


@router.post("/rows")
def upsert_row(
    body: RowUpsertBody, ctx: TenantContext = Depends(get_tenant_context)
) -> dict:
    """단일 행 (report_date, campaign_type) UPSERT"""
    df = pd.DataFrame([{
        "report_date": body.report_date,
        "campaign_type": body.campaign_type,
        "impressions": body.impressions,
        "clicks": body.clicks,
        "cost": body.cost,
        "conversions": body.conversions,
        "conversion_revenue": body.conversion_revenue,
        "signup": body.signup,
        "purchase": body.purchase,
        "apply": body.apply,
    }])
    try:
        with _interactive_write(ctx.company_id):
            saved, _, _ = MarketingRepository(None, ctx.company_id).save_mapped_dataframe(df)
        return {"saved": saved, "message": "저장되었습니다."}
    except HTTPException:
        raise
    except Exception as exc:
        raise server_error("저장하지 못했습니다. 잠시 후 다시 시도해 주세요.", exc)


@router.delete("/rows")
def delete_row(
    report_date: str = Query(...),
    campaign_type: str = Query(...),
    ctx: TenantContext = Depends(get_tenant_context),
) -> dict:
    """단일 행 삭제 — (report_date, campaign_type) 기준, 자기 기업 행만"""
    from sqlalchemy import text as _text
    from app.core.database import engine as _engine
    try:
        with _interactive_write(ctx.company_id), _engine.begin() as conn:
            result = conn.execute(
                _text(
                    "DELETE FROM marketing_data "
                    "WHERE report_date = :d AND campaign_type = :c AND company_id = :cid"
                ),
                {"d": report_date, "c": campaign_type, "cid": ctx.company_id},
            )
        deleted = result.rowcount
        if deleted == 0:
            raise HTTPException(status_code=404, detail="삭제할 행을 찾을 수 없습니다.")
        return {"deleted": deleted, "message": "삭제되었습니다."}
    except HTTPException:
        raise
    except Exception as exc:
        raise server_error("삭제하지 못했습니다. 잠시 후 다시 시도해 주세요.", exc)


@router.post("/export")
async def export_excel(
    request: Request,
    files: list[UploadFile] = File(...),
    ctx: TenantContext = Depends(get_tenant_context),
) -> StreamingResponse:
    """CSV → Excel 템플릿 채운 뒤 다운로드"""
    check_content_length(request)
    file_data: list[FileEntry] = await read_data_uploads(files, allowed_extensions=CSV_EXTENSIONS)

    def _build() -> tuple[bytes, str]:
        db = SessionLocal()
        try:
            svc = MarketingService(MarketingRepository(db, ctx.company_id))
            conv_files, media_files = svc._classify(file_data)
            media_kpis, period = svc.process_for_export(conv_files, media_files)
        finally:
            db.close()

        # 일별 실적은 방금 올린 CSV에서 오지만, 비교 행·예산·코멘트는 DB에만 있다.
        # 기간은 라벨("26년 7월")에서 읽는다.
        year, month = resolve_period(period, None, None)
        return _build_excel(media_kpis, period, year, month, ctx.company_id), period

    # CSV 파싱부터 openpyxl 템플릿 채우기까지 전부 블로킹이라 이벤트 루프 밖에서 돌린다.
    excel_bytes, period = await run_in_threadpool(_build)

    filename = f"마케팅분석_{period.replace(' ', '')}.xlsx"
    return StreamingResponse(
        iter([excel_bytes]),
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"},
    )
