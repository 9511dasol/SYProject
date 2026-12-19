'use client';

import { Fragment } from 'react';
import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import Alert from '@/components/ui/Alert';
import EmptyState from '@/components/ui/EmptyState';
import Spinner from '@/components/ui/Spinner';
import { fetchJson } from '@/lib/api/authFetch';
import { queryKeys } from '@/lib/queryKeys';
import { companyHref } from '@/lib/viewCompany';
import type { DevCompany, DevCompanyListResponse } from '@/types/dev';

/**
 * dev 의 기업 열람 — 업무 화면들이 함께 쓰는 조각(기업 목록·열람 안내·기업 고르기 관문).
 *
 * 고른 기업의 데이터는 **읽기 전용**이다. 화면은 쓰기 버튼을 숨기고, 백엔드도 데이터를 바꾸는
 * 요청을 403 으로 막는다(back/app/core/tenant.py). 열람마다 감사 로그(data.view_as_dev)가 남는다.
 */

/** 전체 기업 목록 — 기업 열람 화면·상단 표시가 같은 캐시를 쓴다 */
export function useDevCompanies() {
  return useQuery({
    queryKey: queryKeys.devCompanies(),
    queryFn: () => fetchJson<DevCompanyListResponse>('/api/dev/companies', undefined, '기업 목록 조회 실패'),
  });
}

/** 가나다순 — 한글·영문·숫자가 섞여도 사람이 읽는 순서로 */
export function sortCompanies(items: DevCompany[]): DevCompany[] {
  return [...items].sort((a, b) => a.name.localeCompare(b.name, 'ko', { numeric: true }));
}

const CARD =
  'flex items-center gap-3 rounded-xl border border-border bg-surface px-4 py-3 text-left ' +
  'hover:border-primary hover:bg-surface-2 transition-colors';

export const COMPANY_CARD_CLASS = CARD;

export function CompanyStatusBadges({ company }: { company: DevCompany }) {
  return (
    <>
      {company.is_trial && (
        <span className="shrink-0 rounded px-1.5 py-0.5 text-[11px] font-semibold bg-primary-soft text-primary">체험</span>
      )}
      {!company.is_active && (
        <span className="shrink-0 rounded px-1.5 py-0.5 text-[11px] font-semibold bg-surface-3 text-fg-muted">정지</span>
      )}
    </>
  );
}

/** 기업 카드 목록 — 누르면 hrefFor(기업) 로 간다 */
export function CompanyCards({
  companies,
  hrefFor,
  intro,
}: {
  companies: DevCompany[];
  hrefFor: (companyId: number) => string;
  intro: string;
}) {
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
        {intro} ({companies.length}곳)
      </p>
      <ul className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {sortCompanies(companies).map((c) => (
          <li key={c.id}>
            <Link href={hrefFor(c.id)} className={CARD}>
              <span className="flex items-center justify-center w-10 h-10 rounded-lg bg-primary-soft text-primary shrink-0">
                <i className="bx bx-buildings text-xl" aria-hidden />
              </span>
              <span className="min-w-0 flex-1">
                <span className="flex items-center gap-1.5">
                  <span className="truncate font-semibold text-fg">{c.name}</span>
                  <CompanyStatusBadges company={c} />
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

/** 읽기 전용 열람 안내 — what 은 "리포트"·"순위 감시" 처럼 보고 있는 것 */
export function ViewNotice({ company, what }: { company: DevCompany; what: string }) {
  return (
    <div className="flex items-start gap-2 rounded-xl border border-badge-warn-bdr bg-badge-warn-bg px-4 py-3 text-sm text-badge-warn-fg">
      <i className="bx bx-show text-lg shrink-0" aria-hidden />
      <p>
        <strong className="font-semibold">{company.name}</strong> 의 {what}을(를) 읽기 전용으로 보고 있습니다.
        데이터는 바꿀 수 없고, 열람 기록은 감사 로그에 남습니다.
      </p>
    </div>
  );
}

export function LoadingRow({ label }: { label: string }) {
  return (
    <div className="flex items-center justify-center gap-3 py-16 text-fg-subtle">
      <Spinner size="sm" />
      <span className="text-sm">{label}</span>
    </div>
  );
}

/**
 * 기업 고르기 관문 — dev 가 업무 화면에 들어오면 먼저 기업을 고르고, 고른 기업이 있을 때만
 * children(그 기업을 보는 화면)을 그린다. 기업을 고르기 전에는 업무 데이터 요청을 하나도
 * 보내지 않는다(dev 의 헤더 없는 요청은 백엔드가 400 으로 거절한다).
 */
export function DevCompanyScope({
  path,
  companyId,
  title,
  what,
  children,
}: {
  /** 이 화면의 주소 — 기업 카드가 path?company=ID 로 간다 */
  path: string;
  companyId?: number;
  /** 화면 제목(스크린 리더용) */
  title: string;
  /** 안내 문구에 들어갈 "보고 있는 것" */
  what: string;
  children: React.ReactNode;
}) {
  const companies = useDevCompanies();
  const company = companyId == null ? undefined : companies.data?.items.find((c) => c.id === companyId);

  // 안내까지만 이 틀에 두고, 화면 본문은 자기 틀(폭·여백)을 그대로 쓴다
  return (
    <>
      <div className="max-w-6xl w-full mx-auto px-4 sm:px-6 pt-6 sm:pt-8 space-y-4">
        {/* 기업을 고른 뒤에는 화면 본문이 제목을 갖는다 — 제목이 둘이 되지 않게 고르기 전에만 */}
        {!company && <h1 className="sr-only">{title}</h1>}
        {companies.error ? (
          <Alert>{companies.error instanceof Error ? companies.error.message : '기업 목록 조회 실패'}</Alert>
        ) : companies.isLoading ? (
          <LoadingRow label="기업 목록을 불러오는 중…" />
        ) : companyId == null ? (
          <div className="pb-8 space-y-3">
            <p className="text-sm font-semibold text-fg">기업 목록</p>
            <CompanyCards
              companies={companies.data?.items ?? []}
              hrefFor={(id) => companyHref(path, id)}
              intro={`기업을 고르면 그 기업의 ${what}을(를) 읽기 전용으로 봅니다.`}
            />
          </div>
        ) : !company ? (
          <EmptyState
            icon="bx-buildings"
            title="기업을 찾을 수 없습니다"
            action={<Link href={path} className="text-sm text-primary hover:underline">기업 목록으로</Link>}
          />
        ) : (
          <ViewNotice company={company} what={what} />
        )}
      </div>
      {/* 상단 표시로 기업을 바꿔도 같은 화면이 그대로 붙어 있다(주소의 쿼리만 바뀜) — 기업마다
          새로 그려 앞 기업의 목록·필터·쪽 번호가 새 기업 이름 아래 남지 않게 한다 */}
      {company && <Fragment key={company.id}>{children}</Fragment>}
    </>
  );
}
