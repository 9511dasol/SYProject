/**
 * dev 의 기업 열람 — 대시보드에서 기업을 골라 그 기업의 리포트를 **읽기 전용**으로 본다.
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

/** 대시보드 기업 열람 화면의 주소 — 기업 목록 / 리포트 목록 / 리포트 상세 */
export function viewHref(companyId?: number, period?: { year: number; month: number }): string {
  if (companyId == null) return '/dashboard';
  const qs = new URLSearchParams({ company: String(companyId) });
  if (period) qs.set('period', periodParam(period.year, period.month));
  return `/dashboard?${qs.toString()}`;
}
