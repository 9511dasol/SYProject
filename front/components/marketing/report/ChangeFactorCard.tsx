'use client';

import Link from 'next/link';
import { useMemo, useState } from 'react';
import MetricToggle from '@/components/charts/MetricToggle';
import Alert from '@/components/ui/Alert';
import ScrollableTable from '@/components/ui/ScrollableTable';
import { formatPercent } from '@/lib/format';
import { mediaLabel } from '@/lib/marketingMeta';
import type { ComparePeriod, Decomposition, DecompositionCell } from '@/types/marketing';
import {
  BREAKDOWN_VIEWS,
  factorShortcuts,
  TARGET_NAMES,
  amountText,
  cellName,
  changeRate,
  mediaFactorTable,
  stepsFor,
  totalText,
  waterfallBars,
  waterfallDomain,
  type BreakdownView,
  type WaterfallBar,
} from './decomposition';
import { NUM_CELL, STICKY_CELL } from './shared';

type Basis = 'mom' | 'yoy';

const BASIS_LABELS: Record<Basis, string> = { mom: '전월 대비', yoy: '전년 동월 대비' };

/**
 * 요약 탭 "매출이 왜 변했나" 카드 (기능 A · A6·A10·A11).
 *
 * 읽는 순서대로 쌓는다:
 *   1. 첫 문장 — 증감과 "유입 / 클릭 가치" 두 묶음(A11). 요인끼리 크게 상쇄되는 달이
 *      많아서(구글SA: 노출 단가 +1.0억 · 전환율 -0.8억 …) 다섯 요인을 먼저 늘어놓으면
 *      전체 그림이 안 보인다.
 *   2. 끌어내린 요인 3 / 받쳐 준 요인 2 — 섞어 순위를 매기면 플러스 요인이 "원인" 목록에
 *      끼어든다(A10).
 *   3. 폭포 차트 — 기본은 두 묶음, 요인별·매체별로 펼친다.
 *   4. 펼침 — 매체 × 요인 표. 칸을 모두 더하면 실제 증감과 같다.
 *
 * 기능 플래그(is_change_factor_enabled)는 서버가 지킨다 — 꺼져 있으면 /summary 가 분해를
 * 싣지 않으므로 이 카드는 그리지 않고, 액션 제안의 기여액도 붙지 않는다. 화면에서 따로
 * 플래그를 읽지 않는 이유는, 카드·코멘트·메일이 같은 스위치 하나로 함께 켜지고 꺼져야 해서다.
 *
 * "원인" 대신 "변화가 큰 요인"이라고 쓴다 — 계산은 어디가 얼마나 움직였는지까지이고,
 * 왜 움직였는지는 매체 변경 내역에서 확인해야 한다.
 */
