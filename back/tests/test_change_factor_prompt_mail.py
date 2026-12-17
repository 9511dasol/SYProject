"""변동 요인을 코멘트 프롬프트(A4·A15)와 리포트 메일(A5)에 싣는다.

- 프롬프트에 "변동 요인" 표가 붙고, 작성 지침이 "기여도 순서대로·표에 없는 이유 금지"로 바뀐다.
- 이유는 추측하지 말고 "확인이 필요합니다"로 남기라는 지침이 들어간다.
- 메일에는 끌어내린 요인 3 · 받쳐 준 요인 2 구역이 붙고, 금액 표기가 프롬프트와 같다.
- 분해가 없는 비교(비교 달 데이터 없음)는 프롬프트가 예전과 글자 하나까지 같다 —
  그래야 그런 기간의 저장된 코멘트 캐시가 쓸데없이 무효가 되지 않는다.
"""

import dataclasses
import re

import pytest

from app.services.analysis_service import MediaKPI, PeriodComparison, build_breakdown
from app.services.comment_service import CommentService
from app.services.insight.decomposition import Target
from app.services.insight.wording import amount_text, total_text
from app.services.report_builder_service import ReportBuilderService

PREV = {
    "네이버SA": MediaKPI(
        "네이버SA",
        impressions=2_000_000,
        clicks=40_000,
        cost=10_000_000,
        conversions=800,
        revenue=80_000_000,
    ),
    "카카오SA": MediaKPI(
        "카카오SA",
        impressions=500_000,
        clicks=5_000,
        cost=2_000_000,
        conversions=100,
        revenue=9_000_000,
    ),
}
CURR = {
    "네이버SA": MediaKPI(
        "네이버SA",
        impressions=1_500_000,
        clicks=33_000,
        cost=9_000_000,
        conversions=700,
        revenue=66_000_000,
    ),
    "당근DA": MediaKPI(
        "당근DA",
        impressions=300_000,
        clicks=3_000,
        cost=1_000_000,
        conversions=40,
        revenue=3_000_000,
    ),
}
USUAL = frozenset({"네이버SA", "카카오SA", "당근DA"})


class _NoLLM:
    def generate_with_usage(self, prompt):
        raise AssertionError("LLM 을 부르면 안 된다")


def _comparison(**kw) -> PeriodComparison:
    base = PeriodComparison(
        curr_year=2026,
        curr_month=10,
        prev_year=2026,
        prev_month=9,
        curr_cost=10_000_000,
        prev_cost=12_000_000,
        curr_conversions=740,
        prev_conversions=900,
        curr_revenue=69_000_000,
        prev_revenue=89_000_000,
    )
    return dataclasses.replace(base, **kw)


def _prompt(c: PeriodComparison) -> str:
    return CommentService(_NoLLM()).build_prompt(c)


def _mail(c: PeriodComparison) -> str:
    return ReportBuilderService().build(c, comment="코멘트")


@pytest.fixture
def breakdown():
    return build_breakdown(PREV, CURR, USUAL)


# ── 프롬프트 (A4·A15) ────────────────────────────────────────────────────────


def test_prompt_lists_factors_in_contribution_order(breakdown):
    prompt = _prompt(_comparison(breakdown=breakdown))
    d = breakdown.decomposition

    assert "## 변동 요인" in prompt
    assert "89,000,000원 → 69,000,000원 (-20,000,000원)" in prompt
    rows = re.findall(
        r"^\| 끌어내린 요인 \| (\d) \| (.+?) \| (.+?) \| (.+?) \|$", prompt, re.M
    )
    assert [(name, amount) for _, name, amount, _ in rows] == [
        (f"{c.media} {c.label}", amount_text(c.amount, d.target)) for c in d.drags()
    ]
    assert rows[1][1] == "카카오SA 중단 매체"
    assert len(re.findall(r"^\| 받쳐 준 요인 \|", prompt, re.M)) == 2
    # 마크다운 표는 앞에 빈 줄이 있어야 표로 읽힌다
    assert "\n\n| 구분 | 순위 | 요인 | 기여액 | 변화 시작 |" in prompt
    assert "배분 효과" in prompt and "효율 효과" in prompt


def test_prompt_guidance_follows_contributions_and_forbids_guessing_reasons(breakdown):
    prompt = _prompt(_comparison(breakdown=breakdown))

    assert "기여도 순서대로" in prompt
    assert "표에 없는 요인을 이유로 들지 마세요" in prompt
    assert "확인이 필요합니다" in prompt
    assert "원인 가설" not in prompt


