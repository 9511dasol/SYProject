"""요인의 변화 시작일(A13)과 고객사 확인 질문(A14) — 이 계산의 약속을 고정한다.

- 일별 값에 심은 계단 변화의 시작일을 ±1일 안에 찾는다(잡음이 있어도).
- 계단이 없거나(서서히·들쭉날쭉) 분해와 방향이 반대면 날짜를 내지 않는다.
- 노출이 적은 날 하루가 수준을 흔들지 않는다(합계의 비율).
- /summary 응답·코멘트 프롬프트·메일에 같은 문구로 실린다. 전년 동월 비교에는 없다.
기획: docs/분석알고리즘-개발기획-누적.md (3) 2·3, (4) 3
"""

import random
from datetime import date, timedelta

import pytest

from app.services.analysis_service import (
    ChangeBreakdown,
    MediaKPI,
    attach_change_starts,
    build_breakdown,
    change_start_window,
)
from app.services.insight.change_start import (
    ChangeStart,
    DailyMetrics,
    find_change_start,
)
from app.services.insight.decomposition import Factor
from app.services.insight.wording import (
    change_history_hint,
    change_start_text,
    confirm_question,
)

START = date(2026, 9, 1)


def _ctr_days(
    ctr_before: float,
    ctr_after: float,
    step_day: int,
    n: int = 61,
    noise: float = 0.0,
    seed: int = 1,
) -> list[DailyMetrics]:
    rng = random.Random(seed)
    out = []
    for i in range(n):
        imp = 20_000 * (1 + rng.uniform(-0.2, 0.2))
        ctr = (ctr_before if i < step_day else ctr_after) * (
            1 + rng.uniform(-noise, noise)
        )
        out.append(
            DailyMetrics(
                day=START + timedelta(days=i), cost=200_000, imp=imp, clk=imp * ctr
            )
        )
    return out


# ── 계단 찾기 ────────────────────────────────────────────────────────────────


def test_finds_planted_ctr_drop_start_within_one_day():
    """구글DA 실사례 모양 — 9월 28일 하루 사이 4.5% → 0.8%."""
    days = _ctr_days(0.045, 0.008, step_day=27, noise=0.15)
    found = find_change_start(days, Factor.CTR, direction=-1)

    assert found is not None
    assert abs((found.day - date(2026, 9, 28)).days) <= 1
    assert found.before == pytest.approx(0.045, rel=0.1)
    assert found.after == pytest.approx(0.008, rel=0.1)


@pytest.mark.parametrize("step_day", [5, 20, 33, 55])
@pytest.mark.parametrize("seed", [1, 2, 3])
def test_planted_steps_are_found_within_one_day_across_positions(step_day, seed):
    days = _ctr_days(0.02, 0.012, step_day=step_day, noise=0.15, seed=seed)
    found = find_change_start(days, Factor.CTR, direction=-1)

    assert found is not None
    assert abs((found.day - days[step_day].day).days) <= 1


def test_no_date_when_change_is_gradual():
    """서서히 식은 변화는 '이날부터'라고 말할 수 없다."""
    days = [
        DailyMetrics(
            day=START + timedelta(days=i),
            cost=1,
            imp=10_000,
            clk=10_000 * (0.03 - 0.0004 * i),
        )
        for i in range(61)
    ]
    assert find_change_start(days, Factor.CTR, direction=-1) is None


def test_no_date_when_series_is_only_noise():
    days = _ctr_days(0.02, 0.02, step_day=30, noise=0.3)
    assert find_change_start(days, Factor.CTR, direction=-1) is None


def test_no_date_when_step_goes_against_the_contribution():
    """분해는 '클릭률이 끌어내렸다'인데 계단은 올라갔다 → 다른 변화를 짚지 않는다."""
    days = _ctr_days(0.01, 0.03, step_day=30)
    assert find_change_start(days, Factor.CTR, direction=-1) is None
    assert find_change_start(days, Factor.CTR, direction=+1) is not None


def test_low_volume_day_does_not_move_the_level():
    """노출 10회짜리 날의 CTR 100%가 수준을 끌어올리지 않는다 — 합계의 비율."""
    days = _ctr_days(0.03, 0.01, step_day=30)
    days[45] = DailyMetrics(day=days[45].day, cost=1, imp=10, clk=10)
    found = find_change_start(days, Factor.CTR, direction=-1)

    assert found is not None
    assert found.after == pytest.approx(0.01, rel=0.05)


