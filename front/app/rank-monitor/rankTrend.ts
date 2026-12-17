import type { RankPoint, RankWatch } from '@/types/rankMonitor';

/**
 * 목록용 순위 계산 — 표·요약 카드·미니 추이가 같은 규칙을 보도록 한곳에 둔다.
 *
 * 순위는 **숫자가 작을수록 좋다.** 그래서 변화량(delta)도 "지금 − 직전"이 음수면
 * 오른 것이다. 화살표·색을 고르는 쪽이 이걸 매번 뒤집어 생각하지 않게
 * `direction` 으로 풀어서 돌려준다.
 */

/** 이보다 작은 차이는 "변동 없음"으로 본다 — 평균 노출 순위는 소수 첫째 자리 값이다 */
const FLAT_EPSILON = 0.05;

export type RankDirection = 'up' | 'down' | 'flat';

export interface RankChange {
  /** 지금 − 직전 (음수 = 순위 상승) */
  delta: number;
  direction: RankDirection;
  prev: RankPoint;
}

/**
 * 감시의 미니 추이. 타입상 항상 배열이지만 `?? []` 로 받는다.
 *
 * 프런트(Vercel)는 push 즉시 배포되고 백엔드는 CI 테스트를 거친 뒤 VM 에 올라간다.
 * 그 몇 분 동안(백엔드 배포가 실패하면 그 이상) 새 화면이 `trend` 없는 옛 응답을
 * 받는다 — 그대로 `.length` 를 읽으면 순위 페이지 전체가 오류 화면으로 넘어간다.
 */
export function trendOf(watch: RankWatch): RankPoint[] {
  return watch.trend ?? [];
}

/** "2026-12-03" → "12월 3일". 로컬 시간대로 파싱하면 날짜가 하루 밀릴 수 있어 문자열로 자른다. */
export function shortDate(iso: string): string {
  const [, m, d] = iso.split('-');
  return `${Number(m)}월 ${Number(d)}일`;
}

export function rankLabel(rank: number): string {
  return `${(Math.round(rank * 10) / 10).toLocaleString('ko-KR')}위`;
}

/**
 * 직전 기록 대비 순위 변화. 둘 중 하나라도 노출이 없었으면 비교할 수 없어 null.
 *
 * 추이의 마지막 점이 latest 와 같은 날짜일 때만 계산한다 — 서버가 둘을 같은
 * 규칙(날짜당 나중 수집분)으로 고르지만, 어긋나면 엉뚱한 두 날을 비교하게 된다.
 */
export function rankChange(watch: RankWatch): RankChange | null {
  const { latest } = watch;
  const trend = trendOf(watch);
  if (!latest || trend.length < 2) return null;
  const last = trend[trend.length - 1];
  const prev = trend[trend.length - 2];
  if (last.stat_date !== latest.stat_date) return null;
  if (last.avg_rank === null || prev.avg_rank === null) return null;
  const delta = last.avg_rank - prev.avg_rank;
  const direction: RankDirection =
    Math.abs(delta) < FLAT_EPSILON ? 'flat' : delta < 0 ? 'up' : 'down';
  return { delta, direction, prev };
}

/** 최신 기록이 목표(+허용 오차) 안인지 — 연속 이탈 판정과 달리 "오늘 한 번"만 본다 */
export function isWithinTarget(watch: RankWatch): boolean {
  const rank = watch.latest?.avg_rank;
  // 판정과 같은 허용 오차 — 자동 모드면 최근 순위로 산정한 값(effective_tolerance)
  return rank != null && rank <= watch.target_rank + watch.effective_tolerance;
}
