"""오류 응답 표준화.

라우터마다 `detail=f"...: {exc}"` 로 원본 예외 문자열을 그대로 응답에 실어 왔다.
DB 오류 메시지나 내부 경로가 사용자 화면까지 새어 나가고(정보 노출), 문구 형식도
엔드포인트마다 달라 프론트가 보여줄 메시지를 신뢰하기 어려웠다.

경계는 "사용자가 고칠 수 있는가"로 나눈다.
- 5xx(서버 탓): 사유는 로그에만 남기고 사용자에게는 일반화된 안내만 준다.
- 4xx(입력 탓): 원인을 보여주는 편이 도움이 되므로 그대로 둔다.
"""

import logging

from fastapi import HTTPException, status

logger = logging.getLogger(__name__)

GENERIC_SERVER_ERROR = "서버 오류가 발생했습니다. 잠시 후 다시 시도해 주세요."


class UserFacingError(Exception):
    """사용자에게 문구를 그대로 보여 줘도 되는 예외 — 고칠 수 있거나(입력) 다시 하면 되는(겹침) 경우.

    server_error() 와 전역 예외 처리기가 일반 500 대신 status_code 와 이 문구로 응답한다.
    문구에 SQL·내부 경로를 담지 말 것.
    """

    status_code: int = status.HTTP_400_BAD_REQUEST


def server_error(
    message: str,
    exc: BaseException | None = None,
    *,
    status_code: int = status.HTTP_500_INTERNAL_SERVER_ERROR,
) -> HTTPException:
    """5xx 응답을 만들고 원본 예외는 로그에만 남긴다.

    `raise server_error("저장하지 못했습니다.", exc)` 형태로 쓴다 — 반환된 예외를
    호출부에서 raise 해야 원래 예외의 traceback 이 `from` 체인으로 이어진다.
    """
    if isinstance(exc, UserFacingError):
        logger.warning("%s (%s)", message, exc)
        return HTTPException(status_code=exc.status_code, detail=str(exc))
    if exc is not None:
        logger.error("%s", message, exc_info=exc)
    else:
        logger.error("%s", message)
    return HTTPException(status_code=status_code, detail=message)
