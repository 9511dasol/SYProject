"""CSV·Excel 업로드 공통 검증.

이미지 업로드는 app/schemas/image_resize_schema.py 가 이미 크기·MIME를 검사하지만,
마케팅 데이터(CSV/Excel)와 키워드 비교(Excel) 업로드에는 아무 상한이 없어서
수백 MB짜리 파일도 그대로 메모리에 올라갔다. 같은 수준의 방어를 제공한다.

크기 검사는 두 겹이다.
  1. Content-Length 헤더 — 본문을 읽기 전에 거른다 (헤더가 없거나 거짓일 수 있음).
  2. 실제로 읽은 바이트 — 상한+1 바이트까지만 읽고 넘으면 중단한다.
"""

from fastapi import HTTPException, Request, UploadFile, status

from app.core import chunked_upload
from app.core.settings import settings

CSV_EXTENSIONS: frozenset[str] = frozenset({".csv", ".tsv", ".txt"})
EXCEL_EXTENSIONS: frozenset[str] = frozenset({".xlsx", ".xlsm"})

#: 마케팅 리포트 업로드 전용 — 바이너리 엑셀(.xlsb)까지 받는다.
#:
#: 대행사 주간 리포트가 .xlsb 로 오는데, openpyxl 은 이 포맷을 열지 못한다.
#: services/report_formats 레지스트리가 calamine 으로 읽어 주므로 리포트 경로에서는
#: 허용한다. 키워드 비교 업로드는 여전히 openpyxl 전용이라 EXCEL_EXTENSIONS 를 쓴다 —
#: 거기서 .xlsb 를 받으면 415 대신 500 이 난다.
#:
#: 레지스트리의 SUPPORTED_EXTENSIONS 와 어긋나지 않는지는 tests/test_report_formats.py
#: 가 지킨다 (core 가 services 를 import 하지 않도록 값은 여기 따로 적어 둔다).
REPORT_EXTENSIONS: frozenset[str] = EXCEL_EXTENSIONS | frozenset({".xlsb"})

DATA_EXTENSIONS: frozenset[str] = CSV_EXTENSIONS | REPORT_EXTENSIONS


def max_data_upload_bytes() -> int:
    return settings.MAX_DATA_UPLOAD_MB * 1_024 * 1_024


#: 413 응답은 조각 업로드와 같은 문구를 쓴다 — 만드는 곳은 chunked_upload 하나다.
too_large = chunked_upload.too_large


def check_content_length(request: Request, *, limit_bytes: int | None = None) -> None:
    """본문을 읽기 전에 Content-Length로 1차 차단."""
    limit = limit_bytes if limit_bytes is not None else max_data_upload_bytes()
    raw = request.headers.get("content-length")
    if raw and raw.isdigit() and int(raw) > limit:
        raise too_large(limit)


def _check_extension(filename: str, allowed: frozenset[str]) -> None:
    lowered = filename.lower()
    if not any(lowered.endswith(ext) for ext in allowed):
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE,
            detail=(
                f"지원하지 않는 파일 형식입니다: {filename}"
                f" (허용: {', '.join(sorted(allowed))})"
            ),
        )


async def read_data_upload(
    file: UploadFile,
    *,
    allowed_extensions: frozenset[str] = DATA_EXTENSIONS,
    limit_bytes: int | None = None,
) -> bytes:
    """확장자·크기를 검사하고 파일 바이트를 반환한다.

    상한을 넘는 파일은 전부 읽지 않고(상한+1 바이트에서 중단) 413을 던진다.
    """
    limit = limit_bytes if limit_bytes is not None else max_data_upload_bytes()
    filename = file.filename or ""
    if not filename:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="파일 이름이 없습니다.")

    _check_extension(filename, allowed_extensions)

    if chunked_upload.is_ref(file):
        # 4.5MB 를 넘는 파일은 조각으로 먼저 올라와 있다(app/core/chunked_upload.py).
        content, _ = await chunked_upload.resolve(file, max_bytes=limit)
    else:
        content = await file.read(limit + 1)
    if len(content) > limit:
        raise too_large(limit)
    if not content:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=f"빈 파일입니다: {filename}"
        )
    return content


async def read_data_uploads(
    files: list[UploadFile],
    *,
    allowed_extensions: frozenset[str] = DATA_EXTENSIONS,
) -> list[tuple[bytes, str]]:
    """여러 파일을 검증해 [(bytes, filename), ...]로 반환한다.

    파일 하나하나뿐 아니라 합계도 상한으로 막는다 — 상한 이하 파일을 수십 개
    올리는 식으로 우회할 수 있기 때문이다.
    """
    if not files:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="업로드된 파일이 없습니다.")

    limit = max_data_upload_bytes()
    entries: list[tuple[bytes, str]] = []
    total = 0

    for file in files:
        content = await read_data_upload(file, allowed_extensions=allowed_extensions)
        total += len(content)
        if total > limit:
            raise too_large(limit)
        entries.append((content, file.filename or ""))

    return entries


def reject_duplicate_contents(entries: list[tuple[bytes, str]]) -> None:
    """내용(바이트)이 똑같은 파일이 두 번 들어 있으면 400 — 파싱·저장 전에 막는다.

    같은 매체 CSV 를 'report.csv'·'report (1).csv' 처럼 이름만 바꿔 두 번 올리면
    매체 수치(노출·클릭·비용)는 두 파일을 더해 두 배가 되는데, 전환 파일은 행 단위로
    중복을 지워 한 번만 잡힌다 — ROAS 가 반으로 보인다. 화면(fileKind.ts)도 같은 파일을
    빼지만, 그 검사를 거치지 않은 요청을 위해 서버에서도 거른다.

    바이트 비교라 내려받을 때마다 머리글(내보낸 시각 등)이 달라지는 리포트는 못 알아본다.
    """
    first_name_by_content: dict[bytes, str] = {}
    for content, filename in entries:
        if content in first_name_by_content:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=(
                    f"같은 내용의 파일이 두 번 들어 있습니다: "
                    f"{first_name_by_content[content]}, {filename} — 하나만 올려 주세요."
                ),
            )
        first_name_by_content[content] = filename
