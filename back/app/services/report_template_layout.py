"""월간 리포트 엑셀 템플릿(app/assets/report_template.xlsx)의 시트 이름·행·열 좌표 표.

excel_service 가 템플릿에 값을 채울 때 쓰는 좌표와 컬럼 대응표를 한곳에 모아 둔다.
값을 계산하거나 파일을 여는 코드는 없고, 템플릿 레이아웃이 바뀌면 이 파일을 고친다.

시트 구조 (각 매체 시트 공통):
  col A   : 빈 스페이서
  col B   : 날짜
  row 7   : 컬럼 헤더
  row 8   : 전년동월  ┐ 같은 레이아웃. RAW 칸만 채우면
  row 9   : 전월      ┤ CTR·전환율 등 파생 지표는 템플릿 수식이 계산한다
  row 10  : 당월      ┘ (= 22행 TOTAL 참조)
  row 20  : ■ {매체명} 섹션 제목
  row 21  : 컬럼 헤더
  row 22  : TOTAL 집계 행
  row 23+ : 일별 RAW 데이터 (row 23 = 해당 월 1일)

매체 시트는 9장이다 — 기존 5종(네이버SA·네이버BS·카카오SA·구글SA·파워컨텐츠)에
DA 3종(구글DA·카카오DA·기타DA)이 더해졌다. DA 시트는
`scripts/add_da_sheets_to_template` 가 네이버SA 레이아웃을 복사해 만들고, summary 의
교차시트 합계 수식에도 함께 엮는다.

summary 의 ■ 매체별 예산 구간(21~30행)은 DA 를 **행으로 끼워 넣지 않는다.** 행을
삽입하면 코멘트 병합(B32:W65)과 일별 구간 첫 행(70)이 밀리고, 그 좌표는 이 파일과
excel_reader_service·reset_report_template 세 곳에 상수로 박혀 있다(읽는 쪽은 고객사가
보내 주는 기존 레이아웃 파일도 같은 좌표로 파싱한다). 대신 원래 비어 있던 29·30행에
`DA total` · `TOTAL (SA+DA)` 합계 행을 세웠다. 예산 금액(D열) 자체는 DB
(`marketing_period_meta.media_budgets`)에 DA 가 없으므로 5종만 채운다.
"""

# 템플릿 시트 이름의 기간 자리표시자 — reset_report_template.py 와 같은 값이어야 한다.
PLACEHOLDER = "PERIOD"

SHEET_PREFIX: dict[str, str] = {
    "네이버SA":  "네이버SA",
    "네이버BS":  "네이버BS",
    "카카오SA":  "카카오SA",
    "구글SA":    "구글SA",
    "네이버PSA": "파워컨텐츠",  # DB 레이블 → 템플릿 시트 접두어 (기존 템플릿 호환)
    # DA(디스플레이·배너·영상) — 대행사 주간 리포트 양식으로 들어오는 매체.
    # 시트는 scripts/add_da_sheets_to_template 가 네이버SA 레이아웃을 복사해 만든다.
    "구글DA":    "구글DA",
    "카카오DA":  "카카오DA",
    "기타DA":    "기타DA",
}

SUMMARY_PREFIX = "summary"

DATA_ROW = 23   # row 23 = 해당 월 1일 (고정 오프셋)
YOY_ROW = 8     # 전년동월
PREV_ROW = 9    # 전월


# (kpi_field, col_number) — RAW 값 컬럼만 포함, 수식 컬럼 제외
# 네이버SA / 구글SA: 총전환수·전환율 등은 수식이므로 제외; 회원가입·구매완료·구매매출·신청만 입력
_NAVER_SA_COLS: list[tuple[str, int]] = [
    ("impressions",  3),   # 노출
    ("clicks",       4),   # 클릭
    ("cost",         7),   # 광고비(vat+)
    ("signup",      14),   # 회원가입
    ("purchase",    16),   # 구매완료
    ("revenue",     18),   # 구매매출
    ("apply",       21),   # 설명회신청
]

# 네이버BS: col7 광고비 = SUM(X:Y) 수식 → 원시 비용을 col24(브검PC)에 입력
# (col25 브검MO 는 DB에 구분이 없어 비워 둔다)
_NAVER_BS_COLS: list[tuple[str, int]] = [
    ("impressions",  3),
    ("clicks",       4),
    ("cost",        24),   # 브검PC (총비용 전부 — MO 구분 없음)
    ("signup",      14),
    ("purchase",    16),
    ("revenue",     18),
    ("apply",       21),
]

_KAKAO_SA_COLS: list[tuple[str, int]] = [
    ("impressions",  3),
    ("clicks",       4),
    ("cost",         7),
    ("signup",      11),   # 회원가입
    ("purchase",    13),   # 구매완료
    ("revenue",     15),   # 구매매출
]

# 네이버PSA(파워컨텐츠): 총전환수는 RAW 값 (수식 아님)
_POWER_COLS: list[tuple[str, int]] = [
    ("impressions",  3),
    ("clicks",       4),
    ("cost",         7),
    ("total_conv",   9),   # 총전환수 (RAW)
    ("signup",      12),
    ("purchase",    14),
    ("revenue",     16),
]

