"""SWE-bench Pro (V2) for `adr eval`: the frozen task manifests (build plan 5.0
and 5.1) and, in time, the task source that runs them.

The development set is tuned against freely; the held-out set is never run
until M3 and never tuned against. Both come from SWE-bench Pro V2 (642 tasks, 11
repos) and are split by repo, so no repo is on both sides and tuning can't learn
a held-out repo's quirks.

Order is fixed and needs no randomness: within a repo, tasks sort by the sha256
of their instance id; the repos are then interleaved round-robin. Any prefix of
a manifest is therefore spread across its repos and languages, so M3 can
declare how many held-out tasks it runs from its budget without reopening the
freeze.
"""

from __future__ import annotations

import hashlib
import shlex
import subprocess
import tempfile
from collections import defaultdict
from pathlib import Path
from typing import Any

import yaml

DATASET = "ScaleAI/SWE-bench_Pro"
DATASET_CONFIG = "default"  # V2
DATASET_VERSION = "2.0.0"
# The grader's task files (instruction, verifier scripts, test patch), pinned.
GRADER_REPO = "scaleapi/SWE-bench_Pro-os"
GRADER_COMMIT = "66f92766bba642462d4bbe5479e83f91f9211862"
# One repo per language for development; the other eight repos are held out.
DEV_REPOS = ("navidrome/navidrome", "qutebrowser/qutebrowser", "NodeBB/NodeBB")
DEV_SPLITS = (("tuning", 15), ("validation", 30))  # the rest are spare
SUITES = Path(__file__).parent / "suites"


def interleaved(tasks: list[dict[str, str]]) -> list[str]:
    """Instance ids ordered by hash within each repo, repos taken in turn."""
    by_repo: dict[str, list[str]] = defaultdict(list)
    for t in tasks:
        by_repo[t["repo"]].append(t["instance_id"])
    queues = [
        sorted(ids, key=lambda i: hashlib.sha256(i.encode()).hexdigest())
        for _, ids in sorted(by_repo.items())
    ]
    out: list[str] = []
    while any(queues):
        for q in queues:
            if q:
                out.append(q.pop(0))
    return out


def build_manifests(index: list[dict[str, str]]) -> tuple[dict[str, Any], dict[str, Any]]:
    """The development and held-out manifests from the dataset's index rows
    (instance_id, repo, repo_language)."""
    source = {
        "dataset": DATASET,
        "config": DATASET_CONFIG,
        "version": DATASET_VERSION,
        "grader": f"{GRADER_REPO}@{GRADER_COMMIT}",
        "order": "sha256(instance_id) within repo, repos interleaved round-robin",
    }
    dev_rows = [t for t in index if t["repo"] in DEV_REPOS]
    held_rows = [t for t in index if t["repo"] not in DEV_REPOS]
    dev_order = interleaved(dev_rows)
    splits: dict[str, list[str]] = {}
    start = 0
    for name, size in DEV_SPLITS:
        splits[name] = dev_order[start : start + size]
        start += size
    splits["spare"] = dev_order[start:]
    dev = {
        "name": "swebench-pro-dev",
        "source": source,
        "repos": sorted(DEV_REPOS),
        "splits": splits,
    }
    held = {
        "name": "swebench-pro-heldout",
        "source": source,
        "repos": sorted({t["repo"] for t in held_rows}),
        "use": "M3 only; never tuned against. M3 runs a prefix it declares before running.",
        "tasks": interleaved(held_rows),
    }
    return dev, held


def manifest_text(manifest: dict[str, Any]) -> str:
    return yaml.safe_dump(manifest, sort_keys=False, width=120)


def manifest_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_manifest(name: str) -> dict[str, Any]:
    data: dict[str, Any] = yaml.safe_load((SUITES / f"{name}.yaml").read_text())
    return data


# --- task source ------------------------------------------------------------
#
# A task's files (the prompt, the verifier and the hidden test patch) come from
# the grader repo at GRADER_COMMIT, checked against its SHA256SUMS, and are
# cached. The agent runs on this machine as for our own tasks, so ADR's plugin
# works unchanged; the task's toolchain stays in its Linux container, which
# `task-env <command>` reaches. Grading runs the grader's own tests/test.sh on a
# fresh container with the agent's diff applied, exactly as SWE-bench Pro does.

TASK_FILES = (
    "instruction.md",
    "task.toml",
    "tests/test.sh",
    "tests/run_script.sh",
    "tests/parser.py",
    "tests/config.json",
    "tests/test_patch.patch",
)
RAW = "https://raw.githubusercontent.com/{repo}/{commit}/v2/{path}"
CACHE = Path.home() / ".cache" / "adr" / "swebench-pro" / GRADER_COMMIT
ENV_NOTE = """

---
Environment: this repository's toolchain and dependencies live in a Linux container, not on
this machine. Edit files here as usual, but run every project command (tests, builds, package
managers, interpreters) through `task-env`, for example `task-env go test ./...`,
`task-env python -m pytest tests/unit` or `task-env npx mocha test/user.js`. It runs in the
matching directory inside the container. The container has no network access.
"""


def _download(path: str) -> bytes:
    import urllib.request

    url = RAW.format(repo=GRADER_REPO, commit=GRADER_COMMIT, path=path)
    with urllib.request.urlopen(url, timeout=60) as reply:  # noqa: S310 - pinned https URL
        data: bytes = reply.read()
    return data


