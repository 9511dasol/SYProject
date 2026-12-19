"""큰 파일을 조각으로 나눠 받는 업로드.

브라우저의 모든 요청은 Vercel 함수(BFF)를 거치는데, Vercel 은 요청 본문이 4.5MB 를
넘으면 함수에 닿기도 전에 413 으로 거절한다. 실제 월간 리포트 엑셀은 86~90MB 라서
리포트 업로드가 운영에서 동작할 수 없었다(사진도 4.5MB 를 넘으면 같다).

그래서 큰 파일은 화면이 먼저 조각(각 4MB 미만)으로 이 모듈에 올리고, 원래 요청에는
파일 대신 "참조 파일"을 싣는다 — 내용은 업로드 id 한 줄, Content-Type 은
REF_CONTENT_TYPE 이다. 업로드를 읽는 공용 함수(app/core/uploads.py, 이미지 스키마)가
참조 파일을 만나면 여기서 원래 바이트로 돌려준다. 그래서 엔드포인트를 하나하나 고칠
필요가 없다.

- 한 번 올린 파일은 **다시 쓸 수 있다**. 리포트 흐름은 같은 파일로 기간 목록 → 열기 →
  기간별 저장을 연달아 부르는데, 한 번 쓰고 지우면 90MB 를 요청마다 다시 올려야 했다.
  마지막 사용 후 REUSE_SECONDS 가 지나면 정리 잡이 지운다.
- 디스크를 지키는 상한: 조각 크기는 정확히 약속한 크기만 받고(파일 크기 = 디스크 사용량),
  사용자별 열린 업로드 수·바이트, 전체 바이트, 남은 디스크 공간을 시작할 때 확인한다.
- 조각은 컨테이너 임시 디렉터리에 둔다(인스턴스 1대). 업로드 id 는 추측할 수 없는
  난수이고, 조각을 올리거나 상태를 묻는 단계에서 소유자를 확인한다.
"""

import json
import os
import re
import secrets
import shutil
import tempfile
import threading
import time
from dataclasses import asdict, dataclass
from pathlib import Path

from fastapi import HTTPException, UploadFile, status
from fastapi.concurrency import run_in_threadpool

from app.core.settings import settings

REF_CONTENT_TYPE = "application/x-sy-upload-ref"

#: 조각 하나의 크기 — Vercel 본문 한도(4.5MB)보다 작아야 BFF 를 지난다.
CHUNK_BYTES = 3_500_000
#: 마지막 사용(조각 전송·읽기) 후 이 시간이 지나면 정리한다.
REUSE_SECONDS = 30 * 60
#: 사용자 한 명이 동시에 들고 있을 수 있는 업로드 수·바이트.
MAX_OPEN_PER_OWNER = 4
MAX_BYTES_PER_OWNER = 400 * 1_024 * 1_024
#: 서버 전체가 들고 있을 수 있는 바이트, 그리고 늘 남겨 둘 디스크 공간.
MAX_TOTAL_BYTES = 2 * 1_024 * 1_024 * 1_024
MIN_FREE_DISK_BYTES = 1_024 * 1_024 * 1_024

_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{20,64}$")
_NOT_FOUND = "업로드를 찾을 수 없습니다. 파일을 다시 선택해 주세요."
_DATA_FILE = "data.bin"
_META_FILE = "meta.json"


def _root() -> Path:
    return Path(tempfile.gettempdir()) / "sy-chunked-uploads"


def _dir(upload_id: str) -> Path:
    if not _ID_PATTERN.fullmatch(upload_id):
        # 경로 조작(../) 차단 — id 는 우리가 만든 난수 형식만 받는다.
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND)
    return _root() / upload_id


def max_upload_bytes() -> int:
    """조각 업로드 한 건의 상한 — 종류별 상한은 파일을 읽는 쪽이 다시 건다."""
    return settings.MAX_REQUEST_MB * 1_024 * 1_024


@dataclass(frozen=True)
class UploadMeta:
    owner_id: int
    filename: str
    size: int
    content_type: str
    chunks: int
    chunk_size: int
    created_at: float


def _read_meta(path: Path) -> UploadMeta:
    try:
        raw = json.loads((path / _META_FILE).read_text(encoding="utf-8"))
        return UploadMeta(**raw)
    except (OSError, ValueError, TypeError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND) from exc


def _owned_meta(upload_id: str, owner_id: int) -> tuple[Path, UploadMeta]:
    """업로드 경로와 메타. 형식이 틀리거나 남의 업로드면 똑같이 404 다."""
    path = _dir(upload_id)
    meta = _read_meta(path)
    if meta.owner_id != owner_id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=_NOT_FOUND)
    return path, meta


def _part(path: Path, index: int) -> Path:
    """index 번째 조각 파일의 경로."""
    return path / f"part-{index:05d}"


