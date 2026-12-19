"""매체별 일별 KPI 의 비율 지표(ctr·cpc·roas …) — 파일 하나일 때와 같은 라벨이 겹칠 때.

비율 지표는 합하면 안 되는 값이다. 같은 매체 라벨이 두 번 들어오면(카카오 보고서 +
네이버 파일의 미분류 캠페인, 같은 매체 파일 두 개 …) 노출·클릭·비용은 날짜별로 더하고
비율은 더한 값으로 다시 계산해야 한다. 예전에는 비율까지 더해서 CTR 이 두 배가 되곤 했다.

앞쪽은 파일 하나짜리 결과가 바뀌지 않는지 고정하고, 뒤쪽은 고친 동작을 본다.
"""

import pandas as pd
import pytest

from app.services.marketing_report import build_report
from app.services.marketing_service import MarketingService

# ── CSV 픽스처 ───────────────────────────────────────────────────────────────


def _naver(rows: list[list]) -> bytes:
    lines = ["다운로드 보고서 (2026.07.01.~2026.07.31.)", "일별,캠페인유형,노출수,클릭수,총비용"]
    lines += [",".join(map(str, r)) for r in rows]
    return ("\n".join(lines) + "\n").encode("utf-8-sig")


def _naver_conv(rows: list[list]) -> bytes:
    lines = ["전환 보고서 (2026.07.01.~2026.07.31.)", "일별,캠페인유형,전환 유형,총 전환수,총 전환매출액(원)"]
    lines += [",".join(map(str, r)) for r in rows]
    return ("\n".join(lines) + "\n").encode("utf-8-sig")


def _single(rows: list[list]) -> bytes:
    lines = ["파워컨텐츠 (2026.07.01.~2026.07.31.)", "일별,노출수,클릭수,총비용"]
    lines += [",".join(map(str, r)) for r in rows]
    return ("\n".join(lines) + "\n").encode("utf-8-sig")


def _kakao(rows: list[list]) -> bytes:
    lines = ["시작일,노출수,클릭수,비용"] + [",".join(map(str, r)) for r in rows]
    return ("\n".join(lines) + "\n").encode("utf-8-sig")


def _google(header: list[str], rows: list[list]) -> bytes:
    lines = ["(HM) weekly", "2026년 7월 1일 - 2026년 7월 31일", "\t".join(header)]
    lines += ["\t".join(map(str, r)) for r in rows]
    return ("\r\n".join(lines) + "\r\n").encode("utf-16")


_G_CAMP = ["일", "캠페인 유형", "캠페인", "광고그룹", "기기", "노출수", "클릭수", "비용(VAT포함)"]
_G_CONV = ["일", "캠페인 유형", "캠페인", "광고그룹", "기기", "전환 액션", "전환", "모든 전환 가치"]

KAKAO = _kakao([["2026-07-01", 1000, 50, 10000], ["2026-07-02", 0, 0, 0], ["2026-07-03", 400, 8, 3000]])
NAVER = _naver([
    ["2026.07.01.", "파워링크", 1000, 100, 50000],
    ["2026.07.02.", "파워링크", 500, 40, 20000],
    ["2026.07.01.", "브랜드검색/신제품검색", 300, 30, 9000],
    ["2026.07.01.", "쇼핑검색", 200, 10, 2000],   # 매핑에 없는 유형 → 카카오SA
    ["2026.07.03.", "쇼핑검색", 100, 0, 0],
])
NAVER_2 = _naver([["2026.07.02.", "파워링크", 700, 60, 30000], ["2026.07.04.", "파워링크", 10, 1, 500]])
NAVER_CONV = _naver_conv([
    ["2026.07.01.", "파워링크", "구매완료", 3, 90000],
    ["2026.07.02.", "파워링크", "회원가입", 2, 0],
    ["2026.07.02.", "파워링크", "신청 완료", 4, 0],
    ["2026.07.01.", "검색", "구매완료", 2, 7000],   # 네이버 전환의 '검색' → 구글SA
])
SINGLE = _single([["2026.07.01.", 100, 10, 1000], ["2026.07.02.", 50, 0, 0]])
GOOGLE = _google(_G_CAMP, [
    ["2026-07-01", "검색", "a", "b", "c", 797, 613, '"54,312.07"'],
    ["2026-07-02", "검색", "a", "b", "c", 100, 40, "1000.00"],
])
GOOGLE_CONV = _google(_G_CONV, [
    ["2026-07-01", "검색", "a", "b", "c", "인강구매완료", "63.30", '"19,138.62"'],
    ["2026-07-01", "검색", "a", "b", "c", "회원가입", "4.00", "4.00"],
    ["2026-07-03", "검색", "a", "b", "c", "설명회신청", "1.50", "0"],
])