def test_prompt_carries_yoy_factors_separately(breakdown):
    yoy = build_breakdown(CURR, CURR, USUAL)  # 변화 없음
    prompt = _prompt(
        _comparison(
            breakdown=breakdown,
            yoy_breakdown=yoy,
            has_yoy=True,
            yoy_year=2025,
            yoy_month=10,
        )
    )

    assert "### 전월 대비" in prompt
    assert "### 전년 동월 대비" in prompt
    assert "2025년 10월 → 2026년 10월 매출: 69,000,000원 → 69,000,000원 (0원)" in prompt


def test_prompt_says_conversions_when_revenue_was_not_collected():
    prev = {k: dataclasses.replace(v, revenue=0) for k, v in PREV.items()}
    b = build_breakdown(prev, CURR, USUAL)
    prompt = _prompt(_comparison(breakdown=b))

    assert b.decomposition.target is Target.CONVERSIONS
    assert "매출 데이터가 없어 전환수 기준으로" in prompt
    assert "매출 미수집 매체: 네이버SA, 카카오SA" in prompt
    assert "900건 → 740건 (-160.0건)" in prompt
    assert "ROAS" not in prompt.split("## 변동 요인")[1].split("## 매체별 상세")[0]


def test_prompt_without_breakdown_keeps_old_guidance():
    prompt = _prompt(_comparison())

    assert "## 변동 요인" not in prompt
    assert "원인 가설" in prompt
    assert "확인이 필요합니다" not in prompt


# ── 메일 (A5) ────────────────────────────────────────────────────────────────


def test_mail_shows_top_factors_with_same_amounts_as_prompt(breakdown):
    c = _comparison(breakdown=breakdown)
    html, prompt = _mail(c), _prompt(c)
    d = breakdown.decomposition

    assert "전월 대비 변화가 큰 요인" in html
    for cell in [*d.drags(), *d.supports()]:
        text = amount_text(cell.amount, d.target)
        assert text in html and text in prompt
    assert html.index("끌어내린 요인") < html.index("받쳐 준 요인")
    assert total_text(d.prev_total, d.target) in html
    assert "확인이 필요합니다" in html


def test_mail_section_is_absent_without_breakdown():
    assert "변화가 큰 요인" not in _mail(_comparison())


def test_mail_escapes_media_names(breakdown):
    evil = {"<b>x</b>": PREV["네이버SA"]}
    b = build_breakdown(evil, {"<b>x</b>": CURR["네이버SA"]}, frozenset({"<b>x</b>"}))
    html = _mail(_comparison(breakdown=b))

    assert "<b>x</b>" not in html
    assert "&lt;b&gt;x&lt;/b&gt;" in html


def test_mail_names_the_actual_month_when_prev_is_substituted(breakdown):
    html = _mail(_comparison(breakdown=breakdown, prev_is_exact=False, prev_month=8))
    assert "2026년 8월 대비 변화가 큰 요인" in html


# ── 표기 ────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "amount, target, expected",
    [
        (-8_954_643.4, Target.REVENUE, "-8,954,643원"),
        (1_120_000, Target.REVENUE, "+1,120,000원"),
        (0.3, Target.REVENUE, "0원"),
        (-28.33, Target.CONVERSIONS, "-28.3건"),
        (0.04, Target.CONVERSIONS, "0건"),
    ],
)
def test_amount_text(amount, target, expected):
    assert amount_text(amount, target) == expected


def test_change_start_reaches_prompt_and_mail_with_same_text(breakdown):
    from datetime import date

    from app.services.insight.change_start import ChangeStart
    from app.services.insight.wording import change_start_text

    top = breakdown.decomposition.drags()[0]
    st = ChangeStart(day=date(2026, 9, 28), before=0.0446, after=0.0079)
    b = dataclasses.replace(breakdown, change_starts={(top.media, top.factor): st})
    c = _comparison(breakdown=b)
    text = change_start_text(top.factor, st)

    assert f"| {text} |" in _prompt(c)
    assert text in _mail(c)
    assert "날짜 전후를 찾아보세요" in _mail(c)


def test_amounts_round_half_up_like_the_screen():
    """화면(decomposition.ts)은 Math.round — .5 는 위로. 파이썬 round 는 짝수 쪽(2.5 → 2)이라 1원 갈렸다."""
    assert amount_text(2.5, Target.REVENUE) == "+3원"
    assert amount_text(-2.5, Target.REVENUE) == "-2원"  # Math.round(-2.5) == -2
    assert amount_text(1_120_000.5, Target.REVENUE) == "+1,120,001원"
    assert amount_text(0.25, Target.CONVERSIONS) == "+0.3건"
    assert total_text(88_999_999.5, Target.REVENUE) == "89,000,000원"
    assert total_text(12.25, Target.CONVERSIONS) == "12.3건"  # 화면 toLocaleString 과 같게
    assert total_text(740.0, Target.CONVERSIONS) == "740건"
