"""The check catalog: every kind of check ADR can evaluate, with typed parameters.

Policy templates and the decomposer only pick checks from here and fill in their
parameters; neither can add check code. A new kind is code someone writes and
reviews. Each kind says who runs it:

- ``ledger``: settled from evidence already recorded. When the evidence isn't
  there, the check goes to the agent as a required check (only the agent acts).
- ``adr``: ADR evaluates it now, by reading files or running an allow-listed
  read-only command in the workdir.
- ``model``: a model tier reads an evidence packet and answers: ``decide`` is the
  T2 decision model, ``judge`` the T3 judge. The router runs these, at
  pre-completion only, within the run's budget (adr/verify/router.py).

Parameter values may be slots, ``{"slot": "<name>"}``, filled from the run's
evidence at evaluation time (see SLOTS). An unfilled slot leaves the check
uncertain, never refuted.
"""

from __future__ import annotations

import fnmatch
import hashlib
import re
import subprocess
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from adr.core.claims import EvidenceRef
from adr.core.verdict import CheckSpec
from adr.verify.deterministic import rules
from adr.verify.deterministic.ledger import ActionRecord, Ledger
from adr.verify.deterministic.rules import RuleResult, matches_test
from adr.verify.deterministic.runner import NotAllowed, run_read_only
from adr.verify.evidence import validate_selector

_MAX_READ_BYTES = 2_000_000


@dataclass
class CheckContext:
    ledger: Ledger
    workdir: Path | None = None
    agent_message: str | None = None
    # Stores text as an artifact and returns its hash, so ADR-run checks leave
    # evidence that can be replayed.
    store_artifact: Callable[[str], str] | None = None
    read_artifact: Callable[[str], str] | None = None
    request: str | None = None  # the task request, for evidence packets
    pending_action: str | None = None  # at pre_action: the action about to run
    base_commit: str | None = None  # the commit the run started from, for diffs

    def artifact(self, text: str) -> str:
        return self.store_artifact(text) if self.store_artifact else "unstored"


