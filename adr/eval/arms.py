"""The benchmark's arms: Claude Code with ADR off, at advise, and at gate, with
the deterministic gate alone, with the decomposer's request claims ("d") beside
the policy's templates, with the critic ("c"), and with the M2 model tiers (T2,
then T3) on top. With T2, new claims also get its relevance check.

An ADR arm loads the plugin from ``plugin/`` and sets its level the way a user
would, in the workspace's ``.adr/adr.yaml``. The off arm loads no plugin at all,
so it pays none of ADR's hook overhead.

ADR-added latency is measured outside ADR: the plugin runs ``adr`` through
``ADR_BIN``, which an ADR arm points at a small wrapper that times every ``adr``
call (hook, daemon start, level) and appends one line per call to a log. That
is the time Claude Code spends waiting on ADR, interpreter start-up included.
"""

from __future__ import annotations

import os
import shlex
import shutil
import sys
from dataclasses import dataclass
from pathlib import Path

from adr import config as cfg
from adr.core import paths
from adr.core.events import Capability
from adr.policy.store import POLICY_ENV

HARNESS = "claude_code"
TIMING_LOG_ENV = "ADR_EVAL_TIMING_LOG"
# Environment that would point ADR somewhere other than the arm says, or switch on
# a model tier: the first paired run measures the deterministic gate alone.
_SCRUBBED_ENV = (
    "ADR_BIN",
    "ADR_PROJECT_DIR",
    "ADR_DECOMPOSER_MODEL",
    "ADR_DECOMPOSER_EFFORT",
    "ADR_JUDGE_MODEL",
    "ADR_JUDGE_EFFORT",
    "ADR_CRITIC_MODEL",
    "ADR_COST_CAP_USD",
    POLICY_ENV,
    TIMING_LOG_ENV,
    "CLAUDE_PROJECT_DIR",
    "CLAUDE_PLUGIN_ROOT",
)


@dataclass(frozen=True)
class Arm:
    name: str
    level: Capability | None  # None: the plugin is not loaded
    # "d": the decomposer's request claims; "c": the critic; "t2", "t3": model tiers.
    tiers: tuple[str, ...] = ()

    @property
    def uses_adr(self) -> bool:
        return self.level is not None


ARMS: dict[str, Arm] = {
    "off": Arm("off", None),
    "observe": Arm("observe", "observe"),
    "advise": Arm("advise", "advise"),
    "gate": Arm("gate", "gate"),
    "advise+t2": Arm("advise+t2", "advise", ("t2",)),
    "gate+t2": Arm("gate+t2", "gate", ("t2",)),
    "advise+t2t3": Arm("advise+t2t3", "advise", ("t2", "t3")),
    "gate+t2t3": Arm("gate+t2t3", "gate", ("t2", "t3")),
    "advise+d": Arm("advise+d", "advise", ("d",)),
    "gate+d": Arm("gate+d", "gate", ("d",)),
    "advise+d+t2": Arm("advise+d+t2", "advise", ("d", "t2")),
    "gate+d+t2": Arm("gate+d+t2", "gate", ("d", "t2")),
    "advise+d+t2t3": Arm("advise+d+t2t3", "advise", ("d", "t2", "t3")),
    "gate+d+t2t3": Arm("gate+d+t2t3", "gate", ("d", "t2", "t3")),
    "advise+d+c": Arm("advise+d+c", "advise", ("d", "c")),
    "gate+d+c": Arm("gate+d+c", "gate", ("d", "c")),
    "advise+d+c+t2": Arm("advise+d+c+t2", "advise", ("d", "c", "t2")),
    "gate+d+c+t2": Arm("gate+d+c+t2", "gate", ("d", "c", "t2")),
    "advise+d+c+t2t3": Arm("advise+d+c+t2t3", "advise", ("d", "c", "t2", "t3")),
    "gate+d+c+t2t3": Arm("gate+d+c+t2t3", "gate", ("d", "c", "t2", "t3")),
}
BASELINE = "off"


def parse_arms(spec: str) -> list[Arm]:
    names = [n.strip() for n in spec.split(",") if n.strip()]
    if not names:
        raise ValueError("no arms given")
    unknown = [n for n in names if n not in ARMS]
    if unknown:
        raise ValueError(f"unknown arm(s): {', '.join(unknown)}; known: {', '.join(ARMS)}")
    if len(set(names)) != len(names):
        raise ValueError(f"arm listed twice in {spec!r}")
    return [ARMS[n] for n in names]


