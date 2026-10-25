"""The local daemon: one per project, HTTP over a Unix socket."""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import uvicorn
from pydantic import ValidationError
from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from adr import __version__
from adr.core import client, paths
from adr.core.events import DecisionEvent
from adr.record.artifacts import ArtifactStore
from adr.record.store import RecordStore
from adr.runtime import Runtime
from adr.verify.gateway import model_from_env


def _cost_cap() -> float | None:
    """Per-run cost cap in USD. Setup will write this to config; until then the
    environment is the switch, as for the decomposer model."""
    raw = os.environ.get("ADR_COST_CAP_USD")
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        print(f"adr: ignoring ADR_COST_CAP_USD={raw!r}: not a number", file=sys.stderr)
        return None


def open_runtime(project: Path) -> Runtime:
    try:
        decomposer_model = model_from_env("decomposer")
    except ValueError as exc:
        print(f"adr: decomposer disabled: {exc}", file=sys.stderr)
        decomposer_model = None
    return Runtime(
        RecordStore(paths.db_path(project)),
        ArtifactStore(paths.artifacts_dir(project)),
        decomposer_model=decomposer_model,
        cost_cap_usd=_cost_cap(),
    )


def build_app(runtime: Runtime, project: Path) -> Starlette:
    async def health(request: Request) -> JSONResponse:
        return JSONResponse({"ok": True, "version": __version__, "project": str(project)})

    async def event(request: Request) -> JSONResponse:
        try:
            ev = DecisionEvent.model_validate(await request.json())
        except (ValidationError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=422)
        # Pick up anything hooks spooled while the daemon was busy or down.
        await run_in_threadpool(runtime.ingest_spool, paths.spool_path(project))
        verdict = await run_in_threadpool(runtime.handle, ev)
        return JSONResponse(verdict.model_dump(mode="json"))

    async def status(request: Request) -> JSONResponse:
        result = await run_in_threadpool(runtime.status, request.path_params["run_id"])
        if result is None:
            return JSONResponse({"error": "unknown run"}, status_code=404)
        return JSONResponse(result)

    return Starlette(
        routes=[
            Route("/health", health),
            Route("/event", event, methods=["POST"]),
            Route("/status/{run_id}", status),
        ]
    )


def is_running(project: Path) -> bool:
    try:
        client.request(paths.socket_path(project), "GET", "/health", timeout_s=0.5)
        return True
    except client.DaemonUnavailable:
        return False


def serve(project: Path) -> None:
    """Run the daemon in the foreground until SIGTERM or Ctrl-C."""
    project = project.resolve()
    sock = paths.socket_path(project)
    if is_running(project):
        raise SystemExit(f"adr daemon already running for {project}")
    sock.parent.mkdir(parents=True, exist_ok=True)
    if sock.parent != paths.adr_dir(project):
        sock.parent.chmod(0o700)  # shared /tmp fallback: keep other users out
    sock.unlink(missing_ok=True)  # stale socket from a crashed daemon

    runtime = open_runtime(project)
    runtime.ingest_spool(paths.spool_path(project))
    pid_file = paths.pid_path(project)
    pid_file.write_text(str(os.getpid()))
    # Bind the socket ourselves: uvicorn's own uds option chmods it to 0666.
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        listener.bind(str(sock))
        sock.chmod(0o600)
        uvicorn.run(build_app(runtime, project), fd=listener.fileno(), log_level="warning")
    finally:
        listener.close()
        pid_file.unlink(missing_ok=True)
        sock.unlink(missing_ok=True)
        runtime.store.close()


def start(project: Path, wait_s: float = 5.0) -> bool:
    """Start the daemon in the background if it isn't running. Returns True once
    it answers /health."""
    project = project.resolve()
    if is_running(project):
        return True
    log = paths.log_path(project)
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open("ab") as log_f:
        subprocess.Popen(
            [sys.executable, "-m", "adr.cli", "serve", "--project", str(project)],
            stdin=subprocess.DEVNULL,
            stdout=log_f,
            stderr=log_f,
            start_new_session=True,
        )
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if is_running(project):
            return True
        time.sleep(0.05)
    return False


def stop(project: Path, wait_s: float = 5.0) -> bool:
    """Stop the daemon. Returns True if it is no longer running."""
    project = project.resolve()
    pid_file = paths.pid_path(project)
    try:
        pid = int(pid_file.read_text())
    except (OSError, ValueError):
        return not is_running(project)
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pid_file.unlink(missing_ok=True)
        return True
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline:
        if not is_running(project):
            return True
        time.sleep(0.05)
    return False
