"""Where ADR keeps its files for a project. Stdlib only: the hook's fail-open path
imports this before anything heavy."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

ADR_DIRNAME = ".adr"
# sockaddr_un.sun_path is 104 bytes on macOS and 108 on Linux.
_MAX_SOCKET_PATH = 100


def adr_dir(project: Path) -> Path:
    return project / ADR_DIRNAME


def db_path(project: Path) -> Path:
    return adr_dir(project) / "record.sqlite"


def artifacts_dir(project: Path) -> Path:
    return adr_dir(project) / "artifacts"


def spool_path(project: Path) -> Path:
    return adr_dir(project) / "spool" / "unchecked.jsonl"


def pid_path(project: Path) -> Path:
    return adr_dir(project) / "daemon.pid"


def log_path(project: Path) -> Path:
    return adr_dir(project) / "daemon.log"


def socket_path(project: Path) -> Path:
    # Resolved first: the hook may be given a symlinked path (/tmp on macOS) and
    # the daemon the real one, and both must pick the same socket.
    project = project.resolve()
    preferred = adr_dir(project) / "adr.sock"
    if len(str(preferred)) <= _MAX_SOCKET_PATH:
        return preferred
    digest = hashlib.sha256(str(project).encode()).hexdigest()[:12]
    return Path("/tmp") / f"adr-{os.getuid()}" / f"{digest}.sock"