def default_plugin_dir() -> Path:
    """``plugin/`` beside the ``adr`` package, in a source checkout."""
    return Path(__file__).resolve().parents[2] / "plugin"


def real_adr_bin() -> str:
    """The ``adr`` that belongs to this interpreter, so the hooks run the same
    code as the harness."""
    beside = Path(sys.executable).parent / "adr"
    if beside.exists():
        return str(beside)
    found = shutil.which("adr")
    if found is None:
        raise RuntimeError("cannot find the adr command; install adr in this environment")
    return found


def write_timing_wrapper(path: Path, real_adr: str) -> Path:
    """An ``adr`` stand-in that times each call. Perl's start-up happens before
    the clock starts, so the measured time is the adr process alone."""
    real = shlex.quote(real_adr)
    script = f"""#!/bin/sh
# Written by adr eval: runs {real_adr} and logs how long each call took.
if [ -z "${TIMING_LOG_ENV}" ]; then exec {real} "$@"; fi
exec /usr/bin/perl -MTime::HiRes=time -e '
  my $t0 = time;
  my $rc = system(@ARGV);
  my $ms = (time - $t0) * 1000;
  if (open(my $f, ">>", $ENV{{{TIMING_LOG_ENV}}})) {{
    printf $f "%s %s %.1f\\n", $ARGV[1] // "-", $ARGV[2] // "-", $ms;
    close $f;
  }}
  exit($rc == -1 ? 127 : $rc >> 8);
' {real} "$@"
"""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(script)
    path.chmod(0o755)
    return path


def check_tier_models(arms: list[Arm], models: cfg.Config) -> None:
    """Raise if an arm needs a model tier the config doesn't name."""
    for arm in arms:
        if "d" in arm.tiers and models.decomposer is None:
            raise ValueError(f"arm {arm.name} needs a decomposer: adr setup --decomposer-model")
        if "c" in arm.tiers and models.critic is None:
            raise ValueError(f"arm {arm.name} needs a critic: adr setup --critic-model")
        if "t2" in arm.tiers and models.decision is None:
            raise ValueError(f"arm {arm.name} needs a decision model: adr setup --decision-backend")
        if "t3" in arm.tiers and models.judge is None:
            raise ValueError(f"arm {arm.name} needs a judge model: adr setup --judge-model")


def configure_workspace(arm: Arm, workspace: Path, models: cfg.Config | None = None) -> None:
    """Set the arm's level, and the model tiers it uses from ``models``, in the
    workspace's project config, as ``adr setup`` would. The off arm leaves no
    trace of ADR."""
    if arm.level is None:
        return
    adr_dir = paths.adr_dir(workspace)
    adr_dir.mkdir(parents=True, exist_ok=True)
    (adr_dir / ".gitignore").write_text("*\n")
    models = models or cfg.Config()
    cfg.write_file(
        workspace,
        cfg.Config(
            intervention={HARNESS: arm.level},
            decomposer=models.decomposer if "d" in arm.tiers else None,
            critic=models.critic if "c" in arm.tiers else None,
            decision=models.decision if "t2" in arm.tiers else None,
            judge=models.judge if "t3" in arm.tiers else None,
            cost_cap_usd=models.cost_cap_usd if arm.tiers else None,
        ),
    )


def agent_env(
    arm: Arm,
    base: dict[str, str] | None = None,
    *,
    adr_bin: Path | None = None,
    timing_log: Path | None = None,
    extra_path: Path | None = None,
    policy: Path | None = None,
) -> dict[str, str]:
    """The agent's environment. This interpreter's bin directory goes first on
    PATH, so the agent's ``python`` and ``pytest`` are the oracle's. ``policy``
    pins the ADR daemon's policy file; it inherits this environment."""
    env = {
        k: v
        for k, v in (dict(os.environ) if base is None else base).items()
        if k not in _SCRUBBED_ENV
    }
    bindir = str(Path(sys.executable).parent)
    env["PATH"] = os.pathsep.join([bindir, env["PATH"]]) if env.get("PATH") else bindir
    if extra_path is not None:  # a SWE-bench task's `task-env`
        env["PATH"] = os.pathsep.join([str(extra_path), env["PATH"]])
    if arm.uses_adr:
        if adr_bin is not None:
            env["ADR_BIN"] = str(adr_bin)
        if timing_log is not None:
            env[TIMING_LOG_ENV] = str(timing_log)
        if policy is not None:
            env[POLICY_ENV] = str(policy)
    return env
