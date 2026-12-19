"""전환 데이터는 출처마다 한 번만 조인돼야 한다 — 매체 파일이 몇 개든.

예전에는 매체 파일마다 전환을 조인한 뒤 같은 라벨끼리 더해서, 같은 출처의 매체
파일이 둘이면(네이버 계정 두 개, 기간을 나눠 받은 구글 캠페인 파일, 파워컨텐츠 단독
파일 + 여러 캠페인 파일의 파워컨텐츠 행 …) 같은 전환이 파일 수만큼 더해졌다.
그 값이 그대로 DB 에 저장됐다.

앞쪽은 매체 파일이 출처마다 하나일 때 결과가 바뀌지 않는지 고정하고, 뒤쪽은 고친
동작을 본다. 출처가 다른 전환(네이버 '검색' 전환 + 구글 전환 → 구글SA)은 중복이
아니라서 계속 더해야 한다.
"""

import pytest

from app.services.marketing_service import MarketingService
from tests.test_marketing_kpi_ratios import (
    _G_CAMP,
    GOOGLE,
    GOOGLE_CONV,
    KAKAO,
    NAVER,
    NAVER_2,
    NAVER_CONV,
    SINGLE,
    _dates,
    _media_days,
    _RecordingRepo,
    _google,
    _naver,
    _naver_conv,
    _upload,
)

# 파워컨텐츠 전환 — 단독 파일(SINGLE)과 여러 캠페인 파일의 파워컨텐츠 행이 같이 받는다
PSA_CONV = _naver_conv([
    ["2026.07.01.", "파워컨텐츠", "구매완료", 2, 40000],
    ["2026.07.02.", "파워컨텐츠", "회원가입", 1, 0],
])
NAVER_WITH_PSA = _naver([
    ["2026.07.01.", "파워링크", 1000, 100, 50000],
    ["2026.07.01.", "파워컨텐츠", 30, 3, 600],
])
# 같은 구글 캠페인을 기간을 나눠 두 파일로 받은 경우 (07-01 / 07-02)
GOOGLE_FIRST = _google(_G_CAMP, [["2026-07-01", "검색", "a", "b", "c", 797, 613, '"54,312.07"']])
GOOGLE_SECOND = _google(_G_CAMP, [["2026-07-02", "검색", "a", "b", "c", 100, 40, "1000.00"]])


def _saved(*files: bytes):
    """save_from_kpis 에 넘어간 (media_kpis, media_authority, conv_authority)."""
    _, repo = _upload(*files)
    (call,) = repo.calls
    return call


# ── 매체 파일이 출처마다 하나일 때 (바뀌면 안 되는 부분) ─────────────────────


def test_one_naver_file_joins_each_campaign_types_conversions():
    media_kpis, media_authority, conv_authority = _saved(NAVER, NAVER_CONV)

    sa = media_kpis["네이버SA"]
    assert _dates(sa) == ["2026-07-01", "2026-07-02"]
    assert list(sa["purchase"]) == [3, 0]
    assert list(sa["signup"]) == [0, 2]
    assert list(sa["apply"]) == [0, 4]
    assert list(sa["revenue"]) == [90000, 0]
    assert list(media_kpis["네이버BS"]["total_conv"]) == [0.0]   # 브랜드검색 전환 없음
    # 네이버 전환의 '검색'은 이 파일에 '검색' 행이 없어 전환만 구글SA 로 들어간다
    assert list(media_kpis["구글SA"]["purchase"]) == [2]
    # 라벨 순서는 리포트·엑셀의 매체 순서다 — 파일 안에서 처음 나온 순서, 전환만 라벨은 맨 뒤
    assert list(media_kpis) == ["네이버SA", "네이버BS", "카카오SA", "구글SA"]
    assert _media_days(media_authority) == [
        ("네이버SA", ["2026-07-01", "2026-07-02"]),
        ("네이버BS", ["2026-07-01"]),
        ("카카오SA", ["2026-07-01", "2026-07-03"]),
        ("구글SA", []),   # 전환만 받은 라벨 — 매체 권한 없음
    ]
    assert list(conv_authority.items()) == [
        ("네이버SA", True), ("네이버BS", True), ("카카오SA", False), ("구글SA", True),
    ]


def test_single_media_file_joins_power_content_conversions():
    media_kpis, media_authority, conv_authority = _saved(SINGLE, PSA_CONV)

    psa = media_kpis["네이버PSA"]
    assert _dates(psa) == ["2026-07-01", "2026-07-02"]
    assert list(psa["purchase"]) == [2, 0]
    assert list(psa["signup"]) == [0, 1]
    assert list(psa["revenue"]) == [40000, 0]
    assert psa.iloc[0]["roas"] == pytest.approx(40000 / 1000)
    assert _media_days(media_authority) == [("네이버PSA", ["2026-07-01", "2026-07-02"])]
    assert conv_authority == {"네이버PSA": True}


