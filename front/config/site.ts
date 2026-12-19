/**
 * 사이트 공통 정체성 — 이름 · 소개 문구 · 절대 주소.
 *
 * 링크 미리보기(Open Graph · Twitter 카드)와 앱 아이콘이 이 값을 같이 쓴다.
 * 루트 `app/layout.tsx` 가 기본값을 깔고, 각 페이지는 `title` · `description` 만
 * 덮어쓰면 미리보기 제목·설명도 따라 바뀐다(Next 가 openGraph 에 자동으로 채운다).
 */

export const SITE_NAME = '마케팅 AI';

/** 링크 미리보기 카드 · OG 이미지에 쓰는 한 줄 소개. */
export const SITE_TAGLINE = '광고 데이터부터 리포트 발송까지';

export const SITE_DESCRIPTION = '매체·전환 데이터 분석, 이미지 정제, 헤딩 문구 추천까지 한곳에서';

/**
 * 절대 주소의 뿌리(`metadataBase`).
 *
 * 1. `NEXT_PUBLIC_SITE_URL` — 커스텀 도메인을 붙이면 여기에 넣는다.
 * 2. `VERCEL_PROJECT_PRODUCTION_URL` — Vercel 이 빌드 때 넣어 주는 운영 도메인
 *    (예: `sy-project-tau.vercel.app`). 프로토콜 없이 들어온다.
 * 3. 둘 다 없으면 로컬 개발 서버.
 *
 * 예전에는 1번이 비면 곧바로 localhost 로 떨어져, 운영 `/automation` 의 og:image 가
 * `http://localhost:3000/...` 로 나가 미리보기 썸네일이 안 떴다.
 */
function resolveSiteUrl(): URL {
  const explicit = process.env.NEXT_PUBLIC_SITE_URL?.trim();
  if (explicit) return new URL(explicit);

  const vercelProduction = process.env.VERCEL_PROJECT_PRODUCTION_URL?.trim();
  if (vercelProduction) return new URL(`https://${vercelProduction}`);

  return new URL(`http://localhost:${process.env.PORT ?? 3000}`);
}

export const SITE_URL = resolveSiteUrl();

/**
 * 모든 페이지가 공유하는 openGraph 기본값.
 *
 * Next 의 메타데이터는 얕게 병합된다 — 페이지가 `openGraph` 를 하나라도 직접 쓰면
 * 레이아웃의 `openGraph` 가 통째로 사라진다. 그래서 직접 쓰는 페이지는 이 값을
 * 펼쳐(`...SHARED_OPEN_GRAPH`) 사이트 이름·언어가 빠지지 않게 한다.
 */
export const SHARED_OPEN_GRAPH = {
  type: 'website',
  locale: 'ko_KR',
  siteName: SITE_NAME,
} as const;
