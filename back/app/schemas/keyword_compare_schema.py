"""키워드 비교 응답 계약.

예전에는 라우터가 `-> dict` 로 열려 있어 OpenAPI 에 응답 모양이 실리지 않았고,
프런트는 같은 구조를 손으로 적어 두고 있었다. 백엔드가 키 이름 하나를 바꿔도
화면은 모른 채 지나가다가 런타임에 빈 값으로 드러나는 구조였다.

여기서 모양을 고정하면 프런트 타입이 이 정의에서 생성되므로, 어긋나는 순간
타입 검사에서 걸린다.
"""

from typing import Annotated, Literal

from pydantic import BaseModel, Field

# 전기 대비 변화 — 서비스의 _row_status 와 같은 값이어야 한다.
RowStatus = Literal["new", "gone", "up", "down", "same"]


class CompareRow(BaseModel):
    campaign_type: str
    device: str
    keyword: str
    conv_type: str
    curr_conv: float
    curr_amount: float
    prev_conv: float
    prev_amount: float
    diff_conv: float
    diff_amount: float
    status: RowStatus


class SheetSummary(BaseModel):
    total_curr_conv: float
    total_curr_amount: float
    total_prev_conv: float
    total_prev_amount: float
    diff_conv: float
    diff_amount: float
    count_up: int
    count_down: int
    count_new: int
    count_gone: int
    count_same: int


class CompareSheet(BaseModel):
    name: str
    period: str
    rows: list[CompareRow]
    summary: SheetSummary
    # 화면 필터용 선택지 — 행에 실제로 등장한 값만 담는다.
    campaign_types: list[str]
    devices: list[str]
    conv_types: list[str]


class SkippedSheet(BaseModel):
    name: str
    reason: str = Field(description="건너뛴 이유 — 화면이 그대로 보여 준다")


class CompareResult(BaseModel):
    sheets: list[CompareSheet]
    # 해석하지 못한 시트 — 조용히 빼면 사용자는 누락을 알 수 없다.
    skipped_sheets: list[SkippedSheet]


# ── 리포트 메일에 싣는 요약 ───────────────────────────────────────────────────
#
# 키워드 성과 비교 결과는 서버에 저장되지 않는다(업로드한 파일을 그 자리에서 해석해
# 돌려줄 뿐이다). 그래서 리포트 메일에 실으려면 화면이 **요약**을 만들어 함께 보낸다.
#
# 원본 행 전체가 아니라 요약만 받는 이유: 메일 한 통에 수천 행을 넣을 수 없고, 받는
# 사람에게 필요한 것은 "무엇이 크게 늘고 빠졌나"다. 값은 사용자 브라우저에서 오므로
# 길이·개수 상한과 유한한 숫자만 받는다 — 템플릿은 autoescape 로 그린다.

# 무한대·NaN 은 JSON 으로 오지도 않지만, 오더라도 메일에 "inf" 가 찍히지 않게 막는다.
FiniteFloat = Annotated[float, Field(allow_inf_nan=False)]
ShortText = Annotated[str, Field(max_length=200)]

KEYWORD_MAIL_MAX_ROWS = 10


class KeywordMailRow(BaseModel):
    keyword: ShortText
    curr_conv: FiniteFloat
    prev_conv: FiniteFloat
    diff_conv: FiniteFloat
    diff_amount: FiniteFloat


class KeywordMailSection(BaseModel):
    """리포트 메일의 '키워드 성과 비교' 구역 — 화면이 비교 결과에서 만들어 보낸다."""

    source_file: ShortText = Field(description="분석한 원본 파일 이름")
    sheet_name: ShortText = ""
    period: ShortText = ""
    total_curr_conv: FiniteFloat
    total_prev_conv: FiniteFloat
    total_curr_amount: FiniteFloat
    total_prev_amount: FiniteFloat
    count_up: int = Field(ge=0)
    count_down: int = Field(ge=0)
    count_new: int = Field(ge=0)
    count_gone: int = Field(ge=0)
    # 키워드 단위로 합산한 전환수 증감 상위 — 화면의 '증감 상위 키워드' 그래프와 같다.
    top_gains: list[KeywordMailRow] = Field(default_factory=list, max_length=KEYWORD_MAIL_MAX_ROWS)
    top_losses: list[KeywordMailRow] = Field(default_factory=list, max_length=KEYWORD_MAIL_MAX_ROWS)

    @property
    def diff_conv(self) -> float:
        return self.total_curr_conv - self.total_prev_conv

    @property
    def diff_amount(self) -> float:
        return self.total_curr_amount - self.total_prev_amount