export default function ChangeFactorCard({
  mom,
  yoy,
  currentLabel,
  showShortcuts = true,
}: {
  mom?: ComparePeriod | null;
  yoy?: ComparePeriod | null;
  currentLabel: string;
  /** false 면 요인별 바로가기(순위 모니터링 등)를 숨긴다 — dev 의 기업 열람에서는 그 화면이
   *  고른 기업이 아니라 sy 를 보여 주기 때문이다 */
  showShortcuts?: boolean;
}) {
  const available = useMemo(() => {
    const out: { key: Basis; label: string; period: ComparePeriod; d: Decomposition }[] = [];
    if (mom?.decomposition) out.push({ key: 'mom', label: BASIS_LABELS.mom, period: mom, d: mom.decomposition });
    if (yoy?.decomposition) out.push({ key: 'yoy', label: BASIS_LABELS.yoy, period: yoy, d: yoy.decomposition });
    return out;
  }, [mom, yoy]);

  const [basis, setBasis] = useState<Basis>('mom');
  const [view, setView] = useState<BreakdownView>('group');

  if (available.length === 0) return null;
  // 고른 기준이 이 달에는 없으면(예: 전월 데이터 없음) 있는 쪽으로
  const current = available.find((a) => a.key === basis) ?? available[0];
  const { d, period } = current;
  const targetName = TARGET_NAMES[d.target];

  return (
    <section aria-labelledby="change-factor-title">
      <div className="flex items-center justify-between gap-3 mb-2 flex-wrap">
        <h3 id="change-factor-title" className="text-sm font-semibold text-fg flex items-center gap-2">
          <i className="bx bx-git-compare text-primary" aria-hidden />
          {d.target === 'conversions' ? '전환수가' : '매출이'} 왜 변했나
        </h3>
        {available.length > 1 && (
          <MetricToggle
            options={available.map(({ key, label }) => ({ key, label }))}
            value={current.key}
            onChange={setBasis}
            label="변동 요인 비교 기준 선택"
          />
        )}
      </div>

      <div className="rounded-xl border border-border bg-surface-2/40 px-4 py-4 space-y-4">
        {/* 비교 기준 달 자체가 평소 범위 밖이었다는 안내(A12) — 증감을 읽기 전에 봐야 해서 첫 줄 */}
        {d.base_note && <Alert tone="info">{d.base_note}</Alert>}
        {d.notice && (
          <Alert tone="info">
            {d.notice}
            {d.not_collected_media.length > 0 &&
              ` (매출 미수집: ${d.not_collected_media.map(mediaLabel).join(', ')})`}
          </Alert>
        )}

        <Headline d={d} baseLabel={period.label} />

        <div className="grid gap-3 sm:grid-cols-2">
          <FactorList title="끌어내린 요인" icon="bx-trending-down" cells={d.drags} d={d} showShortcuts={showShortcuts} />
          <FactorList title="받쳐 준 요인" icon="bx-trending-up" cells={d.supports} d={d} showShortcuts={showShortcuts} />
        </div>

        <div>
          <div className="flex items-center justify-between gap-3 mb-2 flex-wrap">
            <h4 className="text-xs font-medium text-fg-muted">
              {period.label} → {currentLabel} {targetName} 흐름
            </h4>
            <MetricToggle
              options={BREAKDOWN_VIEWS}
              value={view}
              onChange={setView}
              label="폭포 차트 나눠 보기 선택"
            />
          </div>
          <Waterfall
            d={d}
            bars={waterfallBars(d, stepsFor(d, view), {
              prev: `${period.label} ${targetName}`,
              curr: `${currentLabel} ${targetName}`,
            })}
          />
        </div>

        {d.roas && (
          <p className="text-xs text-fg-muted leading-relaxed">
            ROAS {formatPercent(d.roas.prev_roas, 0)} → {formatPercent(d.roas.curr_roas, 0)}{' '}
            <span className="tabular-nums">({pp(d.roas.curr_roas - d.roas.prev_roas)})</span> ={' '}
            매체 간 예산 이동 <span className="tabular-nums">{pp(d.roas.mix)}</span> + 매체 자체 효율{' '}
            <span className="tabular-nums">{pp(d.roas.rate)}</span>
          </p>
        )}

        <details className="group">
          <summary className="cursor-pointer select-none text-xs font-medium text-fg-muted hover:text-fg flex items-center gap-1">
            <i className="bx bx-chevron-right transition-transform group-open:rotate-90" aria-hidden />
            매체 × 요인 표 펼치기
          </summary>
          <div className="mt-2">
            <MediaFactorTable d={d} />
          </div>
        </details>

        <p className="text-[11px] text-fg-subtle leading-relaxed">
          매체별 증감을 광고비 · 노출 단가 · 클릭률 · 전환율 · 객단가로 나눈 값이며, 모두 더하면 실제
          증감과 같습니다. 요인이 <strong className="font-semibold">왜</strong> 움직였는지는 매체 변경
          내역에서 확인이 필요합니다. 표본이 적은 매체(클릭 30 미만 · 전환 10 미만)는 요인 목록에서
          뺐습니다.
        </p>
      </div>
    </section>
  );
}

function pp(ratio: number): string {
  const v = ratio * 100;
  return `${v > 0 ? '+' : ''}${v.toFixed(1)}%p`;
}

// ── 첫 문장 (A11) ─────────────────────────────────────────────────────────────

function Headline({ d, baseLabel }: { d: Decomposition; baseLabel: string }) {
  const rate = changeRate(d);
  const name = TARGET_NAMES[d.target];
  const flat = Math.abs(d.change) < (d.target === 'conversions' ? 0.05 : 0.5);
  return (
    <p className="text-sm text-fg leading-relaxed">
      {baseLabel} 대비 {name}{' '}
      <strong className="font-semibold tabular-nums">
        {totalText(d.prev_total, d.target)} → {totalText(d.curr_total, d.target)}
      </strong>
      {flat ? (
        <>, 변화 없음.</>
      ) : (
        <>
          {' '}
          (<span className="tabular-nums">{amountText(d.change, d.target)}</span>
          {rate !== null && <span className="tabular-nums">, {rate > 0 ? '+' : ''}{(rate * 100).toFixed(1)}%</span>}).
        </>
      )}{' '}
      유입(클릭수) 쪽 <strong className="font-semibold tabular-nums">{amountText(d.inflow, d.target)}</strong>,
      클릭 가치 쪽 <strong className="font-semibold tabular-nums">{amountText(d.click_value, d.target)}</strong>
      {Math.abs(d.other) >= 0.5 && (
        <>
          , 신규 · 중단 매체 등 <strong className="font-semibold tabular-nums">{amountText(d.other, d.target)}</strong>
        </>
      )}
      입니다.
    </p>
  );
}

