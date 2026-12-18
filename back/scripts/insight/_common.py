"""분석 알고리즘 실측 스크립트 공용 — 읽기 전용 DB 접속, 데이터 적재, 계산 원형.

여기 계산 함수는 **기획 검증용 원형(prototype)** 이다. 제품 구현은
app/services/insight/ 에 순수 함수로 새로 만들고 테스트로 고정한다
(docs/분석알고리즘-개발할일.md A1·B1). 근거·결과는 docs/분석알고리즘-개발기획-누적.md.

app 패키지를 import 하지 않는다 — 설정 전체(비밀값 포함)가 없어도 DATABASE_URL 하나만
있으면 돌게 하기 위해서다.
"""

from __future__ import annotations

import math
import statistics as st
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import pandas as pd
from dotenv import dotenv_values
from sqlalchemy import create_engine, text
from sqlalchemy.engine import Connection

BACK_DIR = Path(__file__).resolve().parents[2]
# 개발 접속값. PC 마다 이름이 달라 있는 쪽을 쓴다(back/.env 또는 back/env).
DEV_ENV_CANDIDATES = (BACK_DIR / ".env", BACK_DIR / "env")
DEV_ENV = next((p for p in DEV_ENV_CANDIDATES if p.exists()), DEV_ENV_CANDIDATES[0])
# 운영 접속값 원본. 없으면 개발 env 의 PROD_DATABASE_URL 을 쓴다 → 그것도 없으면 --env-file.
PROD_ENV = BACK_DIR / ".env.bak-20261130-prod"

# 개발 DB 는 운영 값을 일괄 0.67배로 줄인 사본이다 — 2026-12-19 전 기간 대조(T0-8):
# marketing_data 7,867행 전부·모든 지표가 round(운영 × 0.67), 월별 매체 예산
# (marketing_period_meta.media_budgets)도 0.67배. 행·날짜·매체 구성은 운영과 같다.
# 비율·z 점수·분해 비중은 같지만 원 단위 금액은 다르다 — 금액은 amount_scale 로 운영 기준으로
# 돌려 출력한다. 건수 기준(클릭 30·전환 10 미만 = 표본 적음)은 축소된 건수로 판정돼서
# 작은 매체가 개발 DB 에서만 "표본 적음"이 될 수 있다(2024 기타DA 2건).
# 배율이 바뀌면 prod_compare.py 가 경고한다.
DEV_SCALE = 0.67

METRICS = ("cost", "imp", "clk", "conv", "rev")
EMPTY = dict.fromkeys(METRICS, 0.0)


# ── DB ───────────────────────────────────────────────────────────────────────


def add_db_args(parser) -> None:
    parser.add_argument(
        "--db", choices=("dev", "prod"), default="dev", help="접속할 DB (기본: dev = back/.env)"
    )
    parser.add_argument("--env-file", type=Path, help="DATABASE_URL 을 읽을 env 파일 직접 지정")
    parser.add_argument("--company", type=int, default=1, help="기업 id (기본: 1)")


def db_source(args) -> tuple[Path, str]:
    """(env 파일, 읽을 키). --env-file 이 있으면 그 파일의 DATABASE_URL."""
    if args.env_file:
        return args.env_file, "DATABASE_URL"
    if args.db == "dev":
        return DEV_ENV, "DATABASE_URL"
    return prod_source()


def prod_source() -> tuple[Path, str]:
    if PROD_ENV.exists():
        return PROD_ENV, "DATABASE_URL"
    return DEV_ENV, "PROD_DATABASE_URL"


def amount_scale(args) -> float:
    """금액에 곱하면 운영 기준이 되는 배수 — 개발 DB 면 1 / DEV_SCALE, 운영·직접 지정이면 1."""
    return 1 / DEV_SCALE if args.db == "dev" and args.env_file is None else 1.0


@contextmanager
def readonly_conn(env_file: Path, key: str = "DATABASE_URL") -> Iterator[Connection]:
    """읽기 전용 트랜잭션 하나를 열어 준다. 빠져나갈 때 롤백한다.

    Supabase 풀러는 접속 옵션(default_transaction_read_only)을 버린다. 그래서
    트랜잭션 첫 문장으로 읽기 전용을 걸고, 실제로 걸렸는지 확인한 뒤에만 조회한다.
    """
    if not env_file.exists():
        sys.exit(f"env 파일이 없습니다: {env_file} (--env-file 로 지정)")
    url = dotenv_values(env_file).get(key)
    if not url:
        sys.exit(f"{env_file} 에 {key} 가 없습니다. (--env-file 로 지정)")
    is_sqlite = url.startswith("sqlite")
    engine = create_engine(
        url, echo=False, connect_args={} if is_sqlite else {"connect_timeout": 15}
    )
    try:
        with engine.connect() as conn:
            if not is_sqlite:
                conn.execute(text("set transaction read only"))
                if conn.execute(text("show transaction_read_only")).scalar() != "on":
                    sys.exit("읽기 전용 트랜잭션을 걸지 못해 중단합니다.")
            try:
                yield conn
            finally:
                conn.rollback()
    finally:
        engine.dispose()


