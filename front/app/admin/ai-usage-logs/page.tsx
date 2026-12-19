import type { Metadata } from 'next';
import { auth } from '@/auth';
import AdminAiUsageLogsClient from '@/app/admin/ai-usage-logs/AdminAiUsageLogsClient';
import { DevCompanyScope } from '@/components/dev/CompanyView';
import AdminGate from '@/components/ui/AdminGate';
import { firstParam, parseCompanyParam } from '@/lib/viewCompany';

export const metadata: Metadata = {
  title: 'AI 도구 사용 이력',
  description: '이미지 정제 · 리사이저 AI 업스케일 · 헤딩 문구 추천 사용 이력 조회',
};

type SearchParams = Promise<{ [key: string]: string | string[] | undefined }>;

export default async function AdminAiUsageLogsPage({ searchParams }: { searchParams: SearchParams }) {
  const session = await auth();

  // dev 는 소속 기업이 없다 — 기업을 골라 그 기업의 AI 도구 사용 이력을 읽기 전용으로 본다
  if (session?.user.role === 'dev') {
    const companyId = parseCompanyParam(firstParam((await searchParams).company));
    return (
      <AdminGate>
        <DevCompanyScope path="/admin/ai-usage-logs" companyId={companyId} title="AI 도구 사용 이력" what="AI 도구 사용 이력">
          {companyId != null && <AdminAiUsageLogsClient viewCompanyId={companyId} />}
        </DevCompanyScope>
      </AdminGate>
    );
  }

  return (
    <AdminGate>
      <AdminAiUsageLogsClient />
    </AdminGate>
  );
}
