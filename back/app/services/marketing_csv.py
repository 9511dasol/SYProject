"""마케팅 CSV 판독 — 매체가 내려주는 CSV 를 인코딩·형식에 맞게 읽고, 어떤 보고서인지
(네이버·카카오·구글 캠페인/전환, 단일 매체 일별) 판별하고, 파일명·제목 행에서 기간을
뽑는 순수 함수 모음. DB 와 KPI 계산은 모르며, MarketingService 가 이 함수들을 불러 쓴다.
"""

import io
import re
import pandas as pd

# (파일 바이트, 파일명) 튜플
FileEntry = tuple[bytes, str]


def _read_csv(content: bytes) -> pd.DataFrame:
    """CSV 형식·인코딩 자동 감지 후 파싱.

    네이버 보고서: 1행=보고서 제목(건너뜀), 2행=컬럼명
    그 외(카카오·구글 맞춤보고서 등): 1행=컬럼명
    구글 Ads 데이터 관리자 내보내기: UTF-16 BOM + 탭 구분자, 1행=제목·2행=기간·3행=컬럼명
    인코딩 우선순위: utf-8-sig → utf-8 → cp949 → euc-kr
    """
    # XLSX 바이너리 감지 (PK 시그니처)
    if content[:2] == b"PK":
        raise ValueError("Excel(.xlsx) 파일은 'Excel 불러오기' 탭을 이용해주세요.")

    # 구글 Ads 데이터 관리자 내보내기는 UTF-16(BOM)으로 저장되고 탭으로 구분되며,
    # 제목/기간 2줄을 건너뛴 3번째 줄이 실제 컬럼명이다. 다른 형식은 이 BOM을 쓰지 않으므로
    # 오탐 없이 분기 가능.
    if content[:2] in (b"\xff\xfe", b"\xfe\xff"):
        try:
            return pd.read_csv(io.BytesIO(content), encoding="utf-16", sep="\t", skiprows=2, header=0)
        except Exception as e:
            raise ValueError(f"CSV 파싱 실패: {e}")

    last_err: Exception = ValueError("알 수 없는 오류")
    for enc in ("utf-8-sig", "utf-8", "cp949", "euc-kr"):
        try:
            probe = pd.read_csv(io.BytesIO(content), nrows=0, encoding=enc)
            is_naver = "일별" not in probe.columns and "시작일" not in probe.columns
            return pd.read_csv(
                io.BytesIO(content),
                header=1 if is_naver else 0,
                encoding=enc,
            )
        except UnicodeDecodeError as e:
            last_err = e
            continue
        except Exception as e:
            last_err = e
            break
    raise ValueError(f"CSV 파싱 실패: {last_err}")


def _to_date(val) -> pd.Timestamp | None:
    """YYYY.MM.DD. / YYYY-MM-DD 양식 모두 파싱"""
    s = str(val).strip().rstrip(".")
    for fmt in ("%Y.%m.%d", "%Y-%m-%d"):
        try:
            return pd.to_datetime(s, format=fmt)
        except ValueError:
            continue
    return None


def _is_kakao(df: pd.DataFrame) -> bool:
    return "캠페인유형" not in df.columns and "시작일" in df.columns


def _is_google_campaign(df: pd.DataFrame) -> bool:
    """구글 Ads 데이터 관리자 '캠페인' 내보내기 판별 (일/캠페인 유형/노출수/클릭수/비용 계열)"""
    cols = set(df.columns)
    return {"일", "캠페인 유형", "노출수", "클릭수"} <= cols and any("비용" in c for c in cols)


# 구글 Ads 데이터 관리자는 계정·내보내기 설정에 따라 컬럼명이 조금씩 다르게 나온다.
# (전환수: "전환"/"전환수", 전환 가치: "모든 전환 가치"/"전환 가치" …)
# 이름 하나에만 의존하면 구글이 라벨을 바꾸는 순간 KeyError 로 업로드가 통째로 실패하므로
# — 실제로 "전환 가치" → "모든 전환 가치" 변경 때문에 전환 파일 업로드가 500이 났다 —
# 후보를 순서대로 찾아 쓴다.
_GOOGLE_CONV_COUNT_COLUMNS = ("전환", "전환수", "모든 전환", "모든 전환수")
_GOOGLE_CONV_VALUE_COLUMNS = ("모든 전환 가치", "전환 가치", "모든 전환값", "전환값")


def _pick_column(df: pd.DataFrame, candidates: tuple[str, ...]) -> str | None:
    """후보 컬럼명 중 df에 실제로 있는 첫 번째. 하나도 없으면 None."""
    return next((c for c in candidates if c in df.columns), None)


def _to_number(series: pd.Series) -> pd.Series:
    """'1,234.56' 처럼 천 단위 쉼표가 낀 컬럼 → 숫자 (변환 실패는 0)"""
    return pd.to_numeric(
        series.astype(str).str.replace(",", "", regex=False), errors="coerce"
    ).fillna(0)