_DAILY_SQL = text(
    """
    select report_date, campaign_type, impressions, clicks, cost, conversions,
           conversion_revenue, signup, purchase, apply
    from marketing_data
    where company_id = :cid
    """
)


def load_daily(conn: Connection, company_id: int) -> pd.DataFrame:
    """매체·날짜별 일 단위 실적. 전환수는 app 의 resolve_total_conv 와 같은 규칙."""
    df = pd.read_sql(_DAILY_SQL, conn, params={"cid": company_id})
    df["report_date"] = pd.to_datetime(df["report_date"])
    num = ["impressions", "clicks", "cost", "conversions", "conversion_revenue",
           "signup", "purchase", "apply"]
    df[num] = df[num].fillna(0).astype(float)
    breakdown = df["signup"] + df["purchase"] + df["apply"]
    df["conv"] = breakdown.where(breakdown != 0, df["conversions"])
    return df.rename(columns={"impressions": "imp", "clicks": "clk", "conversion_revenue": "rev"})


def monthly(df: pd.DataFrame, ym: str) -> dict[str, dict[str, float]]:
    """'YYYY-MM' 한 달의 매체별 합계 — {매체: {cost, imp, clk, conv, rev}}."""
    sub = df[df["report_date"].dt.strftime("%Y-%m") == ym]
    agg = sub.groupby("campaign_type")[list(METRICS)].sum()
    return {name: {k: float(v) for k, v in row.items()} for name, row in agg.iterrows()}


# ── A. 기여도 분해 ────────────────────────────────────────────────────────────


def _logmean(a: float, b: float) -> float:
    return a if a == b else (a - b) / (math.log(a) - math.log(b))


def decompose_media(
    p: dict[str, float], c: dict[str, float], usually_has_revenue: bool = True
) -> dict[str, float]:
    """매체 하나의 매출 증감을 요인별로 나눈다(LMDI). 합 = c.rev − p.rev.

    사슬이 끊긴 자리는 이웃 요인과 합쳐 굵게 보고, 없는 값은 만들지 않는다.
    usually_has_revenue: 이 매체가 평소 매출이 잡히는 매체인지(revenue_media 참고).
    """
    r0, r1 = p["rev"], c["rev"]
    if r0 <= 0 or r1 <= 0:
        if not usually_has_revenue:
            # 가입·신청만 잡히는 매체(카카오DA 등) — 매출이 원래 없다
            return {"매출 없는 매체": r1 - r0}
        # 평소 매출이 잡히는 매체가 한 달 매출 0인데 전환이 있으면 '0원'이 아니라
        # 매출을 안 모은 기간일 가능성이 크다(2024-01~08 실사례).
        if (r0 <= 0 < p["conv"]) or (r1 <= 0 < c["conv"]):
            return {"매출 미수집": r1 - r0}
        if r0 <= 0 < r1:
            return {"신규": r1 - r0}
        if r1 <= 0 < r0:
            return {"중단": r1 - r0}
        return {"매출 없음": 0.0}
    if p["cost"] <= 0 or c["cost"] <= 0:
        return {"분해 불가": r1 - r0}

    if min(p["imp"], c["imp"], p["clk"], c["clk"]) <= 0:
        pairs = {"광고비": (p["cost"], c["cost"]), "ROAS": (r0 / p["cost"], r1 / c["cost"])}
    else:
        pairs = {
            "광고비": (p["cost"], c["cost"]),
            "노출 단가": (p["imp"] / p["cost"], c["imp"] / c["cost"]),
            "클릭률": (p["clk"] / p["imp"], c["clk"] / c["imp"]),
        }
        if min(p["conv"], c["conv"]) <= 0:
            pairs["클릭당 매출"] = (r0 / p["clk"], r1 / c["clk"])
        else:
            pairs["전환율"] = (p["conv"] / p["clk"], c["conv"] / c["clk"])
            pairs["객단가"] = (r0 / p["conv"], r1 / c["conv"])
    w = _logmean(r1, r0)
    return {name: w * math.log(b / a) for name, (a, b) in pairs.items()}


