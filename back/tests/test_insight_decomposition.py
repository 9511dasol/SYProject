"""성과 변동 기여도 분해(기능 A) — 이 계산의 약속을 고정한다.

- 칸을 모두 더하면 실제 증감과 1원 미만으로 같다(잔차 없음).
- 같은 입력에는 항상 같은 결과가 나온다.
- 예외 7종(신규·중단·전환 0·노출 없음·광고비 0·매출 없는 계정·표본 적음)과
  "매출 미수집" 규칙(A9)이 기획대로 처리된다.
기획: docs/분석알고리즘-개발기획-누적.md 3-3·3-8, (2) 1-2, (5) 4
"""

import math
import random

import pytest

from app.services.insight.decomposition import (
    NOTICE_REVENUE_NOT_COLLECTED,
    Factor,
    MediaPeriod,
    Target,
    TargetReason,
    decompose,
    not_collected_media,
    roas_split,
    usual_revenue_media,
)

NAVER = MediaPeriod(
    cost=10_000_000, imp=2_000_000, clk=40_000, conv=800, rev=80_000_000
)
GOOGLE = MediaPeriod(
    cost=5_000_000, imp=1_000_000, clk=10_000, conv=300, rev=30_000_000
)


def _amounts(result) -> dict[tuple[str, Factor], float]:
    return {(c.media, c.factor): c.amount for c in result.cells}


def _assert_identity(result) -> None:
    total = sum(c.amount for c in result.cells)
    assert abs(total - result.change) < 1


# ── 항등식 · 결정성 ───────────────────────────────────────────────────────────


def test_five_factors_sum_to_actual_change():
    curr = {
        "네이버SA": MediaPeriod(
            cost=9_000_000, imp=1_500_000, clk=33_000, conv=700, rev=66_000_000
        ),
        "구글SA": MediaPeriod(
            cost=6_000_000, imp=1_300_000, clk=12_000, conv=320, rev=29_000_000
        ),
    }
    result = decompose({"네이버SA": NAVER, "구글SA": GOOGLE}, curr)

    assert result.target is Target.REVENUE
    assert result.reason is None
    assert result.prev_total == 110_000_000
    assert result.curr_total == 95_000_000
    _assert_identity(result)
    factors = [c.factor for c in result.cells if c.media == "네이버SA"]
    assert factors == [
        Factor.BUDGET,
        Factor.IMP_PER_COST,
        Factor.CTR,
        Factor.CVR,
        Factor.AOV,
    ]


def test_single_factor_change_goes_entirely_to_that_factor():
    """클릭률만 두 배가 되면 증감 전부가 클릭률 칸에 간다."""
    curr = MediaPeriod(
        cost=NAVER.cost,
        imp=NAVER.imp,
        clk=NAVER.clk * 2,
        conv=NAVER.conv * 2,
        rev=NAVER.rev * 2,
    )
    amounts = _amounts(decompose({"네이버SA": NAVER}, {"네이버SA": curr}))

    assert amounts[("네이버SA", Factor.CTR)] == pytest.approx(80_000_000)
    for f in (Factor.BUDGET, Factor.IMP_PER_COST, Factor.CVR, Factor.AOV):
        assert amounts[("네이버SA", f)] == pytest.approx(0, abs=1e-6)


def test_unchanged_revenue_still_splits_offsetting_factors():
    """매출이 같아도 요인끼리 상쇄된 변동은 보여 준다(합은 0)."""
    curr = MediaPeriod(
        cost=NAVER.cost * 2,
        imp=NAVER.imp * 2,
        clk=NAVER.clk * 2,
        conv=NAVER.conv,
        rev=NAVER.rev,
    )
    result = decompose({"네이버SA": NAVER}, {"네이버SA": curr})
    amounts = _amounts(result)

    assert amounts[("네이버SA", Factor.BUDGET)] == pytest.approx(
        NAVER.rev * math.log(2)
    )
    assert amounts[("네이버SA", Factor.CVR)] == pytest.approx(-NAVER.rev * math.log(2))
    _assert_identity(result)


