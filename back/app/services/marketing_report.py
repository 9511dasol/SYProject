"""대시보드 요약 응답 조립 — 매체별 일별 KPI(DataFrame) → ReportResponse.

DB 행이든 막 읽은 CSV 든, 매체 라벨별 일별 DataFrame 으로 만든 뒤 build_report 가
합계(TOTAL)·매체별 요약·일별 표를 한 모양으로 묶는다. 대시보드(/summary)와 업로드
미리보기(/preview)가 같은 함수를 쓴다.
(엑셀 리포트를 만드는 report_builder_service·report_formats 와는 별개다.)
"""

import math

import pandas as pd

from app.models.marketing_model import derived_kpis, resolve_total_conv
from app.schemas.marketing_schema import MediaDailyRow, MediaSummary, ReportResponse, RowDiff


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


def db_rows_to_media_kpis(rows: list) -> dict[str, pd.DataFrame]:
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


def build_report(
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
