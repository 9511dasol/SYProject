"""AI 이미지 편집 — 요청 스키마 및 검증 Dependency.

공통 업로드 검증 로직은 image_resize_schema 에서 재사용합니다.
"""

from dataclasses import dataclass

from fastapi import File, Form, Request, UploadFile

from app.schemas.image_resize_schema import (
    normalize_format,
    read_and_check_file,
    validate_content_length,
)
from app.services.image_filter_service import MAX_EDIT_VARIANTS

# ── 검증된 입력 컨테이너 ──────────────────────────────────────────────────────

@dataclass(frozen=True)
class EditInput:
    file_bytes:    bytes
    filename:      str
    prompt:        str
    width:         int | None
    height:        int | None
    output_format: str
    count:         int
    #: 대화(스레드) id — 화면이 작업 시작 때 만든 값. 보내지 않으면 None.
    thread_id:     str | None = None


# ── FastAPI Dependency ────────────────────────────────────────────────────────

async def get_edit_input(
    request: Request,
    file:    UploadFile   = File(..., description="편집할 이미지"),
    # 사용자가 한 칸에 쓰는 글은 500자(프런트 maxLength)지만, 프런트는 요소마다
    # 써 둔 지시를 좌표 설명과 함께 한 번에 묶어 보낸다 — 요소 수만큼 늘어나므로
    # 그 합을 수용할 만큼 열어 둔다(텍스트 토큰 비용은 이미지 생성에 비해 미미하다).
    prompt:  str          = Form(..., min_length=1, max_length=4000, description="AI 편집 프롬프트"),
    width:   int | None   = Form(None, ge=1, le=99_999, description="목표 가로 (px)"),
    height:  int | None   = Form(None, ge=1, le=99_999, description="목표 세로 (px)"),
    format:  str          = Form("jpeg", description="출력 포맷: jpeg | png | webp"),
    # 상한을 서버에서도 막는 이유 — 화면에서만 막으면 요청을 직접 만들어 보내는
    # 경로로 이미지 생성 호출(=과금)을 무한정 늘릴 수 있다. 배경 시안 쪽과 같은 판단.
    #
    # 필수값이다. 예전에는 생략하면 옛 응답(이미지 1장 바이너리)으로 답하는 배포 과도기
    # 분기가 있었는데, 그 분기를 지우면서 "생략 = JSON" 으로 두지 않고 거절하게 했다.
    # 혹시 남은 옛 탭이 JSON 을 이미지로 믿는 깨진 결과를 조용히 만드는 대신, 오류를
    # 보고 새로고침하게 하기 위해서다.
    count:   int          = Form(
        ...,
        ge=1,
        le=MAX_EDIT_VARIANTS,
        description=f"생성할 시안 수 (1~{MAX_EDIT_VARIANTS}). 한 장이 이미지 생성 1회다.",
    ),
    # 묶음 표시에만 쓰는 값이라 형식만 좁게 받는다(영숫자·하이픈). 조회는 언제나
    # 기업+본인 범위 안에서만 일어나므로, 남의 id 를 보내도 남의 대화에 섞이지 않는다.
    thread_id: str | None = Form(
        None,
        min_length=8,
        max_length=36,
        pattern=r"^[A-Za-z0-9-]+$",
        description="대화(스레드) id — 같은 작업의 전송들을 한 대화로 묶는다. 생략 가능",
    ),
) -> EditInput:
    """이미지 + 편집 프롬프트 전체 검증 후 EditInput 반환."""
    validate_content_length(request)
    fmt = normalize_format(format)
    file_bytes, filename = await read_and_check_file(file)
    return EditInput(
        file_bytes=file_bytes,
        filename=filename,
        prompt=prompt.strip(),
        width=width,
        height=height,
        output_format=fmt,
        count=count,
        thread_id=thread_id,
    )
