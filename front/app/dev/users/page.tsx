import type { Metadata } from 'next';
import DevUsersClient from '@/app/dev/users/DevUsersClient';
import DevGate from '@/components/ui/DevGate';
import { firstParam, parseCompanyParam } from '@/lib/viewCompany';

export const metadata: Metadata = {
  title: '전체 계정 관리',
  description: '전 기업 계정 조회·생성·수정·삭제·잠금 해제',
};

type SearchParams = Promise<{ [key: string]: string | string[] | undefined }>;

export default async function DevUsersPage({ searchParams }: { searchParams: SearchParams }) {
  // ?company=ID 로 들어오면(사용자 관리 화면에서 넘어온 경우 등) 그 기업을 처음 필터로 둔다
  const initialCompanyId = parseCompanyParam(firstParam((await searchParams).company)) ?? null;
  return (
    <DevGate>
      <DevUsersClient key={initialCompanyId ?? 'all'} initialCompanyId={initialCompanyId} />
    </DevGate>
  );
}
