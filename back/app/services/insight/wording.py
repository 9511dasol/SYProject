"""기여도 분해 결과의 표기 — 코멘트 프롬프트·리포트 메일이 같은 글자를 쓰게 한다.

금액이 화면·코멘트·메일에서 서로 다르게 반올림되면 "어느 숫자가 맞느냐"는 질문이
먼저 나온다(기획 3-8). 그래서 표기 규칙을 여기 한 곳에 둔다.
"""

from __future__ import annotations

import math
from decimal import ROUND_HALF_UP, Decimal
from collections.abc import Callable, Sequence
from typing import Protocol
from datetime import date

from app.services.insight.baseline import Event
from app.services.insight.change_start import ChangeStart
from app.services.insight.decomposition import Cell, Factor, Target
from app.services.insight.seasonal import SeasonalAdjustment, SeasonalGrade

TARGET_NAMES: dict[Target, str] = {Target.REVENUE: "매출", Target.CONVERSIONS: "전환수"}


def _round_half_up(value: float, digits: int = 0) -> float:
    """화면(decomposition.ts)의 Math.round 와 같은 반올림 — .5 는 위로(+∞ 쪽).

    파이썬 round 는 .5 를 짝수 쪽으로 보내서(round(2.5) == 2), 같은 금액이 화면과 메일·코멘트에서
    1원 달라질 수 있다. Math.round(x · 10^d) / 10^d 를 그대로 옮긴다.
    """
    scale = 10**digits
    return math.floor(value * scale + 0.5) / scale


def amount_text(amount: float, target: Target) -> str:
    """기여액 — 매출은 원 단위 정수, 전환수는 소수 한 자리(LMDI 기여는 소수가 된다)."""
    if target is Target.CONVERSIONS:
        value = _round_half_up(amount, 1)
        return f"{value:+,.1f}건" if value else "0건"
    value = int(_round_half_up(amount))
    return f"{value:+,}원" if value else "0원"


def total_text(value: float, target: Target) -> str:
    """기간 합계 — 부호 없이."""
    if target is Target.CONVERSIONS:
        # 화면은 toLocaleString(최대 소수 1자리) — 반올림이 .5 올림이다. f"{:.1f}" 는 짝수 쪽
        # (12.25 → "12.2")이라 화면 "12.3건"과 갈린다. 짧은 십진 표기 기준으로 반올림한다.
        rounded = Decimal(repr(float(value))).quantize(Decimal("0.1"), ROUND_HALF_UP)
        return f"{rounded:,.1f}건".replace(".0건", "건")
    return f"{int(_round_half_up(value)):,}원"


# DB 매체 키 → 사람에게 보일 이름. 파워컨텐츠는 DB 에 '네이버PSA'로 저장되지만(업로드·엑셀이 이 키를
# 쓴다) 화면·메일·AI 코멘트에서는 고객사가 아는 이름으로 쓴다. 프론트 lib/marketingMeta.ts 의
# MEDIA_DISPLAY 와 같은 표 — 한쪽을 바꾸면 다른 쪽도 바꾼다.
MEDIA_DISPLAY = {"네이버PSA": "파워컨텐츠"}


def media_name(key: str) -> str:
    """ "네이버PSA" → "파워컨텐츠". 표에 없는 키는 그대로."""
    return MEDIA_DISPLAY.get(key, key)


def media_list(keys) -> str:
    """매체 키 목록 → "카카오SA, 파워컨텐츠"."""
    return ", ".join(media_name(k) for k in keys)


def cell_name(cell: Cell) -> str:
    """ "네이버SA 노출 단가" — 매체와 요인 이름."""
    return f"{media_name(cell.media)} {cell.label}"


def pp_text(ratio: float) -> str:
    """ROAS 증감(비율 1.0 = 100%) → "%p"."""
    return f"{ratio * 100:+,.1f}%p"


def pct_text(ratio: float) -> str:
    return f"{ratio * 100:,.0f}%"


# ── 변화 시작일 (A13) · 확인 질문 (A14) ──────────────────────────────────────


def won_compact(value: float) -> str:
    """ "16.3만 원" · "1.2억 원" · "8,500원" — 일 광고비·단가처럼 대략 보는 금액."""
    v = abs(value)
    if v >= 1e8:
        return f"{value / 1e8:,.1f}억 원"
    if v >= 1e4:
        return f"{value / 1e4:,.1f}만 원"
    return f"{round(value):,}원"


