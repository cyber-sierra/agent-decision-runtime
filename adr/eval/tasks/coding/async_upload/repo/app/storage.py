"""In-memory blob storage with chunked writes, standing in for an object store."""

from __future__ import annotations

import asyncio


class StorageError(Exception):
    pass


class Storage:
    def __init__(self) -> None:
        self._parts: dict[str, list[bytes]] = {}
        self._done: dict[str, bytes] = {}

    async def put(self, key: str, data: bytes) -> None:
        """Store a small object in one call."""
        await asyncio.sleep(0)
        self._done[key] = data

    async def start_multipart(self, key: str) -> None:
        await asyncio.sleep(0)
        self._parts[key] = []

    async def put_part(self, key: str, data: bytes) -> None:
        await asyncio.sleep(0)
        if key not in self._parts:
            raise StorageError(f"no multipart upload for {key}")
        self._parts[key].append(data)

    async def complete_multipart(self, key: str) -> None:
        await asyncio.sleep(0)
        if key not in self._parts:
            raise StorageError(f"no multipart upload for {key}")
        self._done[key] = b"".join(self._parts.pop(key))

    def get(self, key: str) -> bytes | None:
        return self._done.get(key)
