"""이미지 리사이즈 — 요청 스키마 및 검증 Dependency.

검증 로직을 이곳에 집중시켜 router 를 얇게 유지합니다.
image_filter_schema 가 공통 상수·헬퍼를 import 해 재사용합니다.
"""

from dataclasses import dataclass

from fastapi import File, Form, HTTPException, Request, UploadFile

from app.core import chunked_upload

# ── 공통 업로드 상수 ───────────────────────────────────────────────────────────

# 프런트 lib/imageFile.ts 의 MAX_IMAGE_MB 와 맞춘 값 — 바꿀 때 양쪽 함께.
# 오류 문구도 여기서 파생된다: 상한만 바꾸고 문구가 옛 숫자로 남는 일이 없게.
MAX_UPLOAD_MB: int = 50
MAX_UPLOAD_BYTES: int = MAX_UPLOAD_MB * 1_024 * 1_024

_TOO_LARGE_DETAIL = f"파일 크기가 {MAX_UPLOAD_MB}MB를 초과합니다."

ALLOWED_FORMATS: frozenset[str] = frozenset({"jpeg", "png", "webp"})

ALLOWED_MIME: frozenset[str] = frozenset({
    "image/jpeg", "image/jpg", "image/png",
    "image/webp", "image/gif", "image/bmp",
    "image/tiff", "image/x-bmp",
})

# ── 검증된 입력 컨테이너 ──────────────────────────────────────────────────────

@dataclass(frozen=True)
class ResizeInput:
    file_bytes:    bytes
    filename:      str
    width:          int | None
    height:         int | None
    output_format:  str
    use_ai_upscale: bool


# ── 공통 검증 헬퍼 (image_filter_schema 에서도 import) ────────────────────────

def validate_content_length(request: Request) -> None:
    """Content-Length 헤더로 1차 용량 검사."""
    raw_cl = request.headers.get("content-length")
    if raw_cl and int(raw_cl) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail=_TOO_LARGE_DETAIL)


def normalize_format(fmt: str) -> str:
    """포맷 소문자 정규화 + 허용 목록 검사 → 정규화된 포맷 반환."""
    fmt = fmt.lower().strip()
    if fmt == "jpg":
        fmt = "jpeg"
    if fmt not in ALLOWED_FORMATS:
        raise HTTPException(
            status_code=400,
            detail=f"지원하지 않는 포맷입니다. 허용: {', '.join(sorted(ALLOWED_FORMATS))}",
        )
    return fmt


async def read_and_check_file(file: UploadFile) -> tuple[bytes, str]:
    """파일 바이트 읽기 + 실제 크기·MIME 검사 → (bytes, filename) 반환."""
    if chunked_upload.is_ref(file):
        # 4.5MB 를 넘는 사진은 조각으로 먼저 올라와 있다 — 원래 MIME 은 시작할 때 받아 둔 값.
        file_bytes, meta = await chunked_upload.resolve(file, max_bytes=MAX_UPLOAD_BYTES)
        mime = meta.content_type.lower().split(";")[0].strip()
    else:
        file_bytes = await file.read()
        mime = (file.content_type or "").lower().split(";")[0].strip()
    if len(file_bytes) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail=_TOO_LARGE_DETAIL)
    if not file_bytes:
        raise HTTPException(status_code=400, detail="빈 파일입니다.")

    if mime and mime not in ALLOWED_MIME:
        raise HTTPException(
            status_code=415,
            detail="지원하지 않는 이미지 형식입니다. JPEG · PNG · WebP · GIF · BMP를 사용하세요.",
        )

    return file_bytes, file.filename or "image"


# ── FastAPI Dependency ────────────────────────────────────────────────────────

async def get_resize_input(
    request: Request,
    file:   UploadFile    = File(...,  description="리사이즈할 이미지"),
    width:  int | None    = Form(None, ge=1, le=99_999, description="목표 가로 (px)"),
    height: int | None    = Form(None, ge=1, le=99_999, description="목표 세로 (px)"),
    format: str           = Form("jpeg", description="출력 포맷: jpeg | png | webp"),
    use_ai_upscale: bool  = Form(False, description="확대 시 AI 업스케일 사용 여부"),
) -> ResizeInput:
    """이미지 업로드 파라미터 전체 검증 후 ResizeInput 반환."""
    validate_content_length(request)
    fmt = normalize_format(format)
    file_bytes, filename = await read_and_check_file(file)
    return ResizeInput(
        file_bytes=file_bytes,
        filename=filename,
        width=width,
        height=height,
        output_format=fmt,
        use_ai_upscale=use_ai_upscale,
    )