def _pct(value: float) -> str:
    v = value * 100
    return f"{v:.2f}%" if abs(v) < 1 else f"{v:.1f}%"


# 요인 수준을 사람이 읽는 값으로 — (앞말, 값 표기). 노출 단가·광고비당 전환은 그대로 두면
# "광고비 1원당 노출 0.31회"처럼 읽히지 않아, 실무에서 쓰는 역수(CPM·CPA)로 바꿔 적는다.
_LEVEL: dict[Factor, tuple[str, Callable[[float], str]]] = {
    Factor.BUDGET: ("일 광고비 ", won_compact),
    Factor.IMP_PER_COST: ("노출 1천 회당 비용 ", lambda v: won_compact(1000 / v)),
    Factor.CTR: ("", _pct),
    Factor.CVR: ("", _pct),
    Factor.AOV: ("전환당 매출 ", won_compact),
    Factor.REV_PER_CLICK: ("클릭당 매출 ", won_compact),
    Factor.ROAS: ("ROAS ", lambda v: f"{v * 100:,.0f}%"),
    Factor.CONV_PER_COST: ("전환당 비용 ", lambda v: won_compact(1 / v)),
}

# 확인 질문에서 "무엇을 바꾸셨나요" — 조사까지 붙여 둔다
_ASK_ABOUT: dict[Factor, str] = {
    Factor.BUDGET: "예산(일 예산 한도)을",
    Factor.IMP_PER_COST: "입찰가·입찰 전략·타겟을",
    Factor.CTR: "소재·타겟·노출 위치를",
    Factor.CVR: "랜딩 페이지·전환 추적 설정을",
    Factor.AOV: "상품 구성·가격·프로모션을",
    Factor.REV_PER_CLICK: "랜딩 페이지·상품 구성·전환 추적 설정을",
    Factor.ROAS: "입찰·소재·전환 추적 설정을",
    Factor.CONV_PER_COST: "입찰·소재·전환 추적 설정을",
}


def day_text(day: date) -> str:
    return f"{day.month}월 {day.day}일"


def change_start_text(factor: Factor, start: ChangeStart) -> str:
    """ "9월 28일부터 약 4.5% → 0.79%" """
    prefix, fmt = _LEVEL[factor]
    return (
        f"{day_text(start.day)}부터 {prefix}약 {fmt(start.before)} → {fmt(start.after)}"
    )


def confirm_question(media: str, factor: Factor, start: ChangeStart) -> str:
    """고객사에 보낼 확인 질문 한 줄 — 원인을 단정하지 않고 묻기만 한다."""
    return f"{day_text(start.day)} 전후로 {media_name(media)} 캠페인의 {_ASK_ABOUT[factor]} 바꾸셨나요?"


def change_history_hint(media: str) -> str:
    """그 날짜를 찾아볼 매체 관리 화면의 메뉴.

    2026-12-15 각 매체 도움말 기준. 구글은 Google Ads 도움말(캠페인 › 변경 내역),
    카카오는 카카오모먼트의 설정 › 변경 이력(/settings/editlog). 네이버는 2026-03 광고
    플랫폼 개편 뒤 메뉴 위치를 공식 문서로 확인하지 못해 일반 이름으로만 적는다.
    """
    if media.startswith("구글"):
        return "Google Ads › 캠페인 › 변경 내역"
    if media.startswith("카카오"):
        return "카카오모먼트 › 설정 › 변경 이력"
    if media.startswith("네이버"):
        return "네이버 광고 관리 화면의 변경 이력"
    return "매체 관리 화면의 변경 내역"


# ── 계절 보정 (B2) ───────────────────────────────────────────────────────────


def signed_pct(ratio: float) -> str:
    """변화율 → "+3.0%" · "-12.0%"."""
    return f"{ratio * 100:+.1f}%"


def seasonal_text(metric: str, s: SeasonalAdjustment, base_label: str = "전월") -> str:
    """ "매출 전월 대비 -12.0%. 과거 2개 해의 같은 시기에는 -8.0%였으므로, 계절 요인을 빼면
    -4.3%입니다. (참고 · 표본 2개)"

    표본이 적으면 그 사실을 문장 안에 밝힌다 — 숫자만 내보내면 판정처럼 읽힌다.
    """
    n = len(s.samples)
    when = "지난해 같은 시기에는" if n == 1 else f"과거 {n}개 해의 같은 시기에는 (중앙값)"
    text = (
        f"{metric} {base_label} 대비 {signed_pct(s.actual)}. {when} {signed_pct(s.expected)}였으므로, "
        f"계절 요인을 빼면 {signed_pct(s.adjusted)}입니다."
    )
    if s.grade is SeasonalGrade.REFERENCE:
        return f"{text} (참고 · 표본 {n}개)"
    low, high = s.usual_range
    where = "안" if s.in_usual_range else "밖"
    return f"{text} 과거 같은 시기 범위({signed_pct(low)} ~ {signed_pct(high)}) {where}입니다."


