"""매체(노출·클릭·비용) 권한은 (라벨, 날짜)마다 정해진다.

파일을 나눠 올릴 때 이번 업로드에 없는 쪽 값은 DB 에 저장된 값을 지킨다(_has_media/_has_conv).
예전에는 매체 권한이 라벨 단위라, 구글 전환을 캠페인 날짜에 outer 조인해 생긴 '전환만 있는
날'(노출·클릭·비용 = 0)도 매체 권한을 가졌다 — 예전 업로드로 저장된 그날 노출·클릭·비용이
0으로 덮였다. 지금은 그 라벨을 그 날짜에 실제로 다룬 매체 파일이 있을 때만 매체 권한이 있다.

전환 권한은 그대로 라벨 단위다 — 네이버·구글 전환 내보내기는 전환이 0인 날을 빼고 주므로,
매체가 있는 날에 전환 행이 없으면 그날 전환은 정말 0이다.

앞쪽은 모든 행에 매체가 있는 업로드에서 저장 입력이 바뀌지 않는지 고정하고, 뒤쪽은 고친
동작을 실제 UPSERT(SQLite)로 본다.
"""

import pandas as pd
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.pool import StaticPool

from app.models.company_model import Company
from app.models.marketing_model import MarketingData
from app.repositories import marketing_repo
from app.repositories.marketing_repo import MarketingRepository
from app.services.marketing_service import MarketingService
from tests.test_marketing_kpi_ratios import (
    _G_CAMP,
    _G_CONV,
    GOOGLE,
    GOOGLE_CONV,
    KAKAO,
    NAVER,
    NAVER_2,
    NAVER_CONV,
    SINGLE,
    _google,
    _naver,
    _naver_conv,
)

# 예전 업로드로 저장해 둘 구글 캠페인 — 07-01 과 07-03 (07-03 은 이번 캠페인 파일에 없는 날)
GOOGLE_EARLIER = _google(_G_CAMP, [
    ["2026-07-01", "검색", "a", "b", "c", 5, 4, "300.00"],
    ["2026-07-03", "검색", "a", "b", "c", 70, 7, "700.00"],
])


def _process(*files: bytes) -> dict:
    svc = MarketingService(MarketingRepository(None, 1))
    conv, media = svc._classify([(c, f"f{i}.csv") for i, c in enumerate(files)])
    return svc.process_and_analyze(conv, media)


# ── 저장 입력 — _upsert 에 넘어가는 행의 권한 표시 ────────────────────────────


@pytest.fixture
def upsert_rows(monkeypatch):
    """_upsert 에 넘어간 행을 (라벨, 날짜, _has_media, _has_conv) 로 붙잡는다 (DB 없이)."""
    calls: list[pd.DataFrame] = []

    def fake_upsert(self, db_df):
        calls.append(db_df.copy())
        return len(db_df), {}, ""

    monkeypatch.setattr(MarketingRepository, "_upsert", fake_upsert)

    def rows(*files: bytes) -> list[tuple]:
        calls.clear()
        _process(*files)
        (db_df,) = calls
        return [
            (r["campaign_type"], str(r["report_date"]), bool(r["_has_media"]), bool(r["_has_conv"]))
            for r in db_df.to_dict("records")
        ]

    return rows


def test_naver_media_with_conversions_marks_every_media_row(upsert_rows):
    assert upsert_rows(NAVER, NAVER_CONV) == [
        ("네이버SA", "2026-07-01", True, True),
        ("네이버SA", "2026-07-02", True, True),
        ("네이버BS", "2026-07-01", True, True),
        ("카카오SA", "2026-07-01", True, False),
        ("카카오SA", "2026-07-03", True, False),
        ("구글SA", "2026-07-01", False, True),   # 네이버 '검색' 전환만 — 매체 없음
    ]


def test_google_conversions_on_media_days_only_keep_media_authority(upsert_rows):
    conv_on_media_days = _google(
        _G_CONV,
        [["2026-07-02", "검색", "a", "b", "c", "회원가입", "1.00", "1.00"]],
    )
    assert upsert_rows(GOOGLE, conv_on_media_days) == [
        ("구글SA", "2026-07-01", True, True),
        ("구글SA", "2026-07-02", True, True),
    ]


def test_media_without_conversion_files(upsert_rows):
    assert upsert_rows(KAKAO, NAVER_2, SINGLE) == [
        ("카카오SA", "2026-07-01", True, False),
        ("카카오SA", "2026-07-02", True, False),
        ("카카오SA", "2026-07-03", True, False),
        ("네이버SA", "2026-07-02", True, False),
        ("네이버SA", "2026-07-04", True, False),
        ("네이버PSA", "2026-07-01", True, False),
        ("네이버PSA", "2026-07-02", True, False),
    ]


def test_conversion_only_upload_has_no_media_authority(upsert_rows):
    assert upsert_rows(NAVER_CONV, GOOGLE_CONV) == [
        ("구글SA", "2026-07-01", False, True),
        ("구글SA", "2026-07-03", False, True),
        ("네이버SA", "2026-07-01", False, True),
        ("네이버SA", "2026-07-02", False, True),
    ]


