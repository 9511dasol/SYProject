import { ImageResponse } from 'next/og';
import { BrandMark } from '@/lib/brandImage';

/**
 * 아이폰 · 아이패드 홈 화면에 추가했을 때의 아이콘(apple-touch-icon).
 *
 * iOS 가 모서리를 직접 둥글게 깎으므로 여기서는 꽉 찬 정사각형으로 그린다(radius 0).
 * 브라우저 탭 아이콘은 같은 폴더의 icon.svg, 구형 브라우저용은 favicon.ico 다.
 */

export const size = { width: 180, height: 180 };
export const contentType = 'image/png';

export default function AppleIcon() {
  return new ImageResponse(<BrandMark size={180} radius={0} />, { ...size });
}
