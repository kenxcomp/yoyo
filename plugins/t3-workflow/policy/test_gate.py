"""Hard-enforced tiered test gate: stage state machine, 3-tier command classifier,
cross-worktree inheritance, pinned policy loading, multi-harness PreToolUse hooks
and idempotent hook installer.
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
import time
from uuid import uuid4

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
SCRIPT_INTERPRETERS = frozenset({"python", "python3", "node", "ruby", "perl"})
SHELL_GRAMMAR_PREFIXES = frozenset({"{", "!", "if", "then", "do", "else", "elif", "while", "until", "coproc"})
SHELL_GRAMMAR_SUFFIXES = frozenset({"}", "fi", "done"})
GENERIC_FOCUS_FLAGS = frozenset({
    "--only-testing", "-only-testing", "--filter", "-k", "--target",
    "--class", "--test", "--tests", "-t", "--file", "--suite", "--case", "--id",
})
GENERIC_FULL_FLAGS = frozenset({"--all", "--full", "--full-suite", "--repo-wide", "--workspace", "--all-targets"})
RUNNER_SCRIPT_RE = re.compile(
    r"(?:^|/)(?:run[-_]?tests?|test[-_]?all|run[-_]?all[-_]?tests?|scripts/tests?)(?:\.[A-Za-z0-9]+)?$",
    re.IGNORECASE,
)
UNKNOWN_TEST_SCRIPT_RE = re.compile(r"(?:^|/)[^/]*test[^/]*\.(?:sh|bash|zsh|py|mjs|cjs|js|rb)$", re.IGNORECASE)
ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")
WILDCARD_FILTER_RE = re.compile(r"^[\.\*\+\^\$\?\[\]\(\)\|\\#:/]+$")
HOOK_MARKER = "t3-test-gate.py"
ANTIGRAVITY_HOOK_KEY = "yoyo-t3-test-gate"
DELEGATE_MARKER_TTL_SECONDS = 120
ACTIVE_RUN_STALE_SECONDS = 6 * 3600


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
        "activeRun": None,
        "verifiedFullRuns": [],
        "pendingFailureDiagnosis": None,
        "failureHistory": [],
        "overrides": [],
        "blockedCount": 0,
    }


def command_hash(cmd):
    normalized = " ".join(cmd.strip().split())
    return hashlib.sha256(normalized.encode("utf-8", errors="replace")).hexdigest()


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


def _read_git_pinned_policy(repo_root, rev):
    """Read committed .t3-test-policy.json from an immutable git commit (never dirty working tree)."""
    if not rev:
        return None
    try:
        proc = subprocess.run(
            ["git", "-C", str(repo_root), "show", f"{rev}:.t3-test-policy.json"],
            capture_output=True,
            timeout=10,
            env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        )
        if proc.returncode != 0:
            return None
        return decode(proc.stdout)
    except (ValueError, OSError, subprocess.TimeoutExpired):
        return None


def _merge_policy(base, layer, *, allow_privilege_expansion=True):
    out = dict(base)
    for k in ("maxFocusedTargets", "allowWholeTargetInFocused", "strictUnknownScripts"):
        if k in layer:
            out[k] = layer[k]
    if "allowRepoWideInFinalGate" in layer:
        if allow_privilege_expansion or not layer["allowRepoWideInFinalGate"]:
            out["allowRepoWideInFinalGate"] = layer["allowRepoWideInFinalGate"]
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


def load_policy(repo_root=None, project_id=None, *, governed=False, base_sha=None, head_sha=None):
    """Load merged test-gate policy.

    When governed=True, never reads mutable uncommitted working-tree .t3-test-policy.json:
    reads the committed policy pinned at base_sha (or head_sha when base_sha has none, without
    allowing task-branch commits to expand allowRepoWideInFinalGate). User-level config remains
    the authoritative operator override.
    """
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
                    merged = _merge_policy(merged, layer, allow_privilege_expansion=True)
                    sources.append(str(user_file) + "#default")
                except ValueError:
                    pass
        else:
            try:
                validate_policy(user_data)
                merged = _merge_policy(merged, user_data, allow_privilege_expansion=True)
                sources.append(str(user_file))
            except ValueError:
                pass

    if repo_root is not None:
        proj_data = None
        proj_src = None
        from_trusted_base = True
        if governed:
            if base_sha:
                proj_data = _read_git_pinned_policy(repo_root, base_sha)
                if proj_data is not None:
                    proj_src = f"{repo_root}/.t3-test-policy.json@{base_sha[:12]}"
            if proj_data is None and head_sha:
                proj_data = _read_git_pinned_policy(repo_root, head_sha)
                if proj_data is not None:
                    proj_src = f"{repo_root}/.t3-test-policy.json@{head_sha[:12]}"
                    from_trusted_base = (base_sha == head_sha) if base_sha else False
        else:
            proj_file = Path(repo_root) / ".t3-test-policy.json"
            try:
                proj_data = _read_safe_json(proj_file)
                if proj_data is not None:
                    proj_src = str(proj_file)
            except (OSError, ValueError):
                proj_data = None

        if isinstance(proj_data, dict):
            try:
                validate_policy(proj_data)
                merged = _merge_policy(merged, proj_data, allow_privilege_expansion=from_trusted_base)
                sources.append(proj_src)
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
                    merged = _merge_policy(merged, layer, allow_privilege_expansion=True)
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


def split_shell_segments_with_ops(command):
    """Split shell command into [(text, is_subshell, sep_before)] preserving subshells cleanly."""
    segments = []
    buf = []
    n = len(command)
    i = 0
    in_single = False
    in_double = False
    paren_depth = 0
    is_sub = False
    sep_before = ""

    def flush(next_sep=""):
        nonlocal buf, is_sub, sep_before
        seg = "".join(buf).strip()
        if seg:
            segments.append((seg, is_sub, sep_before))
        buf = []
        is_sub = False
        sep_before = next_sep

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
            if ch == "$" and i + 1 < n and command[i + 1] == "(":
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
            if ch == "(":
                if paren_depth == 0 and not "".join(buf).strip():
                    paren_depth = 1
                    is_sub = True
                    i += 1
                    continue
                paren_depth += 1
                buf.append(ch)
                i += 1
                continue
            if ch == ")" and paren_depth > 0:
                paren_depth -= 1
                if paren_depth == 0 and is_sub:
                    flush("")
                    i += 1
                    continue
                buf.append(ch)
                i += 1
                continue
            if paren_depth == 0:
                if ch in ";\n":
                    flush(ch)
                    i += 1
                    continue
                if ch in "|&":
                    op = ch * 2 if (i + 1 < n and command[i + 1] == ch) else ch
                    flush(op)
                    i += len(op)
                    continue
        buf.append(ch)
        i += 1
    flush("")
    return segments


def split_shell_segments(command):
    return [seg for seg, _, _ in split_shell_segments_with_ops(command)]


def has_exit_masking_chain(command):
    """Detect top-level ';', '||', '&', or newline chains that could mask a test failure exit code."""
    segs = split_shell_segments_with_ops(command)
    if len(segs) <= 1:
        return False
    for _, _, sep in segs[1:]:
        if sep in (";", "||", "&", "\n"):
            return True
    return False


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


def _strip_shell_grammar(tokens):
    """Strip leading compound shell keywords/braces (!, {, if, then, do, ...) and trailing }/fi/done."""
    out = list(tokens)
    while out:
        if out[0] in SHELL_GRAMMAR_PREFIXES:
            out.pop(0)
            continue
        if out[0].startswith("{") and len(out[0]) > 1:
            out[0] = out[0][1:]
            continue
        break
    while out:
        if out[-1] in SHELL_GRAMMAR_SUFFIXES:
            out.pop()
            continue
        if out[-1].endswith("}") and len(out[-1]) > 1 and "${" not in out[-1]:
            out[-1] = out[-1][:-1]
            continue
        break
    return out


def expand_commands(command, base_cwd, depth=0):
    """Expand a shell command into [(effective_cwd, raw_segment, unwrapped_tokens)] recursively."""
    if depth > 6 or not command or not command.strip():
        return []
    results = []
    cur_cwd = Path(base_cwd)

    for seg, is_sub, _ in split_shell_segments_with_ops(command):
        if is_sub:
            # Subshell (...) runs in an isolated copy of cur_cwd so inner cd does not leak outside.
            results.extend(expand_commands(seg, cur_cwd, depth + 1))
            continue

        # Also inspect any command substitutions inside this segment.
        for sub in _extract_command_substitutions(seg):
            results.extend(expand_commands(sub, cur_cwd, depth + 1))

        tokens = _strip_shell_grammar(_strip_redirections(_safe_split_tokens(seg)))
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

        unwrapped = _strip_shell_grammar(tokens[idx:])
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
    if not s or bool(WILDCARD_FILTER_RE.match(s)) or s in ("*", "**", "all", "ALL"):
        return True
    # Catch patterns like "*Test*", "*.Test*", "*#*", "**/*"
    if re.fullmatch(r"[\*\.\?/#]+(?:Test[\*\.\?/#]*)?", s, re.IGNORECASE):
        return True
    return False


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

    # Require at least two non-empty slash-separated components (Target/Class) for focused runs.
    whole_target = any(len([p for p in tgt.split("/") if p.strip()]) < 2 for tgt in only_targets)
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
    value_flags = {
        "-k", "-m", "-c", "-o", "--rootdir", "--confcutdir", "--junitxml", "--maxfail",
        "-n", "--ignore", "--deselect", "--basetemp", "--log-level", "--tb", "--durations",
    }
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
    # Parse pre-subcommand unittest options (-v, -f, -b, -c, -k <pat>, --durations <n>, --locals)
    has_k = False
    rest = []
    i = 0
    while i < len(args):
        tok = args[i]
        if tok == "discover":
            rest = args[i:]
            break
        if tok == "-k" and i + 1 < len(args):
            if not _is_wildcard_filter(args[i + 1]):
                has_k = True
            i += 2
            continue
        if tok.startswith("-k") and len(tok) > 2:
            if not _is_wildcard_filter(tok[2:]):
                has_k = True
            i += 1
            continue
        if tok in ("--durations",) and i + 1 < len(args):
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        rest.append(tok)
        i += 1

    if not rest:
        if has_k:
            return "focused", "unittest", 1, ""
        return "repo-wide", "unittest", 0, "Specify a concrete test module or file for focused unittest runs."

    if rest[0] == "discover":
        start_dir = None
        pattern = None
        j = 1
        while j < len(rest):
            t = rest[j]
            if t in ("-s", "--start-directory") and j + 1 < len(rest):
                start_dir = rest[j + 1]
                j += 2
                continue
            if t in ("-p", "--pattern") and j + 1 < len(rest):
                pattern = rest[j + 1]
                j += 2
                continue
            if t == "-k" and j + 1 < len(rest):
                if not _is_wildcard_filter(rest[j + 1]):
                    has_k = True
                j += 2
                continue
            if t in ("-t", "--top-level-directory", "--durations") and j + 1 < len(rest):
                j += 2
                continue
            j += 1
        if has_k or (pattern and "*" not in pattern and "?" not in pattern):
            return "focused", "unittest", 1, ""
        if start_dir and start_dir not in (".", "./", "tests", "tests/", "test", "test/"):
            return "task-full", "unittest", 1, "Pass a concrete test module or -p test_<name>.py for focused unittest runs."
        return "repo-wide", "unittest", 0, "Pass a concrete test module or -p test_<name>.py for focused unittest runs."

    targets = [a for a in rest if not a.startswith("-")]
    if not targets:
        return ("focused", "unittest", 1, "") if has_k else ("repo-wide", "unittest", 0, "Pass a concrete test module for focused unittest runs.")
    if len(targets) <= policy["maxFocusedTargets"]:
        return "focused", "unittest", len(targets), ""
    return "task-full", "unittest", len(targets), f"Too many unittest targets ({len(targets)} > {policy['maxFocusedTargets']})."


def _classify_js_runner(name, args, policy):
    has_filter = False
    files = []
    skip_next = False
    filter_flags = {"-t", "--testNamePattern", "--filter", "-g", "--grep"}
    val_flags = {
        "-c", "--config", "--project", "--reporter", "--reporters", "--pool",
        "--maxWorkers", "-w", "--bail", "-b", "--testTimeout", "--timeout",
        "--workers", "--threads", "--outputFile", "--coverageDirectory",
        "--shard", "--testPathIgnorePatterns", "--testRunner", "--env",
        "--mode", "--root", "--dir", "--browser", "--retries",
    }
    for i, tok in enumerate(args):
        if skip_next:
            skip_next = False
            continue
        if tok in filter_flags and i + 1 < len(args):
            if not _is_wildcard_filter(args[i + 1]):
                has_filter = True
            skip_next = True
            continue
        if any(tok.startswith(f + "=") for f in filter_flags):
            val = tok.split("=", 1)[1]
            if not _is_wildcard_filter(val):
                has_filter = True
            continue
        if tok in val_flags:
            skip_next = True
            continue
        if tok == "--" or tok.startswith("-") or tok in ("run", "watch", "test"):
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
    return "repo-wide", name, 0, f"Pass a specific test file or -t/-g <pattern> for focused {name} runs."


def _classify_go_test(args, policy):
    has_run = False
    pkgs = []
    skip_next = False
    value_flags = {
        "-count", "-timeout", "-parallel", "-tags", "-bench", "-cpu", "-o",
        "-coverprofile", "-coverpkg", "-covermode", "-mod", "-p", "-gcflags", "-ldflags",
    }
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
        if tok in value_flags:
            skip_next = True
            continue
        if tok.startswith("-"):
            continue
        pkgs.append(tok)
    if has_run:
        return "focused", "go-test", max(1, len(pkgs)), ""
    if any("..." in p or p == "all" for p in pkgs):
        return "repo-wide", "go-test", 0, "Add -run <TestRegex> or a single package path for focused go test runs."
    if not pkgs:
        # `go test` with no package argument tests only the current package directory.
        return "focused", "go-test", 1, ""
    if len(pkgs) <= policy["maxFocusedTargets"]:
        return "focused", "go-test", len(pkgs), ""
    return "task-full", "go-test", len(pkgs), f"Too many Go packages ({len(pkgs)} > {policy['maxFocusedTargets']})."


def _classify_cargo_test(args, policy):
    is_workspace = "--workspace" in args or "--all" in args or "--all-targets" in args
    named_tests = []
    positional = []
    skip_next = False
    value_flags = {
        "-p", "--package", "--test", "--bin", "--example", "--features",
        "--target", "--manifest-path", "--profile", "-j", "--jobs",
        "--color", "--message-format", "--target-dir", "--config", "-Z", "--timings",
        "--filter-expr", "-E", "--retries",
    }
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
    if is_workspace and not targets:
        return "repo-wide", "cargo-test", 0, "Pass --test <target> or a test name filter instead of bare --workspace/--all."
    if targets:
        if len(targets) <= policy["maxFocusedTargets"]:
            return "focused", "cargo-test", len(targets), ""
        return "task-full", "cargo-test", len(targets), f"Too many cargo test targets ({len(targets)} > {policy['maxFocusedTargets']})."
    return "repo-wide", "cargo-test", 0, "Pass --test <target> or a test name filter for focused cargo test runs."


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
        if not filters or any(_is_wildcard_filter(f) for f in filters):
            return "repo-wide", "gradle", 0, "Add concrete --tests <ClassOrMethod> (not wildcard) for focused Gradle test runs."
        if len(filters) <= policy["maxFocusedTargets"]:
            return "focused", "gradle", len(filters), ""
        return "task-full", "gradle", len(filters), f"Too many --tests filters ({len(filters)} > {policy['maxFocusedTargets']})."

    # Maven (includes package/install/deploy lifecycles unless tests are skipped!)
    test_goals = {"test", "verify", "integration-test", "surefire:test", "failsafe:integration-test", "package", "install", "deploy"}
    has_test_goal = any(t in test_goals for t in tokens[1:] if not t.startswith("-"))
    if not has_test_goal or any(t in ("-DskipTests", "-DskipTests=true", "-Dmaven.test.skip=true") for t in tokens[1:]):
        return "non-test", "maven", 0, ""
    dtest = [t.split("=", 1)[1] for t in tokens[1:] if t.startswith("-Dtest=") or t.startswith("-Dit.test=")]
    if not dtest:
        return "repo-wide", "maven", 0, "Add -Dtest=<Class#method> (or -DskipTests for build-only) for focused Maven runs."
    parts = [p.strip() for item in dtest for p in item.split(",") if p.strip()]
    if not parts or any(_is_wildcard_filter(p) for p in parts):
        return "repo-wide", "maven", 0, "Avoid wildcard -Dtest=* selectors; specify concrete test classes."
    if len(parts) <= policy["maxFocusedTargets"]:
        return "focused", "maven", len(parts), ""
    return "task-full", "maven", len(parts), f"Too many -Dtest targets ({len(parts)} > {policy['maxFocusedTargets']})."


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

    # Never classify Yoyo's own test-gate wrapper as a raw test (it enforces inner command itself).
    if cmd0 == "t3-test-gate.py" or (cmd0.startswith("python") and any(Path(t).name == "t3-test-gate.py" for t in tokens[1:6])):
        return "non-test", "t3-test-gate", 0, ""

    if cmd0 == "xcodebuild":
        return _classify_xcodebuild(tokens, policy)

    if cmd0 == "swift":
        return _classify_swift(tokens, policy)

    if cmd0 in ("pytest", "py.test"):
        return _classify_pytest(tokens[1:], policy)

    if cmd0 in ("python", "python3") or re.match(r"^python3\.\d+$", cmd0):
        # Handle both `-m mod` and combined short flags like `-Bm pytest`, `-uBm unittest`.
        m_idx = None
        for k in range(1, len(tokens)):
            tok = tokens[k]
            if tok == "-m" and k + 1 < len(tokens):
                m_idx = k
                break
            if re.match(r"^-[A-Za-z]+m$", tok) and k + 1 < len(tokens):
                m_idx = k
                break
            if not tok.startswith("-"):
                break
        if m_idx is not None:
            mod = tokens[m_idx + 1]
            if mod in ("pytest", "py.test"):
                return _classify_pytest(tokens[m_idx + 2 :], policy)
            if mod == "unittest":
                return _classify_unittest(tokens[m_idx + 2 :], policy)

    if cmd0 in ("uv", "poetry", "pipenv") and "run" in tokens[1:4]:
        run_i = tokens.index("run", 1)
        if run_i + 1 < len(tokens):
            sub_tokens = tokens[run_i + 1 :]
            return classify_segment(" ".join(sub_tokens), sub_tokens, policy)

    if cmd0 in ("npx", "bunx") and len(tokens) > 1:
        # Skip npx/bunx wrapper flags (-y, --yes, --no, -q, -p <pkg>, --package <pkg>)
        k = 1
        while k < len(tokens):
            t = tokens[k]
            if t in ("-p", "--package", "-c", "--call") and k + 1 < len(tokens):
                k += 2
                continue
            if t.startswith("-"):
                k += 1
                continue
            break
        if k < len(tokens):
            sub_tokens = tokens[k:]
            if Path(sub_tokens[0]).name in ("vitest", "jest", "playwright", "mocha"):
                return classify_segment(" ".join(sub_tokens), sub_tokens, policy)

    if cmd0 in ("vitest", "jest", "mocha"):
        return _classify_js_runner(cmd0, tokens[1:], policy)

    if cmd0 == "playwright":
        if len(tokens) > 1 and tokens[1] == "test":
            return _classify_js_runner("playwright", tokens[2:], policy)
        return "non-test", "playwright", 0, ""

    if cmd0 in ("npm", "pnpm", "yarn"):
        sub = tokens[1:]
        if sub and sub[0] == "run":
            sub = sub[1:]
        if sub:
            script_name = sub[0]
            if script_name in ("test", "t"):
                return _classify_js_runner(f"{cmd0}-test", sub[1:], policy)
            if script_name.startswith("test:") or script_name in ("test-all", "test:all", "test:full", "test:e2e", "test:integration", "test:unit"):
                tier, _, cnt, hint = _classify_js_runner(f"{cmd0}-{script_name}", sub[1:], policy)
                if tier == "repo-wide" and script_name not in ("test:all", "test:full", "test-all"):
                    return "task-full", f"{cmd0}-{script_name}", 0, f"Package script '{script_name}' invoked without focus filter."
                return tier, f"{cmd0}-{script_name}", cnt, hint
        return "non-test", cmd0, 0, ""

    if cmd0 in ("bun", "deno") and len(tokens) > 1 and tokens[1] == "test":
        return _classify_js_runner(f"{cmd0}-test", tokens[2:], policy)

    if cmd0 == "node" and "--test" in tokens[1:]:
        idx = tokens.index("--test", 1)
        node_val_flags = {
            "--test-reporter", "--test-reporter-destination", "--test-concurrency",
            "--test-timeout", "--test-shard", "--test-name-pattern", "--import", "-r", "--require",
        }
        has_name_pat = False
        rest = []
        j = idx + 1
        while j < len(tokens):
            t = tokens[j]
            if t == "--test-name-pattern" and j + 1 < len(tokens):
                if not _is_wildcard_filter(tokens[j + 1]):
                    has_name_pat = True
                j += 2
                continue
            if t.startswith("--test-name-pattern="):
                if not _is_wildcard_filter(t.split("=", 1)[1]):
                    has_name_pat = True
                j += 1
                continue
            if t in node_val_flags and j + 1 < len(tokens):
                j += 2
                continue
            if t.startswith("-"):
                j += 1
                continue
            rest.append(t)
            j += 1
        if has_name_pat:
            if len(rest) > policy["maxFocusedTargets"]:
                return "task-full", "node-test", len(rest), "Reduce target files for focused node --test runs."
            return "focused", "node-test", max(1, len(rest)), ""
        if not rest:
            return "repo-wide", "node-test", 0, "Pass a specific test file or --test-name-pattern to node --test."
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
    if (cmd0 in SHELL_BINARIES or cmd0 in SCRIPT_INTERPRETERS or re.match(r"^python3\.\d+$", cmd0)) and len(tokens) > 1:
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
    else:
        data["testGate"].setdefault("activeRun", None)
    return data


def _is_ancestor(repo_dir, ancestor_sha, descendant_sha):
    if not ancestor_sha or not descendant_sha:
        return False
    try:
        git(repo_dir, "merge-base", "--is-ancestor", ancestor_sha, descendant_sha)
        return True
    except ValueError:
        return False


def _worktree_created_epoch(git_dir):
    """Best-effort creation/init timestamp of a linked worktree gitdir."""
    candidates = [git_dir / "gitdir", git_dir / "commondir", git_dir]
    times = []
    for p in candidates:
        try:
            st = p.stat()
            birth = getattr(st, "st_birthtime", None)
            times.append(birth if birth else st.st_ctime)
        except OSError:
            pass
    return min(times) if times else 0.0


def _active_delegate_marker_matches(common_dir, info):
    marker_dir = common_dir / "t3-test-gate-delegates"
    if not marker_dir.is_dir() or marker_dir.is_symlink():
        return None
    now_ep = time.time()
    wt_created = _worktree_created_epoch(info["gitDir"])
    for entry in sorted(marker_dir.iterdir()):
        if entry.suffix != ".json" or entry.is_symlink() or not entry.is_file():
            continue
        try:
            marker = decode(entry.read_bytes())
        except (ValueError, OSError):
            continue
        issued_ep = marker.get("issuedEpoch")
        if not isinstance(issued_ep, (int, float)):
            dt = parse_utc(marker.get("issuedAt", ""))
            issued_ep = dt.timestamp() if dt else 0.0
        # Prune expired markers (> DELEGATE_MARKER_TTL_SECONDS) or completed parent workflows.
        state_path = Path(marker.get("parentStateFile", ""))
        state = _read_workflow_state_file(state_path)
        if now_ep - issued_ep > DELEGATE_MARKER_TTL_SECONDS or not state or state.get("stage") in ("completed", "cleaned-up"):
            try:
                entry.unlink(missing_ok=True)
            except OSError:
                pass
            continue
        # Never hijack a pre-existing unrelated worktree that existed before dispatch!
        existing_wts = set(marker.get("existingWorktrees") or [])
        if info["gitDir"].name in existing_wts:
            continue
        if wt_created < issued_ep - 0.5:
            continue
        base_sha = marker.get("parentHead", "")
        if base_sha and _is_ancestor(info["worktreeRoot"], base_sha, info["head"]):
            return state_path, state
    return None


def _build_ctx(role, info, state_file, state, matched_by=None):
    pid = project_key(info["worktreeRoot"])
    base_sha = (state.get("taskMeta") or {}).get("expectedBaseSha") or None
    policy, sources = load_policy(
        info["worktreeRoot"], pid, governed=True, base_sha=base_sha, head_sha=info["head"]
    )
    res = {
        "role": role,
        "info": info,
        "stateFile": state_file,
        "state": state,
        "projectId": pid,
        "policy": policy,
        "policySources": sources,
    }
    if matched_by:
        res["matchedBy"] = matched_by
    return res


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
        # Verify worktreeRoot and branch identity so switching branches doesn't misapply another task's gate.
        wt_match = Path(direct_state.get("worktreeRoot", "")).resolve() == info["worktreeRoot"]
        br_match = (not info["branch"]) or (direct_state.get("taskBranch") == info["branch"])
        if wt_match and br_match:
            return _build_ctx("host", info, direct_file, direct_state)

    # Not a matching host worktree: check if this worktree is a child delegate under the same git-common-dir.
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
                return _build_ctx("child-delegate", info, sf, st, matched_by="registered-delegate")
        for r in ow.get("replaySlots") or []:
            if r.get("disposition") == "active" and r.get("canonicalWorktreePath") == cur_wt:
                return _build_ctx("child-delegate", info, sf, st, matched_by="replay-slot")

    # Pass 2: pre-registration race window for linked worktrees branched from an active contractSha or fresh worktree dispatch.
    if is_linked:
        for sf in candidates:
            st = _read_workflow_state_file(sf)
            if not st or st.get("stage") != "stage2-implementing":
                continue
            csha = (st.get("mergeState") or {}).get("contractSha", "")
            base_sha = (st.get("taskMeta") or {}).get("expectedBaseSha", "")
            # Only treat contractSha ancestry as delegate binding when contractSha is a distinct task commit (not main/base).
            if csha and csha != base_sha and _is_ancestor(info["worktreeRoot"], csha, info["head"]):
                return _build_ctx("child-delegate", info, sf, st, matched_by="contract-ancestor")
        marker_hit = _active_delegate_marker_matches(cdir, info)
        if marker_hit is not None:
            sf, st = marker_hit
            return _build_ctx("child-delegate", info, sf, st, matched_by="dispatch-marker")

    return None


def record_dispatch_marker(host_cwd, role, client_request_id=""):
    """Write a short-lived marker (120s TTL) under git-common-dir for worktree delegate pre-registration."""
    ctx = discover_context(host_cwd)
    if not ctx or ctx["role"] != "host":
        return None
    marker_dir = ctx["info"]["gitCommonDir"] / "t3-test-gate-delegates"
    marker_dir.mkdir(mode=0o700, exist_ok=True)
    wt_root = ctx["info"]["gitCommonDir"] / "worktrees"
    existing_wts = sorted(p.name for p in wt_root.iterdir() if p.is_dir()) if wt_root.is_dir() else []
    key = hashlib.sha256(f"{ctx['stateFile']}:{role}:{client_request_id}:{time.time_ns()}".encode()).hexdigest()[:24]
    path = marker_dir / f"{key}.json"
    payload = {
        "v": 1,
        "role": role,
        "parentStateFile": str(ctx["stateFile"]),
        "parentHead": ctx["info"]["head"],
        "expectedBaseSha": (ctx["state"].get("taskMeta") or {}).get("expectedBaseSha", ""),
        "existingWorktrees": existing_wts,
        "issuedAt": now_utc(),
        "issuedEpoch": time.time(),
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

def _detect_segment_tampering(raw_seg, tokens, ctx):
    """Detect direct state-file writes or child-worktree state-mutation commands on one segment."""
    if "t3-workflow-state.json" in raw_seg:
        cmd0 = Path(tokens[0]).name if tokens else ""
        is_official = any(
            Path(t).name in ("t3-workflow-state.sh", "t3-test-gate.py", "panel.py", "t3-quality.py")
            for t in tokens
        )
        if not is_official:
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
        if any(Path(t).name == "t3-test-gate.py" for t in tokens):
            forbidden_ops = {
                "unlock-final", "grant-override", "record-full-pass",
                "record-full-failure", "record-failure-cause", "claim-run", "abort-run",
            }
            if any(op in forbidden_ops for op in tokens):
                return (
                    "CHILD_WORKTREE_CANNOT_UNLOCK",
                    "Child delegate worktrees are permanently locked to focused-only and cannot mutate host testGate state.",
                )
        if any(Path(t).name == "t3-workflow-state.sh" for t in tokens) and "update-test-gate" in tokens:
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


def _already_verified(tg, head_sha, tier, cmd_hash=None):
    """Per-(HEAD, suite) dedup: blocks re-running the same commandHash on the same HEAD,
    or re-running repo-wide after a repo-wide pass on the same HEAD, while permitting distinct
    task-full suites (e.g. Red suite + affected suite + second platform) once each.
    """
    for rec in reversed(tg.get("verifiedFullRuns") or []):
        if rec.get("headSha") != head_sha:
            continue
        if cmd_hash and rec.get("commandHash") == cmd_hash:
            return rec
        if tier == "repo-wide" and rec.get("tier") == "repo-wide":
            return rec
    return None


def _evaluate_segment_in_ctx(raw_seg, tokens, ctx, full_command=None):
    tamper = _detect_segment_tampering(raw_seg, tokens, ctx)
    state = ctx["state"]
    tg = state["testGate"]
    head = ctx["info"]["head"]
    stage = state["stage"]
    effective_scope = "focused-only" if ctx["role"] == "child-delegate" else tg["scope"]

    if tamper is not None:
        code, msg = tamper
        return {
            "allowed": False,
            "governed": True,
            "role": ctx["role"],
            "stage": stage,
            "scope": effective_scope,
            "head": head,
            "tier": "tamper",
            "code": code,
            "reason": msg,
            "hint": "Use official workflow CLI commands from the host worktree.",
            "context": ctx,
        }

    tier, fw, cnt, hint = classify_segment(raw_seg, tokens, ctx["policy"])
    base_res = {
        "governed": True,
        "role": ctx["role"],
        "stage": stage,
        "scope": effective_scope,
        "head": head,
        "tier": tier,
        "framework": fw,
        "targetCount": cnt,
        "hint": hint,
        "matchedSegment": raw_seg,
        "context": ctx,
    }

    if tier in ("non-test", "focused"):
        return dict(base_res, allowed=True, code="ALLOWED_" + tier.upper().replace("-", "_"), reason="Allowed.")

    if ctx["role"] == "child-delegate":
        return dict(
            base_res,
            allowed=False,
            code="CHILD_DELEGATE_FOCUSED_ONLY",
            reason=(
                f"Child delegate worktree ({ctx.get('matchedBy', 'delegate')}) is hard-locked to focused-only "
                f"(detected {tier} via {fw}). Only the host worktree may run task-full verification in final-gate."
            ),
        )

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
    cmd_h = command_hash(full_command or raw_seg)
    seg_h = command_hash(raw_seg)

    prev = _already_verified(tg, head, tier, cmd_h) or _already_verified(tg, head, tier, seg_h)
    if prev is not None and not is_override:
        return dict(
            base_res,
            allowed=False,
            code="ALREADY_VERIFIED_FOR_HEAD",
            reason=(
                f"HEAD {head[:12]} already passed this {prev['tier']} suite at {prev['recordedAt']} "
                f"({prev['durationMs']}ms). Reuse existing evidence instead of re-running on unchanged HEAD."
            ),
            hint="Cite the recorded verification evidence for this HEAD, run a different required suite, or commit new changes before re-verifying.",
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
                f"{tier} test run ({fw}) is hard-blocked in stage '{stage}' "
                f"(scope={effective_scope}, HEAD={head[:12]}){extra}. "
                "During development and intermediate CR rounds, run focused tests only; "
                "unlock final-gate once upon convergence for task-scoped Red + affected tests."
            ),
        )

    if tier == "repo-wide" and not (lease.get("allowRepoWide") or ctx["policy"]["allowRepoWideInFinalGate"]):
        return dict(
            base_res,
            allowed=False,
            code="REPO_WIDE_FORBIDDEN_EVEN_IN_FINAL_GATE",
            reason=(
                f"Unfiltered repo-wide test run ({fw}) is blocked even in final-gate "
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


def evaluate_command(command, cwd):
    """Evaluate EVERY expanded segment against its own effective worktree context."""
    expanded = expand_commands(command, cwd)
    ctx_cache = {}

    def ctx_for(path_obj):
        key = str(path_obj)
        if key not in ctx_cache:
            ctx_cache[key] = discover_context(path_obj)
        return ctx_cache[key]

    best_allowed = None
    any_governed = False
    for seg_cwd, raw_seg, tokens in expanded:
        ctx = ctx_for(seg_cwd)
        if ctx is None:
            continue
        any_governed = True
        res = _evaluate_segment_in_ctx(raw_seg, tokens, ctx, full_command=command)
        if not res["allowed"]:
            return res
        if best_allowed is None or TIER_RANK.get(res["tier"], -1) > TIER_RANK.get(best_allowed["tier"], -1):
            best_allowed = res

    if best_allowed is not None:
        return best_allowed

    # Fallback: check initial cwd if command had no segments (e.g. empty).
    if not any_governed:
        init_ctx = ctx_for(Path(cwd))
        if init_ctx is not None:
            return {
                "allowed": True,
                "governed": True,
                "role": init_ctx["role"],
                "stage": init_ctx["state"]["stage"],
                "scope": "focused-only" if init_ctx["role"] == "child-delegate" else init_ctx["state"]["testGate"]["scope"],
                "head": init_ctx["info"]["head"],
                "tier": "non-test",
                "code": "ALLOWED_NON_TEST",
                "reason": "Allowed.",
                "context": init_ctx,
            }

    return {
        "allowed": True,
        "governed": False,
        "code": "UNGOVERNED",
        "tier": "non-test",
        "reason": "No active Yoyo workflow state governs this workspace.",
    }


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

def _save_test_gate_cas(worktree_root, tg, expected_updated_at):
    script = ROOT / "scripts/t3-workflow-state.sh"
    args = ["bash", str(script), "update-test-gate", "--json", encode(tg)]
    if expected_updated_at:
        args.extend(["--expected-updated-at", expected_updated_at])
    proc = subprocess.run(
        args,
        cwd=worktree_root,
        capture_output=True,
        text=True,
        timeout=20,
        env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "update-test-gate failed").strip()
        if "STATE_CONFLICT" in err:
            raise ConflictError(err)
        raise ValueError(err)
    return proc.stdout.strip()


class ConflictError(ValueError):
    pass


def _mutate_host_test_gate(cwd, mutator, *, allow_cwd_override=False):
    """Execute a read-validate-commit transition with optimistic CAS retries under flock."""
    for _ in range(5):
        ctx = _require_host_context(cwd, allow_cwd_override=allow_cwd_override)
        wt = ctx["info"]["worktreeRoot"]
        expected_updated = ctx["state"].get("updatedAt", "")
        tg = json.loads(json.dumps(ctx["state"]["testGate"]))
        tg.setdefault("activeRun", None)
        result = mutator(ctx, tg)
        try:
            _save_test_gate_cas(wt, tg, expected_updated)
            return ctx, result
        except ConflictError:
            continue
    raise ValueError("STATE_CONFLICT: concurrent testGate updates exceeded retry limit")


def _require_host_context(cwd, *, allow_cwd_override=False):
    # Prevent child-delegate privilege escalation via `--cwd <host-worktree>`.
    if not allow_cwd_override:
        proc_ctx = discover_context(os.getcwd())
        if proc_ctx is not None and proc_ctx["role"] == "child-delegate":
            raise ValueError("CHILD_WORKTREE_CANNOT_UNLOCK: child delegate process cannot mutate host testGate state")
    ctx = discover_context(cwd)
    require(ctx is not None, "no active Yoyo workflow state in this worktree")
    require(ctx["role"] == "host", "CHILD_WORKTREE_CANNOT_UNLOCK: operation allowed only in host worktree")
    return ctx


def _require_clean_tree(worktree_root):
    porc = git(worktree_root, "status", "--porcelain=v1", "--untracked-files=all", "--ignore-submodules=none")
    rest = [line for line in porc.splitlines() if line.strip() and not re.match(r"^\?\? \.cr-loop-handoff-round-[0-9]+\.md$", line)]
    require(not rest, "working tree must be clean for final-gate operation")


def _latest_head_code_defect(tg, head):
    same_head = [f for f in (tg.get("failureHistory") or []) if f.get("headSha") == head]
    if same_head and same_head[-1].get("causeCategory") in CODE_DEFECT_CAUSES:
        return same_head[-1]
    return None


def _verify_cr_final_gate(ctx, *, cr_base=None, required=False):
    cr_script = ROOT.parent / "t3-cr-loop/scripts/t3-cr-state.sh"
    wt = ctx["info"]["worktreeRoot"]
    branch = ctx["info"]["branch"]
    cr_state_file = None
    if branch:
        key = re.sub(r"[^A-Za-z0-9._-]", "-", branch.replace("/", "__"))
        cand = ctx["info"]["gitCommonDir"] / "t3-cr-loop" / key / "state"
        if cand.is_file():
            cr_state_file = cand
    if cr_state_file is None:
        if required:
            raise ValueError("CR_CONVERGENCE_REQUIRED: stage3-final in stage3-cr-pr requires initialized and converged t3-cr-loop state")
        return
    require(cr_script.is_file(), "t3-cr-state.sh missing for stage3-final verification")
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


def unlock_final(cwd, *, purpose, reason, allow_repo_wide=False, max_runs=4, ttl_seconds=0, cr_base=None):
    require(purpose in ("stage3-final", "stage2-final", "direct-final", "standard-final"), "invalid unlock purpose")
    require(isinstance(reason, str) and reason.strip(), "non-empty --reason is required")
    require(type(max_runs) is int and 1 <= max_runs <= 10, "--max-runs must be 1..10")

    def _apply(ctx, tg):
        wt = ctx["info"]["worktreeRoot"]
        head = ctx["info"]["head"]
        state = ctx["state"]
        stage = state["stage"]
        meta = state["taskMeta"]
        ow = state["ownership"]
        ms = state["mergeState"]

        require(stage not in ("stage1-planning", "completed", "cleaned-up"),
                f"cannot unlock final-gate while stage is '{stage}'")
        require(tg["pendingFailureDiagnosis"] is None,
                "PENDING_FAILURE_DIAGNOSIS_REQUIRED: record root cause via record-failure-cause before re-unlocking")
        _require_clean_tree(wt)

        defect = _latest_head_code_defect(tg, head)
        if defect is not None:
            raise ValueError(
                f"CODE_DEFECT_REQUIRES_NEW_HEAD: failure on HEAD {head[:12]} was diagnosed as "
                f"'{defect['causeCategory']}'; commit a fix on a new HEAD before re-unlocking final-gate"
            )

        if allow_repo_wide:
            prev_rw = _already_verified(tg, head, "repo-wide")
            if prev_rw is not None:
                raise ValueError(
                    f"ALREADY_VERIFIED_FOR_HEAD: HEAD {head[:12]} already passed repo-wide at {prev_rw['recordedAt']}"
                )

        active_delegates = [d for d in (ow.get("allDelegates") or []) if d.get("terminalState") == "active"]
        if purpose == "stage3-final":
            require(stage in ("stage3-cr-pr", "stage2-calibrated"),
                    f"stage3-final unlock requires stage3-cr-pr or stage2-calibrated (got {stage})")
            _verify_cr_final_gate(ctx, cr_base=cr_base, required=(stage == "stage3-cr-pr"))
        elif purpose == "stage2-final":
            require(stage in ("stage2-implementing", "stage2-calibrated"),
                    f"stage2-final unlock requires stage2-implementing or stage2-calibrated (got {stage})")
            require(bool(meta.get("implementationAuthorized")), "implementationAuthorized must be true for stage2-final")
            require(not active_delegates, f"cannot unlock stage2-final while {len(active_delegates)} active delegate(s) remain")
            require(ms.get("activeMergeIntent") is None, "cannot unlock stage2-final while activeMergeIntent is open")
        elif purpose == "direct-final":
            require(meta.get("workflowTier") == "small-direct" and stage == "stage2-implementing",
                    "direct-final requires workflowTier=small-direct in stage2-implementing")
            require(bool(meta.get("implementationAuthorized")), "implementationAuthorized must be true for direct-final")
        elif purpose == "standard-final":
            require(meta.get("workflowTier") == "single-track" and stage in ("stage2-implementing", "stage2-calibrated"),
                    "standard-final requires workflowTier=single-track in stage2-implementing or stage2-calibrated")
            require(bool(meta.get("implementationAuthorized")), "implementationAuthorized must be true for standard-final")
            require(not active_delegates, f"cannot unlock standard-final while {len(active_delegates)} active delegate(s) remain")

        issued = datetime.now(timezone.utc)
        expires = (issued + timedelta(seconds=ttl_seconds)).strftime("%Y-%m-%dT%H:%M:%SZ") if ttl_seconds > 0 else ""
        tg["scope"] = "final-gate"
        tg["lease"] = {
            "headSha": head,
            "purpose": purpose,
            "allowRepoWide": bool(allow_repo_wide),
            "remainingRuns": max_runs,
            "reason": reason.strip(),
            "issuedAt": issued.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "expiresAt": expires,
        }
        return {"unlocked": True, "head": head, "scope": "final-gate", "lease": tg["lease"]}

    _, res = _mutate_host_test_gate(cwd, _apply)
    return res


def grant_override(cwd, *, reason, allow_repo_wide=False, runs=1, ttl_seconds=1800):
    require(isinstance(reason, str) and reason.strip(), "non-empty --reason is required for override")
    require(type(runs) is int and 1 <= runs <= 5, "override runs must be 1..5")

    def _apply(ctx, tg):
        head = ctx["info"]["head"]
        require(tg["pendingFailureDiagnosis"] is None,
                "PENDING_FAILURE_DIAGNOSIS_REQUIRED: record root cause via record-failure-cause first")
        defect = _latest_head_code_defect(tg, head)
        if defect is not None:
            raise ValueError(
                f"CODE_DEFECT_REQUIRES_NEW_HEAD: failure on HEAD {head[:12]} was diagnosed as "
                f"'{defect['causeCategory']}'; commit a fix on a new HEAD before granting override"
            )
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
        return {"overrideGranted": True, "head": head, "lease": tg["lease"]}

    _, res = _mutate_host_test_gate(cwd, _apply)
    return res


def claim_active_run(cwd, *, command, tier):
    """Atomically claim activeRun under flock before executing a final-gate command."""
    require(tier in TIERS, "invalid run tier")

    def _apply(ctx, tg):
        wt = ctx["info"]["worktreeRoot"]
        head = ctx["info"]["head"]
        _require_clean_tree(wt)
        tree_hash = git(wt, "rev-parse", "--verify", f"{head}^{{tree}}")
        lease_ok, lease = _lease_valid(tg, head)
        require(lease_ok, "no active valid final-gate lease for current HEAD")
        require(tg["pendingFailureDiagnosis"] is None, "PENDING_FAILURE_DIAGNOSIS_REQUIRED")

        existing = tg.get("activeRun")
        if isinstance(existing, dict):
            started = parse_utc(existing.get("startedAt", ""))
            is_stale = started is not None and (datetime.now(timezone.utc) - started).total_seconds() > ACTIVE_RUN_STALE_SECONDS
            if not is_stale:
                raise ValueError(
                    f"RUN_ALREADY_IN_PROGRESS: active run {existing['runId']} is already running on HEAD {existing['headSha'][:12]}"
                )

        cmd_h = command_hash(command)
        is_override = lease.get("purpose") == "override"
        if tier in ("task-full", "repo-wide") and not is_override:
            prev = _already_verified(tg, head, tier, cmd_h)
            if prev is not None:
                raise ValueError(
                    f"ALREADY_VERIFIED_FOR_HEAD: HEAD {head[:12]} already passed this {prev['tier']} suite at {prev['recordedAt']}"
                )

        run_id = str(uuid4())
        tg["activeRun"] = {
            "runId": run_id,
            "headSha": head,
            "treeHash": tree_hash,
            "tier": tier,
            "commandHash": cmd_h,
            "commandSummary": command_summary(command),
            "startedAt": now_utc(),
        }
        return {"claimed": True, "runId": run_id, "headSha": head, "treeHash": tree_hash, "commandHash": cmd_h}

    _, res = _mutate_host_test_gate(cwd, _apply, allow_cwd_override=True)
    return res


def abort_active_run(cwd, *, run_id=None):
    """Clear an interrupted activeRun and revoke lease for safety."""
    def _apply(ctx, tg):
        ar = tg.get("activeRun")
        require(isinstance(ar, dict), "no activeRun to abort")
        if run_id:
            require(ar.get("runId") == run_id, "activeRun runId mismatch")
        tg["activeRun"] = None
        tg["scope"] = "focused-only"
        tg["lease"] = None
        return {"aborted": True, "runId": ar["runId"]}

    _, res = _mutate_host_test_gate(cwd, _apply)
    return res


def settle_active_run(cwd, *, run_id, command, tier, exit_code, duration_ms):
    """Atomically settle a claimed final-gate run, verifying zero HEAD/tree/dirty drift."""
    require(isinstance(run_id, str) and run_id.strip(), "run_id required")
    require(type(duration_ms) is int and duration_ms >= 0, "duration_ms must be non-negative int")
    require(type(exit_code) is int, "exit_code must be int")

    def _apply(ctx, tg):
        wt = ctx["info"]["worktreeRoot"]
        live_head = ctx["info"]["head"]
        ar = tg.get("activeRun")
        require(isinstance(ar, dict) and ar.get("runId") == run_id,
                "UNVERIFIED_PASS_REQUIRES_ACTIVE_RUN: no matching claimed activeRun for runId")
        expected_head = ar["headSha"]
        expected_tree = ar["treeHash"]
        expected_hash = ar["commandHash"]
        require(command_hash(command) == expected_hash, "command does not match claimed activeRun")

        # Always clear activeRun on settlement.
        tg["activeRun"] = None

        # Verify zero drift during execution!
        live_tree = git(wt, "rev-parse", "--verify", f"{live_head}^{{tree}}")
        porc = git(wt, "status", "--porcelain=v1", "--untracked-files=all", "--ignore-submodules=none")
        dirty = [line for line in porc.splitlines() if line.strip() and not re.match(r"^\?\? \.cr-loop-handoff-round-[0-9]+\.md$", line)]
        if live_head != expected_head or live_tree != expected_tree or dirty:
            tg["scope"] = "focused-only"
            tg["lease"] = None
            return {
                "drifted": True,
                "recorded": False,
                "reason": "POST_RUN_DRIFT_INVALIDATES_PASS: HEAD or working tree changed during final-gate execution",
            }

        if exit_code == 0:
            entry = None
            if tier in ("task-full", "repo-wide"):
                entry = {
                    "headSha": expected_head,
                    "tier": tier,
                    "commandHash": expected_hash,
                    "commandSummary": command_summary(command),
                    "durationMs": duration_ms,
                    "recordedAt": now_utc(),
                }
                tg["verifiedFullRuns"].append(entry)
                lease = tg.get("lease")
                if isinstance(lease, dict) and lease.get("headSha") == expected_head:
                    rem = int(lease.get("remainingRuns", 1)) - 1
                    if rem > 0:
                        lease["remainingRuns"] = rem
                    else:
                        tg["lease"] = None
                        tg["scope"] = "focused-only"
                else:
                    tg["lease"] = None
                    tg["scope"] = "focused-only"
            return {"drifted": False, "recorded": True, "entry": entry, "scope": tg["scope"]}

        # Non-zero exit during active final-gate: ALWAYS revoke lease and require root-cause diagnosis!
        record_tier = tier if tier in ("task-full", "repo-wide") else "task-full"
        pending = {
            "headSha": expected_head,
            "tier": record_tier,
            "commandHash": expected_hash,
            "commandSummary": command_summary(command),
            "exitCode": max(1, exit_code),
            "durationMs": duration_ms,
            "failedAt": now_utc(),
            "diagnosisRequired": True,
        }
        tg["scope"] = "focused-only"
        tg["lease"] = None
        tg["pendingFailureDiagnosis"] = pending
        return {"drifted": False, "failureRecorded": True, "pendingFailureDiagnosis": pending}

    _, res = _mutate_host_test_gate(cwd, _apply, allow_cwd_override=True)
    return res


def record_full_pass(cwd, *, run_id, command, tier, duration_ms):
    """Record a passed full run strictly against a matching claimed activeRun."""
    require(tier in ("task-full", "repo-wide"), "tier must be task-full or repo-wide")
    res = settle_active_run(cwd, run_id=run_id, command=command, tier=tier, exit_code=0, duration_ms=duration_ms)
    if res.get("drifted"):
        raise ValueError(res["reason"])
    return res


def record_full_failure(cwd, *, command, tier, exit_code, duration_ms):
    require(tier in ("task-full", "repo-wide"), "tier must be task-full or repo-wide")
    require(type(exit_code) is int and exit_code >= 1, "exit_code must be >= 1")
    require(type(duration_ms) is int and duration_ms >= 0, "duration_ms must be non-negative int")

    def _apply(ctx, tg):
        head = ctx["info"]["head"]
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
        tg["activeRun"] = None
        tg["pendingFailureDiagnosis"] = pending
        return {"failureRecorded": True, "pendingFailureDiagnosis": pending}

    _, res = _mutate_host_test_gate(cwd, _apply)
    return res


def record_failure_cause(cwd, *, category, summary, prevention_hint):
    require(category in FAILURE_CAUSES, f"category must be one of: {', '.join(FAILURE_CAUSES)}")
    require(isinstance(summary, str) and summary.strip(), "non-empty --summary is required")
    require(isinstance(prevention_hint, str) and prevention_hint.strip(), "non-empty --prevention is required")

    def _apply(ctx, tg):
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

    _, res = _mutate_host_test_gate(cwd, _apply)
    return res


def record_blocked_best_effort(ctx):
    """Atomic locked increment of host testGate.blockedCount (never overwrites full testGate)."""
    try:
        wt = Path(ctx["state"]["worktreeRoot"])
        if not wt.is_dir():
            return False
        script = ROOT / "scripts/t3-workflow-state.sh"
        proc = subprocess.run(
            ["bash", str(script), "increment-test-blocked"],
            cwd=wt,
            capture_output=True,
            text=True,
            timeout=10,
            env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        )
        return proc.returncode == 0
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

    if "toolCall" in data and isinstance(data["toolCall"], dict):
        tc = data["toolCall"]
        tname = tc.get("name", "")
        args = tc.get("args") or {}
        cmd = args.get("CommandLine") or args.get("command") if tname == "run_command" else None
        return {"harness": "antigravity" if harness == "auto" else harness, "command": cmd, "cwd": cwd}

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
    """Return (exit_code, stdout_text, stderr_text) for the target harness.

    Pass-through (allowed=True) NEVER emits explicit auto-approval overrides so normal
    interactive permission prompts are preserved on all harnesses.
    """
    if harness == "antigravity":
        if allowed:
            return 0, "{}", ""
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
