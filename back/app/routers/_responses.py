"""라우터 공용 응답 헬퍼.

스토리지에 저장된 이미지를 내려주는 응답처럼 여러 라우터가 같은 모양으로 만드는
HTTP 응답을 한곳에 모은다. FastAPI 에 의존하므로 서비스 계층이 아니라 라우터 쪽에 둔다.
"""

from fastapi import HTTPException, Response

from app.services import storage_service


def stored_image_response(path: str, media_type: str) -> Response:
    """스토리지 객체를 이미지 응답으로 돌려준다. 객체가 없으면 404."""
    content = storage_service.download_bytes(path)
    if content is None:
        raise HTTPException(status_code=404, detail="이미지를 찾을 수 없습니다.")

    return Response(
        content=content,
        media_type=media_type,
        headers={"Cache-Control": "private, max-age=3600"},
    )