def test_same_input_gives_same_result_regardless_of_order():
    curr = {
        "구글SA": GOOGLE,
        "네이버SA": MediaPeriod(cost=1, imp=1, clk=1, conv=1, rev=1),
    }
    a = decompose({"네이버SA": NAVER, "구글SA": GOOGLE}, curr)
    b = decompose(
        {"구글SA": GOOGLE, "네이버SA": NAVER}, dict(reversed(list(curr.items())))
    )

    assert a == b
    assert [c.media for c in a.cells] == sorted(c.media for c in a.cells)


def test_random_inputs_keep_identity():
    rng = random.Random(20261215)

    def period() -> MediaPeriod:
        cost = rng.uniform(1e4, 1e8)
        imp = cost * rng.uniform(0.01, 1)
        clk = imp * rng.uniform(0.0005, 0.5)
        conv = clk * rng.uniform(0.001, 0.3)
        return MediaPeriod(
            cost=cost, imp=imp, clk=clk, conv=conv, rev=conv * rng.uniform(1e3, 5e5)
        )

    for _ in range(2_000):
        names = [f"m{i}" for i in range(rng.randint(1, 6))]
        prev = {n: period() for n in names if rng.random() > 0.1}
        curr = {n: period() for n in names if rng.random() > 0.1}
        if not prev or not curr:
            continue
        _assert_identity(decompose(prev, curr))


# ── 예외 7종 ──────────────────────────────────────────────────────────────────


def test_new_media_puts_whole_change_in_one_cell():
    result = decompose({"네이버SA": NAVER}, {"네이버SA": NAVER, "당근DA": GOOGLE})

    assert _amounts(result)[("당근DA", Factor.NEW_MEDIA)] == GOOGLE.rev
    assert [c for c in result.cells if c.media == "당근DA"][0].label == "신규 매체"
    _assert_identity(result)


def test_new_and_stopped_media_judge_sample_size_on_the_side_they_exist():
    """비어 있는 쪽(클릭 0) 때문에 표본 적음이 되면 '집행 중단'이 상위 원인에서 빠진다."""
    result = decompose(
        {"네이버SA": NAVER, "카카오SA": GOOGLE}, {"네이버SA": NAVER, "당근DA": GOOGLE}
    )

    assert not any(c.small_sample for c in result.cells)
    assert [(c.media, c.factor) for c in result.drags()] == [
        ("카카오SA", Factor.STOPPED_MEDIA)
    ]


def test_stopped_media_puts_whole_change_in_one_cell():
    result = decompose({"네이버SA": NAVER, "카카오SA": GOOGLE}, {"네이버SA": NAVER})

    assert _amounts(result)[("카카오SA", Factor.STOPPED_MEDIA)] == -GOOGLE.rev
    _assert_identity(result)


def test_zero_conversions_with_revenue_merges_cvr_and_aov():
    prev = MediaPeriod(cost=1_000_000, imp=500_000, clk=5_000, conv=0, rev=4_000_000)
    curr = MediaPeriod(cost=1_200_000, imp=550_000, clk=4_000, conv=0, rev=4_400_000)
    result = decompose({"메타DA": prev}, {"메타DA": curr})

    assert [c.factor for c in result.cells] == [
        Factor.BUDGET,
        Factor.IMP_PER_COST,
        Factor.CTR,
        Factor.REV_PER_CLICK,
    ]
    _assert_identity(result)


def test_no_impressions_or_clicks_uses_budget_and_roas():
    prev = MediaPeriod(cost=1_000_000, imp=0, clk=0, conv=20, rev=3_000_000)
    curr = MediaPeriod(cost=2_000_000, imp=0, clk=0, conv=25, rev=4_000_000)
    result = decompose({"제휴": prev}, {"제휴": curr})

    assert [c.factor for c in result.cells] == [Factor.BUDGET, Factor.ROAS]
    _assert_identity(result)


def test_zero_cost_is_not_decomposed():
    prev = MediaPeriod(cost=0, imp=100, clk=50, conv=20, rev=2_000_000)
    curr = MediaPeriod(cost=500_000, imp=100, clk=50, conv=20, rev=2_500_000)
    result = decompose({"자연유입": prev}, {"자연유입": curr})

    assert _amounts(result) == {("자연유입", Factor.UNDECOMPOSABLE): 500_000}