_GOOGLE_SA_COLS: list[tuple[str, int]] = [
    ("impressions",  3),
    ("clicks",       4),
    ("cost",         7),
    ("signup",      15),
    ("purchase",    17),
    ("revenue",     19),
    ("apply",       22),
]

_SHEET_COLS: dict[str, list[tuple[str, int]]] = {
    "네이버SA":  _NAVER_SA_COLS,
    "네이버BS":  _NAVER_BS_COLS,
    "카카오SA":  _KAKAO_SA_COLS,
    "네이버PSA": _POWER_COLS,
    "구글SA":    _GOOGLE_SA_COLS,
    # DA 시트는 네이버SA 시트를 복사해 만들었으므로 컬럼 구성이 같다.
    # 총전환수 칸이 =SUM(N,P,U) = 회원가입+구매완료+설명회신청 인데, 실측에서 DA의
    # 총전환수가 이 합과 정확히 일치한다(2026-11: 320+1,427+210 = 1,957).
    "구글DA":    _NAVER_SA_COLS,
    "카카오DA":  _NAVER_SA_COLS,
    "기타DA":    _NAVER_SA_COLS,
}


# 전년동월(8행)·전월(9행) 컬럼 — (field, col_number).
#
# 이 두 행은 당월(10행)과 레이아웃이 같고, 당월이 "=C22" 로 끌어오는 칸만 값이 필요하다.
# 나머지(CTR·전환율·markup 광고비 …)는 템플릿 수식이 같은 행 안에서 계산한다.
#
# field 의 "+" 는 합산을 뜻한다 — 총전환수를 당월 수식과 같은 정의로 맞추기 위함이다.
# (카카오 = 회원가입+구매완료, 구글 = 회원가입+구매완료+설명회신청, 파워 = DB 총전환수)
_AGGREGATE_COLS: dict[str, list[tuple[str, int]]] = {
    "네이버SA": _NAVER_SA_COLS,
    # 네이버BS 는 일별 표(_NAVER_BS_COLS, cost=24열)와 달리 집계 행에서는 광고비가
    # 7열이다 — 여기를 _NAVER_BS_COLS 로 바꾸면 안 된다.
    "네이버BS": _NAVER_SA_COLS,
    "카카오SA": [
        ("impressions", 3), ("clicks", 4), ("cost", 7), ("signup+purchase", 8),
        ("signup", 11), ("purchase", 13), ("revenue", 15),
    ],
    "구글SA": [
        ("impressions", 3), ("clicks", 4), ("cost", 7), ("signup+purchase+apply", 9),
        ("signup", 15), ("purchase", 17), ("revenue", 19), ("apply", 22),
    ],
    "네이버PSA": [
        ("impressions", 3), ("clicks", 4), ("cost", 7), ("conversions", 9),
        ("signup", 12), ("purchase", 14), ("revenue", 16),
    ],
    # DA 3종 — 네이버SA 레이아웃. 총전환수(8열)는 템플릿 수식이 계산한다.
    "구글DA": _NAVER_SA_COLS,
    "카카오DA": _NAVER_SA_COLS,
    "기타DA": _NAVER_SA_COLS,
}


# ── summary 시트 좌표 ─────────────────────────────────────────────────────
SUMMARY_END_DATE_CELL = "B1"    # 기간 종료일 (= 다음 달 1일). 잔여일수 계산의 기준
SUMMARY_BASE_DATE_CELL = "D1"   # 기준일. 원래 =TODAY() 였다 (excel_service._base_date 주석 참고)
SUMMARY_MONTH_DAYS_CELL = "D3"
SUMMARY_COMMENT_CELL = "B32"

SUMMARY_YOY_DATE_ROW = 7    # 전년동월
PREV_MONTH_ROW = 8          # 전월
SUMMARY_CURR_DATE_ROW = 9   # 당월
SUMMARY_DAILY_ROW = 70      # 일별 구간 첫 행 (= 그 달 1일)
SUMMARY_DAILY_SLOTS = 31    # 70~100행. 짧은 달은 남는 칸을 비운다

_PREV_COL_MARKUP = 8  # 광고비(vat, markup) — DB에 markup 정보가 없어 비워 둔다

# ■ 매체별 예산 구간의 매체별 행 (D열 = 총합(vat,markup))
#
# DA 3종은 여기 없다 — 예산(계약 금액)이 DB에 없기 때문이다. 29행 `DA total` 은
# 예산이 아니라 DA 시트 실적을 집계하는 수식 행이고, 30행 `TOTAL (SA+DA)` 는
# 28행+29행이다. 둘 다 템플릿 수식이라 excel_service 가 값을 쓰지 않는다.
SUMMARY_BUDGET_COL = 4
SUMMARY_BUDGET_ROWS: dict[str, int] = {
    "네이버SA":  21,
    "카카오SA":  22,
    "구글SA":    23,
    "네이버BS":  25,
    "네이버PSA": 27,
}
