import { contentKeyOf } from '@/components/marketing/upload/fileKind';
import { messageFromBody } from './responseError';

/**
 * 큰 파일을 조각으로 먼저 올리고, 원래 요청에는 "참조 파일"만 싣는다.
 *
 * 모든 요청은 Vercel 함수(BFF)를 거치는데, Vercel 은 요청 본문이 4.5MB 를 넘으면
 * 함수에 닿기도 전에 413 으로 거절한다(운영에서 확인). 실제 월간 리포트 엑셀은
 * 86~90MB 라 이 한도에 걸려 업로드가 불가능했다.
 *
 * 그래서 폼에 담긴 파일이 예산을 넘으면, 파일마다 /api/uploads 로 조각을 올린 뒤
 * 그 자리에 업로드 id 만 담은 작은 파일(REF_CONTENT_TYPE)을 넣는다. 백엔드의 업로드
 * 공용 함수가 참조를 원래 바이트로 되돌리므로 화면·엔드포인트는 그대로 둔다.
 * 백엔드 쪽 설명은 back/app/core/chunked_upload.py.
 */

export const REF_CONTENT_TYPE = 'application/x-sy-upload-ref';

/** 이 크기를 넘는 폼은 조각 업로드로 바꾼다 — Vercel 한도(4.5MB)에 여유를 둔 값. */
const BODY_BUDGET_BYTES = 3_500_000;

interface UploadStart {
  upload_id: string;
  chunk_size: number;
  chunks: number;
}

async function ensureOk(res: Response, fallback: string): Promise<void> {
  if (res.ok) return;
  let body: unknown = null;
  try {
    const text = await res.text();
    body = text ? JSON.parse(text) : null;
  } catch {
    /* JSON 이 아닌 오류 본문 — 기본 문구를 쓴다 */
  }
  throw new Error(messageFromBody(body, fallback));
}

/**
 * 같은 파일로 여러 번 요청할 때 다시 올리지 않으려고 업로드 id 를 기억해 둔다.
 * 리포트 흐름은 한 파일로 기간 목록 → 열기 → 기간별 저장을 연달아 부르는데, 매번
 * 90MB 를 다시 올리면 수십 번이 된다. 백엔드는 마지막 사용 후 30분 동안 보관한다.
 *
 * 키는 File 객체가 아니라 이름·크기·수정 시각·형식이다 — 새로고침 후 복원된 리포트
 * 탭(lib/reportStorage.ts)은 같은 원본이어도 탭마다 새 File 객체라, 객체 기준이면
 * 탭마다 90MB 를 다시 올린다. 쓰기 전에 백엔드에 남아 있는지 다시 묻는다.
 */
const uploadedIds = new Map<string, Promise<string>>();

function fileKey(file: File): string {
  // CSV 는 내용 지문이 있으면 키에 넣는다 — 이름·크기·수정 시각까지 같은 다른 CSV 둘
  // (압축 파일 두 개에서 꺼낸 report.csv 등)이 한 업로드 id 를 나눠 쓰면, 서버가 같은
  // 바이트를 두 번 받아 "같은 내용의 파일" 400 으로 잘못 막는다.
  return [file.name, file.size, file.lastModified, file.type, contentKeyOf(file) ?? ''].join('|');
}

async function stillAvailable(uploadId: string, signal?: AbortSignal | null): Promise<boolean> {
  try {
    const res = await fetch(`/api/uploads/${encodeURIComponent(uploadId)}`, {
      signal: signal ?? undefined,
    });
    if (!res.ok) return false;
    const body = (await res.json()) as { complete?: boolean };
    return body.complete === true;
  } catch (error) {
    if (signal?.aborted) throw error;
    return false;
  }
}

async function uploadOnce(file: File, signal?: AbortSignal | null): Promise<string> {
  const key = fileKey(file);
  const cached = uploadedIds.get(key);
  if (cached) {
    try {
      const id = await cached;
      if (await stillAvailable(id, signal)) return id;
    } catch (error) {
      if (signal?.aborted) throw error;
      /* 이전 업로드가 실패했다 — 새로 올린다 */
    }
  }
  const pending = uploadInChunks(file, signal);
  uploadedIds.set(key, pending);
  try {
    return await pending;
  } catch (error) {
    uploadedIds.delete(key);
    throw error;
  }
}

async function uploadInChunks(file: File, signal?: AbortSignal | null): Promise<string> {
  const startRes = await fetch('/api/uploads', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ filename: file.name, size: file.size, content_type: file.type }),
    signal: signal ?? undefined,
  });
  await ensureOk(startRes, '파일 업로드를 시작하지 못했습니다.');
  const { upload_id, chunk_size, chunks } = (await startRes.json()) as UploadStart;

  // 순서대로 올린다 — 동시에 올리면 BFF·백엔드 연결을 한 화면이 다 차지한다.
  for (let i = 0; i < chunks; i += 1) {
    const res = await fetch(`/api/uploads/${encodeURIComponent(upload_id)}/chunks/${i}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/octet-stream' },
      body: file.slice(i * chunk_size, (i + 1) * chunk_size),
      signal: signal ?? undefined,
    });
    await ensureOk(res, '파일 일부를 올리지 못했습니다. 다시 시도해 주세요.');
  }

  return upload_id;
}

/**
 * 폼의 파일 합계가 예산을 넘으면, 큰 파일부터 조각 업로드 참조로 바꿔 예산 안에 들게 한
 * 새 폼을 돌려준다. 넘지 않으면 원래 폼을 그대로 돌려준다(작은 업로드는 지금과 똑같이
 * 한 번에 간다). 작은 CSV 여러 개는 그대로 싣는다 — 전부 바꾸면 업로드 수 한도에 걸린다.
 */
export async function prepareUploadForm(
  form: FormData,
  signal?: AbortSignal | null,
): Promise<FormData> {
  const entries = Array.from(form.entries());
  const files = entries
    .map(([, value]) => value)
    .filter((value): value is File => value instanceof File);
  let inlineBytes = files.reduce((sum, file) => sum + file.size, 0);
  if (inlineBytes <= BODY_BUDGET_BYTES) return form;

  const toChunk = new Set<File>();
  for (const file of [...files].sort((a, b) => b.size - a.size)) {
    if (inlineBytes <= BODY_BUDGET_BYTES) break;
    toChunk.add(file);
    inlineBytes -= file.size;
  }

  const prepared = new FormData();
  for (const [key, value] of entries) {
    if (value instanceof File && toChunk.has(value)) {
      const uploadId = await uploadOnce(value, signal);
      prepared.append(key, new File([uploadId], value.name, { type: REF_CONTENT_TYPE }), value.name);
    } else if (value instanceof File) {
      prepared.append(key, value, value.name);
    } else {
      prepared.append(key, value);
    }
  }
  return prepared;
}