def test_account_without_revenue_decomposes_conversions_with_four_factors():
    prev = {"카카오DA": MediaPeriod(cost=2_000_000, imp=900_000, clk=9_000, conv=300)}
    curr = {"카카오DA": MediaPeriod(cost=2_500_000, imp=1_000_000, clk=8_000, conv=240)}
    result = decompose(prev, curr)

    assert result.target is Target.CONVERSIONS
    assert result.reason is TargetReason.NO_REVENUE_ACCOUNT
    assert (result.prev_total, result.curr_total) == (300, 240)
    assert [c.factor for c in result.cells] == [
        Factor.BUDGET,
        Factor.IMP_PER_COST,
        Factor.CTR,
        Factor.CVR,
    ]
    _assert_identity(result)


def test_small_sample_is_flagged_and_left_out_of_top_causes():
    small_prev = MediaPeriod(cost=100_000, imp=10_000, clk=20, conv=3, rev=900_000)
    small_curr = MediaPeriod(cost=100_000, imp=10_000, clk=10, conv=1, rev=100_000)
    big_curr = MediaPeriod(
        cost=NAVER.cost,
        imp=NAVER.imp,
        clk=NAVER.clk,
        conv=NAVER.conv * 0.9,
        rev=NAVER.rev * 0.9,
    )
    result = decompose(
        {"네이버SA": NAVER, "기타DA": small_prev},
        {"네이버SA": big_curr, "기타DA": small_curr},
    )

    assert all(c.small_sample for c in result.cells if c.media == "기타DA")
    assert not any(c.small_sample for c in result.cells if c.media == "네이버SA")
    assert all(c.media == "네이버SA" for c in result.drags())
    assert result.drags()[0].factor is Factor.CVR


# ── 매출 미수집 (A9) ──────────────────────────────────────────────────────────


def test_usual_revenue_media_needs_revenue_in_half_of_months():
    usual = usual_revenue_media(
        {
            "네이버SA": [0] * 8 + [1e7] * 20,  # 2024-01~08 미수집, 이후 매출
            "카카오DA": [0] * 27 + [5_000],  # 가입 전환만 — 매출이 거의 없음
            "구글DA": [1, 0],  # 정확히 50% → 포함
            "빈매체": [],
        }
    )
    assert usual == {"네이버SA", "구글DA"}


def test_revenue_not_collected_switches_whole_comparison_to_conversions():
    prev = {
        "네이버SA": MediaPeriod(
            cost=1e7, imp=2e6, clk=4e4, conv=800, rev=0
        ),  # 매출 열 없던 달
        "카카오DA": MediaPeriod(cost=2e6, imp=9e5, clk=9e3, conv=300, rev=0),
    }
    curr = {
        "네이버SA": NAVER,
        "카카오DA": MediaPeriod(cost=2e6, imp=9e5, clk=9e3, conv=330, rev=0),
    }
    result = decompose(prev, curr, usual_revenue={"네이버SA"})

    assert result.target is Target.CONVERSIONS
    assert result.reason is TargetReason.REVENUE_NOT_COLLECTED
    assert result.not_collected_media == ("네이버SA",)
    assert result.notice == NOTICE_REVENUE_NOT_COLLECTED
    # 매출 전부가 '신규 매체'로 잡히지 않는다 — 전환수 기준 분해
    assert Factor.NEW_MEDIA not in {c.factor for c in result.cells}
    assert (result.prev_total, result.curr_total) == (1100, 1130)
    _assert_identity(result)


def test_media_without_usual_revenue_does_not_trigger_not_collected():
    """카카오DA(가입 전환만)는 매출 0·전환 > 0이어도 미수집이 아니라 '매출 없는 매체'."""
    kakao_prev = MediaPeriod(cost=2e6, imp=9e5, clk=9e3, conv=300, rev=0)
    kakao_curr = MediaPeriod(cost=2e6, imp=9e5, clk=9e3, conv=310, rev=5_000)
    prev = {"네이버SA": NAVER, "카카오DA": kakao_prev}
    curr = {"네이버SA": GOOGLE, "카카오DA": kakao_curr}

    assert not_collected_media(prev, curr, {"네이버SA"}) == ()
    result = decompose(prev, curr, usual_revenue={"네이버SA"})

    assert result.target is Target.REVENUE
    assert result.notice is None
    assert _amounts(result)[("카카오DA", Factor.NO_REVENUE_MEDIA)] == 5_000
    _assert_identity(result)