def test_google_conversion_day_without_campaign_row_has_no_media_authority(upsert_rows):
    """07-03 은 구글 전환 파일에만 있다 — 노출·클릭·비용은 이번 업로드가 모른다."""
    assert upsert_rows(GOOGLE, GOOGLE_CONV) == [
        ("구글SA", "2026-07-01", True, True),
        ("구글SA", "2026-07-02", True, True),
        ("구글SA", "2026-07-03", False, True),
    ]


def test_google_label_media_dates_come_from_naver_search_rows_and_google_file(upsert_rows):
    """구글SA 는 네이버 '검색' 행과 구글 파일이 같이 채운다 — 어느 쪽이든 다룬 날이면 매체 권한."""
    naver_search = _naver([["2026.07.04.", "검색", 100, 10, 7000]])
    assert upsert_rows(naver_search, GOOGLE, GOOGLE_CONV) == [
        ("구글SA", "2026-07-01", True, True),
        ("구글SA", "2026-07-02", True, True),
        ("구글SA", "2026-07-03", False, True),
        ("구글SA", "2026-07-04", True, True),
    ]


def test_empty_google_campaign_file_joins_google_conversions_once(upsert_rows):
    """데이터 행이 없는 구글 캠페인 파일(예: 쉬던 기간)도 매체 파일이다 — 매체 날짜는 비어도
    구글 전환은 그 파일 쪽에서 이미 조인했으므로 전환만 있는 표를 한 번 더 더하면 안 된다."""
    files = (_google(_G_CAMP, []), GOOGLE_CONV)
    g = _process(*files)["media_kpis"]["구글SA"]

    assert list(g["signup"]) == [4, 0]
    assert list(g["apply"]) == [0, 1.5]
    assert upsert_rows(*files) == [
        ("구글SA", "2026-07-01", False, True),
        ("구글SA", "2026-07-03", False, True),
    ]


# ── 실제 UPSERT ──────────────────────────────────────────────────────────────


@pytest.fixture
def db(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    Company.__table__.create(engine)
    MarketingData.__table__.create(engine)
    monkeypatch.setattr(marketing_repo, "engine", engine)
    monkeypatch.setattr(marketing_repo, "_save_undo_snapshot", lambda undo_id, rows, company_id: None)
    try:
        yield engine
    finally:
        engine.dispose()


def _stored(engine) -> dict[str, tuple]:
    """구글SA 행 — 날짜 → (노출, 클릭, 비용, 신청, 회원가입)."""
    with engine.begin() as conn:
        rows = conn.execute(
            text(
                "SELECT report_date, impressions, clicks, cost, apply, signup FROM marketing_data "
                "WHERE campaign_type = '구글SA' ORDER BY report_date"
            )
        ).fetchall()
    return {str(r[0])[:10]: tuple(r[1:]) for r in rows}


def test_stored_media_survive_a_conversion_only_day(db):
    _process(GOOGLE_EARLIER)
    _process(GOOGLE, GOOGLE_CONV)

    assert _stored(db) == {
        "2026-07-01": (797, 613, pytest.approx(54_312.07), 0.0, 4.0),   # 이번 매체로 덮는다
        "2026-07-02": (100, 40, 1_000.0, 0.0, 0.0),
        "2026-07-03": (70, 7, 700.0, 1.5, 0.0),   # 매체는 지키고 전환만 새로 쓴다
    }


def test_conversion_only_day_without_stored_media_is_written_with_zero_media(db):
    _process(GOOGLE, GOOGLE_CONV)

    assert _stored(db)["2026-07-03"] == (0, 0, 0.0, 1.5, 0.0)


def test_upload_preview_still_shows_zero_media_on_that_day(db):
    """미리보기·엑셀은 이번 업로드로 계산한 표라 그날 매체는 0 이다 (DB 에는 저장된 값이 남는다).
    전환만 올린 업로드와 같은 동작이다."""
    _process(GOOGLE_EARLIER)
    g = _process(GOOGLE, GOOGLE_CONV)["media_kpis"]["구글SA"]

    assert list(g["impressions"]) == [797, 100, 0]
    assert list(g["apply"]) == [0, 0, 1.5]
    assert _stored(db)["2026-07-03"][:3] == (70, 7, 700.0)


def test_conversion_only_upload_still_keeps_stored_media(db):
    _process(GOOGLE_EARLIER)
    _process(GOOGLE_CONV)

    stored = _stored(db)
    assert stored["2026-07-01"] == (5, 4, 300.0, 0.0, 4.0)
    assert stored["2026-07-03"] == (70, 7, 700.0, 1.5, 0.0)


def test_naver_conversions_on_media_days_still_overwrite_stored_conversions(db):
    """전환 권한은 라벨 단위 그대로 — 전환 행이 없는 매체 날의 전환은 0 으로 덮는다."""
    _process(NAVER, NAVER_CONV)
    _process(NAVER, _naver_conv([["2026.07.01.", "파워링크", "구매완료", 1, 100]]))

    with db.begin() as conn:
        rows = conn.execute(
            text(
                "SELECT report_date, impressions, signup, apply FROM marketing_data "
                "WHERE campaign_type = '네이버SA' ORDER BY report_date"
            )
        ).fetchall()
    assert [(str(r[0])[:10], r[1], r[2], r[3]) for r in rows] == [
        ("2026-07-01", 1000, 0.0, 0.0),
        ("2026-07-02", 500, 0.0, 0.0),   # 예전 회원가입 2·신청 4 → 0
    ]
