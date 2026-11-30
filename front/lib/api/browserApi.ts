import axios from 'axios';
import { signOut } from 'next-auth/react';

import { prepareUploadForm } from './chunkedUpload';

/**
 * 브라우저에서 BFF Route Handler(/api/**)를 호출할 때 쓰는 공용 axios 인스턴스.
 * accessToken은 서버(auth.ts의 jwt 콜백)에서 자동 갱신되지만, 계정 비활성화 등
 * 갱신으로 해결되지 않는 사유로 401이 오면 세션을 정리하고 소개 페이지('/')로 보낸다.
 */
export const browserApi = axios.create();

// 큰 파일은 조각으로 먼저 올리고 참조로 바꾼다(Vercel 요청 본문 4.5MB 한도).
// 마케팅 리포트 엑셀(86~90MB)·키워드 비교 업로드가 이 인스턴스를 쓴다.
browserApi.interceptors.request.use(async (config) => {
  if (config.data instanceof FormData) {
    config.data = await prepareUploadForm(config.data, config.signal as AbortSignal | undefined);
  }
  return config;
});

browserApi.interceptors.response.use(
  (response) => response,
  (error) => {
    if (axios.isAxiosError(error) && error.response?.status === 401) {
      signOut({ callbackUrl: '/' });
    }
    return Promise.reject(error);
  },
);
