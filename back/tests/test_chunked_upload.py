"""큰 파일 조각 업로드.

Vercel(BFF)은 요청 본문이 4.5MB 를 넘으면 함수에 닿기 전에 413 으로 거절한다(운영에서
6MB 업로드로 확인). 그래서 큰 파일은 조각으로 먼저 올리고, 원래 요청에는 업로드 id 만
담은 참조 파일을 싣는다. 업로드를 읽는 공용 함수가 참조를 원래 바이트로 바꾸므로
기존 엔드포인트는 그대로 동작해야 한다.
"""

import io
import time

import pytest
from fastapi import FastAPI, UploadFile
from fastapi.testclient import TestClient
from starlette.datastructures import Headers

from app.core import chunked_upload
from app.core.rate_limit import limiter
from app.core.security import get_current_user
from app.models.user_model import User
from app.routers import marketing_router, upload_router
from app.schemas.image_resize_schema import read_and_check_file


@pytest.fixture(autouse=True)
def isolated_store(tmp_path, monkeypatch):
    monkeypatch.setattr(chunked_upload, "_root", lambda: tmp_path / "uploads")
    monkeypatch.setattr(limiter, "enabled", False)


@pytest.fixture
def user():
    return {"user": User(id=1, email="user@example.com", role="member", company_id=1)}


@pytest.fixture
def client(user):
    app = FastAPI()
    app.state.limiter = limiter
    app.include_router(upload_router.router)
    app.include_router(marketing_router.router)
    app.dependency_overrides[get_current_user] = lambda: user["user"]
    return TestClient(app)


@pytest.fixture
def monthly_bytes(make_report_xlsx):
    return make_report_xlsx("26년 5월", {
        "summary_26년 5월": {(3, 2): 10, (3, 3): 20, (3, 4): 31, (32, 2): "조각 업로드 코멘트"},
    })


def _start(client, data: bytes, filename: str = "m.xlsx", content_type: str = ""):
    res = client.post("/api/uploads", json={"filename": filename, "size": len(data), "content_type": content_type})
    assert res.status_code == 201, res.text
    return res.json()


def _upload_in_chunks(client, data: bytes, filename: str = "m.xlsx", content_type: str = ""):
    body = _start(client, data, filename, content_type)
    step = body["chunk_size"]
    for i in range(body["chunks"]):
        r = client.put(f"/api/uploads/{body['upload_id']}/chunks/{i}", content=data[i * step:(i + 1) * step],
                       headers={"Content-Type": "application/octet-stream"})
        assert r.status_code == 204, r.text
    return body


def _ref(upload_id: str, filename: str = "m.xlsx"):
    return {"file": (filename, upload_id.encode(), chunked_upload.REF_CONTENT_TYPE)}


def test_existing_endpoint_reads_a_chunked_upload(client, monthly_bytes, monkeypatch):
    # 실제 리포트를 여러 조각으로 나누려고 조각 크기를 작게 잡는다
    monkeypatch.setattr(chunked_upload, "CHUNK_BYTES", 1024)
    body = _upload_in_chunks(client, monthly_bytes)
    assert body["chunks"] > 1

    res = client.post("/api/marketing/excel-periods", files=_ref(body["upload_id"]))

    assert res.status_code == 200, res.text
    assert res.json()["periods"][0]["comment"] == "조각 업로드 코멘트"


def test_upload_can_be_reused_by_later_requests(client, monthly_bytes, monkeypatch):
    """리포트 흐름은 같은 파일로 여러 번 요청한다 — 매번 90MB 를 다시 올리지 않게."""
    monkeypatch.setattr(chunked_upload, "CHUNK_BYTES", 1024)
    body = _upload_in_chunks(client, monthly_bytes)
    for path in ("/api/marketing/excel-periods", "/api/marketing/load-excel", "/api/marketing/excel-periods"):
        assert client.post(path, files=_ref(body["upload_id"])).status_code == 200
    assert client.get(f"/api/uploads/{body['upload_id']}").json() == {"complete": True}


def test_status_reports_incomplete_and_unknown_uploads(client, monthly_bytes, monkeypatch):
    monkeypatch.setattr(chunked_upload, "CHUNK_BYTES", 1024)
    body = _start(client, monthly_bytes)
    assert client.get(f"/api/uploads/{body['upload_id']}").json() == {"complete": False}
    assert client.get("/api/uploads/" + "x" * 32).status_code == 404


def test_missing_chunk_is_rejected(client, monthly_bytes, monkeypatch):
    monkeypatch.setattr(chunked_upload, "CHUNK_BYTES", 1024)
    body = _start(client, monthly_bytes)
    client.put(f"/api/uploads/{body['upload_id']}/chunks/0", content=monthly_bytes[:1024])

    res = client.post("/api/marketing/excel-periods", files=_ref(body["upload_id"]))
    assert res.status_code == 400


def test_chunks_must_have_the_agreed_size(client, monkeypatch):
    """디스크 사용량이 파일 크기를 넘지 못하게 — 약속한 크기만 받는다."""
    monkeypatch.setattr(chunked_upload, "CHUNK_BYTES", 10)
    body = _start(client, b"0" * 25)  # 10 + 10 + 5

    def put(i, data):
        return client.put(f"/api/uploads/{body['upload_id']}/chunks/{i}", content=data)

    assert put(0, b"0" * 11).status_code == 400
    assert put(0, b"0" * 9).status_code == 400
    assert put(2, b"0" * 10).status_code == 400   # 마지막 조각은 5바이트
    assert put(2, b"0" * 5).status_code == 204


