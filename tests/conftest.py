from __future__ import annotations

import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest

from adr.record.artifacts import ArtifactStore
from adr.record.store import RecordStore
from adr.runtime import Runtime

FIXTURES = Path(__file__).parent / "fixtures"
TRAJECTORIES = sorted((FIXTURES / "trajectories").glob("*.jsonl"))


@pytest.fixture
def project() -> Iterator[Path]:
    # A short path under /tmp, so the daemon socket fits in .adr/ as in real use.
    path = Path(tempfile.mkdtemp(prefix="adr-", dir="/tmp"))
    yield path
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
def runtime(tmp_path: Path) -> Iterator[Runtime]:
    rt = Runtime(RecordStore(tmp_path / "record.sqlite"), ArtifactStore(tmp_path / "artifacts"))
    yield rt
    rt.store.close()
