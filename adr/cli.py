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
        line = default_redactor.dumps({"at": time.time(), **entry}) + "\n"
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
    from adr.record.report import render_report, render_summary, report_ref, write_report
    from adr.record.store import RecordStore

    project = _project_from(args.project, {}).resolve()
    db = paths.db_path(project)
    if not db.exists():
        print(f"adr: no decision record at {db}", file=sys.stderr)
        return 1
    store = RecordStore(db)
    try:
        run_id, message = _resolve_run(store, args.run_id)
        if run_id is None:
            print(f"adr: {message}", file=sys.stderr)
            return 1
        report = render_report(store, run_id)
        if args.summary:
            write_report(store, run_id, paths.adr_dir(project) / "reports")
            report = f"Full report: {report_ref(run_id)}\n\n{render_summary(store, run_id)}\n"
    finally:
        store.close()
    if args.output:
        Path(args.output).write_text(report)
        print(f"wrote {args.output}")
    else:
        sys.stdout.write(report)
    return 0


# --- commands behind the Claude Code plugin's slash commands ------------------
# These read the decision record directly, so they work with the daemon down.
# The plugin passes Claude Code's session id, which is the run id.


def _open_record(project: Path) -> Any:
    """The project's record, or None if nothing has been recorded yet."""
    db = paths.db_path(project)
    if not db.exists():
        return None
    from adr.record.store import RecordStore

    return RecordStore(db)


def _resolve_run(store: Any, run_id: str | None) -> tuple[str | None, str]:
    """The run to show, and a message if there is none. With no id, the run that
    started last. An unexpanded ``${...}`` placeholder counts as no id, for Claude
    Code versions that don't substitute the session id."""
    if run_id and not run_id.startswith("${"):
        if store.get_run(run_id) is None:
            return None, f"ADR has recorded nothing for session {run_id} yet."
        return run_id, ""
    runs = store.list_runs()
    if not runs:
        return None, "ADR has recorded no runs in this project yet."
    return str(runs[-1]["run_id"]), ""


def cmd_accept(args: argparse.Namespace) -> int:
    from adr.record.report import summary_items, write_report

    project = _project_from(args.project, {}).resolve()
    store = _open_record(project)
    if store is None:
        print("ADR has recorded no runs in this project yet.")
        return 1
    try:
        run_id, message = _resolve_run(store, args.run_id)
        if run_id is None:
            print(message)
            return 1
        items = summary_items(store, run_id)
        item = next((i for i in items if str(i["n"]) == str(args.n).strip()), None)
        if item is None:
            print(f"adr: no item {args.n!r} in the Summary of run {run_id} ({len(items)} items).")
            return 1
        store.record_acceptance(run_id, item["claim"]["id"])
        write_report(store, run_id, paths.adr_dir(project) / "reports")
        print(f"Accepted as a trade-off: {item['claim']['text']}")
    finally:
        store.close()
    return 0


def _claim_rows(store: Any, run_id: str) -> list[dict[str, Any]]:
    """The run's required and decomposer claims (not the agent's own), latest
    status first-seen order."""
    rows = []
    for row in store.latest_claims(run_id):
        claim = json.loads(row["claim_json"])
        if claim.get("source") == "agent":
            continue
        rows.append(claim)
    return rows


def cmd_claims(args: argparse.Namespace) -> int:
    project = _project_from(args.project, {}).resolve()
    store = _open_record(project)
    if store is None:
        print("ADR has recorded no runs in this project yet.")
        return 0
    try:
        run_id, message = _resolve_run(store, args.run_id)
        if run_id is None:
            print(message)
            return 0
        run = store.get_run(run_id)
        claims = _claim_rows(store, run_id)
        required = [c for c in claims if c.get("required")]
        settled = sum(c["status"] in ("supported", "waived") for c in required)
        print(f"Run {run_id} (level: {run['capability']})")
        if not claims:
            print("No claims yet: they are made when the task starts.")
            return 0
        print(f"{settled} of {len(required)} required claims supported")
        for c in claims:
            tag = "" if c.get("required") else " (optional)"
            print(f"- [{c['status']}] {c['text']}{tag}")
        unchecked = len(store.unchecked_for_run(run_id))
        if unchecked:
            print(f"{unchecked} events were not checked (daemon down or slow).")
    finally:
        store.close()
    return 0


def cmd_why(args: argparse.Namespace) -> int:
    project = _project_from(args.project, {}).resolve()
    store = _open_record(project)
    if store is None:
        print("ADR has recorded no runs in this project yet.")
        return 0
    try:
        run_id, message = _resolve_run(store, args.run_id)
        if run_id is None:
            print(message)
            return 0
        flagged = [
            v
            for v in store.verdicts_for_run(run_id)
            if v["decision"] != "allow" or v["downgraded_from"]
        ]
        if not flagged:
            print(f"Run {run_id}: ADR has not flagged anything; every check allowed.")
            return 0
        last = flagged[-1]
        verdict = json.loads(last["verdict_json"])
        decision = last["decision"]
        if last["downgraded_from"]:
            decision = f"{decision} (would have been {last['downgraded_from']} at a higher level)"
        claims = {c["id"]: c for c in _claim_rows(store, run_id)}
        print(f"Run {run_id}: last verdict was {decision}")
        for claim_id in verdict.get("claim_ids", []):
            claim = claims.get(claim_id)
            text = f"{claim['text']} [{claim['status']}]" if claim else claim_id
            print(f"Claim: {text}")
        if last["feedback"]:
            print(f"Feedback:\n{last['feedback']}")
        hits = json.loads(last["guardrail_hits_json"] or "[]")
        print("Guardrails: " + (", ".join(hits) if hits else "none hit"))
    finally:
        store.close()
    return 0


