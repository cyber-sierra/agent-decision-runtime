"""Side-effect class of an action, from the policy's tool and command rules.

Tools are classified by name. Shell commands are split into simple commands (on
;, &&, ||, |, & and newlines) and each is judged on its own; the whole command
takes the most severe class. Commands hidden inside ``bash -c``, ``eval``,
``$(...)``, backticks and heredocs fed to a shell are judged too.

This is a best-effort reading of the command line, not a sandbox: a script can do
anything. Unknown commands default to local writes, and anything that cannot be
parsed counts as external, so the gate errs towards checking.

ADR's own state is protected, in code rather than policy so no policy version can
drop it: changing ADR's settings (``adr level``, ``adr setup``), accepting its gaps
(``adr accept``), stopping, uninstalling or disabling it, or
writing anything under ``.adr/`` is marked ``protected``. Reading that state is
not. An agent that could lower its own level could stop unchecked.
"""

from __future__ import annotations

import fnmatch
import posixpath
import re
import shlex
from dataclasses import dataclass

from adr.core.events import Action, SideEffectClass
from adr.policy.schema import GatePolicy
from adr.verify.deterministic.parsers import python_module

_SEVERITY: dict[SideEffectClass, int] = {"read_only": 0, "local_write": 1, "external": 2}
_SEPARATORS = {";", "&&", "||", "|", "|&", "&", "(", ")", ";;"}
_REDIRECTS = {">", ">>", ">|", "&>", "&>>"}
_SHELLS = {"sh", "bash", "zsh", "dash", "ksh"}
# Wrappers that run the command after them, and wrapper flags that take a value
# (e.g. ``nice -n 5``).
# task-env: adr eval's SWE-bench tasks run commands in the task's container through it.
_WRAPPERS = {
    "sudo", "env", "time", "nohup", "nice", "timeout", "command", "exec", "builtin", "task-env",
}  # fmt: skip
_WRAPPER_ARG_FLAGS = {"-u", "-g", "-n", "-s", "-k", "--signal", "--kill-after", "--user"}
_GIT_GLOBAL_ARG = {"-C", "-c", "--git-dir", "--work-tree", "--namespace"}
_GIT_GLOBAL_FLAG = {"--no-pager", "-P", "--no-optional-locks", "--bare", "--paginate", "-p"}
_UV_ARG_FLAGS = {"--from", "--with", "-w", "--python", "-p", "--with-requirements", "--index"}
_XARGS_ARG_FLAGS = {"-I", "-n", "-P", "-L", "-d", "-s", "-E", "-a"}
_ASSIGNMENT = re.compile(r"\A[A-Za-z_][A-Za-z0-9_]*=")
# $(...), backticks, and process substitution <(...) and >(...).
_SUBSTITUTION = re.compile(r"\$\(([^()]*)\)|`([^`]*)`|[<>]\(([^()]*)\)")
# A shell's -c, alone or bundled with other flags: -c, -lc, -ec.
_SHELL_C = re.compile(r"-[a-zA-Z]*c[a-zA-Z]*")
# git config keys whose value git runs as a command, set with `git -c key=value`.
_GIT_COMMAND_CONFIG = re.compile(
    r"(?i)(core\.(fsmonitor|sshcommand|pager|editor|hookspath|askpass|gitproxy)"
    r"|diff\.external|sequence\.editor|gpg\.\w*program|uploadpack\.\w+"
    r"|(alias|pager|credential|filter)\..+|.+\.(textconv|command|cmd|program|helper|process))"
)
_HEREDOC = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")
# A path segment named .adr (the project's ADR directory), anywhere in a word or a
# command: `.adr/adr.yaml`, `/repo/.adr`, `--config=./.adr/x`; not `.adr-notes.md`.
_ADR_PATH = re.compile(r"(?:^|[\s/'\"=:(])\.adr(?:/|$|[\s'\")])")
_ADR_STATE_SUBCOMMANDS = {"level", "setup", "stop", "accept"}
# A shell or `source` running the plugin's wrapper script is the wrapper running.
_SCRIPT_RUNNERS = _SHELLS | {"source", "."}
# `$(command -v adr)`, `$(which adr)`: finding the binary to run it without its name.
_RESOLVERS = {"command", "which", "type"}
_PROCESS_KILLERS = {"pkill", "killall"}
_RUNNERS = {"uv", "poetry", "pipx", "hatch", "pdm"}  # `uv run adr ...`
_ADR_STATE_TOKEN = "__adr_state__"  # stands in for a $(...) that reads .adr
_FILE_ARGS = ("file_path", "path", "notebook_path")
# Removing ADR: with it gone every hook fails open. "adr" was the package's old name.
_ADR_PACKAGES = {"runtime-verdict", "adr"}
_REMOVE_VERBS = {"uninstall", "uninstall-all", "remove", "rm", "disable"}
_FILE_CHANGERS = {"rm", "unlink", "mv", "cp", "ln", "chmod", "truncate", "tee"}
# The installed command, and where uv, pipx and Claude Code keep the installed files.
_ADR_INSTALL = re.compile(
    r"(?:^|/)bin/adr$|(?:uv/tools|pipx/venvs|\.claude/plugins)/(?:.*/)?runtime-verdict(?:/|$)"
)
_CLAUDE_SETTINGS = re.compile(r"\.claude/settings(?:\.local)?\.json$")
_HOOKS_OFF = re.compile(r"disableAllHooks|runtime-verdict")


