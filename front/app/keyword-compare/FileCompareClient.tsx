'use client';

import { useCallback, useEffect, useMemo, useRef, useState, useSyncExternalStore } from 'react';
import { useSession } from 'next-auth/react';
import { useRouter } from 'next/navigation';
import { useFeatureEnabled } from '@/hooks/useFeatureFlags';
import { attachToMail } from '@/lib/reportMailAttachment';
import { buildMailSection } from './keywordAggregate';
import { triggerDownload } from '@/lib/api/download';
import { safeFilename, toCsv } from '@/lib/csv';
import {
  clearCompare,
  peekCompare,
  saveCompare,
  subscribeCompare,
} from '@/lib/keywordCompareStorage';
import { useFileDrop } from '@/hooks/useFileDrop';
import {
  formatCount,
  formatNumber as fmt,
  formatPercentChange as pctChange,
  formatSigned as fmtDiff,
  formatWon,
  formatWonCompact,
} from '@/lib/format';
import ContributionChart from './ContributionChart';
import { parseKeywordCompare } from '@/lib/keywordCompareClient';
import ScrollableTable from '@/components/ui/ScrollableTable';
import type {
  CompareResult,
  CompareRow,
  CompareSheet,
  RowStatus,
  SkippedSheet,
} from '@/types/keywordCompare';

// ── 상태 메타 ─────────────────────────────────────────────────────────────────

const STATUS_META: Record<
  RowStatus,
  { label: string; icon: string; badgeCls: string; textCls: string }
> = {
  up:   { label: '증가', icon: 'bx-trending-up',  badgeCls: 'bg-emerald-100 text-emerald-700', textCls: 'text-emerald-600' },
  down: { label: '감소', icon: 'bx-trending-down', badgeCls: 'bg-rose-100    text-rose-700',    textCls: 'text-rose-600'    },
  new:  { label: '신규', icon: 'bx-plus-circle',   badgeCls: 'bg-violet-100  text-violet-700',  textCls: 'text-violet-600'  },
  gone: { label: '소멸', icon: 'bx-minus-circle',  badgeCls: 'bg-badge-neutral-bg text-badge-neutral-fg',   textCls: 'text-fg-subtle'   },
  same: { label: '유지', icon: 'bx-minus',         badgeCls: 'bg-blue-50     text-blue-500',    textCls: 'text-fg-subtle'   },
};

type SortKey =
  | 'keyword'
  | 'curr_conv'
  | 'prev_conv'
  | 'diff_conv'
  | 'curr_amount'
  | 'prev_amount'
  | 'diff_amount';

interface Filters {
  search: string;
  /**
   * 그래프에서 고른 키워드 — **정확히 같은** 키워드만 남긴다. 검색(부분 일치)에 넣으면
   * '가방' 막대를 눌렀는데 '여성가방'·'가방끈'까지 섞여 막대와 다른 이야기를 했다.
   */
  keyword: string;
  status: RowStatus | 'all';
  device: string;
  campaignType: string;
  convType: string;
}

const EMPTY_FILTERS: Filters = {
  search: '',
  keyword: '',
  status: 'all',
  device: '',
  campaignType: '',
  convType: '',
};

/** 결과 화면 여부는 phase 가 아니라 탭 저장소에 결과가 있는지로 정한다 */
type Phase = 'idle' | 'loading' | 'error';

// ── 업로드 영역 ────────────────────────────────────────────────────────────────

function UploadZone({
  isDragging,
  onFile,
  dropHandlers,
  fileInputRef,
}: {
  isDragging: boolean;
  onFile: (f: File) => void;
  /** useFileDrop 이 돌려주는 onDragOver/onDragLeave/onDrop 묶음 */
  dropHandlers: React.DOMAttributes<HTMLElement>;
  fileInputRef: React.RefObject<HTMLInputElement | null>;
}) {
  return (
    <div className="flex flex-col items-center justify-center min-h-[60vh] px-4">
      {/* 배경 그라디언트 */}
      <div className="fixed inset-0 -z-10 pointer-events-none" aria-hidden>
        <div className="absolute inset-0 bg-[radial-gradient(ellipse_70%_40%_at_50%_-10%,rgba(37,99,235,0.08),transparent)]" />
      </div>

      <div className="w-full max-w-lg">
        <div className="mb-8 text-center">
          <p className="text-xs font-semibold uppercase tracking-wider text-blue-600 mb-2">
            Keyword Performance
          </p>
          <h1 className="text-2xl sm:text-3xl font-bold text-fg tracking-tight mb-2">
            키워드 성과 비교
          </h1>
          <p className="text-sm text-fg-muted leading-relaxed">
            이번/이전 기간 전환 성과가 담긴 Excel 파일을 업로드하면
            <br className="hidden sm:block" />
            키워드별 증감을 자동으로 분석해 드립니다.
          </p>
        </div>

        {/* 드롭존 */}
        <button
          type="button"
          onClick={() => fileInputRef.current?.click()}
          {...dropHandlers}
          className={`
            w-full rounded-2xl border-2 border-dashed p-10 flex flex-col items-center gap-4
            transition-all duration-200 cursor-pointer text-center focus-visible:outline-none
            focus-visible:ring-2 focus-visible:ring-blue-500
            ${isDragging
              ? 'border-blue-400 bg-blue-50 dark:bg-blue-950/40 scale-[1.01]'
              : 'border-border bg-surface hover:border-blue-300 hover:bg-blue-50/40 dark:hover:border-blue-700 dark:hover:bg-blue-950/20'}
          `}
        >
          <span
            className={`
              flex items-center justify-center w-16 h-16 rounded-2xl shadow-sm transition-colors
              ${isDragging ? 'bg-blue-600' : 'bg-blue-50 dark:bg-blue-950 group-hover:bg-blue-100 dark:group-hover:bg-blue-900/40'}
            `}
          >
            <i className={`bx bx-cloud-upload text-4xl ${isDragging ? 'text-white' : 'text-blue-500'}`} />
          </span>
          <div>
            <p className="text-sm font-semibold text-fg">
              {isDragging ? '여기에 놓아주세요' : '파일을 드래그하거나 클릭하여 선택'}
            </p>
            <p className="text-xs text-fg-subtle mt-1">.xlsx 형식 지원</p>
          </div>
        </button>

        {/* .xls(구형 BIFF)는 서버에서 파싱할 수 없어 accept에서 뺀다 — 위 안내 문구도 .xlsx만 표기 */}
        <input
          ref={fileInputRef}
          type="file"
          accept=".xlsx"
          className="hidden"
          onChange={(e) => {
            const f = e.target.files?.[0];
            if (f) { onFile(f); e.target.value = ''; }
          }}
        />

        <FormatGuide />

        {/* 사용 안내 */}
        <ol className="mt-6 flex flex-wrap justify-center gap-x-6 gap-y-2 text-xs text-fg-subtle">
          {['Excel 파일 업로드', '시트별 자동 파싱', '증감 필터·정렬'].map((t, i) => (
            <li key={i} className="flex items-center gap-1.5">
              <span className="w-4 h-4 rounded-full bg-surface-2 text-fg-muted flex items-center justify-center font-bold text-[10px]">
                {i + 1}
              </span>
              {t}
            </li>
          ))}
        </ol>
      </div>
    </div>
  );
}