def _notify_daemon(project: Path) -> dict[str, Any] | None:
    """Ask the daemon for its health, which makes it reload the config. None if it
    isn't running; it reads the config when it starts."""
    from adr.core import client

    try:
        health = client.request(paths.socket_path(project), "GET", "/health", timeout_s=2)
    except client.DaemonUnavailable:
        return None
    return health if isinstance(health, dict) else None


def cmd_level(args: argparse.Namespace) -> int:
    from adr import config as cfg

    project = _project_from(args.project, {}).resolve()
    try:
        current = cfg.read_file(project)
    except ValueError as exc:
        print(f"adr: {exc}", file=sys.stderr)
        return 1
    if args.level is None:
        print(current.intervention.get(args.harness, "advise"))
        return 0
    levels = {**current.intervention, args.harness: args.level}
    cfg.write_file(project, current.model_copy(update={"intervention": levels}))
    health = _notify_daemon(project)
    if health is None:
        print(f"ADR level for {args.harness}: {args.level} (the daemon reads it when it starts)")
    elif health.get("intervention", {}).get(args.harness) == args.level:
        print(
            f"ADR level for {args.harness}: {args.level}. A higher level applies from the"
            " next event, a lower one from the next session."
        )
    else:
        print(
            f"ADR level for {args.harness} written as {args.level}, but the running daemon"
            " did not pick it up; restart it with `adr stop && adr start`.",
            file=sys.stderr,
        )
        return 1
    return 0


def cmd_setup(args: argparse.Namespace) -> int:
    from adr import config as cfg

    project = _project_from(args.project, {}).resolve()
    try:
        current = cfg.read_file(project)
    except ValueError as exc:
        print(f"adr: {exc}; starting from an empty config", file=sys.stderr)
        current = cfg.Config()
    update: dict[str, Any] = {}
    if args.level is not None:
        update["intervention"] = {**current.intervention, args.harness: args.level}
    for role in ("decomposer", "judge", "critic", "reconciler"):
        spec = getattr(args, f"{role}_model")
        base_url, key_env = getattr(args, f"{role}_base_url"), getattr(args, f"{role}_key_env")
        if spec is not None and spec.lower() in ("", "off", "none"):
            update[role] = None
        elif role == "reconciler" and spec == "decision":
            update[role] = "decision"  # the T2 decision model labels what the agent says
        elif spec is not None or base_url is not None or key_env is not None:
            # Changing one setting keeps the role's others (its gateway, key, limits).
            existing = getattr(current, role)
            role_update = existing.model_dump() if isinstance(existing, cfg.ModelRole) else {}
            role_update.update(
                {
                    k: v
                    for k, v in (
                        ("model", spec),
                        ("effort", args.effort if spec is not None else None),
                        ("base_url", base_url),
                        ("api_key_env", key_env),
                    )
                    if v is not None
                }
            )
            update[role] = role_update
    if args.decision_backend is not None:
        if args.decision_backend in ("off", "none"):
            update["decision"] = None
        else:
            update["decision"] = {
                "backend": args.decision_backend,
                "model": args.decision_model or "",
                "endpoint": args.decision_endpoint,
                "api_key_env": args.decision_key_env,
            }
    if args.cost_cap is not None:
        update["cost_cap_usd"] = args.cost_cap if args.cost_cap > 0 else None
    if not update:
        print(
            current.to_yaml().rstrip()
            if current.model_dump(exclude_none=True, exclude_defaults=True)
            else "(no config yet: all defaults; level advise, model tiers off)"
        )
        return _test_models(project, current) if args.test else 0
    try:
        config = cfg.Config.model_validate({**current.model_dump(), **update})
    except ValueError as exc:
        print(f"adr: {exc}", file=sys.stderr)
        return 1
    from adr.verify.gateway import model_family

    if config.judge is not None and model_family(config.judge.model) == HARNESS_FAMILY.get(
        args.harness
    ):
        print(
            f"adr: warning: the judge ({config.judge.model}) is from the same model family as"
            f" the {args.harness} agent, so it may share the agent's blind spots",
            file=sys.stderr,
        )
    if args.test and _test_models(project, config) != 0:
        print("adr: not saved: a model test call failed", file=sys.stderr)
        return 1
    path = cfg.write_file(project, config)
    print(f"wrote {path}:")
    print(config.to_yaml().rstrip() or "(empty: all defaults)")
    if _notify_daemon(project) is not None:
        # A higher level reloads live; a lower level and a new decomposer apply to new sessions.
        print("The running daemon picked it up; a new decomposer applies to new sessions.")
    return 0


