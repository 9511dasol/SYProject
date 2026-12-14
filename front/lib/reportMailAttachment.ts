import type { KeywordMailSection } from '@/types/keywordCompare';

/**
 * '키워드 성과 비교' → '코멘트 & 리포트 메일'로 넘기는 요약 한 건.
 *
 * 두 화면은 따로 떨어진 페이지라 상태를 넘길 길이 없다. 요약은 작으므로(상위 키워드
 * 10개 + 합계) 탭 저장소(sessionStorage)에 두고, 메일 화면이 꺼내 미리보기·발송에
 * 함께 보낸다. 메일 화면에서 빼거나, 그 요약으로 발송을 마치면 지운다.
 *
 * 비교 결과 보관(keywordCompareStorage)과 같은 이유로 **저장한 사용자**를 함께 적고
 * 같은 사용자에게만 꺼내 준다 — 탭 저장소는 로그아웃해도 남는다.
 */

const KEY = 'reportMail:keywordSection:v1';

export interface MailAttachment {
  owner: string;
  attachedAt: number;
  section: KeywordMailSection;
}

let cache: MailAttachment | null | undefined;
const listeners = new Set<() => void>();

function read(): MailAttachment | null {
  if (typeof window === 'undefined') return null;
  try {
    const raw = sessionStorage.getItem(KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as MailAttachment;
    if (typeof parsed?.owner !== 'string' || typeof parsed?.section?.source_file !== 'string') {
      sessionStorage.removeItem(KEY);
      return null;
    }
    return parsed;
  } catch {
    return null;
  }
}

function emit() {
  listeners.forEach((l) => l());
}

export function peekAttachment(): MailAttachment | null {
  if (cache === undefined) cache = read();
  return cache;
}

export function subscribeAttachment(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** 붙인다. 탭 저장소에 못 넣어도(사생활 보호 모드 등) 이 탭의 메모리에는 남는다 */
export function attachToMail(owner: string, section: KeywordMailSection): void {
  const entry: MailAttachment = { owner, attachedAt: Date.now(), section };
  try {
    sessionStorage.setItem(KEY, JSON.stringify(entry));
  } catch {
    // 메모리 캐시만으로도 같은 탭의 화면 이동(클라이언트 라우팅)에는 충분하다
  }
  cache = entry;
  emit();
}

export function clearAttachment(): void {
  cache = null;
  try {
    sessionStorage.removeItem(KEY);
  } catch {
    // 무시
  }
  emit();
}