class _RecordingRepo:
    """save_from_kpis 에 넘어온 인자를 붙잡아 두는 대역."""

    def __init__(self):
        self.calls: list[tuple] = []

    def save_from_kpis(self, media_kpis, media_authority=None, conv_authority=None):
        self.calls.append((media_kpis, media_authority, conv_authority))
        return 0, {}, ""


def _upload(*files: bytes) -> tuple[dict[str, pd.DataFrame], _RecordingRepo]:
    repo = _RecordingRepo()
    svc = MarketingService(repo)
    conv, media = svc._classify([(c, f"f{i}.csv") for i, c in enumerate(files)])
    return svc.process_and_analyze(conv, media)["media_kpis"], repo


def _dates(df: pd.DataFrame) -> list[str]:
    return [str(d)[:10] for d in df["date"]]


def _media_days(media_authority: dict) -> list[tuple[str, list[str]]]:
    """매체 권한(라벨 → 매체 파일이 다룬 날짜들) → 라벨 순서대로 (라벨, 정렬한 날짜 문자열)."""
    return [(label, sorted(str(d)[:10] for d in days)) for label, days in media_authority.items()]


# 파생 지표 컬럼 순서 — 네이버·구글·전환만 경로가 같은 _compute_kpi_ratios 를 쓴다
_RATIO_TAIL = [
    "total_conv", "total_conv_ex", "ctr", "cpc", "conv_rate", "conv_cost",
    "conv_rate_ex", "conv_cost_ex", "signup_rate", "purchase_rate", "roas",
    "revenue_per_purchase", "apply_rate",
]
_NO_CONV_COLUMNS = [
    "date", "impressions", "clicks", "cost", "signup", "purchase", "revenue",
    "total_conv", "apply", "ctr", "cpc", "conv_rate", "conv_cost", "roas",
]


# ── 파일 하나짜리 결과 (바뀌면 안 되는 부분) ─────────────────────────────────


def test_kakao_file_keeps_its_columns_and_ratios():
    daily = _upload(KAKAO)[0]["카카오SA"]

    assert list(daily.columns) == _NO_CONV_COLUMNS
    assert _dates(daily) == ["2026-07-01", "2026-07-02", "2026-07-03"]
    assert list(daily["impressions"]) == [1000, 0, 400]
    assert list(daily["ctr"]) == pytest.approx([0.05, 0.0, 0.02])
    assert list(daily["cpc"]) == pytest.approx([200.0, 0.0, 375.0])
    for col in ("signup", "purchase", "revenue", "total_conv", "apply", "conv_rate", "conv_cost"):
        assert list(daily[col]) == [0.0, 0.0, 0.0]