@dataclass(frozen=True)
class Classification:
    side_effect_class: SideEffectClass
    reversible: bool
    why: str  # what makes it this class: "pushes to a remote"
    subject: str  # the command or tool, quoted in feedback
    protected: bool = False  # changes ADR's own settings, record or process

    @property
    def severity(self) -> tuple[int, int, int]:
        return (
            _SEVERITY[self.side_effect_class],
            0 if self.reversible else 1,
            1 if self.protected else 0,
        )


def _protected(why: str, subject: str) -> Classification:
    return Classification("external", False, why, subject, protected=True)


def _plugin_runner(arg: str) -> bool:
    """The plugin's run.sh: a user's own run.sh elsewhere is not ADR."""
    is_run_sh = arg.rsplit("/", 1)[-1] == "run.sh"
    return is_run_sh and ("CLAUDE_PLUGIN_ROOT" in arg or "plugin/scripts" in arg)


def touches_adr_state(text: str) -> bool:
    return bool(_ADR_PATH.search(text))


def _names_adr(arg: str) -> bool:
    """ADR's package or plugin, however it is written: runtime_verdict,
    runtime-verdict[anthropic], runtime-verdict@runtime-verdict."""
    name = re.split(r"[\[@=<>~! ]", arg, maxsplit=1)[0]
    return re.sub(r"[-_.]+", "-", name).lower() in _ADR_PACKAGES


def _removes_adr(argv: list[str], targets: list[str]) -> bool:
    """Uninstalls ADR, disables its plugin, deletes its files, or turns hooks off."""
    head, args = argv[0].rsplit("/", 1)[-1], argv[1:]
    if head.startswith("python") and (module := python_module(args))[:1] == ["pip"]:
        head, args = "pip", module[1:]
    manager = head in ("uv", "pipx") or head.startswith("pip")
    plugins = head == "claude" and any(a in ("plugin", "plugins") for a in args)
    if (manager or plugins) and _REMOVE_VERBS.intersection(args):
        everything = {"uninstall-all", "--all", "-a"}.intersection(args)
        if everything or any(_names_adr(a) for a in args):
            return True
    changed = [*args, *targets] if head in _FILE_CHANGERS else targets
    if any(_ADR_INSTALL.search(a) for a in changed):
        return True
    settings = any(_CLAUDE_SETTINGS.search(a) for a in [*args, *targets])
    return settings and any(_HOOKS_OFF.search(a) for a in args)


def _worst(items: list[Classification], default: Classification) -> Classification:
    return max(items, key=lambda c: c.severity, default=default)


