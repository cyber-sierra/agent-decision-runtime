"""A minimal HTTP-over-Unix-socket client for the daemon. Stdlib only, so the hook
command stays fast to start."""

from __future__ import annotations

import http.client
import json
import socket
from pathlib import Path
from typing import Any


class DaemonUnavailable(Exception):
    """The daemon could not be reached or did not answer in time."""


class _UnixHTTPConnection(http.client.HTTPConnection):
    def __init__(self, path: Path, timeout: float) -> None:
        super().__init__("localhost", timeout=timeout)
        self._path = str(path)

    def connect(self) -> None:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(self.timeout)
        sock.connect(self._path)
        self.sock = sock


def request(
    sock_path: Path,
    method: str,
    path: str,
    body: dict[str, Any] | None = None,
    timeout_s: float = 1.0,
) -> Any:
    """Send one request and return the decoded JSON body.

    Raises DaemonUnavailable on any connection, timeout or non-2xx failure, so
    callers have a single place to fail open.
    """
    conn = _UnixHTTPConnection(sock_path, timeout=timeout_s)
    try:
        payload = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json"} if payload is not None else {}
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        if not 200 <= resp.status < 300:
            raise DaemonUnavailable(f"daemon returned HTTP {resp.status}: {data[:200]!r}")
        return json.loads(data) if data else None
    except (OSError, http.client.HTTPException, json.JSONDecodeError) as exc:
        raise DaemonUnavailable(str(exc) or type(exc).__name__) from exc
    finally:
        conn.close()