def test_one_google_campaign_file_outer_joins_its_conversions():
    media_kpis, media_authority, conv_authority = _saved(GOOGLE, GOOGLE_CONV)

    g = media_kpis["구글SA"]
    assert _dates(g) == ["2026-07-01", "2026-07-02", "2026-07-03"]
    assert list(g["purchase"]) == pytest.approx([63.3, 0, 0])
    assert list(g["signup"]) == pytest.approx([4, 0, 0])
    assert list(g["apply"]) == pytest.approx([0, 0, 1.5])
    assert list(g["revenue"]) == pytest.approx([19138.62, 0, 0])
    assert list(g["impressions"]) == [797, 100, 0]   # 07-03 은 전환만 있는 날
    # 그래서 07-03 은 매체 권한이 없다 — 저장할 때 DB 의 노출·클릭·비용을 지킨다
    assert _media_days(media_authority) == [("구글SA", ["2026-07-01", "2026-07-02"])]
    assert conv_authority == {"구글SA": True}


def test_naver_search_rows_and_google_file_both_add_their_own_conversions():
    """출처가 다른 두 전환이 같은 라벨(구글SA)에 들어간다 — 중복이 아니라 합이다."""
    naver_search = _naver([["2026.07.01.", "검색", 100, 10, 7000]])
    media_kpis, media_authority, conv_authority = _saved(naver_search, GOOGLE, GOOGLE_CONV, NAVER_CONV)

    g = media_kpis["구글SA"]
    assert _dates(g) == ["2026-07-01", "2026-07-02", "2026-07-03"]
    assert list(g["purchase"]) == pytest.approx([63.3 + 2, 0, 0])
    assert list(g["revenue"]) == pytest.approx([19138.62 + 7000, 0, 0])
    assert list(g["impressions"]) == [897, 100, 0]
    assert dict(_media_days(media_authority))["구글SA"] == ["2026-07-01", "2026-07-02"]
    assert conv_authority["구글SA"] is True
    # 먼저 나온 출처(네이버 '검색')의 표가 앞이라, 그 표의 전환 피벗 컬럼이 비용 바로 뒤에 온다
    assert list(g.columns[:6]) == [
        "date", "impressions", "clicks", "cost", "총 전환매출액(원)_구매완료", "총 전환수_구매완료",
    ]


def test_conversion_only_upload_keeps_its_authorities():
    media_kpis, media_authority, conv_authority = _saved(NAVER_CONV, GOOGLE_CONV)

    assert set(media_kpis) == {"네이버SA", "구글SA"}
    assert list(media_kpis["네이버SA"]["purchase"]) == [3, 0]
    assert _media_days(media_authority) == [("구글SA", []), ("네이버SA", [])]
    assert conv_authority == {"구글SA": True, "네이버SA": True}


def test_kakao_and_naver_media_without_conversions_still_sum_media():
    media_kpis, media_authority, conv_authority = _saved(KAKAO, NAVER, NAVER_2)

    sa = media_kpis["네이버SA"]
    assert _dates(sa) == ["2026-07-01", "2026-07-02", "2026-07-04"]
    assert list(sa["impressions"]) == [1000, 1200, 10]
    assert list(sa["cost"]) == [50000, 50000, 500]
    assert list(sa["total_conv"]) == [0.0, 0.0, 0.0]
    assert list(media_kpis["카카오SA"]["impressions"]) == [1200, 0, 500]
    # 카카오 파일이 먼저 올라왔으니 카카오SA 가 맨 앞이다 (라벨 순서 = 리포트의 매체 순서)
    assert list(media_kpis) == ["카카오SA", "네이버SA", "네이버BS"]
    assert list(conv_authority.items()) == [("카카오SA", False), ("네이버SA", False), ("네이버BS", False)]
    assert _media_days(media_authority) == [
        ("카카오SA", ["2026-07-01", "2026-07-02", "2026-07-03"]),
        ("네이버SA", ["2026-07-01", "2026-07-02", "2026-07-04"]),
        ("네이버BS", ["2026-07-01"]),
    ]


# ── 같은 출처의 매체 파일이 여럿일 때 전환은 한 번만 ──────────────────────────


def test_two_naver_files_sharing_a_day_count_its_conversions_once():
    media_kpis, _, conv_authority = _saved(NAVER, NAVER_2, NAVER_CONV)

    sa = media_kpis["네이버SA"]
    assert _dates(sa) == ["2026-07-01", "2026-07-02", "2026-07-04"]
    assert list(sa["impressions"]) == [1000, 1200, 10]   # 매체는 계속 더한다
    assert list(sa["purchase"]) == [3, 0, 0]
    assert list(sa["signup"]) == [0, 2, 0]     # 예전엔 4
    assert list(sa["apply"]) == [0, 4, 0]      # 예전엔 8
    assert list(sa["revenue"]) == [90000, 0, 0]
    overlap = sa.iloc[1]   # 07-02: 클릭 40 + 60, 비용 20000 + 30000, 전환 6
    assert overlap["total_conv"] == 6 and overlap["total_conv_ex"] == 2
    assert overlap["conv_rate"] == pytest.approx(6 / 100)
    assert overlap["conv_cost"] == pytest.approx(50000 / 6)
    assert overlap["apply_rate"] == pytest.approx(4 / 100)
    assert conv_authority["네이버SA"] is True


