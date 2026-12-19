import { isAxiosError } from 'axios';
import { browserApi as api } from '@/lib/api/browserApi';
import type { KeywordMailSection } from '@/types/keywordCompare';
import { viewCompanyHeaders } from '@/lib/viewCompany';

// BFF Route Handler(/api/report-mail/*)를 거쳐 FastAPI로 전달된다.
// 예전에는 브라우저가 FastAPI를 직접 호출했는데, 그러면 Authorization 헤더를 실을
// 수단이 없어 백엔드 쪽 엔드포인트를 인증 없이 열어둬야만 동작했다.
// 같은 오리진으로 바꾸면 Route Handler가 세션으로 인증을 대신 처리한다.

function extractError(err: unknown, fallback: string): string {
  if (isAxiosError(err)) {
    return err.response?.data?.detail ?? fallback;
  }
  return fallback;
}

export interface SendReportPayload {
  curr_year: number;
  curr_month: number;
  prev_year: number;
  prev_month: number;
  recipients: string[];
  subject?: string;
  /** '키워드 성과 비교'에서 넘겨받은 요약 — 있으면 메일에 그 구역이 함께 실린다 */
  keyword_section?: KeywordMailSection | null;
}

export interface SendReportResponse {
  status: string;
  message: string;
}

export interface ReportLog {
  id: number;
  curr_year: number;
  curr_month: number;
  prev_year: number;
  prev_month: number;
  recipients: string;
  subject: string;
  status: 'sent' | 'error';
  error_msg: string | null;
  created_at: string;
}

export interface PreviewReportPayload {
  curr_year: number;
  curr_month: number;
  prev_year: number;
  prev_month: number;
  subject?: string;
  /** 발송과 같은 요약을 넘겨야 미리보기가 실제 메일과 같다 */
  keyword_section?: KeywordMailSection | null;
}

export interface PreviewReportResponse {
  subject: string;
  comment: string;
  html: string;
}

/**
 * 발송 전 미리보기 — 실제로 나갈 메일과 같은 제목·AI 코멘트·HTML을 받아온다.
 * 코멘트는 서버 캐시에 저장되어 뒤이은 발송이 재사용하므로 비용이 두 번 들지 않는다.
 */
export async function previewReportMail(payload: PreviewReportPayload): Promise<PreviewReportResponse> {
  try {
    const { data } = await api.post<PreviewReportResponse>('/api/report-mail/preview', payload);
    return data;
  } catch (err) {
    throw new Error(extractError(err, '리포트 미리보기 생성 실패'));
  }
}

export async function sendReportMail(payload: SendReportPayload): Promise<SendReportResponse> {
  try {
    const { data } = await api.post<SendReportResponse>('/api/report-mail/send', payload);
    return data;
  } catch (err) {
    throw new Error(extractError(err, '리포트 발송 실패'));
  }
}

/** viewCompanyId — dev 가 다른 기업의 발송 이력을 읽기 전용으로 볼 때 그 기업 */
export async function getReportLogs(limit = 50, viewCompanyId?: number): Promise<ReportLog[]> {
  try {
    const { data } = await api.get<ReportLog[]>('/api/report-mail/logs', {
      params: { limit },
      headers: viewCompanyHeaders(viewCompanyId),
    });
    return data;
  } catch (err) {
    throw new Error(extractError(err, '발송 이력 조회 실패'));
  }
}
