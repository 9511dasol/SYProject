'use client';

import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { useQuery } from '@tanstack/react-query';
import DbDashboard from '@/components/marketing/DbDashboard';
import type { Period } from '@/components/marketing/PeriodPicker';
import Alert from '@/components/ui/Alert';
import EmptyState from '@/components/ui/EmptyState';
import Spinner from '@/components/ui/Spinner';
import { fetchJson } from '@/lib/api/authFetch';
import { getPeriods } from '@/lib/marketingClient';
import { queryKeys } from '@/lib/queryKeys';
import { viewHref } from '@/lib/viewCompany';
import type { DevCompany, DevCompanyListResponse } from '@/types/dev';

/**
 * dev 의 SA 광고 대시보드 — 기업 목록(가나다순) → 그 기업의 월별 리포트 목록 → 리포트 상세.
 *
 * 단계는 주소(/dashboard?company=…&period=…)가 정한다. 뒤로 가기·새로고침·링크 공유가 그대로
 * 된다. 고른 기업의 데이터는 **읽기 전용**이다 — 업로드·행 편집·AI 코멘트 갱신은 화면에서
 * 숨기고, 백엔드도 데이터를 바꾸는 요청을 403 으로 막는다(back/app/core/tenant.py).
 * 열람마다 감사 로그(data.view_as_dev)가 남는다.
 *
 * 나중에 기업 안에 팀이 생기면 "기업 → 팀 → 리포트"로 한 단계만 끼운다
 * (docs/멀티테넌시-개편-기획확정.md 10장).
 */
interface Props {
  companyId?: number;
  period?: Period | null;
}

const CARD =
  'flex items-center gap-3 rounded-xl border border-border bg-surface px-4 py-3 text-left ' +
  'hover:border-primary hover:bg-surface-2 transition-colors';

export default function DevCompanyView({ companyId, period }: Props) {
  const companies = useQuery({
    queryKey: queryKeys.devCompanies(),
    queryFn: () => fetchJson<DevCompanyListResponse>('/api/dev/companies', undefined, '기업 목록 조회 실패'),
  });

  const company = companyId == null ? undefined : companies.data?.items.find((c) => c.id === companyId);

  return (
    <div className="max-w-6xl w-full mx-auto px-4 sm:px-6 py-8 sm:py-10 space-y-6">
      <h1 className="sr-only">SA 광고 대시보드</h1>

      <Breadcrumb companyId={companyId} companyName={company?.name} period={period} />

      {companies.error ? (
        <Alert>{companies.error instanceof Error ? companies.error.message : '기업 목록 조회 실패'}</Alert>
      ) : companies.isLoading ? (
        <Loading label="기업 목록을 불러오는 중…" />
      ) : companyId == null ? (
        <CompanyList companies={companies.data?.items ?? []} />
      ) : !company ? (
        <EmptyState
          icon="bx-buildings"
          title="기업을 찾을 수 없습니다"
          action={<Link href={viewHref()} className="text-sm text-primary hover:underline">기업 목록으로</Link>}
        />
      ) : (
        <>
          <ViewNotice company={company} />
          {period ? (
            <ReportDetail key={company.id} companyId={company.id} period={period} />
          ) : (
            <ReportList companyId={company.id} />
          )}
        </>
      )}
    </div>
  );
}

// ── 위치 표시 ─────────────────────────────────────────────────────────────────

function Breadcrumb({
  companyId,
  companyName,
  period,
}: {
  companyId?: number;
  companyName?: string;
  period?: Period | null;
}) {
  const sep = <i className="bx bx-chevron-right text-fg-subtle" aria-hidden />;
  return (
    <nav aria-label="위치" className="flex flex-wrap items-center gap-1.5 text-sm">
      {companyId == null ? (
        <span className="font-semibold text-fg">기업 목록</span>
      ) : (
        <>
          <Link href={viewHref()} className="text-fg-muted hover:text-fg hover:underline">기업 목록</Link>
          {sep}
          {period ? (
            <>
              <Link href={viewHref(companyId)} className="text-fg-muted hover:text-fg hover:underline">
                {companyName ?? `기업 #${companyId}`}
              </Link>
              {sep}
              <span className="font-semibold text-fg" aria-current="page">
                {period.year}년 {period.month}월
              </span>
            </>
          ) : (
            <span className="font-semibold text-fg" aria-current="page">{companyName ?? `기업 #${companyId}`}</span>
          )}
        </>
      )}
    </nav>
  );
}

function ViewNotice({ company }: { company: DevCompany }) {
  return (
    <div className="flex items-start gap-2 rounded-xl border border-badge-warn-bdr bg-badge-warn-bg px-4 py-3 text-sm text-badge-warn-fg">
      <i className="bx bx-show text-lg shrink-0" aria-hidden />
      <p>
        <strong className="font-semibold">{company.name}</strong> 의 리포트를 읽기 전용으로 보고 있습니다.
        데이터는 바꿀 수 없고, 열람 기록은 감사 로그에 남습니다.
      </p>
    </div>
  );
}

