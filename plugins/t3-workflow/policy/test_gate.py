"""Hard-enforced tiered test gate: stage state machine, 3-tier command classifier,
cross-worktree inheritance, multi-harness PreToolUse hooks and idempotent hook installer.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import tempfile

from communication.contracts import ROOT, decode, encode, require
from communication.state import common, git, project_key

TIERS = ("non-test", "focused", "task-full", "repo-wide")
TIER_RANK = {name: idx for idx, name in enumerate(TIERS)}
SCOPES = ("focused-only", "final-gate")
PURPOSES = ("stage3-final", "stage2-final", "direct-final", "standard-final", "override")
FAILURE_CAUSES = (
    "focused-scope-gap",
    "cross-module-regression",
    "red-spec-mismatch",
    "flaky-or-env",
    "stale-fixture-or-state",
)
CODE_DEFECT_CAUSES = frozenset({"focused-scope-gap", "cross-module-regression", "red-spec-mismatch"})
ENV_CAUSES = frozenset({"flaky-or-env", "stale-fixture-or-state"})

DEFAULT_POLICY = {
    "v": 1,
    "maxFocusedTargets": 3,
    "allowRepoWideInFinalGate": False,
    "allowWholeTargetInFocused": False,
    "strictUnknownScripts": False,
    "focusedPatterns": [],
    "taskFullPatterns": [],
    "repoWidePatterns": [],
    "allowCommands": [],
    "customRunners": [],
}

TRANSPARENT_WRAPPERS = frozenset({"time", "nohup", "command", "exec", "setsid", "xcrun"})
SHELL_BINARIES = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
GENERIC_FOCUS_FLAGS = frozenset({
    "--only-testing", "-only-testing", "--filter", "-k", "--target",
    "--class", "--test", "--tests", "-t", "--file", "--suite", "--case", "--id",
})
GENERIC_FULL_FLAGS = frozenset({"--all", "--full", "--full-suite", "--repo-wide", "--workspace", "--all-targets"})
RUNNER_SCRIPT_RE = re.compile(
    r"(?:^|/)(?:run[-_]?tests?|test[-_]?all|run[-_]?all[-_]?tests?|scripts/tests?)(?:\.[A-Za-z0-9]+)?$",
    re.IGNORECASE,
)
UNKNOWN_TEST_SCRIPT_RE = re.compile(r"(?:^|/)[^/]*test[^/]*\.(?:sh|bash|zsh|py|mjs|js|rb)$", re.IGNORECASE)
ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")
WILDCARD_FILTER_RE = re.compile(r"^[\.\*\+\^\$\?\[\]\(\)\|\\]+$")
HOOK_MARKER = "t3-test-gate.py"
ANTIGRAVITY_HOOK_KEY = "yoyo-t3-test-gate"


def now_utc():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_utc(text):
    if not text:
        return None
    try:
        return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def default_test_gate():
    return {
        "scope": "focused-only",
        "lease": None,
        "verifiedFullRuns": [],
        "pendingFailureDiagnosis": None,
        "failureHistory": [],
        "overrides": [],
        "blockedCount": 0,
    }


def command_hash(cmd):
    return hashlib.sha256(cmd.strip().encode("utf-8", errors="replace")).hexdigest()


def command_summary(cmd, limit=180):
    compact = " ".join(cmd.strip().split())
    return compact if len(compact) <= limit else compact[: limit - 3] + "..."


def _check_regex_list(items, name):
    require(isinstance(items, list) and len(items) <= 64, f"{name} must be an array (<=64)")
    for i, pat in enumerate(items):
        require(isinstance(pat, str) and 1 <= len(pat) <= 512, f"{name}[{i}] must be a non-empty string")
        try:
            re.compile(pat)
        except re.error as exc:
            raise ValueError(f"invalid regex in {name}[{i}]: {exc}") from None


def validate_policy(data):
    """Validate a single project or layer test-policy document."""
    require(isinstance(data, dict), "test-policy must be a JSON object")
    allowed = set(DEFAULT_POLICY)
    extra = set(data) - allowed
    require(not extra, f"unexpected test-policy key(s): {', '.join(sorted(extra))}")
    require(type(data.get("v")) is int and data["v"] == 1, "test-policy v must be integer 1")
    if "maxFocusedTargets" in data:
        v = data["maxFocusedTargets"]
        require(type(v) is int and 1 <= v <= 50, "maxFocusedTargets must be integer 1..50")
    for key in ("allowRepoWideInFinalGate", "allowWholeTargetInFocused", "strictUnknownScripts"):
        if key in data:
            require(type(data[key]) is bool, f"{key} must be boolean")
    for key in ("focusedPatterns", "taskFullPatterns", "repoWidePatterns", "allowCommands"):
        if key in data:
            _check_regex_list(data[key], key)
    if "customRunners" in data:
        runners = data["customRunners"]
        require(isinstance(runners, list) and len(runners) <= 32, "customRunners must be an array (<=32)")
        runner_keys = {"name", "commandPattern", "focusFlags", "taskFullFlags", "repoWideFlags", "defaultWithoutFocus"}
        for i, item in enumerate(runners):
            require(isinstance(item, dict), f"customRunners[{i}] must be an object")
            bad = set(item) - runner_keys
            require(not bad, f"customRunners[{i}] unexpected key(s): {', '.join(sorted(bad))}")
            require(isinstance(item.get("name"), str) and 1 <= len(item["name"].strip()) <= 128,
                    f"customRunners[{i}].name required")
            pat = item.get("commandPattern")
            require(isinstance(pat, str) and 1 <= len(pat) <= 512, f"customRunners[{i}].commandPattern required")
            try:
                re.compile(pat)
            except re.error as exc:
                raise ValueError(f"invalid regex in customRunners[{i}].commandPattern: {exc}") from None
            for fk in ("focusFlags", "taskFullFlags", "repoWideFlags"):
                if fk in item:
                    vals = item[fk]
                    require(isinstance(vals, list) and len(vals) <= 32
                            and all(isinstance(s, str) and 1 <= len(s) <= 128 for s in vals),
                            f"customRunners[{i}].{fk} must be array of strings")
            if "defaultWithoutFocus" in item:
                require(item["defaultWithoutFocus"] in ("focused", "task-full", "repo-wide"),
                        f"customRunners[{i}].defaultWithoutFocus invalid")
    return data


def _read_safe_json(path):
    if not path.exists():
        return None
    require(not path.is_symlink() and path.is_file(), f"unsafe policy file: {path}")
    return decode(path.read_bytes())


def _merge_policy(base, layer):
    out = dict(base)
    for k in ("maxFocusedTargets", "allowRepoWideInFinalGate", "allowWholeTargetInFocused", "strictUnknownScripts"):
        if k in layer:
            out[k] = layer[k]
    for k in ("focusedPatterns", "taskFullPatterns", "repoWidePatterns", "allowCommands"):
        if k in layer:
            out[k] = list(out[k]) + list(layer[k])
    if "customRunners" in layer:
        by_name = {r["name"]: r for r in out["customRunners"]}
        for r in layer["customRunners"]:
            by_name[r["name"]] = r
        out["customRunners"] = list(by_name.values())
    return out


def user_policy_path():
    override = os.environ.get("T3_TEST_POLICY_CONFIG")
    return Path(override).expanduser() if override else Path.home() / ".config/t3-workflow/test-policy.json"


def load_policy(repo_root=None, project_id=None):
    """Load merged test-gate policy: defaults -> user default -> repo .t3-test-policy.json -> user project override."""
    merged = json.loads(json.dumps(DEFAULT_POLICY))
    sources = []

    user_file = user_policy_path()
    user_data = None
    try:
        user_data = _read_safe_json(user_file)
    except (OSError, ValueError):
        user_data = None

    if isinstance(user_data, dict):
        if "default" in user_data or "projects" in user_data:
            if isinstance(user_data.get("default"), dict):
                layer = dict(user_data["default"], v=user_data.get("v", 1))
                try:
                    validate_policy(layer)
                    merged = _merge_policy(merged, layer)
                    sources.append(str(user_file) + "#default")
                except ValueError:
                    pass
        else:
            try:
                validate_policy(user_data)
                merged = _merge_policy(merged, user_data)
                sources.append(str(user_file))
            except ValueError:
                pass

    if repo_root is not None:
        proj_file = Path(repo_root) / ".t3-test-policy.json"
        proj_data = None
        try:
            proj_data = _read_safe_json(proj_file)
        except (OSError, ValueError):
            proj_data = None
        if isinstance(proj_data, dict):
            try:
                validate_policy(proj_data)
                merged = _merge_policy(merged, proj_data)
                sources.append(str(proj_file))
            except ValueError:
                pass

    if isinstance(user_data, dict) and isinstance(user_data.get("projects"), dict):
        projects = user_data["projects"]
        keys = []
        if project_id:
            keys.append(project_id)
        if repo_root is not None:
            keys.append(Path(repo_root).name)
        for key in keys:
            if key in projects and isinstance(projects[key], dict):
                layer = dict(projects[key], v=user_data.get("v", 1))
                try:
                    validate_policy(layer)
                    merged = _merge_policy(merged, layer)
                    sources.append(f"{user_file}#projects.{key}")
                except ValueError:
                    pass
                break

    return merged, sources


# --------------------------------------------------------- Shell & Classifier ----

def _extract_command_substitutions(text):
    """Extract inner command strings from $(...) and `...` outside single quotes."""
    subs = []
    n = len(text)
    i = 0
    in_single = False
    in_double = False
    while i < n:
        ch = text[i]
        if ch == "\\" and not in_single and i + 1 < n:
            i += 2
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            i += 1
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            i += 1
            continue
        if not in_single:
            if ch == "$" and i + 1 < n and text[i + 1] == "(":
                depth = 1
                j = i + 2
                s_q = False
                d_q = False
                while j < n and depth > 0:
                    c = text[j]
                    if c == "\\" and not s_q and j + 1 < n:
                        j += 2
                        continue
                    if c == "'" and not d_q:
                        s_q = not s_q
                    elif c == '"' and not s_q:
                        d_q = not d_q
                    elif not s_q and not d_q:
                        if c == "(":
                            depth += 1
                        elif c == ")":
                            depth -= 1
                    j += 1
                if depth == 0:
                    inner = text[i + 2 : j - 1].strip()
                    if inner:
                        subs.append(inner)
                    i = j
                    continue
            if ch == "`":
                j = i + 1
                while j < n:
                    if text[j] == "\\" and j + 1 < n:
                        j += 2
                        continue
                    if text[j] == "`":
                        inner = text[i + 1 : j].strip()
                        if inner:
                            subs.append(inner)
                        i = j + 1
                        break
                    j += 1
                else:
                    i += 1
                continue
        i += 1
    return subs


def split_shell_segments(command):
    """Split shell command into executable segments on ;, &&, ||, |, &, newlines."""
    segments = []
    buf = []
    n = len(command)
    i = 0
    in_single = False
    in_double = False
    paren_depth = 0
    while i < n:
        ch = command[i]
        if ch == "\\" and not in_single and i + 1 < n:
            buf.append(ch)
            buf.append(command[i + 1])
            i += 2
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            buf.append(ch)
            i += 1
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            buf.append(ch)
            i += 1
            continue
        if not in_single and not in_double:
            if ch == "(" and not (i > 0 and command[i - 1] == "$"):
                paren_depth += 1
                if paren_depth == 1 and not "".join(buf).strip():
                    i += 1
                    continue
            elif ch == ")" and paren_depth > 0:
                paren_depth -= 1
                if paren_depth == 0:
                    seg = "".join(buf).strip()
                    if seg:
                        segments.append(seg)
                    buf = []
                    i += 1
                    continue
            elif ch == "$" and i + 1 < n and command[i + 1] == "(":
                # Keep $(...) intact inside the segment for command-substitution extraction.
                sub_depth = 1
                buf.append(ch)
                buf.append("(")
                i += 2
                s_q = False
                d_q = False
                while i < n and sub_depth > 0:
                    c = command[i]
                    buf.append(c)
                    if c == "\\" and not s_q and i + 1 < n:
                        buf.append(command[i + 1])
                        i += 2
                        continue
                    if c == "'" and not d_q:
                        s_q = not s_q
                    elif c == '"' and not s_q:
                        d_q = not d_q
                    elif not s_q and not d_q:
                        if c == "(":
                            sub_depth += 1
                        elif c == ")":
                            sub_depth -= 1
                    i += 1
                continue
            if paren_depth == 0:
                if ch in ";\n":
                    seg = "".join(buf).strip()
                    if seg:
                        segments.append(seg)
                    buf = []
                    i += 1
                    continue
                if ch in "|&":
                    seg = "".join(buf).strip()
                    if seg:
                        segments.append(seg)
                    buf = []
                    if i + 1 < n and command[i + 1] == ch:
                        i += 2
                    else:
                        i += 1
                    continue
        buf.append(ch)
        i += 1
    tail = "".join(buf).strip()
    if tail:
        segments.append(tail)
    return segments


def _safe_split_tokens(segment):
    try:
        return shlex.split(segment, posix=True)
    except ValueError:
        return segment.split()


def _strip_redirections(tokens):
    out = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in (">", ">>", "2>", "2>>", "&>", "1>", "<", "2>&1"):
            if tok != "2>&1":
                i += 2
            else:
                i += 1
            continue
        if re.match(r"^(?:[0-9]*>>?|[0-9]*<|&>)", tok):
            i += 1
            continue
        out.append(tok)
        i += 1
    return out


def expand_commands(command, base_cwd, depth=0):
    """Expand a shell command into [(effective_cwd, raw_segment, unwrapped_tokens)] recursively."""
    if depth > 5 or not command or not command.strip():
        return []
    results = []
    cur_cwd = Path(base_cwd)

    for seg in split_shell_segments(command):
        # Also inspect any command substitutions inside this segment.
        for sub in _extract_command_substitutions(seg):
            results.extend(expand_commands(sub, cur_cwd, depth + 1))

        tokens = _strip_redirections(_safe_split_tokens(seg))
        if not tokens:
            continue

        # Track cd / pushd for subsequent segments.
        if tokens[0] in ("cd", "pushd"):
            target = next((t for t in tokens[1:] if not t.startswith("-")), None)
            if target:
                cand = Path(target).expanduser()
                cur_cwd = (cand if cand.is_absolute() else (cur_cwd / cand)).resolve()
            results.append((cur_cwd, seg, tokens))
            continue

        # Unwrap leading env vars and transparent command wrappers.
        seg_cwd = cur_cwd
        idx = 0
        while idx < len(tokens):
            tok = tokens[idx]
            if ENV_ASSIGN_RE.match(tok):
                idx += 1
                continue
            base = Path(tok).name
            if base == "env":
                idx += 1
                while idx < len(tokens):
                    t = tokens[idx]
                    if t in ("-C", "--chdir") and idx + 1 < len(tokens):
                        cand = Path(tokens[idx + 1]).expanduser()
                        seg_cwd = (cand if cand.is_absolute() else (seg_cwd / cand)).resolve()
                        idx += 2
                    elif t.startswith("-C") and len(t) > 2:
                        cand = Path(t[2:]).expanduser()
                        seg_cwd = (cand if cand.is_absolute() else (seg_cwd / cand)).resolve()
                        idx += 1
                    elif t in ("-u", "--unset") and idx + 1 < len(tokens):
                        idx += 2
                    elif t.startswith("-") or ENV_ASSIGN_RE.match(t):
                        idx += 1
                    else:
                        break
                continue
            if base in TRANSPARENT_WRAPPERS:
                idx += 1
                if base == "time":
                    while idx < len(tokens) and tokens[idx].startswith("-"):
                        idx += 1
                continue
            if base == "nice":
                idx += 1
                if idx < len(tokens) and tokens[idx] == "-n" and idx + 1 < len(tokens):
                    idx += 2
                elif idx < len(tokens) and tokens[idx].startswith("-"):
                    idx += 1
                continue
            if base == "timeout":
                idx += 1
                while idx < len(tokens) and tokens[idx].startswith("-"):
                    if tokens[idx] in ("-s", "-k", "--signal", "--kill-after") and idx + 1 < len(tokens):
                        idx += 2
                    else:
                        idx += 1
                if idx < len(tokens):
                    idx += 1  # duration
                continue
            if base == "caffeinate":
                idx += 1
                while idx < len(tokens) and tokens[idx].startswith("-"):
                    if tokens[idx] in ("-t", "-w") and idx + 1 < len(tokens):
                        idx += 2
                    else:
                        idx += 1
                continue
            if base == "arch":
                idx += 1
                while idx < len(tokens) and tokens[idx].startswith("-"):
                    idx += 1
                continue
            break

        unwrapped = tokens[idx:]
        if not unwrapped:
            continue

        # Track git -C / make -C directory hints for governing state lookup.
        first_base = Path(unwrapped[0]).name
        if first_base in ("git", "make") and len(unwrapped) >= 3:
            for k in range(1, len(unwrapped) - 1):
                if unwrapped[k] == "-C":
                    cand = Path(unwrapped[k + 1]).expanduser()
                    seg_cwd = (cand if cand.is_absolute() else (seg_cwd / cand)).resolve()
                    break

        # Recursively expand sh/bash/zsh -c "..." and eval "..."
        if first_base in SHELL_BINARIES:
            c_idx = None
            for k in range(1, len(unwrapped)):
                arg = unwrapped[k]
                if arg == "--":
                    break
                if arg.startswith("-") and not arg.startswith("--") and "c" in arg[1:]:
                    c_idx = k
                    break
            if c_idx is not None and c_idx + 1 < len(unwrapped):
                inner = unwrapped[c_idx + 1]
                results.extend(expand_commands(inner, seg_cwd, depth + 1))
                continue
        if first_base == "eval" and len(unwrapped) > 1:
            inner = " ".join(unwrapped[1:])
            results.extend(expand_commands(inner, seg_cwd, depth + 1))
            continue

        results.append((seg_cwd, seg, unwrapped))
    return results


def _is_wildcard_filter(val):
    s = val.strip()
    return not s or bool(WILDCARD_FILTER_RE.match(s)) or s in ("*", "all", "ALL")


def _classify_xcodebuild(tokens, policy):
    actions = {"test", "test-without-building", "build", "build-for-testing", "clean", "analyze", "archive"}
    present_actions = [t for t in tokens[1:] if t in actions]
    if not any(a in ("test", "test-without-building") for a in present_actions):
        return "non-test", "xcodebuild", 0, ""

    only_targets = []
    i = 1
    while i < len(tokens):
        t = tokens[i]
        if t.startswith("-only-testing:"):
            val = t.split(":", 1)[1].strip()
            if val:
                only_targets.append(val)
        elif t == "-only-testing" and i + 1 < len(tokens):
            val = tokens[i + 1].strip()
            if val:
                only_targets.append(val)
            i += 1
        i += 1

    if not only_targets:
        return (
            "repo-wide",
            "xcodebuild",
            0,
            "Add -only-testing:<TestTarget>/<TestClass> (up to "
            f"{policy['maxFocusedTargets']} targets) for focused runs.",
        )

    whole_target = any("/" not in tgt for tgt in only_targets)
    if whole_target and not policy["allowWholeTargetInFocused"]:
        return (
            "task-full",
            "xcodebuild",
            len(only_targets),
            "Whole-target -only-testing:<Target> counts as task-full; narrow to -only-testing:<Target>/<TestClass>.",
        )
    if len(only_targets) > policy["maxFocusedTargets"]:
        return (
            "task-full",
            "xcodebuild",
            len(only_targets),
            f"Too many -only-testing targets ({len(only_targets)} > {policy['maxFocusedTargets']}); narrow to focused targets.",
        )
    return "focused", "xcodebuild", len(only_targets), ""


def _classify_swift(tokens, policy):
    if len(tokens) < 2 or tokens[1] != "test":
        return "non-test", "swift", 0, ""
    filters = []
    i = 2
    while i < len(tokens):
        t = tokens[i]
        if t == "--filter" and i + 1 < len(tokens):
            filters.append(tokens[i + 1])
            i += 1
        elif t.startswith("--filter="):
            filters.append(t.split("=", 1)[1])
        i += 1
    if not filters or any(_is_wildcard_filter(f) for f in filters):
        return "repo-wide", "swift-test", 0, "Add --filter <TestClassOrCase> for focused swift test runs."
    count = sum(len([p for p in f.split("|") if p.strip()]) for f in filters)
    if count > policy["maxFocusedTargets"]:
        return "task-full", "swift-test", count, f"Too many swift test filters ({count} > {policy['maxFocusedTargets']})."
    return "focused", "swift-test", count, ""


def _classify_pytest(args, policy):
    has_k = False
    file_targets = []
    dir_targets = []
    skip_next = False
    value_flags = {"-k", "-m", "-c", "-o", "--rootdir", "--confcutdir", "--junitxml", "--maxfail", "-n", "--ignore", "--deselect"}
    for i, tok in enumerate(args):
        if skip_next:
            skip_next = False
            continue
        if tok == "-k" and i + 1 < len(args):
            if not _is_wildcard_filter(args[i + 1]):
                has_k = True
            skip_next = True
            continue
        if tok.startswith("-k") and len(tok) > 2:
            if not _is_wildcard_filter(tok[2:]):
                has_k = True
            continue
        if tok in value_flags:
            skip_next = True
            continue
        if tok.startswith("-"):
            continue
        if "::" in tok or tok.endswith(".py"):
            file_targets.append(tok)
        else:
            dir_targets.append(tok)

    if has_k:
        if len(file_targets) > policy["maxFocusedTargets"]:
            return "task-full", "pytest", len(file_targets), "Reduce target test files for focused pytest runs."
        return "focused", "pytest", max(1, len(file_targets)), ""
    if file_targets and not dir_targets:
        if len(file_targets) <= policy["maxFocusedTargets"]:
            return "focused", "pytest", len(file_targets), ""
        return "task-full", "pytest", len(file_targets), f"Too many pytest files ({len(file_targets)} > {policy['maxFocusedTargets']})."
    if dir_targets and all(d not in (".", "./", "tests", "tests/", "test", "test/") for d in dir_targets):
        return "task-full", "pytest", len(dir_targets), "Specify a concrete test file or -k <expr> for focused pytest runs."
    return "repo-wide", "pytest", 0, "Add a specific test file/nodeid or -k <expr> for focused pytest runs."


def _classify_unittest(args, policy):
    if not args:
        return "repo-wide", "unittest", 0, "Specify a concrete test module or file for focused unittest runs."
    if args[0] == "discover":
        start_dir = None
        pattern = None
        i = 1
        while i < len(args):
            t = args[i]
            if t in ("-s", "--start-directory") and i + 1 < len(args):
                start_dir = args[i + 1]
                i += 1
            elif t in ("-p", "--pattern") and i + 1 < len(args):
                pattern = args[i + 1]
                i += 1
            i += 1
        if pattern and "*" not in pattern and "?" not in pattern:
            return "focused", "unittest", 1, ""
        if start_dir and start_dir not in (".", "./", "tests", "tests/", "test", "test/"):
            return "task-full", "unittest", 1, "Pass a concrete test module or -p test_<name>.py for focused unittest runs."
        return "repo-wide", "unittest", 0, "Pass a concrete test module or -p test_<name>.py for focused unittest runs."
    targets = [a for a in args if not a.startswith("-")]
    if not targets:
        return "repo-wide", "unittest", 0, "Pass a concrete test module for focused unittest runs."
    if len(targets) <= policy["maxFocusedTargets"]:
        return "focused", "unittest", len(targets), ""
    return "task-full", "unittest", len(targets), f"Too many unittest targets ({len(targets)} > {policy['maxFocusedTargets']})."


def _classify_js_runner(name, args, policy):
    has_filter = False
    files = []
    skip_next = False
    val_flags = {"-t", "--testNamePattern", "--filter", "--config", "-c", "--project", "--reporter", "--pool"}
    for i, tok in enumerate(args):
        if skip_next:
            skip_next = False
            continue
        if tok in ("-t", "--testNamePattern", "--filter") and i + 1 < len(args):
            if not _is_wildcard_filter(args[i + 1]):
                has_filter = True
            skip_next = True
            continue
        if any(tok.startswith(f + "=") for f in ("-t", "--testNamePattern", "--filter")):
            val = tok.split("=", 1)[1]
            if not _is_wildcard_filter(val):
                has_filter = True
            continue
        if tok in val_flags:
            skip_next = True
            continue
        if tok == "--" or tok.startswith("-") or tok in ("run", "watch"):
            continue
        files.append(tok)
    if has_filter:
        if len(files) > policy["maxFocusedTargets"]:
            return "task-full", name, len(files), f"Reduce target files for focused {name} runs."
        return "focused", name, max(1, len(files)), ""
    if files:
        if len(files) <= policy["maxFocusedTargets"]:
            return "focused", name, len(files), ""
        return "task-full", name, len(files), f"Too many test files ({len(files)} > {policy['maxFocusedTargets']})."
    return "repo-wide", name, 0, f"Pass a specific test file or -t <pattern> for focused {name} runs."


def _classify_go_test(args, policy):
    has_run = False
    pkgs = []
    skip_next = False
    for i, tok in enumerate(args):
        if skip_next:
            skip_next = False
            continue
        if tok == "-run" and i + 1 < len(args):
            if not _is_wildcard_filter(args[i + 1]):
                has_run = True
            skip_next = True
            continue
        if tok.startswith("-run="):
            if not _is_wildcard_filter(tok.split("=", 1)[1]):
                has_run = True
            continue
        if tok in ("-count", "-timeout", "-parallel", "-tags", "-bench", "-cpu", "-o"):
            skip_next = True
            continue
        if tok.startswith("-"):
            continue
        pkgs.append(tok)
    if has_run:
        return "focused", "go-test", max(1, len(pkgs)), ""
    if any("..." in p or p == "all" for p in pkgs) or not pkgs:
        return "repo-wide", "go-test", 0, "Add -run <TestRegex> or a single package path for focused go test runs."
    if len(pkgs) <= policy["maxFocusedTargets"]:
        return "focused", "go-test", len(pkgs), ""
    return "task-full", "go-test", len(pkgs), f"Too many Go packages ({len(pkgs)} > {policy['maxFocusedTargets']})."


def _classify_cargo_test(args, policy):
    is_workspace = "--workspace" in args or "--all" in args or "--all-targets" in args
    named_tests = []
    positional = []
    skip_next = False
    value_flags = {"-p", "--package", "--test", "--bin", "--example", "--features", "--target", "--manifest-path", "--profile"}
    for i, tok in enumerate(args):
        if skip_next:
            skip_next = False
            continue
        if tok == "--":
            break
        if tok == "--test" and i + 1 < len(args):
            named_tests.append(args[i + 1])
            skip_next = True
            continue
        if tok.startswith("--test="):
            named_tests.append(tok.split("=", 1)[1])
            continue
        if tok in value_flags:
            skip_next = True
            continue
        if tok.startswith("-"):
            continue
        positional.append(tok)
    filters = [p for p in positional if not _is_wildcard_filter(p)]
    targets = named_tests + filters
    if targets:
        if len(targets) <= policy["maxFocusedTargets"]:
            return "focused", "cargo-test", len(targets), ""
        return "task-full", "cargo-test", len(targets), f"Too many cargo test targets ({len(targets)} > {policy['maxFocusedTargets']})."
    if is_workspace or not targets:
        return "repo-wide", "cargo-test", 0, "Pass --test <target> or a test name filter for focused cargo test runs."
    return "repo-wide", "cargo-test", 0, "Pass a test filter for focused cargo test runs."


def _classify_jvm_test(name, tokens, policy):
    if name == "gradle":
        has_test_task = any(
            t == "test" or t == "check" or t.endswith(":test") or t.endswith(":check") or t.endswith("Test")
            for t in tokens[1:] if not t.startswith("-")
        )
        if not has_test_task:
            return "non-test", "gradle", 0, ""
        filters = []
        i = 1
        while i < len(tokens):
            if tokens[i] == "--tests" and i + 1 < len(tokens):
                filters.append(tokens[i + 1])
                i += 1
            elif tokens[i].startswith("--tests="):
                filters.append(tokens[i].split("=", 1)[1])
            i += 1
        if not filters:
            return "repo-wide", "gradle", 0, "Add --tests <ClassOrMethod> for focused Gradle test runs."
        if len(filters) <= policy["maxFocusedTargets"]:
            return "focused", "gradle", len(filters), ""
        return "task-full", "gradle", len(filters), f"Too many --tests filters ({len(filters)} > {policy['maxFocusedTargets']})."

    # Maven
    has_test_goal = any(t in ("test", "verify", "integration-test", "surefire:test") for t in tokens[1:] if not t.startswith("-"))
    if not has_test_goal or any(t in ("-DskipTests", "-DskipTests=true", "-Dmaven.test.skip=true") for t in tokens[1:]):
        return "non-test", "maven", 0, ""
    dtest = [t.split("=", 1)[1] for t in tokens[1:] if t.startswith("-Dtest=") or t.startswith("-Dit.test=")]
    if not dtest:
        return "repo-wide", "maven", 0, "Add -Dtest=<Class#method> for focused Maven test runs."
    count = sum(len([p for p in item.split(",") if p.strip()]) for item in dtest)
    if count <= policy["maxFocusedTargets"]:
        return "focused", "maven", count, ""
    return "task-full", "maven", count, f"Too many -Dtest targets ({count} > {policy['maxFocusedTargets']})."


def _count_flag_targets(tokens, flags):
    count = 0
    flag_set = set(flags)
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        if tok in flag_set:
            if i + 1 < len(tokens) and not tokens[i + 1].startswith("-"):
                val = tokens[i + 1]
                count += len([p for p in val.split(",") if p.strip()])
                i += 2
                continue
            count += 1
        else:
            for fl in flag_set:
                if tok.startswith(fl + "=") or tok.startswith(fl + ":"):
                    sep = "=" if tok.startswith(fl + "=") else ":"
                    val = tok.split(sep, 1)[1]
                    count += max(1, len([p for p in val.split(",") if p.strip()]))
                    break
        i += 1
    return count


def classify_segment(raw_segment, tokens, policy):
    """Classify one unwrapped command segment into (tier, framework, target_count, hint)."""
    if not tokens:
        return "non-test", "none", 0, ""
    joined = " ".join(tokens)

    # 1. Explicit policy overrides first.
    for pat in policy["allowCommands"]:
        if re.search(pat, raw_segment) or re.search(pat, joined):
            return "non-test", "policy-allow", 0, ""
    for pat in policy["repoWidePatterns"]:
        if re.search(pat, raw_segment) or re.search(pat, joined):
            return "repo-wide", "policy-repo-wide", 0, "Matched repoWidePatterns in test policy; use focused test arguments."
    for pat in policy["taskFullPatterns"]:
        if re.search(pat, raw_segment) or re.search(pat, joined):
            return "task-full", "policy-task-full", 0, "Matched taskFullPatterns in test policy; allowed only in final-gate."
    for pat in policy["focusedPatterns"]:
        if re.search(pat, raw_segment) or re.search(pat, joined):
            return "focused", "policy-focused", 1, ""

    # 2. Project-configured custom runners.
    for runner in policy["customRunners"]:
        if re.search(runner["commandPattern"], joined) or re.search(runner["commandPattern"], raw_segment):
            rname = f"custom:{runner['name']}"
            if runner.get("repoWideFlags") and _count_flag_targets(tokens[1:], runner["repoWideFlags"]) > 0:
                return "repo-wide", rname, 0, f"Custom runner {runner['name']} invoked with repo-wide flag."
            if runner.get("taskFullFlags") and _count_flag_targets(tokens[1:], runner["taskFullFlags"]) > 0:
                return "task-full", rname, 0, f"Custom runner {runner['name']} invoked in task-full mode."
            focus_flags = runner.get("focusFlags") or []
            if focus_flags:
                cnt = _count_flag_targets(tokens[1:], focus_flags)
                if cnt > 0:
                    if cnt <= policy["maxFocusedTargets"]:
                        return "focused", rname, cnt, ""
                    return (
                        "task-full",
                        rname,
                        cnt,
                        f"Custom runner {runner['name']} has {cnt} focus targets (> {policy['maxFocusedTargets']}).",
                    )
            default_tier = runner.get("defaultWithoutFocus", "repo-wide")
            hint = f"Pass a focus flag ({', '.join(focus_flags[:4])}) to {runner['name']}." if focus_flags else f"Use focused scope for {runner['name']}."
            return default_tier, rname, 0, hint

    # 3. Built-in generic framework detectors.
    cmd0 = Path(tokens[0]).name

    # Never classify Yoyo's own test-gate wrapper as a raw test (it checks inner command itself).
    if cmd0 == "t3-test-gate.py" or (cmd0.startswith("python") and any(Path(t).name == "t3-test-gate.py" for t in tokens[1:4])):
        return "non-test", "t3-test-gate", 0, ""

    if cmd0 == "xcodebuild":
        return _classify_xcodebuild(tokens, policy)

    if cmd0 == "swift":
        return _classify_swift(tokens, policy)

    if cmd0 in ("pytest", "py.test"):
        return _classify_pytest(tokens[1:], policy)

    if cmd0 in ("python", "python3") or re.match(r"^python3\.\d+$", cmd0):
        # python -B -m pytest / unittest
        m_idx = None
        for k in range(1, len(tokens)):
            if tokens[k] == "-m" and k + 1 < len(tokens):
                m_idx = k
                break
            if not tokens[k].startswith("-"):
                break
        if m_idx is not None:
            mod = tokens[m_idx + 1]
            if mod in ("pytest", "py.test"):
                return _classify_pytest(tokens[m_idx + 2 :], policy)
            if mod == "unittest":
                return _classify_unittest(tokens[m_idx + 2 :], policy)

    if cmd0 in ("uv", "poetry", "pipenv") and "run" in tokens[1:3]:
        run_i = tokens.index("run", 1)
        if run_i + 1 < len(tokens):
            sub_tokens = tokens[run_i + 1 :]
            return classify_segment(" ".join(sub_tokens), sub_tokens, policy)

    if cmd0 in ("npx", "bunx") and len(tokens) > 1:
        sub_tokens = tokens[1:]
        if Path(sub_tokens[0]).name in ("vitest", "jest", "playwright", "mocha"):
            return classify_segment(" ".join(sub_tokens), sub_tokens, policy)

    if cmd0 in ("vitest", "jest"):
        return _classify_js_runner(cmd0, tokens[1:], policy)

    if cmd0 in ("npm", "pnpm", "yarn"):
        sub = tokens[1:]
        if sub and sub[0] == "run":
            sub = sub[1:]
        if sub and sub[0] in ("test", "t"):
            return _classify_js_runner(f"{cmd0}-test", sub[1:], policy)
        return "non-test", cmd0, 0, ""

    if cmd0 in ("bun", "deno") and len(tokens) > 1 and tokens[1] == "test":
        return _classify_js_runner(f"{cmd0}-test", tokens[2:], policy)

    if cmd0 == "node" and "--test" in tokens[1:]:
        idx = tokens.index("--test", 1)
        rest = [t for t in tokens[idx + 1 :] if not t.startswith("-")]
        if not rest:
            return "repo-wide", "node-test", 0, "Pass a specific test file to node --test."
        if len(rest) <= policy["maxFocusedTargets"]:
            return "focused", "node-test", len(rest), ""
        return "task-full", "node-test", len(rest), f"Too many node --test files ({len(rest)} > {policy['maxFocusedTargets']})."

    if cmd0 == "go" and len(tokens) > 1 and tokens[1] == "test":
        return _classify_go_test(tokens[2:], policy)

    if cmd0 == "cargo" and len(tokens) > 1:
        if tokens[1] == "test":
            return _classify_cargo_test(tokens[2:], policy)
        if tokens[1] == "nextest" and len(tokens) > 2 and tokens[2] == "run":
            return _classify_cargo_test(tokens[3:], policy)
        return "non-test", "cargo", 0, ""

    if cmd0 in ("gradle", "gradlew"):
        return _classify_jvm_test("gradle", tokens, policy)

    if cmd0 in ("mvn", "mvnw"):
        return _classify_jvm_test("maven", tokens, policy)

    # 4. Generic custom runner scripts / make test / just test heuristics.
    if cmd0 in ("make", "just"):
        targets = [t for t in tokens[1:] if not t.startswith("-") and "=" not in t]
        if any(t in ("test", "tests", "check", "test-all", "full-test") for t in targets):
            return "repo-wide", f"{cmd0}-test", 0, f"'{cmd0} test' runs full suite; invoke a focused test target or configure .t3-test-policy.json."
        return "non-test", cmd0, 0, ""

    script_target = None
    script_args = []
    if cmd0 in SHELL_BINARIES and len(tokens) > 1:
        for k in range(1, len(tokens)):
            if not tokens[k].startswith("-"):
                script_target = tokens[k]
                script_args = tokens[k + 1 :]
                break
    else:
        script_target = tokens[0]
        script_args = tokens[1:]

    if script_target and (
        RUNNER_SCRIPT_RE.search(script_target)
        or (policy["strictUnknownScripts"] and UNKNOWN_TEST_SCRIPT_RE.search(script_target))
    ):
        if any(a in GENERIC_FULL_FLAGS for a in script_args):
            return "repo-wide", "script-runner", 0, f"Script {script_target} invoked with full-suite flag."
        focus_cnt = _count_flag_targets(script_args, GENERIC_FOCUS_FLAGS)
        if focus_cnt > 0:
            if focus_cnt <= policy["maxFocusedTargets"]:
                return "focused", "script-runner", focus_cnt, ""
            return "task-full", "script-runner", focus_cnt, f"Script {script_target} has {focus_cnt} focus targets (> {policy['maxFocusedTargets']})."
        return (
            "repo-wide",
            "script-runner",
            0,
            f"Test runner script '{script_target}' invoked without focus flags; add --only-testing/--filter/-k or configure .t3-test-policy.json.",
        )

    if script_target and UNKNOWN_TEST_SCRIPT_RE.search(script_target):
        return "focused", "test-script", 1, ""

    return "non-test", "none", 0, ""


def classify_command(command, cwd, policy):
    """Classify a full shell command string across all segments and nested subshells."""
    expanded = expand_commands(command, cwd)
    best = ("non-test", "none", 0, "", "", Path(cwd))
    for seg_cwd, raw_seg, tokens in expanded:
        tier, fw, cnt, hint = classify_segment(raw_seg, tokens, policy)
        if TIER_RANK[tier] > TIER_RANK[best[0]]:
            best = (tier, fw, cnt, hint, raw_seg, seg_cwd)
    return {
        "tier": best[0],
        "framework": best[1],
        "targetCount": best[2],
        "hint": best[3],
        "matchedSegment": best[4],
        "effectiveCwd": str(best[5]),
        "segments": expanded,
    }


# ------------------------------------------------ Cross-Worktree Discovery ----

def _git_info(path):
    try:
        top = Path(git(path, "rev-parse", "--show-toplevel")).resolve(strict=True)
        gdir_raw = git(top, "rev-parse", "--git-dir")
        gdir = (top / gdir_raw).resolve(strict=True)
        cdir = common(top)
        head = git(top, "rev-parse", "--verify", "HEAD")
        branch = git(top, "branch", "--show-current")
        return {
            "worktreeRoot": top,
            "gitDir": gdir,
            "gitCommonDir": cdir,
            "head": head,
            "branch": branch,
        }
    except (ValueError, OSError):
        return None


def _read_workflow_state_file(path):
    if not path.is_file() or path.is_symlink():
        return None
    try:
        data = decode(path.read_bytes())
    except (ValueError, OSError):
        return None
    if not isinstance(data, dict) or data.get("schemaVersion") != 1:
        return None
    if "testGate" not in data or not isinstance(data["testGate"], dict):
        data["testGate"] = default_test_gate()
    return data


def _is_ancestor(repo_dir, ancestor_sha, descendant_sha):
    if not ancestor_sha or not descendant_sha:
        return False
    try:
        git(repo_dir, "merge-base", "--is-ancestor", ancestor_sha, descendant_sha)
        return True
    except ValueError:
        return False


def _active_delegate_marker_matches(common_dir, info):
    marker_dir = common_dir / "t3-test-gate-delegates"
    if not marker_dir.is_dir() or marker_dir.is_symlink():
        return None
    cutoff = datetime.now(timezone.utc) - timedelta(hours=12)
    for entry in sorted(marker_dir.iterdir()):
        if entry.suffix != ".json" or entry.is_symlink() or not entry.is_file():
            continue
        try:
            marker = decode(entry.read_bytes())
        except (ValueError, OSError):
            continue
        issued = parse_utc(marker.get("issuedAt", ""))
        if issued and issued < cutoff:
            continue
        state_path = Path(marker.get("parentStateFile", ""))
        if not state_path.is_file() or state_path.is_symlink():
            continue
        base_sha = marker.get("parentHead", "")
        if base_sha and _is_ancestor(info["worktreeRoot"], base_sha, info["head"]):
            state = _read_workflow_state_file(state_path)
            if state and state.get("stage") not in ("completed", "cleaned-up"):
                return state_path, state
    return None


def discover_context(cwd):
    """Discover governing Yoyo workflow state for cwd (host worktree or inherited child worktree)."""
    start = Path(cwd).expanduser()
    if not start.exists():
        return None
    info = _git_info(start)
    if not info:
        return None

    direct_file = info["gitDir"] / "t3-workflow-state.json"
    direct_state = _read_workflow_state_file(direct_file)
    if direct_state is not None:
        if direct_state.get("stage") == "cleaned-up":
            return None
        pid = project_key(info["worktreeRoot"])
        policy, sources = load_policy(info["worktreeRoot"], pid)
        return {
            "role": "host",
            "info": info,
            "stateFile": direct_file,
            "state": direct_state,
            "projectId": pid,
            "policy": policy,
            "policySources": sources,
        }

    # Not a host worktree: check if this worktree is a child delegate under the same git-common-dir.
    cdir = info["gitCommonDir"]
    candidates = []
    root_state = cdir / "t3-workflow-state.json"
    if root_state.is_file() and not root_state.is_symlink():
        candidates.append(root_state)
    wt_dir = cdir / "worktrees"
    if wt_dir.is_dir() and not wt_dir.is_symlink():
        for child in sorted(wt_dir.iterdir()):
            sf = child / "t3-workflow-state.json"
            if sf.is_file() and not sf.is_symlink():
                candidates.append(sf)

    cur_wt = str(info["worktreeRoot"])
    is_linked = info["gitDir"] != info["gitCommonDir"]

    # Pass 1: exact match against registered active delegates or replay slots.
    for sf in candidates:
        st = _read_workflow_state_file(sf)
        if not st or st.get("stage") in ("completed", "cleaned-up"):
            continue
        ow = st.get("ownership") or {}
        for d in ow.get("allDelegates") or []:
            if d.get("terminalState") == "active" and d.get("canonicalWorktreePath") == cur_wt:
                pid = project_key(info["worktreeRoot"])
                policy, sources = load_policy(info["worktreeRoot"], pid)
                return {
                    "role": "child-delegate",
                    "matchedBy": "registered-delegate",
                    "info": info,
                    "stateFile": sf,
                    "state": st,
                    "projectId": pid,
                    "policy": policy,
                    "policySources": sources,
                }
        for r in ow.get("replaySlots") or []:
            if r.get("disposition") == "active" and r.get("canonicalWorktreePath") == cur_wt:
                pid = project_key(info["worktreeRoot"])
                policy, sources = load_policy(info["worktreeRoot"], pid)
                return {
                    "role": "child-delegate",
                    "matchedBy": "replay-slot",
                    "info": info,
                    "stateFile": sf,
                    "state": st,
                    "projectId": pid,
                    "policy": policy,
                    "policySources": sources,
                }

    # Pass 2: pre-registration race window for linked worktrees branched from an active contractSha.
    if is_linked:
        for sf in candidates:
            st = _read_workflow_state_file(sf)
            if not st or st.get("stage") != "stage2-implementing":
                continue
            csha = (st.get("mergeState") or {}).get("contractSha", "")
            if csha and _is_ancestor(info["worktreeRoot"], csha, info["head"]):
                pid = project_key(info["worktreeRoot"])
                policy, sources = load_policy(info["worktreeRoot"], pid)
                return {
                    "role": "child-delegate",
                    "matchedBy": "contract-ancestor",
                    "info": info,
                    "stateFile": sf,
                    "state": st,
                    "projectId": pid,
                    "policy": policy,
                    "policySources": sources,
                }
        marker_hit = _active_delegate_marker_matches(cdir, info)
        if marker_hit is not None:
            sf, st = marker_hit
            pid = project_key(info["worktreeRoot"])
            policy, sources = load_policy(info["worktreeRoot"], pid)
            return {
                "role": "child-delegate",
                "matchedBy": "dispatch-marker",
                "info": info,
                "stateFile": sf,
                "state": st,
                "projectId": pid,
                "policy": policy,
                "policySources": sources,
            }

    return None


def record_dispatch_marker(host_cwd, role, client_request_id=""):
    """Write a short-lived marker under git-common-dir so newly spawned worktree delegates inherit focused-only immediately."""
    ctx = discover_context(host_cwd)
    if not ctx or ctx["role"] != "host":
        return None
    marker_dir = ctx["info"]["gitCommonDir"] / "t3-test-gate-delegates"
    marker_dir.mkdir(mode=0o700, exist_ok=True)
    key = hashlib.sha256(f"{ctx['stateFile']}:{role}:{client_request_id}:{now_utc()}".encode()).hexdigest()[:24]
    path = marker_dir / f"{key}.json"
    payload = {
        "v": 1,
        "role": role,
        "parentStateFile": str(ctx["stateFile"]),
        "parentHead": ctx["info"]["head"],
        "issuedAt": now_utc(),
    }
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=marker_dir, delete=False) as tmp:
        try:
            tmp.write(encode(payload))
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)
    return path


# -------------------------------------------------------- Gate Evaluation ----

def _detect_tampering(command, expanded, ctx):
    """Detect direct state-file writes or child-worktree unlock attempts."""
    if "t3-workflow-state.json" in command:
        for _, raw_seg, tokens in expanded:
            if "t3-workflow-state.json" not in raw_seg:
                continue
            cmd0 = Path(tokens[0]).name if tokens else ""
            is_official = any(
                Path(t).name in ("t3-workflow-state.sh", "t3-test-gate.py", "panel.py", "t3-quality.py")
                for t in tokens[:4]
            )
            if is_official:
                continue
            write_indicators = (
                ">", ">>", "rm ", "mv ", "cp ", "tee ", "sed -i", "truncate", "dd ",
                "write_text", "write_bytes", "open(", "json.dump", "jq ", "perl ",
            )
            if any(ind in raw_seg for ind in write_indicators) or cmd0 in ("rm", "mv", "cp", "tee", "truncate", "dd"):
                return (
                    "STATE_TAMPERING_FORBIDDEN",
                    "Direct modification of t3-workflow-state.json is forbidden; use t3-workflow-state.sh or t3-test-gate.py.",
                )

    if ctx["role"] == "child-delegate":
        for _, _, tokens in expanded:
            if any(Path(t).name == "t3-test-gate.py" for t in tokens[:4]):
                if any(op in tokens for op in ("unlock-final", "grant-override", "record-full-pass", "record-failure-cause")):
                    return (
                        "CHILD_WORKTREE_CANNOT_UNLOCK",
                        "Child delegate worktrees are permanently locked to focused-only and cannot unlock final-gate.",
                    )
            if any(Path(t).name == "t3-workflow-state.sh" for t in tokens[:4]) and "update-test-gate" in tokens:
                return (
                    "CHILD_WORKTREE_CANNOT_UNLOCK",
                    "Child delegate worktrees cannot modify host testGate state.",
                )
    return None


def _lease_valid(tg, head_sha):
    if tg.get("scope") != "final-gate":
        return False, None
    lease = tg.get("lease")
    if not isinstance(lease, dict):
        return False, None
    if lease.get("headSha") != head_sha:
        return False, None
    if int(lease.get("remainingRuns", 0)) < 1:
        return False, None
    exp = parse_utc(lease.get("expiresAt", ""))
    if exp is not None and datetime.now(timezone.utc) > exp:
        return False, None
    return True, lease


def _already_verified(tg, head_sha, tier):
    for rec in reversed(tg.get("verifiedFullRuns") or []):
        if rec.get("headSha") != head_sha:
            continue
        rec_tier = rec.get("tier")
        if rec_tier == "repo-wide" or rec_tier == tier:
            return rec
    return None


def evaluate_command(command, cwd):
    """Evaluate a shell command against the governing Yoyo test-gate state machine."""
    expanded = expand_commands(command, cwd)
    # Collect distinct candidate directories in execution order (plus initial cwd).
    dirs = [Path(cwd)]
    for seg_cwd, _, _ in expanded:
        if seg_cwd not in dirs:
            dirs.append(seg_cwd)

    ctx = None
    for d in dirs:
        ctx = discover_context(d)
        if ctx is not None:
            break
    if ctx is None:
        return {
            "allowed": True,
            "governed": False,
            "code": "UNGOVERNED",
            "tier": "non-test",
            "reason": "No active Yoyo workflow state governs this workspace.",
        }

    tamper = _detect_tampering(command, expanded, ctx)
    if tamper is not None:
        code, msg = tamper
        return {
            "allowed": False,
            "governed": True,
            "role": ctx["role"],
            "stage": ctx["state"]["stage"],
            "scope": "focused-only" if ctx["role"] == "child-delegate" else ctx["state"]["testGate"]["scope"],
            "head": ctx["info"]["head"],
            "tier": "tamper",
            "code": code,
            "reason": msg,
            "hint": "Use official workflow CLI commands from the host worktree.",
            "context": ctx,
        }

    classified = classify_command(command, cwd, ctx["policy"])
    tier = classified["tier"]
    state = ctx["state"]
    tg = state["testGate"]
    head = ctx["info"]["head"]
    stage = state["stage"]
    effective_scope = "focused-only" if ctx["role"] == "child-delegate" else tg["scope"]

    base_res = {
        "governed": True,
        "role": ctx["role"],
        "stage": stage,
        "scope": effective_scope,
        "head": head,
        "tier": tier,
        "framework": classified["framework"],
        "targetCount": classified["targetCount"],
        "hint": classified["hint"],
        "context": ctx,
    }

    if tier in ("non-test", "focused"):
        return dict(base_res, allowed=True, code="ALLOWED_" + tier.upper().replace("-", "_"), reason="Allowed.")

    # Child delegates can NEVER run task-full or repo-wide tests.
    if ctx["role"] == "child-delegate":
        return dict(
            base_res,
            allowed=False,
            code="CHILD_DELEGATE_FOCUSED_ONLY",
            reason=(
                f"Child delegate worktree ({ctx.get('matchedBy', 'delegate')}) is hard-locked to focused-only "
                f"(detected {tier} via {classified['framework']}). Only the host worktree may run task-full verification in final-gate."
            ),
        )

    # Unresolved unexpected final-gate failure diagnosis blocks everything broad until diagnosed!
    pending = tg.get("pendingFailureDiagnosis")
    if isinstance(pending, dict):
        return dict(
            base_res,
            allowed=False,
            code="PENDING_FAILURE_DIAGNOSIS_REQUIRED",
            reason=(
                f"Prior final-gate {pending['tier']} run failed unexpectedly on HEAD {pending['headSha'][:12]} "
                f"(exit={pending['exitCode']}). Record root cause via 't3-test-gate.py record-failure-cause' first."
            ),
            hint="Run: python3 -B <plugin>/scripts/t3-test-gate.py record-failure-cause --category <cat> --summary '...' --prevention '...'",
        )

    lease_ok, lease = _lease_valid(tg, head)
    is_override = bool(lease_ok and lease and lease.get("purpose") == "override")

    # Same-SHA dedup lock: never duplicate a passed full run on the exact same HEAD!
    prev = _already_verified(tg, head, tier)
    if prev is not None and not is_override:
        return dict(
            base_res,
            allowed=False,
            code="ALREADY_VERIFIED_FOR_HEAD",
            reason=(
                f"HEAD {head[:12]} already passed verified {prev['tier']} run at {prev['recordedAt']} "
                f"({prev['durationMs']}ms). Reuse existing evidence instead of re-running on unchanged HEAD."
            ),
            hint="Cite the recorded verification evidence for this HEAD, or commit new changes before re-verifying.",
        )

    if not lease_ok:
        code = "REPO_WIDE_FORBIDDEN_IN_STAGE" if tier == "repo-wide" else "TASK_FULL_FORBIDDEN_IN_STAGE"
        extra = ""
        if tg.get("lease") and tg["lease"].get("headSha") != head:
            extra = f" (previous final-gate lease for {tg['lease']['headSha'][:12]} expired because HEAD moved to {head[:12]})"
        return dict(
            base_res,
            allowed=False,
            code=code,
            reason=(
                f"{tier} test run ({classified['framework']}) is hard-blocked in stage '{stage}' "
                f"(scope={effective_scope}, HEAD={head[:12]}){extra}. "
                "During development and intermediate CR rounds, run focused tests only; "
                "unlock final-gate once upon convergence for task-scoped Red + affected tests."
            ),
        )

    # Lease IS active for current HEAD: check whether repo-wide is permitted!
    if tier == "repo-wide" and not (lease.get("allowRepoWide") or ctx["policy"]["allowRepoWideInFinalGate"]):
        return dict(
            base_res,
            allowed=False,
            code="REPO_WIDE_FORBIDDEN_EVEN_IN_FINAL_GATE",
            reason=(
                f"Unfiltered repo-wide test run ({classified['framework']}) is blocked even in final-gate "
                f"(HEAD={head[:12]}). Final-gate unlocks task-scoped full tests (Red-team + change-affected suites), "
                "not whole-repository suites, unless explicitly authorized via --allow-repo-wide or allowRepoWideInFinalGate."
            ),
        )

    return dict(
        base_res,
        allowed=True,
        code="ALLOWED_FINAL_GATE",
        leasePurpose=lease["purpose"],
        reason=f"Allowed by active {lease['purpose']} lease for HEAD {head[:12]}.",
    )


def format_block_message(result):
    parts = [
        f"[T3_TEST_GATE_BLOCKED] code={result['code']}",
        f"stage={result.get('stage', 'unknown')}",
        f"scope={result.get('scope', 'focused-only')}",
        f"tier={result.get('tier', 'unknown')}",
        f"head={result.get('head', '')[:12]}",
    ]
    msg = " ".join(parts) + "\nReason: " + result["reason"]
    if result.get("hint"):
        msg += "\nAllowed hint: " + result["hint"]
    return msg


# ---------------------------------------------- State Machine Transitions ----

def _save_test_gate(worktree_root, tg):
    script = ROOT / "scripts/t3-workflow-state.sh"
    proc = subprocess.run(
        ["bash", str(script), "update-test-gate", "--json", encode(tg)],
        cwd=worktree_root,
        capture_output=True,
        text=True,
        timeout=20,
        env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
    )
    if proc.returncode != 0:
        raise ValueError((proc.stderr or proc.stdout or "update-test-gate failed").strip())
    return proc.stdout.strip()


def _require_host_context(cwd):
    ctx = discover_context(cwd)
    require(ctx is not None, "no active Yoyo workflow state in this worktree")
    require(ctx["role"] == "host", "CHILD_WORKTREE_CANNOT_UNLOCK: operation allowed only in host worktree")
    return ctx


def _require_clean_tree(worktree_root):
    porc = git(worktree_root, "status", "--porcelain=v1", "--untracked-files=all", "--ignore-submodules=none")
    rest = [line for line in porc.splitlines() if line.strip() and not re.match(r"^\?\? \.cr-loop-handoff-round-[0-9]+\.md$", line)]
    require(not rest, "working tree must be clean before unlocking final-gate")


def _verify_cr_final_gate_if_present(ctx, cr_base=None):
    cr_script = ROOT.parent / "t3-cr-loop/scripts/t3-cr-state.sh"
    if not cr_script.is_file():
        return
    wt = ctx["info"]["worktreeRoot"]
    branch = ctx["info"]["branch"]
    if not branch:
        return
    key = re.sub(r"[^A-Za-z0-9._-]", "-", branch.replace("/", "__"))
    cr_state_file = ctx["info"]["gitCommonDir"] / "t3-cr-loop" / key / "state"
    if not cr_state_file.is_file():
        return
    base = cr_base or ctx["state"]["taskMeta"].get("baseRef") or ctx["state"]["taskMeta"].get("targetBranch")
    require(bool(base), "stage3-final unlock requires --base or taskMeta.baseRef when CR state is active")
    proc = subprocess.run(
        ["bash", str(cr_script), "verify-final-gate", "--base", base, "--head", ctx["info"]["head"]],
        cwd=wt,
        capture_output=True,
        text=True,
        timeout=20,
        env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
    )
    require(
        proc.returncode == 0 and "FINAL_GATE_OK=1" in proc.stdout.splitlines(),
        "CR verify-final-gate failed: " + (proc.stdout + proc.stderr).strip()[:300],
    )


def unlock_final(cwd, *, purpose, reason, allow_repo_wide=False, ttl_seconds=0, cr_base=None):
    require(purpose in ("stage3-final", "stage2-final", "direct-final", "standard-final"), "invalid unlock purpose")
    require(isinstance(reason, str) and reason.strip(), "non-empty --reason is required")
    ctx = _require_host_context(cwd)
    wt = ctx["info"]["worktreeRoot"]
    head = ctx["info"]["head"]
    tg = json.loads(json.dumps(ctx["state"]["testGate"]))

    require(tg["pendingFailureDiagnosis"] is None,
            "PENDING_FAILURE_DIAGNOSIS_REQUIRED: record root cause via record-failure-cause before re-unlocking")
    _require_clean_tree(wt)

    # Check if latest failure on THIS exact HEAD was a code/spec defect -> require new commit!
    same_head_failures = [f for f in tg["failureHistory"] if f["headSha"] == head]
    if same_head_failures and same_head_failures[-1]["causeCategory"] in CODE_DEFECT_CAUSES:
        raise ValueError(
            f"CODE_DEFECT_REQUIRES_NEW_HEAD: failure on HEAD {head[:12]} was diagnosed as "
            f"'{same_head_failures[-1]['causeCategory']}'; commit a fix on a new HEAD before re-unlocking final-gate"
        )

    want_tier = "repo-wide" if allow_repo_wide else "task-full"
    prev = _already_verified(tg, head, want_tier)
    if prev is not None:
        raise ValueError(
            f"ALREADY_VERIFIED_FOR_HEAD: HEAD {head[:12]} already passed {prev['tier']} at {prev['recordedAt']}"
        )

    if purpose == "stage3-final":
        require(ctx["state"]["stage"] in ("stage3-cr-pr", "stage2-calibrated"),
                f"stage3-final unlock requires stage3-cr-pr or stage2-calibrated (got {ctx['state']['stage']})")
        _verify_cr_final_gate_if_present(ctx, cr_base=cr_base)

    issued = datetime.now(timezone.utc)
    expires = (issued + timedelta(seconds=ttl_seconds)).strftime("%Y-%m-%dT%H:%M:%SZ") if ttl_seconds > 0 else ""
    tg["scope"] = "final-gate"
    tg["lease"] = {
        "headSha": head,
        "purpose": purpose,
        "allowRepoWide": bool(allow_repo_wide),
        "remainingRuns": 1,
        "reason": reason.strip(),
        "issuedAt": issued.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "expiresAt": expires,
    }
    _save_test_gate(wt, tg)
    return {"unlocked": True, "head": head, "scope": "final-gate", "lease": tg["lease"]}


def grant_override(cwd, *, reason, allow_repo_wide=False, runs=1, ttl_seconds=1800):
    require(isinstance(reason, str) and reason.strip(), "non-empty --reason is required for override")
    require(type(runs) is int and 1 <= runs <= 5, "override runs must be 1..5")
    ctx = _require_host_context(cwd)
    wt = ctx["info"]["worktreeRoot"]
    head = ctx["info"]["head"]
    tg = json.loads(json.dumps(ctx["state"]["testGate"]))
    require(tg["pendingFailureDiagnosis"] is None,
            "PENDING_FAILURE_DIAGNOSIS_REQUIRED: record root cause via record-failure-cause first")
    issued = datetime.now(timezone.utc)
    expires = (issued + timedelta(seconds=ttl_seconds)).strftime("%Y-%m-%dT%H:%M:%SZ") if ttl_seconds > 0 else ""
    tg["scope"] = "final-gate"
    tg["lease"] = {
        "headSha": head,
        "purpose": "override",
        "allowRepoWide": bool(allow_repo_wide),
        "remainingRuns": runs,
        "reason": reason.strip(),
        "issuedAt": issued.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "expiresAt": expires,
    }
    tg["overrides"].append({
        "headSha": head,
        "allowRepoWide": bool(allow_repo_wide),
        "reason": reason.strip(),
        "grantedAt": issued.strftime("%Y-%m-%dT%H:%M:%SZ"),
    })
    _save_test_gate(wt, tg)
    return {"overrideGranted": True, "head": head, "lease": tg["lease"]}


def record_full_pass(cwd, *, command, tier, duration_ms):
    require(tier in ("task-full", "repo-wide"), "tier must be task-full or repo-wide")
    require(type(duration_ms) is int and duration_ms >= 0, "duration_ms must be non-negative int")
    ctx = _require_host_context(cwd)
    wt = ctx["info"]["worktreeRoot"]
    head = ctx["info"]["head"]
    tg = json.loads(json.dumps(ctx["state"]["testGate"]))
    entry = {
        "headSha": head,
        "tier": tier,
        "commandHash": command_hash(command),
        "commandSummary": command_summary(command),
        "durationMs": duration_ms,
        "recordedAt": now_utc(),
    }
    tg["verifiedFullRuns"].append(entry)
    lease = tg.get("lease")
    if isinstance(lease, dict) and lease.get("headSha") == head:
        rem = int(lease.get("remainingRuns", 1)) - 1
        if rem > 0:
            lease["remainingRuns"] = rem
        else:
            tg["lease"] = None
            tg["scope"] = "focused-only"
    else:
        tg["lease"] = None
        tg["scope"] = "focused-only"
    _save_test_gate(wt, tg)
    return {"recorded": True, "entry": entry, "scope": tg["scope"]}


def record_full_failure(cwd, *, command, tier, exit_code, duration_ms):
    require(tier in ("task-full", "repo-wide"), "tier must be task-full or repo-wide")
    require(type(exit_code) is int and exit_code >= 1, "exit_code must be >= 1")
    require(type(duration_ms) is int and duration_ms >= 0, "duration_ms must be non-negative int")
    ctx = _require_host_context(cwd)
    wt = ctx["info"]["worktreeRoot"]
    head = ctx["info"]["head"]
    tg = json.loads(json.dumps(ctx["state"]["testGate"]))
    pending = {
        "headSha": head,
        "tier": tier,
        "commandHash": command_hash(command),
        "commandSummary": command_summary(command),
        "exitCode": exit_code,
        "durationMs": duration_ms,
        "failedAt": now_utc(),
        "diagnosisRequired": True,
    }
    tg["scope"] = "focused-only"
    tg["lease"] = None
    tg["pendingFailureDiagnosis"] = pending
    _save_test_gate(wt, tg)
    return {"failureRecorded": True, "pendingFailureDiagnosis": pending}


def record_failure_cause(cwd, *, category, summary, prevention_hint):
    require(category in FAILURE_CAUSES, f"category must be one of: {', '.join(FAILURE_CAUSES)}")
    require(isinstance(summary, str) and summary.strip(), "non-empty --summary is required")
    require(isinstance(prevention_hint, str) and prevention_hint.strip(), "non-empty --prevention is required")
    ctx = _require_host_context(cwd)
    wt = ctx["info"]["worktreeRoot"]
    tg = json.loads(json.dumps(ctx["state"]["testGate"]))
    pending = tg.get("pendingFailureDiagnosis")
    require(isinstance(pending, dict), "no pending final-gate failure diagnosis to resolve")
    record_item = {
        "headSha": pending["headSha"],
        "tier": pending["tier"],
        "commandHash": pending["commandHash"],
        "exitCode": pending["exitCode"],
        "durationMs": pending["durationMs"],
        "failedAt": pending["failedAt"],
        "causeCategory": category,
        "summary": summary.strip(),
        "preventionHint": prevention_hint.strip(),
        "diagnosedAt": now_utc(),
    }
    tg["failureHistory"].append(record_item)
    tg["pendingFailureDiagnosis"] = None
    _save_test_gate(wt, tg)
    requires_new_head = category in CODE_DEFECT_CAUSES
    return {
        "diagnosed": True,
        "record": record_item,
        "requiresNewHead": requires_new_head,
        "nextAction": (
            "Fix the root cause, verify with focused tests, commit a new HEAD (and re-converge in CR if Stage 3), then unlock-final."
            if requires_new_head
            else "Environment/flaky issue recorded; stabilize environment then unlock-final to retry."
        ),
    }


def record_blocked_best_effort(ctx):
    """Best-effort increment of host testGate.blockedCount (never fails a hook)."""
    try:
        wt = Path(ctx["state"]["worktreeRoot"])
        if not wt.is_dir():
            return False
        tg = json.loads(json.dumps(ctx["state"]["testGate"]))
        tg["blockedCount"] = int(tg.get("blockedCount", 0)) + 1
        _save_test_gate(wt, tg)
        return True
    except Exception:
        return False


# -------------------------------------------- Multi-Harness Hook Adapter ----

def parse_hook_stdin(raw_text, harness="auto"):
    """Parse PreToolUse hook JSON payload for Claude Code, Antigravity, or Codex."""
    if not raw_text or not raw_text.strip():
        return {"harness": harness, "command": None, "cwd": os.getcwd()}
    data = json.loads(raw_text)
    if not isinstance(data, dict):
        return {"harness": harness, "command": None, "cwd": os.getcwd()}

    cwd = data.get("cwd") or (data.get("workspacePaths") or [None])[0] or os.getcwd()

    # Antigravity schema: {"toolCall": {"name": "run_command", "args": {"CommandLine": "..."}}}
    if "toolCall" in data and isinstance(data["toolCall"], dict):
        tc = data["toolCall"]
        tname = tc.get("name", "")
        args = tc.get("args") or {}
        cmd = args.get("CommandLine") or args.get("command") if tname == "run_command" else None
        return {"harness": "antigravity" if harness == "auto" else harness, "command": cmd, "cwd": cwd}

    # Claude Code & Codex schema: {"tool_name"|"tool": "Bash", "tool_input": {"command": "..."}}
    tname = data.get("tool_name") or data.get("tool") or ""
    tinput = data.get("tool_input") or {}
    if tname in ("Bash", "bash", "shell", "run_command") and isinstance(tinput, dict):
        cmd = tinput.get("command") or tinput.get("CommandLine")
        detected = harness
        if detected == "auto":
            detected = "codex" if ("tool" in data and "tool_name" not in data) else "claude"
        return {"harness": detected, "command": cmd, "cwd": cwd}

    return {"harness": harness, "command": None, "cwd": cwd}


def format_hook_response(harness, allowed, block_message=""):
    """Return (exit_code, stdout_text, stderr_text) for the target harness."""
    if harness == "antigravity":
        if allowed:
            return 0, json.dumps({"decision": "allow"}), ""
        return 0, json.dumps({"decision": "deny", "reason": block_message}, ensure_ascii=False), ""
    if harness == "codex":
        if allowed:
            return 0, "", ""
        return 2, "", block_message + "\n"
    # Claude Code default
    if allowed:
        return 0, "{}", ""
    payload = {
        "hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": block_message,
        }
    }
    return 0, json.dumps(payload, ensure_ascii=False), ""


# -------------------------------------------- Idempotent Hook Installer ----

def _atomic_write_json(path, data):
    path.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    require(not path.is_symlink(), f"refusing symlink config: {path}")
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
        try:
            json.dump(data, tmp, ensure_ascii=False, indent=2)
            tmp.write("\n")
            tmp.flush()
            os.fsync(tmp.fileno())
            os.replace(tmp.name, path)
        finally:
            Path(tmp.name).unlink(missing_ok=True)


def _hook_command_for(harness, script_path):
    return f'python3 -B "{script_path}" hook --harness {harness}'


def _is_yoyo_hook_entry(entry):
    if not isinstance(entry, dict):
        return False
    cmd = entry.get("command", "")
    return isinstance(cmd, str) and HOOK_MARKER in cmd


def _install_claude_or_codex(config_path, harness, script_path, mode):
    """Safely merge/check/uninstall Yoyo PreToolUse Bash hook in Claude settings.json or Codex hooks.json."""
    expected_cmd = _hook_command_for(harness, script_path)
    exists = config_path.exists()
    if exists:
        require(not config_path.is_symlink() and config_path.is_file(), f"unsafe config path: {config_path}")
        raw = config_path.read_text(encoding="utf-8").strip()
        data = json.loads(raw) if raw else {}
        require(isinstance(data, dict), f"config root must be JSON object: {config_path}")
    else:
        data = {}

    hooks_root = data.get("hooks") if isinstance(data.get("hooks"), dict) else {}
    pre_list = hooks_root.get("PreToolUse") if isinstance(hooks_root.get("PreToolUse"), list) else []

    if mode == "check":
        for group in pre_list:
            if not isinstance(group, dict):
                continue
            for h in group.get("hooks") or []:
                if isinstance(h, dict) and h.get("command") == expected_cmd:
                    return {"harness": harness, "path": str(config_path), "status": "OK"}
        return {"harness": harness, "path": str(config_path), "status": "MISSING"}

    if mode == "uninstall":
        if not exists:
            return {"harness": harness, "path": str(config_path), "status": "SKIPPED"}
        changed = False
        new_pre = []
        for group in pre_list:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                new_pre.append(group)
                continue
            kept = [h for h in group["hooks"] if not _is_yoyo_hook_entry(h)]
            if len(kept) != len(group["hooks"]):
                changed = True
            if kept:
                g2 = dict(group)
                g2["hooks"] = kept
                new_pre.append(g2)
        if not changed:
            return {"harness": harness, "path": str(config_path), "status": "UNCHANGED"}
        hooks_root = dict(hooks_root)
        if new_pre:
            hooks_root["PreToolUse"] = new_pre
        else:
            hooks_root.pop("PreToolUse", None)
        if hooks_root:
            data["hooks"] = hooks_root
        else:
            data.pop("hooks", None)
        _atomic_write_json(config_path, data)
        return {"harness": harness, "path": str(config_path), "status": "REMOVED"}

    # Install / update idempotently
    new_hook = {"type": "command", "command": expected_cmd, "timeout": 10}
    updated = False
    new_pre = []
    for group in pre_list:
        if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
            new_pre.append(group)
            continue
        kept = []
        for h in group["hooks"]:
            if _is_yoyo_hook_entry(h):
                if not updated:
                    kept.append(new_hook)
                    updated = True
            else:
                kept.append(h)
        if kept:
            g2 = dict(group)
            g2["hooks"] = kept
            new_pre.append(g2)
    if not updated:
        new_pre.append({"matcher": "Bash", "hooks": [new_hook]})
    hooks_root = dict(hooks_root, PreToolUse=new_pre)
    data["hooks"] = hooks_root
    _atomic_write_json(config_path, data)
    return {"harness": harness, "path": str(config_path), "status": "INSTALLED"}


def _install_antigravity(config_path, script_path, mode):
    """Safely merge/check/uninstall Yoyo PreToolUse run_command hook in Antigravity hooks.json."""
    expected_cmd = _hook_command_for("antigravity", script_path)
    exists = config_path.exists()
    if exists:
        require(not config_path.is_symlink() and config_path.is_file(), f"unsafe config path: {config_path}")
        raw = config_path.read_text(encoding="utf-8").strip()
        data = json.loads(raw) if raw else {}
        require(isinstance(data, dict), f"config root must be JSON object: {config_path}")
    else:
        data = {}

    if mode == "check":
        entry = data.get(ANTIGRAVITY_HOOK_KEY)
        if isinstance(entry, dict):
            for group in entry.get("PreToolUse") or []:
                for h in (group.get("hooks") or []) if isinstance(group, dict) else []:
                    if isinstance(h, dict) and h.get("command") == expected_cmd:
                        return {"harness": "antigravity", "path": str(config_path), "status": "OK"}
        return {"harness": "antigravity", "path": str(config_path), "status": "MISSING"}

    if mode == "uninstall":
        if not exists or ANTIGRAVITY_HOOK_KEY not in data:
            return {"harness": "antigravity", "path": str(config_path), "status": "UNCHANGED"}
        data.pop(ANTIGRAVITY_HOOK_KEY, None)
        _atomic_write_json(config_path, data)
        return {"harness": "antigravity", "path": str(config_path), "status": "REMOVED"}

    data[ANTIGRAVITY_HOOK_KEY] = {
        "enabled": True,
        "PreToolUse": [
            {
                "matcher": "run_command",
                "hooks": [
                    {
                        "type": "command",
                        "command": expected_cmd,
                        "timeout": 10,
                    }
                ],
            }
        ],
    }
    _atomic_write_json(config_path, data)
    return {"harness": "antigravity", "path": str(config_path), "status": "INSTALLED"}


def manage_hooks(*, harnesses, mode="install", project_root=None, home_dir=None, script_path=None):
    """Install, check, or uninstall PreToolUse test-gate hooks across Claude/Antigravity/Codex."""
    require(mode in ("install", "check", "uninstall"), "invalid hook mode")
    home = Path(home_dir).expanduser().resolve() if home_dir else Path.home().resolve()
    script = Path(script_path).resolve() if script_path else (ROOT / "scripts/t3-test-gate.py").resolve()
    results = []
    for h in harnesses:
        require(h in ("claude", "antigravity", "codex"), f"unknown harness: {h}")
        if project_root is not None:
            proj = Path(project_root).expanduser().resolve()
            path = {
                "claude": proj / ".claude/settings.local.json",
                "antigravity": proj / ".agents/hooks.json",
                "codex": proj / ".codex/hooks.json",
            }[h]
        else:
            path = {
                "claude": home / ".claude/settings.json",
                "antigravity": home / ".gemini/config/hooks.json",
                "codex": home / ".codex/hooks.json",
            }[h]
        if h == "antigravity":
            results.append(_install_antigravity(path, script, mode))
        else:
            results.append(_install_claude_or_codex(path, h, script, mode))
    ok = all(r["status"] in ("OK", "INSTALLED", "REMOVED", "UNCHANGED", "SKIPPED") for r in results)
    return {"ok": ok, "mode": mode, "results": results}
