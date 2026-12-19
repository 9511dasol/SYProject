"""analysis_service 순수 계산 로직 테스트.

DB 접근(_query_kpis)은 monkeypatch 로 대체해 compare()의 집계·변화율 로직만 검증한다.
"""

import pytest

from app.services import analysis_service
from app.services.analysis_service import (
    AnalysisService,
    MediaKPI,
    _safe_div,
    _safe_pct,
    _trend,
)


@pytest.fixture(autouse=True)
def _no_revenue_history(monkeypatch):
    """compare()가 읽는 '평소 매출 매체' 이력도 DB 대신 빈 값으로 둔다."""
    monkeypatch.setattr(analysis_service, "_query_monthly_revenue", lambda _db, _cid, _end: {})
    monkeypatch.setattr(analysis_service, "_query_daily", lambda *_args: {})


class TestSafePct:
    @pytest.mark.parametrize(
        "new, old, expected",
        [
            (150, 100, 50.0),    # 50% 증가
            (50, 100, -50.0),    # 50% 감소
            (100, 100, 0.0),     # 변화 없음
            (5, 0, 0.0),         # 0 제수 → 0 (ZeroDivision 방지)
            (0, 0, 0.0),
            (133, 100, 33.0),
        ],
    )
    def test_safe_pct(self, new, old, expected):
        assert _safe_pct(new, old) == expected

    def test_safe_pct_rounds_to_2dp(self):
        assert _safe_pct(1, 3) == round((1 - 3) / 3 * 100, 2)


class TestSafeDiv:
    @pytest.mark.parametrize(
        "num, den, expected",
        [
            (1, 4, 0.25),
            (1, 3, 0.3333),   # 4자리 반올림
            (5, 0, 0.0),      # 0 제수 → 0
            (0, 10, 0.0),
            (50, 1000, 0.05),
        ],
    )
    def test_safe_div(self, num, den, expected):
        assert _safe_div(num, den) == expected


class TestCompare:
    def test_compare_aggregates_and_computes_changes(self, monkeypatch):
        curr = {
            "네이버SA": MediaKPI("네이버SA", cost=200.0, conversions=20, revenue=2000.0),
            "카카오SA": MediaKPI("카카오SA", cost=100.0, conversions=5, revenue=500.0),
        }
        prev = {
            "네이버SA": MediaKPI("네이버SA", cost=100.0, conversions=10, revenue=1000.0),
            # 카카오SA 는 전월에 없음 → curr 에만 존재(신규 매체)
        }

        def fake_query(_db, year, month, _company_id):
            return curr if (year, month) == (2026, 6) else prev

        monkeypatch.setattr(analysis_service, "_query_kpis", fake_query)

        result = AnalysisService(None, 1).compare(2026, 6, 2026, 5)

        # 전체 합계
        assert result.curr_cost == 300.0
        assert result.prev_cost == 100.0
        assert result.curr_conversions == 25
        assert result.prev_conversions == 10
        assert result.curr_revenue == 2500.0
        assert result.prev_revenue == 1000.0

        # 전체 변화율
        assert result.cost_chg == 200.0   # 100 → 300
        assert result.conv_chg == 150.0   # 10 → 25
        assert result.revenue_chg == 150.0

        # 매체별: 두 기간 매체의 합집합, 정렬됨
        types = [m.campaign_type for m in result.by_media]
        assert types == sorted(["네이버SA", "카카오SA"])

        naver = next(m for m in result.by_media if m.campaign_type == "네이버SA")
        assert naver.cost_chg == 100.0  # 100 → 200

        # prev 에 없던 카카오SA 는 prev KPI 가 0 → 변화율 0 (0 제수 방지)
        kakao = next(m for m in result.by_media if m.campaign_type == "카카오SA")
        assert kakao.prev.cost == 0.0
        assert kakao.cost_chg == 0.0


