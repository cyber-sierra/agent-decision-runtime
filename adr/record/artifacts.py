"""Content-addressed artifact store. Claims point at artifacts by hash, so a verdict
can be reproduced later."""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path

from adr.record.redact import Redactor, default_redactor


class ArtifactStore:
    def __init__(self, root: Path, redactor: Redactor = default_redactor) -> None:
        self.root = root
        self._redact = redactor

    def _path(self, digest: str) -> Path:
        return self.root / digest[:2] / digest

    def put_text(self, text: str) -> str:
        """Redact, store and return the sha256 of what was stored."""
        return self.put_bytes(self._redact(text).encode())

    def put_bytes(self, data: bytes) -> str:
        digest = hashlib.sha256(data).hexdigest()
        path = self._path(digest)
        if path.exists():
            return digest
        path.parent.mkdir(parents=True, exist_ok=True)
        # Write then rename, so a reader never sees a partial artifact.
        fd, tmp = tempfile.mkstemp(dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return digest

    def get_bytes(self, digest: str) -> bytes:
        return self._path(digest).read_bytes()

    def get_text(self, digest: str) -> str:
        return self.get_bytes(digest).decode()

    def exists(self, digest: str) -> bool:
        return self._path(digest).exists()

    def prune(self, keep: set[str], older_than: float) -> int:
        """Delete artifacts not in ``keep`` and last written before the epoch time
        ``older_than``, so one a live run just stored and hasn't yet recorded
        survives. Returns how many were deleted."""
        deleted = 0
        for path in self.root.glob("??/*"):
            if path.name not in keep and path.stat().st_mtime < older_than:
                path.unlink(missing_ok=True)
                deleted += 1
        return deleted
