import type { Metadata } from 'next';
import { auth } from '@/auth';
import AdminReportLogsClient from '@/app/admin/report-logs/AdminReportLogsClient';
import { DevCompanyScope } from '@/components/dev/CompanyView';
import AdminGate from '@/components/ui/AdminGate';
import { firstParam, parseCompanyParam } from '@/lib/viewCompany';

export const metadata: Metadata = {
  title: '리포트 발송 로그',
  description: '리포트 메일 발송 이력 조회 및 실패 건 재발송',
};

type SearchParams = Promise<{ [key: string]: string | string[] | undefined }>;

export default async function AdminReportLogsPage({ searchParams }: { searchParams: SearchParams }) {
  const session = await auth();

  // dev 는 소속 기업이 없다 — 기업을 골라 그 기업의 리포트 발송 로그를 읽기 전용으로 본다
  if (session?.user.role === 'dev') {
    const companyId = parseCompanyParam(firstParam((await searchParams).company));
    return (
      <AdminGate>
        <DevCompanyScope path="/admin/report-logs" companyId={companyId} title="리포트 발송 로그" what="리포트 발송 로그">
          {companyId != null && <AdminReportLogsClient viewCompanyId={companyId} />}
        </DevCompanyScope>
      </AdminGate>
    );
  }

  return (
    <AdminGate>
      <AdminReportLogsClient />
    </AdminGate>
  );
}