function Loading({ label }: { label: string }) {
  return (
    <div className="flex items-center justify-center gap-3 py-16 text-fg-subtle">
      <Spinner size="sm" />
      <span className="text-sm">{label}</span>
    </div>
  );
}

// ── 1단계: 기업 목록 ──────────────────────────────────────────────────────────

/** 가나다순 — 한글·영문·숫자가 섞여도 사람이 읽는 순서로 */
export function sortCompanies(items: DevCompany[]): DevCompany[] {
  return [...items].sort((a, b) => a.name.localeCompare(b.name, 'ko', { numeric: true }));
}

function CompanyList({ companies }: { companies: DevCompany[] }) {
  if (companies.length === 0) {
    return (
      <EmptyState
        icon="bx-buildings"
        title="등록된 기업이 없습니다"
        action={<Link href="/dev/companies" className="text-sm text-primary hover:underline">기업 관리로</Link>}
      />
    );
  }
  return (
    <section aria-label="기업 목록" className="space-y-3">
      <p className="text-sm text-fg-muted">
        기업을 고르면 그 기업의 월별 리포트를 읽기 전용으로 봅니다. ({companies.length}곳)
      </p>
      <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {sortCompanies(companies).map((c) => (
          <li key={c.id}>
            <Link href={viewHref(c.id)} className={CARD}>
              <span className="flex items-center justify-center w-10 h-10 rounded-lg bg-primary-soft text-primary shrink-0">
                <i className="bx bx-buildings text-xl" aria-hidden />
              </span>
              <span className="min-w-0 flex-1">
                <span className="flex items-center gap-1.5">
                  <span className="truncate font-semibold text-fg">{c.name}</span>
                  {c.is_trial && (
                    <span className="shrink-0 rounded px-1.5 py-0.5 text-[11px] font-semibold bg-primary-soft text-primary">체험</span>
                  )}
                  {!c.is_active && (
                    <span className="shrink-0 rounded px-1.5 py-0.5 text-[11px] font-semibold bg-surface-3 text-fg-muted">정지</span>
                  )}
                </span>
                <span className="block text-xs text-fg-subtle mt-0.5">계정 {c.user_count}개</span>
              </span>
              <i className="bx bx-chevron-right text-fg-subtle shrink-0" aria-hidden />
            </Link>
          </li>
        ))}
      </ul>
    </section>
  );
}

// ── 2단계: 월별 리포트 목록 ───────────────────────────────────────────────────

function ReportList({ companyId }: { companyId: number }) {
  const periods = useQuery({
    queryKey: queryKeys.periods(companyId),
    queryFn: () => getPeriods(companyId),
  });

  if (periods.error) {
    return <Alert>{periods.error instanceof Error ? periods.error.message : '리포트 목록 조회 실패'}</Alert>;
  }
  if (periods.isLoading) return <Loading label="리포트 목록을 불러오는 중…" />;

  const items = periods.data ?? [];
  if (items.length === 0) {
    return <EmptyState icon="bx-data" title="이 기업에는 아직 저장된 리포트가 없습니다" />;
  }

  // 최신 연도부터, 연도 안에서는 최신 달부터
  const byYear = new Map<number, number[]>();
  for (const p of items) byYear.set(p.year, [...(byYear.get(p.year) ?? []), p.month]);
  const years = [...byYear.keys()].sort((a, b) => b - a);

  return (
    <section aria-label="월별 리포트" className="space-y-5">
      <p className="text-sm text-fg-muted">리포트 {items.length}개 · 달을 고르면 상세 리포트를 봅니다.</p>
      {years.map((y) => (
        <div key={y}>
          <h2 className="text-sm font-semibold text-fg mb-2">{y}년</h2>
          <ul className="grid gap-2 grid-cols-2 sm:grid-cols-4 lg:grid-cols-6">
            {[...byYear.get(y)!].sort((a, b) => b - a).map((m) => (
              <li key={m}>
                <Link href={viewHref(companyId, { year: y, month: m })} className={`${CARD} justify-between`}>
                  <span className="font-semibold text-fg tabular-nums">{m}월</span>
                  <i className="bx bx-bar-chart-alt-2 text-fg-subtle" aria-hidden />
                </Link>
              </li>
            ))}
          </ul>
        </div>
      ))}
    </section>
  );
}

// ── 3단계: 리포트 상세 ────────────────────────────────────────────────────────

function ReportDetail({ companyId, period }: { companyId: number; period: Period }) {
  const router = useRouter();
  return (
    <DbDashboard
      viewCompanyId={companyId}
      period={period}
      // 달을 바꿔도 같은 화면이다 — 기록을 쌓지 않고 주소만 바꾼다
      onPeriodChange={(p) => router.replace(viewHref(companyId, p), { scroll: false })}
    />
  );
}