class TestTrend:
    @pytest.mark.parametrize(
        "now_chg, prev_chg, expected",
        [
            (10.0, 20.0, "2개월 연속 증가"),
            (-10.0, -20.0, "2개월 연속 감소"),
            (30.0, -40.0, "반등"),        # 전월 급락 후 회복 — '성장'과 구분돼야 한다
            (-30.0, 40.0, "조정"),        # 전월 급등의 되돌림
            (0.0, 15.0, "보합"),
            (0.0, 0.0, "보합"),
        ],
    )
    def test_trend(self, now_chg, prev_chg, expected):
        assert _trend(now_chg, prev_chg) == expected


class TestCompareThreeMonths:
    """당월/전월/전전월 3개월 비교."""

    def _run(self, monkeypatch, maps):
        def fake_query(_db, year, month, _company_id):
            return maps.get((year, month), {})

        monkeypatch.setattr(analysis_service, "_query_kpis", fake_query)
        return AnalysisService(None, 1).compare(2026, 6, 2026, 5)

    def test_prev2_defaults_to_month_before_prev(self, monkeypatch):
        seen = []

        def fake_query(_db, year, month, _company_id):
            seen.append((year, month))
            return {}

        monkeypatch.setattr(analysis_service, "_query_kpis", fake_query)
        result = AnalysisService(None, 1).compare(2026, 6, 2026, 5)

        assert seen == [(2026, 6), (2026, 5), (2026, 4)]
        assert (result.prev2_year, result.prev2_month) == (2026, 4)

    def test_prev2_crosses_year_boundary(self, monkeypatch):
        monkeypatch.setattr(analysis_service, "_query_kpis", lambda *_: {})
        result = AnalysisService(None, 1).compare(2026, 2, 2026, 1)
        assert (result.prev2_year, result.prev2_month) == (2025, 12)

    def test_rebound_is_not_reported_as_growth(self, monkeypatch):
        # 4월 200 → 5월 100(급락) → 6월 150(회복). 전월 대비 +50%지만 4월 수준엔 못 미친다.
        result = self._run(monkeypatch, {
            (2026, 6): {"네이버SA": MediaKPI("네이버SA", cost=150.0)},
            (2026, 5): {"네이버SA": MediaKPI("네이버SA", cost=100.0)},
            (2026, 4): {"네이버SA": MediaKPI("네이버SA", cost=200.0)},
        })

        assert result.has_prev2 is True
        assert result.prev2_cost == 200.0
        assert result.cost_chg == 50.0        # 100 → 150
        assert result.prev_cost_chg == -50.0  # 200 → 100
        assert result.cost_trend == "반등"

        naver = result.by_media[0]
        assert naver.prev2.cost == 200.0
        assert naver.cost_trend == "반등"
        assert naver.prev2_missing is False

    def test_two_month_growth_is_marked_as_sustained(self, monkeypatch):
        result = self._run(monkeypatch, {
            (2026, 6): {"네이버SA": MediaKPI("네이버SA", cost=300.0, conversions=30)},
            (2026, 5): {"네이버SA": MediaKPI("네이버SA", cost=200.0, conversions=20)},
            (2026, 4): {"네이버SA": MediaKPI("네이버SA", cost=100.0, conversions=10)},
        })
        assert result.cost_trend == "2개월 연속 증가"
        assert result.conv_trend == "2개월 연속 증가"

    def test_missing_prev2_falls_back_to_two_month_mode(self, monkeypatch):
        result = self._run(monkeypatch, {
            (2026, 6): {"네이버SA": MediaKPI("네이버SA", cost=150.0)},
            (2026, 5): {"네이버SA": MediaKPI("네이버SA", cost=100.0)},
            # 2026-04 데이터 없음
        })
        assert result.has_prev2 is False
        assert result.prev2_cost == 0.0
        assert result.cost_chg == 50.0

    def test_media_new_in_current_month_is_flagged(self, monkeypatch):
        result = self._run(monkeypatch, {
            (2026, 6): {"구글SA": MediaKPI("구글SA", cost=50.0)},
            (2026, 5): {"네이버SA": MediaKPI("네이버SA", cost=100.0)},
            (2026, 4): {"네이버SA": MediaKPI("네이버SA", cost=100.0)},
        })
        # 세 기간의 매체 합집합이 정렬돼 나온다
        assert [m.campaign_type for m in result.by_media] == ["구글SA", "네이버SA"]

        google = next(m for m in result.by_media if m.campaign_type == "구글SA")
        assert google.prev2_missing is True
        assert google.prev2.cost == 0.0


