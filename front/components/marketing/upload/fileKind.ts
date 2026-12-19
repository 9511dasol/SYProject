/** 업로드 파일 종류 판별 — CSV 여러 개, 또는 엑셀 리포트 한 개 */

export type UploadKind = 'csv' | 'xlsx';

export const CSV_EXT = /\.csv$/i;

/**
 * 엑셀 리포트 확장자.
 *
 * .xlsb 는 대행사 주간 리포트(`Weekly Report_*.xlsb`)가 쓰는 바이너리 엑셀 포맷이다.
 * 어느 양식인지는 프론트가 판단하지 않는다 — 백엔드 report_formats 레지스트리가
 * 시트 구성을 보고 월간 템플릿/주간 리포트를 골라 읽으므로, 여기서는 "엑셀 리포트
 * 한 개"라는 것만 가려 주면 된다.
 *
 * 백엔드 app/core/uploads.py 의 REPORT_EXTENSIONS 와 같은 집합을 유지해야 한다.
 */
export const XLSX_EXT = /\.(xlsx|xlsm|xlsb)$/i;

const PERIOD_LABEL = /(\d{2,4})\s*년\s*(\d{1,2})\s*월/;

/**
 * 파일 묶음의 종류. 섞여 있거나 xlsx 가 여러 개면 null —
 * 두 흐름은 서버 엔드포인트도 저장 방식도 달라서 함께 처리할 수 없다.
 */
export function kindOf(files: File[]): UploadKind | null {
  if (files.length === 0) return null;
  if (files.every((f) => CSV_EXT.test(f.name))) return 'csv';
  if (files.length === 1 && XLSX_EXT.test(files[0].name)) return 'xlsx';
  return null;
}

/** 업로드 패널의 파일 선택 상태 — 고른 파일과, 있다면 그 이유를 설명하는 문구 */
export interface Selection {
  files: File[];
  error: string | null;
}

const listNames = (files: File[]) => files.map((f) => f.name).join(', ');

/**
 * CSV 내용 지문(SHA-256) — File 객체마다 한 번 계산해 여기 적어 둔다.
 *
 * 같은 매체 CSV 를 'report.csv'·'report (1).csv' 처럼 이름만 바꿔 두 번 올리면 서버가
 * 매체 수치를 두 번 더해 저장했다(전환은 한 번만 잡혀 ROAS 가 반으로 보였다). 예전에는
 * 이름+크기로만 중복을 걸러서 이름이 바뀐 사본은 통과하고, 이름·크기만 같은 다른 파일은
 * 잘못 빠졌다. 그래서 내용으로 비교한다.
 *
 * 해시는 비동기라 selectFiles(순수 함수) 안에서 계산할 수 없다. 파일을 넣기 전에
 * hashCsvContents 로 먼저 계산해 두고, selectFiles 는 contentKeyOf 로 읽기만 한다.
 * File 은 바뀌지 않으므로 같은 File 에는 늘 같은 값이 나온다 — 업데이터가 두 번 돌아도
 * 결과가 같다.
 */
const contentKeys = new WeakMap<File, string>();

export const contentKeyOf = (file: File): string | undefined => contentKeys.get(file);

/**
 * 고른 파일 중 CSV 의 내용 지문을 계산해 둔다. 실패해도 던지지 않는다 — 지문이 없는
 * 파일은 중복 검사 없이 받고, 같은 내용이면 서버가 400 으로 다시 막는다.
 * (crypto.subtle 은 https·localhost 에서만 있다)
 */
export async function hashCsvContents(files: File[]): Promise<void> {
  const subtle = globalThis.crypto?.subtle;
  if (!subtle) return;
  await Promise.all(
    files
      .filter((f) => CSV_EXT.test(f.name) && !contentKeys.has(f))
      .map(async (f) => {
        try {
          const digest = new Uint8Array(await subtle.digest('SHA-256', await f.arrayBuffer()));
          contentKeys.set(f, Array.from(digest, (b) => b.toString(16).padStart(2, '0')).join(''));
        } catch {
          // 읽지 못한 파일(그새 지워졌거나 권한이 없음)은 지문 없이 둔다
        }
      }),
  );
}

/**
 * 이어 붙인 CSV 목록에서 내용이 같은 파일을 뒤쪽 것부터 뺀다. 뺀 파일마다 무엇과 같았는지
 * 안내 문구를 만든다. 지문이 없는 파일은 비교하지 않고 남긴다.
 */