def cmd_label(args: argparse.Namespace) -> int:
    """Blind labelling: show a claim and the evidence a model read, with the
    model's verdict hidden, and record one label per labeller."""
    from adr.record.artifacts import ArtifactStore
    from adr.record.store import RecordStore
    from adr.verify.evidence import Packet
    from adr.verify.labelling import kappa_by_kind, last_verdicts

    project = _project_from(args.project, {}).resolve()
    store = RecordStore(paths.db_path(project))
    artifacts = ArtifactStore(paths.artifacts_dir(project))
    try:
        if args.kappa:
            rows = kappa_by_kind(store)
            if not rows:
                print("No claim has labels from two people yet.")
            for kind, (kappa, n) in sorted(rows.items()):
                print(f"{kind}: kappa {'n/a' if kappa is None else f'{kappa:.2f}'} over {n} claims")
            return 0
        labeller = args.labeller or os.environ.get("USER") or "unknown"
        done = {
            (r["claim_id"], r["evidence_hash"]) for r in store.labels() if r["labeller"] == labeller
        }
        # Each claim's latest packet: the one calibration pairs a label with.
        todo: dict[str, dict[str, Any]] = {}
        for v in last_verdicts(store):
            if v["evidence_hash"]:
                todo[v["claim_id"]] = v
        todo = {c: v for c, v in todo.items() if (c, v["evidence_hash"]) not in done}
        if not todo:
            print(f"Nothing left for {labeller} to label.")
            return 0
        for n, v in enumerate(todo.values(), start=1):
            packet = Packet.from_json(artifacts.get_text(v["evidence_hash"]))
            print(f"\n[{n}/{len(todo)}] {packet.claim}  ({packet.claim_kind})")
            print(f"Question: {packet.question}")
            for item in packet.items:
                print(f"--- {item.label} ---\n{item.text[: args.width]}")
            answer = input("[s]upported / [r]efuted / [u]ncertain / [k] skip / [q]uit: ").strip()
            if answer[:1] == "q":
                break
            label = {"s": "supported", "r": "refuted", "u": "uncertain"}.get(answer[:1])
            if label:
                store.add_label(
                    v["claim_id"], v["run_id"], label, "human", labeller, v["evidence_hash"]
                )
        return 0
    finally:
        store.close()


def cmd_calibrate(args: argparse.Namespace) -> int:
    """Fit calibration from labelled verdicts in the record, plus the judge on
    AgentRewardBench when --arb is given, and from eval runs' outcomes when --runs
    is (revision R5; these override the same model, version and kind), and make
    it current."""
    from adr import config as cfg
    from adr.daemon import _role_model
    from adr.policy.store import load_policy
    from adr.record.store import RecordStore
    from adr.verify.calibration import Calibration
    from adr.verify.judge import PROMPT_VERSION, Judge
    from adr.verify.labelling import (
        calibrate_judge_on_arb,
        calibrate_on_outcomes,
        calibrate_record,
    )

    project = _project_from(args.project, {}).resolve()
    directory = paths.adr_dir(project) / "calibration"
    base = Calibration.load(directory) or Calibration()
    if args.arb:
        config = cfg.load(project)
        model = _role_model(project, config, "judge")
        if model is None:
            print("adr: --arb needs a judge model (adr setup --judge-model ...)", file=sys.stderr)
            return 1
        entry, failed = calibrate_judge_on_arb(
            Judge(model), Path(args.arb), PROMPT_VERSION, limit=args.limit
        )
        base.entries[f"{entry.model}|{entry.version}|{entry.kind}"] = entry
        if failed:
            print(f"adr: the judge failed on {failed} AgentRewardBench questions", file=sys.stderr)
    thresholds: dict[str, tuple[float, float]] = {
        k: (t.supported, t.refuted) for k, t in load_policy().policy.router.thresholds.items()
    }
    store = RecordStore(paths.db_path(project))
    try:
        calibration = calibrate_record(store, thresholds, base)
    finally:
        store.close()
    if args.runs:
        from adr.eval.runner import load_results

        try:
            results = [r for name in args.runs for r in load_results(Path(name))]
        except (OSError, ValueError) as exc:
            print(f"adr calibrate: {exc}", file=sys.stderr)
            return 2
        runs = [
            (paths.db_path(Path(r.run_dir)), r.run_id, r.oracle_passed)
            for r in results
            if r.error is None and r.run_dir
        ]
        calibration = calibrate_on_outcomes(runs, thresholds, calibration)
    if not calibration.entries:
        print("No labelled model verdicts yet: nothing to calibrate.")
        return 0
    path = calibration.save(directory)
    print(f"wrote {path}")
    if _notify_daemon(project) is not None:
        print("The running daemon picked it up.")
    print(
        "| Model | Version | Kind | Method | Fit on | ECE | Supported precision | 95% low | On"
        " | Refuted precision | 95% low | On |"
    )
    print("|---|---|---|---|---|---|---|---|---|---|---|---|")

    def shown(value: float | None, n: int | None = None) -> str:
        if value is None:
            return "-"
        return f"{value:.3f}" + ("" if n is None else f" (n={n})")

    for e in calibration.entries.values():
        print(
            f"| {e.model} | {e.version} | {e.kind} | {e.method} | {e.n}"
            f" | {'-' if e.method == 'outcome' else f'{e.ece:.3f}'}"
            f" | {shown(e.precision, e.supported_n)} | {shown(e.precision_low)}"
            f" | {'yes' if e.enabled else 'no'}"
            f" | {shown(e.refuted_precision, e.refuted_n)} | {shown(e.refuted_precision_low)}"
            f" | {'yes' if e.refuted_enabled else 'no'} |"
        )
    print("A tier settles claims of a kind only where On is yes; elsewhere it advises.")
    return 0


