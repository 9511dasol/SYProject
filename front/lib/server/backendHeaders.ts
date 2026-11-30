/**
 * BFF(이 Next.js 서버) → 백엔드 요청에 붙이는 공통 헤더.
 *
 * - X-BFF-Secret: 백엔드가 BFF_SHARED_SECRET 을 설정하면 이 값이 맞는 요청만 받는다.
 *   백엔드 포트를 직접 두드리는 요청을 걸러내기 위한 것이다. 값이 없으면 보내지 않는다.
 * - X-Client-IP: 실제 브라우저 IP. 없으면 백엔드는 모든 사용자를 Vercel 출구 IP 하나로
 *   보고 로그인 시도 제한을 다 같이 나눠 쓴다. 백엔드는 비밀이 맞을 때만 이 값을 믿는다.
 *
 * 서버 전용이다 — BFF_SHARED_SECRET 은 NEXT_PUBLIC_ 접두어가 없어 브라우저 번들에 실리지 않는다.
 */

// 백엔드 설정 검증과 같은 방식으로 다듬는다(BOM·앞뒤 공백 제거). PowerShell 로 넣은
// 비밀값에 BOM 이 섞였던 적이 있는데, 백엔드만 다듬으면 두 값이 어긋나 전부 403 이 된다.
const BFF_SECRET = (process.env.BFF_SHARED_SECRET ?? '').replace(/﻿/g, '').trim();

/** 들어온 요청의 브라우저 IP — Vercel 은 x-forwarded-for 를 자기가 채워 넣는다. */
export function clientIpFrom(headers: Headers): string | null {
  const forwarded = headers.get('x-forwarded-for');
  if (forwarded) {
    const first = forwarded.split(',')[0]?.trim();
    if (first) return first;
  }
  return headers.get('x-real-ip')?.trim() || null;
}

export function backendHeaders(clientIp?: string | null): Record<string, string> {
  const headers: Record<string, string> = {};
  if (BFF_SECRET) headers['X-BFF-Secret'] = BFF_SECRET;
  if (clientIp) headers['X-Client-IP'] = clientIp;
  return headers;
}
