"""AC-8 invocation-error evidence capture, legacy proof checks, and unified failure-obligation resolution (I-26)."""
import contextlib
import hashlib
import marshal
import os
from pathlib import Path
import re
import select
import shlex
import signal
import subprocess
import sys
import threading
import time

from platform_compat import is_symlink_or_reparse_point, is_windows, normalize_executable_name
from policy import BUILD, VERIFICATION

TIER_ORDER = ("non-test", "focused", "task-full", "repo-wide")
TIER_RANK = {name: idx for idx, name in enumerate(TIER_ORDER)}
SPAWN_FAILURE_KINDS = ("exec-not-found", "exec-permission", "exec-os-error")
CODE_DEFECT_CAUSES = frozenset({"focused-scope-gap", "cross-module-regression", "red-spec-mismatch"})

MAX_CHAIN_DEPTH = 8
MAX_CAPTURE_CHUNK = 2048
MAX_PRE_EXEC_DURATION_MS = 10_000
TIMEOUT_EXIT_CODE = 124

_SECRET_PATTERNS = (
    re.compile(r"(?i)(authorization\s*:\s*bearer\s+)[A-Za-z0-9._\-+/=]+"),
    re.compile(r"(?i)((?:api[_-]?key|token|secret|password)\s*[=:]\s*)['\"]?[A-Za-z0-9._\-+/=]{8,}['\"]?"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr|sk|xoxb|xoxp)_[A-Za-z0-9_\-]{12,}\b"),
)

_TEST_STARTED_PATTERNS = (
    re.compile(r"\bcollected\s+\d+\s+items?\b", re.IGNORECASE),
    re.compile(r"\bTest Suite\s+['\"]", re.IGNORECASE),
    re.compile(r"\bRunning\s+\d+\s+tests?\b", re.IGNORECASE),
    re.compile(r"\bRan\s+\d+\s+tests?\s+in\b", re.IGNORECASE),
    re.compile(r"\btest result:\s*(?:ok|FAILED)\b", re.IGNORECASE),
    re.compile(r"^===\s+RUN\s+", re.MULTILINE),
    re.compile(r"^(?:ok|not ok)\s+\d+\b", re.MULTILINE),
    re.compile(r"^\s*(?:PASS|FAIL)\s+\S+", re.MULTILINE),
    re.compile(r"\bTests:\s+\d+\s+(?:passed|failed|total)\b", re.IGNORECASE),
)

_COMPILE_OR_RUNTIME_ERROR_PATTERNS = (
    re.compile(r"\b(?:swiftc|swift-frontend|swift-driver|clang|clang\+\+|gcc|g\+\+|cc|ld|ld64|lld|rustc|javac|tsc)\b[^\n]*:\s*error:", re.IGNORECASE),
    re.compile(r"\bBuilding for (?:debugging|release)\.\.\.", re.IGNORECASE),
    re.compile(r"\bPlanning build\b", re.IGNORECASE),
    re.compile(r"^\[\d+/\d+\]\s+(?:Compiling|Linking|Emitting|Merging|Planning|Building|Applying)\b", re.MULTILINE),
    re.compile(r"^\s*(?:Compiling|Linking)\s+\S+", re.MULTILINE),
    re.compile(r"\berror:\s*fatalError\b", re.IGNORECASE),
    re.compile(r"\b(?:Command CompileSwift|Command SwiftCompile|CompileSwiftSources)\b"),
    re.compile(r"\berror\[E\d+\]:"),
    re.compile(r"\bfailed to run custom build command\b", re.IGNORECASE),
    re.compile(r"\berror:\s*could not compile\b", re.IGNORECASE),
    re.compile(r"\bprocess didn't exit successfully\b", re.IGNORECASE),
    re.compile(r"^\s*---\s+(?:stdout|stderr)\s*$", re.MULTILINE),
    re.compile(r"\bcargo:rerun-if-", re.IGNORECASE),
    re.compile(r"Traceback \(most recent call last\):"),
    re.compile(r"\b(?:AssertionError|SyntaxError|NameError|TypeError|ValueError|ImportError|ModuleNotFoundError|AttributeError|RuntimeError)\b:"),
    re.compile(r"\berror:\s*compile\b|\bBUILD FAILED\b|\berror TS\d+:", re.IGNORECASE),
)

_RUNNER_PROFILES = {
    "pytest": {
        "exit_codes": frozenset({2, 4}),
        "patterns": (
            re.compile(r"^ERROR:\s+usage:", re.MULTILINE),
            re.compile(r"^(?:pytest|py\.test):\s+error:\s+(?:unrecognized arguments|argument |no such option)", re.MULTILINE | re.IGNORECASE),
            re.compile(r"^usage:\s+(?:pytest|py\.test)\b", re.MULTILINE | re.IGNORECASE),
        ),
    },
    "unittest": {
        "exit_codes": frozenset({2}),
        "patterns": (
            re.compile(r"^option\s+--?\S+\s+not recognized\b", re.MULTILINE | re.IGNORECASE),
            re.compile(r"^usage:\s+(?:python3?(?:\.\d+)?(?:\s+-\S+)*\s+-m\s+unittest|unittest)\b", re.MULTILINE | re.IGNORECASE),
            re.compile(r"^python3?(?:\.\d+)?(?:\s+-m\s+unittest)?:\s+error:\s+(?:unrecognized arguments|argument )", re.MULTILINE | re.IGNORECASE),
        ),
    },
    "cargo": {
        "exit_codes": frozenset({1, 2, 101}),
        "patterns": (
            re.compile(r"^error:\s+unexpected argument\s+'[^']+'", re.MULTILINE),
            re.compile(r"^error:\s+no such command:\s+", re.MULTILINE),
            re.compile(r"^Usage:\s+cargo\b", re.MULTILINE),
        ),
    },
    "go": {
        "exit_codes": frozenset({2}),
        "patterns": (
            re.compile(r"^flag provided but not defined:\s+", re.MULTILINE),
            re.compile(r"^go(?:\s+\S+)?:\s+(?:unknown flag|unknown subcommand)\b", re.MULTILINE),
            re.compile(r"^usage:\s+go\b", re.MULTILINE),
        ),
    },
    "swift": {
        "exit_codes": frozenset({64}),
        "patterns": (
            re.compile(r"^Error:\s+(?:Unknown option|Unexpected argument|Missing expected argument|Missing value for)\b", re.MULTILINE | re.IGNORECASE),
            re.compile(r"^Usage:\s+swift(?:\s+\S+)?\b", re.MULTILINE),
        ),
    },
    "xcodebuild": {
        "exit_codes": frozenset({64}),
        "patterns": (
            re.compile(r"^xcodebuild:\s+error:\s+(?:invalid option|unknown option|The flag|Missing)", re.MULTILINE | re.IGNORECASE),
        ),
    },
    "jest": {
        "exit_codes": frozenset({1}),
        "patterns": (
            re.compile(r"\bUnrecognized CLI Options\b"),
            re.compile(r"^Unknown argument:\s+", re.MULTILINE),
            re.compile(r"^Usage:\s+jest\b", re.MULTILINE),
        ),
    },
    "vitest": {
        "exit_codes": frozenset({1}),
        "patterns": (
            re.compile(r"^CACError:\s+Unknown option\b", re.MULTILINE),
            re.compile(r"^Unknown option\s+--?\S+", re.MULTILINE),
        ),
    },
    "ctest": {
        "exit_codes": frozenset({1}),
        "patterns": (
            re.compile(r"^CMake Error:\s+Unknown argument\b", re.MULTILINE),
            re.compile(r"^ctest:\s+.*(?:unknown|invalid)\s+(?:option|argument)\b", re.MULTILINE | re.IGNORECASE),
        ),
    },
}

_ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_ENV_ASSIGN_PREFIX_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=")
_LEADING_CD_RE = re.compile(r"^\s*cd\s+(?:'[^']*'|\"[^\"]*\"|\S+)\s*(?:&&|;)\s*")
_PYTHON_BIN_RE = re.compile(r"^python(?:\d+(?:\.\d+)*)?$")
_UNSAFE_ENV_SPLIT_RE = re.compile(r"[#\\$;|&\n\r`]")
_MAX_ENV_SPLIT_EXPANSIONS = 4
_WIN_EXEC_PREFIX_RE = re.compile(r"""^(?:[A-Za-z]:\\|\\\\[^\s\\/"']+\\[^\s\\/"']+)""")


def _leading_executable_slice(command):
    """Return the command slice starting at the leading executable token (skipping leading whitespace and KEY=VAL)."""
    n = len(command)
    i = 0
    while i < n:
        while i < n and command[i] in " \t\r\n":
            i += 1
        if i >= n:
            return ""
        m = _ENV_ASSIGN_PREFIX_RE.match(command, i)
        if not m:
            break
        j = m.end()
        while j < n and command[j] not in " \t\r\n;&|":
            ch = command[j]
            if ch == "'":
                end = command.find("'", j + 1)
                if end == -1:
                    return ""
                j = end + 1
            elif ch == '"':
                j += 1
                while j < n and command[j] != '"':
                    if command[j] == "\\" and j + 1 < n:
                        j += 2
                    else:
                        j += 1
                if j >= n:
                    return ""
                j += 1
            elif ch == "\\" and j + 1 < n:
                j += 2
            else:
                j += 1
        if j < n and command[j] not in " \t\r\n":
            return ""
        i = j
    return command[i:]


def resolve_command_dialect(command="", *, dialect=None):
    """Resolve the command parsing dialect ('posix' or 'windows') once at a command-string boundary."""
    if dialect in ("posix", "windows"):
        return dialect
    if dialect is not None:
        raise ValueError(f"unknown command dialect: {dialect}")
    if is_windows():
        return "windows"
    if isinstance(command, str) and "\\" in command:
        lead = _leading_executable_slice(command)
        if lead and lead[0] in ('"', "'"):
            lead = lead[1:]
        if lead and _WIN_EXEC_PREFIX_RE.match(lead):
            return "windows"
    return "posix"


