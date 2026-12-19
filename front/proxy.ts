import { NextResponse } from 'next/server';
import { auth } from '@/auth';

// 인증 없이 접근 가능한 경로 (하위 경로까지 공개)
// '/automation' 은 Meta 광고 트래픽을 받는 상담 랜딩이다. 여기 없으면 광고를 누른
// 방문자가 전원 '/' 로 튕겨 랜딩을 아예 못 본다 — 로그인 전 방문자가 100% 이므로.
const PUBLIC_PATHS = ['/login', '/automation'];

function isPublicPath(pathname: string) {
  // 제품 소개(랜딩) 페이지는 '/' 하나만 공개한다 — PUBLIC_PATHS에 '/'를 넣으면
  // startsWith('/') 때문에 앱 전체가 열려버리므로 여기서 따로 처리한다.
  if (pathname === '/') return true;

  return PUBLIC_PATHS.some((path) => pathname === path || pathname.startsWith(`${path}/`));
}

// 최적화(optimistic) 인증 체크: 쿠키에 담긴 세션만으로 빠르게 리다이렉트 여부를 결정한다.
// 실제 데이터 접근 권한 체크는 각 Route Handler/서버 컴포넌트에서 auth()로 다시 검증한다.
export const proxy = auth((req) => {
  const isLoggedIn = !!req.auth;
  const isDev = req.auth?.user?.role === 'dev';
  // dev(플랫폼 운영자)는 admin의 상위 권한 — 기업 admin 경로에도 들어갈 수 있다.
  const isAdmin = req.auth?.user?.role === 'admin' || isDev;
  const { pathname } = req.nextUrl;

  // 세션이 없으면 로그인 폼이 아니라 소개 페이지로 보낸다 —
  // 로그인은 그 페이지의 CTA에서 시작한다.
  if (!isLoggedIn && !isPublicPath(pathname)) {
    return NextResponse.redirect(new URL('/', req.nextUrl.origin));
  }

  if (isLoggedIn && pathname === '/login') {
    const home = isDev ? '/dev/companies' : isAdmin ? '/admin/users' : '/dashboard';
    return NextResponse.redirect(new URL(home, req.nextUrl.origin));
  }

  // 관리자 전용 경로 — admin이 아니면 접근 차단
  if (isLoggedIn && !isAdmin && pathname.startsWith('/admin')) {
    return NextResponse.redirect(new URL('/dashboard', req.nextUrl.origin));
  }

  // dev 전용 경로 — dev가 아니면 접근 차단
  if (isLoggedIn && !isDev && pathname.startsWith('/dev')) {
    return NextResponse.redirect(new URL('/dashboard', req.nextUrl.origin));
  }
});

// 확장자 없는 메타데이터 이미지 라우트(app/opengraph-image.tsx · app/apple-icon.tsx)도 뺀다.
// 이 둘이 걸리면 로그인 안 한 크롤러(카카오 · 페이스북 · X)가 이미지 대신 '/' 로
// 리다이렉트를 받아 링크 미리보기 썸네일이 비어 버린다.
export const config = {
  matcher: [
    '/((?!api|_next/static|_next/image|opengraph-image|twitter-image|apple-icon|.*\\.(?:png|svg|jpg|jpeg|gif|webp|ico)$).*)',
  ],
};
