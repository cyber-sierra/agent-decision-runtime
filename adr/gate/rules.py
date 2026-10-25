"""Side-effect class of an action, from the policy's tool and command rules.

Tools are classified by name. Shell commands are split into simple commands (on
;, &&, ||, |, & and newlines) and each is judged on its own; the whole command
takes the most severe class. Commands hidden inside ``bash -c``, ``eval``,
``$(...)``, backticks and heredocs fed to a shell are judged too.

This is a best-effort reading of the command line, not a sandbox: a script can do
anything. Unknown commands default to local writes, and anything that cannot be
parsed counts as external, so the gate errs towards checking.
"""

from __future__ import annotations

import fnmatch
import re
import shlex
from dataclasses import dataclass

from adr.core.events import Action, SideEffectClass
from adr.policy.schema import GatePolicy

_SEVERITY: dict[SideEffectClass, int] = {"read_only": 0, "local_write": 1, "external": 2}
_SEPARATORS = {";", "&&", "||", "|", "|&", "&", "(", ")", ";;"}
_REDIRECTS = {">", ">>", ">|", "&>", "&>>"}
_SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
# Wrappers that run the command after them, and wrapper flags that take a value
# (e.g. ``nice -n 5``).
_WRAPPERS = {"sudo", "env", "time", "nohup", "nice", "timeout", "command", "exec", "builtin"}
_WRAPPER_ARG_FLAGS = {"-u", "-g", "-n", "-s", "-k", "--signal", "--kill-after", "--user"}
_GIT_GLOBAL_ARG = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}
_GIT_GLOBAL_FLAG = {"--no-pager", "-P", "--no-optional-locks", "--bare", "--paginate", "-p"}
_XARGS_ARG_FLAGS = {"-I", "-n", "-P", "-L", "-d", "-s", "-E", "-a"}
_ASSIGNMENT = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*=")
_SUBSTITUTION = re.compile(r"\$\(([^()]*)\)|`([^`]*)`")
_HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")


@dataclass(frozen=True)
class Classification:
    side_effect_class: SideEffectClass
    reversible: bool
    why: str  # what makes it this class: "pushes to a remote"
    subject: str  # the command or tool, quoted in feedback

    @property
    def severity(self) -> tuple[int, int]:
        return (_SEVERITY[self.side_effect_class], 0 if self.reversible else 1)


def _worst(items: list[Classification], default: Classification) -> Classification:
    return max(items, key=lambda c: c.severity, default=default)


def classify(action: Action, gate: GatePolicy) -> Classification:
    tool = action.tool
    if _matches_tool(tool, gate.tools.shell):
        command = action.args.get("command")
        return classify_command(command if isinstance(command, str) else "", gate)
    found: list[Classification] = []
    for cls in ("read_only", "local_write", "external"):
        if _matches_tool(tool, getattr(gate.tools, cls)):
            found.append(_tool_class(tool, cls))
    if found:
        return _worst(found, found[0])
    return _tool_class(tool, gate.tools.unknown, unknown=True)


def _matches_tool(tool: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatchcase(tool, p) for p in patterns)


def _tool_class(tool: str, cls: SideEffectClass, unknown: bool = False) -> Classification:
    why = {
        "read_only": "only reads",
        "local_write": "changes local files",
        "external": "acts outside this workspace",
    }[cls]
    if unknown:
        why = "is not a known tool"
    return Classification(cls, cls != "external", why, tool)


# --- shell commands -------------------------------------------------------


def classify_command(command: str, gate: GatePolicy, _depth: int = 0) -> Classification:
    subject = " ".join(command.split())
    if not subject:
        return Classification("read_only", True, "does nothing", subject)
    if _depth > 4:  # nested deeper than any honest command
        return Classification("external", False, "nests commands too deeply to read", subject)

    found: list[Classification] = []
    text, heredocs = _strip_heredocs(command)
    for inner in heredocs:
        found.append(classify_command(inner, gate, _depth + 1))
    for match in _SUBSTITUTION.finditer(text):
        found.append(classify_command(match.group(1) or match.group(2) or "", gate, _depth + 1))
    try:
        segments = _segments(text)
    except ValueError:
        cls = gate.commands.unparsable
        return Classification(cls, cls != "external", "could not be parsed", subject)
    for argv, writes_file in segments:
        found.append(_classify_simple(argv, writes_file, gate, _depth))
    worst = _worst(found, Classification("read_only", True, "only reads", subject))
    return Classification(worst.side_effect_class, worst.reversible, worst.why, subject)