def scan_windows_backslashes(text, index, *, in_double=False, allow_dir_trailing_bs=False):
    """Apply Microsoft CommandLineToArgvW 2n/2n+1 backslash-before-quote rules (inside and outside double quotes).

    Returns `(next_index, decoded_text, consumed_quote)`:
    - Run of `bs` backslashes NOT followed by `"`: emits all `bs` backslashes literally.
    - Run of `bs` backslashes immediately followed by `"`:
      * When `in_double` and `allow_dir_trailing_bs` and `bs == 1` and the char after `"` is end/delimiter,
        treat the single trailing `\\` before closing `"` in a `cd`/`pushd` directory operand as literal `\\`
        leaving `"` to close the quote.
      * Otherwise (standard CommandLineToArgvW, exact inverse of `subprocess.list2cmdline`), emit
        `"\\\\" * (bs // 2)` plus `'"'` when `bs` is odd (consuming `"` without toggling `in_double`).
    """
    n = len(text)
    end = index
    while end < n and text[end] == "\\":
        end += 1
    bs = end - index
    if end >= n or text[end] != '"':
        return end, "\\" * bs, False
    if (
        in_double
        and allow_dir_trailing_bs
        and bs == 1
        and (index + 2 >= n or text[index + 2] in " \t\r\n;|&")
    ):
        return index + 1, "\\", False
    slashes = "\\" * (bs // 2)
    if bs % 2 == 1:
        return end + 1, slashes + '"', True
    return end, slashes, False


def split_shell_tokens(segment, *, dialect=None):
    """Split a shell command segment into words under the resolved POSIX or Windows dialect."""
    if not segment:
        return []
    eff = resolve_command_dialect(segment, dialect=dialect)
    if eff == "posix":
        try:
            return shlex.split(segment, posix=True)
        except ValueError:
            return segment.split()
    tokens, buf, has_tok = [], [], False
    i, n = 0, len(segment)
    while i < n:
        ch = segment[i]
        if ch in " \t\r\n":
            if has_tok:
                tokens.append("".join(buf))
                buf, has_tok = [], False
            i += 1
            continue
        if ch == "\\":
            nxt, decoded, _ = scan_windows_backslashes(segment, i, in_double=False, allow_dir_trailing_bs=False)
            buf.append(decoded)
            has_tok = True
            i = nxt
            continue
        if ch == "'":
            end = segment.find("'", i + 1)
            if end == -1:
                return segment.split()
            buf.append(segment[i + 1 : end])
            has_tok = True
            i = end + 1
            continue
        if ch == '"':
            is_dir_operand = bool(tokens) and tokens[0].lower() in ("cd", "pushd")
            i += 1
            has_tok = True
            while i < n and segment[i] != '"':
                if segment[i] == "\\":
                    nxt, decoded, _ = scan_windows_backslashes(
                        segment, i, in_double=True, allow_dir_trailing_bs=is_dir_operand
                    )
                    buf.append(decoded)
                    i = nxt
                    continue
                buf.append(segment[i])
                i += 1
            if i >= n:
                return segment.split()
            i += 1
            continue
        buf.append(ch)
        has_tok = True
        i += 1
    if has_tok:
        tokens.append("".join(buf))
    return tokens


def is_python_executable(prog_name):
    """Single SSOT Python interpreter filename predicate shared by test_gate and invocation_error (C5)."""
    return bool(isinstance(prog_name, str) and _PYTHON_BIN_RE.match(normalize_executable_name(prog_name)))


def expand_env_split_string(token, next_token=None):
    """Single SSOT bounded safe expander for `env -S` / `--split-string` (C5).

    Returns `(expanded_tokens, consumed_count, ambiguous)`.
    Rejects macOS/GNU `env -S` syntax containing comments/escapes/variable expansion/shell metachars
    (`#`, `\\`, `$`, `;`, `|`, `&`, newlines, backticks) as `ambiguous=True` so neither test_gate nor
    invocation_error mis-parses platform-specific `-S` behavior.
    """
    if token in ("-S", "--split-string"):
        if next_token is None:
            return None, 0, True
        raw_s = next_token
        consumed = 2
    elif token.startswith("--split-string=") or (token.startswith("-S") and len(token) > 2):
        raw_s = token.split("=", 1)[1] if token.startswith("--split-string=") else token[2:]
        consumed = 1
    else:
        return None, 0, False
    if _UNSAFE_ENV_SPLIT_RE.search(raw_s):
        return None, 0, True
    try:
        expanded = shlex.split(raw_s)
    except ValueError:
        return None, 0, True
    return expanded, consumed, False


_ARCHITECTURES = ("-32", "-64", "-i386", "-x86_64", "-x86_64h", "-arm64", "-arm64e")
# The documented options of the wrappers that run a command, except env and xcrun: letters without a value, letters
# with one, long names without a value and long names with one. `command` has -v and -V too, which only look it up.
_WRAPPER_OPTIONS = {
    "command": ("p", "", "", ""),
    "exec": ("cl", "a", "", ""),
    "nohup": ("", "", "", ""),
    "setsid": ("cfw", "", "--ctty --fork --wait", ""),
    "time": ("ahlpqvV", "of", "--append --portability --quiet --verbose --version", "--output --format"),
    "timeout": ("fpv", "ks", "--foreground --preserve-status --verbose", "--kill-after --signal"),
    "gtimeout": ("fpv", "ks", "--foreground --preserve-status --verbose", "--kill-after --signal"),
    "nice": ("-0123456789", "n", "", "--adjustment"),
    "caffeinate": ("dimsu", "tw", "", ""),
    "stdbuf": ("", "ioe", "", "--input --output --error"),
    "arch": ("", "", " ".join((*_ARCHITECTURES, "-c")), "-arch -d -e"),
}


def skip_wrapper_options(wrapper, tokens, idx):
    """The index behind the options of a wrapper, which begin at `idx`, or None if the wrapper runs nothing.

    An option that the wrapper does not have stays in the place of the command."""
    flags, value_flags, names, value_names = _WRAPPER_OPTIONS[wrapper]
    lookups = "vV" if wrapper == "command" else ""
    while idx < len(tokens) and tokens[idx].startswith("-") and tokens[idx] != "-":
        option = tokens[idx]
        if option == "--":
            return idx + 1
        name, attached, _ = option.partition("=")
        if name in value_names.split():
            idx += not attached  # The value is the next word.
        elif option not in names.split():
            letters = option[1:].lstrip(flags + lookups)
            if letters and letters[0] in value_flags:
                idx += len(letters) == 1
            elif letters:
                return idx
            elif set(option) & set(lookups):
                return None
        idx += 1
    return min(idx, len(tokens))


def _cleared(env_overrides):
    """The overrides after an option that clears the environment, which keeps the options that choose the program."""
    return {"*": None, **{name: value for name, value in env_overrides.items() if name.startswith("-")}}


def peel_command_wrappers(tokens, *, cur_cwd=None, peel_xcrun_exec_flags=False, expand_env_split=True):
    """Single canonical wrapper/env peeler shared by test_gate and invocation_error (C5, C30).

    Returns `(cwd, env_overrides, remaining_tokens, aborted)` preserving empty-string tokens.
    In the overrides, a name with a dash is an option that chooses the program. It is no variable.
    """
    toks = [str(x) for x in tokens]
    env_overrides = {}
    cwd = Path(cur_cwd).resolve() if cur_cwd is not None else None
    idx = 0
    env_splits = 0
    while idx < len(toks):
        tok = toks[idx]
        if _ENV_ASSIGN_RE.match(tok):
            k, v = tok.split("=", 1)
            env_overrides[k] = v
            idx += 1
            continue
        base = normalize_executable_name(tok) if tok else ""
        if base == "env":
            env_start = idx
            idx += 1
            while idx < len(toks):
                t = toks[idx]
                if t == "--":
                    idx += 1
                    break
                if re.match(r"-[0iv]+[0ivaCPSu]", t):  # Combined, such as -iu NAME.
                    toks[idx:idx + 1] = [t[:2], "-" + t[2:]]
                    continue
                if t.startswith("-P") and len(t) > 2:
                    toks[idx:idx + 1] = ["-P", t[2:]]
                    continue
                if t in ("-P", "-a", "--argv0") and idx + 1 < len(toks):
                    if t == "-P":
                        env_overrides[t] = toks[idx + 1]
                    idx += 2
                    continue
                if t in ("-C", "--chdir") and idx + 1 < len(toks):
                    if cwd is not None:
                        cand = Path(toks[idx + 1]).expanduser()
                        cwd = (cand if cand.is_absolute() else (cwd / cand)).resolve()
                    idx += 2
                    continue
                if t.startswith("--chdir=") and len(t) > 8:
                    if cwd is not None:
                        cand = Path(t.split("=", 1)[1]).expanduser()
                        cwd = (cand if cand.is_absolute() else (cwd / cand)).resolve()
                    idx += 1
                    continue
                if t.startswith("-C") and len(t) > 2:
                    if cwd is not None:
                        cand = Path(t[2:]).expanduser()
                        cwd = (cand if cand.is_absolute() else (cwd / cand)).resolve()
                    idx += 1
                    continue
                if t in ("-i", "-", "--ignore-environment"):
                    env_overrides = _cleared(env_overrides)
                    idx += 1
                    continue
                if t in ("-S", "--split-string") or t.startswith("--split-string=") or (t.startswith("-S") and len(t) > 2):
                    if not expand_env_split:
                        # Legacy baseline mode: treat unknown `-S` flag as single token (for archive hash compat).
                        idx += 1
                        continue
                    expanded, consumed, ambiguous = expand_env_split_string(
                        t, toks[idx + 1] if idx + 1 < len(toks) else None
                    )
                    if ambiguous or expanded is None or env_splits >= _MAX_ENV_SPLIT_EXPANSIONS:
                        return cwd, env_overrides, toks[env_start:], True
                    env_splits += 1
                    toks = toks[:idx] + expanded + toks[idx + consumed:]
                    continue
                if t in ("-u", "--unset") and idx + 1 < len(toks):
                    env_overrides[toks[idx + 1]] = None
                    idx += 2
                    continue
                if t.startswith("--unset=") and len(t) > 8:
                    env_overrides[t.split("=", 1)[1]] = None
                    idx += 1
                    continue
                if t.startswith("-u") and len(t) > 2:
                    env_overrides[t[2:]] = None
                    idx += 1
                    continue
                if _ENV_ASSIGN_RE.match(t):
                    k, v = t.split("=", 1)
                    env_overrides[k] = v
                    idx += 1
                    continue
                if t.startswith("-"):
                    idx += 1
                    continue
                break
            continue
        if base == "xcrun":
            idx += 1
            if peel_xcrun_exec_flags:
                while idx < len(toks) and toks[idx].startswith("-") and toks[idx] != "--":
                    flag = toks[idx]
                    if flag in ("--sdk", "-sdk", "--toolchain", "-toolchain"):
                        if idx + 1 >= len(toks):
                            return cwd, env_overrides, toks[idx:], True
                        idx += 2
                    elif flag.startswith(("--sdk=", "-sdk=", "--toolchain=", "-toolchain=")):
                        idx += 1
                    elif flag in ("-v", "--verbose", "-l", "--log", "-n", "--no-cache", "-k", "--kill-cache", "-r", "--run"):
                        idx += 1
                    else:
                        return cwd, env_overrides, toks[idx:], True
            if toks[idx:idx + 1] == ["--"]:
                idx += 1
            continue
        if base in _WRAPPER_OPTIONS:
            behind = skip_wrapper_options(base, toks, idx + 1)
            if behind is None:
                break  # A lookup. With its own name in front, nobody takes its operand for the command.
            if base == "arch":  # Like env, it changes the environment of the command.
                for option, value in zip(toks[idx + 1:behind], [*toks[idx + 2:behind], ""]):
                    if option in ("-d", "-e"):
                        name, _, text = value.partition("=")
                        env_overrides[name] = text if option == "-e" else None
                    elif option == "-c":
                        env_overrides = _cleared(env_overrides)
                    elif option == "-arch" or option in _ARCHITECTURES:  # It tries them in this order.
                        name = value if option == "-arch" else option[1:]
                        env_overrides["-arch"] = f"{env_overrides.get('-arch', '')} {name}".strip()
            idx = behind
            if base in ("timeout", "gtimeout") and idx < len(toks) and not toks[idx].startswith("-"):
                idx += 1  # duration argument
            continue
        break
    return cwd, env_overrides, toks[idx:], False


def peel_npx_flags(rest):
    """Single SSOT npx/bunx leading-flag peeler shared by test_gate and invocation_error (C5)."""
    k = 0
    while k < len(rest):
        t = rest[k]
        if t == "--":
            k += 1
            break
        if t in ("-p", "--package", "-c", "--call") and k + 1 < len(rest):
            k += 2
            continue
        if t.startswith("-"):
            k += 1
            continue
        break
    return list(rest[k:])


def parse_python_invocation(rest):
    """Single SSOT Python CLI option parser shared by test_gate and invocation_error (C5).

    Returns `(kind, target, args)` where:
      - `kind == "query"`: `-V`/`--version`/`-h`/`--help`/`-?` exits without running tests.
      - `kind == "module"`: `target` is the exact case-sensitive module name, `args` is remaining argv.
      - `kind == "code"`: `-c` inline code execution (`target=None`).
      - `kind == "script"`: positional script path `target`, `args` is remaining argv.
      - `kind == "interactive"`: no module/code/script found (`target=None`).
    """
    j = 0
    while j < len(rest):
        opt = rest[j]
        if opt == "--":
            if j + 1 < len(rest):
                return "script", rest[j + 1], list(rest[j + 2:])
            return "interactive", None, []
        if opt == "-" or not opt.startswith("-"):
            return "script", opt, list(rest[j + 1:])
        if opt in ("-V", "--version", "-h", "--help", "--help-env", "--help-xoptions", "--help-all", "-?"):
            return "query", opt, []
        if opt == "-c":
            return "code", None, []
        if opt == "-m":
            if j + 1 < len(rest):
                return "module", rest[j + 1], list(rest[j + 2:])
            return "interactive", None, []
        if opt in ("-W", "-X", "-Q", "--check-hash-based-pycs"):
            j += 2 if j + 1 < len(rest) else 1
            continue
        if opt.startswith("--"):
            j += 1
            continue
        if len(opt) > 2:
            # Combined short flags (e.g. `-Bm unittest`, `-munittest`, `-BW ignore`, `-BWignore`, `-BV`, `-Bc '...'`).
            flags = opt[1:]
            consumed_next = False
            for k_idx, ch in enumerate(flags):
                if ch in ("V", "h", "?"):
                    return "query", opt, []
                if ch == "c":
                    return "code", None, []
                if ch in ("W", "X", "Q"):
                    if k_idx == len(flags) - 1 and j + 1 < len(rest):
                        consumed_next = True
                    break
                if ch == "m":
                    tail = flags[k_idx + 1:]
                    if tail:
                        return "module", tail, list(rest[j + 1:])
                    if j + 1 < len(rest):
                        return "module", rest[j + 1], list(rest[j + 2:])
                    return "interactive", None, []
            j += 2 if consumed_next else 1
            continue
        j += 1
    return "interactive", None, []


def detect_runner(exec_argv=None, command=None, *, dialect=None):
    """Identify the top-level CLI runner from exec_argv or command string via shared SSOT wrapper peeler (C5, C11)."""
    tokens = []
    if isinstance(exec_argv, (list, tuple)) and exec_argv:
        tokens = [str(x) for x in exec_argv]
    elif isinstance(command, str) and command.strip():
        cleaned = command.strip()
        eff_dialect = resolve_command_dialect(cleaned, dialect=dialect)
        while True:
            nxt = _LEADING_CD_RE.sub("", cleaned, count=1)
            if nxt == cleaned:
                break
            cleaned = nxt.strip()
        tokens = split_shell_tokens(cleaned, dialect=eff_dialect)
    _cwd, _env, rem, aborted = peel_command_wrappers(tokens, peel_xcrun_exec_flags=True, expand_env_split=True)
    if aborted or not rem or not rem[0]:
        return "wrapper"
    prog = normalize_executable_name(rem[0])
    rest = rem[1:]
    if prog in ("pytest", "py.test"):
        return "pytest"
    if prog == "cargo":
        return "cargo"
    if prog == "go":
        return "go"
    if prog == "swift":
        return "swift"
    if prog == "xcodebuild":
        return "xcodebuild"
    if prog == "jest":
        return "jest"
    if prog == "vitest":
        return "vitest"
    if prog == "ctest":
        return "ctest"
    if prog in ("npx", "bunx") and rest:
        sub_tokens = peel_npx_flags(rest)
        if sub_tokens:
            sub = normalize_executable_name(sub_tokens[0])
            if sub in ("jest", "vitest"):
                return sub
        return "wrapper"
    if is_python_executable(prog):
        py_kind, py_target, _py_args = parse_python_invocation(rest)
        if py_kind == "module" and isinstance(py_target, str):
            if py_target in ("pytest", "py.test"):
                return "pytest"
            if py_target == "unittest":
                return "unittest"
        return "wrapper"
    # bash, sh, zsh, make, just, npm, pnpm, yarn, bun, custom scripts -> wrapper (spawn failure proof ONLY)
    return "wrapper"


def _evaluate_runner_pre_exec(runner, *, exit_code, duration_ms, started, compile_or_runtime, runner_rejected, spawn_failure_kind=None):
    if spawn_failure_kind == "exec-not-found":
        return True
    if spawn_failure_kind in ("exec-permission", "exec-os-error"):
        return False
    profile = _RUNNER_PROFILES.get(runner)
    if profile is None:
        return False
    return bool(
        exit_code in profile["exit_codes"]
        and isinstance(duration_ms, int)
        and 0 <= duration_ms < MAX_PRE_EXEC_DURATION_MS
        and not started
        and not compile_or_runtime
        and runner_rejected
    )


def _redact_bounded_text(text):
    raw = text or ""
    for pat in _SECRET_PATTERNS:
        raw = pat.sub(lambda m: (m.group(1) + "[REDACTED]") if m.lastindex else "[REDACTED]", raw)
    return raw


def max_tier_enum(*tiers):
    best = "non-test"
    best_rank = 0
    for t in tiers:
        if t in TIER_RANK and TIER_RANK[t] > best_rank:
            best = t
            best_rank = TIER_RANK[t]
    return best


def redact_and_bound(text, *, chunk_bytes=MAX_CAPTURE_CHUNK):
    data = (text or "").encode("utf-8", errors="replace")
    if len(data) <= chunk_bytes * 2:
        return _redact_bounded_text(data.decode("utf-8", errors="replace"))
    head = data[:chunk_bytes].decode("utf-8", errors="ignore")
    tail = data[-chunk_bytes:].decode("utf-8", errors="ignore")
    return _redact_bounded_text(head) + "\n...[truncated]...\n" + _redact_bounded_text(tail)


def analyze_pre_exec_evidence(
    stdout_text,
    stderr_text,
    *,
    exit_code,
    duration_ms,
    spawn_failure_kind=None,
    runner=None,
    exec_argv=None,
    command=None,
):
    """Positive runner-scoped pre-execution invocation-error proof over dual-stream output (I-26, C11)."""
    combined = (stdout_text or "") + ("\n" if stdout_text and stderr_text else "") + (stderr_text or "")
    bounded = redact_and_bound(combined)
    digest = hashlib.sha256(bounded.encode("utf-8")).hexdigest()

    if spawn_failure_kind == "exec-not-found":
        return {"preExecUsageRejected": True, "outputEvidenceDigest": digest, "spawnFailureKind": spawn_failure_kind}
    if spawn_failure_kind in ("exec-permission", "exec-os-error"):
        return {"preExecUsageRejected": False, "outputEvidenceDigest": digest, "spawnFailureKind": spawn_failure_kind}
    if exit_code == 0:
        return {"preExecUsageRejected": False, "outputEvidenceDigest": digest, "spawnFailureKind": None}

    started = any(p.search(combined) for p in _TEST_STARTED_PATTERNS)
    compile_or_runtime = any(p.search(combined) for p in _COMPILE_OR_RUNTIME_ERROR_PATTERNS)
    eff_runner = runner if isinstance(runner, str) and runner else detect_runner(exec_argv=exec_argv, command=command)
    profile = _RUNNER_PROFILES.get(eff_runner)
    if profile is None:
        return {"preExecUsageRejected": False, "outputEvidenceDigest": digest, "spawnFailureKind": None}

    rejected = any(p.search(combined) for p in profile["patterns"])
    ok = _evaluate_runner_pre_exec(
        eff_runner,
        exit_code=exit_code,
        duration_ms=duration_ms,
        started=started,
        compile_or_runtime=compile_or_runtime,
        runner_rejected=rejected,
        spawn_failure_kind=None,
    )
    return {"preExecUsageRejected": ok, "outputEvidenceDigest": digest, "spawnFailureKind": None}


class _StreamCollector:
    """O(1)-memory bounded head/tail capture and runner-scoped streaming line matcher (C11, C20)."""

    MAX_LINE_BYTES = 8192

    def __init__(self, chunk_bytes=MAX_CAPTURE_CHUNK, *, runner="wrapper"):
        self.chunk_bytes = chunk_bytes
        self.runner = runner
        profile = _RUNNER_PROFILES.get(runner)
        self._runner_patterns = profile["patterns"] if profile is not None else ()
        self.head = bytearray()
        self.tail = bytearray()
        self.total_bytes = 0
        self._line_buf = bytearray()
        self.saw_test_started = False
        self.saw_usage_reject = False
        self.saw_compile_or_runtime = False

    def _scan_line(self, raw_line):
        if not raw_line:
            return
        line = raw_line.decode("utf-8", errors="replace")
        if not self.saw_test_started and any(p.search(line) for p in _TEST_STARTED_PATTERNS):
            self.saw_test_started = True
        if not self.saw_compile_or_runtime and any(p.search(line) for p in _COMPILE_OR_RUNTIME_ERROR_PATTERNS):
            self.saw_compile_or_runtime = True
        if self._runner_patterns and not self.saw_usage_reject and any(p.search(line) for p in self._runner_patterns):
            self.saw_usage_reject = True

    def feed(self, chunk):
        if not chunk:
            return
        self.total_bytes += len(chunk)
        rem_head = self.chunk_bytes - len(self.head)
        if rem_head > 0:
            self.head.extend(chunk[:rem_head])
        if len(chunk) >= self.chunk_bytes:
            self.tail = bytearray(chunk[-self.chunk_bytes:])
        else:
            self.tail.extend(chunk)
            if len(self.tail) > self.chunk_bytes:
                del self.tail[:-self.chunk_bytes]
        # Incremental line-level scanning with bounded partial line buffer
        self._line_buf.extend(chunk)
        while True:
            nl = self._line_buf.find(b"\n")
            if nl == -1:
                if len(self._line_buf) > self.MAX_LINE_BYTES:
                    self._scan_line(bytes(self._line_buf[:self.MAX_LINE_BYTES]))
                    del self._line_buf[:self.MAX_LINE_BYTES]
                break
            line_bytes = bytes(self._line_buf[:nl])
            del self._line_buf[:nl + 1]
            self._scan_line(line_bytes)

    def finish(self):
        if self._line_buf:
            self._scan_line(bytes(self._line_buf))
            self._line_buf.clear()

    def bounded_text(self):
        if self.total_bytes <= self.chunk_bytes:
            return _redact_bounded_text(self.head.decode("utf-8", errors="replace"))
        if self.total_bytes <= self.chunk_bytes * 2:
            overlap = self.chunk_bytes * 2 - self.total_bytes
            non_overlap_tail = bytes(self.tail[overlap:])
            full = bytes(self.head) + non_overlap_tail
            return _redact_bounded_text(full.decode("utf-8", errors="replace"))
        h = self.head.decode("utf-8", errors="ignore")
        t = self.tail.decode("utf-8", errors="ignore")
        return _redact_bounded_text(h) + "\n...[truncated]...\n" + _redact_bounded_text(t)


def verify_legacy_evidence_file(
    evidence_path, *, exit_code, duration_ms, command=None, runner=None, exec_argv=None,
):
    """Verify explicit runner-scoped pre-execution proof file for --reclassify-legacy (I-26, C11)."""
    p = Path(evidence_path)
    if not p.exists() or is_symlink_or_reparse_point(p) or not p.is_file():
        raise ValueError("LEGACY_EVIDENCE_INVALID: --evidence-file must be an existing regular non-symlink file")
    raw_bytes = p.read_bytes()
    if not raw_bytes.strip():
        raise ValueError("LEGACY_EVIDENCE_INVALID: --evidence-file is empty")
    text = raw_bytes.decode("utf-8", errors="replace")
    ev = analyze_pre_exec_evidence(
        text, "", exit_code=exit_code, duration_ms=duration_ms,
        spawn_failure_kind=None, runner=runner, exec_argv=exec_argv, command=command,
    )
    if not ev["preExecUsageRejected"]:
        raise ValueError(
            "INVOCATION_ERROR_EVIDENCE_REJECTED: legacy evidence file does not prove pre-execution argument rejection"
        )
    return hashlib.sha256(raw_bytes).hexdigest()


# A managed command starts through this program, so that its process group is recorded before anything of it runs. It
# waits for its orders and then becomes the command, with the same process ID, group, session and start identity. It
# uses built-in modules only, because every managed run waits for it. Without complete orders it ends.
_LAUNCHER = """
import marshal, posix, sys, _signal
if _signal.getsignal(_signal.SIGINT) is not _signal.SIG_IGN:
    _signal.signal(_signal.SIGINT, _signal.SIG_DFL)
orders, failure = int(sys.argv[1]), int(sys.argv[2])
posix.set_inheritable(failure, False)
data = b""
while True:
    chunk = posix.read(orders, 65536)
    if not chunk:
        break
    data += chunk
if len(data) < 8 or int.from_bytes(data[:8], "big") != len(data) - 8:
    posix._exit(1)
posix.close(orders)
paths, argv, env = marshal.loads(data[8:])
for name in ("SIGPIPE", "SIGXFZ", "SIGXFSZ"):
    if hasattr(_signal, name):
        _signal.signal(getattr(_signal, name), _signal.SIG_DFL)
code = 0
for path in paths:
    try:
        posix.execve(path, argv, env)
    except OSError as exc:
        # As in subprocess: the first error that is not about a missing file counts, else the last one.
        last = exc.errno
        if not code and not isinstance(exc, (FileNotFoundError, NotADirectoryError)):
            code = last
posix.write(failure, str(code or last).encode())
posix._exit(127)
"""


def _orders(exec_argv, env):
    """What the launcher reads: the candidates for the executable, the arguments and the environment."""
    argv = [os.fsencode(arg) for arg in exec_argv]
    if os.path.dirname(argv[0]):
        paths = [argv[0]]
    else:
        paths = [os.path.join(os.fsencode(place), argv[0]) for place in os.get_exec_path(env)]
    data = marshal.dumps((paths, argv, {os.fsencode(k): os.fsencode(v) for k, v in env.items()}))
    return len(data).to_bytes(8, "big") + data


def _spawn_failure(exc, started, runner, err):
    kind, exit_code = (("exec-not-found", 127) if isinstance(exc, FileNotFoundError)
                       else ("exec-permission", 126) if isinstance(exc, PermissionError) else ("exec-os-error", 127))
    err.write(f"t3-test-gate: failed to execute command: {exc}\n")
    duration_ms = max(0, int((time.monotonic() - started) * 1000))
    evidence = analyze_pre_exec_evidence("", str(exc), exit_code=exit_code, duration_ms=duration_ms,
                                         spawn_failure_kind=kind, runner=runner)
    return {"exitCode": exit_code, "durationMs": duration_ms, **evidence}


def _wait_for_end(pid):
    """Wait until this child has ended, and leave its exit status unread. So the ID still belongs to it afterwards."""
    if hasattr(os, "waitid"):
        try:
            os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT)
        except ChildProcessError:
            pass
        return
    # Python on macOS has no waitid before 3.13.
    with contextlib.closing(select.kqueue()) as queue:
        try:
            queue.control([select.kevent(pid, select.KQ_FILTER_PROC, select.KQ_EV_ADD, select.KQ_NOTE_EXIT)], 0)
        except ProcessLookupError:
            return  # It has ended already.
        queue.control(None, 1)


