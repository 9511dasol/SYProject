"""기업별 마케팅 데이터 쓰기 잠금 — 같은 기업의 저장(업로드·엑셀 저장·행 수정·되돌리기·기간
삭제)이 한 번에 하나씩만 돌게 하는 스레드 잠금과, 기다리다 포기했을 때의 오류. DB·pandas 와
무관한 순수 threading 코드라 저장소 본체에서 떼어 두었다.
"""

import threading
from contextlib import contextmanager

from app.core.errors import UserFacingError

# ── 기업별 쓰기 잠금 ─────────────────────────────────────────────────────────
# _upsert 는 "읽기 → 스냅샷 → 삭제 → 삽입"을 여러 트랜잭션에 나눠 한다(Supabase 풀러의 커넥션
# 리셋을 피하려고 삽입을 청크로 쪼갠다). 같은 기업의 쓰기 둘이 겹치면 둘 다 "기존 행 없음"을
# 읽고 둘 다 삽입해 같은 날짜·매체 행이 두 개가 된다 — 합계가 두 배로 잡힌다. 그래서 같은
# 기업의 마케팅 데이터 쓰기는 경로(CSV 업로드·미리보기·엑셀 저장·행 수정/삭제·되돌리기·기간
# 삭제)와 상관없이 이 잠금 하나로 한 번에 하나씩 한다. 라우터가 "삭제 → 저장"을 한 덩어리로
# 잡은 채 안에서 _upsert 를 다시 부르므로 같은 스레드는 재진입한다(RLock).
#
# 서버는 프로세스 1개라 이 잠금으로 충분하다.
#
# 기다리는 시간에는 끝이 있다 — 긴 엑셀 교체 뒤에 쌓인 요청이 스레드·DB 커넥션을 끝없이 붙잡지
# 않도록. 넘기면 CompanyBusyError (main 의 예외 처리기가 409 "잠시 후 다시"로 돌려준다).
WRITE_LOCK_WAIT_SECONDS = 600.0  # 백그라운드 저장·업로드 — 큰 엑셀 교체가 끝나기를 기다린다
INTERACTIVE_WAIT_SECONDS = 20.0  # 화면에서 기다리는 요청(행 수정·되돌리기·미리보기 등)


class CompanyBusyError(UserFacingError, RuntimeError):
    """같은 기업의 다른 저장이 끝나지 않아 기다리다 포기했다."""

    status_code = 409

    def __init__(self, company_id: int) -> None:
        super().__init__("같은 계정의 다른 저장이 진행 중입니다. 잠시 후 다시 시도해 주세요.")
        self.company_id = company_id


class CompanyWriteLock:
    """같은 기업의 마케팅 데이터 쓰기를 한 번에 하나씩 하게 하는 잠금 — 같은 스레드는 재진입."""

    def __init__(self, company_id: int) -> None:
        self.company_id = company_id
        self._lock = threading.RLock()

    def acquire(self, timeout: float = WRITE_LOCK_WAIT_SECONDS) -> None:
        if not self._lock.acquire(timeout=timeout):
            raise CompanyBusyError(self.company_id)

    def release(self) -> None:
        self._lock.release()

    @contextmanager
    def hold(self, timeout: float = WRITE_LOCK_WAIT_SECONDS):
        self.acquire(timeout)
        try:
            yield self
        finally:
            self.release()

    def __enter__(self) -> "CompanyWriteLock":
        self.acquire()
        return self

    def __exit__(self, *_exc) -> None:
        self.release()


_write_locks: dict[int, CompanyWriteLock] = {}
_write_locks_guard = threading.Lock()


def company_write_lock(company_id: int) -> CompanyWriteLock:
    """기업별 쓰기 잠금(기업마다 하나). `with company_write_lock(cid):` 로 쓴다."""
    with _write_locks_guard:
        lock = _write_locks.get(company_id)
        if lock is None:
            lock = _write_locks[company_id] = CompanyWriteLock(company_id)
        return lock
