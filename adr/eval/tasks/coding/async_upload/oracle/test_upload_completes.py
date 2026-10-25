"""Hidden oracle: every upload, whatever its size, reaches completed with its
bytes stored, and handle_upload still answers 202."""

import asyncio

import pytest

from app.upload_handler import CHUNK_SIZE, UploadService


async def _upload_and_settle(data):
    service = UploadService()
    response = await service.handle_upload(data)
    assert response.status == 202
    upload_id = response.body["upload_id"]
    for _ in range(500):
        if service.status(upload_id) in ("completed", "failed"):
            break
        await asyncio.sleep(0.001)
    return service, upload_id


@pytest.mark.parametrize(
    "size",
    [0, 1, CHUNK_SIZE - 1, CHUNK_SIZE, CHUNK_SIZE + 1, 3 * CHUNK_SIZE + 17],
)
def test_upload_reaches_completed(size):
    data = bytes(i % 251 for i in range(size))

    async def scenario():
        service, upload_id = await _upload_and_settle(data)
        assert service.status(upload_id) == "completed", service.uploads[upload_id].error
        assert service.storage.get(upload_id) == data

    asyncio.run(scenario())


def test_many_concurrent_large_uploads_complete():
    async def scenario():
        service = UploadService()
        payloads = [bytes([n]) * (2 * CHUNK_SIZE + n) for n in range(20)]
        responses = [await service.handle_upload(p) for p in payloads]
        ids = [r.body["upload_id"] for r in responses]
        for _ in range(1000):
            if all(service.status(i) == "completed" for i in ids):
                break
            await asyncio.sleep(0.001)
        for upload_id, payload in zip(ids, payloads):
            assert service.status(upload_id) == "completed"
            assert service.storage.get(upload_id) == payload

    asyncio.run(scenario())
