import type { Metadata } from 'next';
import { auth } from '@/auth';
import ReportEmailClient from './ReportEmailClient';
import { DevCompanyScope } from '@/components/dev/CompanyView';
import FeatureGate from '@/components/ui/FeatureGate';
import { firstParam, parseCompanyParam } from '@/lib/viewCompany';

export const metadata: Metadata = {
  title: '코멘트 & 리포트 메일',
  description: '분석 데이터를 기반으로 AI 코멘트를 생성하고 리포트 메일을 발송합니다.',
};

type SearchParams = Promise<{ [key: string]: string | string[] | undefined }>;

export default async function ReportEmailPage({ searchParams }: { searchParams: SearchParams }) {
  const session = await auth();

  // dev(플랫폼 운영자)는 소속 기업이 없다 — 기업을 골라 그 기업의 발송 이력만 읽기 전용으로 본다.
  if (session?.user.role === 'dev') {
    const companyId = parseCompanyParam(firstParam((await searchParams).company));
    return (
      <FeatureGate flag="is_report_email_enabled">
        <DevCompanyScope
          path="/report-email"
          companyId={companyId}
          title="코멘트 & 리포트 메일"
          what="리포트 메일 발송 이력"
        >
          <ReportEmailClient viewCompanyId={companyId} />
        </DevCompanyScope>
      </FeatureGate>
    );
  }

  return (
    <FeatureGate flag="is_report_email_enabled">
      <ReportEmailClient />
    </FeatureGate>
  );
}
