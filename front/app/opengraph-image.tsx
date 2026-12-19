import { ImageResponse } from 'next/og';
import { BRAND, BrandMark, loadNotoSansKr } from '@/lib/brandImage';
import { SITE_NAME, SITE_TAGLINE } from '@/config/site';

/**
 * 사이트 공통 링크 미리보기 이미지(og:image · twitter:image).
 *
 * 루트 세그먼트에 두었으므로 openGraph.images 를 직접 정하지 않은 모든 페이지가 이 이미지를
 * 쓴다. 지금 직접 정하는 페이지는 광고 소재와 맞춘 `/automation` 하나다.
 *
 * 요청 시점 API 를 쓰지 않으므로 빌드 때 한 번 그려 정적 파일처럼 서빙된다.
 * 문구는 `/` 랜딩 히어로와 맞췄다 — 히어로 문구를 바꾸면 여기도 같이 바꾼다.
 */

export const alt = `${SITE_NAME} — ${SITE_TAGLINE}`;
export const size = { width: 1200, height: 630 };
export const contentType = 'image/png';

const HEADLINE_TOP = '광고 데이터를 정리하는 시간을,';
const HEADLINE_ACCENT = '성과를 올리는 시간';
const HEADLINE_TAIL = '으로.';
const SUBTITLE = '리포트 집계부터 AI 분석 코멘트, 메일 발송까지 한 화면에서';
const FEATURES = ['SA 광고 대시보드', 'AI 리포트 코멘트', '리포트 메일', '순위 모니터링', 'AI 이미지 정제'];
const LOGO_SUB = 'Analytics Platform';

export default async function OpengraphImage() {
  // 서브셋으로 받을 글자 — 이미지에 들어가는 문구를 하나도 빠뜨리면 그 글자만 네모로 나온다.
  const text = [SITE_NAME, LOGO_SUB, HEADLINE_TOP, HEADLINE_ACCENT, HEADLINE_TAIL, SUBTITLE, ...FEATURES].join('');
  const [bold, medium] = await Promise.all([loadNotoSansKr(text, 900), loadNotoSansKr(text, 500)]);

  return new ImageResponse(
    (
      <div
        style={{
          width: '100%',
          height: '100%',
          display: 'flex',
          flexDirection: 'column',
          justifyContent: 'space-between',
          padding: '64px 72px',
          backgroundColor: BRAND.bg,
          backgroundImage:
            'radial-gradient(circle at 100% 0%, rgba(37,99,235,0.18) 0%, rgba(37,99,235,0) 55%),' +
            'radial-gradient(circle at 0% 100%, rgba(79,70,229,0.10) 0%, rgba(79,70,229,0) 45%)',
          fontFamily: 'Noto Sans KR',
          color: BRAND.fg,
        }}
      >
        {/* 로고 */}
        <div style={{ display: 'flex', alignItems: 'center', gap: 20 }}>
          <BrandMark size={72} radius={20} />
          <div style={{ display: 'flex', flexDirection: 'column' }}>
            <div style={{ fontSize: 36, fontWeight: 900, lineHeight: 1.1 }}>{SITE_NAME}</div>
            <div style={{ fontSize: 18, fontWeight: 500, color: BRAND.fgMuted, letterSpacing: 1 }}>
              {LOGO_SUB}
            </div>
          </div>
        </div>

        {/* 헤드라인 */}
        <div style={{ display: 'flex', flexDirection: 'column', gap: 24 }}>
          <div
            style={{
              display: 'flex',
              flexDirection: 'column',
              fontSize: 68,
              fontWeight: 900,
              lineHeight: 1.22,
              letterSpacing: -1.5,
            }}
          >
            <div>{HEADLINE_TOP}</div>
            <div style={{ display: 'flex' }}>
              <span style={{ color: BRAND.primary }}>{HEADLINE_ACCENT}</span>
              <span>{HEADLINE_TAIL}</span>
            </div>
          </div>
          <div style={{ fontSize: 30, fontWeight: 500, color: BRAND.fgMuted }}>{SUBTITLE}</div>
        </div>

        {/* 기능 칩 */}
        <div style={{ display: 'flex', gap: 12 }}>
          {FEATURES.map((feature) => (
            <div
              key={feature}
              style={{
                display: 'flex',
                padding: '10px 20px',
                borderRadius: 999,
                fontSize: 22,
                fontWeight: 500,
                color: BRAND.primary,
                backgroundColor: BRAND.primarySoft,
                border: '1.5px solid rgba(37,99,235,0.25)',
              }}
            >
              {feature}
            </div>
          ))}
        </div>
      </div>
    ),
    {
      ...size,
      fonts: [
        { name: 'Noto Sans KR', data: bold, weight: 900, style: 'normal' },
        { name: 'Noto Sans KR', data: medium, weight: 500, style: 'normal' },
      ],
    },
  );
}
