"""리포트 메일의 '키워드 성과 비교' 구역.

약속:
- 화면이 실어 보낸 요약이 있을 때만 구역이 생긴다(없으면 리포트는 예전과 같다).
- 글자는 사용자가 올린 파일에서 오므로 HTML 로 해석되지 않는다(autoescape).
- 미리보기와 발송이 같은 요약을 같은 방식으로 그린다.
- 요약의 크기·숫자는 서버가 한 번 더 막는다(행 수 상한, 길이 상한, 유한한 숫자).
"""

import pytest
from pydantic import ValidationError

from app.schemas.keyword_compare_schema import (
    KEYWORD_MAIL_MAX_ROWS,
    KeywordMailRow,
    KeywordMailSection,
)
from app.services.report_builder_service import ReportBuilderService
from tests.test_ai_usage_logging import TestReportOrchestratorLogsUsage
from tests.test_report_builder_service import _sample_comparison


def _row(keyword="가방", curr=30, prev=21, amount=270000) -> KeywordMailRow:
    return KeywordMailRow(
        keyword=keyword, curr_conv=curr, prev_conv=prev, diff_conv=curr - prev, diff_amount=amount
    )


def _section(**overrides) -> KeywordMailSection:
    data = dict(
        source_file="11월_키워드.xlsx",
        sheet_name="11월",
        period="2026.10.01.~2026.10.31. → 2026.11.01.~2026.11.30.",
        total_curr_conv=1236,
        total_prev_conv=1249,
        total_curr_amount=40_788_000,
        total_prev_amount=38_719_000,
        count_up=10,
        count_down=12,
        count_new=1,
        count_gone=2,
        top_gains=[_row("가방", 30, 21, 270000)],
        top_losses=[_row("신발", 5, 21, -480000)],
    )
    data.update(overrides)
    return KeywordMailSection(**data)


# ── 렌더링 ────────────────────────────────────────────────────────────────────


def test_section_is_omitted_when_not_provided():
    html = ReportBuilderService().build(_sample_comparison(), comment="코멘트")
    assert "키워드 성과 비교" not in html


def test_section_renders_source_totals_and_rows():
    html = ReportBuilderService().build(
        _sample_comparison(), comment="코멘트", keyword_section=_section()
    )
    assert "키워드 성과 비교" in html
    # 어느 파일 기준인지 밝힌다 — DB 실적과 섞어 읽지 않게
    assert "11월_키워드.xlsx" in html
    assert "1,236건" in html and "이전 1,249건" in html
    assert "▼ 13건" in html                      # 1236 - 1249
    assert "40,788,000원" in html and "▲ 2,069,000원" in html
    assert "<strong>가방</strong>" in html and "21 → 30" in html and "▲ 9" in html
    assert "<strong>신발</strong>" in html and "▼ 16" in html and "-480,000원" in html


def test_fractional_conversions_keep_one_decimal():
    html = ReportBuilderService().build(
        _sample_comparison(),
        comment="코멘트",
        keyword_section=_section(total_curr_conv=10.5, total_prev_conv=10, top_gains=[], top_losses=[]),
    )
    assert "10.5건" in html and "▲ 0.5건" in html


def test_keyword_text_is_escaped():
    """키워드는 남의 광고 계정에서 온 글자다 — 메일 HTML 로 해석되면 안 된다."""
    html = ReportBuilderService().build(
        _sample_comparison(),
        comment="코멘트",
        keyword_section=_section(
            source_file='<img src=x onerror="alert(1)">.xlsx',
            top_gains=[_row("<script>alert(1)</script>")],
        ),
    )
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;" in html
    assert "<img src=x" not in html


# ── 입력 검증 ─────────────────────────────────────────────────────────────────


def test_rejects_too_many_rows():
    with pytest.raises(ValidationError):
        _section(top_gains=[_row(f"k{i}") for i in range(KEYWORD_MAIL_MAX_ROWS + 1)])


def test_rejects_overlong_text():
    with pytest.raises(ValidationError):
        _section(source_file="x" * 201)


def test_rejects_non_finite_numbers():
    with pytest.raises(ValidationError):
        _section(total_curr_amount=float("inf"))


def test_rejects_negative_counts():
    with pytest.raises(ValidationError):
        _section(count_up=-1)


# ── 미리보기·발송이 같은 요약을 넘긴다 ────────────────────────────────────────


def test_preview_and_run_pass_the_section_to_the_builder(mocker):
    mocker.patch("app.services.report_orchestrator.log_ai_usage")
    orch = TestReportOrchestratorLogsUsage._orchestrator(mocker)
    orch.builder.build.return_value = "<html/>"
    section = _section()

    orch.preview(2026, 11, 2026, 10, keyword_section=section)
    assert orch.builder.build.call_args.kwargs["keyword_section"] is section

    orch.run(2026, 11, 2026, 10, ["to@example.com"], keyword_section=section)
    assert orch.builder.build.call_args.kwargs["keyword_section"] is section


def test_run_without_section_stays_as_before(mocker):
    """월간 자동 발송·관리자 재발송은 요약 없이 부른다 — 예전과 똑같이 나가야 한다."""
    mocker.patch("app.services.report_orchestrator.log_ai_usage")
    orch = TestReportOrchestratorLogsUsage._orchestrator(mocker)
    orch.builder.build.return_value = "<html/>"

    orch.run(2026, 11, 2026, 10, ["to@example.com"])
    assert orch.builder.build.call_args.kwargs["keyword_section"] is None


def test_preview_and_run_render_the_same_sections(mocker):
    """미리보기는 실제로 나갈 메일과 같아야 한다 — 예전에는 순위 현황이 미리보기에만 빠졌다."""
    mocker.patch("app.services.report_orchestrator.log_ai_usage")
    orch = TestReportOrchestratorLogsUsage._orchestrator(mocker)
    rank = object()                       # 순위 현황(내용은 빌더가 그린다)
    orch._rank_section.return_value = rank
    orch.builder.build.return_value = "<html/>"
    section = _section()

    orch.preview(2026, 11, 2026, 10, keyword_section=section)
    preview_call = orch.builder.build.call_args
    orch.run(2026, 11, 2026, 10, ["to@example.com"], keyword_section=section)
    run_call = orch.builder.build.call_args

    assert preview_call.kwargs["rank_section"] is rank
    assert preview_call == run_call


def test_preview_survives_rank_section_failure(mocker):
    """순위 한 조각이 실패해도 미리보기는 나와야 한다(발송과 같은 규칙)."""
    from app.services.report_orchestrator import ReportOrchestrator

    mocker.patch("app.services.report_orchestrator.log_ai_usage")
    orch = TestReportOrchestratorLogsUsage._orchestrator(mocker)
    # 헬퍼가 끊어 둔 것을 되돌려 실제 _rank_section 을 타게 하고, 그 안의 생성만 터뜨린다
    orch._rank_section = ReportOrchestrator._rank_section.__get__(orch)
    mocker.patch("app.services.report_orchestrator.SessionLocal")
    mocker.patch(
        "app.services.report_orchestrator.build_rank_section",
        side_effect=RuntimeError("naver down"),
    )
    orch.builder.build.return_value = "<html/>"

    assert orch.preview(2026, 11, 2026, 10)["html"] == "<html/>"
    assert orch.builder.build.call_args.kwargs["rank_section"] is None
