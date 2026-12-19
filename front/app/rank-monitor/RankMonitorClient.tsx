'use client';

import { useMemo, useRef, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import Button from '@/components/ui/Button';
import DataTable, { type Column } from '@/components/ui/DataTable';
import { Input, Select, Textarea } from '@/components/ui/Field';
import Modal from '@/components/ui/Modal';
import { useToast } from '@/components/providers/ToastProvider';
import { useFileDrop } from '@/hooks/useFileDrop';
import {
  formatCount,
  formatDate,
  formatDateTime,
  formatDecimal,
  formatNumber,
  formatWon,
} from '@/lib/format';
import { queryKeys } from '@/lib/queryKeys';
import { cx } from '@/lib/cx';
import {
  createRankWatches,
  deleteRankWatch,
  fetchBidEstimate,
  fetchCollectStatus,
  fetchKeywordInsight,
  fetchRankAlerts,
  fetchRankHistory,
  fetchRankWatches,
  runRankAlerts,
  runRankCollect,
  updateRankWatch,
  uploadRankReport,
} from '@/lib/rankMonitorClient';
import type {
  AlertSummary,
  KeywordInsight,
  RankWatch,
  RankWatchListResponse,
  SnapshotUploadResponse,
  WatchCreateResult,
  WatchDevice,
  WatchUpdatePayload,
} from '@/types/rankMonitor';
import RankSparkline from './RankSparkline';
import RankSummaryCards, { computeStats } from './RankSummaryCards';
import RankTrendChart from './RankTrendChart';
import { rankChange, rankLabel, shortDate, trendOf } from './rankTrend';

const DEVICE_LABELS: Record<WatchDevice, string> = { all: '전체', pc: 'PC', mobile: '모바일' };

/** 중요도 색상 태그 — 백엔드 color_tag(String(10))에 그대로 저장되는 값 */
const COLOR_TAGS = [
  { value: '', label: '태그 없음', dot: '' },
  { value: 'red', label: '빨강 (핵심)', dot: 'bg-red-500' },
  { value: 'amber', label: '주황 (주요)', dot: 'bg-amber-500' },
  { value: 'emerald', label: '초록', dot: 'bg-emerald-500' },
  { value: 'blue', label: '파랑', dot: 'bg-blue-500' },
  { value: 'violet', label: '보라', dot: 'bg-violet-500' },
] as const;

function colorDotClass(tag: string | null): string | null {
  return COLOR_TAGS.find((c) => c.value === tag)?.dot || null;
}

/** 오늘 기준 days일 전 — 보고서 기본값은 어제(전일 확정치)다. UTC 가 아니라 로컬 날짜. */
function isoDaysAgo(days: number): string {
  const d = new Date();
  d.setDate(d.getDate() - days);
  const pad = (x: number) => String(x).padStart(2, '0');
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

function rankText(rank: number | null): string {
  if (rank === null) return '노출 없음';
  return `${(Math.round(rank * 10) / 10).toLocaleString('ko-KR')}위`;
}

/** 월간 검색 수 표기. 매체가 "10 미만"으로 뭉뚱그린 쪽은 그대로 알려 준다.
 *
 *  인자 타입이 `undefined` 까지 받는 이유: 이 응답은 조회 실패 시 사유만 담아
 *  내려오므로 지표 필드가 비어 있을 수 있다 — 생성된 타입이 그 사실을 알려 준다. */
function searchVolumeText(insight: KeywordInsight): string {
  const part = (count: number | null | undefined, low: boolean | undefined) =>
    low ? '10 미만' : count == null ? null : formatCount(count);
  const pc = part(insight.monthly_pc, insight.pc_low_volume);
  const mobile = part(insight.monthly_mobile, insight.mobile_low_volume);
  if (pc === null && mobile === null) return '-';
  return `PC ${pc ?? '-'} · 모바일 ${mobile ?? '-'}`;
}

/** 경쟁 지표 한 칸 */
function InsightCell({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-xl bg-surface-2/60 border border-border-soft px-2 py-2.5">
      <dt className="text-[11px] text-fg-subtle">{label}</dt>
      <dd className="mt-0.5 text-sm font-semibold text-fg tabular-nums">{value}</dd>
    </div>
  );
}

/** 알림 결과를 한 문장으로 — 보냈는지, 못 보냈다면 왜인지까지 같이 말한다 */
function alertSentence(alerts: AlertSummary): string | null {
  const total = alerts.drops + alerts.recoveries;
  if (total === 0) return null;
  const what = [
    alerts.drops > 0 ? `하락 ${alerts.drops}건` : null,
    alerts.recoveries > 0 ? `회복 ${alerts.recoveries}건` : null,
  ].filter(Boolean).join(' · ');
  return alerts.sent
    ? `${what} 알림을 보냈습니다.`
    : `${what}이 감지됐지만 보내지 못했습니다 — ${alerts.skipped_reason ?? '알 수 없는 사유'}`;
}

/**
 * 감시 하나의 상태 — 백엔드 판정(status·latest·is_breached·streak)을 한 값으로 접는다.
 * 뱃지·요약 배너·필터·정렬이 전부 이 하나를 보게 해서 서로 어긋나지 않게 한다.
 */
type WatchState =
  | 'breached'
  | 'collect_error'
  | 'warning'
  | 'no_impression'
  | 'ok'
  | 'no_data'
  | 'paused';

/** order 는 목록 기본 정렬 순서다 — 손봐야 할 것이 위로 온다 */
const WATCH_STATE_META: Record<
  WatchState,
  { label: string; badge: string; icon: string; order: number }
> = {
  breached: { label: '하락', badge: 'badge-danger', icon: 'bx-trending-down', order: 0 },
  // 수집이 막혀 있으면 순위 판정 자체가 낡은 값이다 — 손봐야 할 것 쪽에 둔다.
  collect_error: { label: '수집 오류', badge: 'badge-warn', icon: 'bx-link-external', order: 1 },
  warning: { label: '주의', badge: 'badge-amber', icon: 'bx-error', order: 2 },
  no_impression: { label: '노출 없음', badge: 'badge-warn', icon: 'bx-low-vision', order: 3 },
  ok: { label: '정상', badge: 'badge-success', icon: 'bx-check', order: 4 },
  no_data: { label: '기록 없음', badge: 'badge-neutral', icon: 'bx-time-five', order: 5 },
  paused: { label: '일시정지', badge: 'badge-neutral', icon: 'bx-pause', order: 6 },
};

/** 요약 배너·필터 칩에 띄울 상태 — '정상'은 손댈 일이 없어 뺀다 */
const ATTENTION_STATES: WatchState[] = [
  'breached', 'collect_error', 'warning', 'no_impression',
];

function watchState(w: RankWatch): WatchState {
  if (w.status === 'paused') return 'paused';
  // 수집이 실패하고 있으면 그 사실이 먼저다. 낡은 '정상'을 보여 주면
  // 지금도 괜찮은 줄 알게 된다.
  if (w.last_error_code) return 'collect_error';
  if (!w.latest) return 'no_data';
  if (w.is_breached) return 'breached';
  if (w.breach_streak > 0) return 'warning';
  if (w.latest.avg_rank === null) return 'no_impression';
  return 'ok';
}

/** 검색 비교용 — 대소문자·공백 차이를 무시한다('검색광고대행'으로 '검색광고 대행'을 찾게) */
function normalizeForSearch(s: string): string {
  return s.toLowerCase().replace(/\s+/g, '');
}

/** 값이 없는 쪽(기록 없음·노출 없음·변화 없음)은 정렬 방향과 무관하게 맨 뒤로 보낸다 */
function byNullableNumber(a: number | null, b: number | null, dir: 1 | -1): number {
  if (a === null && b === null) return 0;
  if (a === null) return 1;
  if (b === null) return -1;
  return (a - b) * dir;
}

const latestRank = (w: RankWatch) => w.latest?.avg_rank ?? null;

const WATCH_SORTS = {
  // 손봐야 할 것부터 올리고, 같은 상태면 **최근 매출이 큰 키워드**를 먼저 — 하락이
  // 여럿일 때 무엇부터 손볼지는 "얼마짜리 키워드인가"가 정한다. 매출도 같으면(또는
  // 성과 데이터가 없으면) 연속 이탈이 긴 쪽이 먼저다.
  attention: {
    label: '손볼 순서',
    compare: (a: RankWatch, b: RankWatch) => {
      const byState = WATCH_STATE_META[watchState(a)].order - WATCH_STATE_META[watchState(b)].order;
      if (byState !== 0) return byState;
      const revenue = (w: RankWatch) => w.performance?.conv_amount ?? -1;
      const byRevenue = revenue(b) - revenue(a);
      return byRevenue !== 0 ? byRevenue : b.breach_streak - a.breach_streak;
    },
  },
  drop: {
    label: '직전 대비 하락 큰 순',
    // delta 가 클수록(양수) 순위 숫자가 커진 것 = 많이 떨어진 것
    compare: (a: RankWatch, b: RankWatch) =>
      byNullableNumber(rankChange(a)?.delta ?? null, rankChange(b)?.delta ?? null, -1),
  },
  rankWorst: {
    label: '현재 순위 낮은 순',
    compare: (a: RankWatch, b: RankWatch) => byNullableNumber(latestRank(a), latestRank(b), -1),
  },
  rankBest: {
    label: '현재 순위 높은 순',
    compare: (a: RankWatch, b: RankWatch) => byNullableNumber(latestRank(a), latestRank(b), 1),
  },
  revenue: {
    label: '최근 7일 매출 큰 순',
    compare: (a: RankWatch, b: RankWatch) =>
      byNullableNumber(a.performance?.conv_amount ?? null, b.performance?.conv_amount ?? null, -1),
  },
  keyword: {
    label: '키워드 이름순',
    compare: (a: RankWatch, b: RankWatch) => a.keyword.localeCompare(b.keyword, 'ko'),
  },
} as const;

type WatchSortKey = keyof typeof WATCH_SORTS;

/** 목록의 상태 뱃지 */
function StatusBadge({ watch }: { watch: RankWatch }) {
  const state = watchState(watch);
  const meta = WATCH_STATE_META[state];
  // 수집 오류는 원인마다 할 일이 다르다 — 코드별 문구를 뱃지에 붙여 준다.
  const label =
    state === 'collect_error' && watch.last_error_code === 'KEYWORD_NOT_FOUND'
      ? '계정에 없음'
      : meta.label;
  return (
    <span
      className={`badge ${meta.badge} whitespace-nowrap`}
      title={state === 'collect_error' ? watch.last_error_message ?? undefined : undefined}
    >
      <i className={`bx ${meta.icon} text-sm`} />
      {label}
    </span>
  );
}

/**
 * 직전 기록 대비 순위 변화 — '5.2위' 옆의 ▲0.8 / ▼1.2.
 *
 * 숫자가 작을수록 좋은 지표라 "줄었다 = 올랐다"다. 색·화살표는 rankChange 가 푼
 * direction 만 보고 고른다.
 */
function RankChangeChip({ watch }: { watch: RankWatch }) {
  const change = rankChange(watch);
  if (!change) return null;
  const prevRank = change.prev.avg_rank as number;
  const title = `직전 기록(${shortDate(change.prev.stat_date)} ${rankLabel(prevRank)}) 대비`;
  // 화면 낭독기는 역할 없는 span 의 aria-label 을 읽지 않는다 — 기호(▲·–)는 숨기고
  // 뜻을 sr-only 문장으로 둔다. title 은 마우스 툴팁용이다.
  if (change.direction === 'flat') {
    return (
      <span className="text-[11px] text-fg-subtle" title={title}>
        <span aria-hidden>–</span>
        <span className="sr-only">{title} 변동 없음</span>
      </span>
    );
  }
  const up = change.direction === 'up';
  const amount = Math.abs(change.delta).toFixed(1);
  return (
    <span
      className={cx(
        'text-[11px] font-semibold',
        up ? 'text-emerald-600 dark:text-emerald-400' : 'text-rose-600 dark:text-rose-400',
      )}
      title={title}
    >
      <span aria-hidden>
        {up ? '▲' : '▼'}
        {amount}
      </span>
      <span className="sr-only">
        {title} {amount}위 {up ? '상승' : '하락'}
      </span>
    </span>
  );
}

/**
 * 목록 위의 상태 요약 + 필터 칩.
 *
 * 예전에는 "하락"이 표 안 어딘가에만 떴다 — 수백 건을 감시하면 스크롤로 눈에 띄길
 * 기다려야 했다. 지금은 건수를 먼저 보여주고, 누르면 그 상태만 남긴다.
 */
function WatchStatusBar({
  counts,
  total,
  active,
  onSelect,
}: {
  counts: Record<WatchState, number>;
  total: number;
  active: WatchState | null;
  onSelect: (s: WatchState | null) => void;
}) {
  const attention = ATTENTION_STATES.filter((s) => counts[s] > 0);
  const urgent = counts.breached + counts.warning;

  return (
    <div
      className={cx(
        'rounded-2xl border px-4 py-3 space-y-2',
        urgent > 0
          ? 'border-badge-danger-bdr bg-badge-danger-bg'
          : 'border-border bg-surface-2/60',
      )}
    >
      <p
        className={cx(
          'text-sm font-semibold flex items-center gap-2',
          urgent > 0 ? 'text-badge-danger-fg' : 'text-fg-muted',
        )}
      >
        <i className={`bx ${urgent > 0 ? 'bx-error' : 'bx-check-circle'} text-base`} aria-hidden />
        {urgent > 0
          ? `목표를 벗어난 키워드 ${urgent}건`
          : '목표를 벗어난 키워드가 없습니다'}
        <span className="font-normal opacity-80">· 전체 {total}건 감시 중</span>
      </p>

      {attention.length > 0 && (
        <div className="flex items-center gap-1.5 flex-wrap">
          <FilterChip label={`전체 ${total}`} on={active === null} onClick={() => onSelect(null)} />
          {attention.map((s) => (
            <FilterChip
              key={s}
              label={`${WATCH_STATE_META[s].label} ${counts[s]}`}
              icon={WATCH_STATE_META[s].icon}
              on={active === s}
              onClick={() => onSelect(active === s ? null : s)}
            />
          ))}
        </div>
      )}
    </div>
  );
}

function FilterChip({
  label,
  icon,
  on,
  onClick,
}: {
  label: string;
  icon?: string;
  on: boolean;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-pressed={on}
      className={cx(
        'inline-flex items-center gap-1 rounded-full border px-2.5 py-1 text-xs font-medium transition-colors',
        on
          ? 'border-primary bg-primary text-white'
          : 'border-border bg-surface text-fg-muted hover:text-fg hover:border-border-strong',
      )}
    >
      {icon && <i className={`bx ${icon} text-sm`} aria-hidden />}
      {label}
    </button>
  );
}

type ToleranceMode = RankWatch['tolerance_mode'];

/** 자동 허용 오차 규칙(기록 몇 건부터·대기값·범위) — 목록 응답이 서버 상수를 그대로 내려 준다 */
type AutoToleranceRule = RankWatchListResponse['auto_tolerance'];

/** "±0.42" — 자동값은 소수가 길어 둘째 자리까지만 */
function toleranceText(v: number): string {
  return `±${Number(v.toFixed(2))}`;
}

/**
 * 자동 모드의 현재 상태 한 줄 — 등록 화면(감시 없음)과 수정 화면(감시 있음)이 같이 쓴다.
 * 기록이 모자라 아직 대기값으로 판정 중이면 그 사실과 언제 바뀌는지를 말한다.
 * 숫자는 서버가 준 규칙에서만 가져온다 — 목록을 아직 못 받았으면 숫자 없이 말한다.
 */
function autoToleranceNote(rule: AutoToleranceRule | undefined, watch?: RankWatch): string {
  const after = rule ? `순위 기록이 ${rule.min_records}건 쌓이면` : '순위 기록이 충분히 쌓이면';
  if (!watch) {
    const first = rule ? `처음에는 ${rule.fallback}로 판정하고` : '처음에는 기본값으로 판정하고';
    return `새 키워드는 기록이 없어 ${first}, ${after} 자동으로 전환됩니다.`;
  }
  if (!watch.tolerance_auto_ready) {
    // 대기 중에는 서버가 effective_tolerance 에 대기값을 넣어 준다
    return `순위 기록 ${watch.tolerance_records}건 — ${after} 자동으로 전환됩니다. 그때까지는 ${toleranceText(watch.effective_tolerance)}로 판정합니다.`;
  }
  return `지금 자동값 ${toleranceText(watch.effective_tolerance)} — 최근 순위 ${watch.tolerance_records}건의 평소 변동폭입니다.`;
}

/** 등록·수정 모달이 공유하는 감시 설정 입력값 — 숫자는 검증 전까지 문자열로 둔다 */
interface WatchSettingsForm {
  targetRank: string;
  tolerance: string;
  toleranceMode: ToleranceMode;
  breachesRequired: string;
  cooldownHours: string;
  alertOnNoImpression: boolean;
  colorTag: string;
}

/** 등록 폼 — 공통 설정에 키워드·디바이스가 더해진다 */
interface RegisterForm extends WatchSettingsForm {
  keywords: string;
  device: WatchDevice;
}

const EMPTY_FORM: RegisterForm = {
  keywords: '',
  device: 'all',
  targetRank: '3',
  tolerance: '0.5',
  // 기본은 지금과 같은 직접 입력 0.5 (기획 4-4)
  toleranceMode: 'manual',
  breachesRequired: '2',
  cooldownHours: '24',
  alertOnNoImpression: true,
  colorTag: '',
};

/** 설정 입력을 검증해 등록/PATCH 공용 형태로 바꾼다 — 등록·수정의 규칙이 갈라지지 않게 한 곳에 둔다. */
function parseWatchSettings(form: WatchSettingsForm):
  | { error: string; values?: undefined }
  | {
      error: null;
      values: {
        target_rank: number;
        tolerance: number;
        tolerance_mode: ToleranceMode;
        breaches_required: number;
        cooldown_hours: number;
        alert_on_no_impression: boolean;
        color_tag: string | null;
      };
    } {
  const targetRank = Number(form.targetRank);
  const tolerance = Number(form.tolerance);
  const breachesRequired = Number(form.breachesRequired);
  const cooldownHours = Number(form.cooldownHours);
  if (!Number.isFinite(targetRank) || targetRank < 1 || targetRank > 100) {
    return { error: '목표 순위는 1~100 사이 숫자여야 합니다.' };
  }
  // 자동 모드에서도 직접 입력값은 그대로 보낸다 — 다시 직접 입력으로 돌아올 때 쓰인다
  if (!Number.isFinite(tolerance) || tolerance < 0 || tolerance > 20) {
    return { error: '허용 오차는 0~20 사이 숫자여야 합니다.' };
  }
  if (!Number.isInteger(breachesRequired) || breachesRequired < 1 || breachesRequired > 10) {
    return { error: '연속 이탈 기준은 1~10 사이 정수여야 합니다.' };
  }
  if (!Number.isInteger(cooldownHours) || cooldownHours < 1 || cooldownHours > 720) {
    return { error: '재알림 간격은 1~720 사이 정수(시간)여야 합니다.' };
  }
  return {
    error: null,
    values: {
      target_rank: targetRank,
      tolerance,
      tolerance_mode: form.toleranceMode,
      breaches_required: breachesRequired,
      cooldown_hours: cooldownHours,
      alert_on_no_impression: form.alertOnNoImpression,
      color_tag: form.colorTag || null,
    },
  };
}

/** 등록·수정 모달이 공유하는 설정 필드 묶음. children 은 그리드 첫 칸에 들어간다(등록의 디바이스 선택). */
function WatchSettingsFields({
  form,
  onChange,
  watch,
  autoRule,
  children,
}: {
  form: WatchSettingsForm;
  onChange: (patch: Partial<WatchSettingsForm>) => void;
  /** 수정 모달에서만 — 자동 모드의 지금 값·기록 수를 보여 준다 */
  watch?: RankWatch;
  /** 자동 허용 오차 규칙 — 목록 응답에서. 아직 없으면 안내 문구가 숫자 없이 나온다 */
  autoRule?: AutoToleranceRule;
  children?: React.ReactNode;
}) {
  return (
    <div className="grid grid-cols-2 gap-3">
      {children}
      <Select
        label="중요도 색상"
        value={form.colorTag}
        onChange={(e) => onChange({ colorTag: e.target.value })}
      >
        {COLOR_TAGS.map((c) => (
          <option key={c.value} value={c.value}>{c.label}</option>
        ))}
      </Select>
      <Input
        label="목표 순위"
        type="number"
        min={1}
        max={100}
        value={form.targetRank}
        onChange={(e) => onChange({ targetRank: e.target.value })}
      />
      <Select
        label="허용 오차 방식"
        value={form.toleranceMode}
        onChange={(e) => onChange({ toleranceMode: e.target.value as ToleranceMode })}
        hint={
          form.toleranceMode === 'auto'
            ? autoRule
              ? `키워드마다 최근 ${autoRule.window}건 순위의 평소 변동폭으로 정합니다 (${autoRule.min}~${autoRule.max})`
              : '키워드마다 최근 순위의 평소 변동폭으로 정합니다'
            : '모든 키워드에 같은 값을 씁니다'
        }
      >
        <option value="manual">직접 입력</option>
        <option value="auto">자동 — 평소 변동폭</option>
      </Select>
      {form.toleranceMode === 'auto' ? (
        // 자동이면 입력칸 대신 지금 상태를 말한다. 안정적인 키워드는 좁게(작은 하락도
        // 잡고), 늘 출렁이는 키워드는 넓게(매일 오는 헛알림을 줄인다) 잡힌다.
        <div className="text-xs text-fg-muted rounded-lg bg-surface-2 border border-border px-3 py-2 self-end leading-relaxed">
          <i className="bx bx-info-circle mr-1 align-[-1px] text-primary" aria-hidden />
          {autoToleranceNote(autoRule, watch)}
        </div>
      ) : (
        <Input
          label="허용 오차"
          type="number"
          min={0}
          max={20}
          step={0.5}
          value={form.tolerance}
          onChange={(e) => onChange({ tolerance: e.target.value })}
          hint="목표 3위·오차 0.5면 3.5위까지는 정상"
        />
      )}
      <Input
        label="연속 이탈 기준 (회)"
        type="number"
        min={1}
        max={10}
        value={form.breachesRequired}
        onChange={(e) => onChange({ breachesRequired: e.target.value })}
        hint="연속 몇 번의 기록이 이탈하면 알릴지 — 한 번 튄 값으로 '하락'이 되지 않게"
      />
      <Input
        label="재알림 간격 (시간)"
        type="number"
        min={1}
        max={720}
        value={form.cooldownHours}
        onChange={(e) => onChange({ cooldownHours: e.target.value })}
        hint="오르내림을 반복해도 이 시간 안에는 다시 알리지 않습니다"
      />
      <label className="flex items-center gap-2 pt-6 text-sm text-fg-muted cursor-pointer select-none">
        <input
          type="checkbox"
          checked={form.alertOnNoImpression}
          onChange={(e) => onChange({ alertOnNoImpression: e.target.checked })}
          className="w-4 h-4 rounded accent-blue-600"
        />
        노출 없음도 이탈로 본다
      </label>
    </div>
  );
}

/**
 * viewCompanyId — dev 의 기업 열람(lib/viewCompany.ts)일 때만 준다. 그때는 읽기 전용이라
 * 등록·수정·삭제·수집·알림 평가·업로드 UI 를 숨기고, 조회마다 기업 헤더를 붙인다.
 * 주지 않으면(일반 사용자) 예전 화면 그대로다.
 */
/** 감시 목록의 작업 칸(수정·일시정지·삭제) 제목 — 열람 모드가 이 칸을 뺄 때도 쓴다 */
const ACTIONS_HEADER = '작업';

export default function RankMonitorClient({ viewCompanyId }: { viewCompanyId?: number } = {}) {
  const readOnly = viewCompanyId != null;
  const queryClient = useQueryClient();
  const { toast: pushToast } = useToast();

  const [registerOpen, setRegisterOpen] = useState(false);
  const [form, setForm] = useState<RegisterForm>(EMPTY_FORM);
  const [formError, setFormError] = useState<string | null>(null);
  /** 일부 실패 시 모달에 남겨 보여주는 행별 결과 */
  const [createResults, setCreateResults] = useState<WatchCreateResult[] | null>(null);

  const [statDate, setStatDate] = useState(() => isoDaysAgo(1));
  const [uploadSummary, setUploadSummary] = useState<SnapshotUploadResponse | null>(null);
  /** 자동 수집이 연결됐을 때만 의미가 있다 — 그땐 업로드 칸이 기본으로 접혀 있다 */
  const [uploadOpen, setUploadOpen] = useState(false);
  const fileInputRef = useRef<HTMLInputElement>(null);

  // 상세는 id 만 들고 목록에서 찾아 쓴다. 객체를 그대로 담아 두면 업로드·알림 평가로
  // 목록이 갱신돼도 열려 있는 모달은 옛 수치(연속 이탈·상태)를 계속 보여 준다.
  const [detailWatchId, setDetailWatchId] = useState<number | null>(null);
  const [pendingDelete, setPendingDelete] = useState<RankWatch | null>(null);

  // 수정 모달 — 삭제 후 재등록 없이 목표·알림 설정을 바꿀 수 있게 한다
  // (재등록은 쌓인 순위 이력을 전부 잃는다). 폼은 여는 시점의 값으로 채운다.
  const [editWatchId, setEditWatchId] = useState<number | null>(null);
  const [editForm, setEditForm] = useState<WatchSettingsForm | null>(null);
  const [editError, setEditError] = useState<string | null>(null);

  /* ── 목록 ─────────────────────────────────────────────────────────────── */
  const watchesQuery = useQuery({
    queryKey: queryKeys.rankWatches(viewCompanyId),
    // 함수를 그대로 넘기면 TanStack Query 의 컨텍스트 객체가 viewCompanyId 자리에 들어간다
    queryFn: () => fetchRankWatches(viewCompanyId),
  });
  const watches = watchesQuery.data?.items ?? null;
  // 목록이 갱신되면 열려 있는 상세도 같이 최신이 된다. 삭제됐으면 null 이 되어 닫힌다.
  const detailWatch = watches?.find((w) => w.id === detailWatchId) ?? null;
  const editWatch = watches?.find((w) => w.id === editWatchId) ?? null;

  /* ── 상태 요약·정렬·필터 ──────────────────────────────────────────────── */
  const [stateFilter, setStateFilter] = useState<WatchState | null>(null);

  const stateCounts = useMemo(() => {
    const zero = Object.fromEntries(
      Object.keys(WATCH_STATE_META).map((k) => [k, 0]),
    ) as Record<WatchState, number>;
    for (const w of watches ?? []) zero[watchState(w)] += 1;
    return zero;
  }, [watches]);

  // 서버가 준 순서는 등록순이라 하락이 아래에 묻힌다. 손봐야 할 것부터 올리고,
  // 같은 상태면 **최근 매출이 큰 키워드**를 먼저 보여준다 — 하락이 여럿일 때 무엇부터
  // 손볼지는 "얼마짜리 키워드인가"가 정한다. 매출도 같으면(또는 성과 데이터가 없으면)
  // 연속 이탈이 긴 쪽이 먼저다.
  // 감시가 수백 건이면 상태 칩만으로는 "그 키워드 어디 있지"를 못 찾는다 — 검색과
  // 정렬 기준을 고를 수 있게 한다. 기본 정렬은 위의 '손볼 순서'다.
  const [watchSearch, setWatchSearch] = useState('');
  const [watchSort, setWatchSort] = useState<WatchSortKey>('attention');

  const visibleWatches = useMemo(() => {
    if (!watches) return null;
    const sorted = [...watches].sort(WATCH_SORTS[watchSort].compare);
    const q = normalizeForSearch(watchSearch);
    return sorted.filter(
      (w) =>
        (stateFilter === null || watchState(w) === stateFilter) &&
        (!q || normalizeForSearch(w.keyword).includes(q)),
    );
  }, [watches, stateFilter, watchSearch, watchSort]);

  // 요약 카드와 표(기록이 늦은 키워드 표시)가 같은 통계를 본다.
  const stats = useMemo(() => (watches ? computeStats(watches) : null), [watches]);
  const latestDate = stats?.latestDate ?? null;

  const invalidateAll = () =>
    queryClient.invalidateQueries({ queryKey: queryKeys.allRankWatches() });

  /** 등록 모달을 닫으며 입력과 에러를 비운다 — 다시 열었을 때 지난 흔적이 남지 않게. */
  const closeRegister = () => {
    setRegisterOpen(false);
    setForm(EMPTY_FORM);
    setFormError(null);
    setCreateResults(null);
  };

  /* ── 등록 ─────────────────────────────────────────────────────────────── */
  const create = useMutation({
    mutationFn: createRankWatches,
    onSuccess: (res) => {
      invalidateAll();
      const summary = [
        res.created > 0 ? `등록 ${res.created}건` : null,
        res.skipped > 0 ? `건너뜀 ${res.skipped}건` : null,
        res.errors > 0 ? `실패 ${res.errors}건` : null,
      ].filter(Boolean).join(' · ');

      if (res.skipped === 0 && res.errors === 0) {
        pushToast('success', `감시 키워드를 ${summary} 추가했습니다.`);
        closeRegister();
        return;
      }
      // 수백 건을 올리는 사용자에게는 "몇 번째가 왜 안 됐는지"가 필요하다 —
      // 모달을 닫지 않고 행별 사유를 그대로 보여준다.
      pushToast(res.created > 0 ? 'success' : 'error', summary);
      const failed = res.results.filter((r) => r.status !== 'created');
      setCreateResults(failed);
      // 등록된 키워드는 입력칸에서 빼 준다. 그대로 두면 "다시 등록"을 눌러도
      // 이미 등록된 것들이 또 건너뛰기로 돌아와 모달이 영영 닫히지 않는다.
      setForm((f) => ({ ...f, keywords: failed.map((r) => r.keyword).join('\n') }));
    },
    onError: (err) => {
      // 지난 시도의 실패 목록이 이번 실패의 결과처럼 보이면 안 된다.
      setCreateResults(null);
      pushToast('error', err.message);
    },
  });

  const handleRegister = () => {
    const keywords = [...new Set(
      form.keywords.split('\n').map((k) => k.trim()).filter(Boolean),
    )];
    if (keywords.length === 0) {
      setFormError('감시할 키워드를 한 줄에 하나씩 입력해 주세요.');
      return;
    }
    const parsed = parseWatchSettings(form);
    if (parsed.error !== null) {
      setFormError(parsed.error);
      return;
    }
    setFormError(null);
    create.mutate(
      keywords.map((keyword) => ({ keyword, device: form.device, ...parsed.values })),
    );
  };

  /* ── 설정 수정 ────────────────────────────────────────────────────────── */
  const openEdit = (w: RankWatch) => {
    setEditWatchId(w.id);
    setEditForm({
      targetRank: String(w.target_rank),
      tolerance: String(w.tolerance),
      toleranceMode: w.tolerance_mode,
      breachesRequired: String(w.breaches_required),
      cooldownHours: String(w.cooldown_hours),
      alertOnNoImpression: w.alert_on_no_impression,
      colorTag: w.color_tag ?? '',
    });
    setEditError(null);
  };

  const closeEdit = () => {
    setEditWatchId(null);
    setEditForm(null);
    setEditError(null);
  };

  const update = useMutation({
    mutationFn: ({ id, payload }: { id: number; payload: WatchUpdatePayload }) =>
      updateRankWatch(id, payload),
    onSuccess: () => {
      invalidateAll();
      pushToast('success', '감시 설정을 수정했습니다.');
      closeEdit();
    },
    onError: (err) => pushToast('error', err.message),
  });

  const handleEditSave = () => {
    if (editWatchId === null || !editForm) return;
    const parsed = parseWatchSettings(editForm);
    if (parsed.error !== null) {
      setEditError(parsed.error);
      return;
    }
    setEditError(null);
    update.mutate({ id: editWatchId, payload: parsed.values });
  };

  /* ── 보고서 업로드 ────────────────────────────────────────────────────── */
  const upload = useMutation({
    mutationFn: ({ file, date }: { file: File; date: string }) => uploadRankReport(file, date),
    // 새 업로드를 시작하면 이전 결과를 지운다 — 남겨 두면 이번 업로드가 실패했을 때
    // 지난번 성공 요약이 그대로 보여 방금 올린 파일의 결과로 읽힌다.
    onMutate: () => setUploadSummary(null),
    onSuccess: (res) => {
      invalidateAll();
      setUploadSummary(res);
      pushToast(
        'success',
        `${res.stat_date} 순위를 적재했습니다 — 매칭 ${res.matched_watches}건 (신규 ${res.inserted} · 갱신 ${res.updated})`,
      );
      // 알림은 별도 토스트로 — 적재 성공과 알림 발송은 다른 사건이고,
      // 보내지 못한 경우에는 사유를 읽게 해야 한다.
      const sentence = alertSentence(res.alerts);
      if (sentence) pushToast(res.alerts.sent ? 'success' : 'error', sentence);
    },
    onError: (err) => pushToast('error', err.message),
  });

  /* ── API 자동 수집 ────────────────────────────────────────────────────── */
  const collectStatusQuery = useQuery({
    queryKey: queryKeys.rankCollectStatus(viewCompanyId),
    queryFn: () => fetchCollectStatus(viewCompanyId),
    staleTime: 5 * 60 * 1000,   // 서버 설정이라 자주 바뀌지 않는다
  });
  // 열람 모드에서는 연결 여부가 쓰기 UI(지금 수집·업로드 칸)를 움직이지 않게 한다 — 안내 문구만 본다.
  const collectConfigured = collectStatusQuery.data?.configured ?? false;
  const collectReady = !readOnly && collectConfigured;

  const collect = useMutation({
    mutationFn: (forceResolve: boolean) => runRankCollect(forceResolve),
    onSuccess: (res) => {
      invalidateAll();
      if (res.skipped_reason) {
        pushToast('error', res.skipped_reason);
        return;
      }
      const extra = [
        res.resolved > 0 ? `키워드 ${res.resolved}개 연결` : null,
        res.not_found.length > 0 ? `계정 미발견 ${res.not_found.length}건` : null,
      ].filter(Boolean).join(' · ');
      pushToast(
        'success',
        `${res.stat_date} 순위를 받아왔습니다 — ${res.collected}건${extra ? ` (${extra})` : ''}`,
      );
      const sentence = alertSentence(res.alerts);
      if (sentence) pushToast(res.alerts.sent ? 'success' : 'error', sentence);
    },
    onError: (err) => pushToast('error', err.message),
  });

  /* ── 알림 수동 평가 ───────────────────────────────────────────────────── */
  const runAlerts = useMutation({
    mutationFn: runRankAlerts,
    onSuccess: (res) => {
      invalidateAll();
      const sentence = alertSentence(res);
      if (!sentence) {
        pushToast('success', '지금은 알릴 하락·회복이 없습니다.');
        return;
      }
      pushToast(res.sent ? 'success' : 'error', sentence);
    },
    onError: (err) => pushToast('error', err.message),
  });

  const handleFiles = (files: File[]) => {
    if (!files.length) return;
    if (upload.isPending) {
      // 조용히 무시하면 "왜 안 되지"가 된다 — 진행 중이라는 걸 말해 준다.
      pushToast('error', '앞선 보고서를 적재하는 중입니다. 끝난 뒤에 올려 주세요.');
      return;
    }
    if (!statDate) {
      pushToast('error', '보고서 기준 날짜를 먼저 선택해 주세요.');
      return;
    }
    upload.mutate({ file: files[0], date: statDate });
  };

  // 적재 중에도 드롭 자체는 받는다 — 훅에서 막아 버리면 아무 반응이 없어
  // 왜 안 되는지 알 수 없다. 진행 중이라는 안내는 handleFiles 가 한다.
  const { isDragging, handlers } = useFileDrop(handleFiles);

  /* ── 일시정지 · 재개 ──────────────────────────────────────────────────── */
  const togglePause = useMutation({
    mutationFn: (watch: RankWatch) =>
      updateRankWatch(watch.id, { status: watch.status === 'paused' ? 'active' : 'paused' }),
    onSuccess: (_, watch) => {
      invalidateAll();
      pushToast('success', watch.status === 'paused' ? '감시를 재개했습니다.' : '감시를 일시정지했습니다.');
    },
    onError: (err) => pushToast('error', err.message),
  });

  /* ── 삭제 ─────────────────────────────────────────────────────────────── */
  const remove = useMutation({
    mutationFn: (watch: RankWatch) => deleteRankWatch(watch.id),
    onSuccess: (_, watch) => {
      invalidateAll();
      setPendingDelete(null);
      if (detailWatchId === watch.id) setDetailWatchId(null);
      pushToast('success', `'${watch.keyword}' 감시를 삭제했습니다.`);
    },
    onError: (err) => pushToast('error', err.message),
  });

  /* ── 상세 이력 ────────────────────────────────────────────────────────── */
  const historyQuery = useQuery({
    queryKey: queryKeys.rankWatchHistory(detailWatchId ?? 0, viewCompanyId),
    queryFn: () => fetchRankHistory(detailWatchId as number, undefined, viewCompanyId),
    enabled: detailWatchId !== null,
  });

  const alertsQuery = useQuery({
    queryKey: queryKeys.rankWatchAlerts(detailWatchId ?? 0, viewCompanyId),
    queryFn: () => fetchRankAlerts(detailWatchId as number, undefined, viewCompanyId),
    enabled: detailWatchId !== null,
  });

  // 예상 입찰가는 외부 API 를 디바이스 수만큼 호출한다 — 모달을 열 때만 받고,
  // 목록 무효화에 휩쓸려 다시 받지 않도록 따로 오래 들고 있는다.
  const bidsQuery = useQuery({
    queryKey: queryKeys.rankWatchBids(detailWatchId ?? 0, viewCompanyId),
    queryFn: () => fetchBidEstimate(detailWatchId as number, 5, viewCompanyId),
    enabled: detailWatchId !== null,
    staleTime: 10 * 60 * 1000,
  });

  // 경쟁 지표(검색량·경쟁정도)는 월 단위로 움직이는 값이라 더 오래 들고 있는다.
  const insightQuery = useQuery({
    queryKey: queryKeys.rankWatchInsight(detailWatchId ?? 0, viewCompanyId),
    queryFn: () => fetchKeywordInsight(detailWatchId as number, viewCompanyId),
    enabled: detailWatchId !== null,
    staleTime: 60 * 60 * 1000,
  });

  /* ── 표 컬럼 ──────────────────────────────────────────────────────────── */
  const allColumns: Column<RankWatch>[] = [
    {
      header: '키워드',
      primary: true,
      className: 'whitespace-nowrap',
      cell: (w) => {
        const dot = colorDotClass(w.color_tag);
        return (
          <button
            type="button"
            onClick={() => setDetailWatchId(w.id)}
            className="inline-flex items-center gap-2 font-medium text-fg hover:text-primary"
            title="순위 추이 보기"
          >
            {dot && <span aria-hidden className={cx('w-2 h-2 rounded-full shrink-0', dot)} />}
            {w.keyword}
            <span className="text-[10px] font-normal text-fg-subtle">{DEVICE_LABELS[w.device]}</span>
          </button>
        );
      },
    },
    // 순위·매출 칸은 보조값(목표·ROAS)을 **아랫줄**에 둔다. 한 줄에 나란히 두면
    // 1280px 노트북에서 표가 넘쳐 맨 오른쪽 작업 버튼이 잘렸다.
    {
      header: '현재 순위',
      className: 'whitespace-nowrap tabular-nums',
      cell: (w) => {
        const target = (
          <>
            목표 {w.target_rank}위
            {w.effective_tolerance > 0 && ` (${toleranceText(w.effective_tolerance)}`}
            {w.tolerance_mode === 'auto' &&
              (w.tolerance_auto_ready ? ' · 자동' : ' · 자동 대기')}
            {w.effective_tolerance > 0 && ')'}
          </>
        );
        if (!w.latest) {
          return (
            <span className="inline-flex flex-col items-end sm:items-start leading-tight">
              <span className="text-fg-subtle">-</span>
              <span className="text-[11px] text-fg-subtle">{target}</span>
            </span>
          );
        }
        // 다른 키워드보다 기록이 늦으면(수집이 멈춤) 날짜를 경고색으로 드러낸다. 모두 같은
        // 날이면 요약 카드의 '최근 기록일' 하나로 충분해 줄마다 반복하지 않는다.
        // 일시정지한 감시는 일부러 수집을 멈춘 것이라 경고가 아니다 — 언제 멈췄는지만
        // 회색으로 알려 준다(요약 카드도 일시정지를 세지 않는다).
        const paused = w.status === 'paused';
        const stale = !paused && latestDate !== null && w.latest.stat_date < latestDate;
        return (
          <span className="inline-flex flex-col items-end sm:items-start leading-tight">
            <span className="inline-flex items-center gap-1.5">
              <span className={w.latest.avg_rank === null ? 'text-fg-subtle' : 'font-semibold text-fg'}>
                {rankText(w.latest.avg_rank)}
              </span>
              <RankChangeChip watch={w} />
            </span>
            <span className="text-[11px] text-fg-subtle">
              {stale && (
                <span
                  className="text-badge-amber-fg"
                  title={
                    readOnly
                      ? '다른 키워드보다 기록이 늦습니다'
                      : '다른 키워드보다 기록이 늦습니다 — 수집·업로드를 확인해 주세요'
                  }
                >
                  {shortDate(w.latest.stat_date)} 기록 ·{' '}
                </span>
              )}
              {paused && <span>{shortDate(w.latest.stat_date)} 기록 · </span>}
              {target}
            </span>
          </span>
        );
      },
    },
    {
      header: '최근 14일',
      cell: (w) => (
        <RankSparkline points={trendOf(w)} targetRank={w.target_rank} tolerance={w.effective_tolerance} />
      ),
    },
    {
      header: '최근 7일 매출',
      className: 'whitespace-nowrap tabular-nums',
      hideOnMobile: true,
      cell: (w) => {
        const perf = w.performance;
        // 성과가 한 번도 안 쌓인 것과 매출 0원은 다르다 — 앞의 것만 '-' 로 적는다.
        if (!perf || perf.conv_amount === null) return <span className="text-fg-subtle">-</span>;
        return (
          <span className="inline-flex flex-col leading-tight">
            <span className="font-semibold text-fg">{formatWon(perf.conv_amount)}</span>
            {perf.roas !== null && (
              <span className="text-[11px] text-fg-subtle">ROAS {formatNumber(perf.roas)}%</span>
            )}
          </span>
        );
      },
    },
    {
      header: '상태',
      primary: true,
      cell: (w) => (
        // 모바일 카드에서는 제목 줄에 키워드와 나란히 들어가므로 가로로, 표에서는 세로로 쌓는다
        <span className="inline-flex flex-wrap items-center gap-x-2 gap-y-0.5 sm:flex-col sm:items-start">
          <StatusBadge watch={w} />
          {/* 예전 '연속 이탈 3 / 2회' 칸은 무엇이 무엇인지 읽기 어려웠다 — 뜻을 문장으로 */}
          {w.status !== 'paused' && w.breach_streak > 0 && (
            <span className="text-[11px] font-normal text-badge-danger-fg whitespace-nowrap">
              {w.breach_streak}회 연속 이탈 · 기준 {w.breaches_required}회
            </span>
          )}
        </span>
      ),
    },
    {
      header: ACTIONS_HEADER,
      align: 'right',
      className: 'whitespace-nowrap',
      // 글자 버튼 셋은 표 폭을 넘겨 '수정'이 한 글자씩 세로로 꺾이고 '삭제'가 잘렸다.
      // 아이콘만 두고, 뜻은 title(마우스 툴팁)과 aria-label(스크린리더)로 전한다.
      cell: (w) => {
        const paused = w.status === 'paused';
        return (
          <span className="inline-flex items-center gap-1">
            <Button
              variant="outline"
              size="sm"
              className="px-2!"
              onClick={() => openEdit(w)}
              title="설정 수정 — 목표 순위·알림 기준 (이력은 유지됩니다)"
              aria-label={`'${w.keyword}' 설정 수정`}
            >
              <i className="bx bx-edit-alt text-base" aria-hidden />
            </Button>
            <Button
              variant="outline"
              size="sm"
              className="px-2!"
              onClick={() => togglePause.mutate(w)}
              disabled={togglePause.isPending}
              title={paused ? '감시 재개' : '감시 일시정지'}
              aria-label={`'${w.keyword}' ${paused ? '감시 재개' : '감시 일시정지'}`}
            >
              <i className={`bx ${paused ? 'bx-play' : 'bx-pause'} text-base`} aria-hidden />
            </Button>
            <Button
              variant="ghost"
              size="sm"
              tone="danger"
              className="px-2!"
              onClick={() => setPendingDelete(w)}
              title="감시 삭제"
              aria-label={`'${w.keyword}' 감시 삭제`}
            >
              <i className="bx bx-trash text-base" aria-hidden />
            </Button>
          </span>
        );
      },
    },
  ];
  // 열람 모드에서는 작업 칸(수정·일시정지·삭제)을 통째로 뺀다 — 칸 순서가 바뀌어도 이름으로 고른다.
  const columns = readOnly ? allColumns.filter((c) => c.header !== ACTIONS_HEADER) : allColumns;

  /* ── 렌더 ─────────────────────────────────────────────────────────────── */
  return (
    // 키워드 성과 비교와 같은 폭(7xl). 5xl(1024px)에서는 7개 열이 들어가지 않아
    // 넓은 모니터에서도 표가 잘렸다.
    <div className="max-w-7xl mx-auto px-4 sm:px-6 py-6 sm:py-8 space-y-6">
      <header className="flex items-end justify-between gap-4 flex-wrap">
        <div>
          <h1 className="text-xl font-bold text-fg">키워드 순위 모니터링</h1>
          <p className="mt-1 text-sm text-fg-subtle">
            {readOnly
              ? '이 기업이 감시 중인 키워드의 날짜별 평균 노출 순위와 목표 이탈 현황입니다.'
              : '감시할 키워드를 등록하고 광고시스템의 키워드 보고서를 올리면, 날짜별 평균 노출 순위가 쌓이고 목표 이탈이 연속되면 표시됩니다.'}
          </p>
        </div>
        {!readOnly && (
        <div className="flex items-center gap-2 flex-wrap">
          {collectReady && (
            <Button
              variant="outline"
              size="md"
              onClick={() => collect.mutate(false)}
              isLoading={collect.isPending}
              title="네이버 광고 API로 어제 순위를 받아옵니다 (키워드를 처음 연결할 때는 1분가량 걸립니다)"
            >
              {!collect.isPending && <i className="bx bx-cloud-download text-base" />}
              지금 수집
            </Button>
          )}
          <Button
            variant="outline"
            size="md"
            onClick={() => runAlerts.mutate()}
            isLoading={runAlerts.isPending}
            title="지금 상태로 하락·회복 알림을 평가해 보냅니다"
          >
            {!runAlerts.isPending && <i className="bx bx-bell text-base" />}
            지금 알림 평가
          </Button>
          <Button size="md" onClick={() => setRegisterOpen(true)}>
            <i className="bx bx-plus text-base" />
            감시 키워드 등록
          </Button>
        </div>
        )}
      </header>

      {/* ── 자동 수집 상태 ────────────────────────────────────────────── */}
      {collectStatusQuery.data && (
        <div
          className={cx(
            'flex items-center gap-2.5 rounded-xl border px-4 py-2.5 text-sm flex-wrap',
            collectConfigured
              ? 'border-badge-success-bdr bg-badge-success-bg text-badge-success-fg'
              : 'border-border bg-surface-2/60 text-fg-muted',
          )}
          // 접힌 상태에서 파일을 끌어오면 업로드 칸을 펼쳐 준다 — 날짜를 확인하고 놓게
          // 여기서 바로 받지는 않는다(기본값 '어제'로 모르고 적재되면 되돌리기 어렵다).
          onDragEnter={collectReady ? () => setUploadOpen(true) : undefined}
        >
          <i
            className={`bx ${collectConfigured ? 'bx-check-circle' : 'bx-info-circle'} text-base shrink-0`}
            aria-hidden
          />
          <p className="flex-1 min-w-0">
            {/* 미연결 안내는 "보고서를 올리면…"으로 끝난다 — 열람 모드에서는 할 수 없는 일이라 사실만 적는다 */}
            {readOnly && !collectConfigured
              ? '이 기업은 순위 자동 수집이 연결되어 있지 않아, 키워드 보고서 업로드로 순위가 쌓입니다.'
              : collectStatusQuery.data.message}
            {collectConfigured && (
              <span className="ml-1.5 text-xs opacity-80">매일 자동으로 전일 순위를 받아옵니다.</span>
            )}
          </p>
          {collectReady && (
            <button
              type="button"
              onClick={() => setUploadOpen((v) => !v)}
              aria-expanded={uploadOpen}
              aria-controls="rank-upload-section"
              className="inline-flex items-center gap-1 text-xs font-semibold hover:underline"
            >
              <i className="bx bx-upload text-sm" aria-hidden />
              보고서 직접 올리기
              <i
                className={cx('bx bx-chevron-down text-base transition-transform', uploadOpen && 'rotate-180')}
                aria-hidden
              />
            </button>
          )}
        </div>
      )}

      {/* ── 보고서 업로드 ──────────────────────────────────────────────── */}
      {/* 자동 수집이 연결돼 있으면 업로드는 과거 데이터 채우기·수동 보정용이다 — 화면
          위쪽 큰 자리를 차지하지 않게 접어 둔다. 연결 여부를 받기 전에는 그리지 않는다
          (펼쳤다 접히며 화면이 출렁이지 않게). 조회가 실패하면 펼친 채로 둔다. */}
      {!readOnly && !collectStatusQuery.isPending && (!collectReady || uploadOpen) && (
      <section
        id="rank-upload-section"
        aria-label="키워드 보고서 업로드"
        className="rounded-2xl border border-border bg-surface p-4 sm:p-5 space-y-4"
      >
        <div className="flex items-end gap-3 flex-wrap">
          <div className="w-44">
            <Input
              label="보고서 기준 날짜"
              type="date"
              value={statDate}
              max={isoDaysAgo(0)}
              onChange={(e) => setStatDate(e.target.value)}
              hint="보통 어제 — 보고서가 집계된 날짜"
            />
          </div>
          <div className="flex-1 min-w-60">
            <div
              {...handlers}
              className={cx(
                'rounded-xl border-2 border-dashed px-4 py-5 text-center transition-colors',
                isDragging ? 'border-primary bg-primary-soft' : 'border-border bg-surface-2/50',
                upload.isPending && 'opacity-60',
              )}
            >
              <input
                ref={fileInputRef}
                type="file"
                accept=".csv,.tsv,.txt,.xlsx,.xlsm"
                className="sr-only"
                onChange={(e) => {
                  handleFiles(Array.from(e.target.files ?? []));
                  e.target.value = ''; // 같은 파일을 다시 선택해도 change 가 울리게
                }}
              />
              <p className="text-sm text-fg-muted">
                키워드 보고서(CSV·Excel)를 끌어다 놓거나{' '}
                <button
                  type="button"
                  onClick={() => fileInputRef.current?.click()}
                  disabled={upload.isPending}
                  className="font-semibold text-primary hover:underline disabled:opacity-50"
                >
                  파일 선택
                </button>
              </p>
              <p className="mt-1 text-xs text-fg-subtle">
                {upload.isPending
                  ? '적재 중…'
                  : "'키워드'와 '평균노출순위' 컬럼이 있으면 포맷은 자동으로 알아봅니다. 같은 날짜를 다시 올리면 갱신됩니다."}
              </p>
            </div>
          </div>
        </div>

        {uploadSummary && (
          <div className="rounded-xl bg-surface-2/60 border border-border-soft px-4 py-3 text-xs space-y-1.5">
            <p className="text-fg-muted">
              <span className="font-semibold text-fg">{uploadSummary.stat_date}</span> 적재 결과 —
              매칭 {uploadSummary.matched_watches}건 · 신규 {uploadSummary.inserted}건 · 갱신{' '}
              {uploadSummary.updated}건
            </p>
            {uploadSummary.watches_no_data.length > 0 && (
              <p className="text-badge-amber-fg">
                보고서에 없던 감시 키워드: {uploadSummary.watches_no_data.join(', ')}
              </p>
            )}
            {uploadSummary.unmatched_keywords.length > 0 && (
              <p className="text-fg-subtle">
                감시 미등록 키워드 {uploadSummary.unmatched_keywords.length}개 —{' '}
                {uploadSummary.unmatched_keywords.slice(0, 8).join(', ')}
                {uploadSummary.unmatched_keywords.length > 8 && ' 외'}
              </p>
            )}
            {alertSentence(uploadSummary.alerts) && (
              <p className={uploadSummary.alerts.sent ? 'text-badge-success-fg' : 'text-badge-danger-fg'}>
                {alertSentence(uploadSummary.alerts)}
              </p>
            )}
          </div>
        )}
      </section>
      )}

      {/* ── 목록 ───────────────────────────────────────────────────────── */}
      {watchesQuery.error ? (
        <div className="flex items-start gap-3 rounded-xl bg-badge-danger-bg border border-badge-danger-bdr px-4 py-3">
          <i className="bx bx-error-circle text-badge-danger-fg shrink-0 mt-0.5" />
          <div className="min-w-0 flex-1">
            <p className="text-sm text-badge-danger-fg">{watchesQuery.error.message}</p>
            <Button
              variant="outline"
              size="sm"
              className="mt-2"
              onClick={() => watchesQuery.refetch()}
              isLoading={watchesQuery.isFetching}
            >
              {!watchesQuery.isFetching && <i className="bx bx-refresh text-sm" />}
              다시 시도
            </Button>
          </div>
        </div>
      ) : (
        <>
          {/* 전부 일시정지면 카드가 "기록 없음"처럼 읽혀 아래 표와 어긋난다 — 그땐 숨긴다 */}
          {stats && stats.active > 0 && <RankSummaryCards stats={stats} />}
          {watches && watches.length > 0 && (
            <WatchStatusBar
              counts={stateCounts}
              total={watches.length}
              active={stateFilter}
              onSelect={setStateFilter}
            />
          )}
          {watches && watches.length > 0 && (
            <div className="flex items-center gap-2 flex-wrap">
              <div className="relative flex-1 min-w-48 max-w-sm">
                <i
                  className="bx bx-search absolute left-2.5 top-1/2 -translate-y-1/2 text-fg-subtle text-sm"
                  aria-hidden
                />
                <input
                  type="search"
                  value={watchSearch}
                  onChange={(e) => setWatchSearch(e.target.value)}
                  placeholder="키워드 검색…"
                  aria-label="감시 키워드 검색"
                  className="w-full pl-8 pr-3 py-2 rounded-lg border border-border bg-surface text-sm text-fg
                    placeholder:text-fg-subtle focus:outline-none focus:ring-2 focus:ring-primary"
                />
              </div>
              <label className="inline-flex items-center gap-2 text-xs text-fg-muted">
                정렬
                <select
                  value={watchSort}
                  onChange={(e) => setWatchSort(e.target.value as WatchSortKey)}
                  className="rounded-lg border border-border bg-surface px-2.5 py-2 text-sm text-fg
                    focus:outline-none focus:ring-2 focus:ring-primary"
                >
                  {(Object.keys(WATCH_SORTS) as WatchSortKey[]).map((k) => (
                    <option key={k} value={k}>{WATCH_SORTS[k].label}</option>
                  ))}
                </select>
              </label>
              {visibleWatches && visibleWatches.length !== watches.length && (
                <span className="text-xs text-fg-subtle" aria-live="polite">
                  {watches.length}건 중 {visibleWatches.length}건
                </span>
              )}
            </div>
          )}
          <DataTable
            rows={visibleWatches}
            rowKey={(w) => w.id}
            columns={columns}
            minWidth="min-w-150"
            empty={
              watchSearch.trim()
                ? {
                    icon: 'bx-search-alt',
                    title: `'${watchSearch.trim()}'에 맞는 키워드가 없습니다`,
                    description: stateFilter
                      ? '상태 필터도 함께 걸려 있습니다 — 위에서 "전체"를 눌러 보세요.'
                      : '검색어를 줄이거나 띄어쓰기 없이 입력해 보세요.',
                  }
                : stateFilter
                ? {
                    icon: 'bx-filter-alt',
                    title: `'${WATCH_STATE_META[stateFilter].label}' 상태인 키워드가 없습니다`,
                    description: '위의 필터를 해제하면 전체 목록을 볼 수 있습니다.',
                  }
                : {
                    icon: 'bx-trending-up',
                    title: '감시 중인 키워드가 없습니다',
                    description: readOnly
                      ? '이 기업은 아직 감시 키워드를 등록하지 않았습니다.'
                      : '감시 키워드를 등록하고 키워드 보고서를 올리면 순위 추적이 시작됩니다.',
                  }
            }
          />
        </>
      )}

      {/* ── 등록 모달 ──────────────────────────────────────────────────── */}
      {/* 쓰기 모달(등록·수정·삭제)은 열람 모드에서 그리지 않는다 */}
      {!readOnly && (
      <Modal
        open={registerOpen}
        onClose={closeRegister}
        title="감시 키워드 등록"
        icon="bx-plus-circle"
        busy={create.isPending}
        footer={
          <>
            <Button variant="outline" size="md" onClick={closeRegister} disabled={create.isPending}>
              닫기
            </Button>
            <Button size="md" onClick={handleRegister} isLoading={create.isPending}>
              등록
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <Textarea
            label="키워드"
            required
            rows={4}
            placeholder={'마케팅자동화\n리포트자동화'}
            value={form.keywords}
            onChange={(e) => setForm((f) => ({ ...f, keywords: e.target.value }))}
            hint="한 줄에 하나씩 — 여러 개를 한 번에 등록할 수 있습니다. 아래 설정은 모든 키워드에 같이 적용됩니다."
          />

          <WatchSettingsFields
            form={form}
            onChange={(patch) => setForm((f) => ({ ...f, ...patch }))}
            autoRule={watchesQuery.data?.auto_tolerance}
          >
            <Select
              label="디바이스"
              value={form.device}
              onChange={(e) => setForm((f) => ({ ...f, device: e.target.value as WatchDevice }))}
            >
              <option value="all">전체</option>
              <option value="pc">PC</option>
              <option value="mobile">모바일</option>
            </Select>
          </WatchSettingsFields>

          {formError && (
            <p role="alert" className="text-xs text-badge-danger-fg">{formError}</p>
          )}

          {createResults && createResults.length > 0 && (
            <div className="rounded-xl bg-surface-2/60 border border-border-soft px-4 py-3">
              <p className="text-xs font-semibold text-fg-muted mb-1.5">등록되지 않은 키워드</p>
              <ul className="space-y-1 text-xs text-fg-subtle max-h-32 overflow-y-auto">
                {createResults.map((r) => (
                  <li key={`${r.keyword}-${r.device}`}>
                    <span className="font-medium text-fg-muted">{r.keyword}</span> — {r.reason ?? '알 수 없는 사유'}
                  </li>
                ))}
              </ul>
            </div>
          )}
        </div>
      </Modal>
      )}

      {/* ── 설정 수정 모달 ─────────────────────────────────────────────── */}
      {!readOnly && (
      <Modal
        open={editWatch !== null && editForm !== null}
        onClose={closeEdit}
        title={
          editWatch && (
            <>
              {editWatch.keyword}
              <span className="text-xs font-normal text-fg-subtle">
                {DEVICE_LABELS[editWatch.device]} · 설정 수정
              </span>
            </>
          )
        }
        icon="bx-edit-alt"
        busy={update.isPending}
        footer={
          <>
            <Button variant="outline" size="md" onClick={closeEdit} disabled={update.isPending}>
              취소
            </Button>
            <Button size="md" onClick={handleEditSave} isLoading={update.isPending}>
              저장
            </Button>
          </>
        }
      >
        {editForm && (
          <div className="space-y-4">
            <WatchSettingsFields
              form={editForm}
              onChange={(patch) => setEditForm((f) => (f ? { ...f, ...patch } : f))}
              watch={editWatch ?? undefined}
              autoRule={watchesQuery.data?.auto_tolerance}
            />
            <p className="text-xs text-fg-subtle">
              판정 기준(목표 순위·허용 오차·방식·연속 이탈)을 바꾸면 연속 이탈 횟수가 새 기준으로
              즉시 다시 계산됩니다. 쌓인 순위 이력은 그대로 유지됩니다.
            </p>
            {editError && (
              <p role="alert" className="text-xs text-badge-danger-fg">{editError}</p>
            )}
          </div>
        )}
      </Modal>
      )}

      {/* ── 상세(순위 추이) 모달 ────────────────────────────────────────── */}
      <Modal
        open={detailWatch !== null}
        onClose={() => setDetailWatchId(null)}
        title={
          detailWatch && (
            <>
              {detailWatch.keyword}
              <span className="text-xs font-normal text-fg-subtle">
                {DEVICE_LABELS[detailWatch.device]} · 목표 {detailWatch.target_rank}위 · 허용 오차{' '}
                {toleranceText(detailWatch.effective_tolerance)}
                {detailWatch.tolerance_mode === 'auto' && ' (자동)'}
              </span>
            </>
          )
        }
        icon="bx-trending-up"
        size="lg"
      >
        {detailWatch && (
          <div className="space-y-4">
            {historyQuery.error ? (
              <p className="py-10 text-center text-sm text-badge-danger-fg">
                {historyQuery.error.message}
              </p>
            ) : !historyQuery.data ? (
              <p className="py-10 text-center text-sm text-fg-subtle">이력을 불러오는 중…</p>
            ) : (
              <>
                <RankTrendChart
                  points={historyQuery.data.items}
                  targetRank={detailWatch.target_rank}
                  tolerance={detailWatch.effective_tolerance}
                />
                <div className="flex items-center justify-between text-xs text-fg-subtle">
                  <span>
                    기록 {formatCount(historyQuery.data.items.length)}건
                    {detailWatch.latest &&
                      ` · 최근 ${formatDate(detailWatch.latest.stat_date)} ${rankText(detailWatch.latest.avg_rank)}`}
                  </span>
                  <StatusBadge watch={detailWatch} />
                </div>
              </>
            )}

            {/* 최근 성과 — "이 키워드가 얼마짜리인가" */}
            {detailWatch.performance && (
              <div className="border-t border-border-soft pt-4">
                <h3 className="text-sm font-medium text-fg-muted mb-2">최근 7일 성과</h3>
                <dl className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-center">
                  <InsightCell label="전환매출" value={formatWon(detailWatch.performance.conv_amount)} />
                  <InsightCell label="광고비" value={formatWon(detailWatch.performance.cost)} />
                  <InsightCell
                    label="전환수"
                    value={formatDecimal(detailWatch.performance.conversions)}
                  />
                  <InsightCell
                    label="ROAS"
                    value={
                      detailWatch.performance.roas === null
                        ? '-'
                        : `${formatNumber(detailWatch.performance.roas)}%`
                    }
                  />
                </dl>
                <p className="mt-1.5 text-[11px] text-fg-subtle leading-relaxed">
                  {formatDate(detailWatch.performance.since)} ~ {formatDate(detailWatch.performance.until)}
                  {' '}중 성과가 기록된 {detailWatch.performance.days}일의 합계입니다. 보고서에
                  총비용·전환수·전환매출액 컬럼이 있어야 쌓입니다.
                </p>
              </div>
            )}

            {/* 경쟁 지표 — "이 키워드가 얼마나 치열한가" */}
            {insightQuery.data && !insightQuery.data.skipped_reason && (
              <div className="border-t border-border-soft pt-4">
                <h3 className="text-sm font-medium text-fg-muted mb-2">경쟁 지표</h3>
                <dl className="grid grid-cols-3 gap-3 text-center">
                  <InsightCell
                    label="월간 검색"
                    value={searchVolumeText(insightQuery.data)}
                  />
                  <InsightCell
                    label="경쟁정도"
                    value={insightQuery.data.competition ?? '-'}
                  />
                  <InsightCell
                    label="평균 노출 광고"
                    value={
                      insightQuery.data.ad_depth === null
                        ? '-'
                        : `${insightQuery.data.ad_depth}개`
                    }
                  />
                </dl>
                <p className="mt-1.5 text-[11px] text-fg-subtle leading-relaxed">
                  매체 키워드 도구 기준입니다. &lsquo;평균 노출 광고&rsquo;는 이 키워드에
                  평균 몇 개의 광고가 함께 노출되는지를 뜻합니다 — 숫자가 클수록 경쟁이 빽빽합니다.
                </p>
              </div>
            )}

            {/* 순위별 예상 입찰가 — "목표를 N위로 잡으면 얼마가 드나" */}
            <div className="border-t border-border-soft pt-4">
              <h3 className="text-sm font-medium text-fg-muted mb-2">순위별 예상 입찰가</h3>
              {bidsQuery.error ? (
                <p className="text-xs text-badge-danger-fg">{bidsQuery.error.message}</p>
              ) : !bidsQuery.data ? (
                <p className="text-xs text-fg-subtle">불러오는 중…</p>
              ) : bidsQuery.data.skipped_reason ? (
                <p className="text-xs text-fg-subtle">{bidsQuery.data.skipped_reason}</p>
              ) : bidsQuery.data.rows.length === 0 ? (
                <p className="text-xs text-fg-subtle">예상 입찰가를 받지 못했습니다.</p>
              ) : (
                <>
                  <div className="overflow-x-auto">
                    <table className="w-full text-xs tabular-nums">
                      <thead>
                        <tr className="text-fg-subtle">
                          <th className="text-left font-medium py-1">순위</th>
                          <th className="text-right font-medium py-1">PC</th>
                          <th className="text-right font-medium py-1">모바일</th>
                        </tr>
                      </thead>
                      <tbody>
                        {bidsQuery.data.rows.map((row) => {
                          // 목표 순위에 해당하는 줄을 짚어 준다 — 이게 지금 지불하려는 값이다
                          const isTarget =
                            Math.ceil(detailWatch.target_rank) === row.position;
                          return (
                            <tr
                              key={row.position}
                              className={cx(
                                'border-t border-border-soft',
                                isTarget && 'bg-primary-soft font-semibold text-fg',
                              )}
                            >
                              <td className="py-1.5">
                                {row.position}위
                                {isTarget && (
                                  <span className="ml-1.5 text-[10px] font-normal text-primary">
                                    목표
                                  </span>
                                )}
                              </td>
                              <td className="text-right py-1.5">
                                {row.pc === null ? '-' : formatWon(row.pc)}
                              </td>
                              <td className="text-right py-1.5">
                                {row.mobile === null ? '-' : formatWon(row.mobile)}
                              </td>
                            </tr>
                          );
                        })}
                      </tbody>
                    </table>
                  </div>
                  <p className="mt-1.5 text-[11px] text-fg-subtle leading-relaxed">
                    매체가 제공하는 추정치(클릭당 비용)입니다. 실제 입찰 결과는 품질지수와
                    경쟁 상황에 따라 달라집니다.
                  </p>
                </>
              )}
            </div>

            {/* 알림 이력 — 이 키워드로 언제 무엇이 나갔는지 */}
            <div className="border-t border-border-soft pt-4">
              <h3 className="text-sm font-medium text-fg-muted mb-2">알림 이력</h3>
              {alertsQuery.error ? (
                <p className="text-xs text-badge-danger-fg">{alertsQuery.error.message}</p>
              ) : !alertsQuery.data ? (
                <p className="text-xs text-fg-subtle">불러오는 중…</p>
              ) : alertsQuery.data.items.length === 0 ? (
                <p className="text-xs text-fg-subtle">
                  아직 발송된 알림이 없습니다. 연속 이탈이 {detailWatch.breaches_required}회에
                  도달하면 알림이 나갑니다.
                </p>
              ) : (
                <ul className="space-y-2">
                  {alertsQuery.data.items.map((alert) => (
                    <li key={alert.id} className="flex items-start gap-2.5 text-xs">
                      <span
                        aria-hidden
                        className={cx(
                          'mt-1 w-1.5 h-1.5 rounded-full shrink-0',
                          alert.alert_type === 'drop' ? 'bg-red-500' : 'bg-emerald-500',
                        )}
                      />
                      <div className="min-w-0">
                        <p className="text-fg-muted">
                          <span className="font-semibold text-fg">
                            {alert.alert_type === 'drop' ? '하락' : '회복'}
                          </span>
                          {' · '}
                          {rankText(alert.prev_rank)} → {rankText(alert.curr_rank)}
                          {alert.status === 'error' && (
                            <span className="ml-1.5 text-badge-danger-fg">발송 실패</span>
                          )}
                        </p>
                        <p className="text-fg-subtle">
                          {formatDateTime(alert.created_at)}
                          {alert.recipients && ` · ${alert.recipients}`}
                        </p>
                        {alert.error_msg && (
                          <p className="text-badge-danger-fg truncate" title={alert.error_msg}>
                            {alert.error_msg}
                          </p>
                        )}
                      </div>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
        )}
      </Modal>

      {/* ── 삭제 확인 ──────────────────────────────────────────────────── */}
      {!readOnly && (
      <Modal
        open={pendingDelete !== null}
        onClose={() => setPendingDelete(null)}
        title="감시 삭제"
        icon="bx-trash"
        busy={remove.isPending}
        footer={
          <>
            <Button variant="outline" size="md" onClick={() => setPendingDelete(null)} disabled={remove.isPending}>
              취소
            </Button>
            <Button
              size="md"
              tone="danger"
              onClick={() => pendingDelete && remove.mutate(pendingDelete)}
              isLoading={remove.isPending}
            >
              삭제
            </Button>
          </>
        }
      >
        {pendingDelete && (
          <p className="text-sm text-fg-muted">
            <span className="font-semibold text-fg">{pendingDelete.keyword}</span> 감시와 쌓인 순위
            이력을 모두 삭제합니다. 되돌릴 수 없습니다.
          </p>
        )}
      </Modal>
      )}
    </div>
  );
}
