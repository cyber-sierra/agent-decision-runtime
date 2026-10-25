"""``adr`` command line.

Only the standard library is imported at module level: ``adr hook`` runs on every
tool call, and when the daemon is down it must answer allow without paying for
pydantic or the server stack.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

from adr.core import paths

# The harness's "carry on" response, needed before any adapter is imported. Each
# entry must match that adapter's allow(); a test checks they agree.
FAIL_OPEN_STDOUT: dict[str, str] = {"claude_code": "", "replay": ""}


def _project_from(args_project: str | None, payload: dict[str, Any]) -> Path:
    candidate = (
        args_project
        or os.environ.get("ADR_PROJECT_DIR")
        or os.environ.get("CLAUDE_PROJECT_DIR")
        or payload.get("cwd")
        or os.getcwd()
    )
    return Path(str(candidate))


def _spool(project: Path, entry: dict[str, Any]) -> None:
    """Note an event the daemon never checked. Best effort: never raises."""
    try:
        from adr.record.redact import default_redactor

        path = paths.spool_path(project)
        path.parent.mkdir(parents=True, exist_ok=True)
        line = default_redactor(json.dumps({"at": time.time(), **entry}, default=str)) + "\n"
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, line.encode())
        finally:
            os.close(fd)
    except Exception:  # noqa: BLE001, S110 - failing open matters more than the note
        pass


def cmd_hook(args: argparse.Namespace) -> int:
    harness: str = args.harness
    checkpoint: str = args.checkpoint
    fail_open = FAIL_OPEN_STDOUT.get(harness, "")
    raw = sys.stdin.read()
    try:
        payload = json.loads(raw) if raw.strip() else {}
        if not isinstance(payload, dict):
            raise ValueError("hook payload is not a JSON object")
    except ValueError as exc:
        project = _project_from(args.project, {})
        _spool(
            project,
            {
                "harness": harness,
                "checkpoint": checkpoint,
                "reason": f"bad_payload: {exc}",
                "payload": None,
            },
        )
        sys.stdout.write(fail_open)
        return 0

    project = _project_from(args.project, payload)
    sock = paths.socket_path(project)
    base = {"harness": harness, "checkpoint": checkpoint}
    if not sock.exists():
        _spool(project, {**base, "reason": "daemon_not_running", "payload": payload})
        sys.stdout.write(fail_open)
        return 0

    event_dict: dict[str, Any] | None = None
    try:
        from adr.adapters.registry import get_adapter
        from adr.core import client
        from adr.core.verdict import Verdict

        adapter = get_adapter(harness)
        event = adapter.translate(payload, checkpoint)  # type: ignore[arg-type]
        event_dict = event.model_dump(mode="json")
        response = client.request(
            sock, "POST", "/event", event_dict, timeout_s=event.deadline_ms / 1000
        )
        out = adapter.render(Verdict.model_validate(response), event)
    except Exception as exc:  # noqa: BLE001 - principle 1: never brick the agent
        reason = f"{type(exc).__name__}: {exc}"
        _spool(
            project,
            {
                **base,
                "reason": reason,
                "event": event_dict,
                "payload": None if event_dict else payload,
            },
        )
        sys.stdout.write(fail_open)
        return 0
    sys.stdout.write(out.stdout)
    return out.exit_code


def cmd_serve(args: argparse.Namespace) -> int:
    from adr.daemon import serve

    serve(Path(args.project))
    return 0


def cmd_start(args: argparse.Namespace) -> int:
    from adr.daemon import start

    ok = start(Path(args.project))
    if not args.quiet:
        print("adr daemon running" if ok else "adr daemon failed to start; see .adr/daemon.log")
    # SessionStart must never block the session, so a failure is still exit 0
    # under --quiet; the hooks fail open without a daemon.
    return 0 if ok or args.quiet else 1


def cmd_stop(args: argparse.Namespace) -> int:
    from adr.daemon import stop

    ok = stop(Path(args.project))
    print("adr daemon stopped" if ok else "adr daemon did not stop")
    return 0 if ok else 1


def cmd_status(args: argparse.Namespace) -> int:
    from adr.core import client

    sock = paths.socket_path(Path(args.project).resolve())
    path = f"/status/{args.run_id}" if args.run_id else "/health"
    try:
        print(json.dumps(client.request(sock, "GET", path), indent=2))
    except client.DaemonUnavailable as exc:
        print(f"adr daemon not reachable: {exc}", file=sys.stderr)
        return 1
    return 0


def cmd_replay(args: argparse.Namespace) -> int:
    from adr.adapters.replay import replay
    from adr.daemon import open_runtime

    runtime = open_runtime(Path(args.project).resolve())
    try:
        total = 0
        for file in args.files:
            steps = replay(Path(file), runtime)
            total += len(steps)
            run_id = steps[0].event.run_id if steps else "-"
            would_block = sum(s.verdict.downgraded_from in ("block", "ask_human") for s in steps)
            print(f"{file}: run {run_id}, {len(steps)} events, {would_block} would-have-blocked")
    finally:
        runtime.store.close()
    print(f"replayed {total} events into {paths.db_path(Path(args.project).resolve())}")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    from adr.record.report import RunNotFound, render_report
    from adr.record.store import RecordStore

    db = paths.db_path(Path(args.project).resolve())
    if not db.exists():
        print(f"adr: no decision record at {db}", file=sys.stderr)
        return 1
    store = RecordStore(db)
    try:
        run_id = args.run_id
        if run_id is None:
            runs = store.list_runs()
            if not runs:
                print("adr: the decision record has no runs", file=sys.stderr)
                return 1
            run_id = runs[-1]["run_id"]
        try:
            report = render_report(store, run_id)
        except RunNotFound:
            print(f"adr: no run {run_id!r} in {db}", file=sys.stderr)
            return 1
    finally:
        store.close()
    if args.output:
        Path(args.output).write_text(report)
        print(f"wrote {args.output}")
    else:
        sys.stdout.write(report)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="adr", description="Agent Decision Runtime")
    sub = parser.add_subparsers(dest="command", required=True)

    def with_project(p: argparse.ArgumentParser, default: str | None = ".") -> None:
        p.add_argument("--project", default=default, help="project directory (default: cwd)")

    p = sub.add_parser("hook", help="handle one harness hook (reads the payload on stdin)")
    p.add_argument(
        "checkpoint",
        choices=["task_start", "pre_action", "post_action", "plan_change", "pre_completion"],
    )
    p.add_argument("--harness", default="claude_code")
    # No default: the hook resolves the project from the environment or payload.
    with_project(p, default=None)
    p.set_defaults(func=cmd_hook)

    p = sub.add_parser("serve", help="run the daemon in the foreground")
    with_project(p)
    p.set_defaults(func=cmd_serve)

    p = sub.add_parser("start", help="start the daemon in the background")
    with_project(p)
    p.add_argument("--quiet", action="store_true")
    p.set_defaults(func=cmd_start)

    p = sub.add_parser("stop", help="stop the daemon")
    with_project(p)
    p.set_defaults(func=cmd_stop)

    p = sub.add_parser("status", help="daemon health, or one run's status")
    p.add_argument("run_id", nargs="?")
    with_project(p)
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("replay", help="replay recorded trajectories (JSONL) at observe level")
    p.add_argument("files", nargs="+")
    with_project(p)
    p.set_defaults(func=cmd_replay)

    p = sub.add_parser("report", help="render one run from the decision record as Markdown")
    p.add_argument("run_id", nargs="?", help="run to report (default: the latest run)")
    p.add_argument("-o", "--output", help="write the report to this file instead of stdout")
    with_project(p)
    p.set_defaults(func=cmd_report)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