def test_naver_file_with_conversions_keeps_its_ratios():
    kpis = _upload(NAVER, NAVER_CONV)[0]
    sa = kpis["네이버SA"]

    assert list(sa.columns[:4]) == ["date", "impressions", "clicks", "cost"]
    assert list(sa.columns[-len(_RATIO_TAIL):]) == _RATIO_TAIL
    first, second = sa.iloc[0], sa.iloc[1]
    assert first["ctr"] == pytest.approx(0.1) and first["cpc"] == pytest.approx(500.0)
    assert first["roas"] == pytest.approx(90000 / 50000)
    assert first["revenue_per_purchase"] == pytest.approx(30000.0)
    assert second["total_conv"] == 6 and second["total_conv_ex"] == 2
    assert second["conv_rate"] == pytest.approx(6 / 40)
    assert second["conv_rate_ex"] == pytest.approx(2 / 40)
    assert second["conv_cost_ex"] == pytest.approx(20000 / 2)
    assert second["signup_rate"] == pytest.approx(2 / 40)
    assert first["purchase_rate"] == pytest.approx(3 / 100)
    assert second["apply_rate"] == pytest.approx(4 / 40)

    unknown = kpis["카카오SA"]   # 미분류 캠페인만으로 만든 카카오SA (카카오 파일 없음)
    assert list(unknown.columns) == _NO_CONV_COLUMNS
    assert list(unknown["ctr"]) == pytest.approx([0.05, 0.0])
    assert list(unknown["roas"]) == [0.0, 0.0]


def test_google_files_keep_their_ratios():
    daily = _upload(GOOGLE, GOOGLE_CONV)[0]["구글SA"]

    assert list(daily.columns) == [
        "date", "impressions", "clicks", "cost", "apply", "purchase", "signup", "revenue",
        *_RATIO_TAIL,
    ]
    first = daily.iloc[0]
    assert first["total_conv"] == pytest.approx(67.3)
    assert first["ctr"] == pytest.approx(613 / 797)
    assert first["roas"] == pytest.approx(19138.62 / 54312.07)
    assert daily.iloc[2]["total_conv"] == pytest.approx(1.5)   # 캠페인에 없는 날짜의 전환
    assert daily.iloc[2]["total_conv_ex"] == 0.0


def test_single_media_file_keeps_its_ratios():
    daily = _upload(SINGLE)[0]["네이버PSA"]

    assert list(daily.columns[-len(_RATIO_TAIL):]) == _RATIO_TAIL
    assert list(daily["ctr"]) == pytest.approx([0.1, 0.0])
    assert list(daily["cpc"]) == pytest.approx([100.0, 0.0])


def test_conversion_only_files_keep_their_ratios():
    naver_only = _upload(NAVER_CONV)[0]["네이버SA"]
    assert list(naver_only["revenue_per_purchase"]) == pytest.approx([30000.0, 0.0])
    assert list(naver_only["ctr"]) == [0.0, 0.0]

    google_only = _upload(GOOGLE_CONV)[0]["구글SA"]
    assert list(google_only["revenue_per_purchase"]) == pytest.approx([19138.62 / 63.3, 0.0])
    assert list(google_only["roas"]) == [0.0, 0.0]


def test_saved_counts_and_authorities_are_unchanged_for_a_merged_label():
    """DB 에는 비율 없이 개수 컬럼만 저장된다 — 같은 라벨이 겹쳐도 그 값은 날짜별 합이다."""
    _, repo = _upload(KAKAO, NAVER)

    (media_kpis, media_authority, conv_authority), = repo.calls
    kakao = media_kpis["카카오SA"]
    assert _dates(kakao) == ["2026-07-01", "2026-07-02", "2026-07-03"]
    assert list(kakao["impressions"]) == [1200, 0, 500]
    assert list(kakao["clicks"]) == [60, 0, 8]
    assert list(kakao["cost"]) == [12000, 0, 3000]
    for col in ("total_conv", "revenue", "signup", "purchase", "apply"):
        assert list(kakao[col]) == [0.0, 0.0, 0.0]
    assert _media_days(media_authority) == [
        ("카카오SA", ["2026-07-01", "2026-07-02", "2026-07-03"]),
        ("네이버SA", ["2026-07-01", "2026-07-02"]),
        ("네이버BS", ["2026-07-01"]),
    ]
    assert conv_authority == {"카카오SA": False, "네이버SA": False, "네이버BS": False}


# ── 카카오 ROAS ──────────────────────────────────────────────────────────────


