"""성과 변동 기여도 분해 (기능 A) — DB를 모르는 순수 함수.

두 기간(보통 전월·당월)의 매체별 합계를 받아, 전체 증감을 **매체 × 요인** 칸으로
남김없이 나눈다. 칸을 모두 더하면 실제 증감과 같다(잔차 없음).

    매출 = 광고비 × (노출/광고비) × (클릭/노출) × (전환/클릭) × (매출/전환)
            ①광고비    ②노출 단가     ③클릭률      ④전환율      ⑤객단가

요인 x의 기여액 = w × ln(당기 x / 전기 x),  w = (당기 − 전기) / (ln 당기 − ln 전기)  (LMDI)

원칙: **사슬이 끊긴 자리는 이웃 요인과 합쳐 굵게 보고, 없는 값은 만들지 않는다.**

분해 대상(D1·D7·A9):
- 평소 매출이 잡히는 매체가 한 기간에 매출 0인데 전환이 있으면 "매출 미수집"으로 보고
  (2024-01~08 실사례), 그 비교 전체를 **전환수** 기준으로 분해한다 — 원과 건을 한 표에
  섞지 않기 위해서다. 화면에는 `NOTICE_REVENUE_NOT_COLLECTED` 를 밝힌다.
- 두 기간 모두 매출이 전혀 없는 계정(신청·가입형)도 전환수 기준으로 분해한다.

기획·근거: docs/분석알고리즘-개발기획-누적.md 3장·(2)·(5). 원형: back/scripts/insight/_common.py
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

# 표본 적음 기준 — 두 기간 중 작은 쪽이 이보다 작으면 상위 원인 목록에서 뺀다.
MIN_CLICKS = 30
MIN_CONVERSIONS = 10

# "평소 매출이 잡히는 매체" — 데이터가 있는 달 중 이 비율 이상에서 매출 > 0
USUAL_REVENUE_SHARE = 0.5

NOTICE_REVENUE_NOT_COLLECTED = (
    "이 기간은 매출 데이터가 없어 전환수 기준으로 분석했습니다."
)
NOTICE_NO_REVENUE_ACCOUNT = (
    "매출이 집계되지 않는 계정이라 전환수 기준으로 분석했습니다."
)


class Target(StrEnum):
    REVENUE = "revenue"
    CONVERSIONS = "conversions"


class TargetReason(StrEnum):
    """분해 대상이 매출이 아닌 이유."""

    NO_REVENUE_ACCOUNT = "no_revenue_account"
    REVENUE_NOT_COLLECTED = "revenue_not_collected"


class Factor(StrEnum):
    # 다섯 요인
    BUDGET = "budget"
    IMP_PER_COST = "imp_per_cost"
    CTR = "ctr"
    CVR = "cvr"
    AOV = "aov"
    # 사슬이 끊겼을 때 합친 요인
    REV_PER_CLICK = "rev_per_click"  # 전환 0 → ④·⑤
    ROAS = "roas"  # 노출·클릭 없음 → ②~⑤ (매출 기준)
    CONV_PER_COST = "conv_per_cost"  # 노출·클릭 없음 → ②~④ (전환수 기준)
    # 요인으로 나눌 수 없는 칸 — 증감 전부를 한 칸에
    NEW_MEDIA = "new_media"
    STOPPED_MEDIA = "stopped_media"
    UNDECOMPOSABLE = "undecomposable"  # 광고비 0
    NO_REVENUE_MEDIA = "no_revenue_media"  # 평소 매출이 없는 매체(가입·신청형)


FACTOR_LABELS: dict[Factor, str] = {
    Factor.BUDGET: "광고비",
    Factor.IMP_PER_COST: "노출 단가",
    Factor.CTR: "클릭률",
    Factor.CVR: "전환율",
    Factor.AOV: "객단가",
    Factor.REV_PER_CLICK: "클릭당 매출",
    Factor.ROAS: "ROAS",
    Factor.CONV_PER_COST: "광고비당 전환",
    Factor.NEW_MEDIA: "신규 매체",
    Factor.STOPPED_MEDIA: "중단 매체",
    Factor.UNDECOMPOSABLE: "분해 불가",
    Factor.NO_REVENUE_MEDIA: "매출 없는 매체",
}

# 두 묶음(A11) — 유입(곱하면 클릭수) / 클릭 가치(곱하면 클릭당 매출·전환)
INFLOW_FACTORS = frozenset({Factor.BUDGET, Factor.IMP_PER_COST, Factor.CTR})
CLICK_VALUE_FACTORS = frozenset({Factor.CVR, Factor.AOV, Factor.REV_PER_CLICK})


@dataclass(frozen=True, slots=True)
class MediaPeriod:
    """매체 하나의 한 기간 합계."""

    cost: float = 0.0
    imp: float = 0.0
    clk: float = 0.0
    conv: float = 0.0
    rev: float = 0.0


EMPTY = MediaPeriod()


@dataclass(frozen=True, slots=True)
class Cell:
    """매체 × 요인 한 칸. amount 는 분해 대상 단위(원 또는 건)."""

    media: str
    factor: Factor
    amount: float
    small_sample: bool

    @property
    def label(self) -> str:
        return FACTOR_LABELS[self.factor]


@dataclass(frozen=True, slots=True)
class Decomposition:
    target: Target
    reason: TargetReason | None
    prev_total: float
    curr_total: float
    cells: tuple[Cell, ...]
    # 매출 미수집으로 판정된 매체 (reason=REVENUE_NOT_COLLECTED 일 때)
    not_collected_media: tuple[str, ...] = ()

    @property
    def change(self) -> float:
        return self.curr_total - self.prev_total

    @property
    def notice(self) -> str | None:
        if self.reason is TargetReason.REVENUE_NOT_COLLECTED:
            return NOTICE_REVENUE_NOT_COLLECTED
        if self.reason is TargetReason.NO_REVENUE_ACCOUNT:
            return NOTICE_NO_REVENUE_ACCOUNT
        return None

    def group_totals(self) -> tuple[float, float, float]:
        """(유입, 클릭 가치, 기타) — 합 = change. 기타는 신규·중단·ROAS 등 묶음 밖 칸."""
        inflow = sum(c.amount for c in self.cells if c.factor in INFLOW_FACTORS)
        value = sum(c.amount for c in self.cells if c.factor in CLICK_VALUE_FACTORS)
        other = sum(
            c.amount
            for c in self.cells
            if c.factor not in INFLOW_FACTORS and c.factor not in CLICK_VALUE_FACTORS
        )
        return inflow, value, other

    def drags(self, n: int = 3) -> list[Cell]:
        """끌어내린 요인 상위 n개 — 표본 적은 칸 제외, 가장 큰 음수부터."""
        cells = [c for c in self.cells if not c.small_sample and c.amount < 0]
        return sorted(cells, key=lambda c: (c.amount, c.media, c.factor))[:n]

    def supports(self, n: int = 2) -> list[Cell]:
        """받쳐 준 요인 상위 n개 — 표본 적은 칸 제외, 가장 큰 양수부터."""
        cells = [c for c in self.cells if not c.small_sample and c.amount > 0]
        return sorted(cells, key=lambda c: (-c.amount, c.media, c.factor))[:n]


# ── 매출 미수집 판별 (A9) ─────────────────────────────────────────────────────


def usual_revenue_media(
    monthly_revenue: Mapping[str, Iterable[float]],
    min_share: float = USUAL_REVENUE_SHARE,
) -> frozenset[str]:
    """평소 매출이 잡히는 매체 — 데이터가 있는 달 중 min_share 이상에서 매출 > 0.

    monthly_revenue: {매체: 데이터가 있는 달마다의 매출 합계}
    """
    usual = set()
    for media, revenues in monthly_revenue.items():
        values = list(revenues)
        if values and sum(1 for v in values if v > 0) / len(values) >= min_share:
            usual.add(media)
    return frozenset(usual)


def not_collected_media(
    prev: Mapping[str, MediaPeriod],
    curr: Mapping[str, MediaPeriod],
    usual_revenue: Iterable[str] | None,
) -> tuple[str, ...]:
    """평소 매출이 잡히는 매체인데 한 기간 매출 0·전환 > 0인 매체 (이름순).

    usual_revenue 가 None 이면 모든 매체를 평소 매출 매체로 본다.
    """
    usual = None if usual_revenue is None else set(usual_revenue)
    found = []
    for media in sorted(set(prev) | set(curr)):
        if usual is not None and media not in usual:
            continue
        if any(m.rev <= 0 < m.conv for m in (prev.get(media), curr.get(media)) if m):
            found.append(media)
    return tuple(found)


# ── 분해 ──────────────────────────────────────────────────────────────────────


def _logmean(a: float, b: float) -> float:
    if math.isclose(a, b, rel_tol=1e-12):
        return a
    return (a - b) / (math.log(a) - math.log(b))


def _lmdi(
    v0: float, v1: float, pairs: Sequence[tuple[Factor, float, float]]
) -> dict[Factor, float]:
    w = _logmean(v1, v0)
    return {f: w * math.log(b / a) for f, a, b in pairs}


def _is_small(*periods: MediaPeriod) -> bool:
    """표본 적음 — 매체가 있던 기간만 본다. 신규·중단 매체는 비어 있는 쪽 때문에
    늘 표본 적음이 되어 상위 원인("카카오SA 집행 중단")에서 빠지면 안 된다."""
    return (
        min(m.clk for m in periods) < MIN_CLICKS
        or min(m.conv for m in periods) < MIN_CONVERSIONS
    )


def _decompose_media(
    p: MediaPeriod, c: MediaPeriod, target: Target
) -> dict[Factor, float]:
    """매체 하나의 대상 증감을 요인별로 나눈다. 합 = 당기 − 전기."""
    by_revenue = target is Target.REVENUE
    v0, v1 = (p.rev, c.rev) if by_revenue else (p.conv, c.conv)
    if v0 <= 0 and v1 <= 0:
        return {}
    if v0 <= 0:
        return {Factor.NEW_MEDIA: v1 - v0}
    if v1 <= 0:
        return {Factor.STOPPED_MEDIA: v1 - v0}
    if p.cost <= 0 or c.cost <= 0:
        return {Factor.UNDECOMPOSABLE: v1 - v0}

    if min(p.imp, c.imp, p.clk, c.clk) <= 0:
        merged = Factor.ROAS if by_revenue else Factor.CONV_PER_COST
        return _lmdi(
            v0,
            v1,
            [(Factor.BUDGET, p.cost, c.cost), (merged, v0 / p.cost, v1 / c.cost)],
        )

    pairs = [
        (Factor.BUDGET, p.cost, c.cost),
        (Factor.IMP_PER_COST, p.imp / p.cost, c.imp / c.cost),
        (Factor.CTR, p.clk / p.imp, c.clk / c.imp),
    ]
    if not by_revenue:
        pairs.append((Factor.CVR, v0 / p.clk, v1 / c.clk))
    elif min(p.conv, c.conv) <= 0:
        pairs.append((Factor.REV_PER_CLICK, v0 / p.clk, v1 / c.clk))
    else:
        pairs += [
            (Factor.CVR, p.conv / p.clk, c.conv / c.clk),
            (Factor.AOV, v0 / p.conv, v1 / c.conv),
        ]
    return _lmdi(v0, v1, pairs)


def decompose(
    prev: Mapping[str, MediaPeriod],
    curr: Mapping[str, MediaPeriod],
    usual_revenue: Iterable[str] | None = None,
) -> Decomposition:
    """두 기간의 증감을 매체 × 요인 칸으로 나눈다. 칸의 합 = 실제 증감.

    usual_revenue: 평소 매출이 잡히는 매체(`usual_revenue_media`). 그 밖의 매체는
    매출 기준 분해에서 "매출 없는 매체" 한 칸으로 둔다. None 이면 모두 매출 매체로 본다.
    같은 입력에는 항상 같은 결과(매체 이름순, 요인 고정 순서)를 낸다.
    """
    usual = None if usual_revenue is None else frozenset(usual_revenue)
    has_revenue = any(m.rev > 0 for m in (*prev.values(), *curr.values()))
    # 매출이 전혀 없는 비교에서 '미수집'인지 '원래 매출 없는 계정'인지는 평소 매출
    # 매체 목록이 있어야 가릴 수 있다. 목록이 없으면 매출 없는 계정으로 본다.
    missing = (
        not_collected_media(prev, curr, usual)
        if has_revenue or usual is not None
        else ()
    )

    if missing:
        target, reason = Target.CONVERSIONS, TargetReason.REVENUE_NOT_COLLECTED
    elif not has_revenue:
        target, reason = Target.CONVERSIONS, TargetReason.NO_REVENUE_ACCOUNT
    else:
        target, reason = Target.REVENUE, None

    cells: list[Cell] = []
    for media in sorted(set(prev) | set(curr)):
        p, c = prev.get(media, EMPTY), curr.get(media, EMPTY)
        small = _is_small(
            *(m for m in (prev.get(media), curr.get(media)) if m is not None)
        )
        if target is Target.REVENUE and usual is not None and media not in usual:
            if c.rev != p.rev:
                cells.append(Cell(media, Factor.NO_REVENUE_MEDIA, c.rev - p.rev, small))
            continue
        for factor, amount in _decompose_media(p, c, target).items():
            cells.append(Cell(media, factor, amount, small))

    pick = (lambda m: m.rev) if target is Target.REVENUE else (lambda m: m.conv)
    return Decomposition(
        target=target,
        reason=reason,
        prev_total=sum(pick(m) for m in prev.values()),
        curr_total=sum(pick(m) for m in curr.values()),
        cells=tuple(cells),
        not_collected_media=missing,
    )


# ── ROAS 분해 (보조) ──────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class RoasSplit:
    """ROAS 증감 = 배분 효과 + 효율 효과 + 미배분. 값은 비율(1.0 = 100%)."""

    prev_roas: float
    curr_roas: float
    mix: float  # 광고비 비중을 옮긴 효과
    rate: float  # 매체 자체 ROAS 변화 효과
    # 광고비 0인 매체의 매출처럼 비중으로 나눌 수 없는 몫. 보통 0.
    unallocated: float

    @property
    def change(self) -> float:
        return self.curr_roas - self.prev_roas


def roas_split(
    prev: Mapping[str, MediaPeriod], curr: Mapping[str, MediaPeriod]
) -> RoasSplit | None:
    """전체 ROAS 변화를 배분·효율 효과로 나눈다. 한 기간이라도 광고비 합이 0이면 None.

    배분 = Σ (광고비 비중 변화) × (매체 평균 ROAS − 전체 평균 ROAS)
    효율 = Σ (평균 광고비 비중) × (매체 ROAS 변화)
    한쪽 기간에만 있는 매체는 없는 쪽 ROAS를 있는 쪽 값으로 둔다(효율 효과 0).
    """
    c0 = sum(m.cost for m in prev.values())
    c1 = sum(m.cost for m in curr.values())
    if c0 <= 0 or c1 <= 0:
        return None
    t0 = sum(m.rev for m in prev.values()) / c0
    t1 = sum(m.rev for m in curr.values()) / c1
    tbar = (t0 + t1) / 2
    mix = rate = 0.0
    for media in sorted(set(prev) | set(curr)):
        p, c = prev.get(media), curr.get(media)
        q0 = p.rev / p.cost if p and p.cost > 0 else None
        q1 = c.rev / c.cost if c and c.cost > 0 else None
        if q0 is None and q1 is None:
            continue
        q0 = q1 if q0 is None else q0
        q1 = q0 if q1 is None else q1
        s0 = p.cost / c0 if p else 0.0
        s1 = c.cost / c1 if c else 0.0
        mix += (s1 - s0) * ((q0 + q1) / 2 - tbar)
        rate += (s0 + s1) / 2 * (q1 - q0)
    return RoasSplit(t0, t1, mix, rate, (t1 - t0) - mix - rate)
