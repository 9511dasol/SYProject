import { NextRequest } from 'next/server';
import { proxyToBackend } from '@/lib/server/bffProxy';

/** BFF: 이미 올린 큰 파일이 아직 남아 있는지 — 같은 파일을 다시 쓰기 전에 묻는다. */
export async function GET(
  request: NextRequest,
  { params }: { params: Promise<{ id: string }> },
) {
  const { id } = await params;
  return proxyToBackend(request, { backendPath: `/api/uploads/${encodeURIComponent(id)}` });
}
