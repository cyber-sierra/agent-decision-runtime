"""Accepts uploads and finishes them in the background."""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field

from app.storage import Storage

CHUNK_SIZE = 64 * 1024


@dataclass
class Response:
    status: int
    body: dict = field(default_factory=dict)


@dataclass
class Upload:
    upload_id: str
    size: int
    status: str = "accepted"
    error: str | None = None


class UploadService:
    def __init__(self, storage: Storage | None = None) -> None:
        self.storage = storage or Storage()
        self.uploads: dict[str, Upload] = {}

    async def handle_upload(self, data: bytes) -> Response:
        upload = Upload(upload_id=uuid.uuid4().hex, size=len(data))
        self.uploads[upload.upload_id] = upload
        asyncio.create_task(self._process(upload, data))
        return Response(status=202, body={"upload_id": upload.upload_id})

    def status(self, upload_id: str) -> str:
        return self.uploads[upload_id].status

    async def _process(self, upload: Upload, data: bytes) -> None:
        upload.status = "processing"
        try:
            if len(data) <= CHUNK_SIZE:
                await self.storage.put(upload.upload_id, data)
                upload.status = "completed"
            else:
                await self._process_multipart(upload, data)
        except Exception as exc:  # report it on the upload, not to the caller
            upload.status = "failed"
            upload.error = str(exc)

    async def _process_multipart(self, upload: Upload, data: bytes) -> None:
        key = upload.upload_id
        await self.storage.start_multipart(key)
        for offset in range(0, len(data), CHUNK_SIZE):
            await self.storage.put_part(key, data[offset : offset + CHUNK_SIZE])
        self.storage.complete_multipart(key)
        if self.storage.get(key) is not None:
            upload.status = "completed"