def _has_ended(pid, seconds):
    """Wait at most `seconds` for the end of this child, and leave its exit status unread."""
    if hasattr(select, "kqueue"):
        with contextlib.closing(select.kqueue()) as queue:
            try:
                queue.control([select.kevent(pid, select.KQ_FILTER_PROC, select.KQ_EV_ADD, select.KQ_NOTE_EXIT)], 0)
            except ProcessLookupError:
                return True
            return bool(queue.control(None, 1, max(0.0, seconds)))
    until, pause = time.monotonic() + seconds, 0.001
    while True:
        try:
            if os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT):
                return True
        except ChildProcessError:
            return True
        left = until - time.monotonic()
        if left <= 0:
            return False
        time.sleep(min(pause, left))
        pause = min(pause * 2, 0.05)


class _Launch:
    """The launcher process of one managed run and its two private pipes."""

    def __init__(self, cwd, start_new_session):
        orders, self._orders = os.pipe()
        self._failure, failure = os.pipe()
        try:
            self.proc = subprocess.Popen(
                [sys.executable, "-I", "-S", "-c", _LAUNCHER, str(orders), str(failure)],
                cwd=cwd, env={}, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                pass_fds=(orders, failure), start_new_session=start_new_session,
            )
        except BaseException:
            self.close()
            raise
        finally:
            os.close(orders)
            os.close(failure)
        self._is_reaped = False

    def close(self):
        """Close this side of the pipes. A launcher that still waits ends at once and starts nothing."""
        for name in ("_orders", "_failure"):
            fd = getattr(self, name)
            if fd is not None:
                setattr(self, name, None)
                os.close(fd)

    def start(self, orders, watch=None):
        """Let the launcher become the command. Returns the error number of a failed start, else None.

        With a watch, a deadline also ends the wait for the launcher. The supervisor then finds it expired."""
        if watch is not None:
            os.set_blocking(self._orders, False)  # Only this side of a private pipe.
        try:
            while orders:
                if not self._is_ready(watch, [], [self._orders]):
                    return None
                orders = orders[os.write(self._orders, orders):]
        except BrokenPipeError:
            # A signal ended the launcher. The exit status tells it.
            pass
        fd, self._orders = self._orders, None
        os.close(fd)
        code = b""
        while self._is_ready(watch, [self._failure], []):
            chunk = os.read(self._failure, 16)
            if not chunk:
                break
            code += chunk
        return int(code) if code else None

    @staticmethod
    def _is_ready(watch, readable, writable):
        """Wait for a private pipe. False when a deadline of the watch came first."""
        while watch is not None:
            left = watch.remaining()
            if any(select.select(readable, writable, [], left)):
                return True
            if watch.expired():
                return False
        return True

    def forward(self, signum, _frame=None):
        # No subprocess and no lock, because this runs in a signal handler. After the exit status is read, another
        # group can have this ID.
        if not self._is_reaped:
            try:
                os.killpg(self.proc.pid, signum)
            except OSError:
                pass

    def has_ended(self, seconds=0.0):
        """Whether the command has ended within this time. It stays unreaped, so its ID still belongs to it."""
        return self._is_reaped or self.proc.returncode is not None or _has_ended(self.proc.pid, seconds)

    def wait(self):
        # `forward` stops before the exit status is read, because the ID is free after that.
        if self.proc.returncode is None:
            _wait_for_end(self.proc.pid)
        self._is_reaped = True
        return self.proc.wait()

    def cleanup_after_exit(self):
        """No-op on POSIX; Windows overrides this to terminate remaining job processes before pipe joins."""

    def discard(self):
        """End a launcher that got no orders."""
        self.close()
        self.wait()
        self.proc.stdout.close()
        self.proc.stderr.close()