class TestCompareCharacterization:
    """compare()를 단계로 나눌 때 값·호출 순서가 그대로인지 고정한다."""

    # 전환수 합이 66.38000000000001 처럼 어긋나는 값들 — 합계의 round(..., 2)를 고정한다
    MAPS = {
        (2026, 6): {
            "네이버SA": MediaKPI("네이버SA", cost=300.0, conversions=10.1, revenue=900.0),
            "카카오SA": MediaKPI("카카오SA", cost=50.0, conversions=0.2, revenue=40.0),
        },
        (2026, 5): {
            "네이버SA": MediaKPI("네이버SA", cost=200.0, conversions=40.2, revenue=1000.0),
            "카카오SA": MediaKPI("카카오SA", cost=100.0, conversions=0.1, revenue=60.0),
        },
        (2026, 4): {
            "네이버SA": MediaKPI("네이버SA", cost=100.0, conversions=1.1, revenue=800.0),
            "구글SA": MediaKPI("구글SA", cost=10.0, conversions=2.2, revenue=5.0),
        },
        (2025, 6): {
            "네이버SA": MediaKPI("네이버SA", cost=150.0, conversions=0.7, revenue=450.0),
            "구글SA": MediaKPI("구글SA", cost=20.0, conversions=0.1, revenue=10.0),
        },
    }

    def _compare(self, monkeypatch, **kwargs):
        monkeypatch.setattr(
            analysis_service, "_query_kpis", lambda _db, y, m, _cid: self.MAPS.get((y, m), {})
        )
        return AnalysisService(None, 1, **kwargs).compare(
            2026, 6, 2026, 5, yoy_year=2025, yoy_month=6
        )

    def test_media_changes_and_trends(self, monkeypatch):
        c = self._compare(monkeypatch, breakdown_enabled=False)
        assert [m.campaign_type for m in c.by_media] == ["구글SA", "네이버SA", "카카오SA"]
        naver = next(m for m in c.by_media if m.campaign_type == "네이버SA")
        assert (naver.cost_chg, naver.conv_chg, naver.revenue_chg) == (
            _safe_pct(300.0, 200.0), _safe_pct(10.1, 40.2), _safe_pct(900.0, 1000.0)
        )
        assert (naver.prev_cost_chg, naver.prev_conv_chg, naver.prev_revenue_chg) == (
            _safe_pct(200.0, 100.0), _safe_pct(40.2, 1.1), _safe_pct(1000.0, 800.0)
        )
        assert (naver.yoy_cost_chg, naver.yoy_conv_chg, naver.yoy_revenue_chg) == (
            _safe_pct(300.0, 150.0), _safe_pct(10.1, 0.7), _safe_pct(900.0, 450.0)
        )
        assert (naver.cost_trend, naver.conv_trend, naver.revenue_trend) == (
            "2개월 연속 증가", "조정", "조정"
        )
        assert naver.yoy.cost == 150.0 and naver.yoy_missing is False
        assert naver.prev2_missing is False
        kakao = next(m for m in c.by_media if m.campaign_type == "카카오SA")
        assert kakao.prev2_missing is True and kakao.yoy_missing is True
        assert (kakao.prev_cost_chg, kakao.yoy_revenue_chg) == (0.0, 0.0)
        google = next(m for m in c.by_media if m.campaign_type == "구글SA")
        assert google.curr.cost == 0.0 and google.yoy.cost == 20.0
        assert (google.cost_chg, google.prev_cost_chg) == (0.0, -100.0)

    def test_totals_round_conversions_and_compute_changes(self, monkeypatch):
        c = self._compare(monkeypatch, breakdown_enabled=False)
        assert (c.curr_cost, c.prev_cost, c.prev2_cost, c.yoy_cost) == (350.0, 300.0, 110.0, 170.0)
        assert (c.curr_conversions, c.prev_conversions, c.prev2_conversions, c.yoy_conversions) == (
            10.3, 40.3, 3.3, 0.8
        )
        assert (c.curr_revenue, c.prev_revenue, c.prev2_revenue, c.yoy_revenue) == (
            940.0, 1060.0, 805.0, 460.0
        )
        assert (c.cost_chg, c.conv_chg, c.revenue_chg) == (
            _safe_pct(350.0, 300.0), _safe_pct(10.3, 40.3), _safe_pct(940.0, 1060.0)
        )
        assert (c.prev_cost_chg, c.prev_conv_chg, c.prev_revenue_chg) == (
            _safe_pct(300.0, 110.0), _safe_pct(40.3, 3.3), _safe_pct(1060.0, 805.0)
        )
        assert (c.yoy_cost_chg, c.yoy_conv_chg, c.yoy_revenue_chg) == (
            _safe_pct(350.0, 170.0), _safe_pct(10.3, 0.8), _safe_pct(940.0, 460.0)
        )
        assert (c.cost_trend, c.conv_trend, c.revenue_trend) == (
            "2개월 연속 증가", "조정", "조정"
        )
        assert (c.has_prev2, c.has_yoy, c.prev_is_exact, c.yoy_is_exact) == (True, True, True, True)
        assert (c.yoy_year, c.yoy_month) == (2025, 6)

    def test_breakdowns_use_report_month_and_only_mom_gets_change_starts(self, monkeypatch):
        calls = []

        def fake_build(base, target, usual):
            calls.append(("build", base, target, usual))
            return ("bd", len(calls))

        def fake_starts(_self, breakdown, *periods):
            calls.append(("starts", breakdown, periods))
            return ("with_starts", breakdown)

        monkeypatch.setattr(analysis_service, "build_breakdown", fake_build)
        monkeypatch.setattr(
            AnalysisService, "usual_revenue_media", lambda _self, y, m: frozenset({(y, m)})
        )
        monkeypatch.setattr(AnalysisService, "_find_change_starts", fake_starts)
        c = self._compare(monkeypatch)

        curr, prev, yoy = self.MAPS[(2026, 6)], self.MAPS[(2026, 5)], self.MAPS[(2025, 6)]
        assert calls == [
            ("build", prev, curr, frozenset({(2026, 6)})),
            ("starts", ("bd", 1), (2026, 6, 2026, 5)),
            ("build", yoy, curr, frozenset({(2026, 6)})),
        ]
        assert c.breakdown == ("with_starts", ("bd", 1))
        assert c.yoy_breakdown == ("bd", 3)

    def test_flag_off_skips_both_breakdowns(self, monkeypatch):
        calls = []
        monkeypatch.setattr(analysis_service, "build_breakdown", lambda *args: calls.append(args))
        c = self._compare(monkeypatch, breakdown_enabled=False)
        assert c.breakdown is None and c.yoy_breakdown is None
        assert calls == []  # 기능이 꺼지면 분해를 계산하지 않는다

    def test_failed_breakdowns_are_logged_with_their_labels(self, monkeypatch, caplog):
        def boom(*_args):
            raise RuntimeError("분해 실패")

        monkeypatch.setattr(analysis_service, "build_breakdown", boom)
        c = self._compare(monkeypatch)
        assert c.breakdown is None and c.yoy_breakdown is None
        messages = [r.getMessage() for r in caplog.records]
        assert messages == [
            "전월 기여도 분해 계산 실패 — 분해 없이 계속합니다 (company=1)",
            "전년 동월 기여도 분해 계산 실패 — 분해 없이 계속합니다 (company=1)",
        ]
