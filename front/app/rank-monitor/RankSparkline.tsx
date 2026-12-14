import { useChartTheme } from '@/hooks/useChartTheme';
import type { RankPoint } from '@/types/rankMonitor';
import { rankLabel, shortDate } from './rankTrend';

/**
 * 목록 한 줄에 들어가는 순위 미니 추이(스파크라인).
 *
 * 상세 차트(RankTrendChart)와 같은 약속을 지킨다:
 * - Y축이 뒤집힌다 — 1위가 위다. 오르면 선이 올라간다.
 * - 노출 없는 날(avg_rank=null)은 선을 끊는다. 0위로 그리면 1위보다 좋아 보인다.
 * - X는 **날짜 간격**이다. 기록이 빠진 날을 당겨 붙이면 "어제부터 급락"과
 *   "열흘 전 기록과 오늘 기록"이 같은 그림이 된다.
 *
 * 축·눈금은 없다 — 정확한 값은 옆 칸(현재 순위)과 상세 차트가 말한다. 여기는
 * "오르는 중인가, 빠지는 중인가, 목표선 위인가 아래인가"만 한눈에 보이면 된다.
 */

// 96px — 1280px 노트북에서 6개 열이 가로 스크롤 없이 들어가는 폭(112px면 4px 넘쳤다)
const W = 96;
const H = 32;
const PAD = 4;
/** 최신 기록일 포함 14일 — 백엔드 TREND_WINDOW_DAYS 와 같다 */
const SPAN_DAYS = 13;
const DAY_MS = 86_400_000;

function dayNumber(iso: string): number {
  const [y, m, d] = iso.split('-').map(Number);
  return Date.UTC(y, m - 1, d) / DAY_MS;
}

interface Props {
  points: RankPoint[];
  targetRank: number;
  tolerance: number;
}

export default function RankSparkline({ points, targetRank, tolerance }: Props) {
  const chart = useChartTheme();

  if (points.length === 0) {
    return <span className="text-xs text-fg-subtle">-</span>;
  }

  const observed = points
    .map((p) => p.avg_rank)
    .filter((r): r is number => r !== null);

  const lastDay = dayNumber(points[points.length - 1].stat_date);
  const xOf = (iso: string) =>
    PAD + ((dayNumber(iso) - (lastDay - SPAN_DAYS)) / SPAN_DAYS) * (W - PAD * 2);

  // 세로 범위 — 관측값과 목표선이 모두 들어가게. 폭이 너무 좁으면 0.1위 흔들림이
  // 급등락처럼 보이므로 최소 2위 폭을 둔다.
  let lo = Math.min(...observed, targetRank);
  let hi = Math.max(...observed, targetRank);
  if (hi - lo < 2) {
    const mid = (hi + lo) / 2;
    lo = mid - 1;
    hi = mid + 1;
  }
  const yOf = (rank: number) => PAD + ((rank - lo) / (hi - lo)) * (H - PAD * 2);

  // null 에서 끊긴 구간들
  const segments: { x: number; y: number }[][] = [];
  let current: { x: number; y: number }[] = [];
  for (const p of points) {
    if (p.avg_rank === null) {
      if (current.length) segments.push(current);
      current = [];
    } else {
      current.push({ x: xOf(p.stat_date), y: yOf(p.avg_rank) });
    }
  }
  if (current.length) segments.push(current);

  const last = points[points.length - 1];
  const lastBreached =
    last.avg_rank !== null && last.avg_rank > targetRank + tolerance;
  const lineColor = chart.seriesColor(0);
  const targetY = yOf(targetRank);

  const first = points.find((p) => p.avg_rank !== null);
  const summary =
    first && last.avg_rank !== null && first !== last
      ? `${shortDate(first.stat_date)} ${rankLabel(first.avg_rank as number)}에서 ${shortDate(last.stat_date)} ${rankLabel(last.avg_rank)}`
      : last.avg_rank !== null
        ? `${shortDate(last.stat_date)} ${rankLabel(last.avg_rank)}`
        : `${shortDate(last.stat_date)} 노출 없음`;

  return (
    <svg
      width={W}
      height={H}
      viewBox={`0 0 ${W} ${H}`}
      role="img"
      aria-label={`최근 14일 순위 추이: ${summary} (목표 ${rankLabel(targetRank)})`}
      className="block overflow-visible"
    >
      <title>{`최근 14일 · ${summary} · 점선은 목표 ${rankLabel(targetRank)}`}</title>
      <line
        x1={PAD}
        x2={W - PAD}
        y1={targetY}
        y2={targetY}
        style={{ stroke: chart.seriesColor(2) }}
        strokeWidth={1}
        strokeDasharray="3 2"
        opacity={0.8}
      />
      {segments.map((seg, i) =>
        seg.length === 1 ? (
          <circle key={i} cx={seg[0].x} cy={seg[0].y} r={1.5} style={{ fill: lineColor }} />
        ) : (
          <polyline
            key={i}
            points={seg.map((pt) => `${pt.x},${pt.y}`).join(' ')}
            fill="none"
            style={{ stroke: lineColor }}
            strokeWidth={1.75}
            strokeLinejoin="round"
            strokeLinecap="round"
          />
        ),
      )}
      {last.avg_rank !== null && (
        <circle
          cx={xOf(last.stat_date)}
          cy={yOf(last.avg_rank)}
          r={2.75}
          className={lastBreached ? 'fill-red-500' : undefined}
          style={lastBreached ? undefined : { fill: lineColor }}
        />
      )}
    </svg>
  );
}