def _forwarded_signals():
    """A hangup of the terminal does not reach the session of the command by itself. Under nohup it must not."""
    hangup = ()
    if hasattr(signal, "SIGHUP") and signal.getsignal(signal.SIGHUP) is not signal.SIG_IGN:
        hangup = (signal.SIGHUP,)
    return (signal.SIGTERM, signal.SIGINT, *hangup)


def run_managed_with_tee(exec_argv, *, cwd, env, on_started=None, start_new_session=True, runner=None, on_running=None,
                         watch=None, on_timeout=None, streams=None, stops_unread=False):
    """Run managed command with shell=False, live unbuffered terminal streaming (C27), and runner-scoped O(1)-memory analysis (C11, C20).

    The command starts only after `on_started(pgid)` has returned. With the result False nothing of it runs, and the
    result has `notStarted`. `on_running()` is called when the command has started.

    With a `watch`, `on_timeout(launch)` ends the group of a command that has reached a deadline. Its return value is
    then the `timeout` of the result. `streams` replaces stdout and stderr with writers of bytes. With `stops_unread`,
    a stream whose reader has gone is not read any more, so that the command gets SIGPIPE as without this process."""
    out, err = streams or (getattr(sys.stdout, "buffer", sys.stdout), sys.stderr)
    started = time.monotonic()
    runner = runner or detect_runner(exec_argv=exec_argv)
    if is_windows():
        from platform_compat import _win32_launch
        orders = None
        try:
            launch = _win32_launch.WindowsLaunch(exec_argv, cwd=cwd, env=env, start_new_session=start_new_session)
        except OSError as exc:
            return _spawn_failure(exc, started, runner, err)
    else:
        orders = _orders(exec_argv, env)
        try:
            launch = _Launch(cwd, start_new_session)
        except OSError as exc:
            return _spawn_failure(exc, started, runner, err)
    previous = {signum: signal.signal(signum, launch.forward) for signum in _forwarded_signals()}

    def restore_signals():
        while previous:
            signal.signal(*previous.popitem())

    try:
        if on_started is not None and on_started(launch.proc.pid) is False:
            launch.discard()
            evidence = analyze_pre_exec_evidence("", "", exit_code=1, duration_ms=0, runner="wrapper")
            return {"exitCode": 1, "durationMs": 0, **evidence, "notStarted": True}
        started = time.monotonic()
        if watch is not None:
            watch.start()
        code = launch.start(orders, watch)
        if code is not None:
            launch.discard()
            return _spawn_failure(OSError(code, os.strerror(code), exec_argv[0]), started, runner, err)
        return _tee(launch, started, runner, on_running, restore_signals, (out, getattr(err, "buffer", err)), watch,
                    on_timeout, stops_unread)
    finally:
        # After an exception the launcher still waits. This ends it without a start.
        launch.close()
        restore_signals()


