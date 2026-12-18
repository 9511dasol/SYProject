import type { Metadata } from 'next';
import { auth } from '@/auth';
import DashboardClient from '@/app/dashboard/DashboardClient';
import DevCompanyView from '@/app/dashboard/DevCompanyView';
import FeatureGate from '@/components/ui/FeatureGate';
import { parsePeriodParam } from '@/lib/viewCompany';

export const metadata: Metadata = {
  title: 'SA 광고 대시보드',
  description: '매체 데이터 분석 및 리포트 조회',
};

type SearchParams = Promise<{ [key: string]: string | string[] | undefined }>;

function single(value: string | string[] | undefined): string | undefined {
  return Array.isArray(value) ? value[0] : value;
}

export default async function DashboardPage({ searchParams }: { searchParams: SearchParams }) {
  const session = await auth();

  // dev(플랫폼 운영자)는 소속 기업이 없다 — 업로드 화면 대신 기업을 골라 리포트를 읽기 전용으로 본다.
  if (session?.user.role === 'dev') {
    const params = await searchParams;
    const company = Number(single(params.company));
    return (
      <FeatureGate flag="is_dashboard_enabled">
        <DevCompanyView
          companyId={Number.isInteger(company) && company > 0 ? company : undefined}
          period={parsePeriodParam(single(params.period))}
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
