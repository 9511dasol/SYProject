/**
 * 화면의 표를 CSV 로 내보낼 때 쓰는 직렬화.
 *
 * 받는 쪽은 거의 항상 Excel 이다. 그래서 세 가지를 지킨다.
 * 1. 맨 앞에 BOM — 없으면 Excel 이 UTF-8 을 못 알아봐 한글이 깨진다.
 * 2. 줄바꿈은 CRLF, 쉼표·따옴표·줄바꿈이 든 값은 따옴표로 감싸고 안의 따옴표는 두 번.
 * 3. **글자** 값이 `= + - @` 나 탭·CR 로 시작하면 앞에 `'` 를 붙인다. 키워드는 광고
 *    계정에서 온 남의 문자열이라 `=HYPERLINK(...)` 같은 값이 수식으로 실행될 수 있다
 *    (CSV injection). 숫자 값은 음수의 `-` 를 지키려고 손대지 않는다.
 */

export type CsvCell = string | number | null | undefined;

const FORMULA_START = /^[=+\-@\t\r]/;

function escapeCell(value: CsvCell): string {
  if (value == null) return '';
  if (typeof value === 'number') {
    return Number.isFinite(value) ? String(value) : '';
  }
  const text = FORMULA_START.test(value) ? `'${value}` : value;
  return /[",\r\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

/** 머리글 + 행들을 Excel 이 바로 여는 CSV 문자열로 */
export function toCsv(header: string[], rows: CsvCell[][]): string {
  const lines = [header, ...rows].map((row) => row.map(escapeCell).join(','));
  return `﻿${lines.join('\r\n')}\r\n`;
}

/** 파일명에 쓸 수 없는 문자를 바꾼다 (Windows 기준이 가장 엄격하다) */
export function safeFilename(name: string): string {
  return name.replace(/[\\/:*?"<>|\r\n\t]+/g, '_').trim() || 'export';
}
