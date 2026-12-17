import { MEDIA_ORDER, mediaLabel } from '@/lib/marketingMeta';
import type {
  Decomposition,
  DecompositionCell,
  DecompositionFactor,
  DecompositionTarget,
} from '@/types/marketing';

/**
 * 기여도 분해(기능 A) 화면용 가공 — 계산은 하지 않는다.
 *
 * 분해 자체는 백엔드 `app/services/insight/decomposition.py` 한 곳에서 끝난다. 여기서는
 * 그 칸들을 요인별·매체별로 더하고 폭포 차트 좌표를 만들 뿐이다. 칸을 더한 합은
 * 항상 실제 증감과 같다(백엔드 항등식) — 그래서 차트 끝 막대가 당월 합계에 정확히 닿는다.
 *
 * 금액 표기는 백엔드 `insight/wording.py` 의 amount_text 와 같은 규칙이다
 * (매출: 원 단위 정수, 전환수: 소수 한 자리). 화면·코멘트·메일 숫자가 같아야 한다.
 */

const LOCALE = 'ko-KR';

export const TARGET_NAMES: Record<DecompositionTarget, string> = {
  revenue: '매출',
  conversions: '전환수',
};

/** 기여액 — "+1,120,000원" · "-28.3건" · "0원" */
export function amountText(amount: number, target: DecompositionTarget): string {
  if (target === 'conversions') {
    const v = Math.round(amount * 10) / 10;
    if (v === 0) return '0건';
    const body = Math.abs(v).toLocaleString(LOCALE, {
      minimumFractionDigits: 1,
      maximumFractionDigits: 1,
    });
    return `${v > 0 ? '+' : '-'}${body}건`;
  }
  const v = Math.round(amount);
  if (v === 0) return '0원';
  return `${v > 0 ? '+' : '-'}${Math.abs(v).toLocaleString(LOCALE)}원`;
}

/** 기간 합계 — 부호 없이 "89,000,000원" · "740건" */
export function totalText(value: number, target: DecompositionTarget): string {
  if (target === 'conversions') {
    return `${value.toLocaleString(LOCALE, { maximumFractionDigits: 1 })}건`;
  }
  return `${Math.round(value).toLocaleString(LOCALE)}원`;
}

/** "네이버SA 노출 단가" */
export function cellName(cell: DecompositionCell): string {
  return `${mediaLabel(cell.media)} ${cell.label}`;
}

// ── 묶음 · 요인 · 매체 ────────────────────────────────────────────────────────

/** 폭포 차트·표의 요인 순서 — 사슬 순서(광고비 → … → 객단가), 그다음 합친 요인, 끝으로 통째 칸 */
export const FACTOR_ORDER: DecompositionFactor[] = [
  'budget',
  'imp_per_cost',
  'ctr',
  'cvr',
  'aov',
  'rev_per_click',
  'roas',
  'conv_per_cost',
  'new_media',
  'stopped_media',
  'undecomposable',
  'no_revenue_media',
];

export interface Step {
  key: string;
  label: string;
  amount: number;
  /** 행 아래 작은 설명 — 묶음 보기에서 무엇을 묶었는지 */
  hint?: string;
}

export type BreakdownView = 'group' | 'factor' | 'media';

export const BREAKDOWN_VIEWS: { key: BreakdownView; label: string }[] = [
  { key: 'group', label: '두 묶음' },
  { key: 'factor', label: '요인별' },
  { key: 'media', label: '매체별' },
];

/** 이보다 작은 합은 0으로 본다 — 부동소수 찌꺼기로 빈 막대가 생기지 않게 */
const EPSILON = 1e-6;

/** 유입 / 클릭 가치 / 기타 — 첫 문장과 같은 묶음(A11) */
export function groupSteps(d: Decomposition): Step[] {
  const steps: Step[] = [
    { key: 'inflow', label: '유입', amount: d.inflow, hint: '광고비 · 노출 단가 · 클릭률' },
    {
      key: 'click_value',
      label: '클릭 가치',
      amount: d.click_value,
      hint: d.target === 'conversions' ? '전환율' : '전환율 · 객단가',
    },
  ];
  if (Math.abs(d.other) > EPSILON) {
    steps.push({ key: 'other', label: '기타', amount: d.other, hint: '신규 · 중단 매체 등' });
  }
  return steps;
}

