import type { CompareResult } from '@/types/keywordCompare';

/**
 * 키워드 성과 비교 결과를 **이 탭이 열려 있는 동안** 보관한다.
 *
 * 비교 결과는 서버에 저장되지 않는다. 예전에는 새로고침하거나 다른 메뉴에 다녀오면
 * 결과가 사라져 큰 엑셀을 다시 올려야 했다.
 *
 * sessionStorage 를 쓰는 이유: 광고 성과 데이터라 탭을 닫으면 지워지는 편이 맞다.
 * 다만 sessionStorage 는 **로그인이 아니라 탭**의 수명을 따른다 — 로그아웃 후 같은
 * 탭에서 다른 계정(다른 기업)이 들어와도 남아 있다. 그래서 두 겹으로 막는다.
 *   1. 저장할 때 소유자(사용자 id)를 함께 적고, 화면은 지금 로그인한 사용자와 같을
 *      때만 꺼낸다(FileCompareClient). 다르면 지운다.
 *   2. 직접 로그아웃할 때 지운다(SidebarProfile).
 * 자동 로그아웃(토큰 만료 등) 경로는 여러 곳이라 1번이 최종 방어선이다.
 *
 * 용량(브라우저마다 약 5MB)을 넘는 큰 결과는 저장을 포기하고 `persisted: false` 로
 * 메모리에만 둔다 — 화면이 "새로고침하면 사라진다"고 알린다.
 */

const KEY = 'keywordCompare:last:v2';
/** 소유자 개념이 없던 예전 키 — 남아 있으면 지운다 */
const LEGACY_KEYS = ['keywordCompare:last:v1'];

export interface StoredCompare {
  /** 저장한 사용자 id — 다른 계정에는 보여 주지 않는다 */
  owner: string;
  fileName: string;
  /** 분석을 마친 시각 (epoch ms) */
  savedAt: number;
  /**
   * 탭 저장소에 실제로 들어갔는지. false 면 메모리에만 있다(새로고침하면 사라진다).
   * 화면 상태가 아니라 여기 두는 이유: 다른 메뉴에 다녀와 화면이 새로 그려져도
   * 메모리의 결과는 남는데, 화면 상태에 두면 "새로고침해도 유지"로 잘못 바뀐다.
   */
  persisted: boolean;
  result: CompareResult;
}

/* useSyncExternalStore 의 getSnapshot 은 호출마다 같은 참조를 돌려줘야 한다
   (매번 JSON.parse 하면 무한 렌더). 한 번 읽은 값을 모듈에 들고 있는다. */
let cache: StoredCompare | null | undefined;
const listeners = new Set<() => void>();

function removeKeys() {
  try {
    sessionStorage.removeItem(KEY);
    LEGACY_KEYS.forEach((k) => sessionStorage.removeItem(k));
  } catch {
    // 접근 불가 환경 — 지울 것도 없다
  }
}

function read(): StoredCompare | null {
  if (typeof window === 'undefined') return null;
  try {
    LEGACY_KEYS.forEach((k) => sessionStorage.removeItem(k));
    const raw = sessionStorage.getItem(KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as StoredCompare;
    // 손상되었거나 모양이 다르면 되살리지 않는다 — 빈 결과 화면이 뜨는 것보다 낫다
    if (
      !parsed?.result?.sheets?.length ||
      typeof parsed.fileName !== 'string' ||
      typeof parsed.owner !== 'string'
    ) {
      sessionStorage.removeItem(KEY);
      return null;
    }
    return { ...parsed, persisted: true };
  } catch {
    return null;
  }
}

function emit() {
  listeners.forEach((l) => l());
}

/** 저장된 결과 (소유자 확인 전). 같은 참조를 유지한다 */
export function peekCompare(): StoredCompare | null {
  if (cache === undefined) cache = read();
  return cache;
}

export function subscribeCompare(listener: () => void): () => void {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

/** 결과를 보관한다. 탭 저장소에 넣지 못하면(용량 초과 등) 메모리에만 두고 persisted=false */
export function saveCompare(owner: string, fileName: string, result: CompareResult): void {
  const entry: StoredCompare = { owner, fileName, savedAt: Date.now(), persisted: false, result };
  try {
    sessionStorage.setItem(KEY, JSON.stringify(entry));
    entry.persisted = true;
  } catch {
    // 지난 결과가 남아 있으면 새로고침 때 **엉뚱한 파일**이 되살아난다 — 지운다
    removeKeys();
  }
  cache = entry;
  emit();
}

export function clearCompare(): void {
  cache = null;
  removeKeys();
  emit();
}
