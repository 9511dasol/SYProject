/**
 * dev 의 기업 열람 — 업무 화면(대시보드·리포트 메일·순위 모니터링·관리자 화면)에서 기업을
 * 골라 그 기업 데이터를 **읽기 전용**으로 본다. dev 는 기업을 고르지 않으면 업무 데이터를
 * 볼 수 없다(백엔드가 400 — 예전의 "dev → sy" 과도기는 없앴다).
 *
 * 고른 기업은 주소의 ?company= 가 정한다. 왼쪽 메뉴와 상단 표시가 이 값을 다른 업무 화면으로
 * 이어 준다(components/layout/Sidebar.tsx · ViewCompanyBar.tsx).
 *
 * 브라우저 → BFF → 백엔드로 이 헤더 하나가 고른 기업을 나른다. BFF 는 dev 세션일 때만
 * 백엔드로 넘기고(lib/server/bffProxy.ts), 백엔드는 열람마다 감사 로그를 남기며 데이터를
 * 바꾸는 요청을 막는다(back/app/core/tenant.py). 서버·브라우저 양쪽에서 쓰므로 순수 상수만 둔다.
 */
export const VIEW_COMPANY_HEADER = 'X-Company-Id';

/** 기업 열람 요청에 붙일 헤더 — companyId 가 없으면(자기 기업) 빈 객체 */
export function viewCompanyHeaders(companyId?: number | null): Record<string, string> {
  return companyId == null ? {} : { [VIEW_COMPANY_HEADER]: String(companyId) };
}

/** URL 의 period 값("2026-11") → { year, month }. 형식이 틀리면 null */
export function parsePeriodParam(value: string | undefined): { year: number; month: number } | null {
  const m = value?.match(/^(\d{4})-(\d{1,2})$/);
  if (!m) return null;
  const year = Number(m[1]);
  const month = Number(m[2]);
  return month >= 1 && month <= 12 ? { year, month } : null;
}

export function periodParam(year: number, month: number): string {
  return `${year}-${String(month).padStart(2, '0')}`;
}

/** 주소의 기업 값 — 양의 정수만 받는다 */
export function parseCompanyParam(value: string | null | undefined): number | undefined {
  if (value == null || !/^\d+$/.test(value)) return undefined;
  const id = Number(value);
  return Number.isSafeInteger(id) && id > 0 ? id : undefined;
}

/** 서버 page 의 searchParams 에서 한 값 꺼내기 — 같은 이름이 여러 번이면 첫 값 */
export function firstParam(value: string | string[] | undefined): string | undefined {
  return Array.isArray(value) ? value[0] : value;
}

/**
 * dev 가 기업을 골라 보는 업무 화면. 여기 없는 화면(크리에이티브 도구·dev 운영 화면·프로필)은
 * 업무 데이터를 보지 않으므로 기업을 고르지 않는다.
 */
export const COMPANY_SCOPED_PATHS = [
  '/dashboard',
  '/report-email',
  '/rank-monitor',
  '/admin/periods',
  '/admin/report-logs',
  '/admin/ai-usage-logs',
] as const;

export function isCompanyScoped(pathname: string): boolean {
  return COMPANY_SCOPED_PATHS.some((p) => pathname === p || pathname.startsWith(`${p}/`));
}

/** 업무 화면 주소에 고른 기업을 붙인다 — 기업이 없으면 그 화면의 기업 목록 */
export function companyHref(path: string, companyId?: number): string {
  return companyId == null ? path : `${path}?company=${companyId}`;
}

/** 대시보드 기업 열람 화면의 주소 — 기업 목록 / 리포트 목록 / 리포트 상세 */
export function viewHref(companyId?: number, period?: { year: number; month: number }): string {
  if (companyId == null) return '/dashboard';
  const qs = new URLSearchParams({ company: String(companyId) });
  if (period) qs.set('period', periodParam(period.year, period.month));
  return `/dashboard?${qs.toString()}`;
}
