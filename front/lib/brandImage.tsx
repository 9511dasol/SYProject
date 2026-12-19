/**
 * `next/og` 의 ImageResponse 로 그리는 이미지(링크 미리보기 · 애플 아이콘)가 같이 쓰는 조각.
 *
 * ImageResponse 는 브라우저가 아니라 Satori 가 그린다 — Tailwind 클래스와 CSS 변수가
 * 안 먹으므로 색은 globals.css 의 토큰 값을 그대로 옮겨 적는다.
 */

/** globals.css 의 라이트 테마 토큰과 같은 값. */
export const BRAND = {
  bg: '#f8fafc', // --bg (slate-50)
  fg: '#0f172a', // --fg (slate-900)
  fgMuted: '#475569', // --fg-muted (slate-600)
  primary: '#2563eb', // --primary (blue-600)
  primarySoft: '#eff6ff', // --primary-soft (blue-50)
  indigo: '#4f46e5', // 로고 그라데이션 끝 (indigo-600)
  gradient: 'linear-gradient(135deg, #2563eb 0%, #4f46e5 100%)',
} as const;

/**
 * 랜딩 헤더 로고(`LandingHeader` 의 파란 사각형 + bx-line-chart)를 Satori 용으로 옮긴 것.
 * 아이콘 패스는 boxicons(MIT) `bx-line-chart.svg` 그대로다.
 */
export function BrandMark({ size, radius }: { size: number; radius: number }) {
  const glyph = Math.round(size * 0.56);
  return (
    <div
      style={{
        width: size,
        height: size,
        borderRadius: radius,
        backgroundImage: BRAND.gradient,
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
      }}
    >
      <svg width={glyph} height={glyph} viewBox="0 0 24 24" fill="#ffffff">
        <path d="M3 3v17a1 1 0 0 0 1 1h17v-2H5V3H3z" />
        <path d="M15.293 14.707a.999.999 0 0 0 1.414 0l5-5-1.414-1.414L16 12.586l-2.293-2.293a.999.999 0 0 0-1.414 0l-5 5 1.414 1.414L13 12.414l2.293 2.293z" />
      </svg>
    </div>
  );
}

/**
 * Noto Sans KR 를 이미지에 들어갈 글자만 잘라 받아 온다.
 *
 * Satori 기본 폰트에는 한글이 없어 그대로 두면 네모(□)로 나온다. 한글 폰트 파일 전체
 * (수 MB)를 저장소에 넣는 대신 Google Fonts 의 `text=` 서브셋으로 필요한 글자만 받는다.
 * 이미지는 빌드 때 한 번 만들어 캐시하므로 요청마다 받지 않는다. `next/font/google`
 * 도 빌드 때 같은 곳에서 폰트를 받으므로 빌드 환경에 새 의존이 생기지는 않는다.
 *
 * 받지 못하면 조용히 네모 글자 이미지를 배포하는 대신 빌드를 실패시킨다.
 */
export async function loadNotoSansKr(text: string, weight: 400 | 500 | 700 | 800 | 900) {
  const cssUrl =
    `https://fonts.googleapis.com/css2?family=Noto+Sans+KR:wght@${weight}` +
    `&text=${encodeURIComponent(text)}`;
  const css = await (await fetch(cssUrl)).text();
  // User-Agent 없이 요청하면 Satori 가 읽을 수 있는 truetype 주소를 준다(woff2 는 못 읽는다).
  const src = css.match(/src: url\((.+?)\) format\('(?:opentype|truetype)'\)/)?.[1];
  if (!src) throw new Error(`Noto Sans KR ${weight} 서브셋 주소를 찾지 못했습니다.`);

  const res = await fetch(src);
  if (!res.ok) throw new Error(`Noto Sans KR ${weight} 다운로드 실패: HTTP ${res.status}`);
  return res.arrayBuffer();
}