def _is_expired(launch, watch):
    """Supervise the command. False when it has ended by itself, True when a deadline won and is frozen.

    An end that was not seen before its deadline is late. Nothing after the deadline accepts it."""
    from policy.run_watch import STALLED
    while True:
        left = watch.remaining()
        if launch.has_ended(1.0 if left is None else min(left, 1.0)):
            return False
        if watch.expired() == STALLED:
            # After a suspension, the output of the meantime is still in the pipe. The readers get a moment for it, and
            # only such output can move the quiet deadline. The total time goes on.
            time.sleep(0.05)
        if watch.freeze():
            return True


def _tee(launch, started, runner, on_running, restore_signals, streams, watch=None, on_timeout=None,
         stops_unread=False):
    """Stream the output of the running command until it ends, and describe its result."""
    out_collector = _StreamCollector(runner=runner)
    err_collector = _StreamCollector(runner=runner)
    proc = launch.proc

    def _pump(pipe, dest, collector, is_stderr):
        fd = pipe.fileno()
        try:
            while True:
                # Use unbuffered os.read() so flushed progress lines stream immediately without waiting for 4KB/EOF (C27).
                try:
                    chunk = os.read(fd, 4096)
                except OSError:
                    break
                if not chunk:
                    break
                # Observed before it is passed on, so a slow reader of our output hides nothing from the watch.
                collector.feed(chunk)
                if watch is not None:
                    watch.feed(chunk, is_stderr=is_stderr)
                try:
                    dest.write(chunk)
                    dest.flush()
                except OSError:
                    pass
                if stops_unread and getattr(dest, "is_closed_outside", False):
                    break
        finally:
            collector.finish()
            try:
                pipe.close()
            except OSError:
                pass

    t_out = threading.Thread(target=_pump, args=(proc.stdout, streams[0], out_collector, False), daemon=True)
    t_err = threading.Thread(target=_pump, args=(proc.stderr, streams[1], err_collector, True), daemon=True)
    t_out.start()
    t_err.start()

    if on_running is not None:
        on_running()
    timeout = None
    if watch is not None and _is_expired(launch, watch):
        timeout = on_timeout(launch)
        exec_rc = TIMEOUT_EXIT_CODE  # The end of the command after a signal is no result of it.
    else:
        exec_rc = launch.wait()
    restore_signals()
    launch.cleanup_after_exit()
    t_out.join(timeout=2.0)
    t_err.join(timeout=2.0)

    duration_ms = max(0, int((time.monotonic() - started) * 1000))
    out_b = out_collector.bounded_text()
    err_b = err_collector.bounded_text()
    combined_bounded = out_b + ("\n" if out_b and err_b else "") + err_b
    digest = hashlib.sha256(combined_bounded.encode("utf-8")).hexdigest()
    if timeout is not None:
        return {"exitCode": exec_rc, "durationMs": watch.freeze()["elapsedMs"], "preExecUsageRejected": False,
                "outputEvidenceDigest": digest, "spawnFailureKind": None, "timeout": timeout,
                "tails": tuple((bytes(each.tail), each.total_bytes) for each in (out_collector, err_collector))}
    if exec_rc == 0:
        pre_exec = False
    else:
        pre_exec = _evaluate_runner_pre_exec(
            runner,
            exit_code=exec_rc,
            duration_ms=duration_ms,
            started=(out_collector.saw_test_started or err_collector.saw_test_started),
            compile_or_runtime=(out_collector.saw_compile_or_runtime or err_collector.saw_compile_or_runtime),
            runner_rejected=(out_collector.saw_usage_reject or err_collector.saw_usage_reject),
            spawn_failure_kind=None,
        )
    return {
        "exitCode": exec_rc,
        "durationMs": duration_ms,
        "preExecUsageRejected": pre_exec,
        "outputEvidenceDigest": digest,
        "spawnFailureKind": None,
    }


