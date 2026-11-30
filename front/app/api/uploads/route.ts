import { NextRequest } from 'next/server';
import { proxyToBackend } from '@/lib/server/bffProxy';

/** BFF: 큰 파일 조각 업로드 시작 (lib/api/chunkedUpload.ts). */
export async function POST(request: NextRequest) {
  return proxyToBackend(request, { backendPath: '/api/uploads' });
}