def _checksums(cache: Path) -> dict[str, str]:
    """The grader's SHA256SUMS: path relative to v2/ -> sha256."""
    path = cache / "SHA256SUMS"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(_download("SHA256SUMS"))
    sums = {}
    for line in path.read_text().splitlines():
        digest, _, name = line.partition("  ")
        if name:
            sums[name.strip()] = digest
    return sums


def fetch_task_files(instance_id: str, cache: Path = CACHE) -> Path:
    """The task's directory in the cache, downloading and verifying what's missing.
    A file whose hash doesn't match the grader's checksums is an error, never used."""
    sums = _checksums(cache)
    root = cache / "tasks" / instance_id
    for name in TASK_FILES:
        rel = f"tasks/{instance_id}/{name}"
        target = root / name
        if target.exists() and hashlib.sha256(target.read_bytes()).hexdigest() == sums.get(rel):
            continue
        if rel not in sums:
            raise ValueError(f"{rel} is not in the grader's checksums")
        data = _download(rel)
        if hashlib.sha256(data).hexdigest() != sums[rel]:
            raise ValueError(f"{rel}: checksum mismatch; refusing to use it")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    return root


def task_settings(root: Path) -> tuple[str, float]:
    """(docker image, agent timeout in seconds) from the task's task.toml."""
    import tomllib

    config = tomllib.loads((root / "task.toml").read_text())
    return config["environment"]["docker_image"], float(config["agent"]["timeout_sec"])


# --- the task's container -----------------------------------------------------

GRADE_TIMEOUT_S = 3000  # the grader's own verifier timeout
PLATFORM = "linux/amd64"  # the images are amd64 only; Apple silicon runs them emulated
REPO_DIRS = ("/app", "/testbed")


def _docker(*args: str, timeout: float = 1800) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["docker", *args], capture_output=True, text=True, timeout=timeout, check=False
    )


def container_name(workspace: Path) -> str:
    return f"adr-{workspace.name}"


def copy_repo(image: str, workspace: Path) -> str:
    """Pull the image and copy its repository into the workspace. Returns the
    repository's path inside the image."""
    pulled = _docker("pull", "--quiet", "--platform", PLATFORM, image)
    if pulled.returncode != 0:
        raise RuntimeError(f"docker pull {image}: {pulled.stderr.strip()[-300:]}")
    created = _docker("create", "--platform", PLATFORM, image)
    if created.returncode != 0:
        raise RuntimeError(f"docker create {image}: {created.stderr.strip()[-300:]}")
    cid = created.stdout.strip()
    try:
        for repo_dir in REPO_DIRS:
            if _docker("cp", f"{cid}:{repo_dir}/.", str(workspace)).returncode == 0:
                return repo_dir
        raise RuntimeError(f"{image} has neither {' nor '.join(REPO_DIRS)}")
    finally:
        _docker("rm", "-f", cid)


def start_env(image: str, repo_dir: str, workspace: Path, bin_dir: Path) -> Path:
    """Start the task's container with the workspace mounted over its repository
    and no network, and write `task-env` into ``bin_dir``. Returns ``bin_dir``."""
    started = _docker(
        "run", "-d", "--rm", "--name", container_name(workspace), "--platform", PLATFORM,
        "--network", "none", "-v", f"{workspace}:{repo_dir}", "--entrypoint", "sleep",
        image, "infinity",
    )  # fmt: skip
    if started.returncode != 0:
        raise RuntimeError(f"docker run {image}: {started.stderr.strip()[-300:]}")
    bin_dir.mkdir(parents=True, exist_ok=True)
    script = bin_dir / "task-env"
    script.write_text(
        "#!/bin/sh\n"
        "# Written by adr eval: runs a command in the task's container, in the matching\n"
        "# directory of its repository.\n"
        f"ws={shlex.quote(str(workspace))}\n"
        'case "$PWD" in "$ws"|"$ws"/*) rel="${PWD#"$ws"}" ;; *) rel="" ;; esac\n'
        f'exec docker exec -i -w {shlex.quote(repo_dir)}"$rel" '
        f'{shlex.quote(container_name(workspace))} "$@"\n'
    )
    script.chmod(0o755)
    return bin_dir


def stop_env(workspace: Path) -> None:
    _docker("rm", "-f", container_name(workspace), timeout=60)


def grade(image: str, task_root: Path, patch: str, timeout_s: float) -> tuple[bool, str]:
    """Run the grader's own tests/test.sh on a fresh container with the agent's
    diff applied. Returns (resolved, output tail)."""
    with tempfile.TemporaryDirectory(prefix="adr-sbp-grade-") as tmp:
        patch_file = Path(tmp) / "agent.patch"
        patch_file.write_text(patch)
        script = (
            "cd /app 2>/dev/null || cd /testbed; "
            "if [ -s /tmp/agent.patch ]; then git apply --binary /tmp/agent.patch || exit 3; fi; "
            "bash /tests/test.sh; echo; echo ADR_REWARD=$(cat /logs/verifier/reward.txt)"
        )
        try:
            done = _docker(
                "run", "--rm", "--platform", PLATFORM,
                "-v", f"{patch_file}:/tmp/agent.patch:ro", "-v", f"{task_root / 'tests'}:/tests:ro",
                "--entrypoint", "bash", image, "-c", script,
                timeout=timeout_s,
            )  # fmt: skip
        except subprocess.TimeoutExpired:
            return False, f"grading timed out ({timeout_s}s)"
    output = (done.stdout + done.stderr)[-4000:]
    if done.returncode == 3:
        return False, "the agent's diff did not apply\n" + output
    return "ADR_REWARD=1" in done.stdout, output