def test_google_campaign_split_by_dates_counts_each_days_conversions_once():
    media_kpis, _, _ = _saved(GOOGLE_FIRST, GOOGLE_SECOND, GOOGLE_CONV)

    g = media_kpis["구글SA"]
    assert _dates(g) == ["2026-07-01", "2026-07-02", "2026-07-03"]
    assert list(g["impressions"]) == [797, 100, 0]
    assert list(g["purchase"]) == pytest.approx([63.3, 0, 0])     # 예전엔 126.6
    assert list(g["signup"]) == pytest.approx([4, 0, 0])
    assert list(g["apply"]) == pytest.approx([0, 0, 1.5])         # 매체 없는 날도 한 번
    assert list(g["revenue"]) == pytest.approx([19138.62, 0, 0])
    first = g.iloc[0]
    assert first["roas"] == pytest.approx(19138.62 / 54312.07)
    assert first["conv_rate"] == pytest.approx(67.3 / 613)


def test_power_content_from_two_kinds_of_file_counts_conversions_once():
    """파워컨텐츠 단독 파일 + 여러 캠페인 파일의 파워컨텐츠 행 → 둘 다 네이버PSA."""
    media_kpis, _, _ = _saved(SINGLE, NAVER_WITH_PSA, PSA_CONV)

    psa = media_kpis["네이버PSA"]
    assert _dates(psa) == ["2026-07-01", "2026-07-02"]
    assert list(psa["impressions"]) == [130, 50]
    assert list(psa["purchase"]) == [2, 0]      # 예전엔 4
    assert list(psa["signup"]) == [0, 1]
    assert list(psa["revenue"]) == [40000, 0]   # 예전엔 80000
    assert psa.iloc[0]["roas"] == pytest.approx(40000 / 1600)
    assert psa.iloc[0]["purchase_rate"] == pytest.approx(2 / 13)


def test_saved_conversions_are_counted_once():
    """DB 에 저장되는 전환·매출 개수도 한 번씩이다."""
    media_kpis, _, _ = _saved(NAVER, NAVER_2, NAVER_CONV, GOOGLE_FIRST, GOOGLE_SECOND, GOOGLE_CONV)

    sa, g = media_kpis["네이버SA"], media_kpis["구글SA"]
    assert list(sa["total_conv"]) == [3, 6, 0]
    assert list(sa["revenue"]) == [90000, 0, 0]
    # 구글SA 는 구글 전환만이다 — 네이버 '검색' 전환이 빠지는 이유는 아래 테스트 참고
    assert list(g["total_conv"]) == pytest.approx([67.3, 0, 1.5])
    assert list(g["revenue"]) == pytest.approx([19138.62, 0, 0])


def test_naver_search_conversions_without_search_media_are_dropped_when_google_media_exists():
    """지금 동작을 기록해 둔다 (바람직한 동작은 아니다).

    네이버 '검색' 매체 행이 없으면 네이버 '검색' 전환(07-01 구매 2건·7000원)은 매체에
    조인되지 않고, 전환만 경로도 구글SA 가 매체 권한이 있는 라벨이라 건너뛴다 → 버려진다.
    이 손실을 고치면 이 테스트도 같이 바꾼다."""
    media_kpis, _, _ = _saved(GOOGLE, GOOGLE_CONV, NAVER_CONV)

    g = media_kpis["구글SA"]
    assert list(g["purchase"]) == pytest.approx([63.3, 0, 0])
    assert list(g["revenue"]) == pytest.approx([19138.62, 0, 0])


# ── 기간(period) — 마지막 매체 파일, 매체가 없으면 첫 전환 파일 ──────────────────


def _period(conv_files, media_files) -> str:
    svc = MarketingService(_RecordingRepo())
    return svc.process_and_analyze(conv_files, media_files)["period"]


def test_period_comes_from_the_last_media_file():
    media = [(NAVER, "naver_20260701.csv"), (NAVER_2, "naver_20260801.csv")]
    assert _period([(NAVER_CONV, "conv_20260901.csv")], media) == "26년 8월"


def test_period_comes_from_the_first_conversion_file_without_media():
    conv = [(NAVER_CONV, "conv_20260901.csv"), (GOOGLE_CONV, "conv_20261001.csv")]
    assert _period(conv, []) == "26년 9월"