export function factorSteps(d: Decomposition): Step[] {
  const sums = new Map<DecompositionFactor, { label: string; amount: number }>();
  for (const c of d.cells) {
    const s = sums.get(c.factor) ?? { label: c.label, amount: 0 };
    s.amount += c.amount;
    sums.set(c.factor, s);
  }
  return FACTOR_ORDER.flatMap((f) => {
    const s = sums.get(f);
    return s && Math.abs(s.amount) > EPSILON ? [{ key: f, label: s.label, amount: s.amount }] : [];
  });
}

/** 매체 순서는 MEDIA_ORDER — 다른 차트와 같은 자리에 같은 매체가 오게 한다 */
export function orderMedia(names: Iterable<string>): string[] {
  const present = new Set(names);
  const known = MEDIA_ORDER.filter((m) => present.has(m));
  const rest = [...present].filter((m) => !MEDIA_ORDER.includes(m)).sort();
  return [...known, ...rest];
}

export function mediaSteps(d: Decomposition): Step[] {
  const sums = new Map<string, number>();
  for (const c of d.cells) sums.set(c.media, (sums.get(c.media) ?? 0) + c.amount);
  return orderMedia(sums.keys()).flatMap((m) => {
    const amount = sums.get(m)!;
    return Math.abs(amount) > EPSILON ? [{ key: m, label: mediaLabel(m), amount }] : [];
  });
}

export function stepsFor(d: Decomposition, view: BreakdownView): Step[] {
  if (view === 'factor') return factorSteps(d);
  if (view === 'media') return mediaSteps(d);
  return groupSteps(d);
}

// ── 폭포 차트 좌표 ────────────────────────────────────────────────────────────

export interface WaterfallBar {
  key: string;
  label: string;
  hint?: string;
  kind: 'total' | 'up' | 'down';
  /** 막대가 덮는 구간의 값(원 또는 건) — 합계 막대는 0부터 */
  from: number;
  to: number;
  amount: number;
}

/** 비교 기준 합계 → 단계별 증감 → 대상 합계. 마지막 단계의 to 는 대상 합계와 같다 */
export function waterfallBars(
  d: Decomposition,
  steps: Step[],
  labels: { prev: string; curr: string },
): WaterfallBar[] {
  const bars: WaterfallBar[] = [
    { key: '__prev', label: labels.prev, kind: 'total', from: 0, to: d.prev_total, amount: d.prev_total },
  ];
  let level = d.prev_total;
  for (const s of steps) {
    bars.push({
      key: s.key,
      label: s.label,
      hint: s.hint,
      kind: s.amount >= 0 ? 'up' : 'down',
      from: level,
      to: level + s.amount,
      amount: s.amount,
    });
    level += s.amount;
  }
  bars.push({ key: '__curr', label: labels.curr, kind: 'total', from: 0, to: d.curr_total, amount: d.curr_total });
  return bars;
}

/** 가로축 범위 — 0을 포함하고, 중간 누적이 0 아래로 내려가도 잘리지 않게 */
export function waterfallDomain(bars: WaterfallBar[]): [number, number] {
  const values = bars.flatMap((b) => [b.from, b.to]);
  const lo = Math.min(0, ...values);
  const hi = Math.max(0, ...values);
  return hi === lo ? [lo, lo + 1] : [lo, hi];
}

// ── 매체 × 요인 표 ────────────────────────────────────────────────────────────

export interface MediaFactorRow {
  media: string;
  amounts: Partial<Record<DecompositionFactor, number>>;
  total: number;
  smallSample: boolean;
}

