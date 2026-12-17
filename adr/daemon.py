"""The local daemon: one per project, HTTP over a Unix socket."""

from __future__ import annotations

import fcntl
import hashlib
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
from adr.config import Config, ConfigWatcher
from adr.config import load as load_config
from adr.core import client, paths, tracing
from adr.core.events import DecisionEvent
from adr.record.artifacts import ArtifactStore
from adr.record.store import RecordStore
from adr.runtime import Runtime
from adr.verify.calibration import Calibration
from adr.verify.decision_models import DecisionModel, build_decision_model
from adr.verify.gateway import CachedModel, StructuredModel, model_from_spec
from adr.verify.judge import Judge


def _role_model(project: Path, config: Config, role: str) -> StructuredModel | None:
    """The configured model for a role, cached on disk, or None (off, or a bad spec)."""
    spec = getattr(config, role)
    if spec is None or isinstance(spec, str):  # off, or the reconciler using the decision model
        return None
    try:
        model = model_from_spec(spec.model, spec.effort, spec.base_url, spec.api_key_env)
    except ValueError as exc:
        print(f"adr: {role} disabled: {exc}", file=sys.stderr)
        return None
    return CachedModel(model, paths.adr_dir(project) / "cache" / "models", role)


def _decision(project: Path, config: Config) -> DecisionModel | None:
    if config.decision is None:
        return None
    try:
        return build_decision_model(config.decision, paths.adr_dir(project) / "cache" / "decisions")
    except ValueError as exc:
        print(f"adr: decision model disabled: {exc}", file=sys.stderr)
        return None


def apply_config(runtime: Runtime, config: Config, project: Path) -> None:
    judge_model = _role_model(project, config, "judge")
    calibration = Calibration.load(paths.adr_dir(project) / "calibration")
    # A run pins the config and the calibration it was settled with.
    pinned = config.hash + (calibration.id if calibration else "")
    decision = _decision(project, config)
    runtime.configure(
        user_levels=config.intervention,
        decomposer_model=_role_model(project, config, "decomposer"),
        cost_cap_usd=config.cost_cap_usd,
        config_hash=hashlib.sha256(pinned.encode()).hexdigest()[:12],
        decision_model=decision,
        judge=Judge(judge_model, config.judge.max_tokens or 600)
        if judge_model is not None and config.judge is not None
        else None,
        calibrate=calibration.calibrate if calibration else None,
        calibration_id=calibration.id if calibration else None,
        critic_model=_role_model(project, config, "critic"),
        reconciler_model=_role_model(project, config, "reconciler"),
        reconciler_decisions=decision if config.reconciler == "decision" else None,
    )
    if config.decision is not None:
        runtime.decision_timeout_s = config.decision.latency_budget_ms / 1000
    if config.judge is not None and config.judge.timeout_s:
        runtime.judge_timeout_s = config.judge.timeout_s


def open_runtime(project: Path, config: Config | None = None) -> Runtime:
    """A runtime for the project, set up from its config (.adr/adr.yaml) with the
    environment's overrides."""
    runtime = Runtime(
        RecordStore(paths.db_path(project)), ArtifactStore(paths.artifacts_dir(project))
    )
    apply_config(runtime, config if config is not None else load_config(project), project)
    return runtime


def build_app(runtime: Runtime, project: Path, watcher: ConfigWatcher | None = None) -> Starlette:
    def reload_config() -> Config | None:
        """Pick up a config change, such as a new level from `adr level`. One stat
        per request."""
        if watcher is None:
            return None
        changed = watcher.poll()
        if changed is not None:
            apply_config(runtime, changed, project)
        return watcher.config

    async def health(request: Request) -> JSONResponse:
        config = reload_config()
        body = {"ok": True, "version": __version__, "project": str(project)}
        if config is not None:
            body["intervention"] = config.intervention
        return JSONResponse(body)

    async def event(request: Request) -> JSONResponse:
        # Session and task before validation, so a rejected event is still found by its request id.
        tracing.stamp_request("event", request_id=request.headers.get("x-request-id"))
        try:
            ev = DecisionEvent.model_validate(await request.json())
        except (ValidationError, ValueError) as exc:
            return JSONResponse({"error": str(exc)}, status_code=422)
        tracing.stamp_request(
            "event",
            request_id=request.headers.get("x-request-id"),
            run_id=ev.run_id,
            **{"adr.run_id": ev.run_id, "adr.checkpoint": ev.checkpoint, "adr.harness": ev.harness},
        )
        reload_config()
        # Pick up anything hooks spooled while the daemon was busy or down.
        await run_in_threadpool(runtime.ingest_spool, paths.spool_path(project))
        verdict = await run_in_threadpool(runtime.handle, ev)
        tracing.stamp_request("event", request_id=None, **{"adr.decision": verdict.decision})
        return JSONResponse(verdict.model_dump(mode="json"))

    async def status(request: Request) -> JSONResponse:
        tracing.stamp_request(
            "status",
            request_id=request.headers.get("x-request-id"),
            run_id=request.path_params["run_id"],
        )
        result = await run_in_threadpool(runtime.status, request.path_params["run_id"])
        if result is None:
            return JSONResponse({"error": "unknown run"}, status_code=404)
        return JSONResponse(result)

    app = Starlette(
        routes=[
            Route("/health", health),
            Route("/event", event, methods=["POST"]),
            Route("/status/{run_id}", status),
        ]
    )
    tracing.instrument_app(app)  # no-op unless Netra is on
    return app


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
    adr_dir = paths.adr_dir(project)
    adr_dir.mkdir(parents=True, exist_ok=True)
    # One daemon per project. Two sessions starting together both get here; the
    # lock lets one through, and only that one ever touches the socket and pid
    # file, so the other can't delete the live daemon's files on its way out.
    lock = open(adr_dir / "daemon.lock", "a")  # noqa: SIM115 - held for the process's life
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        raise SystemExit(f"adr daemon already running for {project}") from None
    sock.parent.mkdir(parents=True, exist_ok=True)
    ignore = adr_dir / ".gitignore"
    if not ignore.exists():
        ignore.write_text("# ADR's local record and config; not for version control.\n*\n")
    if sock.parent != paths.adr_dir(project):
        sock.parent.chmod(0o700)  # shared /tmp fallback: keep other users out
    sock.unlink(missing_ok=True)  # stale socket from a crashed daemon

    tracing.init()  # no-op unless NETRA_TRACING, NETRA_API_KEY and NETRA_OTLP_ENDPOINT are all set
    watcher = ConfigWatcher(project)
    runtime = open_runtime(project, watcher.config)
    runtime.ingest_spool(paths.spool_path(project))
    pid_file = paths.pid_path(project)
    pid_file.write_text(str(os.getpid()))
    # Bind the socket ourselves: uvicorn's own uds option chmods it to 0666.
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        listener.bind(str(sock))
        sock.chmod(0o600)
        uvicorn.run(build_app(runtime, project, watcher), fd=listener.fileno(), log_level="warning")
    finally:
        listener.close()
        pid_file.unlink(missing_ok=True)
        sock.unlink(missing_ok=True)
        runtime.store.close()
        lock.close()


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
