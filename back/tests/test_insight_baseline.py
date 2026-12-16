"""평소 범위·지속 이탈 판정 (기능 B · B1) — 가상 계열로 확인한다.

가상 계열은 실무 모양을 흉내 낸다: 주말에 40% 안팎 줄어드는 요일 패턴 + 일 잡음.
여기에 수준 변화를 심고, 며칠 만에 잡는지 · 시작일을 맞히는지 · 정상 구간에서
헛판정하지 않는지를 본다. 원형: back/scripts/insight/synthetic_check.py
"""

import random
import sys
from datetime import date, timedelta
from pathlib import Path

import pytest

from app.services.insight import baseline
from app.services.insight.baseline import (
    MIN_RECORD_DAYS,
    WINDOW_DAYS,
    build_baseline,
    daily_z,
    detect_events,
    detect_ratio_events,
    fill_daily,
    ratio_weekly_z,
    weekly_z,
)

WEEKLY = [1.0, 1.05, 1.05, 1.0, 0.95, 0.6, 0.55]  # 월 ~ 일
D0 = date(2026, 1, 5)  # 월요일
N_NORMAL, N_AFTER = 90, 21
CHANGE_DAY = D0 + timedelta(days=N_NORMAL)


def _series(
    seed: int,
    noise: float,
    change: float = 0.0,
    n_normal: int = N_NORMAL,
    n_after: int = N_AFTER,
):
    """change: 수준 변화율 (-0.28 = 28% 하락). n_normal 일째부터 적용."""
    rng = random.Random(seed)
    return [
        (
            D0 + timedelta(days=d),
            1000
            * WEEKLY[d % 7]
            * rng.gauss(1, noise)
            * ((1 + change) if d >= n_normal else 1),
        )
        for d in range(n_normal + n_after)
    ]


def _first_after(events, direction):
    return next(
        (e for e in events if e.end >= CHANGE_DAY and e.direction == direction), None
    )


# ── 판정 — 지속 하락을 놓치지 않는다 (2026-12-15 (5) 결함의 재발 방지) ─────────


@pytest.mark.parametrize("drop", [0.28, 0.40])
def test_sustained_drop_is_found_within_seven_days(drop):
    """D8 제안 수용 기준: 가상 하락 28%를 7일 안에 탐지 — 잡음 ±8% 계열 20개 모두."""
    for seed in range(20):
        event = _first_after(detect_events(_series(seed, 0.08, -drop)), -1)
        assert event is not None, f"seed {seed}: 하락을 놓침"
        assert (event.detected - CHANGE_DAY).days <= 7, (
            f"seed {seed}: {event.detected} 에야 확정"
        )


def test_small_drop_is_still_found_when_noise_is_low():
    """일별 |z|≥3 5일 규칙은 15% 하락을 20개 모두 놓쳤다 — 7일 평균 방식은 잡는다."""
    found = [
        _first_after(detect_events(_series(seed, 0.08, -0.15)), -1)
        for seed in range(20)
    ]
    assert all(found)


def test_start_date_is_the_day_the_level_changed_not_the_detection_day():
    """화면의 "언제부터"는 판정 확정일이 아니라 수준이 바뀐 날이어야 한다.

    7일 평균은 변화 뒤 며칠이 지나야 임계값을 넘으므로, 판정 첫날을 그대로 쓰면 늦다.
    """
    errors = []
    for seed in range(20):
        event = _first_after(detect_events(_series(seed, 0.08, -0.28)), -1)
        errors.append(abs((event.start - CHANGE_DAY).days))
        assert event.start < event.detected
    assert max(errors) <= 1, errors


def test_rise_is_an_event_in_the_other_direction():
    """광고비 증액 같은 상승도 사건이다(11월 실사례) — 방향이 +1."""
    event = _first_after(detect_events(_series(3, 0.08, +0.5)), +1)
    assert event is not None
    assert abs((event.start - CHANGE_DAY).days) <= 1
    assert event.mean_z > 0


def test_normal_period_rarely_has_an_event():
    """수준 변화가 없는 계열 40개(잡음 ±8%, 110일 — 판정하는 날 약 1,900일)에서 헛판정 2건 이하.

    0건을 요구하지 않는다: |z|≥3 3일 규칙은 잡음만으로도 드물게 넘는다. 실데이터 빈도는
    B4 소급 검증에서 D8 수용 기준(계정 전체 알림 월 2건 이하)으로 확인한다.
    """
    false_events = sum(
        len(detect_events(_series(seed, 0.08, n_after=20))) for seed in range(40)
    )
    assert false_events <= 2