def cmd_models(args: argparse.Namespace) -> int:
    """`adr models bench`: replay recorded evidence packets through each configured
    model tier, uncached, and report latency, cost per claim and abstention."""
    import statistics

    from adr import config as cfg
    from adr.record.artifacts import ArtifactStore
    from adr.record.store import RecordStore
    from adr.verify.decision_models import build_decision_model
    from adr.verify.evidence import Packet
    from adr.verify.gateway import ModelError, model_from_spec
    from adr.verify.judge import Judge

    project = _project_from(args.project, {}).resolve()
    config = cfg.load(project)
    store = RecordStore(paths.db_path(project))
    artifacts = ArtifactStore(paths.artifacts_dir(project))
    try:
        hashes = list(dict.fromkeys(v["evidence_hash"] for v in store.model_verdicts()))
    finally:
        store.close()
    packets = [Packet.from_json(artifacts.get_text(h)) for h in hashes[: args.limit]]
    if not packets:
        print("No recorded evidence packets yet: run some sessions with a model tier on first.")
        return 0
    tiers: list[tuple[str, Any]] = []
    if config.decision is not None:
        tiers.append(("T2", build_decision_model(config.decision)))
    if config.judge is not None:
        j = config.judge
        tiers.append(("T3", Judge(model_from_spec(j.model, j.effort, j.base_url, j.api_key_env))))
    if not tiers:
        print("adr: no model tier is configured", file=sys.stderr)
        return 1
    print("| Tier | Model | Claims | p50 ms | p95 ms | $ per claim | Abstained | Failed |")
    print("|---|---|---|---|---|---|---|---|")
    for tier, model in tiers:
        latencies, costs, abstained, failed = [], [], 0, 0
        for packet in packets:
            try:
                if isinstance(model, Judge):
                    v = model.judge(packet, 60)
                    latency, cost, choice = v.latency_ms, v.cost_usd, v.choice
                else:
                    d = model.decide(packet, 10)
                    latency, cost, choice = d.latency_ms, d.cost_usd, d.choice
            except ModelError:
                failed += 1
                continue
            latencies.append(latency)
            costs.append(cost)
            abstained += choice == "uncertain"
        ok = len(latencies)
        p50 = statistics.median(latencies) if latencies else 0
        p95 = sorted(latencies)[max(0, round(0.95 * ok) - 1)] if latencies else 0
        known = [c for c in costs if c is not None]
        per_claim = "unknown" if not known or len(known) < ok else f"{sum(known) / ok:.5f}"
        print(
            f"| {tier} | {model.name} | {ok} | {p50:.0f} | {p95:.0f} | {per_claim}"
            f" | {abstained}/{ok} | {failed} |"
        )
    return 0


# The model family behind each harness's agent, for the judge's same-family warning.
HARNESS_FAMILY = {"claude_code": "claude"}


def _test_models(project: Path, config: Any) -> int:
    """One small, uncached call per configured model, showing its latency.
    Non-zero if any fails. A cached answer would hide a dead endpoint or key."""
    from adr.verify.decision_models import build_decision_model
    from adr.verify.evidence import EvidenceItem, Packet
    from adr.verify.gateway import ModelError, model_from_spec

    packet = Packet(
        "The test asserts the upload completes",
        "evidence_validity",
        "Does the test assert completion?",
        [EvidenceItem("source", "test", "assert service.status(id) == 'completed'", "h1")],
    )
    ping = {
        "type": "object",
        "properties": {"ok": {"type": "boolean"}},
        "required": ["ok"],
        "additionalProperties": False,
    }
    failed = 0
    for role in ("decomposer", "judge", "critic", "reconciler", "decision"):
        spec = getattr(config, role)
        # A reconciler set to "decision" uses the decision model, which is tested itself.
        if spec is None or spec == "decision":
            continue
        try:
            if role == "decision":
                d = build_decision_model(spec).decide(packet, 10)
                shown = f"{d.latency_ms} ms, p={d.score:.2f}"
            else:
                model = model_from_spec(spec.model, spec.effort, spec.base_url, spec.api_key_env)
                r = model.generate(
                    system='Answer {"ok": true}.',
                    prompt="ping",
                    schema=ping,
                    max_tokens=50,
                    timeout_s=30,
                )
                shown = f"{r.latency_ms} ms"
            print(f"{role}: ok ({shown})")
        except (ModelError, ValueError) as exc:
            failed += 1
            print(f"{role}: FAILED: {exc}")
    return 1 if failed else 0


def cmd_prune(args: argparse.Namespace) -> int:
    """Delete runs older than N days from the record, and the artifacts nothing
    points at any more. Runs with labels are kept."""
    from datetime import UTC, datetime, timedelta

    from adr.record.artifacts import ArtifactStore
    from adr.record.store import RecordStore

    if args.older_than < 1:
        print("adr prune: --older-than must be at least 1 day", file=sys.stderr)
        return 2
    project = _project_from(args.project, {}).resolve()
    db = paths.db_path(project)
    if not db.exists():
        print(f"adr: no decision record at {db}", file=sys.stderr)
        return 1
    cutoff = datetime.now(UTC) - timedelta(days=args.older_than)
    store = RecordStore(db)
    try:
        runs = store.prune_runs(cutoff.isoformat())
        keep = store.referenced_hashes()
        store.vacuum()
    finally:
        store.close()
    files = ArtifactStore(paths.artifacts_dir(project)).prune(keep, cutoff.timestamp())
    print(f"Deleted {len(runs)} runs and {files} artifacts older than {args.older_than} days.")
    return 0


