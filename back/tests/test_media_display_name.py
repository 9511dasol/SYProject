"""파워컨텐츠는 DB 에 '네이버PSA'로 저장되지만 AI 코멘트 프롬프트·리포트 메일·확인 질문에는
고객사가 아는 이름 '파워컨텐츠'로 나가야 한다(대시보드 화면과 같은 이름).

프롬프트에 '네이버PSA'가 들어가면 AI 가 코멘트에 그 이름을 그대로 쓰고, 그 코멘트가 대시보드와
고객사 메일에 실린다.
"""

import dataclasses
from datetime import date

from app.services.analysis_service import MediaComparison, MediaKPI, build_breakdown
from app.services.insight.change_start import ChangeStart
from app.services.insight.decomposition import Factor
from app.services.insight.wording import (
    change_history_hint,
    confirm_question,
    media_list,
    media_name,
)
from tests.test_change_factor_prompt_mail import CURR, PREV, _comparison, _mail, _prompt


def _psa(kpis: dict[str, MediaKPI]) -> dict[str, MediaKPI]:
    """네이버SA 를 네이버PSA 로 바꿔 단 같은 수치."""
    return {
        ("네이버PSA" if k == "네이버SA" else k): dataclasses.replace(
            v, campaign_type="네이버PSA" if k == "네이버SA" else k
        )
        for k, v in kpis.items()
    }


USUAL = frozenset({"네이버PSA", "카카오SA", "당근DA"})


def _psa_comparison(**kw):
    b = build_breakdown(_psa(PREV), _psa(CURR), USUAL)
    row = MediaComparison(
        campaign_type="네이버PSA",
        curr=_psa(CURR)["네이버PSA"],
        prev=_psa(PREV)["네이버PSA"],
    )
    return _comparison(breakdown=b, by_media=[row], **kw)


def test_media_name_maps_only_known_keys():
    assert media_name("네이버PSA") == "파워컨텐츠"
    assert media_name("네이버SA") == "네이버SA"
    assert media_list(["카카오SA", "네이버PSA"]) == "카카오SA, 파워컨텐츠"


def test_prompt_uses_display_name():
    prompt = _prompt(_psa_comparison())

    assert "네이버PSA" not in prompt
    assert "### 파워컨텐츠" in prompt  # 매체별 상세 제목
    assert "| 파워컨텐츠 " in prompt  # 변동 요인 표


def test_prompt_not_collected_list_uses_display_name():
    prev = {k: dataclasses.replace(v, revenue=0) for k, v in _psa(PREV).items()}
    b = build_breakdown(prev, _psa(CURR), USUAL)
    prompt = _prompt(_comparison(breakdown=b))

    assert "매출 미수집 매체: 파워컨텐츠, 카카오SA" in prompt
    assert "네이버PSA" not in prompt


def test_mail_uses_display_name():
    mail = _mail(_psa_comparison())

    assert "네이버PSA" not in mail
    assert "<strong>파워컨텐츠</strong>" in mail


def test_confirm_question_uses_display_name_but_hint_keeps_naver():
    st = ChangeStart(day=date(2026, 9, 28), before=0.0446, after=0.0079)

    assert "파워컨텐츠 캠페인" in confirm_question("네이버PSA", Factor.CTR, st)
    # 변경 이력 안내는 키로 매체사를 고른다 — 이름이 바뀌어도 네이버 안내가 나와야 한다
    assert change_history_hint("네이버PSA") == change_history_hint("네이버SA")
