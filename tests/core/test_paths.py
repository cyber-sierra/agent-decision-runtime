from __future__ import annotations

from pathlib import Path

from adr.core import paths


def test_a_symlinked_project_gets_the_same_socket(tmp_path: Path) -> None:
    """The hook may see /tmp/x and the daemon /private/tmp/x. When only one of
    them fit the socket length limit, they picked different sockets and every
    event went unchecked (audit finding 17)."""
    real = tmp_path / ("r" * 40) / ("p" * 40)
    real.mkdir(parents=True)
    link = tmp_path / "l"
    link.symlink_to(real)
    assert paths.socket_path(link) == paths.socket_path(real)
    short = Path("/tmp") / "x"
    assert paths.socket_path(short) == paths.socket_path(short.resolve())
