"""큰 파일 조각 업로드 — 설명은 app/core/chunked_upload.py 참고."""

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field

from app.core import chunked_upload
from app.core.rate_limit import limiter
from app.core.security import get_current_user
from app.models.user_model import User

router = APIRouter(prefix="/api/uploads", tags=["uploads"])

#: 업로드 시작 빈도 상한(사용자 단위). 정상 흐름은 파일당 한 번이라 넉넉하다 —
#: 디스크를 채우려고 시작을 반복하는 것만 막는다.
_START_RATE = "60/hour"


class UploadStartRequest(BaseModel):
    filename: str = Field(..., min_length=1, max_length=255)
    size: int = Field(..., ge=1)
    content_type: str = Field("", max_length=100)


class UploadStartResponse(BaseModel):
    upload_id: str
    chunk_size: int
    chunks: int


class UploadStatusResponse(BaseModel):
    complete: bool


@router.post("", response_model=UploadStartResponse, status_code=status.HTTP_201_CREATED)
@limiter.limit(_START_RATE)
def start_upload(
    request: Request,  # noqa: ARG001 — slowapi 가 요청을 요구한다
    body: UploadStartRequest,
    current_user: User = Depends(get_current_user),
) -> UploadStartResponse:
    upload_id, chunk_size, chunks = chunked_upload.start(
        owner_id=current_user.id,
        filename=body.filename,
        size=body.size,
        content_type=body.content_type,
    )
    return UploadStartResponse(upload_id=upload_id, chunk_size=chunk_size, chunks=chunks)


@router.get("/{upload_id}", response_model=UploadStatusResponse)
def upload_status(
    upload_id: str, current_user: User = Depends(get_current_user)
) -> UploadStatusResponse:
    """화면이 이미 올린 파일을 다시 쓰기 전에 아직 남아 있는지 묻는다."""
    return UploadStatusResponse(
        complete=chunked_upload.status_of(upload_id, owner_id=current_user.id)
    )


@router.put("/{upload_id}/chunks/{index}", status_code=status.HTTP_204_NO_CONTENT)
async def put_chunk(
    upload_id: str,
    index: int,
    request: Request,
    current_user: User = Depends(get_current_user),
) -> None:
    raw = request.headers.get("content-length")
    if raw and raw.isdigit() and int(raw) > chunked_upload.CHUNK_BYTES:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="조각 크기가 올바르지 않습니다.")
    data = await request.body()
    # 디스크 쓰기는 블로킹이다 — 이벤트 루프 밖에서.
    await run_in_threadpool(chunked_upload.put_chunk, upload_id, index, data, owner_id=current_user.id)