@pytest.mark.parametrize("noise", [0.08, 0.20])
def test_one_spiky_day_is_not_an_event(noise):
    """하루 튄 값(평소의 5배)은 사건이 아니다 — 차트 점(daily_z)으로만 드러난다.

    7일 평균은 그 하루를 일주일 내내 품고 가므로, 자르지 않으면 "지속 이탈"이 된다.
    """
    days = _series(1, noise, n_after=20)
    spike_day = D0 + timedelta(days=100)
    days = [(d, v * 5 if d == spike_day else v) for d, v in days]

    assert detect_events(days) == []
    assert dict(daily_z(days))[spike_day] > 10


def test_events_in_opposite_directions_are_not_merged():
    """올랐다가 곧바로 내려앉은 두 변화는 7일 안이라도 다른 사건이다."""
    rng = random.Random(5)
    days = []
    for d in range(140):
        level = 1.6 if 90 <= d < 104 else 0.5 if d >= 104 else 1.0
        days.append(
            (D0 + timedelta(days=d), 1000 * WEEKLY[d % 7] * level * rng.gauss(1, 0.05))
        )

    directions = [e.direction for e in detect_events(days)]
    assert directions == [1, -1]


# ── 기준선 ──────────────────────────────────────────────────────────────────


def test_weekday_index_absorbs_the_weekend_dip():
    """주말 하락은 요일 지수가 흡수한다 — 일요일 값은 평일보다 낮아도 z 가 0 근처."""
    base = build_baseline(_series(0, 0.0, n_after=0)[:WINDOW_DAYS])
    assert base is not None
    sunday = 6
    assert base.weekday_index[sunday] == pytest.approx(0.55 / 1.0, rel=0.01)
    assert base.z(550, sunday) == pytest.approx(0.0, abs=0.01)
    low, high = base.usual_range(sunday)
    assert low < 550 < high
    assert high < base.usual_range(0)[1]  # 일요일 평소 범위가 월요일보다 아래


def test_flat_series_does_not_explode():
    """일 예산 한도에 붙어 광고비가 매일 같은 매체 — MAD 0 → 하한(기준의 2%)으로 z 가 유한하다.

    하한이 없으면 1원만 달라도 z 가 수십억이 된다(2026-12-15 네이버BS 실사례).
    """
    flat = [(D0 + timedelta(days=d), 50_000.0) for d in range(120)]
    assert detect_events(flat) == []
    zs = [z for _, z in weekly_z(flat)]
    assert zs and all(z == 0 for z in zs)

    base = build_baseline(flat[:WINDOW_DAYS])
    assert base.mad == pytest.approx(50_000 * 0.02)
    assert abs(base.z(50_100, 0)) < 1  # 0.2% 차이는 평소


def test_flat_series_that_then_drops_is_still_caught():
    flat = [
        (D0 + timedelta(days=d), 50_000.0 if d < 90 else 35_000.0) for d in range(110)
    ]
    event = _first_after(detect_events(flat), -1)
    assert event is not None and event.start == CHANGE_DAY


def test_too_few_recorded_days_means_no_baseline():
    """56일 중 기록이 28일 미만이면 판정하지 않는다("기록 부족")."""
    sparse = [
        (D0 + timedelta(days=d), 1000.0 if d % 3 == 0 else 0.0)
        for d in range(WINDOW_DAYS)
    ]  # 19일만 기록
    assert sum(1 for _, v in sparse if v > 0) < MIN_RECORD_DAYS
    assert build_baseline(sparse) is None
    assert weekly_z(sparse) == []


def test_new_media_without_history_has_no_score():
    """기준선 56일 + 7일이 쌓이기 전에는 점수가 없다 — 사건도 없다."""
    short = _series(0, 0.08, n_normal=40, n_after=20)  # 60일
    assert weekly_z(short) == []
    assert detect_events(short) == []


def test_weekend_off_account_keeps_working():
    """주말에 광고를 끄는 계정 — 그 요일 중앙값이 0이라도 나눗셈 오류 없이 판정한다."""
    rng = random.Random(2)
    days = [
        (
            D0 + timedelta(days=d),
            0.0 if d % 7 >= 5 else 1000 * rng.gauss(1, 0.05) * (0.6 if d >= 90 else 1),
        )
        for d in range(115)
    ]
    event = _first_after(detect_events(days), -1)
    assert event is not None


# ── 입력 정리 ────────────────────────────────────────────────────────────────


