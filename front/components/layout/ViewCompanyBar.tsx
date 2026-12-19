'use client';

import { usePathname, useRouter, useSearchParams } from 'next/navigation';
import { useSession } from 'next-auth/react';
import { sortCompanies, useDevCompanies } from '@/components/dev/CompanyView';
import { companyHref, isCompanyScoped, parseCompanyParam } from '@/lib/viewCompany';

/**
 * 상단의 "열람 중인 기업" 표시 — dev 가 업무 화면(lib/viewCompany.ts COMPANY_SCOPED_PATHS)에
 * 있을 때만 보인다. 여기서 기업을 바꾸면 같은 화면이 그 기업으로 다시 열린다(다른 조건은
 * 버린다 — 예: 대시보드의 달은 새 기업에 없을 수 있다).
 *
 * useSearchParams 를 쓰므로 반드시 <Suspense> 안에서 그린다(Next 문서: 정적 페이지 빌드 실패).
 */
export default function ViewCompanyBar() {
  const { data: session } = useSession();
  const pathname = usePathname();
  const isDev = session?.user.role === 'dev';
  if (!isDev || !isCompanyScoped(pathname)) return null;
  return <CompanySelect pathname={pathname} />;
}

function CompanySelect({ pathname }: { pathname: string }) {
  const router = useRouter();
  const searchParams = useSearchParams();
  const companyId = parseCompanyParam(searchParams.get('company'));
  const companies = useDevCompanies();

  const items = sortCompanies(companies.data?.items ?? []);
  const current = items.find((c) => c.id === companyId);

  return (
    <label
      className={`flex items-center gap-1.5 h-8 pl-2 pr-1 rounded-lg border text-xs max-w-[46vw] sm:max-w-xs
        ${current
          ? 'border-badge-warn-bdr bg-badge-warn-bg text-badge-warn-fg'
          : 'border-border bg-surface-2 text-fg-muted'}`}
      title={current ? `${current.name} 열람 중 — 읽기 전용` : '볼 기업을 고르세요'}
    >
      <i className={`bx ${current ? 'bx-show' : 'bx-buildings'} text-base shrink-0`} aria-hidden />
      <span className="hidden md:inline shrink-0 font-semibold">{current ? '열람 중' : '기업'}</span>
      <select
        aria-label="열람할 기업"
        value={companyId ?? ''}
        disabled={companies.isLoading}
        onChange={(e) => {
          const next = parseCompanyParam(e.target.value);
          router.push(companyHref(pathname, next));
        }}
        className="min-w-0 flex-1 truncate bg-transparent font-semibold outline-none cursor-pointer
          focus-visible:ring-2 focus-visible:ring-primary rounded"
      >
        <option value="">{companies.isLoading ? '불러오는 중…' : '기업 목록'}</option>
        {items.map((c) => (
          <option key={c.id} value={c.id}>
            {c.name}
            {c.is_trial ? ' (체험)' : ''}
            {!c.is_active ? ' (정지)' : ''}
          </option>
        ))}
        {companyId != null && !current && !companies.isLoading && (
          <option value={companyId}>기업 #{companyId}</option>
        )}
      </select>
      {current && <span className="hidden lg:inline shrink-0 text-[11px] opacity-80">읽기 전용</span>}
    </label>
  );
}
