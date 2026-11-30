import { NextRequest } from 'next/server';
import { proxyToBackend } from '@/lib/server/bffProxy';

// 응답은 시안 N장을 담은 JSON(base64)이라 수 MB 가 된다. `binary: true` 는 바디를
// 파싱·재직렬화하지 않고 백엔드 응답을 그대로 흘려보내므로, 큰 응답을 한 번 더
// 메모리에 펼치지 않는다.
export async function POST(request: NextRequest) {
  return proxyToBackend(request, {
    backendPath: '/api/image-filter/edit',
    binary: true,
  });
}