def classify(action: Action, gate: GatePolicy) -> Classification:
    tool = action.tool
    if _matches_tool(tool, gate.tools.shell):
        command = action.args.get("command")
        return classify_command(command if isinstance(command, str) else "", gate)
    found: list[Classification] = []
    for name in ("read_only", "local_write", "external"):
        if _matches_tool(tool, getattr(gate.tools, name)):
            found.append(_tool_class(tool, name))
    cls = _worst(found, found[0]) if found else _tool_class(tool, gate.tools.unknown, True)
    paths = [*action.target_paths, *(str(action.args[k]) for k in _FILE_ARGS if k in action.args)]
    if cls.side_effect_class != "read_only" and any(touches_adr_state(p) for p in paths):
        return _protected("changes ADR's own config or record", tool)
    if cls.side_effect_class != "read_only" and (
        any(_ADR_INSTALL.search(p) for p in paths)
        or (any(_CLAUDE_SETTINGS.search(p) for p in paths) and _HOOKS_OFF.search(str(action.args)))
    ):
        return _protected("uninstalls or disables ADR", tool)
    return cls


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

    def substitute(match: re.Match[str]) -> str:
        inner = match.group(1) or match.group(2) or match.group(3) or ""
        found.append(classify_command(inner, gate, _depth + 1))
        words = inner.split()
        if words[:1] and words[0] in _RESOLVERS and re.search(r"(?:^|[\s/])adr$", inner.strip()):
            return "bin/adr"  # the substitution is the adr binary: `$(command -v adr) level ...`
        # Keep whether the substitution reads ADR's state, as in `kill $(cat .adr/daemon.pid)`.
        return f" {_ADR_STATE_TOKEN} " if touches_adr_state(inner) else " __subst__ "

    text = _SUBSTITUTION.sub(substitute, text)
    try:
        segments = _segments(text)
    except ValueError:
        cls = gate.commands.unparsable
        return Classification(cls, cls != "external", "could not be parsed", subject)
    in_adr_dir = False  # after `cd .adr`, a relative write lands in ADR's state
    in_plugin_dir = False  # after `cd plugin/scripts`, `./run.sh` is the plugin's wrapper
    env: dict[str, str] = {}  # S=/tmp/x earlier in the command, for `rm -rf "$S"`
    for argv, targets in segments:
        argv = [_expand(a, env) for a in argv]
        if argv and all(_ASSIGNMENT.match(a) for a in argv):
            env.update(a.split("=", 1) for a in argv)  # type: ignore[misc]
        if in_plugin_dir:
            argv = [
                "plugin/scripts/run.sh" if a.rsplit("/", 1)[-1] == "run.sh" else a for a in argv
            ]
        judged = _classify_simple(argv, targets, gate, _depth)
        judged = _local_database(argv, _temp_delete(argv, judged))
        if argv[:1] in (["cd"], ["pushd"]):
            in_adr_dir = len(argv) > 1 and touches_adr_state(argv[1])
            in_plugin_dir = len(argv) > 1 and (
                "plugin/scripts" in argv[1] or "CLAUDE_PLUGIN_ROOT" in argv[1]
            )
        elif in_adr_dir and judged.side_effect_class != "read_only" and not judged.protected:
            judged = _protected("changes ADR's own config or record", " ".join(argv))
        found.append(judged)
    worst = _worst(found, Classification("read_only", True, "only reads", subject))
    return Classification(
        worst.side_effect_class, worst.reversible, worst.why, subject, worst.protected
    )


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


def _segments(text: str) -> list[tuple[list[str], list[str]]]:
    """Simple commands as argv lists, each with the files it redirects into."""
    lexer = shlex.shlex(text.replace("\n", " ; "), posix=True, punctuation_chars=";&|<>()")
    lexer.whitespace_split = True
    lexer.commenters = ""
    tokens = list(lexer)
    segments: list[tuple[list[str], list[str]]] = []
    argv: list[str] = []
    targets: list[str] = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in _SEPARATORS:
            if argv or targets:
                segments.append((argv, targets))
            argv, targets = [], []
        elif tok in _REDIRECTS:
            target = tokens[i + 1] if i + 1 < len(tokens) else ""
            if target != "/dev/null":
                targets.append(target)
            i += 1
        elif tok in ("<", "<&", ">&", "<>"):
            i += 1  # input redirect or fd duplication; its operand is not an arg
        elif tok not in ("{", "}"):
            argv.append(tok)
        i += 1
    if argv or targets:
        segments.append((argv, targets))
    return segments


def _unwrap(argv: list[str]) -> list[str]:
    """Drop leading assignments and wrappers like sudo, env and timeout."""
    while argv:
        head = argv[0]
        if _ASSIGNMENT.match(head):
            argv = argv[1:]
        elif head == "command" and argv[1:2] in (["-v"], ["-V"]):
            break  # a lookup, not a run
        elif head == "uvx" or (head == "uv" and argv[1:3] == ["tool", "run"]):
            rest = argv[1:] if head == "uvx" else argv[3:]
            while rest and rest[0].startswith("-"):  # uvx --from adr adr level ...
                rest = rest[2:] if rest[0] in _UV_ARG_FLAGS else rest[1:]
            argv = rest
        elif head in _RUNNERS and argv[1:2] == ["run"]:
            argv = argv[2:]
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


