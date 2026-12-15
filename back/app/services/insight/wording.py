"""기여도 분해 결과의 표기 — 코멘트 프롬프트·리포트 메일이 같은 글자를 쓰게 한다.

금액이 화면·코멘트·메일에서 서로 다르게 반올림되면 "어느 숫자가 맞느냐"는 질문이
먼저 나온다(기획 3-8). 그래서 표기 규칙을 여기 한 곳에 둔다.
"""

from __future__ import annotations

from app.services.insight.decomposition import Cell, Target

TARGET_NAMES: dict[Target, str] = {Target.REVENUE: "매출", Target.CONVERSIONS: "전환수"}


def amount_text(amount: float, target: Target) -> str:
    """기여액 — 매출은 원 단위 정수, 전환수는 소수 한 자리(LMDI 기여는 소수가 된다)."""
    if target is Target.CONVERSIONS:
        value = round(amount, 1)
        return f"{value:+,.1f}건" if value else "0건"
    value = round(amount)
    return f"{value:+,}원" if value else "0원"


def total_text(value: float, target: Target) -> str:
    """기간 합계 — 부호 없이."""
    if target is Target.CONVERSIONS:
        return f"{value:,.1f}건".replace(".0건", "건")
    return f"{round(value):,}원"


def cell_name(cell: Cell) -> str:
    """ "네이버SA 노출 단가" — 매체와 요인 이름."""
    return f"{cell.media} {cell.label}"


def pp_text(ratio: float) -> str:
    """ROAS 증감(비율 1.0 = 100%) → "%p"."""
    return f"{ratio * 100:+,.1f}%p"


def pct_text(ratio: float) -> str:
    return f"{ratio * 100:,.0f}%"


# Jinja 템플릿에 그대로 넘기는 표기 함수들
TEMPLATE_HELPERS = {
    "amount_text": amount_text,
    "total_text": total_text,
    "cell_name": cell_name,
    "pp_text": pp_text,
    "pct_text": pct_text,
    "target_name": lambda target: TARGET_NAMES[target],
}