def too_large(limit_bytes: int) -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
        detail=f"파일 크기가 {limit_bytes // (1_024 * 1_024)}MB를 초과합니다.",
    )


def _touch(path: Path) -> None:
    """마지막 사용 시각을 갱신한다 — 정리 잡은 디렉터리 mtime 으로 판단한다."""
    try:
        os.utime(path)
    except OSError:
        pass


def _expected_chunk_size(meta: UploadMeta, index: int) -> int:
    if index < meta.chunks - 1:
        return meta.chunk_size
    return meta.size - meta.chunk_size * (meta.chunks - 1)


@dataclass(frozen=True)
class _Stored:
    path: Path
    meta: UploadMeta
    complete: bool
    last_used: float


def _existing_uploads() -> list[_Stored]:
    root = _root()
    if not root.exists():
        return []
    stored = []
    for path in root.iterdir():
        try:
            meta = _read_meta(path)
            stored.append(_Stored(
                path=path,
                meta=meta,
                complete=(path / _DATA_FILE).exists(),
                last_used=path.stat().st_mtime,
            ))
        except (HTTPException, OSError):
            continue
    return stored


def _evict_completed(stored: list[_Stored], over: int) -> list[_Stored]:
    """다 올라온(재사용 대기 중인) 업로드를 오래 안 쓴 것부터 지워 over 바이트를 비운다.

    완료된 업로드는 다시 쓰려고 들고 있을 뿐이라, 지워도 화면이 다음에 다시 올리면
    된다(chunkedUpload.ts 가 쓰기 전에 남아 있는지 묻는다). 상한에 걸렸다고 새 업로드를
    거절하면 리포트 파일을 연달아 여는 정상 사용이 30분 동안 막힌다.
    """
    remaining = list(stored)
    for item in sorted((s for s in stored if s.complete), key=lambda s: s.last_used):
        if over <= 0:
            break
        shutil.rmtree(item.path, ignore_errors=True)
        remaining.remove(item)
        over -= item.meta.size
    return remaining


def _too_many(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=detail)


_TOO_MANY_OPEN = "진행 중인 파일 업로드가 너무 많습니다. 잠시 후 다시 시도해 주세요."

#: 상한 확인과 디렉터리 생성 사이에 다른 시작 요청이 끼어들지 못하게 한다(프로세스 1개).
_start_lock = threading.Lock()


def start(*, owner_id: int, filename: str, size: int, content_type: str) -> tuple[str, int, int]:
    """업로드를 시작하고 (upload_id, 조각 크기, 조각 수)를 돌려준다."""
    if size <= 0:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="빈 파일입니다.")
    limit = max_upload_bytes()
    if size > limit:
        raise too_large(limit)

    with _start_lock:
        return _start_locked(owner_id=owner_id, filename=filename, size=size, content_type=content_type)


def _enforce_quota(owner_id: int, size: int) -> None:
    """새 업로드 size 바이트를 받아도 되는지 확인한다. 안 되면 429.

    순서: 만료분 정리 → 진행 중 업로드 수 → 사용자 바이트 → 전체 바이트 → 디스크.
    바이트 상한은 재사용 대기분을 먼저 지워 보고, 그래도 넘으면 거절한다.
    """
    # 상한을 세기 전에 만료분부터 비운다 — 오래된 찌꺼기 때문에 정상 업로드가 막히지 않게.
    purge_stale()
    existing = _existing_uploads()

    # 진행 중(아직 다 안 올라온) 업로드 수만 센다 — 완료된 것은 재사용 대기분이다.
    in_flight = [s for s in existing if s.meta.owner_id == owner_id and not s.complete]
    if len(in_flight) >= MAX_OPEN_PER_OWNER:
        raise _too_many(_TOO_MANY_OPEN)

    mine = [s for s in existing if s.meta.owner_id == owner_id]
    over_mine = sum(s.meta.size for s in mine) + size - MAX_BYTES_PER_OWNER
    if over_mine > 0:
        kept_mine = _evict_completed(mine, over_mine)
        existing = [s for s in existing if s.meta.owner_id != owner_id] + kept_mine
        if sum(s.meta.size for s in kept_mine) + size > MAX_BYTES_PER_OWNER:
            raise _too_many(_TOO_MANY_OPEN)

    over_total = sum(s.meta.size for s in existing) + size - MAX_TOTAL_BYTES
    if over_total > 0:
        existing = _evict_completed(existing, over_total)
        if sum(s.meta.size for s in existing) + size > MAX_TOTAL_BYTES:
            raise _too_many("서버가 다른 파일을 처리 중입니다. 잠시 후 다시 시도해 주세요.")

    root = _root()
    root.mkdir(parents=True, exist_ok=True)
    if shutil.disk_usage(root).free - size < MIN_FREE_DISK_BYTES:
        raise _too_many("서버 저장 공간이 부족합니다. 잠시 후 다시 시도해 주세요.")


