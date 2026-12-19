import type { Metadata } from 'next';
import { redirect } from 'next/navigation';
import { auth } from '@/auth';
import AdminUsersClient from '@/app/admin/users/AdminUsersClient';
import AdminGate from '@/components/ui/AdminGate';
import { firstParam, parseCompanyParam } from '@/lib/viewCompany';

export const metadata: Metadata = {
  title: '사용자 관리',
  description: '계정 목록 조회 및 권한 · 활성 상태 관리, 운영 계정 생성',
};

type SearchParams = Promise<{ [key: string]: string | string[] | undefined }>;

export default async function AdminUsersPage({ searchParams }: { searchParams: SearchParams }) {
  const session = await auth();

  // dev 의 계정 관리는 전 기업을 다루는 /dev/users 가 맡는다 — 고른 기업은 필터로 이어 준다
  if (session?.user.role === 'dev') {
    const companyId = parseCompanyParam(firstParam((await searchParams).company));
    redirect(companyId == null ? '/dev/users' : `/dev/users?company=${companyId}`);
  }

  return (
    <AdminGate>
      <AdminUsersClient />
    </AdminGate>
  );
}
