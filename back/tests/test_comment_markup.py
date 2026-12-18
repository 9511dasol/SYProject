"""AI 코멘트 마크다운 → 블록 (comment_markup) 과 메일 렌더링.

코멘트 프롬프트가 마크다운이라 모델도 ## · - · 1. · ** 로 답한다. 메일·대시보드가 이를 글자
그대로 보여 "##"·"**" 가 고객사에 나가던 것을 고친다. 프론트 lib/commentMarkup.ts 와 같은 규칙.
"""

from app.services.comment_markup import Span, comment_blocks, spans
from app.services.report_builder_service import ReportBuilderService
from tests.test_report_builder_service import _sample_comparison

# 개발 DB 에 저장된 실제 코멘트 모양 (2026-11)
REAL = """## 1. 핵심 성과 요약
11월 총 광고비는 31,284,867원으로 전월 대비 13.75% 조정되었으나,
총 전환수(-22.25%)는 감소했습니다.

## 2. 추세 해석 및 주목할 매체
- **구글DA (효율 저하):** 광고비는 2개월 연속 증가했습니다.
- **네이버BS/SA (구조적 감소):** 두 매체 모두 감소했습니다.

## 3. 다음 달 제언
1. **구글DA 예산 축소:** 효율이 급락했습니다.
2. 네이버 검색 광고 최적화
"""


def _shape(blocks):
    return [(b.kind, ["".join(s.text for s in line) for line in b.lines]) for b in blocks]


def test_real_comment_shape():
    assert _shape(comment_blocks(REAL)) == [
        ("heading", ["1. 핵심 성과 요약"]),
        ("paragraph", ["11월 총 광고비는 31,284,867원으로 전월 대비 13.75% 조정되었으나,", "총 전환수(-22.25%)는 감소했습니다."]),
        ("heading", ["2. 추세 해석 및 주목할 매체"]),
        ("bullets", ["구글DA (효율 저하): 광고비는 2개월 연속 증가했습니다.", "네이버BS/SA (구조적 감소): 두 매체 모두 감소했습니다."]),
        ("heading", ["3. 다음 달 제언"]),
        ("numbers", ["구글DA 예산 축소: 효율이 급락했습니다.", "네이버 검색 광고 최적화"]),
    ]


def test_bold_spans_and_unpaired_markers_stay_as_text():
    assert spans("**굵게** 보통") == [Span("굵게", bold=True), Span(" 보통")]
    assert spans("2 ** 3 은 8") == [Span("2 ** 3 은 8")]
    assert spans("") == []


def test_numbered_list_keeps_its_first_number_and_list_kinds_do_not_merge():
    blocks = comment_blocks("3. 셋\n4. 넷\n- 점")
    assert [(b.kind, b.start) for b in blocks] == [("numbers", 3), ("bullets", 1)]


def test_wrapped_list_item_and_rules_and_empty_input():
    blocks = comment_blocks("- 첫 항목이\n  다음 줄로 이어짐\n\n---\n끝 문단")
    assert _shape(blocks) == [("bullets", ["첫 항목이 다음 줄로 이어짐"]), ("paragraph", ["끝 문단"])]
    assert comment_blocks(None) == [] and comment_blocks("  \n\n") == []


def test_plain_comment_without_markdown_is_one_paragraph_per_block():
    # 사람이 고쳐 쓴 평문 코멘트 — 예전과 같이 줄바꿈이 남는다
    assert _shape(comment_blocks("첫 줄\n둘째 줄\n\n새 문단")) == [
        ("paragraph", ["첫 줄", "둘째 줄"]),
        ("paragraph", ["새 문단"]),
    ]


def test_mail_renders_headings_lists_and_bold_without_markers():
    html = ReportBuilderService().build(_sample_comparison(), comment=REAL)

    assert "<h3>1. 핵심 성과 요약</h3>" in html
    assert "<li><strong>구글DA (효율 저하):</strong> 광고비는 2개월 연속 증가했습니다.</li>" in html
    assert '<ol start="1">' in html
    assert "조정되었으나,<br>총 전환수" in html
    assert "##" not in html and "**" not in html


def test_mail_still_escapes_html_inside_markdown():
    html = ReportBuilderService().build(
        _sample_comparison(), comment="## <script>x</script>\n- **<b>굵게</b>**"
    )
    assert "<script>x</script>" not in html and "<b>굵게</b>" not in html
    assert "&lt;script&gt;x&lt;/script&gt;" in html
    assert "<strong>&lt;b&gt;굵게&lt;/b&gt;</strong>" in html


# ── 적대적 검증에서 나온 경우 (2026-12-18) ──────────────────────────────────


def test_sentence_after_a_list_is_its_own_paragraph():
    """빈 줄 없이 목록 뒤에 온 결론 문장이 마지막 항목에 붙지 않는다 — 들여 쓴 줄만 이어짐."""
    assert _shape(comment_blocks("1. 광고비 증가\n2. 전환 감소\n위 두 요인으로 CPA가 상승했습니다.")) == [
        ("numbers", ["광고비 증가", "전환 감소"]),
        ("paragraph", ["위 두 요인으로 CPA가 상승했습니다."]),
    ]


def test_dates_quarters_and_negative_numbers_are_not_list_markers():
    """번호·부호가 사라지면 뜻이 바뀐다 — 숫자로 시작하는 내용은 목록으로 읽지 않는다."""
    for text in ("11. 1.~11. 30. 기간 동안 광고비는 3,128만 원입니다.", "3. 4분기 누적 광고비는 9,000만 원입니다.", "- 22.25% (1,234건 → 960건)"):
        assert _shape(comment_blocks(text)) == [("paragraph", [text])]
    assert _shape(comment_blocks("- 구글DA: 15% 감소")) == [("bullets", ["구글DA: 15% 감소"])]


def test_bold_across_a_wrapped_list_item_and_triple_asterisks():
    blocks = comment_blocks("- **구글DA (효율\n  저하):** 광고비 증가")
    assert blocks[0].lines == [[Span("구글DA (효율 저하):", bold=True), Span(" 광고비 증가")]]
    assert spans("***주의:*** 구글DA") == [Span("주의:", bold=True), Span(" 구글DA")]
    assert spans("**5 * 3**") == [Span("5 * 3", bold=True)]


def test_heading_closing_hashes_and_long_whitespace_do_not_stall():
    import time

    assert _shape(comment_blocks("## 제목 ##\n## C#")) == [("heading", ["제목"]), ("heading", ["C#"])]
    t = time.perf_counter()
    comment_blocks("# a" + " " * 50_000 + "b\n- x" + " \t" * 50_000 + "y\n" + "**" + "a" * 50_000)
    assert time.perf_counter() - t < 1.0
