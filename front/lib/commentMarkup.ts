/**
 * AI 코멘트의 마크다운을 화면에 그릴 블록으로 나눈다.
 *
 * 코멘트 프롬프트가 마크다운이라 모델도 `## 제목`, `- 목록`, `1. 목록`, `**굵게**` 로 답한다.
 * 그대로 보이면 "##", "**" 가 화면에 남는다. 저장된 코멘트에서 쓰인 문법이 이 넷뿐이라 그것만
 * 다룬다 — 나머지는 글자 그대로.
 *
 * HTML 을 만들지 않는다: 블록을 React 가 그리며 글자를 이스케이프한다.
 *
 * 백엔드 app/services/comment_markup.py(메일)와 **같은 규칙**이다 — 바꾸면 같이. 두 언어의
 * 정규식은 유니코드 처리가 달라(\d·\s·. ·trim 의 범위) 공백은 [ \t], 숫자는 [0-9] 로만 쓰고,
 * 정규식은 되돌아가기가 없는 모양으로만 쓴다(긴 공백 줄에 화면이 멈추지 않게).
 */

export interface Span {
  text: string;
  bold: boolean;
}

export type CommentBlock =
  | { kind: 'heading'; lines: Span[][] }
  | { kind: 'paragraph'; lines: Span[][] }
  | { kind: 'bullets'; lines: Span[][] }
  | { kind: 'numbers'; lines: Span[][]; start: number };

const HEADING = /^#{1,6}[ \t]/;
const BULLET = /^[ \t]*[-*•][ \t]+/;
const ORDERED = /^[ \t]*([0-9]{1,3})[.)][ \t]+/;
const RULE = /^(?:[ \t]*(?:-[ \t]*){3,}|[ \t]*(?:\*[ \t]*){3,}|[ \t]*(?:_[ \t]*){3,})$/;
// ***굵게*** 도 굵게 — 안쪽 글자는 * 로 시작하거나 끝나지 않는다
const BOLD = /\*\*\*?([^*](?:[^\n]*?[^*])?)\*?\*\*/g;

const isWs = (c: string) => c === ' ' || c === '\t';
// 끝 공백·# 자르기는 정규식(/[ \t]+$/)으로 하면 V8 이 긴 공백 줄의 모든 위치에서 다시 시도해
// 제곱 시간이 걸린다(공백 5만 칸 2초) — 뒤에서부터 센다
function trimEndWhile(s: string, keep: (c: string) => boolean): string {
  let end = s.length;
  while (end > 0 && keep(s[end - 1])) end--;
  return s.slice(0, end);
}
const stripEnd = (s: string) => trimEndWhile(s, isWs);
function strip(s: string): string {
  let start = 0;
  while (start < s.length && isWs(s[start])) start++;
  return stripEnd(s.slice(start));
}

/** **굵게** 만 나눈다. 짝이 없는 ** 는 글자 그대로. */
export function spans(text: string): Span[] {
  const out: Span[] = [];
  let pos = 0;
  for (const m of text.matchAll(BOLD)) {
    const at = m.index ?? 0;
    if (at > pos) out.push({ text: text.slice(pos, at), bold: false });
    out.push({ text: m[1], bold: true });
    pos = at + m[0].length;
  }
  if (pos < text.length) out.push({ text: text.slice(pos), bold: false });
  return out;
}

/** '## 제목 ##' 의 '제목' — 끝의 #은 앞에 공백이 있을 때만 닫는 표시로 본다('C#' 은 그대로). */
function headingText(rest: string): string {
  let text = strip(rest);
  const bare = trimEndWhile(text, (c) => c === '#');
  if (bare !== text && (!bare || isWs(bare[bare.length - 1]))) text = stripEnd(bare);
  return text;
}

/** 목록 표시. 내용이 숫자로 시작하면 목록이 아니라 글로 본다 — 날짜('11. 1.~11. 30.')·분기('3. 4분기')·
 * 음수('- 22.25% 감소')로 시작하는 문장을 목록으로 읽으면 번호나 부호가 사라져 뜻이 바뀐다. */
function item(pattern: RegExp, line: string): RegExpMatchArray | null {
  const m = line.match(pattern);
  if (!m) return null;
  const end = m[0].length;
  if (end === line.length || '0123456789'.includes(line[end])) return null;
  return m;
}

export function commentBlocks(text: string | null | undefined): CommentBlock[] {
  // 만드는 동안은 줄을 글자로 들고 있다가 끝에서 spans 로 — 목록 항목이 줄바꿈으로 이어질 때
  // 두 줄에 걸친 **굵게** 도 짝을 찾게
  type Raw = { kind: CommentBlock['kind']; lines: string[]; start: number };
  const raws: Raw[] = [];
  let current: Raw | null = null;
  for (const raw of (text ?? '').replace(/\r\n?/g, '\n').split('\n')) {
    const line = stripEnd(raw);
    if (!line || RULE.test(line)) {
      current = null;
      continue;
    }
    let m: RegExpMatchArray | null;
    if (HEADING.test(line)) {
      raws.push({ kind: 'heading', lines: [headingText(line.slice(line.search(/[^#]/)))], start: 1 });
      current = null;
    } else if ((m = item(BULLET, line))) {
      if (current?.kind !== 'bullets') {
        current = { kind: 'bullets', lines: [], start: 1 };
        raws.push(current);
      }
      current.lines.push(line.slice(m[0].length));
    } else if ((m = item(ORDERED, line))) {
      if (current?.kind !== 'numbers') {
        current = { kind: 'numbers', lines: [], start: Number(m[1]) };
        raws.push(current);
      }
      current.lines.push(line.slice(m[0].length));
    } else if (current?.kind === 'paragraph') {
      current.lines.push(strip(line));
    } else if (current && isWs(line[0])) {
      // 들여 쓴 줄만 목록 항목의 이어지는 줄 — 들여쓰지 않은 줄은 목록 뒤 새 문단
      current.lines[current.lines.length - 1] += ' ' + strip(line);
    } else {
      current = { kind: 'paragraph', lines: [strip(line)], start: 1 };
      raws.push(current);
    }
  }
  return raws.map((r) => {
    const lines = r.lines.map(spans);
    return r.kind === 'numbers' ? { kind: r.kind, lines, start: r.start } : { kind: r.kind, lines };
  });
}

/** 접힌 상태의 미리보기 — 기호를 뺀 글자만 한 줄로. */
export function commentPlainText(text: string | null | undefined): string {
  return commentBlocks(text)
    .flatMap((b) => b.lines.map((l) => l.map((s) => s.text).join('')))
    .join(' ');
}
