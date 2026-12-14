'use client';

import { useMemo, useState } from 'react';
import ChartCard from '@/components/charts/ChartCard';
import MetricToggle from '@/components/charts/MetricToggle';
import { cx } from '@/lib/cx';
import { formatNumber, formatSigned, formatWonCompact } from '@/lib/format';
import type { CompareRow } from '@/types/keywordCompare';
import { aggregateByKeyword, type KeywordDelta, MAIL_PER_SIDE, topMovers } from './keywordAggregate';

/**
 * 증감 기여 상위 키워드 — "무엇이 늘고 무엇이 빠졌나"를 표보다 먼저 보여 준다.
 *
 * 0을 가운데 둔 좌우 막대(diverging bar)다. 오른쪽이 증가, 왼쪽이 감소이고
 * 길이가 기여 크기다. 색만으로 방향을 말하지 않는다 — 위치(좌/우)와 부호(+/-)가
 * 같은 뜻을 한 번 더 말한다.
 *
 * 색은 페이지 전체의 "초록 = 증가, 빨강 = 감소" 약속을 따르되, 색각 이상에서도
 * 갈리는 조합(emerald-600 #059669 ↔ rose-500 #f43f5e, 적록 ΔE 8.3)으로 골랐다.
 * 흔한 emerald-500 ↔ rose-500 은 적록색약에서 ΔE 5.6 이라 구분이 안 된다.
 *
 * 같은 키워드가 기기·캠페인·전환유형별로 여러 행이면 **키워드 단위로 합친다** —
 * "PC 에서 -5, 모바일에서 -4" 를 따로 세우면 정작 그 키워드가 -9 라는 게 안 보인다.
 */

type Metric = 'conv' | 'amount';

const METRICS = [
  { key: 'conv', label: '전환수' },
  { key: 'amount', label: '전환금액' },
] as const;

/** 한쪽(증가/감소)에 보여 줄 키워드 수 — 합쳐서 TOP 10. 리포트 메일 요약과 같은 수다 */
const PER_SIDE = MAIL_PER_SIDE;

/** 그래프 한 줄 — 고른 지표(전환수/금액)의 값만 꺼내 둔다 */
interface ChartItem {
  keyword: string;
  diff: number;
  curr: number;
  prev: number;
  /** 합쳐진 원본 행 수 */
  rows: number;
}

function toItem(d: KeywordDelta, metric: Metric): ChartItem {
  return metric === 'conv'
    ? { keyword: d.keyword, diff: d.diff_conv, curr: d.curr_conv, prev: d.prev_conv, rows: d.rows }
    : { keyword: d.keyword, diff: d.diff_amount, curr: d.curr_amount, prev: d.prev_amount, rows: d.rows };
}

