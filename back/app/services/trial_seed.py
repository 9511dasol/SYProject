"""체험 샌드박스에 까는 샘플 데이터 시드.

체험 발급(trial_service.create_trial)이 호출해, 새 체험 기업에 최근 몇 달치 마케팅 실적과
순위 감시 예시(일별 이력·그날 나갔을 알림 기록)를 결정적 공식으로 깐다. commit 은 호출부가 한다.
"""

from datetime import date, datetime, time, timedelta, timezone

from sqlalchemy.orm import Session

from app.core.clock import local_today
from app.core.periods import days_in_month, previous_month
from app.core.settings import settings
from app.models.keyword_watch_model import KeywordRankSnapshot, KeywordWatch
from app.models.marketing_model import MarketingData
from app.models.rank_alert_log_model import RankAlertLog
from app.services.rank.judgement import compute_streak, is_breached


def seed_marketing_data(db: Session, company_id: int) -> int:
    """샌드박스에 "이렇게 작동됩니다"를 보여줄 샘플 실적을 깐다.

    최근 2개월 × 매체 3종 × 일별 — 대시보드 KPI·MoM 비교·AI 코멘트·엑셀 내보내기가
    전부 그럴듯하게 동작할 최소 분량이다. 값은 결정적 공식으로 만든다(난수를 쓰면
    문제가 생겼을 때 재현할 수 없다).
    """
    media = ("네이버SA", "카카오SA", "구글SA")
    today = local_today()
    months: list[tuple[int, int]] = []
    year, month = today.year, today.month
    for _ in range(max(1, settings.TRIAL_SAMPLE_MONTHS)):
        months.append((year, month))
        year, month = previous_month(year, month)

    rows = 0
    for year, month in months:
        days = min(days_in_month(year, month), 28)
        for day in range(1, days + 1):
            for idx, campaign in enumerate(media):
                base = 800 + idx * 350 + day * 17 + month * 5
                clicks = max(10, base // 12)
                db.add(
                    MarketingData(
                        company_id=company_id,
                        report_date=date(year, month, day),
                        campaign_type=campaign,
                        impressions=base * 9,
                        clicks=clicks,
                        cost=float(clicks * (900 + idx * 150)),
                        conversions=max(1, clicks // 14),
                        conversion_revenue=float(clicks * (3200 + idx * 400)),
                        signup=float(max(1, clicks // 20)),
                        purchase=float(max(1, clicks // 25)),
                        apply=0.0,
                    )
                )
                rows += 1
    return rows


# 체험 샌드박스에 깔아 두는 순위 감시 예시 — (키워드, 목표 순위, 허용 범위, 일별 평균
# 노출 순위). 순위는 과거→최신 순이고 None 은 "그날 노출 없음"이다. 난수를 쓰지 않는
# 이유는 seed_marketing_data 와 같다 — 문제가 생겼을 때 재현할 수 있어야 한다.
#
# 네 가지 상태를 일부러 모두 담았다. 체험 손님이 처음 보는 화면에서 "이 제품이 무엇을
# 잡아 주는지"가 한눈에 보여야 하고, 그 핵심은 하락 감지다:
#   마케팅대행     — 하락 (최근 4일 연속 목표 이탈 → 하락 상태로 보인다)
#   온라인광고     — 안정 (목표 안에서 유지)
#   브랜드마케팅   — 회복 (이탈했다가 목표 안으로 돌아옴)
#   퍼포먼스마케팅 — 노출이 없던 날이 섞인 이력
_SAMPLE_RANK_WATCHES: tuple[tuple[str, float, float, list[float | None]], ...] = (
    ("마케팅대행", 3.0, 0.5,
     [2.4, 2.6, 2.5, 2.8, 2.7, 3.0, 2.9, 3.1, 3.2, 3.4, 4.1, 4.4, 4.6, 4.9]),
    ("온라인광고", 5.0, 1.0,
     [4.2, 4.0, 4.4, 4.1, 3.9, 4.3, 4.5, 4.2, 3.8, 4.0, 4.4, 4.6, 4.3, 4.1]),
    ("브랜드마케팅", 2.0, 0.5,
     [3.5, 3.4, 3.1, 2.9, 3.0, 2.8, 2.7, 2.6, 2.5, 2.4, 2.6, 2.3, 2.1, 1.9]),
    ("퍼포먼스마케팅", 10.0, 2.0,
     [9.4, 11.2, None, 10.8, 9.9, 10.4, None, 11.6, 10.2, 9.7, 10.1, 11.3, 10.6, 9.8]),
)


def _sample_snapshots(
    company_id: int, watch: KeywordWatch, ranks: list[float | None], last_day: date
) -> list[KeywordRankSnapshot]:
    """예시 순위 목록을 전일까지의 일별 스냅샷(과거→최신)으로 만든다. add 는 호출부가 한다."""
    span = len(ranks)
    snapshots: list[KeywordRankSnapshot] = []
    for idx, avg_rank in enumerate(ranks):
        # 순위가 좋을수록 노출·클릭이 많게. 두 축이 서로 어긋나 보이면 예시인 걸
        # 눈치채기 전에 "데이터가 이상하다"로 읽힌다.
        impressions = 0 if avg_rank is None else int(1800 / avg_rank) + idx * 12
        snapshots.append(
            KeywordRankSnapshot(
                company_id=company_id,
                watch_id=watch.id,
                stat_date=last_day - timedelta(days=span - 1 - idx),
                avg_rank=avg_rank,
                impressions=impressions,
                clicks=max(1, impressions // 15) if impressions else 0,
                # 체험 기업에는 광고 계정이 없다 — "api" 로 두면 하지도 않은
                # 자동 수집을 했다고 표시된다.
                source="upload",
            )
        )
    return snapshots


def _replay_alerts(
    watch: KeywordWatch, snapshots: list[KeywordRankSnapshot], recipient: str
) -> tuple[list[RankAlertLog], bool]:
    """스냅샷을 날짜순으로 되짚어 그날 나갔을 알림 기록과 마지막 alerted 상태를 돌려준다.

    watch.last_alerted_at 은 여기서 마지막 알림의 발송 시각으로 세팅한다. add 는 호출부가 한다.
    """
    # 알림 기록도 함께 깐다. 하락 표시만 있고 이력이 비어 있으면 화면이 스스로
    # 모순된다 — "연속 이탈 4회"와 "2회에 도달하면 알림이 나갑니다"가 나란히 뜬다.
    # 기록을 지어내지 않기 위해 엔진 규칙(decide_alert)을 날짜순으로 되짚어,
    # **그날 실제로 나갔을 알림만** 남긴다. 하락 한 번만 알리고 목표로 돌아오면
    # 회복을 한 번 알리는 흐름이 그대로 재현된다.
    logs: list[RankAlertLog] = []
    streak = 0
    alerted = False
    for idx, snap in enumerate(snapshots):
        streak = streak + 1 if is_breached(watch, snap.avg_rank, snap.impressions) else 0
        if streak >= watch.breaches_required and not alerted:
            alert_type, alerted = "drop", True
        elif alerted and streak == 0:
            alert_type, alerted = "recovered", False
        else:
            continue
        # 수집·평가는 전일 확정치를 들고 다음 날 아침에 돈다.
        sent_at = datetime.combine(
            snap.stat_date + timedelta(days=1), time(8, 5), tzinfo=timezone.utc
        )
        logs.append(
            RankAlertLog(
                company_id=watch.company_id,
                watch_id=watch.id,
                keyword=watch.keyword,
                device=watch.device,
                alert_type=alert_type,
                target_rank=watch.target_rank,
                curr_rank=snap.avg_rank,
                prev_rank=snapshots[idx - 1].avg_rank if idx else None,
                breach_streak=streak,
                # 체험 계정 자신이 수신자다 — 쓰지 않는 주소를 적으면 "누구한테
                # 간 메일이지?"가 된다.
                recipients=recipient,
                status="sent",
                created_at=sent_at,
            )
        )
        watch.last_alerted_at = sent_at
    return logs, alerted


def seed_rank_watches(
    db: Session, company_id: int, recipient: str
) -> tuple[int, int, int]:
    """샌드박스에 순위 감시와 그 이력·알림 기록을 깐다. (감시 수, 이력 행 수, 알림 수).

    마케팅 실적만 깔아 두면 순위 모니터링 화면이 비어 있어, 체험 손님이 제품의 핵심
    가치(하락 감지)를 보기도 전에 "지금 수집"을 눌러보게 된다 — 체험 기업에는 광고
    계정이 연결돼 있지 않으니 그 길은 안내만 돌려준다. 예시 이력을 먼저 깔아
    "이렇게 하락을 잡아 줍니다"를 보여주는 것이 순서다.
    """
    # 전일까지만 쌓는다 — 실제 수집이 전일 확정치 기준이라, 오늘 자 행이 있으면
    # 체험 화면만 운영과 다른 모습이 된다.
    last_day = local_today() - timedelta(days=1)
    now = datetime.now(timezone.utc)
    watch_count = 0
    snapshot_count = 0
    alert_count = 0

    for keyword, target_rank, tolerance, ranks in _SAMPLE_RANK_WATCHES:
        watch = KeywordWatch(
            company_id=company_id,
            keyword=keyword,
            device="all",
            target_rank=target_rank,
            tolerance=tolerance,
            status="active",
        )
        db.add(watch)
        db.flush()  # watch.id 확보 — 스냅샷이 참조한다
        watch_count += 1

        snapshots = _sample_snapshots(company_id, watch, ranks, last_day)
        db.add_all(snapshots)
        snapshot_count += len(snapshots)

        # 하락 상태를 숫자로 박지 않고 판정 로직에 물어본다. 박아 두면 목표·허용값을
        # 손볼 때 이력과 표시가 어긋나고, 그 어긋남은 화면에서만 드러난다.
        watch.breach_streak = compute_streak(watch, list(reversed(snapshots)))
        watch.last_checked_at = now

        logs, alerted = _replay_alerts(watch, snapshots, recipient)
        db.add_all(logs)
        alert_count += len(logs)

        # 되짚기가 끝난 시점의 상태가 곧 현재 상태다. 이렇게 두지 않으면 체험 손님이
        # 보고서를 한 번 올리는 순간 예시 하락이 한꺼번에 알림으로 나간다.
        watch.alerted = alerted

    return watch_count, snapshot_count, alert_count