def test_another_user_cannot_add_chunks_or_check_status(client, user):
    body = _start(client, b"0123456789")
    user["user"] = User(id=2, email="other@example.com", role="member", company_id=2)
    assert client.put(f"/api/uploads/{body['upload_id']}/chunks/0", content=b"0123456789").status_code == 404
    assert client.get(f"/api/uploads/{body['upload_id']}").status_code == 404


def test_upload_id_cannot_escape_the_store(client):
    assert client.put("/api/uploads/..%2F..%2Fetc/chunks/0", content=b"x").status_code in (404, 422)
    with pytest.raises(Exception):
        chunked_upload._dir("../../etc")


def test_oversized_upload_is_refused_up_front(client, monkeypatch):
    monkeypatch.setattr(chunked_upload.settings, "MAX_REQUEST_MB", 1)
    res = client.post("/api/uploads", json={"filename": "big.xlsx", "size": 2 * 1024 * 1024})
    assert res.status_code == 413


def test_per_user_open_upload_limit(client, monkeypatch):
    monkeypatch.setattr(chunked_upload, "MAX_OPEN_PER_OWNER", 2)
    for _ in range(2):
        _start(client, b"0" * 10)
    res = client.post("/api/uploads", json={"filename": "m.xlsx", "size": 10})
    assert res.status_code == 429


def test_total_bytes_limit(client, monkeypatch):
    monkeypatch.setattr(chunked_upload, "MAX_TOTAL_BYTES", 15)
    _start(client, b"0" * 10)
    res = client.post("/api/uploads", json={"filename": "m.xlsx", "size": 10})
    assert res.status_code == 429


def test_reader_checks_size_before_reading(client, monkeypatch):
    """종류별 상한(데이터 100MB·이미지 50MB)은 조각을 이어 붙이기 전에 건다."""
    body = _upload_in_chunks(client, b"0" * 2000)
    from app.core import uploads

    monkeypatch.setattr(uploads, "max_data_upload_bytes", lambda: 1000)
    res = client.post("/api/marketing/excel-periods", files=_ref(body["upload_id"]))
    assert res.status_code == 413


async def test_image_reader_uses_the_original_mime(client):
    data = b"\x89PNG\r\n\x1a\n" + b"0" * 5000
    body = _upload_in_chunks(client, data, "photo.png", "image/png")
    ref = UploadFile(
        file=io.BytesIO(body["upload_id"].encode()),
        filename="photo.png",
        headers=Headers({"content-type": chunked_upload.REF_CONTENT_TYPE}),
    )

    file_bytes, filename = await read_and_check_file(ref)

    assert file_bytes == data and filename == "photo.png"


def test_unused_uploads_are_purged(client):
    _start(client, b"0" * 10)
    assert chunked_upload.purge_stale(now=time.time() + chunked_upload.REUSE_SECONDS + 1) == 1


def _complete(client, data: bytes):
    """끝까지 올리고 한 번 읽어 합본(재사용 대기 상태)으로 만든다."""
    body = _upload_in_chunks(client, data)
    chunked_upload._load(body["upload_id"], None)
    return body


def test_completed_uploads_do_not_count_as_open(client, monkeypatch):
    """리포트 파일을 연달아 여는 정상 사용이 '진행 중 업로드 수' 한도에 걸리면 안 된다."""
    monkeypatch.setattr(chunked_upload, "MAX_OPEN_PER_OWNER", 2)
    for _ in range(3):
        _complete(client, b"0" * 10)
    assert client.post("/api/uploads", json={"filename": "m.xlsx", "size": 10}).status_code == 201


def test_byte_cap_evicts_least_recently_used_completed_uploads(client, monkeypatch):
    monkeypatch.setattr(chunked_upload, "MAX_BYTES_PER_OWNER", 25)
    old = _complete(client, b"0" * 10)
    time.sleep(0.02)
    recent = _complete(client, b"1" * 10)

    res = client.post("/api/uploads", json={"filename": "m.xlsx", "size": 10})

    assert res.status_code == 201
    assert client.get(f"/api/uploads/{old['upload_id']}").status_code == 404      # 지워짐
    assert client.get(f"/api/uploads/{recent['upload_id']}").json() == {"complete": True}


def test_byte_cap_still_refuses_when_only_in_flight_uploads_hold_it(client, monkeypatch):
    monkeypatch.setattr(chunked_upload, "MAX_BYTES_PER_OWNER", 15)
    _start(client, b"0" * 10)  # 진행 중 — 지울 수 없다
    assert client.post("/api/uploads", json={"filename": "m.xlsx", "size": 10}).status_code == 429


def test_parallel_starts_respect_the_open_limit(client, monkeypatch):
    import threading

    monkeypatch.setattr(chunked_upload, "MAX_OPEN_PER_OWNER", 3)
    results: list[int] = []
    barrier = threading.Barrier(12)

    def go():
        barrier.wait()
        try:
            chunked_upload.start(owner_id=7, filename="m.xlsx", size=10, content_type="")
            results.append(201)
        except Exception as exc:  # noqa: BLE001
            results.append(getattr(exc, "status_code", 500))

    threads = [threading.Thread(target=go) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results.count(201) == 3 and results.count(429) == 9