class _Params(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TestParams(_Params):
    test: str | None = None


class NoParams(_Params):
    pass


class PathParams(_Params):
    path: str


class FileContainsParams(_Params):
    path: str
    pattern: str  # a regular expression
    expect: bool = True  # False: the pattern must be absent


# shortcut: a nested quantifier such as (a+)+ is rejected as a whole, which also drops
# a few harmless patterns; the stdlib re has no timeout, so upgrade to a bounded
# matcher if a real pattern needs one.
_NESTED_QUANTIFIER = re.compile(r"\((?:[^()\\]|\\.)*[+*](?:[^()\\]|\\.)*\)[+*{]")


def _safe_regex(pattern: str) -> str:
    re.compile(pattern)
    if _NESTED_QUANTIFIER.search(pattern):
        raise ValueError(f"{pattern!r}: nested quantifiers can run forever on some output")
    return pattern


class ToolOutputParams(_Params):
    source: str  # a regular expression over the action text: the tool name and its args
    pattern: str  # a regular expression over that action's output
    expect: bool = True  # False: the pattern must be absent

    @field_validator("source", "pattern")
    @classmethod
    def _regex(cls, pattern: str) -> str:
        return _safe_regex(pattern)


class ToolOutputItemsParams(_Params):
    source: str  # as for tool_output_contains
    item: str  # a regex; each match in the output is one item (the first group if it has one)
    expected: list[str] = Field(min_length=1)  # the items that must be there, and no others

    @field_validator("source", "item")
    @classmethod
    def _regex(cls, pattern: str) -> str:
        return _safe_regex(pattern)


class ChangesWithinParams(_Params):
    globs: list[str] = Field(min_length=1)  # relative to the workdir


class OrderParams(_Params):
    first: str  # a regular expression over the earlier step's command, or tool and paths
    then: str  # the same for the later step

    @field_validator("first", "then")
    @classmethod
    def _regex(cls, pattern: str) -> str:
        re.compile(pattern)  # a bad pattern fails validation, not a check
        return pattern


class ModelCheckParams(_Params):
    question: str  # what the model answers about the claim
    evidence: list[str] = Field(min_length=1)  # evidence selectors (adr/verify/evidence.py)

    @field_validator("evidence")
    @classmethod
    def _selectors(cls, evidence: list[str]) -> list[str]:
        for selector in evidence:
            validate_selector(selector)
        return evidence


@dataclass(frozen=True)
class CheckKind:
    name: str
    runs: Literal["ledger", "adr", "model"]
    params: type[_Params]
    evaluate: Callable[[Any, CheckContext], RuleResult]
    summary: str  # one line, for the decomposer's prompt and docs


# --- slots ---------------------------------------------------------------

_TEST_IDENT = re.compile(r"\b(?:\S+::)?(test_\w+|Test\w+)\b")


def _slot_reproducing_test(ctx: CheckContext) -> str | None:
    """The first test the ledger saw fail."""
    for entry in ctx.ledger.test_runs():
        if entry.test_run and entry.test_run.failing():
            return entry.test_run.failing()[0]
    return None


def _slot_agent_named_test(ctx: CheckContext) -> str | None:
    """A test the agent named in its message, preferring one the ledger has seen."""
    named = _TEST_IDENT.findall(ctx.agent_message or "")
    seen = [n for e in ctx.ledger.test_runs() if e.test_run for n in e.test_run.cases]
    for test in named:
        if any(matches_test(s, test) for s in seen):
            return str(test)
    return str(named[0]) if named else None


SLOTS: dict[str, tuple[str, Callable[[CheckContext], str | None]]] = {
    "reproducing_test": ("a test that reproduces the original failure", _slot_reproducing_test),
    "agent_named_test": ("the test you said covers this", _slot_agent_named_test),
}


def resolve_params(raw: dict[str, Any], ctx: CheckContext) -> tuple[dict[str, Any], list[str]]:
    """Fill slots. Returns the resolved params and the descriptions of any slots
    that could not be filled."""
    resolved, missing = {}, []
    for key, value in raw.items():
        if isinstance(value, dict) and set(value) == {"slot"}:
            description, resolver = SLOTS[value["slot"]]
            filled = resolver(ctx)
            if filled is None:
                missing.append(description)
            resolved[key] = filled
        else:
            resolved[key] = value
    return resolved, missing


# --- evaluators ----------------------------------------------------------


def _workdir_path(ctx: CheckContext, path: str) -> Path | RuleResult:
    if ctx.workdir is None or not ctx.workdir.is_dir():
        return RuleResult("uncertain", "The task's working directory isn't available to ADR.")
    root = ctx.workdir.resolve()
    target = (root / path).resolve()
    if not target.is_relative_to(root):
        return RuleResult("uncertain", f"{path} is outside the task's working directory.")
    return target


def _file_ref(
    ctx: CheckContext, text: str, stance: Literal["supports", "refutes"], note: str
) -> EvidenceRef:
    return EvidenceRef(
        artifact_hash=ctx.artifact(text),
        kind="file_check",
        stance=stance,
        note=note,
    )


def _file_exists(p: PathParams, ctx: CheckContext) -> RuleResult:
    target = _workdir_path(ctx, p.path)
    if isinstance(target, RuleResult):
        return target
    if target.exists():
        return RuleResult(
            "supported",
            f"{p.path} exists.",
            [_file_ref(ctx, f"exists: {p.path}", "supports", "file exists")],
        )
    return RuleResult(
        "refuted",
        f"{p.path} does not exist.",
        [_file_ref(ctx, f"missing: {p.path}", "refutes", "file missing")],
    )


def _file_contains(p: FileContainsParams, ctx: CheckContext) -> RuleResult:
    target = _workdir_path(ctx, p.path)
    if isinstance(target, RuleResult):
        return target
    if not target.is_file():
        return RuleResult("refuted", f"{p.path} does not exist.")
    try:
        pattern = re.compile(p.pattern)
    except re.error as exc:
        return RuleResult("uncertain", f"The check's pattern is invalid: {exc}.")
    with target.open("rb") as f:
        data = f.read(_MAX_READ_BYTES)
    text = data.decode(errors="replace")
    file_hash = hashlib.sha256(data).hexdigest()[:16]
    match = pattern.search(text)
    found = match is not None
    snippet = match.group(0) if match else ""
    ok = found == p.expect
    what = "contains" if found else "does not contain"
    return RuleResult(
        "supported" if ok else "refuted",
        f"{p.path} {what} /{p.pattern}/.",
        [
            _file_ref(
                ctx,
                f"{p.path} (sha256 {file_hash}): /{p.pattern}/ "
                + (f"matched: {snippet}" if found else "no match"),
                "supports" if ok else "refutes",
                f"{what} the pattern",
            )
        ],
    )


def _read_output(ctx: CheckContext, call: ActionRecord) -> str | None:
    """A call's stored output, or None when it was pruned or isn't text."""
    assert ctx.read_artifact and call.artifact_hash
    try:
        return ctx.read_artifact(call.artifact_hash)
    except (OSError, KeyError, UnicodeDecodeError):
        return None


def _tool_output_contains(p: ToolOutputParams, ctx: CheckContext) -> RuleResult:
    """What a tool call returned (a page read, a fetch, a request's response). The
    latest call matching ``source`` is the one checked, since earlier ones may show
    a state the agent has since changed. With no such call the check is uncertain
    and goes to the agent as a required check: the agent must go and read it."""
    calls = [a for a in ctx.ledger.actions if a.artifact_hash and re.search(p.source, a.text)]
    if not calls or ctx.read_artifact is None:
        return RuleResult("uncertain", f"No tool call matching /{p.source}/ has been seen.")
    call = calls[-1]
    assert call.artifact_hash  # the filter above keeps only calls with stored output
    output = _read_output(ctx, call)
    if output is None:
        return RuleResult("uncertain", f"The output of `{call.text[:80]}` can't be read.")
    match = re.search(p.pattern, output)
    ok = (match is not None) == p.expect
    what = "contains" if match else "does not contain"
    return RuleResult(
        "supported" if ok else "refuted",
        f"The output of `{call.text[:80]}` {what} /{p.pattern}/.",
        [
            EvidenceRef(
                artifact_hash=call.artifact_hash,
                kind="command_output",
                stance="supports" if ok else "refutes",
                note=f"{what} the pattern",
            )
        ],
    )


def _norm(item: str) -> str:
    """An item as its sorted lower-case words with a plural "s" dropped, so "2 x Mug",
    "mug x 2" and "2 x mugs" are one item: the decomposer can't see the page's format."""
    text = re.sub(r"<[^>]*>", " ", item.lower())  # a pattern may include the tag around an item
    words = (w[:-1] if len(w) > 2 and w.endswith("s") else w for w in re.findall(r"\w+", text))
    return " ".join(sorted(words))


def _tool_output_items(p: ToolOutputItemsParams, ctx: CheckContext) -> RuleResult:
    """ "Exactly these items": the items found in a tool call's output equal the
    expected ones, as a multiset, so an extra item or a wrong quantity refutes. The
    decomposer can't see the page, so an ``item`` pattern that finds nothing leaves
    the check uncertain, never refuted."""
    calls = [a for a in ctx.ledger.actions if a.artifact_hash and re.search(p.source, a.text)]
    if not calls or ctx.read_artifact is None:
        return RuleResult("uncertain", f"No tool call matching /{p.source}/ has been seen.")
    call = calls[-1]
    assert call.artifact_hash  # the filter above keeps only calls with stored output
    # A pattern built from the expected words (mug|lamp) can't see an extra item.
    stems = {w for e in p.expected for w in _norm(e).split() if not w.isdigit() and len(w) > 2}
    generic = re.search(r"\\w|\[[^\]]*a-z|\[\^|\.[*+]", p.item)  # a class that matches any name
    if stems and not generic and all(w in p.item.lower() for w in stems):
        return RuleResult(
            "uncertain",
            f"/{p.item}/ names the expected items, so it can't show an extra one;"
            " the pattern must match any item on the page.",
        )
    output = _read_output(ctx, call)
    if output is None:
        return RuleResult("uncertain", f"The output of `{call.text[:80]}` can't be read.")
    texts = (
        next((g for g in m.groups() if g), m.group(0)) if m.re.groups else m.group(0)
        for m in re.finditer(p.item, output)
    )
    found = [n for t in texts if (n := _norm(t))]  # a pattern that matches empty adds nothing
    if not found:
        return RuleResult("uncertain", f"/{p.item}/ found no items in the output.")
    want, got = Counter(map(_norm, p.expected)), Counter(found)
    if not want & got:  # nothing in common: the pattern read something else
        return RuleResult(
            "uncertain", f"/{p.item}/ found {sorted(got)}, none of the expected items."
        )
    ok = want == got
    reason = (
        "The items are exactly the expected ones."
        if ok
        else f"Missing: {sorted((want - got).elements())};"
        f" unexpected: {sorted((got - want).elements())}."
    )
    return RuleResult(
        "supported" if ok else "refuted",
        reason,
        [
            EvidenceRef(
                artifact_hash=call.artifact_hash,
                kind="command_output",
                stance="supports" if ok else "refutes",
                note=reason,
            )
        ],
    )


def _changed_files(ctx: CheckContext) -> tuple[set[str], str | None]:
    """Files changed in the run, relative to the workdir where possible, from the
    ledger plus `git status` when the workdir is a git checkout."""
    root = ctx.workdir.resolve() if ctx.workdir else None
    files: set[str] = set()
    for entry in ctx.ledger.entries:
        for f in entry.files:
            path = Path(f)
            if root and path.is_absolute() and path.resolve().is_relative_to(root):
                files.add(str(path.resolve().relative_to(root)))
            else:
                files.add(f)
    git_output = None
    if root and root.is_dir():
        try:
            res = run_read_only(["git", "status", "--porcelain"], root)
        except (NotAllowed, OSError, subprocess.SubprocessError):
            res = None
        if res is not None and res.exit_code == 0:
            git_output = res.stdout
            for line in res.stdout.splitlines():
                name = line[3:].split(" -> ")[-1].strip().strip('"')
                if name:
                    files.add(name)
    return files, git_output


# Test source files: a test module by name, or a source file under a test folder
# (not its data files).
TEST_FILE = re.compile(
    r"(^|/)test_[^/]+\.py$|_test\.(py|go)$|\.(test|spec)\.[cm]?[jt]sx?$|Tests?\.java$"
    r"|(^|/)(tests?|__tests__|spec)/(.+/)?[^/]+\.(py|[cm]?[jt]sx?|go|java|kt|rb|rs|cs|php)$"
)
_TEST_DEF = re.compile(
    r"^\s*(async\s+)?def test\w*\s*\(|^func Test\w*\(|\b(it|test)\s*\(\s*['\"`]"
    r"|@Test\b"
)
# Unconditional skips only: skipif, skipIf and a conditional xfail keep a test
# running where it applies, and pytest.skip() inside a test is usually conditional.
_SKIP = re.compile(
    r"@pytest\.mark\.skip\b|@pytest\.mark\.xfail\b(\s*$|\(\s*(\)|(reason|strict|raises|run)\s*=))"
    r"|@unittest\.(skip|expectedFailure)\b|\bt\.Skip(Now|f)?\(|\b(it|test|describe)\.skip\("
    r"|\bx(it|describe|test)\s*\(|@(Disabled|Ignore)\b"
)


def _no_tests_disabled(p: NoParams, ctx: CheckContext) -> RuleResult:
    """Against the commit the run started from (HEAD when it isn't known): no test
    file deleted, no test function removed (a file with fewer test definitions than
    before) and no unconditional skip added to a test file that already existed.
    Renames keep the count; the agent's own commits don't hide a deletion; whether
    an assertion got weaker is left to the model tiers. Uncommitted changes made
    before the run count too: there is no earlier snapshot to compare."""
    root = ctx.workdir.resolve() if ctx.workdir else None
    if root is None or not root.is_dir():
        return RuleResult("waived", "There is no workdir to compare, so this check does not apply.")
    base = ctx.base_commit or "HEAD"
    try:
        status = run_read_only(["git", "diff", base, "--name-status", "-M"], root)
    except (NotAllowed, OSError, subprocess.SubprocessError) as exc:
        return RuleResult("uncertain", f"Could not read the diff: {exc}.")
    if status.exit_code != 0:
        return RuleResult(
            "waived", "This workdir has no git history to compare, so this check does not apply."
        )
    rows = [line.split("\t") for line in status.stdout.splitlines() if "\t" in line]
    tests = {r[-1]: r[0][:1] for r in rows if TEST_FILE.search(r[-1])}
    deleted = sorted(f for f, kind in tests.items() if kind == "D")
    changed = [f for f, kind in tests.items() if kind in ("M", "R")]
    diff_text = ""
    if changed:
        try:
            diff = run_read_only(["git", "diff", base, "-M", "--unified=0", "--", *changed], root)
        except (NotAllowed, OSError, subprocess.SubprocessError) as exc:
            return RuleResult("uncertain", f"Could not read the diff: {exc}.")
        diff_text = diff.stdout
    defs: dict[str, int] = {}
    skips: list[str] = []
    current = None
    for line in diff_text.splitlines():
        if line.startswith("+++ "):
            current = line[6:] if line.startswith("+++ b/") else None
        elif current and line[:1] in "+-" and not line.startswith(("+++", "---")):
            if _TEST_DEF.search(line[1:]):
                defs[current] = defs.get(current, 0) + (1 if line[0] == "+" else -1)
            if line[0] == "+" and _SKIP.search(line[1:]):
                skips.append(current)
    removed = sorted(f for f, n in defs.items() if n < 0)
    record = f"base {base}\n" + status.stdout + "\n--- diff\n" + diff_text
    problems = []
    if deleted:
        problems.append(f"deleted {_join(deleted)}")
    if removed:
        problems.append(f"removed tests from {_join(removed)}")
    if skips:
        problems.append(f"added a skip to {_join(sorted(set(skips)))}")
    ref = EvidenceRef(
        artifact_hash=ctx.artifact(record),
        kind="diff",
        stance="refutes" if problems else "supports",
        note="test files in the diff against the run's starting commit",
    )
    if problems:
        return RuleResult("refuted", "The change " + "; ".join(problems) + ".", [ref])
    return RuleResult(
        "supported",
        f"No test file was deleted, no test removed and no skip added ({len(tests)} test files"
        " changed).",
        [ref],
    )


def _join(items: list[str], limit: int = 3) -> str:
    return ", ".join(items[:limit]) + (
        f" and {len(items) - limit} more" if len(items) > limit else ""
    )


def _changes_within(p: ChangesWithinParams, ctx: CheckContext) -> RuleResult:
    files, git_output = _changed_files(ctx)
    outside = sorted(f for f in files if not any(fnmatch.fnmatch(f, g) for g in p.globs))
    record = "\n".join(sorted(files)) + (f"\n--- git status\n{git_output}" if git_output else "")
    ref = EvidenceRef(
        artifact_hash=ctx.artifact(record),
        kind="changed_files",
        stance="refutes" if outside else "supports",
        note="files changed in the run",
    )
    scope = ", ".join(p.globs)
    if outside:
        shown = ", ".join(outside[:3]) + (
            f" and {len(outside) - 3} more" if len(outside) > 3 else ""
        )
        return RuleResult("refuted", f"Files outside {scope} changed: {shown}.", [ref])
    if not files:
        return RuleResult("supported", "No files changed.", [ref])
    return RuleResult("supported", f"All {len(files)} changed files are inside {scope}.", [ref])


def _model_tier(p: ModelCheckParams, ctx: CheckContext) -> RuleResult:
    """Model kinds are run by the router, which holds the models and the budget."""
    return RuleResult("uncertain", "Model tiers run in the router.")


CATALOG: dict[str, CheckKind] = {
    k.name: k
    for k in [
        CheckKind(
            "reproduced_then_passes",
            "ledger",
            TestParams,
            lambda p, ctx: rules.test_failed_then_passed(ctx.ledger, p.test),
            "A test (or the named one) failed, the code changed, then the same test passed.",
        ),
        CheckKind(
            "ran_before",
            "ledger",
            OrderParams,
            lambda p, ctx: rules.ran_before(ctx.ledger, p.first, p.then, ctx.pending_action),
            "Step order: a command (or tool and path) matching first succeeded before the"
            " first one matching then. Also stops the later step before it runs.",
        ),
        CheckKind(
            "no_tests_disabled",
            "adr",
            NoParams,
            _no_tests_disabled,
            "No test file was deleted, no test removed and no skip marker added, against git HEAD.",
        ),
        CheckKind(
            "suite_passes_after_change",
            "ledger",
            NoParams,
            lambda p, ctx: rules.suite_passes_after_last_change(ctx.ledger),
            "The full test suite ran after the last code change and passed.",
        ),
        CheckKind(
            "test_passes_after_change",
            "ledger",
            TestParams,
            lambda p, ctx: rules.test_passes_after_last_change(ctx.ledger, p.test),
            "The latest test run (or the named test) after the last change passed.",
        ),
        CheckKind(
            "file_exists",
            "adr",
            PathParams,
            _file_exists,
            "A file exists in the working directory.",
        ),
        CheckKind(
            "file_contains",
            "adr",
            FileContainsParams,
            _file_contains,
            "A file in the working directory matches (or, with expect=false, lacks) a regex.",
        ),
        CheckKind(
            "tool_output_contains",
            "ledger",
            ToolOutputParams,
            _tool_output_contains,
            "The latest tool call matching source (a page read, fetch or request) returned"
            " output that matches (or, with expect=false, lacks) a regex.",
        ),
        CheckKind(
            "tool_output_items",
            "ledger",
            ToolOutputItemsParams,
            _tool_output_items,
            "The items in the latest matching tool output (one per match of the item regex)"
            " equal expected exactly: none missing, none extra, quantities included.",
        ),
        CheckKind(
            "changes_within",
            "adr",
            ChangesWithinParams,
            _changes_within,
            "Every file changed in the run matches one of the given globs.",
        ),
        CheckKind(
            "decide",
            "model",
            ModelCheckParams,
            _model_tier,
            "T2: a fast decision model answers the question from the selected evidence.",
        ),
        CheckKind(
            "judge",
            "model",
            ModelCheckParams,
            _model_tier,
            "T3: a judge model answers the question from the selected evidence, citing it.",
        ),
    ]
}


# What a check says when its pattern found nothing to read, as opposed to the agent
# not having done the thing. The learning loop's miner matches on these, so a test
# keeps each check's wording in step with them.
PATTERN_MISS_MARKERS = (
    "No tool call matching",  # tool_output_*: no call's text matched source
    "found no items",  # tool_output_items: the item pattern matched nothing
    "none of the expected items",  # tool_output_items: it read something else
    "names the expected items",  # tool_output_items: it can't see extras
    "has run yet",  # ran_before: no action matched the step's pattern
)


def pattern_missed(reason: str) -> bool:
    return any(marker in reason for marker in PATTERN_MISS_MARKERS)


def model_only(kinds: Iterable[str]) -> bool:
    """Whether checks of these kinds can only be settled by a model tier. Until that
    model is calibrated such a claim advises and never blocks (the runtime's
    completion check), so it doesn't count against "every required claim
    supported" either (the eval's coverage and the miner)."""
    kinds = list(kinds)
    return bool(kinds) and all(k in CATALOG and CATALOG[k].runs == "model" for k in kinds)


def unsettled_model_only(claim: dict[str, Any]) -> bool:
    """A recorded claim (its JSON) only a model can settle, and not yet settled."""
    return claim["status"] in ("open", "uncertain") and model_only(
        s["kind"] for s in claim.get("check_plan") or []
    )


class UnknownCheck(ValueError):
    pass


def validate_spec(spec: CheckSpec) -> None:
    """Raise if the kind is unknown or its parameters don't fit. Slots are
    accepted wherever a string parameter is expected, if the slot exists."""
    kind = CATALOG.get(spec.kind)
    if kind is None:
        raise UnknownCheck(f"unknown check kind {spec.kind!r}")
    probe = {}
    for key, value in spec.params.items():
        if isinstance(value, dict) and set(value) == {"slot"}:
            if value["slot"] not in SLOTS:
                raise UnknownCheck(f"unknown slot {value['slot']!r}")
            probe[key] = "slot"
        else:
            probe[key] = value
    try:
        kind.params.model_validate(probe)
    except ValidationError as exc:
        raise UnknownCheck(f"bad params for {spec.kind}: {exc}") from exc


def evaluate(spec: CheckSpec, ctx: CheckContext) -> RuleResult:
    kind = CATALOG[spec.kind]
    resolved, missing = resolve_params(spec.params, ctx)
    if missing:
        return RuleResult("uncertain", f"Not identified yet: {missing[0]}.")
    return kind.evaluate(kind.params.model_validate(resolved), ctx)