def _start_locked(*, owner_id: int, filename: str, size: int, content_type: str) -> tuple[str, int, int]:
    _enforce_quota(owner_id, size)

    upload_id = secrets.token_urlsafe(24)
    chunks = -(-size // CHUNK_BYTES)
    path = _dir(upload_id)
    path.mkdir(exist_ok=False)
    meta = UploadMeta(
        owner_id=owner_id,
        filename=filename,
        size=size,
        content_type=content_type,
        chunks=chunks,
        chunk_size=CHUNK_BYTES,
        created_at=time.time(),
    )
    (path / _META_FILE).write_text(json.dumps(asdict(meta)), encoding="utf-8")
    return upload_id, CHUNK_BYTES, chunks


def put_chunk(upload_id: str, index: int, data: bytes, *, owner_id: int) -> None:
    path, meta = _owned_meta(upload_id, owner_id)
    if not 0 <= index < meta.chunks:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="조각 번호가 올바르지 않습니다.")
    # 약속한 크기만 받는다 — 그래야 디스크 사용량이 파일 크기를 넘지 않는다.
    if len(data) != _expected_chunk_size(meta, index):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="조각 크기가 올바르지 않습니다.")
    if (path / _DATA_FILE).exists():
        return  # 이미 다 모은 업로드 — 같은 조각을 다시 보낸 것이다
    _part(path, index).write_bytes(data)
    _touch(path)


def status_of(upload_id: str, *, owner_id: int) -> bool:
    """업로드가 아직 쓸 수 있는지 — 화면이 같은 파일을 다시 쓰기 전에 묻는다."""
    path, meta = _owned_meta(upload_id, owner_id)
    complete = (path / _DATA_FILE).exists() or all(
        _part(path, i).exists() for i in range(meta.chunks)
    )
    if complete:
        _touch(path)
    return complete


def is_ref(file: UploadFile) -> bool:
    return (file.content_type or "").split(";")[0].strip().lower() == REF_CONTENT_TYPE


_assemble_lock = threading.Lock()


def _assemble(path: Path, meta: UploadMeta, data_path: Path) -> None:
    """조각을 한 파일(data.bin)로 흘려 붙인다 — 메모리에 조각과 합본을 동시에 들지 않는다."""
    parts = [_part(path, i) for i in range(meta.chunks)]
    if not all(p.exists() for p in parts):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="파일 일부가 전송되지 않았습니다. 다시 올려 주세요.",
        )
    tmp = path / f"{_DATA_FILE}.tmp"
    with tmp.open("wb") as out:
        for p in parts:
            with p.open("rb") as src:
                shutil.copyfileobj(src, out)
    tmp.replace(data_path)
    for p in parts:
        p.unlink(missing_ok=True)


def _load(upload_id: str, max_bytes: int | None) -> tuple[bytes, UploadMeta]:
    """조각을 한 파일로 모아 두고 그 바이트를 돌려준다(동기 — 스레드에서 부른다)."""
    path = _dir(upload_id)
    meta = _read_meta(path)
    if max_bytes is not None and meta.size > max_bytes:
        raise too_large(max_bytes)
    data_path = path / _DATA_FILE
    # 같은 업로드를 두 요청이 처음 동시에 읽으면 합본 쓰기가 겹친다 — 합치는 동안만 잠근다.
    with _assemble_lock:
        if not data_path.exists():
            _assemble(path, meta, data_path)
    content = data_path.read_bytes()
    if len(content) != meta.size:
        shutil.rmtree(path, ignore_errors=True)
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="파일이 온전히 전송되지 않았습니다. 다시 올려 주세요.",
        )
    _touch(path)
    return content, meta


async def resolve(file: UploadFile, *, max_bytes: int | None = None) -> tuple[bytes, UploadMeta]:
    """참조 파일을 원래 바이트로 바꾼다.

    디스크 읽기·쓰기(최대 100MB)는 블로킹이라 스레드에서 한다 — 이벤트 루프에서 하면
    그동안 다른 요청이 전부 멈춘다. max_bytes 를 주면 읽기 전에 크기부터 거른다.
    """
    upload_id = (await file.read(128)).decode("ascii", errors="ignore").strip()
    return await run_in_threadpool(_load, upload_id, max_bytes)


def purge_stale(now: float | None = None) -> int:
    """마지막 사용 후 REUSE_SECONDS 가 지난 업로드를 지운다."""
    root = _root()
    if not root.exists():
        return 0
    cutoff = (now if now is not None else time.time()) - REUSE_SECONDS
    removed = 0
    for path in root.iterdir():
        try:
            if path.stat().st_mtime < cutoff:
                shutil.rmtree(path, ignore_errors=True)
                removed += 1
        except OSError:
            continue
    return removed