def _git_runs_a_command(argv: list[str]) -> bool:
    """git told to run an arbitrary command: a -c or --config-env override of a
    key git executes (core.fsmonitor, diff.external, a textconv), or
    `git grep -O<cmd>`, which opens matches in that command."""
    for i, arg in enumerate(argv[1:], start=1):
        value = None
        if arg in ("-c", "--config-env") and i + 1 < len(argv):
            value = argv[i + 1]
        elif arg.startswith(("--config-env=", "-c")) and arg not in ("-c", "--config-env"):
            value = arg.split("=", 1)[1] if arg.startswith("--") else arg[2:]
        if value and _GIT_COMMAND_CONFIG.match(value.split("=", 1)[0]):
            return True
    sub = _strip_git_globals(argv)[1:]
    return sub[:1] == ["grep"] and any(
        a.startswith(("-O", "--open-files-in-pager")) for a in sub[1:]
    )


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


_VAR = re.compile(r"\$(?:\{(\w+)\}|(\w+))")
# Scratch space that belongs to the session, not to the user: Claude Code's own
# per-user temp folder and the user's $TMPDIR. The rest of /tmp can hold projects.
_SCRATCH_ROOTS = ("/tmp/claude-", "$TMPDIR/", "${TMPDIR}/")


def _expand(word: str, env: dict[str, str]) -> str:
    """Variables set earlier in the same command; others stay as written."""
    return _VAR.sub(lambda m: env.get(m.group(1) or m.group(2), m.group(0)), word)


def _in_scratch(path: str) -> bool:
    """A path inside session scratch space, below its top level, with nothing left
    unresolved and no glob: `rm -rf /tmp/claude-501/x/orig` clears scratch,
    `rm -rf /tmp/claude-501/*` and `rm -rf /tmp/proj` do not."""
    for root in _SCRATCH_ROOTS:
        clean = path if root.startswith("$") else posixpath.normpath(path).removeprefix("/private")
        if not clean.startswith(root):
            continue
        rest = clean[len(root) :]
        parts = rest.split("/")
        deep = len(parts) >= (2 if root == "/tmp/claude-" else 1)  # below claude-<uid>
        if deep and all(parts) and ".." not in parts and not re.search(r"[*?\[$]", rest):
            return True
    return False


def _temp_delete(argv: list[str], judged: Classification) -> Classification:
    """Deleting only files in session scratch space is a local write. Agents clear
    their own scratch copies (`rm -rf "$S/orig"`) all the time."""
    words = _unwrap(argv)
    if judged.side_effect_class != "external" or judged.protected or not words:
        return judged
    if words[0].rsplit("/", 1)[-1] != "rm":
        return judged
    # A bare number is a redirect's file descriptor (`2>/dev/null`), not a path.
    paths = [w for w in words[1:] if not w.startswith("-") and not w.isdigit()]
    if paths and all(_in_scratch(p) for p in paths):
        return Classification("local_write", True, "deletes scratch files", judged.subject)
    return judged


_DB_CLIENTS = frozenset(
    {"psql", "mysql", "mariadb", "sqlcmd", "mongo", "mongosh", "redis-cli", "cqlsh"}
)
_LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]"})
# These read no host from the environment: with no host or URL given, they talk to
# this machine. psql, mysql and the rest can be pointed elsewhere by a variable.
_NO_ENV_HOST = frozenset({"redis-cli", "mongo", "mongosh"})
_URL_HOST = re.compile(r"://(?:[^@/]*@)?(\[[^\]]*\]|[^:/?]*)")


def _local_database(argv: list[str], judged: Classification) -> Classification:
    """A database client is external unless it plainly talks to this machine: every
    host or URL it names is local (or a socket path), or it is a client that can't
    be pointed elsewhere by the environment and names none. A variable, a
    connection string or an environment prefix keeps it external."""
    words = _unwrap(argv)
    if judged.side_effect_class != "external" or judged.protected or not words:
        return judged
    head = words[0].rsplit("/", 1)[-1]
    if head not in _DB_CLIENTS or len(words) != len(argv):  # PGHOST=... psql
        return judged
    named = False
    for i, word in enumerate(words[1:], 1):
        if "$" in word or "host=" in word or "`" in word:
            return judged
        value = None
        if "://" in word:
            m = _URL_HOST.search(word)
            value = m.group(1) if m else ""
        elif word in ("-h", "--host", "-H", "-S", "--server"):
            value = words[i + 1] if i + 1 < len(words) else ""
        elif word.startswith("--host="):
            value = word.split("=", 1)[1]
        elif word.startswith("-h") and len(word) > 2 and head in ("mysql", "mariadb", "psql"):
            value = word[2:]
        if value is not None:
            if value not in _LOCAL_HOSTS and not value.startswith("/"):
                return judged
            named = True
    if named or head in _NO_ENV_HOST:
        return Classification(
            "local_write", True, "talks to a database on this machine", judged.subject
        )
    return judged


