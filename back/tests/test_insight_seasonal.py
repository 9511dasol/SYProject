"""월 단위 계절 보정 (기능 B · B2).

기획 표시 예: "매출 전월 대비 -12%. 지난 2년간 이 시기에는 -8%였으므로, 계절 요인을 빼면
-4.3%입니다." — 그 숫자가 그대로 나오는지부터 본다.
"""

import pytest

from app.services.insight.seasonal import (
    SeasonalGrade,
    change_rate,
    seasonal_adjustment,
)
from app.services.insight.wording import seasonal_text


def _history(**by_year):
    """_history(y2024=(10월, 11월), ...) → {(2024, 10): …, (2024, 11): …}"""
    out = {}
    for key, (oct_, nov) in by_year.items():
        year = int(key[1:])
        out[(year, 10)], out[(year, 11)] = oct_, nov
    return out


def test_plan_example_numbers():
    """지난 2년 10월→11월이 -6%·-10%(중앙값 -8%), 올해 -12% → 계절 보정 -4.3%."""
    h = _history(y2024=(100, 94), y2025=(100, 90), y2026=(100, 88))

    s = seasonal_adjustment(h, (2026, 11), (2026, 10))

    assert s.actual == pytest.approx(-0.12)
    assert s.expected == pytest.approx(-0.08)
    assert s.adjusted == pytest.approx(0.88 / 0.92 - 1)  # -4.35%
    assert [x.year for x in s.samples] == [2025, 2024]  # 최근 해부터
    assert s.grade is SeasonalGrade.REFERENCE
    assert s.in_usual_range is None
    assert seasonal_text("매출", s) == (
        "매출 전월 대비 -12.0%. 과거 2개 해의 같은 시기에는 (중앙값) -8.0%였으므로, "
        "계절 요인을 빼면 -4.3%입니다. (참고 · 표본 2개)"
    )


def test_change_that_matches_the_season_is_nearly_zero_after_adjustment():
    h = _history(y2024=(100, 80), y2025=(200, 160), y2026=(300, 240))
    s = seasonal_adjustment(h, (2026, 11), (2026, 10))
    assert s.actual == pytest.approx(-0.2)
    assert s.adjusted == pytest.approx(0.0)


def test_no_past_sample_means_nothing_to_show():
    """보유 첫해 — 과거 같은 전환이 없다. "계절 보정 0%"처럼 보이면 안 되므로 None."""
    h = _history(y2026=(100, 88))
    assert seasonal_adjustment(h, (2026, 11), (2026, 10)) is None


def test_three_samples_reach_judgement_with_usual_range():
    h = _history(y2023=(100, 85), y2024=(100, 94), y2025=(100, 98), y2026=(100, 70))
    s = seasonal_adjustment(h, (2026, 11), (2026, 10))

    assert s.grade is SeasonalGrade.JUDGED
    assert s.usual_range == pytest.approx((-0.15, -0.02))
    assert s.in_usual_range is False  # -30% 는 과거 -15% ~ -2% 밖
    assert seasonal_text("광고비", s).endswith(
        "과거 같은 시기 범위(-15.0% ~ -2.0%) 밖입니다."
    )

    h[(2026, 11)] = 90
    assert seasonal_adjustment(h, (2026, 11), (2026, 10)).in_usual_range is True


def test_one_sample_is_called_last_year():
    h = _history(y2025=(100, 90), y2026=(100, 95))
    text = seasonal_text("클릭", seasonal_adjustment(h, (2026, 11), (2026, 10)))
    assert "지난해 같은 시기에는 -10.0%" in text
    assert text.endswith("(참고 · 표본 1개)")


def test_january_reaches_back_across_the_year_boundary():
    """전월 대비 1월 — 과거 표본은 지난해 12월 → 1월, 그 전해 12월 → 1월."""
    h = {
        (2023, 12): 100, (2024, 1): 120,
        (2024, 12): 100, (2025, 1): 110,
        (2025, 12): 100, (2026, 1): 100,
    }  # fmt: skip
    s = seasonal_adjustment(h, (2026, 1), (2025, 12))
    assert [(x.year, round(x.change, 2)) for x in s.samples] == [
        (2025, 0.1),
        (2024, 0.2),
    ]
    assert s.expected == pytest.approx(0.15)


def test_zero_months_are_not_samples():
    """매출을 모으기 전 달(0)이 끼면 -100%·무한대가 된다 — 표본에서 뺀다."""
    h = _history(y2024=(0, 50), y2025=(100, 90), y2026=(100, 88))
    s = seasonal_adjustment(h, (2026, 11), (2026, 10))
    assert [x.year for x in s.samples] == [2025]

    assert change_rate({(2026, 10): 100, (2026, 11): 0}, (2026, 11), (2026, 10)) is None


def test_this_months_change_must_exist():
    h = _history(y2025=(100, 90), y2026=(0, 88))
    assert seasonal_adjustment(h, (2026, 11), (2026, 10)) is None
    assert (
        seasonal_adjustment(_history(y2025=(100, 90)), (2026, 11), (2026, 10)) is None
    )


def test_excluded_months_drop_their_samples_only():
    """매출 미수집 달(B10)은 표본에서 빠진다 — 대상 달이든 기준 달이든. 이번 비교에는 적용 안 함."""
    h = _history(y2024=(100, 94), y2025=(100, 90), y2026=(100, 88))

    s = seasonal_adjustment(h, (2026, 11), (2026, 10), exclude={(2024, 10)})
    assert [x.year for x in s.samples] == [2025]

    assert (
        seasonal_adjustment(h, (2026, 11), (2026, 10), exclude={(2025, 11), (2024, 11)})
        is None
    )
    assert seasonal_adjustment(
        h, (2026, 11), (2026, 10), exclude={(2026, 11)}
    ).actual == pytest.approx(-0.12)


def test_year_over_year_style_gap_also_works():
    """간격이 12개월인 비교(전년 동월)도 같은 함수로 — 과거 표본은 그 전해들의 전년 동월 변화."""
    h = {(2024, 11): 100, (2025, 11): 110, (2026, 11): 99}
    s = seasonal_adjustment(h, (2026, 11), (2025, 11))
    assert [x.year for x in s.samples] == [2025]
    assert s.expected == pytest.approx(0.1)
    assert s.adjusted == pytest.approx(0.9 / 1.1 - 1)
