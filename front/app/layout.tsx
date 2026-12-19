import type { Metadata } from 'next';
import { Geist, Geist_Mono } from 'next/font/google';
import './globals.css';
import 'boxicons/css/boxicons.min.css';
import AppShell from '@/components/layout/AppShell';
import AuthProvider from '@/components/providers/AuthProvider';
import FeatureFlagProvider from '@/components/providers/FeatureFlagProvider';
import QueryProvider from '@/components/providers/QueryProvider';
import ThemeProvider from '@/components/providers/ThemeProvider';
import ToastProvider from '@/components/providers/ToastProvider';
import { SHARED_OPEN_GRAPH, SITE_DESCRIPTION, SITE_NAME, SITE_URL } from '@/config/site';

const geistSans = Geist({
  variable: '--font-geist-sans',
  subsets: ['latin'],
});

const geistMono = Geist_Mono({
  variable: '--font-geist-mono',
  subsets: ['latin'],
});

export const metadata: Metadata = {
  // 상대 경로 og:image 를 절대 주소로 바꿀 뿌리. 결정 순서는 config/site.ts 참고.
  metadataBase: SITE_URL,
  applicationName: SITE_NAME,
  title: {
    default: `${SITE_NAME} 분석기`,
    template: `%s | ${SITE_NAME}`,
  },
  description: SITE_DESCRIPTION,
  // og:title · og:description 은 적지 않는다 — 비워 두면 Next 가 각 페이지의
  // title · description 으로 채운다. 이미지는 같은 폴더의 opengraph-image.tsx 가 넣는다.
  openGraph: { ...SHARED_OPEN_GRAPH },
  twitter: { card: 'summary_large_image' },
  // 로그인해야 쓰는 화면이 대부분이라 검색 노출은 기본으로 막고,
  // 공개 페이지(`/`, `/automation`)만 자기 metadata 에서 다시 연다.
  robots: { index: false, follow: false },
};

export default function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  return (
    <html
      lang="ko"
      suppressHydrationWarning
      data-scroll-behavior="smooth"
      className={`${geistSans.variable} ${geistMono.variable} h-full antialiased`}
    >
      <body className="min-h-full">
        <ThemeProvider>
          <AuthProvider>
            <QueryProvider>
              <FeatureFlagProvider>
                {/* 토스트 컨테이너는 페이지 트리 밖에 있어야 화면을 옮겨도 안 사라진다 */}
                <ToastProvider>
                  <AppShell>{children}</AppShell>
                </ToastProvider>
              </FeatureFlagProvider>
            </QueryProvider>
          </AuthProvider>
        </ThemeProvider>
      </body>
    </html>
  );
}