export function mediaFactorTable(d: Decomposition): {
  factors: { key: DecompositionFactor; label: string }[];
  rows: MediaFactorRow[];
  columnTotals: Partial<Record<DecompositionFactor, number>>;
} {
  const labels = new Map<DecompositionFactor, string>();
  const byMedia = new Map<string, MediaFactorRow>();
  const columnTotals: Partial<Record<DecompositionFactor, number>> = {};
  for (const c of d.cells) {
    labels.set(c.factor, c.label);
    const row = byMedia.get(c.media) ?? { media: c.media, amounts: {}, total: 0, smallSample: c.small_sample };
    row.amounts[c.factor] = (row.amounts[c.factor] ?? 0) + c.amount;
    row.total += c.amount;
    byMedia.set(c.media, row);
    columnTotals[c.factor] = (columnTotals[c.factor] ?? 0) + c.amount;
  }
  return {
    factors: FACTOR_ORDER.filter((f) => labels.has(f)).map((f) => ({ key: f, label: labels.get(f)! })),
    rows: orderMedia(byMedia.keys()).map((m) => byMedia.get(m)!),
    columnTotals,
  };
}

// ── 요인별 바로가기 (A7) ──────────────────────────────────────────────────────

export interface Shortcut {
  href: string;
  label: string;
  /** 이 매체에만 잇는다(DB 매체 키). 비우면 모든 매체 */
  media?: readonly string[];
}

/**
 * 키워드 순위 모니터링이 다루는 매체 — 네이버 검색광고 키워드 보고서·API 의 평균 노출
 * 순위만 쌓기 때문에(services/rank), 키워드 입찰로 순위가 갈리는 네이버 상품만 해당한다.
 * 브랜드검색(네이버BS)은 자리가 고정이라 순위가 없고, 구글·카카오·DA 는 순위를 모으지 않는다.
 */
export const RANK_MONITOR_MEDIA = ['네이버SA', '네이버PSA'] as const;

/**
 * 요인이 곧 담당 업무라, 같은 서비스 안에서 바로 손볼 화면으로 잇는다(기획 3-2 표).
 * 노출 단가가 끌어내렸으면 순위가 밀렸는지, 클릭률이면 소재가 힘을 잃었는지를 본다.
 * 매체를 가리는 바로가기는 factorShortcuts 로 읽는다 — 이 표를 직접 읽지 않는다.
 */
export const FACTOR_SHORTCUTS: Partial<Record<DecompositionFactor, Shortcut[]>> = {
  imp_per_cost: [{ href: '/rank-monitor', label: '순위 모니터링', media: RANK_MONITOR_MEDIA }],
  ctr: [
    { href: '/image-filter', label: '이미지 정제' },
    { href: '/heading-suggest', label: '헤딩 문구 추천' },
  ],
};

/**
 * 요인 칸 하나에 붙일 바로가기 — 그 요인이 끌어내린 칸에, 그 매체에서 실제로 쓸 수 있는 화면만.
 * "받쳐 준 요인"(매출을 올린 칸)에 "순위 모니터링"을 달면 나아진 요인을 문제처럼 읽게 된다.
 */
export function factorShortcuts(cell: Pick<DecompositionCell, 'factor' | 'media' | 'amount'>): Shortcut[] {
  if (!(cell.amount < 0)) return [];
  return (FACTOR_SHORTCUTS[cell.factor] ?? []).filter(
    (s) => !s.media || s.media.includes(cell.media),
  );
}

/** 요인 하나의 기여액 합 — media 를 주면 그 매체만. 칸이 없으면 null */
export function factorContribution(
  d: Decomposition,
  factor: DecompositionFactor,
  media?: string,
): number | null {
  const cells = d.cells.filter((c) => c.factor === factor && (media === undefined || c.media === media));
  return cells.length ? cells.reduce((sum, c) => sum + c.amount, 0) : null;
}

/** 비교 기준 대비 증감률(%) — 기준이 0이면 null */
export function changeRate(d: Decomposition): number | null {
  return d.prev_total ? d.change / d.prev_total : null;
}
