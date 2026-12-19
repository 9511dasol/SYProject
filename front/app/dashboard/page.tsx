import type { Metadata } from 'next';
import { auth } from '@/auth';
import DashboardClient from '@/app/dashboard/DashboardClient';
import DevCompanyView from '@/app/dashboard/DevCompanyView';
import FeatureGate from '@/components/ui/FeatureGate';
import { firstParam, parseCompanyParam, parsePeriodParam } from '@/lib/viewCompany';

export const metadata: Metadata = {
  title: 'SA 광고 대시보드',
  description: '매체 데이터 분석 및 리포트 조회',
};

type SearchParams = Promise<{ [key: string]: string | string[] | undefined }>;

export default async function DashboardPage({ searchParams }: { searchParams: SearchParams }) {
  const session = await auth();

  // dev(플랫폼 운영자)는 소속 기업이 없다 — 업로드 화면 대신 기업을 골라 리포트를 읽기 전용으로 본다.
  if (session?.user.role === 'dev') {
    const params = await searchParams;
    return (
      <FeatureGate flag="is_dashboard_enabled">
        <DevCompanyView
          companyId={parseCompanyParam(firstParam(params.company))}
          period={parsePeriodParam(firstParam(params.period))}
        />
      </FeatureGate>
    );
  }

  return (
    <FeatureGate flag="is_dashboard_enabled">
      <DashboardClient />
    </FeatureGate>
  );
}