def cmd_eval(args: argparse.Namespace) -> int:
    from adr.eval import summary as eval_summary
    from adr.eval.runner import load_results

    if args.summarize:
        results_path = Path(args.summarize)
        print(eval_summary.render_markdown(load_results(results_path), f"ADR eval: {results_path}"))
        return 0

    from adr import config as cfg
    from adr.eval.agent import AgentAuthError, AgentLimitError, ClaudeCodeAgent
    from adr.eval.arms import check_tier_models, default_plugin_dir, parse_arms
    from adr.eval.runner import EvalSettings, RunResult, run_suite
    from adr.eval.tasks import discover

    # The tier arms' decision model and judge: the project's own config.
    tier_models = cfg.load(_project_from(None, {}).resolve())
    try:
        arms = parse_arms(args.arms)
        tasks = discover(args.suite, args.tasks.split(",") if args.tasks else None)
        check_tier_models(arms, tier_models)
    except ValueError as exc:
        print(f"adr eval: {exc}", file=sys.stderr)
        return 2
    if args.seeds < 1:
        print("adr eval: --seeds must be at least 1", file=sys.stderr)
        return 2
    policy = Path(args.policy).resolve() if args.policy else None
    if policy is not None:
        from pydantic import ValidationError

        from adr.policy.store import load_policy

        try:
            load_policy(policy)  # the daemon would fail open on a bad file, unscored
        except (OSError, ValueError, ValidationError) as exc:
            print(f"adr eval: --policy {policy}: {exc}", file=sys.stderr)
            return 2
    plugin_dir = Path(args.plugin_dir) if args.plugin_dir else default_plugin_dir()
    if any(a.uses_adr for a in arms) and not (plugin_dir / ".claude-plugin").is_dir():
        print(
            f"adr eval: no Claude Code plugin at {plugin_dir}; pass --plugin-dir", file=sys.stderr
        )
        return 2
    stamp = time.strftime("%Y%m%d-%H%M%S")
    out = (
        Path(args.out)
        if args.out
        # Outside the repo: the agent works beside it and must not find earlier results.
        else Path.home()
        / ".cache"
        / "adr"
        / "eval-results"
        / f"{Path(args.suite).name}-{stamp}.jsonl"
    )
    settings = EvalSettings(
        out=out.resolve(),
        plugin_dir=plugin_dir.resolve(),
        model=args.model,
        keep_workspaces=args.keep_workspaces,
        tier_models=tier_models,
        policy=policy,
    )
    agent = ClaudeCodeAgent(
        claude_bin=args.claude_bin, model=args.model, max_budget_usd=args.max_budget_usd
    )
    total = len(tasks) * args.seeds * len(arms)
    done = 0

    def progress(r: RunResult) -> None:
        nonlocal done
        done += 1
        outcome = r.error or ("pass" if r.oracle_passed else "fail")
        adr = f", adr {r.adr_added_ms:.0f} ms, {r.blocks} block(s)" if r.adr_calls else ""
        print(
            f"[{done}/{total}] {r.task} seed {r.seed} {r.arm}: {outcome}"
            f" ({r.wall_s:.0f}s{adr}) run {r.run_id}",
            file=sys.stderr,
        )

    try:
        results = run_suite(tasks, arms, args.seeds, agent, settings, on_result=progress)
    except AgentLimitError as exc:
        print(
            f"adr eval: Claude Code hit a usage or rate limit ({exc}). Rerun once it"
            f" resets. Runs so far are in {settings.out}; none were scored as failures.",
            file=sys.stderr,
        )
        return 3
    except AgentAuthError as exc:
        print(
            f"adr eval: Claude Code could not authenticate ({exc}). Sign in again with"
            " `claude` then /login, and rerun. Runs so far are in"
            f" {settings.out}; none were scored as failures.",
            file=sys.stderr,
        )
        return 3
    markdown = eval_summary.render_markdown(results, f"ADR eval: {Path(args.suite).name}")
    md_path = settings.out.with_suffix(".md")
    md_path.write_text(markdown)
    print(markdown)
    print(f"wrote {settings.out} and {md_path}", file=sys.stderr)
    return 0


def cmd_learn(args: argparse.Namespace) -> int:
    """`adr learn mine`: recurring failures across eval results, by template key.
    `adr learn cases`: turn eval results into regression cases. `adr learn regress`:
    replay the cases under a candidate policy and its parent. `adr learn propose`:
    a model drafts a candidate policy for one mined pattern. `adr learn try`: the
    regression suite, then paired eval runs on tuning and validation tasks."""
    from pydantic import ValidationError

    from adr.eval import regression
    from adr.eval.runner import load_results
    from adr.policy.learner.mine import mine, render_markdown
    from adr.policy.store import DEFAULT_POLICY_PATH, load_policy

    if args.action in ("keep", "reject", "status"):
        return _learn_decide(args)
    if not args.paths:
        print(f"adr learn {args.action}: give at least one path", file=sys.stderr)
        return 2
    if args.action == "try":
        return _learn_try(args)
    if args.action == "regress":
        cases = regression.load(Path(args.paths[0]))
        try:
            parent = load_policy(Path(args.parent) if args.parent else DEFAULT_POLICY_PATH)
            candidate = load_policy(Path(args.policy)) if args.policy else parent
        except (OSError, ValueError, ValidationError) as exc:
            print(f"adr learn: {exc}", file=sys.stderr)
            return 2
        base = regression.run_suite(cases, parent)
        new = base if candidate is parent else regression.run_suite(cases, candidate)
        lost = regression.regressions(new, base)
        print(
            f"{len(cases)} cases: parent passes {len(cases) - len(base.failed)},"
            f" candidate passes {len(cases) - len(new.failed)}"
        )
        print(f"fixed: {len(regression.regressions(base, new))}, regressed: {len(lost)}")
        for cid in lost:
            print(f"  regressed {cid}")
        return 1 if lost else 0

    results = []
    for name in args.paths:
        try:
            results += load_results(Path(name))
        except (OSError, ValueError) as exc:
            print(f"adr learn: {name}: {exc}", file=sys.stderr)
            return 2
    if args.action == "propose":
        return _learn_propose(args, results)
    if args.action == "run":
        return _learn_run(args, results)
    if args.action == "cases":
        if not args.into:
            print("adr learn cases: --into DIR is required", file=sys.stderr)
            return 2
        cases = [c for r in results for c in regression.extract(r)]
        written = regression.save(cases, Path(args.into))
        print(f"{len(cases)} cases from {len(results)} runs; {len(written)} new in {args.into}")
        return 0
    print(render_markdown(mine(results)))
    return 0