// ── 양식 안내 ─────────────────────────────────────────────────────────────────

/** 미니 표 한 줄 — 양식 안내의 열 이름을 엑셀처럼 보여 준다 */
function GuideColumns({ cols }: { cols: string[] }) {
  return (
    <div className="overflow-x-auto">
      <table className="text-[11px] border-collapse">
        <tbody>
          <tr>
            {cols.map((c, i) => (
              <td
                key={c}
                className={`border border-border px-1.5 py-1 whitespace-nowrap ${
                  i < 4 ? 'bg-surface-2 text-fg-muted' : 'bg-primary-soft text-fg'
                }`}
              >
                {c}
              </td>
            ))}
          </tr>
        </tbody>
      </table>
    </div>
  );
}

/**
 * "어떤 엑셀을 올려야 하나요?"에 대한 답.
 *
 * 예전 업로드 화면은 ".xlsx 형식 지원" 한 줄뿐이라 처음 쓰는 사람은 아무 엑셀이나
 * 올렸다가 "'캠페인유형' 헤더를 찾을 수 없습니다"를 만났다. 서버 파서
 * (keyword_compare_service)가 받는 두 양식을 그대로 적고, 그 양식으로 만든 샘플을
 * 함께 준다 — 샘플은 실제 파서로 읽히는 것을 확인한 파일이다.
 */
function FormatGuide() {
  return (
    <details className="mt-4 rounded-xl border border-border bg-surface text-left group">
      <summary className="flex items-center gap-2 cursor-pointer list-none px-4 py-3 text-sm font-medium text-fg-muted hover:text-fg">
        <i className="bx bx-help-circle text-base" aria-hidden />
        어떤 엑셀을 올려야 하나요?
        <i className="bx bx-chevron-down ml-auto text-base transition-transform group-open:rotate-180" aria-hidden />
      </summary>
      <div className="px-4 pb-4 space-y-4 text-xs text-fg-muted leading-relaxed">
        <p>
          시트마다 <b className="text-fg">1행은 제목</b>, <b className="text-fg">2행은 열 이름</b>,
          3행부터 데이터입니다. 2행 첫 칸은 반드시 <b className="text-fg">캠페인유형</b>이어야 합니다
          (A열을 비워 두고 B열부터 시작해도 됩니다).
        </p>

        <div className="space-y-1.5">
          <p className="font-semibold text-fg">① 기간별 시트 (권장)</p>
          <p>
            한 시트에 한 기간을 담고, 기간마다 시트를 나눕니다. 1행 제목에 기간을{' '}
            <code className="rounded bg-surface-2 px-1">(2026.11.01.~2026.11.30.)</code> 처럼
            괄호로 적어야 날짜 순서대로 이전·이번을 맞춰 비교합니다.
          </p>
          <GuideColumns cols={['캠페인유형', '기기', '키워드', '전환유형', '전환수', '전환매출액']} />
        </div>

        <div className="space-y-1.5">
          <p className="font-semibold text-fg">② 이미 비교된 시트</p>
          <p>이번·이전 값과 증감이 한 시트에 나란히 있는 경우입니다.</p>
          <GuideColumns
            cols={[
              '캠페인유형', '기기', '키워드', '전환유형',
              '이번 전환수', '이번 매출', '이전 전환수', '이전 매출', '전환수 증감', '매출 증감',
            ]}
          />
        </div>

        <a
          href="/samples/keyword-compare-sample.xlsx"
          download="키워드성과비교_샘플.xlsx"
          className="inline-flex items-center gap-1.5 rounded-lg border border-border bg-surface-2 px-3 py-1.5
            font-semibold text-fg hover:bg-surface-3 transition-colors"
        >
          <i className="bx bx-download text-sm" aria-hidden />
          ① 양식 샘플 받기 (.xlsx)
        </a>
      </div>
    </details>
  );
}

// ── 로딩 상태 ─────────────────────────────────────────────────────────────────

function LoadingState() {
  return (
    <div className="flex flex-col items-center justify-center min-h-[50vh] gap-4 text-center">
      <div className="w-12 h-12 rounded-full border-4 border-blue-100 border-t-blue-600 animate-spin" />
      <p className="text-sm font-medium text-fg-muted">파일 분석 중…</p>
      <p className="text-xs text-fg-subtle">시트별 데이터를 파싱하고 있습니다.</p>
    </div>
  );
}

// ── 오류 상태 ─────────────────────────────────────────────────────────────────

function ErrorState({ message, onRetry }: { message: string; onRetry: () => void }) {
  return (
    <div className="flex flex-col items-center justify-center min-h-[50vh] gap-5 text-center px-4">
      <span className="flex items-center justify-center w-14 h-14 rounded-2xl bg-rose-50 dark:bg-rose-950/30 border border-rose-100 dark:border-rose-900/50">
        <i className="bx bx-error-circle text-3xl text-rose-500 dark:text-rose-400" />
      </span>
      <div>
        <p className="text-base font-semibold text-fg mb-1">파일 분석 실패</p>
        <p className="text-sm text-fg-muted max-w-sm leading-relaxed">{message}</p>
      </div>
      <button
        onClick={onRetry}
        className="inline-flex items-center gap-2 px-4 py-2 rounded-xl text-sm font-semibold
          bg-blue-600 text-white hover:bg-blue-700 transition-colors"
      >
        <i className="bx bx-refresh" />
        다시 시도
      </button>
    </div>
  );
}

// ── 요약 카드 ─────────────────────────────────────────────────────────────────

/**
 * 증감 한 줄 — "▲ 206.9만원 (+5.3%)". 화살표·부호가 방향을 말해 색만으로 읽지 않는다.
 * 이전 값이 0 이라 증감률을 낼 수 없으면 비율은 생략한다.
 */
function DeltaLine({ diff, pct, text }: { diff: number; pct: string | null; text: string }) {
  if (diff === 0) {
    return <span className="text-sm font-semibold text-fg-subtle">변동 없음</span>;
  }
  const up = diff > 0;
  return (
    <span
      className={`text-sm font-semibold tabular-nums ${
        up ? 'text-emerald-700 dark:text-emerald-400' : 'text-rose-700 dark:text-rose-400'
      }`}
    >
      {up ? '▲' : '▼'} {text}
      {/* 투명도를 주면 흰 바탕 대비가 3.8:1 로 떨어져 본문 글자 기준(4.5:1)에 못 미친다 */}
      {pct && <span className="ml-1 font-medium">({pct})</span>}
    </span>
  );
}