def test_both_months_uncollected_is_not_mistaken_for_no_revenue_account():
    """2024-01~08 안의 두 달 비교 — 계정 매출이 전부 0이어도 평소 매출 매체면 미수집."""
    prev = {"네이버SA": MediaPeriod(cost=1e7, imp=2e6, clk=4e4, conv=800, rev=0)}
    curr = {"네이버SA": MediaPeriod(cost=1e7, imp=2e6, clk=4e4, conv=900, rev=0)}

    assert decompose(prev, curr).reason is TargetReason.NO_REVENUE_ACCOUNT
    result = decompose(prev, curr, usual_revenue={"네이버SA"})
    assert result.reason is TargetReason.REVENUE_NOT_COLLECTED
    assert result.not_collected_media == ("네이버SA",)


def test_without_usual_set_every_media_is_checked():
    prev = {"구글DA": MediaPeriod(cost=1e6, imp=1e5, clk=1e3, conv=50, rev=0)}
    curr = {"구글DA": MediaPeriod(cost=1e6, imp=1e5, clk=1e3, conv=50, rev=5e6)}
    assert not_collected_media(prev, curr, None) == ("구글DA",)


# ── 묶음 · 상위 요인 ──────────────────────────────────────────────────────────


def test_groups_and_ranked_factors_partition_the_change():
    prev = {"네이버SA": NAVER, "구글SA": GOOGLE, "카카오SA": GOOGLE}
    curr = {
        "네이버SA": MediaPeriod(cost=9e6, imp=1.5e6, clk=33_000, conv=700, rev=66e6),
        "구글SA": MediaPeriod(cost=6e6, imp=1.3e6, clk=12_000, conv=320, rev=29e6),
        "당근DA": GOOGLE,
    }
    result = decompose(prev, curr)
    inflow, value, other = result.group_totals()

    assert abs(inflow + value + other - result.change) < 1
    assert other == pytest.approx(GOOGLE.rev - GOOGLE.rev)  # 신규 + 중단
    drags = result.drags()
    assert len(drags) == 3 and all(c.amount < 0 for c in drags)
    assert [c.amount for c in drags] == sorted(c.amount for c in drags)
    supports = result.supports()
    assert len(supports) == 2 and supports[0].amount >= supports[1].amount > 0


# ── ROAS 분해 ─────────────────────────────────────────────────────────────────


def test_roas_split_sums_to_roas_change():
    prev = {"네이버SA": NAVER, "구글SA": GOOGLE, "카카오SA": GOOGLE}
    curr = {
        "네이버SA": MediaPeriod(cost=6e6, rev=30e6),
        "구글SA": MediaPeriod(cost=9e6, rev=40e6),
        "당근DA": MediaPeriod(cost=1e6, rev=1e6),
    }
    split = roas_split(prev, curr)

    assert split is not None
    assert split.prev_roas == pytest.approx(140e6 / 20e6)
    assert split.mix + split.rate + split.unallocated == pytest.approx(split.change)
    assert split.unallocated == pytest.approx(0, abs=1e-12)


def test_roas_split_only_mix_when_media_efficiency_unchanged():
    prev = {"a": MediaPeriod(cost=1e6, rev=5e6), "b": MediaPeriod(cost=1e6, rev=1e6)}
    curr = {"a": MediaPeriod(cost=3e6, rev=15e6), "b": MediaPeriod(cost=1e6, rev=1e6)}
    split = roas_split(prev, curr)

    assert split.rate == pytest.approx(0)
    assert split.mix == pytest.approx(split.change)


def test_roas_split_reports_revenue_without_cost_as_unallocated():
    prev = {"a": MediaPeriod(cost=1e6, rev=3e6)}
    curr = {"a": MediaPeriod(cost=1e6, rev=3e6), "자연": MediaPeriod(cost=0, rev=1e6)}
    split = roas_split(prev, curr)

    assert split.unallocated == pytest.approx(1.0)


def test_roas_split_is_none_without_cost():
    assert roas_split({"a": MediaPeriod(rev=1)}, {"a": NAVER}) is None
