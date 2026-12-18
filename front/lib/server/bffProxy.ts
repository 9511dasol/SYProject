import { NextRequest, NextResponse } from 'next/server';
import { auth } from '@/auth';
import { backendHeaders, clientIpFrom } from '@/lib/server/backendHeaders';
import { VIEW_COMPANY_HEADER } from '@/lib/viewCompany';

const BACKEND_URL = process.env.API_URL ?? process.env.NEXT_PUBLIC_API_URL ?? 'http://localhost:8000';

export interface ProxyOptions {
  /** FastAPI 쪽 경로 (예: '/api/marketing/upload') */
  backendPath: string;
  /** true면 응답 바디를 JSON 파싱하지 않고 그대로(Blob) 전달한다 — Excel 다운로드 등 */
  binary?: boolean;
  /** binary 응답일 때 Content-Type/Content-Disposition 외에 그대로 전달할 백엔드 응답 헤더 이름 목록 */
  passthroughHeaders?: string[];
}

/**
 * 로그인한 사용자만 FastAPI 백엔드를 호출할 수 있도록 감싸는 공용 BFF 프록시.
 * NextAuth 세션의 accessToken을 Authorization 헤더에 실어 전달하므로
 * 브라우저는 FastAPI 주소를 몰라도 되고, FastAPI 쪽 엔드포인트도 인증 없이는 호출되지 않는다.
 *
 * - GET/DELETE: 들어온 쿼리스트링을 그대로 전달, 바디 없음
 * - multipart/form-data 요청(파일 업로드): 브라우저 FormData를 그대로 전달
 *   (axios의 Node 어댑터는 네이티브 FormData의 멀티파트 경계를 제대로 못 만들어서
 *   반드시 fetch로 전달해야 한다 — Content-Type을 직접 지정하면 안 됨, fetch가 자동으로 채움)
 * - 그 외 POST/PATCH: JSON 바디를 그대로 전달
 */
export async function proxyToBackend(
  request: NextRequest,
  opts: ProxyOptions,
): Promise<NextResponse> {
  const session = await auth();
  if (!session?.accessToken) {
    return NextResponse.json({ message: '인증이 필요합니다.' }, { status: 401 });
  }

  const url = new URL(opts.backendPath, BACKEND_URL);
  request.nextUrl.searchParams.forEach((value, key) => url.searchParams.append(key, value));

  const headers: HeadersInit = {
    ...backendHeaders(clientIpFrom(request.headers)),
    Authorization: `Bearer ${session.accessToken}`,
  };
  // dev 의 기업 열람(대시보드) — 고른 기업을 백엔드에 알린다. 백엔드는 dev 가 아닌
  // 사용자의 이 헤더를 무시하지만, 여기서도 dev 세션일 때만 실어 의미 없는 값을 흘리지 않는다.
  // 열람은 읽기 전용이다: 백엔드(core/tenant.py)가 데이터를 바꾸는 요청을 403 으로 막는다.
  const viewCompanyId = request.headers.get(VIEW_COMPANY_HEADER);
  if (viewCompanyId && session.user?.role === 'dev') {
    (headers as Record<string, string>)[VIEW_COMPANY_HEADER] = viewCompanyId;
  }
  const init: RequestInit = { method: request.method, headers };

  const contentType = request.headers.get('content-type') ?? '';
  const hasBody = request.method !== 'GET' && request.method !== 'HEAD' && request.method !== 'DELETE';

  if (hasBody && contentType.includes('multipart/form-data')) {
    init.body = await request.formData();
  } else if (hasBody && contentType.includes('application/octet-stream')) {
    // 큰 파일의 조각(lib/api/chunkedUpload.ts) — 텍스트로 읽으면 바이트가 깨진다.
    init.body = await request.arrayBuffer();
    (headers as Record<string, string>)['Content-Type'] = 'application/octet-stream';
  } else if (hasBody) {
    const raw = await request.text();
    if (raw) {
      init.body = raw;
      (headers as Record<string, string>)['Content-Type'] = 'application/json';
    }
  }

  let response: Response;
  try {
    response = await fetch(url, init);
  } catch {
    return NextResponse.json({ message: '백엔드 서버에 연결할 수 없습니다.' }, { status: 502 });
  }

  if (opts.binary) {
    if (!response.ok) {
      const errText = await response.text();
      return new NextResponse(errText, {
        status: response.status,
        headers: { 'Content-Type': response.headers.get('content-type') ?? 'application/json' },
      });
    }
    const headers: Record<string, string> = {
      'Content-Type': response.headers.get('content-type') ?? 'application/octet-stream',
      'Content-Disposition': response.headers.get('content-disposition') ?? 'attachment',
    };
    // Content-Length 는 일부러 전달하지 않는다. fetch 는 gzip 응답을 자동으로 풀어
    // 주지만 헤더의 길이는 **압축된** 크기 그대로라, 그 값을 그대로 내보내면 실제
    // 전송량과 어긋나 엑셀·zip 이 잘린 채 내려받아진다. 런타임이 알아서 계산하게 둔다.
    for (const name of opts.passthroughHeaders ?? []) {
      const value = response.headers.get(name);
      if (value !== null) headers[name] = value;
    }

    // 바디를 그대로 흘려보낸다. 예전에는 arrayBuffer() 로 파일 전체를 이 프로세스
    // 메모리에 올린 뒤 다시 내보냈다 — 큰 엑셀/zip 에서 BFF 가 응답 크기 제한에
    // 걸리던 원인이다(그래서 엑셀을 메일로 보내는 우회 경로가 생겼다).
    return new NextResponse(response.body, { status: response.status, headers });
  }

  // 204·205·304 는 규격상 본문을 가질 수 없다. NextResponse.json 은 "null" 이라는
  // 본문을 항상 실으므로 Response 생성자가 TypeError 를 던지고, 이 핸들러 전체가
  // 500 이 된다 — 백엔드는 이미 일을 끝낸 뒤라 "삭제는 됐는데 실패했다는 알림"이
  // 뜨는 원인이었다 (문구 기록 삭제 204 에서 실제로 겪음, 2026-11-28).
  if (response.status === 204 || response.status === 205 || response.status === 304) {
    return new NextResponse(null, { status: response.status });
  }

  const text = await response.text();
  if (!text) return NextResponse.json(null, { status: response.status });

  // 백엔드가 JSON이 아닌 응답(로드밸런서의 502 HTML, 프록시 타임아웃 페이지 등)을 주면
  // JSON.parse가 던지면서 이 Route Handler 자체가 500이 된다 — 원래 상태 코드와 본문을
  // 잃지 않도록 파싱 실패를 그대로 감싸서 돌려준다.
  try {
    return NextResponse.json(JSON.parse(text), { status: response.status });
  } catch {
    return NextResponse.json(
      {
        message: '백엔드가 올바르지 않은 형식으로 응답했습니다.',
        detail: text.slice(0, 500),
      },
      { status: response.status >= 400 ? response.status : 502 },
    );
  }
}