def test_fill_daily_sorts_sums_and_fills_missing_days_with_zero():
    """행이 없는 날은 집행 0 · 같은 날 여러 행(매체 합계)은 더한다."""
    d = date(2026, 3, 1)
    raw = [(d + timedelta(days=3), 5.0), (d, 1.0), (d, 2.0)]
    assert fill_daily(raw) == [
        (d, 3.0),
        (d + timedelta(days=1), 0.0),
        (d + timedelta(days=2), 0.0),
        (d + timedelta(days=3), 5.0),
    ]
    assert fill_daily([]) == []


def test_gaps_in_rows_count_as_zero_spend():
    """광고를 일주일 끈 기간은 행이 빠져도 0으로 채워져 하락 사건이 된다."""
    days = [
        (d, v)
        for d, v in _series(4, 0.05, n_after=25)
        if not (90 <= (d - D0).days < 100)
    ]
    event = _first_after(detect_events(days), -1)
    assert event is not None
    assert abs((event.start - CHANGE_DAY).days) <= 1


# ── B3 — 원형과의 일치 · 잡음 큰 계열의 한계 · 배율 무관 ──────────────────────

_PROTOTYPE_DIR = Path(__file__).resolve().parents[1] / "scripts" / "insight"


def _prototype():
    """scripts/insight/_common.py — 소급 검증(B4)이 쓰는 원형. app 을 import 하지 않는다."""
    sys.path.insert(0, str(_PROTOTYPE_DIR))
    try:
        import _common
    finally:
        sys.path.remove(str(_PROTOTYPE_DIR))
    return _common


@pytest.mark.parametrize(
    ("seed", "noise", "change"), [(0, 0.08, -0.28), (7, 0.20, 0.0), (11, 0.20, 0.4)]
)
def test_weekly_z_matches_the_prototype_when_nothing_is_clipped(
    monkeypatch, seed, noise, change
):
    """제품 코드가 원형 zscores_weekly 와 같은 점수를 내는지 — 소급 검증(B4)을 원형 스크립트로
    돌린 결과를 제품에 그대로 옮겨 말할 수 있으려면 둘이 같아야 한다.

    차이는 하루 튄 값 자르기 하나뿐이라, 자르기를 끄면 소수점까지 같아야 한다.
    """
    import pandas as pd

    monkeypatch.setattr(baseline, "SPIKE_CLIP_Z", float("inf"))
    days = _series(seed, noise, change)
    ours = dict(weekly_z(days))

    s = pd.Series([v for _, v in days], index=pd.to_datetime([d for d, _ in days]))
    theirs = {ts.date(): z for ts, z in _prototype().zscores_weekly(s).items()}

    assert ours.keys() == theirs.keys()
    for d, z in theirs.items():
        assert ours[d] == pytest.approx(z, rel=1e-9, abs=1e-9), d


def test_clipping_changes_nothing_on_ordinary_days():
    """평범한 계열에서는 자르기가 점수를 바꾸지 않는다 — 원형과 달라지는 건 튄 날이 있을 때뿐."""
    days = _series(3, 0.08, -0.28)
    clipped = weekly_z(days)
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(baseline, "SPIKE_CLIP_Z", float("inf"))
        assert weekly_z(days) == clipped


def test_scale_does_not_change_events():
    """z 는 배율과 무관하다 — 개발 DB(배율 적용)와 운영 DB의 판정이 같아야 한다(B4 전제)."""
    days = _series(2, 0.08, -0.28)
    scaled = [(d, v * 37.5) for d, v in days]
    assert detect_events(scaled) == detect_events(days)


def test_event_dates_are_ordered():
    for seed in range(10):
        for e in detect_events(_series(seed, 0.20, -0.4)):
            assert e.start <= e.detected <= e.end
            assert e.direction in (1, -1)
            assert (e.mean_z > 0) == (e.direction > 0)


# 잡음이 큰 계열(±20%) — 알려진 한계를 수치로 고정해 둔다. 판정 규칙을 바꾸면 여기가
# 먼저 움직이므로, 좋아졌는지 나빠졌는지 바로 보인다 (값은 가상 계열 20·40개 실측).


def test_noisy_series_catches_a_large_drop_within_seven_days():
    """잡음 ±20% · 40% 하락 — 20개 모두 7일 안 탐지, 시작일 ±1일."""
    for seed in range(20):
        event = _first_after(detect_events(_series(seed, 0.20, -0.40)), -1)
        assert event is not None, f"seed {seed}"
        assert (event.detected - CHANGE_DAY).days <= 7, f"seed {seed}"
        assert abs((event.start - CHANGE_DAY).days) <= 1, f"seed {seed}"