// ── 끌어내린 / 받쳐 준 요인 (A10) ─────────────────────────────────────────────

function FactorList({
  title,
  icon,
  cells,
  d,
  showShortcuts,
}: {
  title: string;
  icon: string;
  cells: DecompositionCell[];
  d: Decomposition;
  showShortcuts: boolean;
}) {
  return (
    <div className="rounded-lg border border-border bg-surface px-3 py-2.5">
      <h4 className="text-xs font-medium text-fg-muted flex items-center gap-1.5 mb-1.5">
        <i className={`bx ${icon}`} aria-hidden />
        {title}
      </h4>
      {cells.length === 0 ? (
        <p className="text-xs text-fg-subtle">없음</p>
      ) : (
        <ol className="space-y-2">
          {cells.map((c, i) => (
            <li key={`${c.media}-${c.factor}`} className="text-sm">
              <div className="flex items-baseline gap-2">
                <span className="w-4 shrink-0 text-xs text-fg-subtle tabular-nums">{i + 1}</span>
                <span className="flex-1 min-w-0 truncate text-fg-body">{cellName(c)}</span>
                <span className="shrink-0 font-semibold text-fg tabular-nums">{amountText(c.amount, d.target)}</span>
              </div>
              <FactorDetail cell={c} showShortcuts={showShortcuts} />
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

/**
 * 요인 한 줄 아래의 "언제부터 · 어디서 확인 · 무엇을 물을지 · 어디서 손볼지".
 *
 * 변화 시작일(A13)은 일별 값이 계단처럼 바뀐 날이 뚜렷할 때만 서버가 준다. 그 날짜와
 * 확인할 매체 메뉴, 고객사에 그대로 보낼 확인 질문(A14)을 붙인다 — 광고 계정이 고객사
 * 소유라 담당자도 설정 변경을 직접 볼 수 없는 경우가 많기 때문이다.
 */
function FactorDetail({ cell, showShortcuts }: { cell: DecompositionCell; showShortcuts: boolean }) {
  const st = cell.change_start;
  const shortcuts = showShortcuts ? factorShortcuts(cell) : [];
  const [copied, setCopied] = useState(false);
  if (!st && shortcuts.length === 0) return null;

  async function copyQuestion(text: string) {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      /* clipboard 접근 불가 환경 무시 — 질문 문장은 화면에 그대로 보인다 */
    }
  }

  return (
    <div className="ml-6 mt-1 space-y-1 text-[11px] leading-relaxed">
      {st && (
        <>
          <p className="text-fg-muted tabular-nums">
            <i className="bx bx-calendar-event mr-1 align-[-1px]" aria-hidden />
            {st.text}
            <span className="text-fg-subtle"> · 확인할 곳: {st.history_hint}</span>
          </p>
          <div className="flex items-start gap-1.5">
            <p className="flex-1 min-w-0 text-fg-subtle">“{st.question}”</p>
            <button
              type="button"
              onClick={() => copyQuestion(st.question)}
              className="shrink-0 inline-flex items-center gap-0.5 rounded px-1.5 py-0.5 text-fg-muted hover:bg-surface-3 hover:text-fg"
              aria-label="고객사 확인 질문 복사"
            >
              <i className={`bx ${copied ? 'bx-check' : 'bx-copy'}`} aria-hidden />
              {copied ? '복사됨' : '질문 복사'}
            </button>
          </div>
        </>
      )}
      {shortcuts.length > 0 && (
        <p className="flex flex-wrap gap-x-2">
          {shortcuts.map((s) => (
            <Link key={s.href} href={s.href} className="text-primary hover:underline">
              {s.label} <i className="bx bx-right-arrow-alt align-[-1px]" aria-hidden />
            </Link>
          ))}
        </p>
      )}
    </div>
  );
}

// ── 폭포 차트 (A6) ────────────────────────────────────────────────────────────

const BAR_CLS: Record<WaterfallBar['kind'], string> = {
  total: 'bg-chart-total',
  up: 'bg-chart-up',
  down: 'bg-chart-down',
};

/**
 * 가로 폭포 차트 — div 로 그린다(MediaShareBars 와 같은 이유: 한글 요인 이름이 길고,
 * 값이 텍스트라 그대로 읽히고 복사된다). 각 막대는 직전 누적에서 시작해 증감만큼 뻗는다.
 * 증감 막대는 색(파랑·빨강)과 함께 값에 부호를 적어, 색을 구분하지 못해도 읽힌다.
 */
function Waterfall({ d, bars }: { d: Decomposition; bars: WaterfallBar[] }) {
  const [lo, hi] = waterfallDomain(bars);
  const span = hi - lo;
  const x = (v: number) => ((v - lo) / span) * 100;
  const [hover, setHover] = useState<string | null>(null);
  const active = bars.find((b) => b.key === hover);

  return (
    <div>
      <ul className="space-y-1.5" onMouseLeave={() => setHover(null)}>
        {bars.map((b) => {
          const left = x(Math.min(b.from, b.to));
          const width = Math.max(x(Math.max(b.from, b.to)) - left, 0.6);
          const valueText = b.kind === 'total' ? totalText(b.amount, d.target) : amountText(b.amount, d.target);
          return (
            <li
              key={b.key}
              tabIndex={0}
              onMouseEnter={() => setHover(b.key)}
              onFocus={() => setHover(b.key)}
              onBlur={() => setHover(null)}
              aria-label={`${b.label} ${valueText}`}
              className={`flex items-center gap-3 rounded-md px-1 py-0.5 outline-none focus-visible:ring-2 focus-visible:ring-primary ${
                hover === b.key ? 'bg-surface-3/60' : ''
              }`}
            >
              <span className="w-24 sm:w-32 shrink-0 min-w-0">
                <span className={`block truncate text-xs ${b.kind === 'total' ? 'font-semibold text-fg' : 'text-fg-body'}`}>
                  {b.label}
                </span>
                {b.hint && <span className="block truncate text-[10px] text-fg-subtle">{b.hint}</span>}
              </span>
              <span className="relative flex-1 min-w-0 h-3" aria-hidden>
                <span
                  className={`absolute top-0 h-full rounded-[3px] ${BAR_CLS[b.kind]}`}
                  style={{ left: `${left}%`, width: `${width}%` }}
                />
              </span>
              <span
                className={`w-28 sm:w-32 shrink-0 text-right text-xs tabular-nums ${
                  b.kind === 'total' ? 'font-semibold text-fg' : 'text-fg-body'
                }`}
              >
                {valueText}
              </span>
            </li>
          );
        })}
      </ul>
      <p className="mt-2 min-h-4 text-[11px] text-fg-subtle tabular-nums" aria-live="polite">
        {active && active.kind !== 'total'
          ? `${active.label}: ${totalText(active.from, d.target)} → ${totalText(active.to, d.target)} (${amountText(active.amount, d.target)})`
          : '막대에 마우스를 올리면 누적 값이 보입니다.'}
      </p>
    </div>
  );
}

// ── 매체 × 요인 표 ────────────────────────────────────────────────────────────

function MediaFactorTable({ d }: { d: Decomposition }) {
  const { factors, rows, columnTotals } = mediaFactorTable(d);
  return (
    <ScrollableTable hint="옆으로 밀어서 나머지 요인을 볼 수 있어요">
      <table className="min-w-full text-sm">
        <thead>
          <tr>
            <th scope="col" className={`px-3 py-2 text-xs font-medium whitespace-nowrap text-left ${STICKY_CELL}`}>
              매체
            </th>
            {factors.map((f) => (
              <th key={f.key} scope="col" className="px-3 py-2 text-xs font-medium whitespace-nowrap text-right">
                {f.label}
              </th>
            ))}
            <th scope="col" className="px-3 py-2 text-xs font-medium whitespace-nowrap text-right">
              합계
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r, i) => (
            <tr key={r.media} className={i % 2 === 0 ? 'tr-even' : 'tr-odd'}>
              <td className={`px-3 py-2 font-medium whitespace-nowrap ${STICKY_CELL}`}>
                {mediaLabel(r.media)}
                {r.smallSample && <span className="badge badge-neutral ml-1.5">표본 적음</span>}
              </td>
              {factors.map((f) => (
                <td key={f.key} className={NUM_CELL}>
                  {r.amounts[f.key] === undefined ? (
                    <span className="text-fg-subtle">–</span>
                  ) : (
                    amountText(r.amounts[f.key]!, d.target)
                  )}
                </td>
              ))}
              <td className={`${NUM_CELL} font-semibold`}>{amountText(r.total, d.target)}</td>
            </tr>
          ))}
          <tr className="border-t border-border">
            <td className={`px-3 py-2 font-semibold whitespace-nowrap ${STICKY_CELL}`}>합계</td>
            {factors.map((f) => (
              <td key={f.key} className={`${NUM_CELL} font-semibold`}>
                {amountText(columnTotals[f.key] ?? 0, d.target)}
              </td>
            ))}
            <td className={`${NUM_CELL} font-semibold`}>{amountText(d.change, d.target)}</td>
          </tr>
        </tbody>
      </table>
    </ScrollableTable>
  );
}