def test_budget_step_uses_daily_cost():
    days = [
        DailyMetrics(
            day=START + timedelta(days=i), cost=1_100_000 if i < 40 else 1_800_000
        )
        for i in range(61)
    ]
    found = find_change_start(days, Factor.BUDGET, direction=+1)

    assert found.day == START + timedelta(days=40)
    assert (found.before, found.after) == (1_100_000, 1_800_000)


def test_too_few_days_or_undetectable_factor_gives_none():
    assert find_change_start(_ctr_days(0.03, 0.01, 2, n=5), Factor.CTR, -1) is None
    assert find_change_start(_ctr_days(0.03, 0.01, 30), Factor.NEW_MEDIA, -1) is None
    assert find_change_start(_ctr_days(0.03, 0.01, 30), Factor.CTR, 0) is None


# ── 문구 (A13·A14) ───────────────────────────────────────────────────────────


def test_change_start_text_and_question():
    st = ChangeStart(day=date(2026, 9, 28), before=0.0446, after=0.0079)

    assert change_start_text(Factor.CTR, st) == "9월 28일부터 약 4.5% → 0.79%"
    assert (
        confirm_question("구글DA", Factor.CTR, st)
        == "9월 28일 전후로 구글DA 캠페인의 소재·타겟·노출 위치를 바꾸셨나요?"
    )


def test_inverse_factors_read_as_unit_costs():
    """노출 단가는 '1원당 노출'이 아니라 CPM, 광고비당 전환은 CPA 로 읽힌다."""
    st = ChangeStart(day=date(2026, 10, 3), before=0.4, after=0.25)  # 노출/원
    assert change_start_text(Factor.IMP_PER_COST, st) == (
        "10월 3일부터 노출 1천 회당 비용 약 2,500원 → 4,000원"
    )
    budget = ChangeStart(day=date(2026, 11, 11), before=1_650_000, after=2_300_000)
    assert (
        change_start_text(Factor.BUDGET, budget)
        == "11월 11일부터 일 광고비 약 165.0만 원 → 230.0만 원"
    )


@pytest.mark.parametrize(
    "media, hint",
    [
        ("구글DA", "Google Ads › 캠페인 › 변경 내역"),
        ("카카오DA", "카카오모먼트 › 설정 › 변경 이력"),
        ("네이버SA", "네이버 광고 관리 화면의 변경 이력"),
        ("당근DA", "매체 관리 화면의 변경 내역"),
    ],
)
def test_change_history_hint(media, hint):
    assert change_history_hint(media) == hint


# ── 분해와 연결 ───────────────────────────────────────────────────────────────


def _monthly(days: list[DailyMetrics], month: int) -> MediaKPI:
    sel = [d for d in days if d.day.month == month]
    return MediaKPI(
        "구글DA",
        impressions=int(sum(d.imp for d in sel)),
        clicks=int(sum(d.clk for d in sel)),
        cost=sum(d.cost for d in sel),
        conversions=sum(d.clk for d in sel) * 0.05,
        revenue=sum(d.clk for d in sel) * 0.05 * 100_000,
    )


def test_attach_marks_only_top_factors_with_a_clear_step():
    days = _ctr_days(0.045, 0.008, step_day=27, noise=0.1)
    b = build_breakdown(
        {"구글DA": _monthly(days, 9)},
        {"구글DA": _monthly(days, 10)},
        frozenset({"구글DA"}),
    )
    attached = attach_change_starts(b, {"구글DA": days})

    assert isinstance(attached, ChangeBreakdown)
    assert set(attached.change_starts) == {("구글DA", Factor.CTR)}
    assert attached.decomposition == b.decomposition


@pytest.mark.parametrize(
    "curr, base, expected",
    [
        ((2026, 10), (2026, 9), (date(2026, 9, 1), date(2026, 11, 1))),
        ((2026, 1), (2025, 12), (date(2025, 12, 1), date(2026, 2, 1))),
        ((2026, 10), (2026, 8), (date(2026, 8, 1), date(2026, 11, 1))),  # 전월 대신 8월
        ((2026, 10), (2025, 10), None),  # 전년 동월
        ((2026, 10), (2026, 10), None),
    ],
)
def test_change_start_window(curr, base, expected):
    assert change_start_window(*curr, *base) == expected