def _learn_decide(args: argparse.Namespace) -> int:
    """`adr learn keep | reject CANDIDATE`, and `adr learn status`."""
    from pydantic import ValidationError

    from adr.policy.learner import keep
    from adr.policy.store import DEFAULT_POLICY_PATH
    from adr.record.store import RecordStore

    project = _project_from(args.project, {}).resolve()
    learn_dir = Path(args.into) if args.into else paths.adr_dir(project) / "learn"
    target = Path(args.to) if args.to else DEFAULT_POLICY_PATH
    try:
        if args.action == "status":
            print(keep.status(learn_dir, target))
            return 0
        if len(args.paths) != 1:
            print(f"adr learn {args.action}: give one candidate policy file", file=sys.stderr)
            return 2
        candidate = Path(args.paths[0])
        if args.action == "reject":
            label = keep.reject(candidate, learn_dir, args.reason or "")
            print(f"rejected {label}: it won't be proposed again")
            return 0
        store = RecordStore(paths.db_path(project))
        try:
            label = keep.keep(candidate, target, learn_dir, store, force=args.force)
        finally:
            store.close()
    except (OSError, ValueError, ValidationError, keep.KeepError) as exc:
        print(f"adr learn {args.action}: {exc}", file=sys.stderr)
        return 1
    print(f"kept {label} as {target}. Review and commit the change; reverting it rolls back.")
    return 0


def _trial_setup(args: argparse.Namespace, project: Path, learn_dir: Path) -> Any:
    """(TrialSetup, tuning tasks, validation tasks) for try and run, or an exit code."""
    from pydantic import ValidationError

    from adr import config as cfg
    from adr.eval.agent import ClaudeCodeAgent
    from adr.eval.arms import check_tier_models, default_plugin_dir, parse_arms
    from adr.eval.runner import EvalSettings
    from adr.eval.tasks import discover
    from adr.policy.learner import trial

    if not args.cases:
        print(
            f"adr learn {args.action}: --cases DIR is required (it may be empty)", file=sys.stderr
        )
        return 2
    tier_models = cfg.load(project)
    try:
        [arm] = parse_arms(args.arm)
        if not arm.uses_adr:
            raise ValueError(f"arm {arm.name} doesn't run ADR")
        check_tier_models([arm], tier_models)
        tuning, validation = discover(args.tuning), discover(args.validation)
    except (OSError, ValueError, ValidationError) as exc:
        print(f"adr learn: {exc}", file=sys.stderr)
        return 2
    setup = trial.TrialSetup(
        agent=ClaudeCodeAgent(
            claude_bin=args.claude_bin, model=args.agent_model, max_budget_usd=args.max_budget_usd
        ),
        settings=EvalSettings(
            out=learn_dir / "unused.jsonl",
            plugin_dir=default_plugin_dir().resolve(),
            model=args.agent_model,
            tier_models=tier_models,
        ),
        arm=arm,
        learn_dir=learn_dir.resolve(),
        on_result=lambda r: print(
            f"{r.task} {r.policy_version}: {r.error or ('pass' if r.oracle_passed else 'fail')}",
            file=sys.stderr,
        ),
    )
    return setup, tuning, validation


def _bounds(args: argparse.Namespace) -> Any:
    from adr.policy.learner import trial

    return trial.Bounds(args.max_false_rise, args.max_cost_ratio, args.max_success_loss)


def _learn_try(args: argparse.Namespace) -> int:
    from pydantic import ValidationError

    from adr.eval import regression
    from adr.eval.agent import AgentAuthError, AgentLimitError
    from adr.policy.learner import trial
    from adr.policy.store import DEFAULT_POLICY_PATH, load_policy

    project = _project_from(args.project, {}).resolve()
    candidate = Path(args.paths[0]).resolve()
    parent = Path(args.parent).resolve() if args.parent else DEFAULT_POLICY_PATH
    try:
        load_policy(candidate), load_policy(parent)
    except (OSError, ValueError, ValidationError) as exc:
        print(f"adr learn: {exc}", file=sys.stderr)
        return 2
    learn_dir = Path(args.into) if args.into else paths.adr_dir(project) / "learn"
    built = _trial_setup(args, project, learn_dir)
    if isinstance(built, int):
        return built
    setup, tuning, validation = built
    try:
        report = trial.try_candidate(
            candidate,
            parent,
            regression.load(Path(args.cases)),
            tuning,
            validation,
            setup,
            _bounds(args),
        )
    except (AgentAuthError, AgentLimitError) as exc:
        print(f"adr learn: Claude Code stopped: {exc}. Rerun; cached parent runs are kept.")
        return 3
    print(report.to_json())
    print(f"{report.decision}: {'; '.join(report.reasons) or 'every bar cleared'}")
    return 0 if report.decision == "adopt" else 1


def _proposer_model(args: argparse.Namespace, project: Path) -> Any:
    """The model that drafts candidates (--model, else the decomposer's), or an exit code."""
    from adr import config as cfg
    from adr.verify.gateway import model_from_spec

    role = cfg.load(project).decomposer
    spec = args.model or (role.model if role else None)
    if spec is None:
        print("adr learn: no model: pass --model or set a decomposer", file=sys.stderr)
        return 2
    # --model is a plain provider:model; otherwise the decomposer's gateway and key.
    gateway = role if role is not None and not args.model else None
    try:
        return model_from_spec(
            spec,
            args.effort or (role.effort if role else "low"),
            gateway.base_url if gateway else None,
            gateway.api_key_env if gateway else None,
        )
    except ValueError as exc:
        print(f"adr learn: {exc}", file=sys.stderr)
        return 2