def test_noisy_series_misses_some_28_percent_drops():
    """잡음 ±20% · 28% 하락은 20개 중 3개를 놓친다(실측). D8 제안 기준 "28% 하락 7일 안"은
    잡음 ±8% 계열 기준이고, 잡음 큰 매체에서는 다 채우지 못한다 — 그 한계를 숨기지 않는다."""
    found = [
        _first_after(detect_events(_series(seed, 0.20, -0.28)), -1)
        for seed in range(20)
    ]
    caught = [e for e in found if e is not None]
    assert len(caught) >= 16
    assert all((e.detected - CHANGE_DAY).days <= 10 for e in caught)


def test_noisy_normal_series_false_event_rate():
    """잡음 ±20% 정상 계열 40개 — 헛판정은 계열당 월 0.25건 이하(실측 약 0.16건).

    계정 전체 지표 3개면 월 0.5건 안팎 — D8 제안 기준(계정 전체 알림 월 2건 이하) 안이다.
    실데이터 빈도는 B4 에서 확인한다.
    """
    series = [_series(seed, 0.20, n_after=20) for seed in range(40)]
    events = sum(len(detect_events(s)) for s in series)
    judged_days = sum(len(weekly_z(s)) for s in series)
    assert events / (judged_days / 30) <= 0.25


# ── 비율 지표 (B9) ───────────────────────────────────────────────────────────


def _ratio_series(seed: int, clicks: float, drop: float = 0.0):
    """(날짜, 전환, 클릭, 클릭) — 전환율 2%, CHANGE_DAY 부터 drop 만큼 하락. 클릭 ±10%."""
    rng = random.Random(seed)
    out = []
    for k in range(N_NORMAL + N_AFTER):
        d = D0 + timedelta(days=k)
        clk = clicks * WEEKLY[d.weekday()] * rng.gauss(1, 0.1)
        rate = 0.02 * ((1 - drop) if d >= CHANGE_DAY else 1)
        conv = max(0.0, rng.gauss(clk * rate, (clk * rate) ** 0.5))
        out.append((d, conv, clk, clk))
    return out


def _ratio_prototype():
    sys.path.insert(0, str(_PROTOTYPE_DIR))
    try:
        import ratio_backtest
    finally:
        sys.path.remove(str(_PROTOTYPE_DIR))
    return ratio_backtest


@pytest.mark.parametrize(
    ("seed", "clicks", "drop"), [(0, 4_000, 0.0), (5, 4_000, 0.3), (9, 60, 0.2)]
)
def test_ratio_weekly_z_matches_the_backtest_prototype(seed, clicks, drop):
    """B9 실데이터 소급(월 0.45건)을 원형 스크립트로 냈다 — 제품 점수가 같아야 그 수치를 옮겨 말할 수 있다."""
    import pandas as pd

    days = _ratio_series(seed, clicks, drop)
    ours = dict(ratio_weekly_z(days))
    idx = pd.to_datetime([d for d, *_ in days])
    num, den = (pd.Series([x[i] for x in days], index=idx) for i in (1, 2))
    proto = _ratio_prototype()
    theirs = {
        ts.date(): z
        for ts, z in proto.zscores_ratio(num, den, den, proto.RATIOS["cvr"][3]).items()
    }

    assert ours.keys() == theirs.keys()
    for d, z in theirs.items():
        assert ours[d] == pytest.approx(z, rel=1e-9, abs=1e-9), d


def test_ratio_drop_is_found_and_dated_near_the_change():
    events = detect_ratio_events(_ratio_series(5, 4_000, drop=0.3))

    assert len(events) == 1
    e = events[0]
    assert e.direction == -1
    assert abs((e.start - CHANGE_DAY).days) <= 2
    assert (e.detected - CHANGE_DAY).days <= 7


def test_flat_ratio_has_no_events_and_small_windows_are_not_scored():
    assert detect_ratio_events(_ratio_series(0, 4_000)) == []
    # 7일 클릭 210 미만 — 판정 점수 자체가 없다
    assert ratio_weekly_z(_ratio_series(1, 20, drop=0.5)) == []


def test_ratio_is_pooled_not_averaged():
    """클릭 1번에 전환 1건(100%)인 날이 섞여도 7일 합계 비율은 거의 안 움직인다."""
    days = _ratio_series(0, 4_000)
    spiky = [
        (d, 1.0, 1.0, 1.0) if d.weekday() == 6 and d >= CHANGE_DAY else x
        for x, d in ((x, x[0]) for x in days)
    ]
    assert detect_ratio_events(spiky) == []
