'use client';

import { useState } from 'react';
import { formatDateTime } from '@/lib/format';
import { commentBlocks, commentPlainText, type Span } from '@/lib/commentMarkup';

/**
 * AI 코멘트 박스.
 *
 * 예전에는 항상 접힌 채로 리포트 맨 아래에 있었다 — 담당자가 "무슨 액션을 취해야
 * 하는지"를 가장 늦게 알게 되는 자리였다. 지금은 위로 올라왔고 기본으로 펼친다.
 */
export default function CommentSection({
  text,
  updatedAt,
  updatedLabel = '업데이트',
  defaultOpen = true,
}: {
  text: string;
  /** ISO 문자열 또는 epoch 밀리초 */
  updatedAt?: string | number | null;
  /**
   * 시각 뒤에 붙는 말. 출처가 다르면 바꾼다 — DB 리포트는 서버가 기록한 갱신 시각이지만,
   * 가져온 엑셀은 파일의 수정 시각이라 "업데이트"라고 하면 거짓이 된다.
   */
  updatedLabel?: string;
  defaultOpen?: boolean;
}) {
  const [open, setOpen] = useState(defaultOpen);
  if (!text) return null;
  const plain = commentPlainText(text);
  const preview = plain.slice(0, 120) + (plain.length > 120 ? '...' : '');
  return (
    <div className="rounded-xl border border-badge-amber-bdr bg-badge-amber-bg">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        className="w-full flex items-center justify-between px-4 py-3 text-sm font-medium text-badge-amber-fg"
      >
        <span className="flex items-center gap-2">
          <i className="bx bx-comment-detail" />
          코멘트
          {updatedAt && (
            <span className="text-xs font-normal opacity-80">
              {formatDateTime(updatedAt)} {updatedLabel}
            </span>
          )}
        </span>
        <i className={`bx ${open ? 'bx-chevron-up' : 'bx-chevron-down'}`} />
      </button>
      <div className="px-4 pb-3 text-xs text-badge-amber-fg leading-relaxed">
        {open ? <CommentBody text={text} /> : preview}
      </div>
    </div>
  );
}

/** 코멘트의 마크다운(## 제목 · - / 1. 목록 · **굵게**)을 그린다 — lib/commentMarkup 참고. */
function CommentBody({ text }: { text: string }) {
  return (
    <div className="space-y-2">
      {commentBlocks(text).map((b, i) => {
        if (b.kind === 'heading') {
          return (
            <p key={i} className="font-semibold text-[13px] pt-1 first:pt-0">
              <Line spans={b.lines[0]} />
            </p>
          );
        }
        if (b.kind === 'bullets' || b.kind === 'numbers') {
          const items = b.lines.map((l, j) => (
            <li key={j}>
              <Line spans={l} />
            </li>
          ));
          return b.kind === 'bullets' ? (
            <ul key={i} className="list-disc pl-4 space-y-1">
              {items}
            </ul>
          ) : (
            <ol key={i} start={b.start} className="list-decimal pl-4 space-y-1">
              {items}
            </ol>
          );
        }
        return (
          <p key={i}>
            {b.lines.map((l, j) => (
              <span key={j}>
                {j > 0 && <br />}
                <Line spans={l} />
              </span>
            ))}
          </p>
        );
      })}
    </div>
  );
}

function Line({ spans }: { spans: Span[] }) {
  return spans.map((s, k) => (s.bold ? <strong key={k}>{s.text}</strong> : <span key={k}>{s.text}</span>));
}