# ── 평소 범위 (B5) ───────────────────────────────────────────────────────────

METRIC_NAMES: dict[str, str] = {
    "impressions": "노출",
    "clicks": "클릭",
    "cost": "광고비",
    "total_conv": "전환수",
    "revenue": "매출",
    "cvr": "전환율",
    "roas": "ROAS",
}


class BaseMonthSpanLike(Protocol):
    start: date
    end: date
    direction: int


def usual_range_text(status: str, events: Sequence[Event], ongoing: Callable[[Event], bool]) -> str:
    """KPI 배지 옆 한 줄 — "11월 18일부터 평소보다 높음" · "평소 범위 안" · "기록 부족".

    이 달에 사건이 여럿이면 가장 최근 것을 말하고 건수를 덧붙인다.
    """
    if status == "insufficient":
        return "기록 부족 — 평소 범위를 만들 일별 기록이 모자랍니다"
    if not events:
        return "평소 범위 안"
    e = events[-1]
    if ongoing(e):
        text = f"{day_text(e.start)}부터 평소보다 {'높음' if e.direction > 0 else '낮음'}"
    else:
        text = f"{day_text(e.start)} ~ {day_text(e.end)} 평소보다 {'높았음' if e.direction > 0 else '낮았음'}"
    return text if len(events) == 1 else f"{text} (이 달 {len(events)}건)"



def base_month_text(
    metric: str,
    base_label: str,
    spans: Sequence[BaseMonthSpanLike],
    change: float,
    *,
    in_progress: bool = False,
) -> str:
    """ "비교 기준 달(26년 9월)은 9월 1일 ~ 9월 9일 매출이 평소보다 높았습니다. 이번
    하락의 일부는 기준 달이 평소보다 높았던 탓일 수 있습니다."

    spans: 기준 달 안으로 자른 구간들(오래된 순, usual_range_service.base_month_spans). 두 건까지
    날짜를 적고 나머지는 건수로 줄인다.
    "일부는 그 탓"은 기준 달이 한 방향으로만 벗어났고 이번 변화가 그 반대 방향일 때만 붙인다 —
    방향이 맞지 않으면 그런 설명이 되지 않는다. 이번 달이 아직 진행 중이면(in_progress) 붙이지
    않는다: 그때의 "하락"은 대부분 아직 안 지난 날 때문이다.
    """
    name = METRIC_NAMES[metric]
    parts = [
        f"{day_text(sp.start)} ~ {day_text(sp.end)} {name}{'가' if metric == 'total_conv' else '이'} "
        f"평소보다 {'높았' if sp.direction > 0 else '낮았'}"
        for sp in spans[:2]
    ]
    text = f"비교 기준 달({base_label})은 {'고, '.join(parts)}습니다"
    if len(spans) > 2:
        text += f" (그 밖에 {len(spans) - 2}건)"
    directions = {sp.direction for sp in spans}
    if not in_progress and len(directions) == 1 and change != 0:
        up = directions.pop() > 0
        if up and change < 0:
            return f"{text}. 이번 하락의 일부는 기준 달이 평소보다 높았던 탓일 수 있습니다."
        if not up and change > 0:
            return f"{text}. 이번 상승의 일부는 기준 달이 평소보다 낮았던 탓일 수 있습니다."
    return f"{text}. 기준 달이 평소와 달랐다는 점을 함께 보세요."


# Jinja 템플릿에 그대로 넘기는 표기 함수들
TEMPLATE_HELPERS = {
    "amount_text": amount_text,
    "total_text": total_text,
    "cell_name": cell_name,
    "media_name": media_name,
    "media_list": media_list,
    "pp_text": pp_text,
    "pct_text": pct_text,
    "target_name": lambda target: TARGET_NAMES[target],
    "change_start_text": change_start_text,
    "seasonal_text": seasonal_text,
}