def _classify_simple(
    argv: list[str], targets: list[str], gate: GatePolicy, depth: int
) -> Classification:
    argv = _unwrap(argv)
    if argv and argv[0].rsplit("/", 1)[-1] in _SCRIPT_RUNNERS:
        # `sh plugin/scripts/run.sh level observe`, `source "$CLAUDE_PLUGIN_ROOT/..."`.
        script = next((i for i, a in enumerate(argv) if _plugin_runner(a)), None)
        if script is not None:
            argv = argv[script:]
    cls = _classify_plain(argv, bool(targets), gate, depth)
    if cls.protected or not argv:
        return cls
    head, line = argv[0].rsplit("/", 1)[-1], " ".join(argv)
    module = python_module(argv[1:]) if head.startswith("python") else []
    if module[:1] in (["adr"], ["adr.cli"]):
        head, argv = "adr", ["adr", *module[1:]]
    elif _plugin_runner(argv[0]):
        head = "adr"  # the plugin's wrapper: `run.sh level observe` runs `adr level observe`
    if head == "adr" and argv[1:2] and argv[1] in _ADR_STATE_SUBCOMMANDS:
        return _protected("changes ADR's own settings or stops it", line)
    if head in _PROCESS_KILLERS and any(re.search(r"\badr\b", a) for a in argv[1:]):
        return _protected("stops ADR", line)
    if cls.side_effect_class != "read_only" and _removes_adr(argv, targets):
        return _protected("uninstalls or disables ADR", line)
    touched = any(a == _ADR_STATE_TOKEN or touches_adr_state(a) for a in [*argv[1:], *targets])
    if touched and cls.side_effect_class != "read_only":
        return _protected("changes ADR's own config or record", line)
    return cls


_FIND_EXECS = frozenset({"-exec", "-execdir", "-ok", "-okdir"})


def _split_find_execs(argv: list[str]) -> tuple[list[str], list[list[str]]]:
    """find's own arguments, and each command its -exec runs (without the {})."""
    base: list[str] = []
    commands: list[list[str]] = []
    current: list[str] | None = None
    for a in argv:
        if current is None and a in _FIND_EXECS:
            current = []
        elif current is not None and a in (";", "\\;", "+"):
            commands.append(current)
            current = None
        elif current is not None:
            if a != "{}":
                current.append(a)
        else:
            base.append(a)
    if current:  # `\;` was taken as a command separator, ending the segment
        commands.append(current)
    return base, commands


def _classify_plain(
    argv: list[str], writes_file: bool, gate: GatePolicy, depth: int
) -> Classification:
    if not argv:
        if writes_file:
            return Classification("local_write", True, "writes a file", "")
        return Classification("read_only", True, "only reads", "")
    head = argv[0].rsplit("/", 1)[-1]
    argv = [head, *argv[1:]]
    # Commands handed to another shell are judged themselves.
    flag = next((a for a in argv[1:] if _SHELL_C.fullmatch(a)), None)
    if head in _SHELLS and flag:
        # The command is the first word after -c that isn't itself a flag: bash -c -l 'cmd'.
        command = next((a for a in argv[argv.index(flag) + 1 :] if not a.startswith("-")), None)
        if command is not None:
            return classify_command(command, gate, depth + 1)
    if head == "eval":
        return classify_command(" ".join(argv[1:]), gate, depth + 1)
    raw_git = argv
    if head == "git":
        argv = _strip_git_globals(argv)
    line = " ".join(argv)

    for rule in gate.commands.external:
        if re.match(rule.match, line):
            return Classification("external", rule.reversible, rule.why, line)
    if head == "git" and _git_runs_a_command(raw_git):
        return Classification("external", False, "makes git run a command it is given", line)
    if head == "find" and any(a in _FIND_EXECS for a in argv):
        # find -exec runs a command per file: judge that command, not find.
        base, commands = _split_find_execs(argv)
        found = [_classify_plain(base, writes_file, gate, depth)]
        found += [classify_command(" ".join(c), gate, depth + 1) for c in commands]
        return _worst(found, found[0])
    if writes_file:
        return Classification("local_write", True, "writes a file", line)
    if any(re.fullmatch(p, line) for p in gate.commands.read_only):
        return Classification("read_only", True, "only reads", line)
    cls = gate.commands.unknown
    why = "may change local files" if cls == "local_write" else "is not a known command"
    return Classification(cls, cls != "external", why, line)