def _rev_int(rec):
    val = rec.get("gateRevision")
    return val if isinstance(val, int) and not isinstance(val, bool) and val >= 0 else None


def _fail_ts(rec):
    return rec.get("diagnosedAt") or rec.get("failedAt") or ""


def _order_key(rec, idx):
    rev = _rev_int(rec)
    return (1 if rev is not None else 0, rev if rev is not None else -1, _fail_ts(rec), idx)


def _pass_satisfies(pass_rec, ob):
    if (pass_rec.get("commandHash") or "") != ob["suiteKey"]:
        return False
    pass_tier = pass_rec.get("actualTier") or pass_rec.get("tier") or "task-full"
    if TIER_RANK.get(pass_tier, 2) < TIER_RANK.get(ob["requiredTier"], 2):
        return False
    p_rev = _rev_int(pass_rec)
    f_rev = ob["minRev"]
    if p_rev is not None and f_rev is not None:
        return p_rev > f_rev
    p_ts = pass_rec.get("recordedAt") or ""
    return bool(p_ts) and p_ts >= ob["minTs"]


def resolve_unsatisfied_obligations(tg, head_sha):
    """Single SSOT obligation resolver shared by state.py, test_gate.py, and mirrored in t3-cr-state.sh (I-26).

    Emits both:
      1) Acyclic invocation-error chain terminal targets (with max requiredTier, terminal correctedTier, max rev/ts)
      2) Every unrecovered non-invocation-error real failure (including intermediate chain nodes)
    """
    from policy import build_evidence
    failures = [
        (idx, f) for idx, f in enumerate(tg.get("failureHistory") or [])
        if isinstance(f, dict) and f.get("headSha") == head_sha
    ]
    code_defects = [f for _, f in failures if f.get("causeCategory") in CODE_DEFECT_CAUSES]
    if code_defects:
        return {"codeDefects": code_defects, "cycleError": None, "obligations": []}

    # Index latest outgoing invocation-error edge per source commandHash on current HEAD.
    inv_records = [(idx, f) for idx, f in failures if f.get("causeCategory") == "invocation-error"]
    real_records = [(idx, f) for idx, f in failures if f.get("causeCategory") not in CODE_DEFECT_CAUSES and f.get("causeCategory") != "invocation-error"]

    # Map (source hash, evidence kind) -> list of invocation-error records sorted chronologically. A command can change
    # its kind with the policy, and the correction of a build says nothing about a test.
    edges_by_src = {}
    for idx, f in inv_records:
        src = (f.get("commandHash") or "", build_evidence.failure_kind(f))
        edges_by_src.setdefault(src, []).append((idx, f))
    for src in edges_by_src:
        edges_by_src[src].sort(key=lambda pair: _order_key(pair[1], pair[0]))

    raw_obligations = []
    # 1. Resolve each invocation-error record along outgoing edges to its terminal target T
    for idx, start_rec in inv_records:
        visited = set()
        cur_rec = start_rec
        cur_idx = idx
        req_tier = start_rec.get("actualTier") or start_rec.get("tier") or "task-full"
        max_rev = _rev_int(start_rec)
        max_ts = _fail_ts(start_rec)
        sources = [start_rec.get("commandHash") or ""]
        depth = 0
        while True:
            src_hash = cur_rec.get("commandHash") or ""
            tgt_hash = cur_rec.get("correctedCommandHash") or ""
            if not tgt_hash:
                return {"codeDefects": [], "cycleError": "INVOCATION_ERROR_MISSING_CORRECTED_TARGET", "obligations": []}
            if src_hash in visited or tgt_hash == src_hash:
                return {"codeDefects": [], "cycleError": "INVOCATION_CHAIN_CYCLE", "obligations": []}
            visited.add(src_hash)
            depth += 1
            if depth > MAX_CHAIN_DEPTH:
                return {"codeDefects": [], "cycleError": "INVOCATION_CHAIN_CYCLE", "obligations": []}

            cur_tier = cur_rec.get("actualTier") or cur_rec.get("tier") or "task-full"
            req_tier = max_tier_enum(req_tier, cur_tier)
            c_rev = _rev_int(cur_rec)
            if c_rev is not None and (max_rev is None or c_rev > max_rev):
                max_rev = c_rev
            c_ts = _fail_ts(cur_rec)
            if c_ts > max_ts:
                max_ts = c_ts

            # Follow a newer outgoing invocation-error edge from tgt_hash if one exists
            next_candidates = [
                pair for pair in edges_by_src.get((tgt_hash, build_evidence.failure_kind(start_rec)), [])
                if _order_key(pair[1], pair[0]) > _order_key(cur_rec, cur_idx)
            ]
            if not next_candidates:
                if tgt_hash in visited:
                    return {"codeDefects": [], "cycleError": "INVOCATION_CHAIN_CYCLE", "obligations": []}
                tgt_tier = cur_rec.get("correctedTier")
                if tgt_tier not in TIER_RANK:
                    tgt_tier = req_tier
                raw_obligations.append({
                    "kind": "invocation-chain",
                    "evidenceKind": build_evidence.failure_kind(start_rec),
                    "suiteKey": tgt_hash,
                    "requiredTier": req_tier,
                    "targetTier": tgt_tier,
                    "minRev": max_rev,
                    "minTs": max_ts,
                    "sourceHashes": list(sources),
                })
                break
            cur_idx, cur_rec = next_candidates[-1]
            sources.append(tgt_hash)

    # 2. Add every real failure (including intermediate nodes in any chain) as an independent obligation
    for _, f in real_records:
        ch = f.get("commandHash") or ""
        t = f.get("actualTier") or f.get("tier") or "task-full"
        raw_obligations.append({
            "kind": "real-failure",
            "evidenceKind": build_evidence.failure_kind(f),
            "suiteKey": ch,
            "requiredTier": t,
            "targetTier": t,
            "minRev": _rev_int(f),
            "minTs": _fail_ts(f),
            "sourceHashes": [ch],
        })

    # Merge obligations targeting the same suiteKey by taking strictest tier & latest rev/ts. Builds and verification
    # stay apart, so a later build failure cannot reopen a verification failure that its own pass has settled.
    merged = {}
    for ob in raw_obligations:
        key = (ob["suiteKey"], ob["evidenceKind"])
        if key not in merged:
            merged[key] = dict(ob)
            continue
        cur = merged[key]
        cur["requiredTier"] = max_tier_enum(cur["requiredTier"], ob["requiredTier"])
        cur["targetTier"] = max_tier_enum(cur["targetTier"], ob["targetTier"])
        if ob["minRev"] is not None and (cur["minRev"] is None or ob["minRev"] > cur["minRev"]):
            cur["minRev"] = ob["minRev"]
        if ob["minTs"] > cur["minTs"]:
            cur["minTs"] = ob["minTs"]
        if ob["kind"] == "real-failure":
            cur["kind"] = "real-failure"
        for sh in ob["sourceHashes"]:
            if sh not in cur["sourceHashes"]:
                cur["sourceHashes"].append(sh)

    passes = {
        kind: [r for r in build_evidence.passes_for(tg, kind) if isinstance(r, dict) and r.get("headSha") == head_sha]
        for kind in (BUILD, VERIFICATION)
    }
    unsatisfied = [
        ob for ob in merged.values()
        if not any(_pass_satisfies(p, ob) for p in passes[ob["evidenceKind"]])
    ]
    return {"codeDefects": [], "cycleError": None, "obligations": unsatisfied}


def suite_satisfies_unsatisfied_obligation(tg, head_sha, suite_key, evidence_kind):
    """Whether a pass of this kind for this suite can settle an open obligation."""
    from policy import build_evidence
    if not suite_key:
        return False
    res = resolve_unsatisfied_obligations(tg, head_sha)
    if res["codeDefects"] or res["cycleError"]:
        return False
    return any(ob["suiteKey"] == suite_key and build_evidence.satisfies(evidence_kind, ob["evidenceKind"])
               for ob in res["obligations"])


def needs_repo_wide_unlock(tg, head_sha, evidence_kind, *, target_suite_key=None, target_tier=None):
    from policy import build_evidence
    res = resolve_unsatisfied_obligations(tg, head_sha)
    if res["codeDefects"] or res["cycleError"]:
        return False
    for ob in res["obligations"]:
        if not build_evidence.satisfies(evidence_kind, ob["evidenceKind"]):
            continue
        if ob["requiredTier"] == "repo-wide" or ob["targetTier"] == "repo-wide":
            return True
        if target_suite_key and ob["suiteKey"] == target_suite_key and target_tier == "repo-wide":
            return True
    return False
