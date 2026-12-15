"""월 단위 계절 보정 (기능 B · B2) — DB를 모르는 순수 함수.

"전월 대비 -12%"만 보면 그게 나쁜지 알 수 없다. 해마다 이맘때 -8%씩 빠지는 계정이면
계절 요인을 뺀 실제 변화는 -4.3%뿐이다.

    기대 변화율     = 과거 같은 전환(예: 지난 해들의 10월 → 11월) 변화율의 중앙값
    계절 보정 변화율 = (1 + 실제 변화율) / (1 + 기대 변화율) − 1

표본(과거 같은 전환) 수에 따라 보여 주는 수준이 다르다.

    0개   → 계산하지 않는다 (None)
    1~2개 → "참고" — 표본 수를 함께 밝힌다
    3개+  → "판정" — 실제 변화율이 과거 같은 시기 범위(최소~최대) 안인지까지 말한다

판정 범위를 최소~최대로 둔 이유: 표본이 3~4개뿐이라 분산을 추정하면 숫자만 그럴듯해진다.
"지난 3년 이 시기 -15% ~ -2%"는 담당자가 그대로 확인할 수 있는 말이다.

현재 보유 기간(2024-01 ~)으로는 대부분 표본 1~2개라 **지금은 전부 "참고"다** — 해가
쌓일수록 판정이 가능해진다(기획 4-3, (2) 3-5).

기획: docs/분석알고리즘-개발기획-누적.md 4-3
"""

from __future__ import annotations

import statistics as st
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from enum import StrEnum

from app.services.insight.decomposition import usual_revenue_media

YearMonth = tuple[int, int]

MIN_JUDGED_SAMPLES = 3  # 이 수 이상이면 "판정", 미만이면 "참고"


class SeasonalGrade(StrEnum):
    REFERENCE = "reference"  # 참고 — 표본 1~2개
    JUDGED = "judged"  # 판정 — 표본 3개 이상


@dataclass(frozen=True, slots=True)
class SeasonalSample:
    """과거 같은 전환 하나 — year 는 그 전환의 대상 달이 속한 해."""

    year: int
    change: float  # 변화율 (-0.08 = -8%)


@dataclass(frozen=True, slots=True)
class SeasonalAdjustment:
    actual: float  # 이번 변화율
    expected: float  # 과거 같은 전환 변화율의 중앙값
    adjusted: float  # 계절 요인을 뺀 변화율
    samples: tuple[SeasonalSample, ...]  # 최근 해부터

    @property
    def grade(self) -> SeasonalGrade:
        return (
            SeasonalGrade.JUDGED
            if len(self.samples) >= MIN_JUDGED_SAMPLES
            else SeasonalGrade.REFERENCE
        )

    @property
    def usual_range(self) -> tuple[float, float]:
        """과거 같은 시기 변화율의 최소 ~ 최대."""
        changes = [s.change for s in self.samples]
        return min(changes), max(changes)

    @property
    def in_usual_range(self) -> bool | None:
        """판정 등급일 때만 — 이번 변화율이 과거 범위 안인가. 참고 등급이면 None."""
        if self.grade is not SeasonalGrade.JUDGED:
            return None
        low, high = self.usual_range
        return low <= self.actual <= high


def revenue_not_collected_months(
    media_months: Mapping[str, Mapping[YearMonth, tuple[float, float]]],
) -> frozenset[YearMonth]:
    """매출을 모으지 않은 달 — 계절 보정 매출 표본에서 뺄 달 (B10).

    media_months: {매체: {(연, 월): (매출, 전환수)}}

    기능 A의 "매출 미수집" 규칙(A9)과 같다: **평소 매출이 잡히는 매체**인데 그 달 매출 0·
    전환 > 0이면 미수집. 그런 매체가 하나라도 있는 달은 계정 매출 합계가 실제보다 작으므로
    통째로 뺀다. 원래 매출이 없는 매체(DA 등)는 평소 매출 매체가 아니라 판정에 끼지 않는다.

    값 0인 달은 change_rate 가 이미 빼지만, 일부 매체만 빠진 달은 합계가 0이 아니라
    그대로 표본이 된다 — 2024년 9월 이전처럼 매체별로 수집 시작 시점이 다를 때다.
    """
    usual = usual_revenue_media(
        {m: [rev for rev, _ in months.values()] for m, months in media_months.items()}
    )
    return frozenset(
        ym
        for media in usual
        for ym, (rev, conv) in media_months[media].items()
        if rev <= 0 < conv
    )


def shift_year(ym: YearMonth, years: int) -> YearMonth:
    return ym[0] + years, ym[1]


def change_rate(
    history: Mapping[YearMonth, float], target: YearMonth, base: YearMonth
) -> float | None:
    """base → target 변화율. 둘 중 하나라도 없거나 0 이하면 None.

    0을 빼는 이유: 매출을 모으기 전 달(값 0)이 끼면 -100%·무한대가 되어 중앙값을 망친다
    (2024년 9월 이전 매출 실사례).
    """
    before, after = history.get(base), history.get(target)
    if before is None or after is None or before <= 0 or after <= 0:
        return None
    return after / before - 1


def seasonal_adjustment(
    history: Mapping[YearMonth, float],
    target: YearMonth,
    base: YearMonth,
    *,
    exclude: Collection[YearMonth] = (),
) -> SeasonalAdjustment | None:
    """base → target 변화를 계절 보정한다. 이번 변화율을 못 구하거나 표본이 0개면 None.

    history: (연, 월) → 그 달 지표 합계 (광고비·클릭·전환수·매출 등 합산 지표 하나).
    exclude: 표본에서 뺄 달 — 매출 미수집 달처럼 값은 있지만 믿을 수 없는 달(B10).
             표본의 대상 달이나 기준 달 중 하나라도 들어 있으면 그 표본을 뺀다.
             이번 비교 자체(target·base)에는 적용하지 않는다.

    과거 표본은 같은 간격의 전환을 해 단위로 거슬러 올라가며 모은다 — 전월 대비 1월이면
    지난해 12월 → 1월, 그 전해 12월 → 1월 … 이라 연도 경계도 그대로 따라간다.
    """
    actual = change_rate(history, target, base)
    if actual is None or not history:
        return None

    oldest = min(history)[0]
    skip = set(exclude)
    samples = []
    k = 1
    while min(target, base)[0] - k >= oldest:
        t, b = shift_year(target, -k), shift_year(base, -k)
        k += 1
        if t in skip or b in skip:
            continue
        rate = change_rate(history, t, b)
        if rate is not None:
            samples.append(SeasonalSample(year=t[0], change=rate))
    if not samples:
        return None

    expected = st.median(s.change for s in samples)
    return SeasonalAdjustment(
        actual=actual,
        expected=expected,
        adjusted=(1 + actual) / (1 + expected) - 1,
        samples=tuple(samples),
    )
