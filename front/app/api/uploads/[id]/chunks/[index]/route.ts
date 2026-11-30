import { NextRequest } from 'next/server';
import { proxyToBackend } from '@/lib/server/bffProxy';

/** BFF: 큰 파일의 조각 하나 전달 — 본문은 바이너리(application/octet-stream). */
export async function PUT(
  request: NextRequest,
  { params }: { params: Promise<{ id: string; index: string }> },
) {
  const { id, index } = await params;
  return proxyToBackend(request, {
    backendPath: `/api/uploads/${encodeURIComponent(id)}/chunks/${encodeURIComponent(index)}`,
  });
}