INFLOW = {"광고비", "노출 단가", "클릭률"}  # 곱하면 클릭수
CLICK_VALUE = {"전환율", "객단가", "클릭당 매출"}  # 곱하면 클릭당 매출


def is_small(p: dict[str, float], c: dict[str, float]) -> bool:
    return min(p["clk"], c["clk"]) < 30 or min(p["conv"], c["conv"]) < 10


def revenue_media(df: pd.DataFrame, min_share: float = 0.5) -> set[str]:
    """평소 매출이 잡히는 매체 — 데이터가 있는 달 중 min_share 이상에서 매출 > 0."""
    month = df["report_date"].dt.strftime("%Y-%m")
    mon = df.assign(ym=month).groupby(["campaign_type", "ym"])["rev"].sum()
    share = (mon > 0).groupby(level=0).mean()
    return set(share[share >= min_share].index)


def decompose(
    prev: dict[str, dict[str, float]],
    curr: dict[str, dict[str, float]],
    with_revenue: set[str] | None = None,
) -> list[tuple[str, str, float, bool]]:
    """(매체, 요인, 기여액, 표본 적음) 목록. 기여액 합 = 전체 매출 증감.

    with_revenue 를 주면 그 밖의 매체는 '매출 없는 매체'로 본다(None 이면 전부 매출 매체).
    """
    cells = []
    for name in sorted(set(prev) | set(curr)):
        p, c = prev.get(name, EMPTY), curr.get(name, EMPTY)
        small = is_small(p, c)
        usual = with_revenue is None or name in with_revenue
        cells += [(name, k, v, small) for k, v in decompose_media(p, c, usual).items()]
    return cells


def roas_split(
    prev: dict[str, dict[str, float]], curr: dict[str, dict[str, float]]
) -> tuple[float, float, float, float]:
    """(전월 ROAS, 당월 ROAS, 배분 효과, 효율 효과) — 비율값. 배분 + 효율 = 증감."""
    c0 = sum(m["cost"] for m in prev.values())
    c1 = sum(m["cost"] for m in curr.values())
    t0 = sum(m["rev"] for m in prev.values()) / c0
    t1 = sum(m["rev"] for m in curr.values()) / c1
    tbar = (t0 + t1) / 2
    mix = rate = 0.0
    for name in set(prev) | set(curr):
        p, c = prev.get(name), curr.get(name)
        s0 = p["cost"] / c0 if p else 0.0
        s1 = c["cost"] / c1 if c else 0.0
        q0 = p["rev"] / p["cost"] if p and p["cost"] else None
        q1 = c["rev"] / c["cost"] if c and c["cost"] else None
        # 한쪽에만 있는 매체: 없는 쪽 효율을 있는 쪽 값으로 둔다 → 효율 효과 0
        q0 = q1 if q0 is None else q0
        q1 = q0 if q1 is None else q1
        if q0 is None or q1 is None:
            continue
        mix += (s1 - s0) * ((q0 + q1) / 2 - tbar)
        rate += (s0 + s1) / 2 * (q1 - q0)
    return t0, t1, mix, rate


# ── B. 이상 탐지 ──────────────────────────────────────────────────────────────

WINDOW_DAYS = 56
# 흩어짐(MAD) 하한 — 기준값의 이 비율. 일 예산 한도에 붙어 광고비가 거의 일정한 매체는
# MAD 가 0에 가까워 z 가 수십억으로 튄다(2026-12-15 네이버BS 광고비 실사례).
MAD_FLOOR_RATIO = 0.02


def robust_z(history: list[tuple[int, float]], value: float, weekday: int) -> float | None:
    """history: 최근 56일의 (요일, 값). 요일 지수로 나눈 뒤 중앙값·MAD 로 점수를 낸다."""
    if sum(1 for _, v in history if v > 0) < WINDOW_DAYS // 2:
        return None  # 기록 부족
    overall = st.median(v for _, v in history)
    if overall <= 0:
        return None
    index = {}
    for w in range(7):
        day_median = st.median(v for ww, v in history if ww == w) / overall
        index[w] = day_median if day_median > 0 else 1.0
    adjusted = [v / index[w] for w, v in history]
    med = st.median(adjusted)
    mad = max(st.median(abs(x - med) for x in adjusted), MAD_FLOOR_RATIO * abs(med))
    if mad <= 0:
        return None
    return 0.6745 * (value / index[weekday] - med) / mad


