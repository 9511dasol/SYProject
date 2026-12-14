import { cx } from '@/lib/cx';
import type { RankWatch } from '@/types/rankMonitor';
import { isWithinTarget, rankChange, rankLabel, shortDate } from './rankTrend';

/**
 * 목록 위 요약 카드 4장 — 표를 읽기 전에 "오늘 전체가 괜찮은가"에 답한다.
 *
 * 전부 **일시정지가 아닌 감시**만 센다. 멈춰 둔 키워드가 달성률·평균을 끌어내리면
 * 지금 운영 중인 키워드의 상태가 흐려진다.
 */

export interface RankStats {
  /** 일시정지가 아닌 감시 수 — 0 이면 아래 값이 전부 비어 카드를 그리지 않는다 */
  active: number;
  withData: number;
  within: number;
  avgRank: number | null;
  /** 같은 키워드들의 직전 평균 대비 (음수 = 상승) */
  avgDelta: number | null;
  noImpression: number;
  up: number;
  down: number;
  flat: number;
  latestDate: string | null;
  latestFromApi: boolean;
  stale: number;
}

function mean(values: number[]): number | null {
  return values.length ? values.reduce((a, b) => a + b, 0) / values.length : null;
}

export function computeStats(watches: RankWatch[]): RankStats {
  const active = watches.filter((w) => w.status !== 'paused');
  const withData = active.filter((w) => w.latest);
  const ranked = withData
    .map((w) => w.latest?.avg_rank)
    .filter((r): r is number => r != null);

  const changes = active
    .map(rankChange)
    .filter((c): c is NonNullable<typeof c> => c !== null);
  const currOfChanged = changes.map((c) => (c.prev.avg_rank as number) + c.delta);
  const prevOfChanged = changes.map((c) => c.prev.avg_rank as number);
  const currMean = mean(currOfChanged);
  const prevMean = mean(prevOfChanged);

  // 날짜 문자열(YYYY-MM-DD)은 사전순 비교가 곧 날짜순이다.
  const latestDate = withData.reduce<string | null>(
    (max, w) => (max === null || w.latest!.stat_date > max ? w.latest!.stat_date : max),
    null,
  );
  const onLatest = withData.filter((w) => w.latest!.stat_date === latestDate);

  return {
    active: active.length,
    withData: withData.length,
    within: withData.filter(isWithinTarget).length,
    avgRank: mean(ranked),
    avgDelta: currMean !== null && prevMean !== null ? currMean - prevMean : null,
    noImpression: withData.length - ranked.length,
    up: changes.filter((c) => c.direction === 'up').length,
    down: changes.filter((c) => c.direction === 'down').length,
    flat: changes.filter((c) => c.direction === 'flat').length,
    latestDate,
    latestFromApi: onLatest.some((w) => w.latest!.source === 'api'),
    stale: withData.length - onLatest.length,
  };
}

function Card({
  label,
  icon,
  children,
  foot,
}: {
  label: string;
  icon: string;
  children: React.ReactNode;
  foot?: React.ReactNode;
}) {
  return (
    <div className="rounded-2xl border border-border bg-surface p-4 shadow-sm flex flex-col">
      <p className="flex items-center gap-1.5 text-xs font-semibold text-fg-muted">
        <i className={`bx ${icon} text-sm`} aria-hidden />
        {label}
      </p>
      <div className="mt-2 flex items-baseline gap-2 flex-wrap tabular-nums">{children}</div>
      {foot && <div className="mt-auto pt-2 text-xs text-fg-subtle">{foot}</div>}
    </div>
  );
}

function DeltaText({ delta }: { delta: number }) {
  if (Math.abs(delta) < 0.05) return <span>변동 없음</span>;
  const up = delta < 0;
  return (
    <span className={up ? 'text-emerald-600 dark:text-emerald-400' : 'text-rose-600 dark:text-rose-400'}>
      {up ? '▲' : '▼'} {Math.abs(delta).toFixed(1)}위 {up ? '상승' : '하락'}
    </span>
  );
}

/** 통계는 부모가 computeStats 로 한 번 만들어 넘긴다 — 표도 latestDate(멈춘 기록 표시)를 쓴다 */
export default function RankSummaryCards({ stats: s }: { stats: RankStats }) {
  const pct = s.withData > 0 ? Math.round((s.within / s.withData) * 100) : null;

  return (
    <div className="grid grid-cols-2 lg:grid-cols-4 gap-3">
      <Card
        label="목표 순위 안"
        icon="bx-target-lock"
        foot={
          s.withData > 0 ? (
            <>
              <div
                className="h-1.5 rounded-full bg-surface-2 overflow-hidden"
                role="progressbar"
                aria-valuenow={pct ?? 0}
                aria-valuemin={0}
                aria-valuemax={100}
                aria-label="목표 순위 달성률"
              >
                <div
                  className={cx(
                    'h-full rounded-full',
                    (pct ?? 0) >= 80 ? 'bg-emerald-500' : (pct ?? 0) >= 50 ? 'bg-amber-500' : 'bg-rose-500',
                  )}
                  style={{ width: `${pct}%` }}
                />
              </div>
              <p className="mt-1.5">최신 기록 기준 · 허용 오차 포함</p>
            </>
          ) : (
            '아직 쌓인 순위 기록이 없습니다'
          )
        }
      >
        <span className="text-2xl font-bold text-fg">
          {s.withData > 0 ? `${pct}%` : '-'}
        </span>
        {s.withData > 0 && (
          <span className="text-sm text-fg-muted">
            {s.within} / {s.withData}개
          </span>
        )}
      </Card>

      <Card
        label="평균 노출 순위"
        icon="bx-bar-chart-alt-2"
        foot={
          <>
            {s.avgDelta !== null && (
              <p>
                직전 기록 대비 <DeltaText delta={s.avgDelta} />
              </p>
            )}
            {s.noImpression > 0 && <p>노출 없음 {s.noImpression}개 제외</p>}
          </>
        }
      >
        <span className="text-2xl font-bold text-fg">
          {s.avgRank !== null ? rankLabel(s.avgRank) : '-'}
        </span>
      </Card>

      <Card
        label="직전 기록 대비"
        icon="bx-transfer-alt"
        foot={
          s.up + s.down + s.flat > 0
            ? `변동 없음 ${s.flat}개`
            : '비교할 직전 기록이 없습니다'
        }
      >
        <span className="text-2xl font-bold text-emerald-600 dark:text-emerald-400">
          ▲ {s.up}
        </span>
        <span className="text-sm text-fg-muted mr-2">상승</span>
        <span className="text-2xl font-bold text-rose-600 dark:text-rose-400">▼ {s.down}</span>
        <span className="text-sm text-fg-muted">하락</span>
      </Card>

      <Card
        label="최근 기록일"
        icon="bx-calendar-check"
        foot={
          s.latestDate && (
            <>
              <p>{s.latestFromApi ? '광고 API 자동 수집' : '보고서 업로드'}</p>
              {s.stale > 0 && (
                <p className="text-badge-amber-fg">{s.stale}개는 이전 날짜에 멈춰 있음</p>
              )}
            </>
          )
        }
      >
        <span className="text-2xl font-bold text-fg">
          {s.latestDate ? shortDate(s.latestDate) : '-'}
        </span>
      </Card>
    </div>
  );
}
