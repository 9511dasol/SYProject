import type { Metadata } from 'next';
import { auth } from '@/auth';
import RankMonitorClient from '@/app/rank-monitor/RankMonitorClient';
import { DevCompanyScope } from '@/components/dev/CompanyView';
import AuthGate from '@/components/ui/AuthGate';
import FeatureGate from '@/components/ui/FeatureGate';
import { firstParam, parseCompanyParam } from '@/lib/viewCompany';

export const metadata: Metadata = {
  title: '키워드 순위 모니터링',
  description: '키워드 노출 순위를 날짜별로 기록하고 목표 이탈을 감지합니다.',
};

type SearchParams = Promise<{ [key: string]: string | string[] | undefined }>;

export default async function RankMonitorPage({ searchParams }: { searchParams: SearchParams }) {
  const session = await auth();

  // dev(플랫폼 운영자)는 소속 기업이 없다 — 기업을 골라 그 기업의 감시 현황을 읽기 전용으로 본다.
  if (session?.user.role === 'dev') {
    const companyId = parseCompanyParam(firstParam((await searchParams).company));
    return (
      <AuthGate>
        <FeatureGate flag="is_rank_monitor_enabled">
          <DevCompanyScope
            path="/rank-monitor"
            companyId={companyId}
            title="키워드 순위 모니터링"
            what="키워드 순위 감시"
          >
            {companyId != null && <RankMonitorClient viewCompanyId={companyId} />}
          </DevCompanyScope>
        </FeatureGate>
      </AuthGate>
    );
  }

  return (
    <AuthGate>
      <FeatureGate flag="is_rank_monitor_enabled">
        <RankMonitorClient />
      </FeatureGate>
    </AuthGate>
  );
}
