import type { CompareRow, CompareSheet, KeywordMailSection } from '@/types/keywordCompare';

/**
 * 키워드 단위 합산 — '증감 상위 키워드' 그래프와 리포트 메일 요약이 함께 쓴다.
 *
 * 같은 키워드가 기기·캠페인·전환유형별로 여러 행이면 하나로 합친다. "PC 에서 -5,
 * 모바일에서 -4" 를 따로 세우면 정작 그 키워드가 -9 라는 게 안 보인다. 두 곳이 같은
 * 규칙을 써야 화면에서 본 상위 키워드와 메일에 실린 상위 키워드가 같다.
 */

export interface KeywordDelta {
  keyword: string;
  curr_conv: number;
  prev_conv: number;
  diff_conv: number;
  curr_amount: number;
  prev_amount: number;
  diff_amount: number;
  /** 합쳐진 원본 행 수 */
  rows: number;
}

export function aggregateByKeyword(rows: CompareRow[]): KeywordDelta[] {
  const map = new Map<string, KeywordDelta>();
  for (const r of rows) {
    // 서버는 키워드 칸이 빈 행도 캠페인유형만 있으면 남긴다. 합치면 이름 없는 항목이
    // 되고, 그래프에서 누르면 빈 키워드로 걸러 오히려 필터가 풀린다 — 여기서 뺀다
    // (표에는 그대로 남는다).
    if (!r.keyword.trim()) continue;
    const hit = map.get(r.keyword);
    if (hit) {
      hit.curr_conv += r.curr_conv;
      hit.prev_conv += r.prev_conv;
      hit.diff_conv += r.curr_conv - r.prev_conv;
      hit.curr_amount += r.curr_amount;
      hit.prev_amount += r.prev_amount;
      hit.diff_amount += r.curr_amount - r.prev_amount;
      hit.rows += 1;
    } else {
      map.set(r.keyword, {
        keyword: r.keyword,
        curr_conv: r.curr_conv,
        prev_conv: r.prev_conv,
        diff_conv: r.curr_conv - r.prev_conv,
        curr_amount: r.curr_amount,
        prev_amount: r.prev_amount,
        diff_amount: r.curr_amount - r.prev_amount,
        rows: 1,
      });
    }
  }
  return [...map.values()];
}

/**
 * 증가 상위 n개(큰 순)와 감소 상위 n개(덜 빠진 순 → 가장 크게 빠진 것이 맨 끝).
 * 그래프가 이 순서 그대로 위에서 아래로 그린다.
 */
export function topMovers(
  items: KeywordDelta[],
  metric: 'diff_conv' | 'diff_amount',
  perSide: number,
): { gains: KeywordDelta[]; losses: KeywordDelta[] } {
  const gains = items.filter((d) => d[metric] > 0).sort((a, b) => b[metric] - a[metric]).slice(0, perSide);
  const losses = items.filter((d) => d[metric] < 0).sort((a, b) => b[metric] - a[metric]).slice(-perSide);
  return { gains, losses };
}

/** 서버 스키마의 글자 상한(200자) — 넘으면 요청 전체가 거절되므로 미리 자른다 */
const MAX_TEXT = 200;
const clip = (s: string) => (s.length > MAX_TEXT ? `${s.slice(0, MAX_TEXT - 1)}…` : s);

/** 메일에 실을 상위 키워드 수(증가·감소 각각) — 서버 상한(10)보다 작게, 화면 그래프와 같게 */
export const MAIL_PER_SIDE = 5;

/**
 * 리포트 메일에 실을 요약. 지금 보고 있는 **시트 전체** 기준이다 — 표의 검색·필터는
 * 화면을 좁혀 보는 도구일 뿐, 메일을 받는 사람에게는 전체 그림이 필요하다.
 */
export function buildMailSection(sheet: CompareSheet, sourceFile: string): KeywordMailSection {
  const { gains, losses } = topMovers(aggregateByKeyword(sheet.rows), 'diff_conv', MAIL_PER_SIDE);
  const toRow = (d: KeywordDelta) => ({
    keyword: clip(d.keyword),
    curr_conv: d.curr_conv,
    prev_conv: d.prev_conv,
    diff_conv: d.diff_conv,
    diff_amount: d.diff_amount,
  });
  const s = sheet.summary;
  return {
    source_file: clip(sourceFile),
    sheet_name: clip(sheet.name),
    period: clip(sheet.period),
    total_curr_conv: s.total_curr_conv,
    total_prev_conv: s.total_prev_conv,
    total_curr_amount: s.total_curr_amount,
    total_prev_amount: s.total_prev_amount,
    count_up: s.count_up,
    count_down: s.count_down,
    count_new: s.count_new,
    count_gone: s.count_gone,
    top_gains: gains.map(toRow),
    top_losses: losses.map(toRow),
  };
}