/**
 * 핵심 숫자 카드. 예전에는 이번·이전·증감을 같은 작은 글씨로 세 줄 나열해 "그래서
 * 이번 달이 얼마인가"가 한눈에 안 들어왔다. 이번 값을 크게, 증감을 그 아래, 이전 값은
 * 참고로 맨 아래에 둔다.
 */
function KpiCard({
  label,
  value,
  exact,
  delta,
  prev,
}: {
  label: string;
  value: string;
  /** 줄인 표기(만·억)일 때 마우스를 올리면 볼 정확한 값 */
  exact?: string;
  delta: React.ReactNode;
  prev: string;
}) {
  return (
    <div className="rounded-2xl border border-border bg-surface p-4 shadow-sm flex flex-col">
      <p className="text-xs font-semibold text-fg-muted">{label}</p>
      <p className="mt-2 text-2xl font-bold text-fg tabular-nums" title={exact}>
        {value}
      </p>
      <div className="mt-1">{delta}</div>
      <p className="mt-auto pt-2 text-xs text-fg-subtle tabular-nums">이전 기간 {prev}</p>
    </div>
  );
}

function SummaryCards({ sheet }: { sheet: CompareSheet }) {
  const { summary } = sheet;
  const convPct = pctChange(summary.total_curr_conv, summary.total_prev_conv);
  const amtPct = pctChange(summary.total_curr_amount, summary.total_prev_amount);
  const keywordTotal =
    summary.count_up + summary.count_down + summary.count_new + summary.count_gone + summary.count_same;

  return (
    <div className="grid sm:grid-cols-3 gap-3">
      <KpiCard
        label="전환수"
        value={`${fmt(summary.total_curr_conv)}건`}
        delta={
          <DeltaLine
            diff={summary.diff_conv}
            pct={convPct}
            text={`${fmt(Math.abs(summary.diff_conv))}건`}
          />
        }
        prev={`${fmt(summary.total_prev_conv)}건`}
      />

      {/* 금액은 카드 전체를 만·억 표기 하나로 — 예전엔 "4078.8만" 옆에 "+2,069,000" 이 섞였다 */}
      <KpiCard
        label="전환금액"
        value={formatWonCompact(summary.total_curr_amount)}
        exact={formatWon(summary.total_curr_amount)}
        delta={
          <DeltaLine
            diff={summary.diff_amount}
            pct={amtPct}
            text={formatWonCompact(Math.abs(summary.diff_amount))}
          />
        }
        prev={formatWonCompact(summary.total_prev_amount)}
      />

      {/* 상태 분포 */}
      <div className="rounded-2xl border border-border bg-surface p-4 shadow-sm">
        <p className="text-xs font-semibold text-fg-muted">키워드 상태</p>
        <p className="mt-2 mb-2 text-2xl font-bold text-fg tabular-nums">
          {formatCount(keywordTotal)}
          <span className="ml-1 text-sm font-medium text-fg-muted">행</span>
        </p>
        <div className="grid grid-cols-2 gap-x-4 gap-y-1.5">
          {(
            [
              ['up',   summary.count_up],
              ['down', summary.count_down],
              ['new',  summary.count_new],
              ['gone', summary.count_gone],
              ['same', summary.count_same],
            ] as [RowStatus, number][]
          ).map(([s, cnt]) => {
            const m = STATUS_META[s];
            return (
              <div key={s} className="flex items-center gap-1.5">
                <i className={`bx ${m.icon} text-sm ${m.textCls}`} />
                <span className="text-xs text-fg-muted">{m.label}</span>
                <span className="ml-auto text-xs font-semibold text-fg">{cnt}</span>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}

// ── 하락 키워드 배너 ──────────────────────────────────────────────────────────

/** 배너에 이름을 직접 적을 키워드 수 */
const DECLINE_PREVIEW = 5;

/**
 * 전환이 가장 많이 빠진 키워드를 표 위로 끌어올린다.
 *
 * 표의 기본 정렬만으로는 부족하다 — 시트가 수천 행이면 "감소 몇 건인지"도 요약
 * 카드의 숫자 하나일 뿐이고, 어느 키워드인지는 결국 스크롤해야 나온다.
 */
function DeclineBanner({
  sheet,
  onShowDeclines,
}: {
  sheet: CompareSheet;
  onShowDeclines: () => void;
}) {
  const top = useMemo(
    () =>
      sheet.rows
        .filter((r) => r.status === 'down')
        .sort((a, b) => a.diff_conv - b.diff_conv)
        .slice(0, DECLINE_PREVIEW),
    [sheet],
  );

  if (top.length === 0) return null;

  const totalDown = sheet.summary.count_down;

  return (
    <div className="rounded-2xl border border-rose-200 bg-rose-50 dark:border-rose-900/40 dark:bg-rose-950/20 p-4">
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <p className="text-sm font-semibold text-rose-700 dark:text-rose-400 flex items-center gap-2">
          <i className="bx bx-trending-down text-base" aria-hidden />
          전환이 줄어든 키워드 {totalDown}건
        </p>
        <button
          onClick={onShowDeclines}
          className="inline-flex items-center gap-1 text-xs font-medium text-rose-700 dark:text-rose-400 hover:underline"
        >
          감소분만 보기
          <i className="bx bx-right-arrow-alt" aria-hidden />
        </button>
      </div>
      <ul className="mt-2 flex flex-wrap gap-x-4 gap-y-1">
        {top.map((r, i) => (
          <li
            key={`${r.keyword}-${i}`}
            className="text-xs text-rose-700/90 dark:text-rose-400/90 tabular-nums"
          >
            <span className="font-medium">{r.keyword}</span>
            <span className="ml-1 opacity-80">{fmtDiff(r.diff_conv)}</span>
          </li>
        ))}
        {totalDown > top.length && (
          <li className="text-xs text-rose-700/70 dark:text-rose-400/70">
            외 {totalDown - top.length}건
          </li>
        )}
      </ul>
    </div>
  );
}

// ── 건너뛴 시트 안내 ──────────────────────────────────────────────────────────

/**
 * 서버가 분석하지 못하고 건너뛴 시트를 알려 준다.
 *
 * 전부 건너뛰면 서버가 422 로 사유를 돌려주지만, **일부만** 건너뛰면 결과 화면이
 * 정상으로 떠서 사용자는 시트가 빠진 줄도 모른다(예전에는 응답에 사유가 실려 와도
 * 버렸다). 시트 탭 바로 위에 두어 "왜 이 시트가 탭에 없지?"의 답이 옆에 있게 한다.
 */
function SkippedSheetsNotice({ skipped }: { skipped: SkippedSheet[] }) {
  if (skipped.length === 0) return null;

  return (
    <div
      role="status"
      className="rounded-2xl border border-badge-amber-bdr bg-badge-amber-bg px-4 py-3 text-badge-amber-fg"
    >
      <p className="text-sm font-semibold flex items-center gap-2">
        <i className="bx bx-info-circle text-base" aria-hidden />
        분석하지 못한 시트 {skipped.length}개는 결과에서 빠졌습니다
      </p>
      <ul className="mt-1.5 space-y-0.5 text-xs">
        {skipped.map((s, i) => (
          <li key={`${s.name}-${i}`}>
            <span className="font-medium">{s.name}</span>
            <span className="opacity-80"> — {s.reason}</span>
          </li>
        ))}
      </ul>
    </div>
  );
}

// ── 필터 바 ───────────────────────────────────────────────────────────────────

const STATUS_FILTERS: { value: RowStatus | 'all'; label: string }[] = [
  { value: 'all',  label: '전체' },
  { value: 'up',   label: '증가' },
  { value: 'down', label: '감소' },
  { value: 'new',  label: '신규' },
  { value: 'gone', label: '소멸' },
  { value: 'same', label: '유지' },
];

function FilterBar({
  sheet,
  filters,
  onChange,
}: {
  sheet: CompareSheet;
  filters: Filters;
  onChange: (f: Partial<Filters>) => void;
}) {
  const selectCls =
    'rounded-lg border border-border px-2.5 py-1.5 text-xs text-fg-muted bg-surface-2 focus:outline-none focus:ring-2 focus:ring-blue-500';

  return (
    <div className="flex flex-wrap gap-2 items-center">
      {/* 키워드 검색 */}
      <div className="relative flex-1 min-w-40">
        <i className="bx bx-search absolute left-2.5 top-1/2 -translate-y-1/2 text-fg-subtle text-sm" />
        <input
          type="text"
          placeholder="키워드 검색…"
          value={filters.search}
          onChange={(e) => onChange({ search: e.target.value })}
          className="w-full pl-7 pr-3 py-1.5 rounded-lg border border-border text-xs text-fg
            placeholder:text-fg-subtle bg-surface-2 focus:outline-none focus:ring-2 focus:ring-blue-500"
        />
      </div>

      {/* 상태 필터 */}
      {/* 좁은 화면에서 버튼이 '전/체'처럼 글자마다 꺾였다 — 꺾지 말고 옆으로 밀게 한다 */}
      <div className="flex gap-1 p-1 bg-surface-2 rounded-lg max-w-full overflow-x-auto">
        {STATUS_FILTERS.map(({ value, label }) => (
          <button
            key={value}
            onClick={() => onChange({ status: value })}
            className={`shrink-0 whitespace-nowrap px-2.5 py-1 rounded-md text-xs font-medium transition-colors
              ${filters.status === value
                ? 'bg-surface-3 text-fg shadow-sm'
                : 'text-fg-muted hover:text-fg'}`}
          >
            {value !== 'all' && (
              <i className={`bx ${STATUS_META[value as RowStatus].icon} mr-1`} />
            )}
            {label}
          </button>
        ))}
      </div>

      {/* 캠페인유형 */}
      {sheet.campaign_types.length > 1 && (
        <select
          value={filters.campaignType}
          onChange={(e) => onChange({ campaignType: e.target.value })}
          className={selectCls}
        >
          <option value="">캠페인 전체</option>
          {sheet.campaign_types.map((t) => (
            <option key={t} value={t}>{t}</option>
          ))}
        </select>
      )}

      {/* 디바이스 */}
      {sheet.devices.length > 1 && (
        <select
          value={filters.device}
          onChange={(e) => onChange({ device: e.target.value })}
          className={selectCls}
        >
          <option value="">기기 전체</option>
          {sheet.devices.map((d) => (
            <option key={d} value={d}>{d}</option>
          ))}
        </select>
      )}

      {/* 전환유형 */}
      {sheet.conv_types.length > 1 && (
        <select
          value={filters.convType}
          onChange={(e) => onChange({ convType: e.target.value })}
          className={selectCls}
        >
          <option value="">전환 전체</option>
          {sheet.conv_types.map((c) => (
            <option key={c} value={c}>{c}</option>
          ))}
        </select>
      )}
    </div>
  );
}

// ── 테이블 헤더 셀 ─────────────────────────────────────────────────────────────

function ThCell({
  label,
  sortKey,
  currentSort,
  onSort,
  align = 'left',
}: {
  label: string;
  sortKey?: SortKey;
  currentSort?: { key: SortKey; dir: 'asc' | 'desc' };
  onSort?: (k: SortKey) => void;
  align?: 'left' | 'right';
}) {
  const active = currentSort?.key === sortKey;
  const cls = `px-3 py-2.5 text-xs font-semibold text-fg-muted uppercase tracking-wide whitespace-nowrap
    ${align === 'right' ? 'text-right' : 'text-left'}
    ${sortKey ? 'cursor-pointer select-none hover:text-fg' : ''}`;

  return (
    <th className={cls} onClick={() => sortKey && onSort?.(sortKey)}>
      <span className="inline-flex items-center gap-1">
        {label}
        {sortKey && (
          <i
            className={`bx text-[10px] transition-opacity
              ${active
                ? currentSort?.dir === 'asc' ? 'bx-chevron-up opacity-100' : 'bx-chevron-down opacity-100'
                : 'bx-chevron-down opacity-30'}`}
          />
        )}
      </span>
    </th>
  );
}

// ── 증감 셀 ───────────────────────────────────────────────────────────────────

function DiffCell({ value, bold = false }: { value: number; bold?: boolean }) {
  const cls = value > 0 ? 'text-emerald-600' : value < 0 ? 'text-rose-600' : 'text-fg-disabled';
  return (
    <td className={`px-3 py-2.5 text-right text-xs tabular-nums ${cls} ${bold ? 'font-semibold' : ''}`}>
      {fmtDiff(value)}
    </td>
  );
}

// ── 비교 테이블 ───────────────────────────────────────────────────────────────

/**
 * 행을 가리키는 안정적인 키.
 *
 * 예전에는 배열 인덱스를 key 로 썼다. 정렬을 바꾸면 같은 인덱스에 다른 키워드가
 * 와서 React 가 DOM 을 재활용하며 모든 행을 갱신한다 — 수천 행에서는 정렬할 때마다
 * 눈에 띄게 느려진다.
 *
 * 다만 네 값만으로는 유일하지 않다. 이미 비교된 통합 시트는 같은
 * (캠페인유형, 기기, 키워드, 전환유형) 조합이 두 줄 이상 올 수 있어(서버가 중복을
 * 합치지 않는다) key 가 겹치면 그 행이 화면에서 사라진다. 원본 배열에서의 위치를
 * 덧붙여 유일성을 보장한다 — 정렬이 바뀌어도 같은 행은 같은 키를 유지한다.
 */
function rowKey(row: CompareRow, originalIndex: number): string {
  return `${originalIndex}|${row.keyword}|${row.campaign_type}|${row.device}|${row.conv_type}`;
}

function CompareTable({
  rows,
  keyOf,
  sort,
  onSort,
}: {
  rows: CompareRow[];
  /** 원본 배열 기준으로 미리 만들어 둔 행 키 (필터·정렬은 객체 참조를 보존한다) */
  keyOf: (row: CompareRow) => string;
  sort: { key: SortKey; dir: 'asc' | 'desc' };
  onSort: (k: SortKey) => void;
}) {
  if (rows.length === 0) {
    return (
      <div className="flex flex-col items-center gap-3 py-16 text-center">
        <i className="bx bx-search-alt text-3xl text-fg-disabled" />
        <p className="text-sm text-fg-subtle">조건에 맞는 키워드가 없습니다.</p>
      </div>
    );
  }

  const thProps = { currentSort: sort, onSort };

  return (
    <>
      {/* 모바일 카드 뷰 */}
      <ul className="sm:hidden rounded-xl border border-border divide-y divide-border">
        {rows.map((row) => {
          const m = STATUS_META[row.status];
          return (
            <li key={keyOf(row)} className="p-4 space-y-2">
              <div className="flex items-start gap-2">
                <span className={`shrink-0 inline-flex items-center gap-1 px-2 py-0.5 rounded-full text-[11px] font-semibold ${m.badgeCls}`}>
                  <i className={`bx ${m.icon} text-xs`} />
                  {m.label}
                </span>
                <span className="text-sm font-semibold text-fg leading-snug">{row.keyword}</span>
              </div>
              <p className="text-xs text-fg-subtle">
                {row.campaign_type} · {row.device} · {row.conv_type}
              </p>
              {/* 레이블 칸은 글자만큼만 — 반반으로 나누면 금액 줄이 절반 폭에서 꺾였다 */}
              <div className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-xs">
                {/* 이전 → 이번 순서다. 예전엔 '이번 → 이전'이라 화살표가 시간을 거꾸로 가리켜
                    25→34 가 "늘었다"로 읽혔다(실제로는 34에서 25로 줄었다). */}
                <span className="text-fg-subtle">전환수</span>
                <span className="text-right">
                  <span className="text-fg-muted">{fmt(row.prev_conv)}</span>
                  <span className="text-fg-subtle mx-1">→</span>
                  <span className="text-fg font-medium">{fmt(row.curr_conv)}</span>
                  <span className={`ml-1.5 font-semibold ${STATUS_META[row.status].textCls}`}>
                    {fmtDiff(row.diff_conv)}
                  </span>
                </span>
                <span className="text-fg-subtle">금액</span>
                <span className="text-right">
                  <span className="text-fg-muted">{formatWonCompact(row.prev_amount)}</span>
                  <span className="text-fg-subtle mx-1">→</span>
                  <span className="text-fg font-medium">{formatWonCompact(row.curr_amount)}</span>
                  <span className={`ml-1.5 font-semibold ${STATUS_META[row.status].textCls}`}>
                    {formatWonCompact(row.diff_amount, { signed: true })}
                  </span>
                </span>
              </div>
            </li>
          );
        })}
      </ul>

      {/*
        데스크톱 테이블 뷰 — ScrollableTable 로 감싸 태블릿 폭(768px)에서도 표가
        잘렸다는 걸 알 수 있게 한다. min-w-215(860px)라 sm 에서도 넘친다.
      */}
      <div className="hidden sm:block">
        {/* styled={false} — 이 표는 thead·tbody 배경과 셀 색을 스스로 다 정한다 */}
        {/*
          세로 높이를 화면의 75% 로 묶고 머리글을 붙박는다. 300행을 내리다 보면 어느 열이
          '이번'이고 어느 열이 '이전'인지 잊는다. 가로 스크롤 컨테이너 안에서는 sticky 가
          페이지 스크롤에 붙지 않으므로(가장 가까운 스크롤 상자 기준이다) 표 자체가
          세로로도 스크롤되게 한다.
        */}
        <ScrollableTable
          styled={false}
          className="max-h-[75vh] overflow-y-auto"
          label="키워드 비교 표 (방향키로 스크롤)"
          hint="옆으로 밀어서 나머지 지표를 볼 수 있어요"
        >
          <table className="w-full min-w-215 border-collapse text-xs">
        <thead className="sticky top-0 z-10 bg-surface-2 shadow-[0_1px_0_var(--border)]">
          <tr>
            <th className="px-3 py-2.5 text-left text-xs font-semibold text-fg-muted uppercase tracking-wide w-16">구분</th>
            <ThCell label="캠페인유형" />
            <ThCell label="키워드" sortKey="keyword" {...thProps} />
            <ThCell label="기기" />
            <ThCell label="전환유형" />
            <ThCell label="이번 전환수" sortKey="curr_conv" align="right" {...thProps} />
            <ThCell label="이전 전환수" sortKey="prev_conv" align="right" {...thProps} />
            <ThCell label="전환수 증감" sortKey="diff_conv" align="right" {...thProps} />
            <ThCell label="이번 금액" sortKey="curr_amount" align="right" {...thProps} />
            <ThCell label="이전 금액" sortKey="prev_amount" align="right" {...thProps} />
            <ThCell label="금액 증감" sortKey="diff_amount" align="right" {...thProps} />
          </tr>
        </thead>
        <tbody className="divide-y divide-border bg-surface">
          {rows.map((row) => {
            const m = STATUS_META[row.status];
            return (
              <tr key={keyOf(row)} className="hover:bg-surface-2/60 transition-colors">
                <td className="px-3 py-2.5">
                  {/* nowrap — 'w-16' 칸에서 '감소'가 '감/소' 두 줄로 꺾였다 */}
                  <span className={`inline-flex items-center gap-1 px-1.5 py-0.5 rounded-full text-[11px] font-semibold whitespace-nowrap ${m.badgeCls}`}>
                    <i className={`bx ${m.icon} text-xs`} />
                    {m.label}
                  </span>
                </td>
                <td className="px-3 py-2.5 text-fg-muted max-w-35 truncate">{row.campaign_type}</td>
                <td className="px-3 py-2.5 font-medium text-fg">{row.keyword}</td>
                {/* nowrap — '모바일'이 '모바/일'로 꺾였다 */}
                <td className="px-3 py-2.5 text-fg-muted whitespace-nowrap">{row.device}</td>
                <td className="px-3 py-2.5 text-fg-muted whitespace-nowrap">{row.conv_type}</td>
                <td className="px-3 py-2.5 text-right tabular-nums text-fg font-medium">{fmt(row.curr_conv)}</td>
                <td className="px-3 py-2.5 text-right tabular-nums text-fg-subtle">{fmt(row.prev_conv)}</td>
                <DiffCell value={row.diff_conv} bold />
                <td className="px-3 py-2.5 text-right tabular-nums text-fg font-medium">{fmt(row.curr_amount)}</td>
                <td className="px-3 py-2.5 text-right tabular-nums text-fg-subtle">{fmt(row.prev_amount)}</td>
                <DiffCell value={row.diff_amount} bold />
              </tr>
            );
          })}
        </tbody>
          </table>
        </ScrollableTable>
      </div>
    </>
  );
}

// ── 결과 뷰 ───────────────────────────────────────────────────────────────────

/** 한 번에 그릴 행 수 — 수천 행을 한꺼번에 DOM 에 올리지 않기 위한 상한. */
const ROWS_PER_PAGE = 300;

const CSV_HEADER = [
  '구분', '캠페인유형', '키워드', '기기', '전환유형',
  '이번 전환수', '이전 전환수', '전환수 증감',
  '이번 전환금액', '이전 전환금액', '전환금액 증감',
];

/**
 * 지금 보고 있는 행(필터·정렬 그대로)을 CSV 로 내려받는다.
 * 화면은 300건씩 나눠 그리지만 파일에는 걸러진 **전부**가 들어간다 — 화면 그대로가
 * 아니라 "지금 조건의 데이터"를 넘기는 것이 내보내기의 목적이다.
 */
function downloadCsv(rows: CompareRow[], sourceFile: string, sheetName: string) {
  const csv = toCsv(
    CSV_HEADER,
    rows.map((r) => [
      STATUS_META[r.status].label, r.campaign_type, r.keyword, r.device, r.conv_type,
      r.curr_conv, r.prev_conv, r.diff_conv,
      r.curr_amount, r.prev_amount, r.diff_amount,
    ]),
  );
  const stem = sourceFile.replace(/\.[^.]+$/, '');
  triggerDownload(
    new Blob([csv], { type: 'text/csv;charset=utf-8' }),
    `${safeFilename(`키워드성과비교_${stem}_${sheetName}`)}.csv`,
  );
}

/** epoch ms → "12월 6일 14:20" */
function analyzedAt(ms: number): string {
  const d = new Date(ms);
  const hh = String(d.getHours()).padStart(2, '0');
  const mm = String(d.getMinutes()).padStart(2, '0');
  return `${d.getMonth() + 1}월 ${d.getDate()}일 ${hh}:${mm}`;
}

function ResultView({
  result,
  fileName,
  savedAt,
  notPersisted,
  ownerId,
  onReset,
}: {
  result: CompareResult;
  /** 지금 사용자 — 메일로 넘기는 요약에 소유자로 적는다 */
  ownerId: string;
  /** 분석한 원본 파일 이름 — 어떤 파일의 결과인지 화면에 밝힌다 */
  fileName: string;
  savedAt: number;
  /** 결과가 커서 탭 저장소에 넣지 못했으면 true — 새로고침하면 사라진다고 알린다 */
  notPersisted: boolean;
  onReset: () => void;
}) {
  const [activeIdx, setActiveIdx] = useState(0);
  const [filters, setFilters] = useState<Filters>(EMPTY_FILTERS);
  // 기본은 전환 증감 오름차순 — 가장 많이 빠진 키워드가 맨 위로 온다.
  // 예전 기본값(내림차순)은 손봐야 할 키워드를 표 맨 아래로 밀어냈다.
  const [sort, setSort] = useState<{ key: SortKey; dir: 'asc' | 'desc' }>({
    key: 'diff_conv',
    dir: 'asc',
  });

  const sheet = result.sheets[activeIdx];

  // 리포트 메일로 넘기기 — 이 결과는 서버에 없으므로 요약을 만들어 탭 저장소로 넘기고
  // 메일 화면으로 간다. 메일 기능이 꺼진 기업에는 버튼을 보이지 않는다.
  // dev 는 리포트 메일을 보낼 수 없으므로(기업 열람은 읽기 전용) 버튼을 보이지 않는다.
  const router = useRouter();
  const { data: mailSession } = useSession();
  const mailEnabled =
    useFeatureEnabled('is_report_email_enabled') && mailSession?.user.role !== 'dev';
  const sendToMail = useCallback(() => {
    attachToMail(ownerId, buildMailSection(sheet, fileName));
    router.push('/report-email');
  }, [ownerId, sheet, fileName, router]);

  const handleFilterChange = useCallback((partial: Partial<Filters>) => {
    setFilters((prev) => ({ ...prev, ...partial }));
  }, []);

  const handleSort = useCallback((key: SortKey) => {
    setSort((prev) =>
      prev.key === key
        ? { key, dir: prev.dir === 'desc' ? 'asc' : 'desc' }
        : { key, dir: 'desc' },
    );
  }, []);

  // 행 키는 원본 배열 기준으로 한 번만 만든다. 필터·정렬은 배열만 새로 만들고
  // 행 객체는 그대로 쓰므로, 객체를 키로 찾으면 정렬이 바뀌어도 같은 키가 나온다.
  const keyOf = useMemo(() => {
    const keys = new Map<CompareRow, string>();
    sheet.rows.forEach((row, i) => keys.set(row, rowKey(row, i)));
    return (row: CompareRow) => keys.get(row) ?? rowKey(row, -1);
  }, [sheet]);

  // 그래프는 캠페인·기기·전환유형 필터만 따른다. 검색·상태 필터까지 따르면 '감소'만
  // 보는 순간 증가 쪽이 비고, 막대를 눌러 검색하면 그래프가 그 키워드 하나로 줄어든다.
  const chartRows = useMemo(
    () =>
      sheet.rows.filter(
        (r) =>
          (!filters.device || r.device === filters.device) &&
          (!filters.campaignType || r.campaign_type === filters.campaignType) &&
          (!filters.convType || r.conv_type === filters.convType),
      ),
    [sheet, filters.device, filters.campaignType, filters.convType],
  );
  const chartFiltered = Boolean(filters.device || filters.campaignType || filters.convType);

  const tableTopRef = useRef<HTMLDivElement>(null);
  const pickKeyword = useCallback((keyword: string) => {
    // 검색어는 비운다 — 남아 있으면 고른 키워드와 겹쳐 0건이 될 수 있다.
    setFilters((prev) => ({ ...prev, keyword, search: '', status: 'all' }));
    tableTopRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }, []);

  const filteredRows = useMemo(() => {
    let rows = sheet.rows.slice();

    if (filters.keyword) {
      rows = rows.filter((r) => r.keyword === filters.keyword);
    }
    if (filters.search) {
      const q = filters.search.toLowerCase();
      rows = rows.filter((r) => r.keyword.toLowerCase().includes(q));
    }
    if (filters.status !== 'all') {
      rows = rows.filter((r) => r.status === filters.status);
    }
    if (filters.device) {
      rows = rows.filter((r) => r.device === filters.device);
    }
    if (filters.campaignType) {
      rows = rows.filter((r) => r.campaign_type === filters.campaignType);
    }
    if (filters.convType) {
      rows = rows.filter((r) => r.conv_type === filters.convType);
    }

    const { key, dir } = sort;
    rows.sort((a, b) => {
      const av = a[key] as string | number;
      const bv = b[key] as string | number;
      if (av < bv) return dir === 'asc' ? -1 : 1;
      if (av > bv) return dir === 'asc' ? 1 : -1;
      return 0;
    });

    return rows;
  }, [sheet, filters, sort]);

  // 한 번에 그릴 행 수. 키워드 시트는 수천 행이 흔한데, 전부 그리면 모바일 카드와
  // 데스크톱 표가 각각 DOM 을 만들어 필터·정렬할 때마다 눈에 띄게 멈춘다.
  const [visibleCount, setVisibleCount] = useState(ROWS_PER_PAGE);

  // 필터·정렬이 바뀌면 처음부터 다시 — 렌더 중 파생이라 effect 가 필요 없다.
  const [lastQuery, setLastQuery] = useState({ filters, sort, sheet });
  if (lastQuery.filters !== filters || lastQuery.sort !== sort || lastQuery.sheet !== sheet) {
    setLastQuery({ filters, sort, sheet });
    setVisibleCount(ROWS_PER_PAGE);
  }

  const visibleRows = useMemo(
    () => filteredRows.slice(0, visibleCount),
    [filteredRows, visibleCount],
  );
  const hasMore = visibleCount < filteredRows.length;

  return (
    <div className="max-w-7xl w-full mx-auto px-4 sm:px-6 py-8 space-y-6">
      {/* 상단 헤더 */}
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <p className="text-xs font-semibold uppercase tracking-wider text-blue-600 mb-1">
            Keyword Performance
          </p>
          <h1 className="text-xl sm:text-2xl font-bold text-fg tracking-tight">
            키워드 성과 비교
          </h1>
          {sheet.period && (
            <p className="text-sm text-fg-muted mt-0.5">{sheet.period}</p>
          )}
          {/* 새로고침해도 결과가 남으므로 "어느 파일의 언제 결과인지"를 밝혀 둔다 */}
          <p className="mt-1 flex items-center gap-1.5 text-xs text-fg-subtle flex-wrap">
            <i className="bx bx-file text-sm" aria-hidden />
            <span className="font-medium text-fg-muted break-all">{fileName}</span>
            <span>· {analyzedAt(savedAt)} 분석</span>
            <span className={notPersisted ? 'text-badge-amber-fg' : undefined}>
              ·{' '}
              {notPersisted
                ? '결과가 커서 새로고침하면 다시 올려야 합니다'
                : '이 탭을 닫기 전까지 새로고침해도 유지됩니다'}
            </span>
          </p>
        </div>
        <div className="flex items-center gap-2 flex-wrap">
          {mailEnabled && (
            <button
              type="button"
              onClick={sendToMail}
              title="지금 시트의 합계와 증감 상위 키워드를 리포트 메일에 함께 싣습니다 (메일 화면에서 미리보기 후 발송)"
              className="inline-flex items-center gap-2 px-3.5 py-2 rounded-xl text-sm font-semibold
                bg-blue-600 text-white hover:bg-blue-700 transition-colors shadow-sm"
            >
              <i className="bx bx-mail-send" aria-hidden />
              리포트 메일에 넣기
            </button>
          )}
          <button
            onClick={onReset}
            className="inline-flex items-center gap-2 px-3.5 py-2 rounded-xl text-sm font-medium
              border border-border bg-surface-2 text-fg-muted
              hover:bg-surface-3 hover:border-border
              transition-colors shadow-sm"
          >
            <i className="bx bx-upload" />
            새 파일 업로드
          </button>
        </div>
      </div>

      <SkippedSheetsNotice skipped={result.skipped_sheets} />

      {/* 시트 탭 */}
      {result.sheets.length > 1 && (
        <div className="flex gap-1 p-1 bg-surface-2 rounded-xl w-fit">
          {result.sheets.map((s, i) => (
            <button
              key={s.name}
              onClick={() => { setActiveIdx(i); setFilters(EMPTY_FILTERS); }}
              className={`px-4 py-1.5 rounded-lg text-sm font-medium transition-all
                ${activeIdx === i
                  ? 'bg-surface-3 text-fg shadow-sm'
                  : 'text-fg-muted hover:text-fg'}`}
            >
              {s.name}
            </button>
          ))}
        </div>
      )}

      {/* 하락 키워드 — 요약 카드보다 위다. 숫자를 읽기 전에 손댈 곳부터 보여준다 */}
      <DeclineBanner
        sheet={sheet}
        onShowDeclines={() => {
          // 그래프에서 고른 키워드가 남아 있으면 '감소분'이 그 키워드 하나로 줄어든다
          handleFilterChange({ status: 'down', keyword: '' });
          setSort({ key: 'diff_conv', dir: 'asc' });
        }}
      />

      {/* 요약 카드 */}
      <SummaryCards sheet={sheet} />

      {/* 증감 상위 키워드 — 숫자 다음, 표 전에 "무엇이 움직였나"를 그림으로 */}
      <ContributionChart rows={chartRows} filtered={chartFiltered} onPick={pickKeyword} />

      {/* 필터 바 — 그래프에서 키워드를 고르면 여기로 내려온다 */}
      <div ref={tableTopRef} className="scroll-mt-20 rounded-2xl border border-border bg-surface shadow-sm p-4">
        <FilterBar sheet={sheet} filters={filters} onChange={handleFilterChange} />
      </div>

      {/* 결과 카운트 · 내려받기 */}
      <div className="flex items-center gap-2 flex-wrap">
        <span className="text-xs text-fg-muted">
          총 <span className="font-semibold text-fg">{formatCount(filteredRows.length)}</span>건
          {filteredRows.length !== sheet.rows.length && (
            <span className="ml-1 text-fg-subtle">(전체 {sheet.rows.length}건 중)</span>
          )}
        </span>
        {/* 그래프에서 고른 키워드는 필터 바에 칸이 없다 — 여기서 보여 주고 지울 수 있게 */}
        {filters.keyword && (
          <span className="inline-flex items-center gap-1 rounded-full border border-border bg-surface-2 pl-2.5 pr-1 py-0.5 text-xs text-fg">
            키워드: <span className="font-semibold">{filters.keyword}</span>
            <button
              type="button"
              onClick={() => handleFilterChange({ keyword: '' })}
              aria-label={`'${filters.keyword}' 키워드 선택 해제`}
              className="inline-flex items-center justify-center w-5 h-5 rounded-full text-fg-muted hover:bg-surface-3 hover:text-fg"
            >
              <i className="bx bx-x" aria-hidden />
            </button>
          </span>
        )}
        {(filters.search || filters.keyword || filters.status !== 'all' || filters.device || filters.campaignType || filters.convType) && (
          <button
            onClick={() => setFilters(EMPTY_FILTERS)}
            className="inline-flex items-center gap-1 text-xs text-blue-600 hover:text-blue-700"
          >
            <i className="bx bx-x" />
            필터 초기화
          </button>
        )}
        <button
          type="button"
          onClick={() => downloadCsv(filteredRows, fileName, sheet.name)}
          disabled={filteredRows.length === 0}
          className="ml-auto inline-flex items-center gap-1.5 rounded-lg border border-border bg-surface px-3 py-1.5
            text-xs font-semibold text-fg-muted hover:bg-surface-2 hover:text-fg transition-colors
            disabled:opacity-50 disabled:pointer-events-none"
          title="지금 필터·정렬 그대로, 화면에 다 그리지 않은 행까지 모두 담깁니다 (Excel에서 열림)"
        >
          <i className="bx bx-download text-sm" aria-hidden />
          CSV 내려받기 ({formatCount(filteredRows.length)}건)
        </button>
      </div>

      {/* 비교 테이블 */}
      <CompareTable rows={visibleRows} keyOf={keyOf} sort={sort} onSort={handleSort} />

      {hasMore && (
        <div className="flex flex-col items-center gap-2 pt-2">
          <p className="text-xs text-fg-subtle">
            {formatCount(filteredRows.length)}건 중 {formatCount(visibleRows.length)}건 표시 중
          </p>
          <button
            onClick={() => setVisibleCount((n) => n + ROWS_PER_PAGE)}
            className="inline-flex items-center gap-1.5 rounded-lg border border-border bg-surface px-4 py-2 text-xs font-semibold text-fg-muted hover:bg-surface-2 transition-colors"
          >
            <i className="bx bx-chevron-down text-base" />
            {formatCount(Math.min(ROWS_PER_PAGE, filteredRows.length - visibleRows.length))}건 더 보기
          </button>
        </div>
      )}
    </div>
  );
}

// ── 메인 컴포넌트 ─────────────────────────────────────────────────────────────

export default function FileCompareClient() {
  const [phase, setPhase] = useState<Phase>('idle');
  const [error, setError] = useState<string | null>(null);
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  // 결과의 출처는 탭 저장소 하나다. 새로고침해도 같은 값이 되살아나고, 서버 렌더에는
  // 저장소가 없으므로 서버 스냅샷은 null 이다(hydration 이 어긋나지 않는다).
  const stored = useSyncExternalStore(subscribeCompare, peekCompare, () => null);

  // 탭 저장소는 로그아웃해도 남는다 — 같은 탭에 다른 계정(다른 기업)이 들어오면 앞
  // 사람의 광고 성과가 보이게 된다. 저장한 사용자와 지금 사용자가 같을 때만 꺼낸다.
  const { data: session, status: sessionStatus } = useSession();
  const ownerId = session?.user?.id ?? '';
  const sessionReady = sessionStatus !== 'loading';
  const foreign = stored !== null && sessionReady && stored.owner !== ownerId;
  const mine = stored !== null && sessionReady && !foreign ? stored : null;

  // 남의 결과는 보여 주지 않는 데서 그치지 않고 저장소에서도 지운다(외부 저장소 동기화라
  // effect 가 맞는 자리다 — 렌더 중에 지우면 구독자에게 렌더 도중 알림이 간다).
  useEffect(() => {
    if (foreign) clearCompare();
  }, [foreign]);

  const handleFile = useCallback(async (file: File) => {
    // .xls 는 서버가 파싱하지 못한다. 예전 정규식(`xlsx?`)은 이걸 통과시켜서
    // 드래그&드롭으로 올린 사용자가 한참 뒤에 정체불명의 파싱 오류를 만났다.
    if (!file.name.match(/\.xlsx$/i)) {
      setError(
        'Excel 파일(.xlsx)만 업로드할 수 있습니다. 구형 .xls 파일은 Excel에서 "다른 이름으로 저장 → .xlsx"로 변환해 주세요.',
      );
      setPhase('error');
      return;
    }
    setPhase('loading');
    setError(null);
    try {
      const data = await parseKeywordCompare(file);
      saveCompare(ownerId, file.name, data);
      setPhase('idle');
    } catch (err) {
      setError(err instanceof Error ? err.message : '파일 파싱에 실패했습니다.');
      setPhase('error');
    }
  }, [ownerId]);

  const onFiles = useCallback((files: File[]) => handleFile(files[0]), [handleFile]);
  const { isDragging, handlers: dropHandlers } = useFileDrop(onFiles);

  const handleReset = useCallback(() => {
    // '새 파일 업로드'는 지난 결과를 버리겠다는 뜻이다 — 저장소에서도 지운다.
    // 오류 화면의 '다시 시도'도 여기로 오는데, 그땐 지울 결과가 이미 없다.
    clearCompare();
    setPhase('idle');
    setError(null);
  }, []);

  if (phase === 'loading') return <LoadingState />;
  if (phase === 'error') return <ErrorState message={error ?? '알 수 없는 오류'} onRetry={handleReset} />;
  // 세션을 확인하기 전에는 업로드 화면도 그리지 않는다 — 결과가 있는 사용자에게
  // 업로드 화면이 번쩍였다가 결과로 바뀌는 일을 막는다.
  if (stored && !sessionReady) return <LoadingState />;
  if (mine) {
    return (
      <ResultView
        // 새 파일을 분석하면 시트 탭·필터·정렬을 처음부터 — 지난 파일의 상태가 남지 않게
        key={mine.savedAt}
        result={mine.result}
        fileName={mine.fileName}
        savedAt={mine.savedAt}
        notPersisted={!mine.persisted}
        ownerId={ownerId}
        onReset={handleReset}
      />
    );
  }

  return (
    <UploadZone
      isDragging={isDragging}
      onFile={handleFile}
      dropHandlers={dropHandlers}
      fileInputRef={fileInputRef}
    />
  );
}