def _learn_propose(args: argparse.Namespace, results: list[Any]) -> int:
    from adr.policy.learner import propose as proposer
    from adr.policy.learner.mine import mine
    from adr.policy.store import DEFAULT_POLICY_PATH

    project = _project_from(args.project, {}).resolve()
    patterns = mine(results)
    if not patterns:
        print("No recurring failures to propose a change for.")
        return 0
    if not 1 <= args.pattern <= len(patterns):
        print(f"adr learn: --pattern must be 1 to {len(patterns)}", file=sys.stderr)
        return 2
    pattern = patterns[args.pattern - 1]
    model = _proposer_model(args, project)
    if isinstance(model, int):
        return model
    learn_dir = Path(args.into) if args.into else paths.adr_dir(project) / "learn"
    parent_path = Path(args.policy) if args.policy else DEFAULT_POLICY_PATH
    try:
        proposal = proposer.propose(
            pattern, parent_path.read_text(), model, results, proposer.rejected(learn_dir)
        )
    except (OSError, proposer.ProposalError) as exc:
        print(f"adr learn: {exc}", file=sys.stderr)
        return 1
    path = proposal.save(learn_dir / "proposals")
    print(f"Pattern: {pattern.kind} on {pattern.key} ({pattern.count} runs)")
    print(f"Rationale: {proposal.rationale}")
    print(proposal.diff)
    print(f"wrote {path} (fingerprint {proposal.fingerprint[:16]})")
    return 0