def _strip_heredocs(command: str) -> tuple[str, list[str]]:
    """Remove heredoc bodies, returning the bodies fed to a shell for judging.
    Other bodies are data (``cat > f <<EOF``) and are dropped."""
    lines = command.split("\n")
    kept: list[str] = []
    to_shell: list[str] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        match = _HEREDOC.search(line)
        if match is None:
            kept.append(line)
            i += 1
            continue
        delimiter = match.group(2)
        kept.append(line[: match.start()] + line[match.end() :])
        body: list[str] = []
        i += 1
        while i < len(lines) and lines[i].strip() != delimiter:
            body.append(lines[i])
            i += 1
        i += 1  # the delimiter line
        words = line[: match.start()].split()
        if words and (words[0] in _SHELLS or words[0] == "ssh"):
            to_shell.append("\n".join(body))
    return "\n".join(kept), to_shell


def _segments(text: str) -> list[tuple[list[str], bool]]:
    """Simple commands as argv lists, each with whether it redirects into a file."""
    lexer = shlex.shlex(text.replace("\n", " ; "), posix=True, punctuation_chars=";&|<>()")
    lexer.whitespace_split = True
    lexer.commenters = ""
    tokens = list(lexer)
    segments: list[tuple[list[str], bool]] = []
    argv: list[str] = []
    writes = False
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in _SEPARATORS:
            if argv:
                segments.append((argv, writes))
            argv, writes = [], False
        elif tok in _REDIRECTS:
            target = tokens[i + 1] if i + 1 < len(tokens) else ""
            if target != "/dev/null":
                writes = True
            i += 1
        elif tok in ("<", "<&", ">&", "<>"):
            i += 1  # input redirect or fd duplication; its operand is not an arg
        elif tok not in ("{", "}"):
            argv.append(tok)
        i += 1
    if argv:
        segments.append((argv, writes))
    return segments


def _unwrap(argv: list[str]) -> list[str]:
    """Drop leading assignments and wrappers like sudo, env and timeout."""
    while argv:
        head = argv[0]
        if _ASSIGNMENT.match(head):
            argv = argv[1:]
        elif head == "command" and argv[1:2] in (["-v"], ["-V"]):
            break  # a lookup, not a run
        elif head in _WRAPPERS or head == "xargs":
            arg_flags = _XARGS_ARG_FLAGS if head == "xargs" else _WRAPPER_ARG_FLAGS
            rest = argv[1:]
            while rest and (rest[0].startswith("-") or _ASSIGNMENT.match(rest[0])):
                rest = rest[2:] if rest[0] in arg_flags else rest[1:]
            if head == "timeout" and rest:
                rest = rest[1:]  # the duration
            argv = rest
        else:
            break
    return argv


def _strip_git_globals(argv: list[str]) -> list[str]:
    out = [argv[0]]
    i = 1
    while i < len(argv):
        arg = argv[i]
        if arg in _GIT_GLOBAL_ARG:
            i += 2
            continue
        if arg in _GIT_GLOBAL_FLAG or any(arg.startswith(a + "=") for a in _GIT_GLOBAL_ARG):
            i += 1
            continue
        out.extend(argv[i:])
        break
    return out


def _classify_simple(
    argv: list[str], writes_file: bool, gate: GatePolicy, depth: int
) -> Classification:
    argv = _unwrap(argv)
    if not argv:
        if writes_file:
            return Classification("local_write", True, "writes a file", "")
        return Classification("read_only", True, "only reads", "")
    head = argv[0].rsplit("/", 1)[-1]
    argv = [head, *argv[1:]]
    # Commands handed to another shell are judged themselves.
    if head in _SHELLS and "-c" in argv[1:]:
        idx = argv.index("-c")
        if idx + 1 < len(argv):
            return classify_command(argv[idx + 1], gate, depth + 1)
    if head == "eval":
        return classify_command(" ".join(argv[1:]), gate, depth + 1)
    if head == "git":
        argv = _strip_git_globals(argv)
    line = " ".join(argv)

    for rule in gate.commands.external:
        if re.match(rule.match, line):
            return Classification("external", rule.reversible, rule.why, line)
    if writes_file:
        return Classification("local_write", True, "writes a file", line)
    if any(re.fullmatch(p, line) for p in gate.commands.read_only):
        return Classification("read_only", True, "only reads", line)
    cls = gate.commands.unknown
    why = "may change local files" if cls == "local_write" else "is not a known command"
    return Classification(cls, cls != "external", why, line)