export default function ContributionChart({
  rows,
  filtered,
  onPick,
}: {
  /** 캠페인·기기·전환유형 필터까지 적용된 행 (검색·상태 필터는 적용하지 않는다) */
  rows: CompareRow[];
  /** 위 필터 중 하나라도 걸려 있는지 — 제목 옆에 알린다 */
  filtered: boolean;
  /** 막대를 누르면 표를 그 키워드로 좁힌다 */
  onPick: (keyword: string) => void;
}) {
  const [metric, setMetric] = useState<Metric>('conv');
  const [active, setActive] = useState<number | null>(null);

  const items = useMemo(() => {
    // 감소는 덜 빠진 것부터 — 가장 크게 빠진 키워드가 맨 아래, 그래프의 끝에 온다.
    const { gains, losses } = topMovers(
      aggregateByKeyword(rows),
      metric === 'conv' ? 'diff_conv' : 'diff_amount',
      PER_SIDE,
    );
    return [...gains, ...losses].map((d) => toItem(d, metric));
  }, [rows, metric]);

  const max = Math.max(1, ...items.map((d) => Math.abs(d.diff)));
  const fmtDiff = (v: number) => (metric === 'conv' ? formatSigned(v) : formatWonCompact(v, { signed: true }));
  const fmtValue = (v: number) => (metric === 'conv' ? `${formatNumber(v)}건` : formatWonCompact(v));
  const unit = metric === 'conv' ? '전환수' : '전환금액';
  const shown = active !== null ? items[active] : null;

  return (
    <ChartCard
      title={`${unit} 증감 상위 키워드${filtered ? ' · 필터 적용' : ''}`}
      toolbar={
        <MetricToggle
          options={METRICS}
          value={metric}
          onChange={(m) => {
            setMetric(m);
            setActive(null);
          }}
          label="증감 상위 키워드 지표"
        />
      }
      isEmpty={items.length === 0}
      emptyText="이전 기간과 달라진 키워드가 없습니다"
    >
      {/* 범례 — 계열이 둘(증가·감소)이라 색 견본과 이름을 함께 둔다 */}
      <div className="mb-2 flex items-center gap-3 text-[11px] text-fg-subtle">
        <span className="inline-flex items-center gap-1">
          <span aria-hidden className="w-2.5 h-2.5 rounded-sm bg-rose-500" />
          감소 (왼쪽)
        </span>
        <span className="inline-flex items-center gap-1">
          <span aria-hidden className="w-2.5 h-2.5 rounded-sm bg-emerald-600" />
          증가 (오른쪽)
        </span>
        <span className="ml-auto hidden sm:inline">막대를 누르면 표에서 그 키워드만(정확히 일치) 봅니다</span>
      </div>

      <ul className="space-y-0.5" onMouseLeave={() => setActive(null)}>
        {items.map((d, i) => {
          const up = d.diff > 0;
          // 막대는 가운데 축에서 한쪽 절반(50%)까지만 자란다
          const width = `${(Math.abs(d.diff) / max) * 50}%`;
          return (
            <li key={d.keyword}>
              <button
                type="button"
                onClick={() => onPick(d.keyword)}
                onMouseEnter={() => setActive(i)}
                onFocus={() => setActive(i)}
                onBlur={() => setActive(null)}
                aria-label={`${d.keyword} ${unit} ${fmtDiff(d.diff)} (이번 ${fmtValue(d.curr)}, 이전 ${fmtValue(d.prev)}) — 표에서 보기`}
                className={cx(
                  'w-full grid grid-cols-[6.5rem_1fr_5.5rem] sm:grid-cols-[10rem_1fr_6.5rem] items-center gap-2',
                  'rounded-md px-1.5 py-1 text-left transition-colors',
                  'hover:bg-surface-2 focus-visible:bg-surface-2 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
                  active === i && 'bg-surface-2',
                )}
              >
                <span className="truncate text-xs text-fg" title={d.keyword}>
                  {d.keyword}
                </span>
                <span aria-hidden className="relative h-4">
                  {/* 0 기준선 */}
                  <span className="absolute inset-y-[-4px] left-1/2 w-px bg-fg-subtle/50" />
                  <span
                    className={cx(
                      'absolute inset-y-0',
                      // 데이터 끝만 둥글게(4px), 기준선 쪽은 각지게
                      up ? 'left-1/2 rounded-r bg-emerald-600' : 'right-1/2 rounded-l bg-rose-500',
                    )}
                    style={{ width }}
                  />
                </span>
                <span
                  className={cx(
                    'text-right text-xs font-semibold tabular-nums',
                    // rose-700 — 600 은 마우스를 올린 줄 배경(surface-2)에서 4.3:1 로 기준에 못 미친다
                    up ? 'text-emerald-700 dark:text-emerald-400' : 'text-rose-700 dark:text-rose-400',
                  )}
                >
                  {fmtDiff(d.diff)}
                </span>
              </button>
            </li>
          );
        })}
      </ul>

      {/* 툴팁 대신 아래 한 줄 — 위치 계산 없이 키보드 포커스에도 똑같이 뜬다 */}
      <p className="mt-2 min-h-5 text-[11px] text-fg-subtle tabular-nums" aria-live="polite">
        {shown ? (
          <>
            <span className="font-semibold text-fg-muted">{shown.keyword}</span>
            {' · '}이번 {fmtValue(shown.curr)} · 이전 {fmtValue(shown.prev)}
            {shown.rows > 1 && ` · ${shown.rows}개 행(기기·캠페인·전환유형) 합계`}
          </>
        ) : (
          `키워드 단위로 합산 · 증가·감소 각 상위 ${PER_SIDE}개`
        )}
      </p>
    </ChartCard>
  );
}