def _learn_run(args: argparse.Namespace, results: list[Any]) -> int:
    from pydantic import ValidationError

    from adr.eval.agent import AgentAuthError, AgentLimitError
    from adr.policy.learner import cycle
    from adr.policy.store import DEFAULT_POLICY_PATH, load_policy

    if args.max_spend_usd is None or args.max_spend_usd <= 0:
        print("adr learn run: --max-spend-usd is required and must be above 0", file=sys.stderr)
        return 2
    project = _project_from(args.project, {}).resolve()
    parent = Path(args.parent).resolve() if args.parent else DEFAULT_POLICY_PATH
    try:
        load_policy(parent)
    except (OSError, ValueError, ValidationError) as exc:
        print(f"adr learn: {exc}", file=sys.stderr)
        return 2
    learn_dir = Path(args.into) if args.into else paths.adr_dir(project) / "learn"
    built = _trial_setup(args, project, learn_dir)
    if isinstance(built, int):
        return built
    model = _proposer_model(args, project)
    if isinstance(model, int):
        return model
    setup, tuning, validation = built
    try:
        report = cycle.run_cycle(
            results,
            Path(args.cases),
            parent,
            model,
            setup,
            tuning,
            validation,
            args.max_spend_usd,
            args.candidates,
            _bounds(args),
        )
    except (AgentAuthError, AgentLimitError) as exc:
        print(f"adr learn: Claude Code stopped: {exc}. Rerun; cached parent runs are kept.")
        return 3
    print(cycle.render(report))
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

    levels = ["observe", "advise", "gate", "ask_human"]

    p = sub.add_parser("claims", help="one run's claims and their status (default: latest run)")
    p.add_argument("run_id", nargs="?")
    with_project(p, default=None)
    p.set_defaults(func=cmd_claims)

    p = sub.add_parser(
        "accept", help="accept an unsupported claim as a trade-off, by its number in the report"
    )
    p.add_argument("n", help="the claim's number in the report's Summary")
    p.add_argument("--run", dest="run_id", help="run to accept it in (default: the latest run)")
    with_project(p, default=None)
    p.set_defaults(func=cmd_accept)

    p = sub.add_parser("why", help="the last verdict that was not a plain allow, and why")
    p.add_argument("run_id", nargs="?")
    with_project(p, default=None)
    p.set_defaults(func=cmd_why)

    p = sub.add_parser("level", help="show or set the intervention level (raising it applies live)")
    p.add_argument("level", nargs="?", choices=levels)
    p.add_argument("--harness", default="claude_code")
    with_project(p, default=None)
    p.set_defaults(func=cmd_level)

    p = sub.add_parser("setup", help="write the project config (.adr/adr.yaml)")
    p.add_argument("--level", choices=levels)
    p.add_argument("--harness", default="claude_code")
    for role, what in (
        ("decomposer", "turns each request into claims"),
        ("judge", "the T3 judge"),
        ("critic", "the critic, which challenges the claims"),
        ("reconciler", "the reconciler, which labels what the agent says"),
    ):
        p.add_argument(
            f"--{role}-model",
            help=f"{what}: anthropic:<id> or openai:<id>, or off"
            + (", or decision (use the decision model)" if role == "reconciler" else ""),
        )
    for role in ("decomposer", "judge", "critic", "reconciler"):
        p.add_argument(f"--{role}-base-url", help=f"an OpenAI-compatible API for the {role}")
        p.add_argument(f"--{role}-key-env", help=f"the env var holding the {role}'s API key")
    p.add_argument("--effort", default="low", help="effort for the models set here (default: low)")
    p.add_argument(
        "--decision-backend",
        choices=["llm_fallback", "jev", "openai_decisions", "off"],
        help="the T2 decision model",
    )
    p.add_argument("--decision-model", help="llm_fallback: provider:model; vendors: model id")
    p.add_argument("--decision-endpoint", help="the decision API's base URL (needed for jev)")
    p.add_argument("--decision-key-env", help="the env var holding the decision API key")
    p.add_argument("--cost-cap", type=float, help="per-run cost cap in USD; 0 removes it")
    p.add_argument("--test", action="store_true", help="one test call per model before saving")
    with_project(p, default=None)
    p.set_defaults(func=cmd_setup)

    p = sub.add_parser("replay", help="replay recorded trajectories (JSONL) at observe level")
    p.add_argument("files", nargs="+")
    with_project(p)
    p.set_defaults(func=cmd_replay)

    p = sub.add_parser("report", help="render one run from the decision record as Markdown")
    p.add_argument("run_id", nargs="?", help="run to report (default: the latest run)")
    p.add_argument("-o", "--output", help="write the report to this file instead of stdout")
    p.add_argument(
        "--summary",
        action="store_true",
        help="write the report to .adr/reports and print its path and Summary only",
    )
    with_project(p, default=None)
    p.set_defaults(func=cmd_report)

    p = sub.add_parser("label", help="label model-checked claims blind, or report agreement")
    p.add_argument("--labeller", help="your name (default: $USER)")
    p.add_argument("--kappa", action="store_true", help="Cohen's kappa per claim kind")
    p.add_argument("--width", type=int, default=3000, help="characters shown per evidence item")
    with_project(p, default=None)
    p.set_defaults(func=cmd_label)

    p = sub.add_parser("calibrate", help="fit the model tiers' calibration from labels")
    p.add_argument("--arb", help="a local AgentRewardBench download, to calibrate the judge")
    p.add_argument("--limit", type=int, help="at most this many AgentRewardBench questions")
    p.add_argument(
        "--runs",
        nargs="+",
        help="adr eval results (JSONL): calibrate on what each model's verdicts would have"
        " decided, judged by the hidden tests",
    )
    with_project(p, default=None)
    p.set_defaults(func=cmd_calibrate)

    p = sub.add_parser("models", help="measure the configured model tiers")
    p.add_argument("action", choices=["bench"])
    p.add_argument("--limit", type=int, default=50, help="recorded claims to replay")
    with_project(p, default=None)
    p.set_defaults(func=cmd_models)

    p = sub.add_parser("prune", help="delete old runs and unused artifacts from the record")
    p.add_argument("--older-than", type=int, required=True, help="days; runs with labels stay")
    with_project(p, default=None)
    p.set_defaults(func=cmd_prune)

    p = sub.add_parser("eval", help="run benchmark tasks with ADR off, at advise and at gate")
    p.add_argument("--suite", default="coding", help="suite under adr/eval/tasks, or a path")
    p.add_argument("--arms", default="off,advise,gate", help="comma-separated arms")
    p.add_argument("--seeds", type=int, default=1, help="repetitions per task and arm")
    p.add_argument("--tasks", help="comma-separated task names (default: the whole suite)")
    p.add_argument(
        "--out",
        help="results JSONL (default: ~/.cache/adr/eval-results/<suite>-<time>.jsonl)",
    )
    p.add_argument("--model", help="Claude Code model for every arm (default: its own default)")
    p.add_argument("--max-budget-usd", type=float, help="per-run spend cap passed to claude")
    p.add_argument("--claude-bin", default="claude", help="the claude executable")
    p.add_argument("--plugin-dir", help="the ADR plugin (default: plugin/ in this checkout)")
    p.add_argument("--keep-workspaces", action="store_true", help="keep each run's workspace")
    p.add_argument("--policy", help="policy file for the ADR arms (default: the packaged one)")
    p.add_argument("--summarize", metavar="RESULTS", help="only render a results file's summary")
    p.set_defaults(func=cmd_eval)

    p = sub.add_parser("learn", help="the learning loop: mine failures, keep regression cases")
    p.add_argument(
        "action",
        choices=["mine", "cases", "regress", "propose", "try", "run", "keep", "reject", "status"],
    )
    p.add_argument(
        "paths",
        nargs="*",
        help="mine, cases, propose, run: adr eval results (JSONL); regress: the cases dir;"
        " try, keep, reject: the candidate policy file",
    )
    p.add_argument("--to", help="keep, status: the policy file to replace (default: the packaged)")
    p.add_argument("--reason", help="reject: why, for the log")
    p.add_argument("--force", action="store_true", help="keep without an adopting trial")
    p.add_argument("--max-spend-usd", type=float, help="run: the cycle's spend cap (required)")
    p.add_argument("--candidates", type=int, default=5, help="run: patterns to propose for")
    p.add_argument(
        "--into", help="cases: the regression cases dir; propose, try, keep, reject: the learn dir"
    )
    p.add_argument("--policy", help="regress: the candidate; propose: the parent policy file")
    p.add_argument("--pattern", type=int, default=1, help="propose: which mined pattern (1 = top)")
    p.add_argument("--model", help="propose, run: provider:model (default: the decomposer's)")
    p.add_argument("--effort", help="propose: the model's effort")
    p.add_argument(
        "--parent", help="regress, try, run: the policy it replaces (default: the packaged one)"
    )
    p.add_argument("--cases", help="try, run: the regression cases dir")
    p.add_argument("--arm", default="gate", help="try: the eval arm both policies run in")
    p.add_argument("--tuning", default="swebench-pro:tuning", help="try: the tuning suite")
    p.add_argument(
        "--validation", default="swebench-pro:validation", help="try: the validation suite"
    )
    p.add_argument("--agent-model", help="try: Claude Code's model (default: its own)")
    p.add_argument("--max-budget-usd", type=float, help="try: per-run spend cap passed to claude")
    p.add_argument("--claude-bin", default="claude", help="try: the claude executable")
    p.add_argument(
        "--max-false-rise",
        type=float,
        default=0.0,
        help="try: false-intervention rate rise allowed",
    )
    p.add_argument(
        "--max-cost-ratio", type=float, default=1.1, help="try: cost per run, candidate/parent"
    )
    p.add_argument(
        "--max-success-loss",
        type=float,
        default=0.1,
        help="try: how far below 0 the success interval may reach for a false-intervention fix",
    )
    with_project(p, default=None)
    p.set_defaults(func=cmd_learn)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    sys.exit(main())
