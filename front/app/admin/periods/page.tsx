import type { Metadata } from 'next';
import { auth } from '@/auth';
import AdminPeriodsClient from '@/app/admin/periods/AdminPeriodsClient';
import { DevCompanyScope } from '@/components/dev/CompanyView';
import AdminGate from '@/components/ui/AdminGate';
import { firstParam, parseCompanyParam } from '@/lib/viewCompany';

export const metadata: Metadata = {
  title: '업로드 데이터 관리',
  description: '연월별 마케팅 데이터 현황 조회 및 삭제',
};

type SearchParams = Promise<{ [key: string]: string | string[] | undefined }>;

export default async function AdminPeriodsPage({ searchParams }: { searchParams: SearchParams }) {
  const session = await auth();

  // dev 는 소속 기업이 없다 — 기업을 골라 그 기업의 업로드 데이터 현황을 읽기 전용으로 본다
  if (session?.user.role === 'dev') {
    const companyId = parseCompanyParam(firstParam((await searchParams).company));
    return (
      <AdminGate>
        <DevCompanyScope path="/admin/periods" companyId={companyId} title="업로드 데이터 관리" what="업로드 데이터 현황">
          {companyId != null && <AdminPeriodsClient viewCompanyId={companyId} />}
        </DevCompanyScope>
      </AdminGate>
    );
  }

  return (
    <AdminGate>
      <AdminPeriodsClient />
    </AdminGate>
  );
}