def _is_google_conversion(df: pd.DataFrame) -> bool:
    """구글 Ads 데이터 관리자 '전환' 내보내기 판별 (일/캠페인 유형/전환 액션/전환수)"""
    return (
        {"일", "캠페인 유형", "전환 액션"} <= set(df.columns)
        and _pick_column(df, _GOOGLE_CONV_COUNT_COLUMNS) is not None
    )


def _is_conversion(df: pd.DataFrame) -> bool:
    """전환 데이터 판별 (네이버: 전환 유형 컬럼 / 구글: 전환 액션 컬럼)"""
    return "전환 유형" in df.columns or _is_google_conversion(df)


def _period_from_content(content: bytes) -> str | None:
    """CSV 제목/기간 행에서 기간(YY년 M월)을 추출.
    네이버: "(2026.06.01.~2026.06.12.)" / 구글 Ads: "2026년 6월 1일 - 2026년 6월 12일".
    구글 파일은 UTF-16이라 ASCII 바이트 사이에 널바이트가 끼어 raw 바이트 정규식으로는
    못 찾으므로, 실제 인코딩으로 디코딩한 뒤 탐색해야 한다."""
    if content[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text_ = content[:2000].decode("utf-16", errors="ignore")
    else:
        text_ = content[:2000].decode("utf-8", errors="ignore")

    m = re.search(r"\((20\d{2})\.(\d{2})\.\d{2}\.?~", text_)
    if m:
        return f"{int(m.group(1)) % 100}년 {int(m.group(2))}월"

    m = re.search(r"(20\d{2})년\s*(\d{1,2})월", text_)
    if m:
        return f"{int(m.group(1)) % 100}년 {int(m.group(2))}월"

    return None


# 파일명의 두 자리 연도로 인정할 범위(20xx). 날짜(MM.DD)의 월은 12 를 넘지 않으므로
# 하한을 20 으로 두면 "05.01" 같은 날짜가 연·월로 잘못 읽히지 않는다.
_PERIOD_MIN_YY = 20
_PERIOD_MAX_YY = 39


def period_from_file(filename: str, content: bytes | None = None) -> str | None:
    """파일명(우선)이나 CSV 제목/기간 행에서 기간(YY년 M월)을 찾는다. 못 찾으면 None."""
    # YYYYMMDD 형식 (예: 20260501) 우선 탐색
    m8 = re.search(r"20(\d{2})(\d{2})\d{2}", filename)
    if m8:
        return f"{int(m8.group(1))}년 {int(m8.group(2))}월"
    # YY.MM 또는 YY_MM 형식 (예: 26.05, 26_05)
    #
    # 경계를 \b 로 잡으면 밑줄과 한글이 모두 단어 문자라 "네이버_26.05.csv" 처럼
    # 흔한 이름에서 경계가 생기지 않아 매칭에 실패한다(docstring 이 지원한다고
    # 적어 둔 형태인데도). 숫자만 양옆에서 배제해 더 긴 숫자열 안을 자르는 것은 막는다.
    #
    # 다만 그것만으로는 "05.01~05.31" 같은 **날짜**도 연·월로 읽힌다. 연도 범위를
    # 함께 검사해 갈라낸다 — 날짜의 월은 12 를 넘지 않으므로 연도를 20 이상으로
    # 제한하면 MM.DD 와 겹칠 일이 없다. 걸러진 이름은 아래 CSV 제목행 탐색으로
    # 넘어가고, 그쪽이 파일명보다 신뢰도가 높다.
    for m2 in re.finditer(r"(?<!\d)(\d{2})[._](\d{2})(?!\d)", filename):
        year, month = int(m2.group(1)), int(m2.group(2))
        if _PERIOD_MIN_YY <= year <= _PERIOD_MAX_YY and 1 <= month <= 12:
            return f"{year}년 {month}월"
    # 파일명에서 못 찾으면 CSV 제목/기간 행에서 탐색 (네이버: "(2026.06.01.~...)",
    # 구글 Ads: "2026년 6월 1일 - ..."). UTF-16(구글) 파일은 ASCII 바이트 사이에
    # 널바이트가 끼어 raw 바이트 매칭이 불가능하므로 실제 인코딩으로 디코딩 후 탐색한다.
    if content is not None:
        return _period_from_content(content)
    return None


_SINGLE_MEDIA_COLUMNS = {"일별", "노출수", "클릭수", "총비용"}


def _is_single_media_daily(df: pd.DataFrame) -> bool:
    """캠페인유형 구분 없이 한 매체만 걸러서 내려받은 '일별' 리포트인지 판별.
    (예: 파워컨텐츠 단독 다운로드 — 일별/노출수/클릭수/총비용 4개 컬럼뿐)"""
    cols = set(df.columns)
    return _SINGLE_MEDIA_COLUMNS <= cols and "캠페인유형" not in cols