def test_kakao_preview_rows_show_zero_roas():
    """매출이 없는 카카오는 미리보기 일별 행에서도 ROAS 0 (예전엔 비용/비용 = 100%)."""
    kpis = _upload(KAKAO)[0]

    report = build_report(kpis, "26년 7월")

    assert [row.roas for row in report.daily["카카오SA"]] == [0.0, 0.0, 0.0]
    assert report.by_media[0].roas == 0.0


# ── 같은 라벨이 겹칠 때 비율 다시 계산 ──────────────────────────────────────


def test_kakao_and_unknown_rows_on_the_same_day_recompute_ratios():
    kakao = _upload(KAKAO, NAVER)[0]["카카오SA"]

    first = kakao.iloc[0]   # 07-01: 카카오 1000/50/10000 + 미분류 200/10/2000
    assert first["ctr"] == pytest.approx(60 / 1200)
    assert first["cpc"] == pytest.approx(12000 / 60)
    assert first["roas"] == 0.0
    assert first["conv_rate"] == 0.0 and first["conv_cost"] == 0.0
    third = kakao.iloc[2]   # 07-03: 카카오 400/8/3000 + 미분류 100/0/0
    assert third["ctr"] == pytest.approx(8 / 500)
    assert third["cpc"] == pytest.approx(3000 / 8)
    assert list(kakao.columns) == _NO_CONV_COLUMNS   # 없던 비율 컬럼은 만들지 않는다


def test_two_files_with_the_same_label_on_overlapping_days_recompute_ratios():
    # 매체만 본다. 전환 파일이 같이 올라올 때 전환이 한 번만 더해지는지는
    # test_marketing_conversion_join.py 에서 본다.
    daily = _upload(NAVER, NAVER_2)[0]["네이버SA"]

    assert _dates(daily) == ["2026-07-01", "2026-07-02", "2026-07-04"]
    overlap = daily.iloc[1]   # 07-02: 500/40/20000 + 700/60/30000
    assert overlap["impressions"] == 1200 and overlap["clicks"] == 100
    assert overlap["ctr"] == pytest.approx(100 / 1200)
    assert overlap["cpc"] == pytest.approx(50000 / 100)
    # 겹치지 않는 날은 파일 하나일 때와 같다
    assert daily.iloc[0]["ctr"] == pytest.approx(0.1)
    assert daily.iloc[0]["cpc"] == pytest.approx(500.0)


def test_merged_day_with_revenue_recomputes_roas():
    """구글 캠페인·전환 + 네이버 '검색' 행·전환이 같은 날 구글SA 로 합쳐진다.
    각 매체 파일은 제 출처의 전환만 조인하므로 이 값이 실제 ROAS 다."""
    daily = _upload(_naver([["2026.07.01.", "검색", 100, 10, 7000]]), GOOGLE, GOOGLE_CONV, NAVER_CONV)[0]["구글SA"]

    first = daily.iloc[0]   # 07-01: 구글 797/613/54312.07·매출 19138.62 + 네이버 100/10/7000·매출 7000
    assert first["roas"] == pytest.approx((19138.62 + 7000) / (54312.07 + 7000))
    assert first["total_conv"] == pytest.approx(63.3 + 4 + 2)
    assert first["conv_rate"] == pytest.approx(69.3 / 623)
    assert first["conv_cost"] == pytest.approx(61312.07 / 69.3)


def test_conversion_only_frames_for_the_same_label_recompute_ratios():
    """네이버 전환의 '검색'과 구글 전환이 둘 다 구글SA 로 간다 — 전환만 경로에서도 합쳐진다."""
    daily = _upload(NAVER_CONV, GOOGLE_CONV)[0]["구글SA"]

    first = daily.iloc[0]   # 07-01: 구매 63.3 + 2, 매출 19138.62 + 7000
    assert first["purchase"] == pytest.approx(65.3)
    assert first["revenue_per_purchase"] == pytest.approx(26138.62 / 65.3)
