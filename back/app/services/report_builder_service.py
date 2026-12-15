from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from app.schemas.keyword_compare_schema import KeywordMailSection
from app.services.analysis_service import PeriodComparison
from app.services.insight.wording import TEMPLATE_HELPERS
from app.services.rank.formatting import device_label, rank_label

_TEMPLATE_DIR = Path(__file__).parent.parent / "templates"


class ReportBuilderService:
    def __init__(self, template_dir: Path = _TEMPLATE_DIR):
        self._env = Environment(
            loader=FileSystemLoader(str(template_dir)),
            autoescape=True,
            trim_blocks=True,
            lstrip_blocks=True,
        )

    def build(
        self,
        comparison: PeriodComparison,
        comment: str,
        rank_section=None,
        keyword_section: KeywordMailSection | None = None,
    ) -> str:
        """rank_section·keyword_section 은 선택이다 — 없으면 그 구역을 그리지 않고
        리포트는 예전과 똑같이 나간다.

        keyword_section 은 사용자가 '키워드 성과 비교'에서 직접 실어 보낸 요약이다.
        글자는 업로드한 파일에서 왔으므로 autoescape 가 그대로 지킨다."""
        template = self._env.get_template("email/report.html")
        return template.render(
            c=comparison,
            comment=comment,
            rank=rank_section,
            kw=keyword_section,
            device_label=device_label,
            rank_label=rank_label,
            num=_num,
            signed=_signed,
            **TEMPLATE_HELPERS,
        )


def _num(value: float) -> str:
    """전환수·금액 표기 — 정수면 천 단위 구분, 소수면 한 자리까지(전환수는 소수가 있다)."""
    if float(value).is_integer():
        return f"{int(value):,}"
    return f"{value:,.1f}"


def _signed(value: float) -> str:
    """증감 표기 — 0 은 '-'(변화 없음), 양수는 '+'."""
    if value == 0:
        return "-"
    return f"+{_num(value)}" if value > 0 else f"-{_num(abs(value))}"
