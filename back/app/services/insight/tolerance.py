"""순위 알림 허용 오차 자동값 (B7) — DB를 모르는 순수 함수."""

from __future__ import annotations

import statistics as st
from collections.abc import Sequence

AUTO_TOLERANCE_K = 2.0  # MAD 표준편차 환산값의 몇 배까지를 평소 흔들림으로 볼지
AUTO_TOLERANCE_MIN = (
    0.3  # 안정적인 키워드도 이보다 좁히지 않는다 — 소수점 흔들림까지 이탈로 세지 않게
)
AUTO_TOLERANCE_MAX = (
    2.0  # 출렁이는 키워드도 이보다 넓히지 않는다 — 진짜 하락을 덮지 않게
)


def auto_tolerance(ranks: Sequence[float]) -> float:
    """순위 알림 허용 오차 자동값 = 2 × 1.4826 × MAD(최근 평균 순위), 0.3 ~ 2.0 (기획 4-4).

    가상 수치: 안정적인 키워드 0.30, 출렁이는 키워드 1.78 (현재는 둘 다 고정 0.5).
    MAD 라 하락이 시작된 며칠이 섞여도 값이 크게 부풀지 않는다.
    """
    med = st.median(ranks)
    spread = 1.4826 * st.median(abs(r - med) for r in ranks)
    return min(AUTO_TOLERANCE_MAX, max(AUTO_TOLERANCE_MIN, AUTO_TOLERANCE_K * spread))