def zscores(series: pd.Series) -> pd.Series:
    """날짜 인덱스 일별 값 → 날짜별 z (앞 56일과 기록 부족 날은 빠진다).

    ⚠️ 하루 값을 직전 56일과 비교하므로, 수준이 내려앉으면 내려앉은 값이 곧바로
    기준선에 섞여 점수가 스스로 약해진다(synthetic_check 참고). 지속 이탈 판정에는
    zscores_weekly 를 쓴다.
    """
    s = series.sort_index()
    values, dates = s.to_numpy(), s.index
    out = {}
    for i in range(WINDOW_DAYS, len(values)):
        history = list(zip(dates[i - WINDOW_DAYS:i].dayofweek, values[i - WINDOW_DAYS:i]))
        z = robust_z(history, float(values[i]), int(dates[i].dayofweek))
        if z is not None:
            out[dates[i]] = z
    return pd.Series(out, dtype=float)


def zscores_weekly(series: pd.Series, smooth_days: int = 7) -> pd.Series:
    """최근 smooth_days 일 평균(요일 보정)을 그 직전 56일의 같은 길이 평균 분포와 비교한다.

    - 최근 창과 기준선 창을 겹치지 않게 둔다 → 내려앉은 값이 기준선을 끌고 가지 않는다.
    - 7일 평균이라 하루 잡음이 줄고, 요일 효과도 한 바퀴씩 상쇄된다.
    z 가 붙는 날짜는 최근 창의 마지막 날이다.
    """
    s = series.sort_index()
    values, dates = s.to_numpy(dtype=float), s.index
    weekdays = dates.dayofweek
    out = {}
    for i in range(WINDOW_DAYS + smooth_days - 1, len(values)):
        lo, hi = i - smooth_days + 1 - WINDOW_DAYS, i - smooth_days + 1
        hist = list(zip(weekdays[lo:hi], values[lo:hi]))
        if sum(1 for _, v in hist if v > 0) < WINDOW_DAYS // 2:
            continue
        overall = st.median(v for _, v in hist)
        if overall <= 0:
            continue
        index = {}
        for w in range(7):
            day_median = st.median(v for ww, v in hist if ww == w) / overall
            index[w] = day_median if day_median > 0 else 1.0
        adjusted = [v / index[w] for w, v in hist]
        means = [
            sum(adjusted[j:j + smooth_days]) / smooth_days
            for j in range(len(adjusted) - smooth_days + 1)
        ]
        med = st.median(means)
        mad = max(st.median(abs(x - med) for x in means), MAD_FLOOR_RATIO * abs(med))
        if mad <= 0:
            continue
        recent = [values[j] / index[weekdays[j]] for j in range(hi, i + 1)]
        out[dates[i]] = 0.6745 * (sum(recent) / smooth_days - med) / mad
    return pd.Series(out, dtype=float)


def detect_events(
    z: pd.Series,
    sustain_z: float = 3.0,
    sustain_days: int = 5,
    spike_z: float | None = None,
    gap_days: int = 7,
) -> list[dict]:
    """판정을 '사건'으로 묶는다. 기본값이 2026-12-15 확정 규칙(|z|≥3 5일 연속).

    사건의 start 는 연속이 시작된 첫날 — 화면의 "언제부터"에 해당한다.
    spike_z 를 주면 하루 급변도 판정에 넣는다(원안 비교용).
    """
    flagged: list[tuple[pd.Timestamp, pd.Timestamp]] = []
    run_dir, run_len, run_start = 0, 0, None
    for day, val in z.items():
        direction = 1 if val >= sustain_z else -1 if val <= -sustain_z else 0
        if direction and direction == run_dir:
            run_len += 1
        else:
            run_dir, run_len, run_start = direction, (1 if direction else 0), day
        if run_len >= sustain_days:
            flagged.append((run_start, day))
        elif spike_z is not None and abs(val) >= spike_z:
            flagged.append((day, day))

    events: list[dict] = []
    for start, day in flagged:
        if events and (start - events[-1]["end"]).days <= gap_days:
            events[-1]["end"] = max(events[-1]["end"], day)
            events[-1]["start"] = min(events[-1]["start"], start)
        else:
            events.append({"start": start, "end": day})
    for e in events:
        e["mean_z"] = round(float(z[e["start"]:e["end"]].mean()), 1)
    return events


def auto_tolerance(ranks: list[float], k: float = 2.0, lo: float = 0.3, hi: float = 2.0) -> float:
    """순위 알림 허용 오차 자동값 — 평소 변동폭(MAD 기반), 하한·상한 적용."""
    med = st.median(ranks)
    return min(hi, max(lo, k * 1.4826 * st.median(abs(r - med) for r in ranks)))


def won(v: float) -> str:
    return f"{v:+,.0f}"