function dropSameContent(
  current: File[],
  incoming: File[],
  keyOf: (file: File) => string | undefined,
): { files: File[]; notes: string[] } {
  const firstByKey = new Map<string, File>();
  const files: File[] = [];
  const notes: string[] = [];
  for (const f of [...current, ...incoming]) {
    const key = keyOf(f);
    const original = key === undefined ? undefined : firstByKey.get(key);
    if (original) {
      const already = current.includes(original);
      // 같은 파일을 또 고른 경우가 가장 흔하다 — 이름이 같으면 이름을 두 번 적지 않는다
      notes.push(
        f.name === original.name
          ? `${f.name} 은(는) ${already ? '이미 고른' : '함께 두 번 고른'} 파일이라 뺐습니다.`
          : `${f.name} 은(는) ${already ? '이미 고른' : '함께 고른'} ${original.name} 와 내용이 같아 뺐습니다.`,
      );
      continue;
    }
    if (key !== undefined) firstByKey.set(key, f);
    files.push(f);
  }
  return { files, notes };
}

/**
 * 새로 고른 파일을 지금 선택에 합쳐 다음 선택을 만든다. 규칙을 어기면 선택은 그대로 두고
 * error 만 채운다.
 *
 * 파일이 들어오는 길이 셋(드롭존 · "CSV 파일 추가" · 홈 카드에 떨구기)인데 예전에는
 * 홈 카드 경로만 검사를 건너뛰고 상태로 바로 들어갔다. 그래서 .pdf 나 xlsx 두 개를
 * 카드에 떨구면 kindOf() 가 null 이 되어 CSV·Excel 흐름 둘 다 렌더되지 않고, 안내
 * 문구조차 없는 빈 화면에 갇혔다. 셋 다 이 함수를 거치게 해서 그 구멍을 막는다.
 *
 * 순수 함수라 setState 업데이터 안에서 그대로 부를 수 있다 — StrictMode 가 업데이터를
 * 두 번 실행해도 결과가 같고, 파일과 에러가 한 상태에 묶여 있어 서로 어긋나지 않는다.
 *
 * CSV 는 내용이 같으면 한 번만 남긴다. 내용 지문은 부르기 전에 hashCsvContents 로
 * 계산해 두어야 한다(keyOf 가 그 값을 읽는다).
 */
export function selectFiles(
  current: File[],
  incoming: File[],
  keyOf: (file: File) => string | undefined = contentKeyOf,
): Selection {
  if (incoming.length === 0) return { files: current, error: null };

  const csvs = incoming.filter((f) => CSV_EXT.test(f.name));
  const excels = incoming.filter((f) => XLSX_EXT.test(f.name));
  const skipped = incoming.filter((f) => !CSV_EXT.test(f.name) && !XLSX_EXT.test(f.name));

  // 섞여 들어오면 한쪽을 조용히 버리지 않고 되묻는다 — 예전에는 첫 파일의 종류만 보고
  // 나머지를 말없이 지워서, 같이 끌어다 놓은 파일이 사라진 것처럼 보였다.
  if (csvs.length > 0 && excels.length > 0) {
    return { files: current, error: 'CSV 와 Excel 은 함께 올릴 수 없습니다. 한 종류씩 올려 주세요.' };
  }
  if (excels.length > 1) {
    return {
      files: current,
      error: `엑셀 리포트는 한 번에 한 개만 올릴 수 있습니다 (${excels.length}개를 고르셨습니다).`,
    };
  }
  if (csvs.length === 0 && excels.length === 0) {
    return {
      files: current,
      error: `${listNames(skipped)} — .csv 또는 .xlsx/.xlsm/.xlsb 파일만 올릴 수 있습니다.`,
    };
  }

  // 엑셀은 통째로 교체, CSV 는 이어 붙이되 내용이 같은 파일은 한 번만 남긴다
  const { files, notes } =
    excels.length === 1
      ? { files: excels, notes: [] }
      : dropSameContent(current.filter((f) => CSV_EXT.test(f.name)), csvs, keyOf);

  if (skipped.length > 0) {
    notes.push(
      `${listNames(skipped)} 은(는) 건너뛰었습니다 — .csv 또는 .xlsx/.xlsm/.xlsb 만 올릴 수 있습니다.`,
    );
  }
  return { files, error: notes.length > 0 ? notes.join(' ') : null };
}

/** "26년 5월" → {year: 2026, month: 5}. DB 기간 목록과 맞춰 보기 위한 것. */
export function parsePeriodLabel(label: string): { year: number; month: number } | null {
  const m = PERIOD_LABEL.exec(label);
  if (!m) return null;
  const year = Number(m[1]);
  return { year: year < 100 ? 2000 + year : year, month: Number(m[2]) };
}
