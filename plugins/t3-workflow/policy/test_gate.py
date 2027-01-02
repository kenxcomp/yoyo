"""Hard-enforced tiered test gate: stage state machine, 3-tier command classifier,
cross-worktree inheritance, base-pinned policy loading, monotonic-revision CAS,
multi-harness PreToolUse hooks and idempotent hook installer.
"""
from collections import namedtuple
from datetime import datetime, timedelta, timezone
import errno
import functools
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import signal
import subprocess
import tempfile
import threading
import time
from uuid import uuid4

from communication.contracts import ROOT, decode, encode, require
from communication.state import common, git, project_key
from platform_compat import (
    atomic_write_bytes,
    ensure_private_dir,
    executable_basename,
    is_symlink_or_reparse_point,
    is_windows,
    normalize_executable_name,
    read_checked_bytes,
    run_limited_command,
    verify_ordinary_parent,
    windows_unverified_run_guidance,
)
# The hook loads this module for each Bash call of an agent, so the modules that only a build, a managed run or a pause
# needs are imported in the functions that use them.
from policy import BUILD, VERIFICATION, invocation_error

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
    "invocation-error",
)
CODE_DEFECT_CAUSES = frozenset({"focused-scope-gap", "cross-module-regression", "red-spec-mismatch"})
ENV_CAUSES = frozenset({"flaky-or-env", "stale-fixture-or-state"})

DEFAULT_POLICY = {
    "v": 1,
    "maxFocusedTargets": 3,
    "allowRepoWideInFinalGate": False,
    "allowWholeTargetInFocused": False,
    "strictUnknownScripts": False,
    "quietTimeoutSeconds": 600,
    "wallTimeoutSeconds": 1800,
    "focusedPatterns": [],
    "taskFullPatterns": [],
    "repoWidePatterns": [],
    "heavyBuildPatterns": [],
    "releaseBuildPatterns": [],
    "allowCommands": [],
    "customRunners": [],
}
PATTERN_LISTS = ("focusedPatterns", "taskFullPatterns", "repoWidePatterns", "heavyBuildPatterns", "releaseBuildPatterns",
                 "allowCommands")
TIMEOUT_KEYS = ("quietTimeoutSeconds", "wallTimeoutSeconds")

TRANSPARENT_WRAPPERS = frozenset({"time", "nohup", "command", "exec", "setsid", "xcrun"})
SHELL_BINARIES = frozenset({"sh", "bash", "zsh", "dash", "ksh"})
WINDOWS_SHELL_BINARIES = frozenset({"cmd", "powershell", "pwsh"})
FINAL_GATE_SHELL_BINARIES = SHELL_BINARIES | WINDOWS_SHELL_BINARIES
SCRIPT_INTERPRETERS = frozenset({"python", "python3", "node", "ruby", "perl"})
SHELL_GRAMMAR_PREFIXES = frozenset({"{", "!", "if", "then", "do", "else", "elif", "while", "until", "coproc"})
SHELL_GRAMMAR_SUFFIXES = frozenset({"}", "fi", "done"})
_OUTER_GRAMMAR_RE = re.compile(r"^(?:(?:%s)(?:\s+|$))+|(?:\s+\})+$" % "|".join(map(re.escape, SHELL_GRAMMAR_PREFIXES)))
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
CONCRETE_JS_FILE_RE = re.compile(r"\.(?:[cm]?[jt]sx?|spec|test)$", re.IGNORECASE)
ENV_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=.*$")
WILDCARD_FILTER_RE = re.compile(r"^[\.\*\+\^\$\?\[\]\(\)\|\\#:/]+$")
HOOK_MARKER = "t3-test-gate.py"
ANTIGRAVITY_HOOK_KEY = "yoyo-t3-test-gate"
DELEGATE_MARKER_TTL_SECONDS = 120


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
        "revision": 0,
        "lease": None,
        "activeRun": None,
        "verifiedFullRuns": [],
        "pendingFailureDiagnosis": None,
        "failureHistory": [],
        "overrides": [],
        "blockedCount": 0,
    }


def command_hash(cmd):
    return hashlib.sha256(cmd.strip().encode("utf-8", errors="replace")).hexdigest()


def suite_identity_hash(effective_cwd, worktree_root, unwrapped_tokens, env_overrides=None):
    """Canonical suite identity preserving quoted argument boundaries, relative directory,
    and explicit environment selection overrides (e.g. PLATFORM=ios vs PLATFORM=macos).
    """
    try:
        rel = str(Path(effective_cwd).resolve().relative_to(Path(worktree_root).resolve()))
    except ValueError:
        rel = str(Path(effective_cwd).resolve())
    norm_env = sorted((str(k), None if v is None else str(v)) for k, v in (env_overrides or {}).items())
    payload = json.dumps(
        {"cwd": rel, "env": norm_env, "argv": list(unwrapped_tokens)},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8", errors="replace")).hexdigest()


def command_summary(cmd, limit=180):
    compact = " ".join(cmd.strip().split())
    return compact if len(compact) <= limit else compact[: limit - 3] + "..."


def _pid_is_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    except OSError as exc:
        if exc.errno == errno.ESRCH:
            return False
    try:
        proc = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, timeout=2)
        if proc.returncode != 0:
            return False
        stat = proc.stdout.strip()
        if not stat or stat.startswith("Z"):
            return False
    except Exception:
        pass
    return True


def _pgid_is_alive(pgid):
    if not isinstance(pgid, int) or pgid <= 0:
        return False
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    except OSError as exc:
        if exc.errno == errno.ESRCH:
            return False
    try:
        proc = subprocess.run(["ps", "-o", "stat=", "-g", str(pgid)], capture_output=True, text=True, timeout=2)
        if proc.returncode != 0:
            return False
        live = [s.strip() for s in proc.stdout.splitlines() if s.strip() and not s.strip().startswith("Z")]
        return bool(live)
    except Exception:
        return True


def _active_run_is_alive(ar):
    if not isinstance(ar, dict):
        return False
    if is_windows():
        from policy import process_identity
        return process_identity.observe(ar).status != process_identity.PROVEN_GONE
    return _pid_is_alive(ar.get("pid")) or _pgid_is_alive(ar.get("pgid"))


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
    for key in TIMEOUT_KEYS:
        if key in data:
            require(type(data[key]) is int and 0 <= data[key] <= 86400, f"{key} must be integer 0..86400")
    for key in PATTERN_LISTS:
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
    if not is_symlink_or_reparse_point(path) and not path.exists():
        return None
    require(not is_symlink_or_reparse_point(path) and path.is_file(), f"unsafe policy file: {path}")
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


def _merge_policy(base, layer):
    out = dict(base)
    for k in ("maxFocusedTargets", "allowRepoWideInFinalGate", "allowWholeTargetInFocused", "strictUnknownScripts",
              *TIMEOUT_KEYS):
        if k in layer:
            out[k] = layer[k]
    for k in PATTERN_LISTS:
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


def _policy_layers(repo_root, project_id, governed, base_sha):
    """Every layer that applies as (source category, place, document), the strongest last. Nothing is validated yet.

    When governed=True, ONLY reads repo .t3-test-policy.json pinned at base_sha (expectedBaseSha).
    If base_sha has no policy file or is unset, never falls back to task-branch HEAD or working tree
    so a governed task cannot weaken its own enforcement. User-level config remains authoritative.
    """
    user_file = user_policy_path()
    user_data = None
    try:
        user_data = _read_safe_json(user_file)
    except (OSError, ValueError):
        user_data = None

    if isinstance(user_data, dict):
        if "default" in user_data or "projects" in user_data:
            if isinstance(user_data.get("default"), dict):
                yield "user-default", f"{user_file}#default", dict(user_data["default"], v=user_data.get("v", 1))
        else:
            yield "user-default", str(user_file), user_data

    if repo_root is not None:
        proj_data = None
        proj_src = None
        if governed:
            if base_sha:
                proj_data = _read_git_pinned_policy(repo_root, base_sha)
                if proj_data is not None:
                    proj_src = f"{repo_root}/.t3-test-policy.json@{base_sha[:12]}"
        else:
            proj_file = Path(repo_root) / ".t3-test-policy.json"
            try:
                proj_data = _read_safe_json(proj_file)
                if proj_data is not None:
                    proj_src = str(proj_file)
            except (OSError, ValueError):
                proj_data = None

        if isinstance(proj_data, dict):
            yield "repository", proj_src, proj_data

    if isinstance(user_data, dict) and isinstance(user_data.get("projects"), dict):
        projects = user_data["projects"]
        keys = []
        if project_id:
            keys.append(project_id)
        if repo_root is not None:
            keys.append(Path(repo_root).name)
        for key in keys:
            if key in projects and isinstance(projects[key], dict):
                yield "user-project", f"{user_file}#projects.{key}", dict(projects[key], v=user_data.get("v", 1))
                break


def load_policy(repo_root=None, project_id=None, *, governed=False, base_sha=None):
    """Load the merged test-gate policy and the places of its layers. An invalid layer is left out as a whole."""
    merged = json.loads(json.dumps(DEFAULT_POLICY))
    sources = []
    for _, place, layer in _policy_layers(repo_root, project_id, governed, base_sha):
        try:
            validate_policy(layer)
        except ValueError:
            continue
        merged = _merge_policy(merged, layer)
        sources.append(place)
    return merged, sources


def resolve_run_limits(cwd, ctx, *, quiet=None, wall=None):
    """The timeouts of one `run`. `ctx` is its governing context, or None for the policy of the worktree at `cwd`.

    An invalid timeout in a layer that applies is an error, also when another source wins. Any other invalid layer is
    left out as in `load_policy`."""
    from policy import run_watch
    if ctx:
        root, project = ctx["info"]["worktreeRoot"], ctx["projectId"]
        base_sha = (ctx["state"].get("taskMeta") or {}).get("expectedBaseSha") or None
    else:
        info = _git_info(Path(cwd).expanduser())
        root, base_sha = info and info["worktreeRoot"], None
        project = project_key(root) if root else None
    layers = [run_watch.Layer(run_watch.DEFAULT, "the built-in policy", DEFAULT_POLICY)]
    for source, place, document in _policy_layers(root, project, bool(ctx), base_sha):
        timeouts = {key: document[key] for key in TIMEOUT_KEYS if key in document}
        run_watch.resolve_limits([*layers, run_watch.Layer(source, place, timeouts)], environ={})
        try:
            validate_policy(document)
        except ValueError:
            continue
        layers.append(run_watch.Layer(source, place, timeouts))
    return run_watch.resolve_limits(layers, quiet=quiet, wall=wall)


# --------------------------------------------------------- Shell & Classifier ----

def _names_xcodebuild(text):
    """Whether no quote, separator or nested command in a comment of this text counts. Other texts are read as before."""
    return "xcodebuild" in text.lower()


_PATTERN_FLAG_RE = re.compile(r"(?<=\()#[^\s()]+\)")  # Such as `(#i)` in zsh.


def _comments(text):
    """The start and the end of each comment outside of quotes, nested parts and `${...}`."""
    found, index, quote, braces, is_start = {}, 0, "", 0, True
    while "#" in text and index < len(text):
        char, end = text[index], index + 1
        if char == "\\" and quote != "'":
            end += 1
            is_start = is_start and text[end - 1:end] == "\n"  # A line continuation is nothing.
        elif quote != "'" and _nested_end(text, index) > index:
            end, is_start = _nested_end(text, index), False
        elif quote or char in "'\"":
            quote, is_start = ("" if char == quote else quote or char), False
        elif char == "#" and is_start and not braces and not _PATTERN_FLAG_RE.match(text, index):
            end = found[index] = (text + "\n").index("\n", index)
        else:
            braces = max(0, braces + text.startswith("${", index) - (char == "}"))
            is_start = char in " \t\n;|&("
        index = end
    return found


def _extract_command_substitutions(text, has_comments=False, *, dialect="posix"):
    """Extract inner command strings from $(...) and `...` outside single quotes and comments."""
    subs = []
    comments = _comments(text) if has_comments else {}
    n = len(text)
    i = 0
    seg_start = 0
    in_single = False
    in_double = False
    while i < n:
        ch = text[i]
        if ch == "\\" and not in_single:
            if dialect == "posix":
                if i + 1 < n:
                    i += 2
                    continue
            else:
                allow_dir_bs = False
                if in_double:
                    seg_prefix = text[seg_start:i].lstrip().lower()
                    allow_dir_bs = seg_prefix.startswith(("cd ", "cd\t", "pushd ", "pushd\t"))
                nxt, _, _ = invocation_error.scan_windows_backslashes(
                    text, i, in_double=in_double, allow_dir_trailing_bs=allow_dir_bs
                )
                i = nxt
                continue
        if ch == "'" and not in_double:
            in_single = not in_single
            i += 1
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            i += 1
            continue
        if not in_single and not in_double and ch in ";\n|&":
            seg_start = i + 1
            i += 1
            continue
        end = i if in_single else _nested_end(text, i)
        end = comments.get(i, end)
        if end > i:
            inner = "" if ch == "#" else text[i + (2 if ch == "$" else 1) : end - 1].strip()
            if inner:
                subs.append(inner)
            i = end
            continue
        i += 1
    return subs


def _prefix_allows_subshell(prefix_text):
    """Return True if prefix before '(' consists only of whitespace and shell prefixes like '!', 'time', '{', 'if', 'then', 'do'."""
    stripped = prefix_text.strip()
    if not stripped:
        return True
    toks = stripped.split()
    return all(t in SHELL_GRAMMAR_PREFIXES or t in TRANSPARENT_WRAPPERS for t in toks)


_NESTED_RE = re.compile(r"\$\(|`")
_BACKTICKS_RE = re.compile(r"`(?:\\.|[^`\\])*`", re.DOTALL)
# A plain `${...}`, a comment, or a heredoc up to the line that ends it.
_UNREAD_RE = re.compile(r"""\$\{[^{}"'`\\\n]*\}|(?<=[\s;|&(])\#[^\n]*|(?<!<)<<-?[ \t]*(["']?)\\?([^\s"'\\;|&()<>]+)\1[^\n]*\n"""
                        r"""(?:[^\n]*\n)*?\t*\2[ \t\r]*(?=\n|$)""")


def _skip_balanced_parens(command, start_idx):
    """Given command[start_idx] == '(', return index right after its matching ')' (respecting quotes/escapes)."""
    n = len(command)
    depth = 1
    i = start_idx + 1
    sq = False
    dq = False
    while i < n and depth > 0:
        c = command[i]
        if c == "\\" and not sq and i + 1 < n:
            i += 2
            continue
        # Neither a bracket nor a quote counts in another nested part, a comment or the body of a heredoc.
        if not sq and command.startswith("$(", i):
            i = _skip_balanced_parens(command, i + 1)
            continue
        skipped = None if sq else _BACKTICKS_RE.match(command, i) or not dq and _UNREAD_RE.match(command, i)
        if skipped:
            i = skipped.end()
            continue
        if c == "'" and not dq:
            sq = not sq
        elif c == '"' and not sq:
            dq = not dq
        elif not sq and not dq:
            if c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
        i += 1
    return i


def _nested_end(text, index):
    """The index behind the complete `$(...)` or backticks at `index`, also in double quotes. Without one, `index`."""
    if text.startswith("$(", index):
        end = _skip_balanced_parens(text, index + 1)
        return end if text[end - 1] == ")" else index
    ticks = _BACKTICKS_RE.match(text, index)
    return ticks.end() if ticks else index


def _strip_heredocs_with_bodies(command):
    """Strip top-level heredoc bodies (<<EOF, <<-EOF, <<'EOF', <<"EOF", <<\\EOF) outside quotes/parens.

    Returns (stripped_command, bodies_list). Skips $((...)), ((...)), $(...), and (...) subshells
    so arithmetic bit-shifts `<<` are never misread as heredocs and subshell heredocs are parsed
    when expand_commands recurses into the subshell.
    """
    if "<<" not in command:
        return command, []
    out = []
    bodies = []
    n = len(command)
    i = 0
    in_single = False
    in_double = False
    pending = []

    while i < n:
        ch = command[i]
        if ch == "\\" and not in_single and i + 1 < n:
            out.append(ch)
            out.append(command[i + 1])
            i += 2
            continue
        end = i if in_single else _nested_end(command, i)
        if end > i:
            out.append(command[i:end])
            i = end
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            out.append(ch)
            i += 1
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            out.append(ch)
            i += 1
            continue
        if not in_single and not in_double:
            if ch == "#" and (i == 0 or command[i - 1] in (" ", "\t", "\n", ";", "|", "&", "(")):
                nl = command.find("\n", i)
                if nl == -1:
                    out.append(command[i:])
                    i = n
                else:
                    out.append(command[i:nl])
                    i = nl
                continue
            if ch == "(":
                end = _skip_balanced_parens(command, i)
                out.append(command[i:end])
                i = end
                continue
            if ch == "<" and i + 1 < n and command[i + 1] == "<":
                if i + 2 < n and command[i + 2] == "<":
                    out.append("<<<")
                    i += 3
                    continue
                j = i + 2
                strip_tabs = False
                if j < n and command[j] == "-":
                    strip_tabs = True
                    j += 1
                while j < n and command[j] in (" ", "\t"):
                    j += 1
                delim_chars = []
                was_quoted = False
                k = j
                while k < n and command[k] not in (" ", "\t", "\n", ";", "|", "&", ")", "(", "<", ">"):
                    c = command[k]
                    if c == "\\" and k + 1 < n:
                        was_quoted = True
                        delim_chars.append(command[k + 1])
                        k += 2
                    elif c in ("'", '"'):
                        was_quoted = True
                        q = c
                        k += 1
                        while k < n and command[k] != q:
                            if q == '"' and command[k] == "\\" and k + 1 < n:
                                delim_chars.append(command[k + 1])
                                k += 2
                            else:
                                delim_chars.append(command[k])
                                k += 1
                        if k < n and command[k] == q:
                            k += 1
                    else:
                        delim_chars.append(c)
                        k += 1
                delim = "".join(delim_chars)
                if delim:
                    pending.append((delim, strip_tabs, was_quoted))
                out.append(command[i:k])
                i = k
                continue
            if ch == "\n" and pending:
                out.append("\n")
                i += 1
                for delim, strip_tabs, was_quoted in pending:
                    body_lines = []
                    while i < n:
                        nl = command.find("\n", i)
                        if nl == -1:
                            line = command[i:]
                            i = n
                        else:
                            line = command[i:nl]
                            i = nl + 1
                        cmp_line = line.lstrip("\t") if strip_tabs else line
                        if cmp_line.rstrip("\r") == delim:
                            break
                        body_lines.append(line)
                    body_text = "\n".join(body_lines)
                    bodies.append(body_text)
                    if not was_quoted and body_lines:
                        for sub in _extract_command_substitutions(body_text):
                            out.append(sub + "\n")
                pending = []
                continue
        out.append(ch)
        i += 1
    return "".join(out), bodies


def _strip_heredocs(command):
    return _strip_heredocs_with_bodies(command)[0]


def _count_top_level_heredocs(segment):
    """Count top-level unquoted heredoc operators (`<<` / `<<-`, excluding `<<<`) in one segment."""
    if "<<" not in segment:
        return 0
    cnt = 0
    n = len(segment)
    i = 0
    sq = False
    dq = False
    while i < n:
        ch = segment[i]
        if ch == "\\" and not sq and i + 1 < n:
            i += 2
            continue
        end = i if sq else _nested_end(segment, i)
        if end > i:
            i = end
            continue
        if ch == "'" and not dq:
            sq = not sq
            i += 1
            continue
        if ch == '"' and not sq:
            dq = not dq
            i += 1
            continue
        if not sq and not dq:
            if ch == "#" and (i == 0 or segment[i - 1] in (" ", "\t", "\n", ";", "|", "&", "(")):
                nl = segment.find("\n", i)
                if nl == -1:
                    break
                i = nl + 1
                continue
            if ch == "(":
                i = _skip_balanced_parens(segment, i)
                continue
            if ch == "<" and i + 1 < n and segment[i + 1] == "<":
                if i + 2 < n and segment[i + 2] == "<":
                    i += 3
                    continue
                cnt += 1
                i += 2
                continue
        i += 1
    return cnt


def split_shell_segments_with_ops(command, *, _heredocs_stripped=False, dialect=None):
    """Split shell command into [(text, is_subshell, sep_before, sep_after)] preserving subshells cleanly."""
    eff_dialect = invocation_error.resolve_command_dialect(command, dialect=dialect)
    if not _heredocs_stripped:
        command = _strip_heredocs(command)
    segments = []
    buf = []
    comments = _comments(command) if _names_xcodebuild(command) else {}
    n = len(command)
    i = 0
    in_single = False
    in_double = False
    paren_depth = 0
    is_sub = False
    sub_negated = False
    sep_before = ""

    def flush(next_sep=""):
        nonlocal buf, is_sub, sub_negated, sep_before
        seg = "".join(buf).strip()
        if seg:
            segments.append((seg, is_sub, sep_before, next_sep, sub_negated))
        elif next_sep == "&" and segments:
            # Record trailing background '&' on preceding segment!
            prev_s, prev_sub, prev_bef, _, prev_neg = segments[-1]
            segments[-1] = (prev_s, prev_sub, prev_bef, "&", prev_neg)
        buf = []
        is_sub = False
        sub_negated = False
        sep_before = next_sep

    while i < n:
        ch = command[i]
        if ch == "\\" and not in_single:
            if eff_dialect == "posix":
                if i + 1 < n:
                    buf.append(ch)
                    buf.append(command[i + 1])
                    i += 2
                    continue
            else:
                allow_dir_bs = False
                if in_double:
                    buf_prefix = "".join(buf).strip().lower()
                    allow_dir_bs = buf_prefix.startswith(("cd ", "cd\t", "pushd ", "pushd\t"))
                nxt, _, _ = invocation_error.scan_windows_backslashes(
                    command, i, in_double=in_double, allow_dir_trailing_bs=allow_dir_bs
                )
                buf.append(command[i:nxt])
                i = nxt
                continue
        end = i if in_single else _nested_end(command, i)
        end = comments.get(i, end)
        if end > i:
            buf.append(command[i:end])
            i = end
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
            if ch == "(":
                prefix_str = "".join(buf)
                if paren_depth == 0 and _prefix_allows_subshell(prefix_str):
                    paren_depth = 1
                    is_sub = True
                    sub_negated = any(t == "!" for t in _safe_split_tokens(prefix_str, dialect=eff_dialect))
                    buf = []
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
                    # Preserve redirections (2>&1, 1>&2, >&2, <&0, &>/dev/null, >|log) intact!
                    is_behind = buf[-1:] == [">"] or ch == "&" and buf[-1:] == ["<"]
                    if is_behind and buf[-2:-1] != ["\\"] or command.startswith("&>", i):
                        buf.append(ch)
                        i += 1
                        continue
                    op = ch * 2 if (i + 1 < n and command[i + 1] == ch) else ch
                    flush(op)
                    i += len(op)
                    continue
        buf.append(ch)
        i += 1
    flush("")
    return segments


def split_shell_segments(command, *, dialect=None):
    return [seg for seg, _, _, _, _ in split_shell_segments_with_ops(command, dialect=dialect)]


def _peel_env_and_wrappers(tokens, cur_cwd, *, expand_env_split=True):
    """Peel leading KEY=VAL and transparent wrappers via shared SSOT in invocation_error (C5, C30)."""
    cwd, env_overrides, rem, _aborted = invocation_error.peel_command_wrappers(
        tokens, cur_cwd=cur_cwd, peel_xcrun_exec_flags=False, expand_env_split=expand_env_split,
    )
    return cwd, env_overrides, rem


def parse_final_gate_invocation(cmd_str, argv, base_cwd, *, dialect=None):
    """Whether a managed run may start this command directly (always with shell=False), and how.

    Only for a command that is about to start. `read_command` tells what a command is, also one that is refused here.
    Accepts either direct argv (`run -- <cmd...>`) or a single simple `--command` string
    (with optional single leading `cd <dir> &&`), rejecting shell operators (; || | & newlines),
    subshells, command substitutions, negation (!), and shell binaries (sh/bash/zsh/cmd/powershell/pwsh/eval).
    `segment` of the result is the raw text of the executed command without that `cd`. Admission matches the policy
    patterns against the same text, so every later decision about the run has to use it too.
    """
    eff_cwd, is_redirected = Path(base_cwd).resolve(), False
    if argv is not None:
        raw_tokens = list(argv)
        segment = cmd_str or shlex.join(raw_tokens)
    else:
        if not cmd_str or not cmd_str.strip():
            raise ValueError("UNSAFE_FINAL_GATE_SHELL: empty final-gate command")
        eff_dialect = invocation_error.resolve_command_dialect(cmd_str, dialect=dialect)
        comments = _comments(cmd_str) if _names_xcodebuild(cmd_str) else {}
        if _extract_command_substitutions(cmd_str, bool(comments), dialect=eff_dialect) or "`" in cmd_str[:min(comments, default=None)]:
            raise ValueError("UNSAFE_FINAL_GATE_SHELL: command substitutions are forbidden in final-gate runs; pass direct argv via 'run -- <cmd>'")
        segs = split_shell_segments_with_ops(cmd_str, dialect=eff_dialect)
        if not segs or len(segs) > 2:
            raise ValueError("UNSAFE_FINAL_GATE_SHELL: final-gate runs must execute a single command per invocation (use 'run -- <cmd>')")
        for seg, is_sub, sep_b, sep_a, sub_neg in segs:
            if is_sub or sub_neg or sep_b in (";", "||", "|", "&", "\n") or sep_a in (";", "||", "|", "&", "\n"):
                raise ValueError("UNSAFE_FINAL_GATE_SHELL: shell operators (;, ||, |, &, subshells, !) are forbidden in final-gate runs; pass direct argv via 'run -- <cmd>'")
        texts = [_read_shell(seg[0], dialect=eff_dialect) for seg in segs]
        is_redirected = any(row[2] for row in texts)
        if len(segs) == 2:
            first_toks = texts[0][1]
            if not (first_toks and first_toks[0] == "cd" and segs[0][3] == "&&"):
                raise ValueError(
                    "COMPOUND_MULTI_SUITE_FORBIDDEN_IN_FINAL_GATE: only a single 'cd <dir> && <cmd>' prefix is allowed; run each suite separately via 'run -- <cmd>'"
                )
            target = next((t for t in first_toks[1:] if not t.startswith("-")), None)
            if not target or target == "-":
                raise ValueError("UNSAFE_FINAL_GATE_SHELL: explicit directory path required for 'cd' in final-gate")
            cand = Path(target).expanduser()
            eff_cwd = (cand if cand.is_absolute() else (eff_cwd / cand)).resolve()
        segment, raw_tokens = segs[-1][0], texts[-1][1]

    if not raw_tokens or raw_tokens[0] == "!":
        raise ValueError("UNSAFE_FINAL_GATE_SHELL: negation or empty command forbidden in final-gate runs")
    if is_redirected:
        raise ValueError("UNSAFE_FINAL_GATE_SHELL: shell redirections require a shell; pass direct test command via 'run -- <cmd>'")

    # Keep real wrapper binaries (timeout/xcrun/nice/nohup/time/arch/caffeinate) intact for execution,
    # peeling ONLY leading shell KEY=VAL assignments (and shell builtin `command` with its options) for exec_argv!
    exec_cwd = eff_cwd
    exec_env = {}
    exec_idx = 0
    while exec_idx < len(raw_tokens):
        tok = raw_tokens[exec_idx]
        if ENV_ASSIGN_RE.match(tok):
            k, v = tok.split("=", 1)
            exec_env[k] = v
            exec_idx += 1
            continue
        if normalize_executable_name(tok) == "command":
            behind = invocation_error.skip_wrapper_options("command", raw_tokens, exec_idx + 1)
            if behind is not None:
                if any(t != "--" for t in raw_tokens[exec_idx + 1:behind]):
                    # `-p` searches the system default PATH, which only the shell builtin knows. The launcher would
                    # find the program on PATH of the caller, so it could run and record another one.
                    raise ValueError("UNSAFE_FINAL_GATE_SHELL: 'command -p' searches another PATH than this run; pass the command without it via 'run -- <cmd>', with an absolute path if the program matters")
                exec_idx = behind
                continue
        break
    exec_argv = raw_tokens[exec_idx:]

    suite_cwd, env_overrides, unwrapped = _peel_env_and_wrappers(raw_tokens, eff_cwd)
    if not unwrapped or not exec_argv:
        raise ValueError("UNSAFE_FINAL_GATE_SHELL: missing executable command")
    for cmd0 in (normalize_executable_name(exec_argv[0]), normalize_executable_name(_executable_words(unwrapped)[0])):
        if cmd0 in FINAL_GATE_SHELL_BINARIES or cmd0 in ("eval", "exec", "source", "."):
            raise ValueError(
                f"UNSAFE_FINAL_GATE_SHELL: invoking shell '{cmd0}' in final-gate is forbidden so exit codes cannot be masked; pass the test command directly via 'run -- <cmd>'"
            )
    return {
        "segment": segment,
        "cwd": suite_cwd,
        "env_overrides": env_overrides,
        "argv": unwrapped,
        "exec_cwd": exec_cwd,
        "exec_env": exec_env,
        "exec_argv": exec_argv,
    }


def _safe_split_tokens(segment, *, dialect=None):
    return invocation_error.split_shell_tokens(segment, dialect=dialect)


# A redirection with its file descriptor, the start of a process substitution, and the pieces of a shell text that are
# neither in double quotes nor a nested part.
_REDIRECTION_RE = re.compile(r"&>>?|(\d*)(?:<<<|<<-?|<>|[<>]&-?|>>?\|?|<)")
_PROCESS_RE = re.compile(r"\d*[<>]\(|=\(")
_PIECE_RE = re.compile(r"""\\.|'[^']*'|[ \t\r\n]+|\d+|[^ \t\r\n\d\\'"`$<>&]+|.""", re.DOTALL)

# The newline of a line continuation at the end is already gone.
_CONTINUATION_RE = re.compile(r"\\(?:\n|$)|(\\.)", re.DOTALL)


def _double_quoted(text, index, *, dialect="posix", allow_dir_trailing_bs=False):
    """The index behind the string in double quotes at `index`, and its value. A nested part stays as it is written."""
    value, end = "", index + 1
    while end < len(text) and text[end] != '"':
        start, end = end, _nested_end(text, end)
        if end == start:
            if dialect == "windows":
                if text[start] == "\\":
                    nxt, decoded, _ = invocation_error.scan_windows_backslashes(
                        text, start, in_double=True, allow_dir_trailing_bs=allow_dir_trailing_bs
                    )
                    value += decoded
                    end = nxt
                    continue
                value += text[start]
                end = start + 1
                continue
            end += 2 if text[start] == "\\" else 1
        piece = text[start:end]
        if dialect == "windows":
            value += piece
        else:
            value += {"\\\n": "", '\\"': '"', "\\\\": "\\", "\\$": "$", "\\`": "`"}.get(piece, piece)
    return (end + 1, value) if end < len(text) else (index + 1, '"')


def _read_shell(segment, *, dialect="posix"):
    """The text of a segment without what only the shell reads, its words, and whether it has a redirection.

    Every reader of a command text uses these words. A nested part, which is `$(...)`, `$((...))`, backticks, `<(...)`,
    `>(...)` or `=(...)`, is one word with all that is attached to it, so its inner words are never arguments of the
    outer command. Line continuations go. Digits are a file descriptor only if a word starts with them. A process
    substitution that is the target of a redirection goes with it. `<<` loses only what is attached, because another
    function reads its content."""
    out, words, index, state, is_redirected = [], [], 0, "blank", False
    comments = _comments(segment)
    while index < len(segment):
        # The comment behind any other command is still read, so that no tier outside of heavy builds changes.
        end = comments.get(index)
        if end and _runs_xcodebuild(_executable_words(_strip_shell_grammar(words))):
            index = end
            continue
        operator = _REDIRECTION_RE.match(segment, index)
        process = _PROCESS_RE.match(segment, index)
        # `=(...)` is one only in zsh and at the start of a word.
        is_process = bool(process) and (process[0] != "=(" or state == "blank")
        is_redirected = is_redirected or bool(operator) or is_process
        if operator and not is_process and (state in ("blank", "closed") or not operator[1]):
            is_attached = operator[0].strip("0123456789-") == "<<"
            state = "target" if is_attached else "closed" if operator[0].endswith("&-") else "operator"
            index = operator.end()
            continue
        # In zsh, `>>(...)` is `>` with a process substitution, so the bracket behind an operator counts too.
        is_process = is_process or segment[index] == "(" and state in ("operator", "target")
        end = _skip_balanced_parens(segment, segment.index("(", index)) if is_process else _nested_end(segment, index)
        if end > index:
            piece = value = segment[index:end]
            if not is_process and not piece.startswith("$(("):
                cut = 2 if piece[0] == "$" else 1
                piece = piece[:cut] + _read_shell(piece[cut:-1], dialect=dialect)[0] + piece[-1]
        elif dialect == "windows" and segment[index] == "\\":
            end, value, _ = invocation_error.scan_windows_backslashes(
                segment, index, in_double=False, allow_dir_trailing_bs=False
            )
            piece = segment[index:end]
        elif segment[index] == '"':
            is_dir_cmd = (
                bool(words)
                and (len(words) >= 2 or state == "blank")
                and words[0].lower() in ("cd", "pushd")
            )
            end, value = _double_quoted(
                segment, index, dialect=dialect, allow_dir_trailing_bs=is_dir_cmd
            )
            piece = segment[index:end] if dialect == "windows" else _CONTINUATION_RE.sub(r"\1", segment[index:end])
        else:
            end = _PIECE_RE.match(segment, index).end()
            piece = value = segment[index:end]
            if piece[0] == "\\":
                piece = _CONTINUATION_RE.sub(r"\1", piece)
                value = piece[1:]
            elif piece[0] == "'" and len(piece) > 1:
                value = piece[1:-1]
        index = end
        if not piece.strip(" \t\r\n"):  # Shells split at no other blank, such as a no-break space.
            state = "blank" if piece and state != "operator" else state
        elif state in ("operator", "target"):
            state = "target"
        elif state == "word":
            out[-1] += piece
            words[-1] += value
        else:
            out.append(piece)
            words.append(value)
            state = "word"
    return " ".join(out), words, is_redirected


def _strip_shell_grammar(tokens):
    """Strip leading shell keywords and braces (!, {, if, then, fi, done, ...) and the `}` that ends a zsh group.

    `fi` and `done` are keywords only in the place of a command, so elsewhere they are arguments."""
    out = list(tokens)
    is_group = False
    while out:
        if out[0] in SHELL_GRAMMAR_PREFIXES or out[0] in SHELL_GRAMMAR_SUFFIXES:
            out.pop(0)
        elif out[0].startswith("{") and len(out[0]) > 1:
            out[0], is_group = out[0][1:], True
        else:
            break
    while out and out[-1] == "}":
        out.pop()
    if out and is_group and out[-1].endswith("}") and "${" not in out[-1]:
        out[-1] = out[-1][:-1]
    return out


def _executable_words(tokens):
    """The words from the executable on, also behind the xcrun options that a suite identity keeps."""
    words = invocation_error.peel_command_wrappers(["xcrun", *tokens], peel_xcrun_exec_flags=True)[2]
    return _strip_shell_grammar(words) or list(tokens)


def _runs_xcodebuild(words):
    return bool(words) and normalize_executable_name(words[0]) == "xcodebuild"


def _working_directory(start, tokens):
    """Where `git -C`, `make -C` or `pnpm --dir` works. A suite key keeps the start directory, like a managed run."""
    words = _executable_words(tokens)
    if words and normalize_executable_name(words[0]) in ("git", "make", "pnpm"):
        for option, value in zip(words[1:], words[2:]):
            if option in ("-C", "--dir") and not _NESTED_RE.search(value):
                return (start / Path(value).expanduser()).resolve()
    return start


def _literal_path(word, base):
    """The path that a word names, or None when only the shell can tell."""
    try:
        path = Path(word).expanduser()
        if re.search(r"[$`]", word) or (base is None and not path.is_absolute()):
            return None
        path = (path if path.is_absolute() else base / path).resolve()
        return None if re.search(r"[*?\[{]", word) and not path.exists() else path
    except (OSError, RuntimeError, ValueError):
        return None


class PushTrace:
    """The publication target of each `git push`, filled while expand_commands walks a command.

    Unlike the candidate directories of the test policy it follows one directory, applies every -C and knows GIT_DIR.
    A directory of None means that only the shell can tell it."""

    GIT_VALUE_OPTIONS = ("-C", "-c", "--git-dir", "--work-tree", "--namespace", "--config-env", "--super-prefix", "--attr-source")

    def __init__(self, directory, git_dir=None, parent=None):
        self.directory, self.previous, self.stack = directory, directory, []
        self.git_dir, self.shell_git_dir = git_dir, None  # Exported, and only set in the shell.
        self.pushes = parent.pushes if parent else []
        self.seen = parent.seen if parent else {}  # Directory -> (git info, context) of the shared discovery.

    def enter(self, here=None):
        """The trace of a nested shell that starts at `here`, a (directory, GIT_DIR)."""
        return PushTrace(*(here or (self.directory, self.git_dir)), self)

    def unresolved(self):
        self.pushes.append({"directory": None, "gitDir": None, "configs": [], "args": []})

    def change_directory(self, tokens, only_on_success):
        here = self.directory
        word = next((t for t in tokens[1:] if not t.startswith("-")), None)
        if tokens[0] == "popd":
            target = self.stack.pop() if self.stack else here
        elif tokens[1:2] == ["-"]:
            target = self.previous
        elif word is None:
            target = None if tokens[0] == "pushd" else Path.home().resolve()
        else:
            target = _literal_path(word, here)
            if target and not only_on_success and not target.is_dir():
                return
        if tokens[0] == "pushd":
            self.stack.append(here)
        self.previous, self.directory = here, target

    def segment(self, segment, *, dialect=None):
        """Record a push or an exported GIT_DIR. Returns the directory and GIT_DIR that a nested shell inherits."""
        eff_dialect = invocation_error.resolve_command_dialect(segment, dialect=dialect)
        tokens = _strip_shell_grammar(_read_shell(segment, dialect=eff_dialect)[1])
        directory, env, words, aborted = invocation_error.peel_command_wrappers(tokens, cur_cwd=self.directory)
        if directory != self.directory:
            directory = _literal_path(str(directory), None)
        git_dir = env.get("GIT_DIR", None if "*" in env else self.git_dir)
        words = _strip_shell_grammar(words)
        if aborted and "push" in segment:
            self.unresolved()
        elif not words:
            if self.git_dir is None:
                self.shell_git_dir = env.get("GIT_DIR", self.shell_git_dir)
            else:
                self.git_dir = git_dir
        elif words[0] in ("export", "declare", "typeset", "unset"):
            for word in words[1:]:
                name, assigned, value = word.partition("=")
                if name == "GIT_DIR":
                    removed = words[0] == "unset" or "-n" in words
                    self.git_dir = None if removed else value if assigned else self.git_dir or self.shell_git_dir
        elif normalize_executable_name(words[0]) == "git":
            self._git(words[1:], directory, git_dir)
        return directory, git_dir

    def _git(self, words, directory, git_dir):
        configs = []
        while words and words[0].startswith("-"):
            name, attached, value = words.pop(0).partition("=")
            if name in self.GIT_VALUE_OPTIONS and not attached:
                value = words.pop(0) if words else ""
            if name == "-C" and value:
                directory = _literal_path(value, directory)
            elif name == "--git-dir":
                git_dir = value
            elif name == "-c":
                configs.append(value)
        if words and words[0] == "push":
            self.pushes.append({"directory": directory, "gitDir": git_dir, "configs": configs, "args": words[1:]})

    def git_directory(self, directory, git_dir=None):
        """The Git directory of a push by lstat only, or None when a file must be read or the shell must run."""
        if directory is None:
            return None
        if git_dir:
            entry = _literal_path(git_dir, directory)
        else:
            info = self.seen.get(str(directory), (None, None))[0]
            if info:
                return info["gitDir"]
            entry = next((p / ".git" for p in (directory, *directory.parents) if os.path.lexists(p / ".git")), None)
        if entry is None or entry.is_dir():
            return entry and entry.resolve()
        return next((i["gitDir"] for i, _ in self.seen.values() if i and i["worktreeRoot"] / ".git" == entry), None)

    def gated(self, cwd):
        """[(push or None, its Git directory, the Git directory with the marker)] of the pushes that a marker covers.

        None stands for a push whose target is not known, in a command that starts in a gated worktree."""
        found = []
        for push in self.pushes:
            target = self.git_directory(push["directory"], push["gitDir"])
            known = target or self.git_directory(Path(cwd).expanduser().resolve())
            if known is None:
                continue
            hosts = [ctx["stateFile"].parent for info, ctx in self.seen.values() if ctx and info["gitDir"] == known]
            marked = next((d for d in (known, *hosts) if os.path.lexists(d / "t3-visual-gate.json")), None)
            if marked:
                found.append((push if target else None, known, marked))
        return found


def expand_commands(command, base_cwd, depth=0, trace=None, start_dirs=False, *, dialect=None):
    """Expand shell command into [(candidate_cwds_tuple, raw_segment, unwrapped_tokens, env_overrides, heredoc_body)] recursively.

    `trace` collects the publication targets and never changes the result. With `start_dirs`, the directories are those
    of the suite keys, before `make -C`."""
    if depth > 6 or not command or not command.strip():
        if trace and depth > 6 and "push" in (command or ""):
            trace.unresolved()
        return []
    eff_dialect = invocation_error.resolve_command_dialect(command, dialect=dialect)
    results = []

    def nested(text, cwds, inner):
        for i, cand_cwd in enumerate(cwds):
            results.extend(expand_commands(text, cand_cwd, depth + 1, None if i else inner, True, dialect=eff_dialect))

    cur_cwd = Path(base_cwd).resolve()
    old_cwd = cur_cwd
    dir_stack = []
    possible_cwds = [cur_cwd]
    prev_was_cd = False

    stripped_cmd, hd_bodies = _strip_heredocs_with_bodies(command)
    has_comments = _names_xcodebuild(stripped_cmd)
    hd_idx = 0

    for seg, is_sub, sep_before, sep_after, _ in split_shell_segments_with_ops(
        stripped_cmd, _heredocs_stripped=True, dialect=eff_dialect
    ):
        if is_sub:
            nested(seg, possible_cwds, trace and trace.enter())
            prev_was_cd = False
            continue

        seg_hd_cnt = _count_top_level_heredocs(seg)
        seg_hd_body = ""
        if seg_hd_cnt > 0 and hd_idx < len(hd_bodies):
            seg_hd_body = "\n".join(hd_bodies[hd_idx : hd_idx + seg_hd_cnt])
            hd_idx += seg_hd_cnt

        for sub in _extract_command_substitutions(seg, has_comments, dialect=eff_dialect):
            nested(sub, possible_cwds, trace and trace.enter())

        tokens = _strip_shell_grammar(_read_shell(seg, dialect=eff_dialect)[1])
        if not tokens or has_comments and tokens[0].startswith("#"):
            prev_was_cd = False
            continue
        if trace and tokens[0] in ("cd", "pushd", "popd"):
            trace.change_directory(tokens, sep_after == "&&")

        # Track cd / cd - / pushd / popd conservatively.
        if tokens[0] in ("cd", "pushd"):
            prev_cwd = cur_cwd
            if tokens[0] == "pushd":
                dir_stack.append(prev_cwd)
            if len(tokens) > 1 and tokens[1] == "-":
                cur_cwd, old_cwd = old_cwd, prev_cwd
            else:
                target = next((t for t in tokens[1:] if not t.startswith("-")), None)
                if target is None:
                    old_cwd = prev_cwd
                    cur_cwd = Path.home().resolve()
                else:
                    cand = Path(target).expanduser()
                    old_cwd = prev_cwd
                    cur_cwd = (cand if cand.is_absolute() else (prev_cwd / cand)).resolve()
            possible_cwds = list(dict.fromkeys([cur_cwd, prev_cwd]))
            results.append((tuple(possible_cwds), seg, tokens, {}, ""))
            # Only the shell knows what a nested part prints, so the directory before it stays a candidate.
            prev_was_cd = not any(_NESTED_RE.search(token) for token in tokens)
            continue

        if tokens[0] == "popd":
            prev_cwd = cur_cwd
            if dir_stack:
                old_cwd = prev_cwd
                cur_cwd = dir_stack.pop()
            possible_cwds = list(dict.fromkeys([cur_cwd, prev_cwd]))
            results.append((tuple(possible_cwds), seg, tokens, {}, ""))
            prev_was_cd = True
            continue

        # Narrow to [cur_cwd] on `&&` ONLY directly after a `cd`/`pushd`/`popd` segment (not after `|| true &&`)!
        if sep_before == "&&" and prev_was_cd:
            possible_cwds = [cur_cwd]
        prev_was_cd = False

        here = trace.segment(seg, dialect=eff_dialect) if trace else None

        # Unwrap leading env vars and transparent command wrappers via the shared helper.
        seg_cwds = []
        env_overrides = {}
        unwrapped = []
        for cand_cwd in possible_cwds:
            eff_c, env_ov, u_toks = _peel_env_and_wrappers(tokens, cand_cwd)
            seg_cwds.append(eff_c)
            env_overrides = env_ov
            unwrapped = _strip_shell_grammar(u_toks)
        if not unwrapped:
            continue

        executed = _executable_words(unwrapped)
        first_base = normalize_executable_name(executed[0])

        # Recursively expand sh/bash/zsh -c "..." (or stdin heredoc) and eval "..."
        if first_base in SHELL_BINARIES:
            c_idx = None
            for k in range(1, len(executed)):
                arg = executed[k]
                if arg == "--":
                    break
                if arg.startswith("-") and not arg.startswith("--") and "c" in arg[1:]:
                    c_idx = k
                    break
            if c_idx is not None and c_idx + 1 < len(executed):
                inner = executed[c_idx + 1]
                nested(inner, seg_cwds, trace and trace.enter(here))
                if "t3-workflow-state.json" in seg:
                    results.append((tuple(dict.fromkeys(seg_cwds)), seg, unwrapped, env_overrides, ""))
                continue
            if seg_hd_body:
                nested(seg_hd_body, seg_cwds, trace and trace.enter(here))
                if "t3-workflow-state.json" in seg:
                    results.append((tuple(dict.fromkeys(seg_cwds)), seg, unwrapped, env_overrides, ""))
                continue
        if first_base == "eval" and len(executed) > 1:
            inner = " ".join(executed[1:])
            nested(inner, seg_cwds, trace and trace.enter(here))
            continue

        results.append((tuple(dict.fromkeys(seg_cwds)), seg, unwrapped, env_overrides, seg_hd_body))
    if start_dirs:
        return results
    return [(tuple(dict.fromkeys(_working_directory(start, tokens) for start in starts)), seg, tokens, *rest)
            for starts, seg, tokens, *rest in results]


def _is_wildcard_filter(val):
    s = val.strip()
    if not s or "*" in s or "?" in s or bool(WILDCARD_FILTER_RE.match(s)) or s in ("all", "ALL"):
        return True
    return False


def _flags_before_double_dash(args):
    out = []
    for tok in args:
        if tok == "--":
            break
        out.append(tok)
    return out


def _has_any_flag(args, flag_set):
    for tok in _flags_before_double_dash(args):
        if tok in flag_set:
            return True
    return False


def _classify_xcodebuild(tokens, policy):
    if _has_any_flag(tokens[1:], {"-help", "--help", "-h", "-version", "--version", "-list", "-showdestinations", "-showBuildSettings", "-showsdks"}):
        return "non-test", "xcodebuild", 0, ""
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
    return _xcodebuild_test_scope(only_targets, policy)


def _xcodebuild_test_scope(only_targets, policy):
    """The classification of an xcodebuild test by the values of its -only-testing options."""
    if not only_targets:
        return (
            "repo-wide",
            "xcodebuild",
            0,
            "Add -only-testing:<TestTarget>/<TestClass> (up to "
            f"{policy['maxFocusedTargets']} targets) for focused runs.",
        )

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
    if _has_any_flag(tokens[2:], {"--help", "-h", "--version", "--list-tests"}):
        return "non-test", "swift-test", 0, ""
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
    if _has_any_flag(args, {"--help", "-h", "--version", "-V", "--collect-only", "--co", "--fixtures", "--markers"}):
        return "non-test", "pytest", 0, ""
    has_k = False
    file_targets = []
    dir_targets = []
    skip_next = False
    value_flags = {
        "-k", "-m", "-c", "-o", "--rootdir", "--confcutdir", "--junitxml", "--maxfail",
        "-n", "--ignore", "--ignore-glob", "--deselect", "--basetemp", "--log-level", "--tb", "--durations",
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
    if _has_any_flag(args, {"--help", "-h"}):
        return "non-test", "unittest", 0, ""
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
    info_flags_by_runner = {
        "jest": {"--help", "-h", "--version", "-v", "--listTests", "--showConfig"},
        "vitest": {"--help", "-h", "--version", "-v"},
        "mocha": {"--help", "-h", "--version", "-V"},
        "playwright": {"--help", "-h", "--version", "--list"},
        "bun-test": {"--help", "-h"},
        "deno-test": {"--help", "-h"},
    }
    info_flags = info_flags_by_runner.get(
        name, {"--help", "-h", "--version", "-v", "-V", "--listTests", "--list-tests", "--list", "--showConfig"}
    )
    if _has_any_flag(args, info_flags):
        return "non-test", name, 0, ""
    filter_flags = {"-t", "--testNamePattern", "--filter", "-g", "--grep"}
    val_flags = {
        "-c", "--config", "--project", "--reporter", "--reporters", "--pool",
        "--maxWorkers", "-w", "--bail", "-b", "--testTimeout", "--timeout",
        "--workers", "--threads", "--outputFile", "--coverageDirectory",
        "--shard", "--testPathIgnorePatterns", "--testRunner", "--env",
        "--mode", "--root", "--dir", "--browser", "--retries",
    }
    if name == "vitest":
        first_pos = None
        pre_dd = _flags_before_double_dash(args)
        k = 0
        while k < len(pre_dd):
            tok = pre_dd[k]
            if tok in val_flags or tok in filter_flags:
                k += 2
                continue
            if tok.startswith("-"):
                k += 1
                continue
            first_pos = tok
            break
        if first_pos == "list":
            return "non-test", name, 0, ""
    has_filter = False
    has_select_projects = False
    concrete_files = []
    broad_paths = []
    skip_next = False
    i = 0
    while i < len(args):
        tok = args[i]
        if skip_next:
            skip_next = False
            i += 1
            continue
        if tok == "--selectProjects":
            has_select_projects = True
            # Consume all non-flag project names following --selectProjects!
            i += 1
            while i < len(args) and not args[i].startswith("-") and args[i] != "--":
                i += 1
            continue
        if tok.startswith("--selectProjects="):
            has_select_projects = True
            i += 1
            continue
        if tok in filter_flags and i + 1 < len(args):
            if not _is_wildcard_filter(args[i + 1]):
                has_filter = True
            skip_next = True
            i += 1
            continue
        if any(tok.startswith(f + "=") for f in filter_flags):
            val = tok.split("=", 1)[1]
            if not _is_wildcard_filter(val):
                has_filter = True
            i += 1
            continue
        if tok in val_flags:
            skip_next = True
            i += 1
            continue
        if tok == "--" or tok.startswith("-") or tok in ("run", "watch", "test"):
            i += 1
            continue
        # Distinguish concrete test files from directories or globs!
        if "*" in tok or "?" in tok or tok.endswith("/") or not CONCRETE_JS_FILE_RE.search(tok):
            broad_paths.append(tok)
        else:
            concrete_files.append(tok)
        i += 1

    if has_filter:
        if len(concrete_files) > policy["maxFocusedTargets"]:
            return "task-full", name, len(concrete_files), f"Reduce target files for focused {name} runs."
        return "focused", name, max(1, len(concrete_files)), ""
    if concrete_files and not broad_paths:
        if len(concrete_files) <= policy["maxFocusedTargets"]:
            return "focused", name, len(concrete_files), ""
        return "task-full", name, len(concrete_files), f"Too many test files ({len(concrete_files)} > {policy['maxFocusedTargets']})."
    if broad_paths:
        if any(p in (".", "./", "src", "src/", "test", "test/", "tests", "tests/") or "*" in p or "?" in p for p in broad_paths):
            return "repo-wide", name, 0, f"Broad directory/glob selector in {name}; specify concrete test file(s) or -t/-g <pattern>."
        return "task-full", name, len(broad_paths), f"Directory selector in {name} counts as task-full; specify concrete test file(s)."
    if has_select_projects:
        return "task-full", name, 1, f"--selectProjects in {name} runs whole project(s); specify concrete test file(s) or -t <pattern>."
    return "repo-wide", name, 0, f"Pass a specific test file or -t/-g <pattern> for focused {name} runs."


def _classify_go_test(args, policy):
    pre = _flags_before_double_dash(args)
    if any(t in ("-h", "-help", "--help", "-c") for t in pre):
        return "non-test", "go-test", 0, ""
    for idx, t in enumerate(pre):
        if t in ("-list", "--list") and idx + 1 < len(pre) and pre[idx + 1] != "":
            return "non-test", "go-test", 0, ""
        if (t.startswith("-list=") or t.startswith("--list=")) and t.split("=", 1)[1] != "":
            return "non-test", "go-test", 0, ""
    has_run = False
    pkgs = []
    skip_next = False
    value_flags = {
        "-count", "-timeout", "-parallel", "-tags", "-bench", "-cpu", "-o", "-list", "--list",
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
        return "focused", "go-test", 1, ""
    if len(pkgs) <= policy["maxFocusedTargets"]:
        return "focused", "go-test", len(pkgs), ""
    return "task-full", "go-test", len(pkgs), f"Too many Go packages ({len(pkgs)} > {policy['maxFocusedTargets']})."


def _classify_cargo_test(args, policy):
    if _has_any_flag(args, {"--help", "-h", "--version", "-V", "--no-run", "--list"}):
        return "non-test", "cargo-test", 0, ""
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
    if _has_any_flag(tokens[1:], {"--help", "-h", "--version", "-v"}):
        return "non-test", name, 0, ""
    if name == "gradle":
        # Collect explicitly excluded tasks (-x <task> / --exclude-task <task>) and requested tasks separately!
        excluded = set()
        tasks = []
        i = 1
        while i < len(tokens):
            t = tokens[i]
            if t in ("-x", "--exclude-task") and i + 1 < len(tokens):
                excluded.add(tokens[i + 1])
                i += 2
                continue
            if t.startswith("--exclude-task="):
                excluded.add(t.split("=", 1)[1])
                i += 1
                continue
            if t == "--tests" and i + 1 < len(tokens):
                i += 2
                continue
            if not t.startswith("-"):
                tasks.append(t)
            i += 1
        # A requested task runs tests unless excluded directly (or via -x test when task is build/check).
        def _task_runs_tests(task):
            if task in excluded:
                return False
            if task in ("build", "check") or task.endswith(":build") or task.endswith(":check"):
                return "test" not in excluded and "check" not in excluded
            return task == "test" or task.endswith(":test") or task.endswith("Test")
        if not any(_task_runs_tests(t) for t in tasks):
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
            return "repo-wide", "gradle", 0, "Add concrete --tests <ClassOrMethod> (or -x test for build-only) for focused Gradle runs."
        if len(filters) <= policy["maxFocusedTargets"]:
            return "focused", "gradle", len(filters), ""
        return "task-full", "gradle", len(filters), f"Too many --tests filters ({len(filters)} > {policy['maxFocusedTargets']})."

    # Maven: distinguish unit-only goals (test, package, surefire:test) vs dual unit+IT goals (verify, integration-test, install, deploy)!
    unit_goals = {"test", "surefire:test", "package"}
    it_goals = {"verify", "integration-test", "failsafe:integration-test", "install", "deploy"}
    goals = [t for t in tokens[1:] if not t.startswith("-")]
    runs_unit = any(g in unit_goals or g in it_goals for g in goals)
    runs_it = any(g in it_goals for g in goals)
    if not runs_unit or any(t in ("-DskipTests", "-DskipTests=true", "-Dmaven.test.skip=true") for t in tokens[1:]):
        return "non-test", "maven", 0, ""

    skip_its = any(t in ("-DskipITs", "-DskipITs=true") for t in tokens[1:])
    dtest = [p.strip() for t in tokens[1:] if t.startswith("-Dtest=") for p in t.split("=", 1)[1].split(",") if p.strip()]
    dit = [p.strip() for t in tokens[1:] if t.startswith("-Dit.test=") for p in t.split("=", 1)[1].split(",") if p.strip()]

    if runs_it and not skip_its:
        # Both unit and integration tests run unless filtered or skipped!
        if not dit or any(_is_wildcard_filter(p) for p in dit):
            return "repo-wide", "maven", 0, "Maven verify/install runs all integration tests; pass -Dit.test=<Class> or -DskipITs with -Dtest=<Class>."
        if not dtest or any(_is_wildcard_filter(p) for p in dtest):
            return "repo-wide", "maven", 0, "Maven verify/install runs all unit tests unless -Dtest=<Class> is also specified."
        total = len(dtest) + len(dit)
        return ("focused", "maven", total, "") if total <= policy["maxFocusedTargets"] else ("task-full", "maven", total, "Too many Maven test filters.")

    if not dtest or any(_is_wildcard_filter(p) for p in dtest):
        return "repo-wide", "maven", 0, "Add concrete -Dtest=<Class#method> (or -DskipTests for build-only) for focused Maven runs."
    if len(dtest) <= policy["maxFocusedTargets"]:
        return "focused", "maven", len(dtest), ""
    return "task-full", "maven", len(dtest), f"Too many -Dtest targets ({len(dtest)} > {policy['maxFocusedTargets']})."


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


def _is_managed_cli(tokens):
    cmd0 = executable_basename(tokens[0])
    if cmd0 == HOOK_MARKER:
        return True
    if not invocation_error.is_python_executable(tokens[0]):
        return False
    kind, target, _ = invocation_error.parse_python_invocation(tokens[1:])
    return bool(kind == "script" and target and executable_basename(target) == HOOK_MARKER)


# The plain spelling of a managed call, which certainly starts nothing but the wrapper. The shells can run a command in
# most of their expansions, so only these are plain: a variable without an operator or a subscript, and in the arguments a
# brace. Up to the script, all words are literal, because an expansion there can make another word the command. Only an
# assignment may have a variable in double quotes, and the path of the script may start with one. Redirections and a
# comment stand behind the script. A heredoc needs a quoted delimiter, because the shell expands its text otherwise, and
# `>&` a digit, because bash 3.2 expands a word there twice. No word follows `&>file`, because it is a command of its own
# in a POSIX shell. No two alternatives in a repeated group may match the same text, because otherwise the time grows
# exponentially.
_PLAIN_VARIABLE = r"""(?:\$\w+(?!\w)|\$\{\w+\})(?![\[\\:])"""
_PLAIN_HEAD_RE = re.compile(r"""BLANK*
    (?:(?:(?:LITERAL|'(?:LITERAL|[ ])*'|(?<!\w=)"(?:LITERAL|[ ])*"|(?<=\w=)"(?:LITERAL|[ ]|VARIABLE)*")+|[{!])BLANK+)*?
    (?:"(?:VARIABLE)?(?:LITERAL|[ ])*SCRIPT"|'(?:LITERAL|[ ])*SCRIPT'|(?:VARIABLE|"VARIABLE")?LITERAL*SCRIPT)(?=\s|$)"""
    .replace("BLANK", r"(?:[ \t]|(?<!\S)\\\n)").replace("LITERAL", "[\\w@%+.,:=/~-]").replace("VARIABLE", _PLAIN_VARIABLE)
    .replace("SCRIPT", re.escape(HOOK_MARKER)), re.VERBOSE)
_PLAIN_ARGUMENTS_RE = re.compile(r"""(?:[ \t]|\\.|\\(?=\Z)|[^\s(){}"'`\\$<>|&;#]\#*|\{[\w.,/-]*\}|VARIABLE|'[^']*'
    |"(?:[^"`\\$]|\\.|\$(?=[\s"])|VARIABLE)*"
    |<<-?[ \t]*(?:'\w+'|"\w+"|\\\w+)(?=\s|$)|[<>]&[\d-](?=\s|$)|<(?:<<|>)?(?![<>&(])|>>?\|?(?![<>&|(]))*
    (?:&>>?\|?[ \t]*(?:[^\s(){}"'`\\$<>|&;#]|VARIABLE)+(?:[ \t]+\d>&\d)?[ \t]*)?
    (?:(?<=[^\\][ \t])\#[^\n]*)?""".replace("VARIABLE", _PLAIN_VARIABLE), re.DOTALL | re.VERBOSE)
# An executable that is no assignment, unlike `X+=/t3-test-gate.py`, and no variable that can hold a command.
_PLAIN_EXECUTABLE_RE = re.compile(r"[\w@%+.:~/-]+")
# The options of Python that read no code and take no value.
_PLAIN_PYTHON_OPTION_RE = re.compile(r"-[BEIOPSqsu]+")
_MANAGED_CLASS = ("non-test", "t3-test-gate", 0, "")


def _is_plain_managed_call(raw_segment):
    """Whether a segment is a call of Yoyo's own wrapper and certainly starts nothing else.

    A pattern that matches the wrapped command would block the managed run that the gate itself demands. `run` decides
    about that command, so no pattern reads such a call. In another spelling, the segment can hide a command that
    `expand_commands` does not return, so it is decided like any other command."""
    text = raw_segment.strip()
    head = _PLAIN_HEAD_RE.match(text)
    if not head or not _PLAIN_ARGUMENTS_RE.fullmatch(text, head.end()):
        return False
    words = _executable_words(_strip_shell_grammar(_safe_split_tokens(head[0].replace("\\\n", " "))))
    return bool(_PLAIN_EXECUTABLE_RE.fullmatch(words[0]) and _is_managed_cli(words)
                and all(map(_PLAIN_PYTHON_OPTION_RE.fullmatch, words[1:-1])))


def classify_segment(raw_segment, tokens, policy, more_texts=()):
    """Classify one unwrapped command segment into (tier, framework, target_count, hint).

    A policy pattern matches the segment, the joined tokens or one of `more_texts`. The detectors read only the tokens."""
    if not tokens:
        return "non-test", "none", 0, ""
    # With more texts, this one is cut already, and the caller has asked about the text as written.
    if not more_texts and _is_plain_managed_call(raw_segment):
        return _MANAGED_CLASS
    texts = (raw_segment, " ".join(tokens), *more_texts)

    def matches(pattern):
        return any(re.search(pattern, text) for text in texts)

    # 1. Explicit policy overrides first.
    for pat in policy["allowCommands"]:
        if matches(pat):
            return "non-test", "policy-allow", 0, ""
    for pat in policy["repoWidePatterns"]:
        if matches(pat):
            return "repo-wide", "policy-repo-wide", 0, "Matched repoWidePatterns in test policy; use focused test arguments."
    for pat in policy["taskFullPatterns"]:
        if matches(pat):
            return "task-full", "policy-task-full", 0, "Matched taskFullPatterns in test policy; allowed only in final-gate."
    for pat in policy["focusedPatterns"]:
        if matches(pat):
            return "focused", "policy-focused", 1, ""

    # 2. Project-configured custom runners.
    for runner in policy["customRunners"]:
        if matches(runner["commandPattern"]):
            rname = f"custom:{runner['name']}"
            # The suite identity keeps the options of xcrun, so the first token can be a flag.
            args = tokens if tokens[0].startswith("-") else tokens[1:]
            if runner.get("repoWideFlags") and _count_flag_targets(args, runner["repoWideFlags"]) > 0:
                return "repo-wide", rname, 0, f"Custom runner {runner['name']} invoked with repo-wide flag."
            if runner.get("taskFullFlags") and _count_flag_targets(args, runner["taskFullFlags"]) > 0:
                return "task-full", rname, 0, f"Custom runner {runner['name']} invoked in task-full mode."
            focus_flags = runner.get("focusFlags") or []
            if focus_flags:
                cnt = _count_flag_targets(args, focus_flags)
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
    cmd0 = normalize_executable_name(tokens[0])

    # Never classify Yoyo's own test-gate wrapper invocation as a raw test (exact script position only).
    if _is_managed_cli(tokens):
        return "non-test", "t3-test-gate", 0, ""

    if cmd0 == "xcodebuild":
        return _classify_xcodebuild(tokens, policy)

    if cmd0 == "swift":
        return _classify_swift(tokens, policy)

    if cmd0 in ("pytest", "py.test"):
        return _classify_pytest(tokens[1:], policy)

    if invocation_error.is_python_executable(cmd0):
        py_kind, py_target, py_args = invocation_error.parse_python_invocation(tokens[1:])
        if py_kind == "module" and isinstance(py_target, str):
            if py_target in ("pytest", "py.test"):
                return _classify_pytest(py_args, policy)
            if py_target == "unittest":
                return _classify_unittest(py_args, policy)

    if cmd0 in ("uv", "poetry", "pipenv") and "run" in tokens[1:4]:
        run_i = tokens.index("run", 1)
        if run_i + 1 < len(tokens):
            sub_tokens = tokens[run_i + 1 :]
            return classify_segment(" ".join(sub_tokens), sub_tokens, policy)

    if cmd0 in ("npx", "bunx") and len(tokens) > 1:
        sub_tokens = invocation_error.peel_npx_flags(tokens[1:])
        if sub_tokens and normalize_executable_name(sub_tokens[0]) in ("vitest", "jest", "playwright", "mocha"):
            return classify_segment(" ".join(sub_tokens), sub_tokens, policy)

    if cmd0 in ("vitest", "jest", "mocha"):
        return _classify_js_runner(cmd0, tokens[1:], policy)

    if cmd0 == "playwright":
        if len(tokens) > 1 and tokens[1] == "test":
            return _classify_js_runner("playwright", tokens[2:], policy)
        return "non-test", "playwright", 0, ""

    if cmd0 in ("npm", "pnpm", "yarn"):
        # Parse leading workspace/recursive flags before subcommand!
        is_recursive = False
        has_scoped_filter = False
        k = 1
        pm_val_flags = {"--filter", "-F", "-C", "--dir", "--prefix", "--workspace", "-w", "--cwd"}
        while k < len(tokens):
            t = tokens[k]
            if t in ("--help", "-h", "--version", "-v"):
                return "non-test", cmd0, 0, ""
            if t in ("-r", "--recursive", "--workspaces", "-ws"):
                is_recursive = True
                k += 1
                continue
            if t in pm_val_flags and k + 1 < len(tokens):
                if t in ("--filter", "-F", "--workspace", "-w"):
                    val = tokens[k + 1]
                    if "*" in val or "..." in val:
                        is_recursive = True
                    else:
                        has_scoped_filter = True
                k += 2
                continue
            if any(t.startswith(f + "=") for f in ("--filter", "--workspace")):
                val = t.split("=", 1)[1]
                if "*" in val or "..." in val:
                    is_recursive = True
                else:
                    has_scoped_filter = True
                k += 1
                continue
            if t.startswith("-"):
                k += 1
                continue
            break
        sub = tokens[k:]
        if not sub:
            return "non-test", cmd0, 0, ""
        # Handle `npm exec` / `pnpm exec` / `yarn exec` / `yarn dlx` (strip wrapper options like --yes, -y, -p <pkg>)
        if sub[0] in ("exec", "dlx") and len(sub) > 1:
            j = 1
            while j < len(sub):
                t = sub[j]
                if t == "--":
                    j += 1
                    break
                if t in ("-p", "--package", "-c", "--call") and j + 1 < len(sub):
                    j += 2
                    continue
                if t.startswith("-"):
                    j += 1
                    continue
                break
            rest = sub[j:]
            if rest:
                return classify_segment(" ".join(rest), rest, policy)
        if sub[0] == "run":
            sub = sub[1:]
        if sub:
            script_name = sub[0]
            script_args = sub[1:]
            if cmd0 == "npm":
                # npm consumes flags before `--` rather than forwarding them to the underlying test runner!
                if "--" in script_args:
                    dd_i = script_args.index("--")
                    pre_dd, post_dd = script_args[:dd_i], script_args[dd_i + 1 :]
                else:
                    pre_dd, post_dd = script_args, []
                if _has_any_flag(pre_dd, {"--help", "-h", "--version", "-v"}):
                    return "non-test", f"npm-{script_name}", 0, ""
                script_args = [t for t in pre_dd if not t.startswith("-")] + post_dd
            if script_name in ("test", "t"):
                tier, fw, cnt, hint = _classify_js_runner(f"{cmd0}-test", script_args, policy)
                if tier == "non-test":
                    return tier, fw, cnt, hint
                if is_recursive:
                    if tier == "focused":
                        return "task-full", f"{cmd0}-recursive-test", cnt, f"Recursive {cmd0} test runs across multiple workspace packages."
                    return "repo-wide", f"{cmd0}-recursive-test", 0, f"Recursive {cmd0} test runs all workspace packages; pass a focused file or filter."
                if has_scoped_filter and tier == "repo-wide":
                    return "task-full", f"{cmd0}-scoped-test", 1, f"Package-scoped {cmd0} test runs a whole workspace package."
                return tier, fw, cnt, hint
            if script_name.startswith("test:") or script_name in ("test-all", "test:all", "test:full", "test:e2e", "test:integration", "test:unit"):
                tier, _, cnt, hint = _classify_js_runner(f"{cmd0}-{script_name}", script_args, policy)
                if tier == "non-test":
                    return tier, f"{cmd0}-{script_name}", cnt, hint
                if is_recursive:
                    if tier == "focused":
                        return "task-full", f"{cmd0}-{script_name}", cnt, f"Recursive '{script_name}' runs across multiple workspace packages."
                    return "repo-wide", f"{cmd0}-{script_name}", 0, f"Recursive '{script_name}' runs across workspace."
                if tier == "repo-wide" and script_name not in ("test:all", "test:full", "test-all"):
                    return "task-full", f"{cmd0}-{script_name}", 0, f"Package script '{script_name}' invoked without focus filter."
                return tier, f"{cmd0}-{script_name}", cnt, hint
        return "non-test", cmd0, 0, ""

    if cmd0 in ("bun", "deno") and len(tokens) > 1 and tokens[1] == "test":
        return _classify_js_runner(f"{cmd0}-test", tokens[2:], policy)

    if cmd0 == "node" and "--test" in tokens[1:]:
        if _has_any_flag(tokens[1:], {"--help", "-h", "--version", "-v"}):
            return "non-test", "node-test", 0, ""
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
        broad = [r for r in rest if "*" in r or "?" in r or r.endswith("/") or not CONCRETE_JS_FILE_RE.search(r)]
        if broad:
            if any("*" in p or "?" in p or p in (".", "./", "src", "src/", "test", "test/", "tests", "tests/") for p in broad):
                return "repo-wide", "node-test", 0, "Broad glob/directory selector in node --test; pass concrete test file(s) or --test-name-pattern."
            return "task-full", "node-test", len(broad), "Directory selector in node --test counts as task-full; pass concrete test file(s)."
        if len(rest) <= policy["maxFocusedTargets"]:
            return "focused", "node-test", len(rest), ""
        return "task-full", "node-test", len(rest), f"Too many node --test files ({len(rest)} > {policy['maxFocusedTargets']})."

    if cmd0 == "go" and len(tokens) > 1 and tokens[1] == "test":
        return _classify_go_test(tokens[2:], policy)

    if cmd0 == "cargo" and len(tokens) > 1:
        k = 1
        cargo_val_flags = {"-C", "--config", "--color", "-Z", "--explain"}
        while k < len(tokens):
            tok = tokens[k]
            if tok.startswith("+"):
                k += 1
                continue
            if tok in cargo_val_flags and k + 1 < len(tokens):
                k += 2
                continue
            if tok.startswith("-"):
                k += 1
                continue
            break
        if k < len(tokens):
            if tokens[k] == "test":
                return _classify_cargo_test(tokens[k + 1 :], policy)
            if tokens[k] == "nextest" and k + 1 < len(tokens) and tokens[k + 1] == "run":
                return _classify_cargo_test(tokens[k + 2 :], policy)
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


# `tier` is the admission tier. `evidence_kind` tells what a pass of the command proves.
Decision = namedtuple("Decision", "tier framework target_count hint heavy_reason evidence_kind")


def _command_text(raw_segment, *, dialect=None):
    """The text of the command that a segment runs, without what only the shell reads, and whether that was a redirection."""
    eff_dialect = invocation_error.resolve_command_dialect(raw_segment, dialect=dialect)
    text, _, is_redirected = _read_shell(raw_segment, dialect=eff_dialect)
    return _OUTER_GRAMMAR_RE.sub("", text), is_redirected


def decide_segment(raw_segment, tokens, policy, *, dialect=None):
    """The one decision about a command for hook, check, run, unlock, failure capture and correction."""
    eff_dialect = invocation_error.resolve_command_dialect(raw_segment, dialect=dialect)
    (text, is_redirected), words = _command_text(raw_segment, dialect=eff_dialect), _executable_words(tokens)
    if tokens and _is_plain_managed_call(raw_segment):
        return Decision(*_MANAGED_CLASS, None, VERIFICATION)
    # A pattern can also be written for the words that shlex makes of a nested part or a line continuation.
    split = invocation_error.peel_command_wrappers(
        _strip_shell_grammar(_safe_split_tokens(raw_segment, dialect=eff_dialect))
    )[2]
    written = (raw_segment, " ".join(split))
    tier, framework, count, hint = classify_segment(text, tokens, policy, written)
    decided = Decision(tier, framework, count, hint, None, VERIFICATION)
    # `run` decides about its inner command itself, so a pattern must not match that text here.
    if not tokens or _is_managed_cli(words):
        return decided
    # Only these commands can be heavy. The others end here, without the module.
    if not (_runs_xcodebuild(words) or policy.get("heavyBuildPatterns") or policy.get("releaseBuildPatterns")):
        return decided
    from policy import heavy_build
    heavy = heavy_build.recognize(text, words, policy)
    if heavy.reason is None:
        return decided
    joined = " ".join(tokens)
    tier, framework, count, hint = classify_segment(text, words, policy, (*written, joined))
    # The flags of a custom runner can stand in front of the executable. A detector is no reason for the higher tier,
    # because it takes the value of an option for an action.
    if (decided.framework.startswith("custom:") and framework != "policy-allow"
            and TIER_RANK[decided.tier] > TIER_RANK[tier]):
        tier, framework, count, hint = decided[:4]
    # A tier pattern is no proof of a test, and neither is a file name that only contains the word.
    plain = dict(policy, allowCommands=[], repoWidePatterns=[], taskFullPatterns=[], focusedPatterns=[])
    # The name of a log is no proof either, and a managed run of the same command would not see it.
    detected, detector, _, _ = classify_segment(text, words, plain, (joined,) if is_redirected else (*written, joined))
    is_test = detected != "non-test" and detector != "test-script"
    if heavy.xcode:
        # The detector above also takes the value of an option for an action.
        is_test = heavy.xcode.is_test or is_test and detector.startswith("custom:")
        if not framework.startswith(("policy-", "custom:")):
            tier, framework, count, hint = (_xcodebuild_test_scope(heavy.xcode.only_testing, policy)
                                            if heavy.xcode.is_test else ("non-test", "xcodebuild", 0, ""))
    # A trusted allowCommands entry keeps its result for every role.
    if framework != "policy-allow" and TIER_RANK[tier] < TIER_RANK["task-full"]:
        tier = "task-full"
    return Decision(tier, framework, count, hint, heavy.reason,
                    VERIFICATION if is_test else BUILD)


def read_command(command, cwd, ctx, option=None):
    """What a command text runs, as (suite key, tier, evidence kind). It does not ask how the command can be started.

    The key is the one of a managed run of the same command. A text without one clear command gives its raw hash and
    no tier, or an error that names `option` when the caller needs one command."""
    found = []
    for starts, segment, tokens, env, _ in expand_commands(command, cwd, start_dirs=True):
        if tokens[0] in ("cd", "pushd", "popd"):
            continue
        decision = decide_segment(segment, tokens, ctx["policy"])
        found.append((suite_identity_hash(starts[0], ctx["info"]["worktreeRoot"], tokens, env), decision.tier, decision.evidence_kind))
    full = [row for row in found if TIER_RANK[row[1]] >= TIER_RANK["task-full"]]
    if len(full or found) == 1:
        return (full or found)[0]
    require(option is None, f"AMBIGUOUS_COMMAND: {option} must name one command, and this text has {len(full or found)} "
                            "that count. Pass only the test or build that you mean, without the others")
    is_build = full and all(row[2] == BUILD for row in full)
    return command_hash(command), None, BUILD if is_build else VERIFICATION


def _managed_arguments(raw_segment, suite_key, root, cwd, start):
    """What `run` needs to start exactly this suite from `cwd`, or a placeholder if no such line is certain."""
    eff_dialect = invocation_error.resolve_command_dialect(raw_segment)
    text, _ = _command_text(raw_segment, dialect=eff_dialect)
    # What the shell still expands would be quoted below. In double quotes, that is only `$` and a backtick.
    unquoted = re.sub(r"""\\.|'[^']*'|"((?:\\.|[^"\\])*)\"""", lambda found: re.sub(r"\\.|[^$`]", "", found[1] or ""), text)
    words = _strip_shell_grammar(_read_shell(raw_segment, dialect=eff_dialect)[1])
    for directory in () if re.search(r"""[$`*?\[~{(#'"]""", unquoted) else (cwd, start):
        try:
            spec = parse_final_gate_invocation(None, words, directory)
        except ValueError:
            break
        if suite_identity_hash(spec["cwd"], root, spec["argv"], spec["env_overrides"]) == suite_key:
            option = "" if directory == cwd else f"--cwd {shlex.quote(str(directory))} "
            return f"{option}-- {shlex.join(words)}"
    return "-- <the same command>"


def _heavy_hint(arguments, tier):
    wide = " --allow-repo-wide" if tier == "repo-wide" else ""
    script = f'python3 -B "{ROOT / "scripts" / HOOK_MARKER}"'
    return (f"after convergence: {script} unlock-final --purpose <purpose>{wide} --reason '...', then "
            f"{script} run {arguments}. For one build before that: "
            f"{script} grant-override{wide} --reason '...', then the same run. "
            "A build that is always free needs an allowCommands entry in the trusted test policy.")


def classify_command(command, cwd, policy, *, dialect=None):
    """Classify a full shell command string across all segments and nested subshells."""
    eff_dialect = invocation_error.resolve_command_dialect(command, dialect=dialect)
    expanded = expand_commands(command, cwd, dialect=eff_dialect)
    best = ("non-test", "none", 0, "", "", Path(cwd), [])
    for seg_cwds, raw_seg, tokens, _, _ in expanded:
        tier, fw, cnt, hint = classify_segment(raw_seg, tokens, policy)
        if TIER_RANK[tier] > TIER_RANK[best[0]]:
            best = (tier, fw, cnt, hint, raw_seg, seg_cwds[0], tokens)
    return {
        "tier": best[0],
        "framework": best[1],
        "targetCount": best[2],
        "hint": best[3],
        "matchedSegment": best[4],
        "effectiveCwd": str(best[5]),
        "unwrappedTokens": best[6],
        "segments": expanded,
    }


# ------------------------------------------------ Cross-Worktree Discovery ----

_ALLOWED_WORKFLOW_STATE_PATHS = ("t3-workflow-state.json", "worktrees/*/t3-workflow-state.json")


def _git_info(path):
    try:
        top = Path(git(path, "rev-parse", "--show-toplevel")).resolve(strict=True)
        dot_git = top / ".git"
        if is_windows() and is_symlink_or_reparse_point(dot_git):
            return None
        if dot_git.is_file():
            lines = dot_git.read_text(encoding="utf-8").splitlines()
            if not lines or not lines[0].startswith("gitdir:"):
                return None
            raw_gitdir = lines[0][len("gitdir:"):].strip()
            if not raw_gitdir:
                return None
            raw_path = Path(raw_gitdir)
        else:
            raw_path = Path(git(top, "rev-parse", "--git-dir"))
        gdir_unres = raw_path if raw_path.is_absolute() else Path(os.path.normpath(os.path.join(str(top), str(raw_path))))
        gdir = gdir_unres.resolve(strict=True)
        if not is_windows() and is_symlink_or_reparse_point(dot_git) and dot_git.is_dir():
            gdir_unres = gdir
        cdir = common(top)
        head = git(top, "rev-parse", "--verify", "HEAD")
        branch = git(top, "branch", "--show-current")
        return {
            "worktreeRoot": top,
            "gitDir": gdir,
            "gitDirRaw": gdir_unres,
            "gitCommonDir": cdir,
            "head": head,
            "branch": branch,
        }
    except (ValueError, OSError):
        return None


def _reanchor_state_path(common_dir, raw_path):
    """Map an un-resolved state file or gitDir path onto `common_dir` without resolving relative reparse components."""
    p = Path(raw_path)
    try:
        p.relative_to(common_dir)
        return p
    except ValueError:
        pass
    # Handle OS symlinked prefixes above common_dir (e.g. macOS /var -> /private/var) without resolving tail components.
    if p.name == "t3-workflow-state.json":
        parent = p.parent
        if is_symlink_or_reparse_point(parent):
            return p
        try:
            if parent.resolve(strict=False) == common_dir:
                return common_dir / "t3-workflow-state.json"
            if (not is_symlink_or_reparse_point(common_dir / "worktrees")
                    and not is_symlink_or_reparse_point(parent.parent)
                    and parent.parent.resolve(strict=False) == (common_dir / "worktrees")):
                return common_dir / "worktrees" / parent.name / "t3-workflow-state.json"
        except OSError:
            pass
    return p


def _read_workflow_state_file(path, *, anchor=None, allowed_relative_paths=None):
    p = Path(path)
    if anchor is not None:
        p = _reanchor_state_path(Path(anchor), p)
    try:
        raw = read_checked_bytes(
            p,
            anchor=anchor,
            allowed_relative_paths=allowed_relative_paths,
            private_leaf=False,
            allow_missing=True,
        )
    except (ValueError, OSError):
        return None
    if raw is None:
        return None
    try:
        data = decode(raw)
    except (ValueError, OSError):
        return None
    if not isinstance(data, dict) or data.get("schemaVersion") != 1:
        return None
    if "testGate" not in data or not isinstance(data["testGate"], dict):
        data["testGate"] = default_test_gate()
    else:
        data["testGate"].setdefault("activeRun", None)
        data["testGate"].setdefault("revision", 0)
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
    if is_symlink_or_reparse_point(marker_dir) or not marker_dir.is_dir():
        return None
    now_ep = time.time()
    wt_created = _worktree_created_epoch(info["gitDir"])
    for entry in sorted(marker_dir.iterdir()):
        if entry.suffix != ".json" or is_symlink_or_reparse_point(entry) or not entry.is_file():
            continue
        try:
            raw = read_checked_bytes(entry, anchor=common_dir, private_leaf=is_windows(), allow_missing=True)
            if raw is None:
                continue
            marker = decode(raw)
        except (ValueError, OSError):
            continue
        issued_ep = marker.get("issuedEpoch")
        if not isinstance(issued_ep, (int, float)):
            dt = parse_utc(marker.get("issuedAt", ""))
            issued_ep = dt.timestamp() if dt else 0.0
        raw_state_file = marker.get("parentStateFile", "")
        state_path = Path(raw_state_file) if isinstance(raw_state_file, str) and raw_state_file.strip() else None
        state = (
            _read_workflow_state_file(state_path, anchor=common_dir, allowed_relative_paths=_ALLOWED_WORKFLOW_STATE_PATHS)
            if state_path is not None
            else None
        )
        if now_ep - issued_ep > DELEGATE_MARKER_TTL_SECONDS or not state or state.get("stage") in ("completed", "cleaned-up"):
            try:
                entry.unlink(missing_ok=True)
            except OSError:
                pass
            continue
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
    policy, sources = load_policy(info["worktreeRoot"], pid, governed=True, base_sha=base_sha)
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


def discover_context(cwd, seen=None):
    """Discover governing Yoyo workflow state for cwd.

    Precedence:
    1. Active registered delegate / replaySlot in any active workflow under git-common-dir -> child-delegate.
    2. Direct <git-dir>/t3-workflow-state.json (active stage, matching worktreeRoot & taskBranch) -> host.
    3. Pre-registration linked-worktree window (exact contractSha / unpopulated delegate slot / fresh marker) -> child-delegate.
    Completed and cleaned-up workflows release the worktree cleanly. `seen` receives the Git info, also without a context.
    """
    start = Path(cwd).expanduser()
    if not start.exists():
        return None
    info = _git_info(start)
    if not info:
        return None
    if seen is not None:
        seen.append(info)

    cdir = info["gitCommonDir"]
    candidates = []
    root_state = cdir / "t3-workflow-state.json"
    if not is_symlink_or_reparse_point(root_state) and root_state.is_file():
        candidates.append(root_state)
    wt_dir = cdir / "worktrees"
    if not is_symlink_or_reparse_point(wt_dir) and wt_dir.is_dir():
        for child in sorted(wt_dir.iterdir()):
            if is_symlink_or_reparse_point(child):
                continue
            sf = child / "t3-workflow-state.json"
            if not is_symlink_or_reparse_point(sf) and sf.is_file():
                candidates.append(sf)

    cur_wt = str(info["worktreeRoot"])
    is_linked = info["gitDir"] != info["gitCommonDir"]

    # Pass 1: registered active child delegates ALWAYS take precedence over any stale local state file!
    for sf in candidates:
        st = _read_workflow_state_file(sf, anchor=cdir, allowed_relative_paths=_ALLOWED_WORKFLOW_STATE_PATHS)
        if not st or st.get("stage") in ("completed", "cleaned-up"):
            continue
        ow = st.get("ownership") or {}
        for d in ow.get("allDelegates") or []:
            if d.get("terminalState") == "active" and d.get("canonicalWorktreePath") == cur_wt:
                return _build_ctx("child-delegate", info, sf, st, matched_by="registered-delegate")
        for r in ow.get("replaySlots") or []:
            if r.get("disposition") == "active" and r.get("canonicalWorktreePath") == cur_wt:
                return _build_ctx("child-delegate", info, sf, st, matched_by="replay-slot")

    # Pass 2: direct host worktree state file (completed & cleaned-up release the worktree cleanly).
    raw_gdir = info.get("gitDirRaw", info["gitDir"])
    direct_file = raw_gdir / "t3-workflow-state.json"
    direct_state = _read_workflow_state_file(
        direct_file, anchor=cdir, allowed_relative_paths=_ALLOWED_WORKFLOW_STATE_PATHS
    )
    if direct_state is not None:
        if direct_state.get("stage") in ("completed", "cleaned-up"):
            return None
        wt_match = Path(direct_state.get("worktreeRoot", "")).resolve() == info["worktreeRoot"]
        br_match = (not info["branch"]) or (direct_state.get("taskBranch") == info["branch"])
        if wt_match and br_match:
            return _build_ctx("host", info, info["gitDir"] / "t3-workflow-state.json", direct_state)

    # Pass 3: pre-registration linked-worktree window only.
    if is_linked:
        for sf in candidates:
            st = _read_workflow_state_file(sf, anchor=cdir, allowed_relative_paths=_ALLOWED_WORKFLOW_STATE_PATHS)
            if not st or st.get("stage") != "stage2-implementing":
                continue
            csha = (st.get("mergeState") or {}).get("contractSha", "")
            base_sha = (st.get("taskMeta") or {}).get("expectedBaseSha", "")
            if not (csha and csha != base_sha):
                continue
            # Match ONLY while an active worktree delegate has been registered without a canonicalWorktreePath yet
            # (never hijack unrelated worktrees that happen to sit at contractSha).
            has_unregistered_delegate = any(
                d.get("terminalState") == "active" and d.get("hasWorktree") and not d.get("canonicalWorktreePath")
                for d in ((st.get("ownership") or {}).get("allDelegates") or [])
            )
            if has_unregistered_delegate and _is_ancestor(info["worktreeRoot"], csha, info["head"]):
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
    cdir = ctx["info"]["gitCommonDir"]
    marker_dir = ensure_private_dir(cdir / "t3-test-gate-delegates", create=True, anchor=cdir)
    wt_root = cdir / "worktrees"
    existing_wts = (
        sorted(p.name for p in wt_root.iterdir() if not is_symlink_or_reparse_point(p) and p.is_dir())
        if (not is_symlink_or_reparse_point(wt_root) and wt_root.is_dir())
        else []
    )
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
    atomic_write_bytes(path, encode(payload).encode("utf-8"), mode=0o600, private=True, anchor=cdir)
    return path


# -------------------------------------------------------- Gate Evaluation ----

def _strip_unquoted_shell_comments(text):
    """Strip shell `#` comments only at word boundaries outside quotes, preserving mid-word `#`."""
    out = []
    i = 0
    n = len(text)
    in_single = False
    in_double = False
    while i < n:
        ch = text[i]
        if ch == "\\" and not in_single and i + 1 < n:
            out.append(ch)
            out.append(text[i + 1])
            i += 2
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            out.append(ch)
            i += 1
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            out.append(ch)
            i += 1
            continue
        if not in_single and not in_double and ch == "#" and (i == 0 or text[i - 1] in (" ", "\t", "\n", ";", "|", "&", "(")):
            nl = text.find("\n", i)
            if nl == -1:
                break
            i = nl
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def _segment_mutates_state_file(raw_seg, tokens, *, heredoc_body="", seg_cwd=None, state_file=None):
    """Return True iff raw_seg/tokens performs an output redirection or mutating operation targeting t3-workflow-state.json."""
    # `_read_shell` removes redirections, and here they are what counts, also those in a nested part.
    try:
        lexer = shlex.shlex(_strip_unquoted_shell_comments(raw_seg), posix=True, punctuation_chars="><|&")
        lexer.whitespace_split = True
        lexer.commenters = ""
        raw_toks = list(lexer)
    except ValueError:
        raw_toks = _safe_split_tokens(raw_seg)
    redir_ops = {">", ">>", ">|", "&>", "&>>", ">&", ">>&", "<>"}
    attached_redir_re = re.compile(r"^(?:[0-9]*>>?\|?|[0-9]*>&|&>>?|>>&|<>)(.+)$")
    for idx, tok in enumerate(raw_toks):
        if tok in redir_ops and idx + 1 < len(raw_toks):
            if "t3-workflow-state.json" in raw_toks[idx + 1]:
                return True
        else:
            m = attached_redir_re.match(tok)
            if m and "t3-workflow-state.json" in m.group(1):
                return True

    cmd0 = normalize_executable_name(tokens[0]) if tokens else ""
    args = tokens[1:]
    if cmd0 in ("rm", "unlink", "truncate", "tee", "chmod", "chown", "mv"):
        return any("t3-workflow-state.json" in t for t in args)
    if cmd0 in ("cp", "ln", "install"):
        target_dir = None
        pos = []
        i = 0
        while i < len(args):
            t = args[i]
            if t == "--":
                pos.extend(args[i + 1 :])
                break
            if t in ("-t", "--target-directory") and i + 1 < len(args):
                target_dir = args[i + 1]
                i += 2
                continue
            if t.startswith("--target-directory="):
                target_dir = t.split("=", 1)[1]
                i += 1
                continue
            if t.startswith("-t") and len(t) > 2:
                target_dir = t[2:]
                i += 1
                continue
            if t.startswith("-"):
                i += 1
                continue
            pos.append(t)
            i += 1
        dest = target_dir if target_dir is not None else (pos[-1] if pos else "")
        sources = pos if target_dir is not None else pos[:-1]
        if "t3-workflow-state.json" in dest:
            return True
        if dest and any(executable_basename(s) == "t3-workflow-state.json" for s in sources):
            base_dir = Path(seg_cwd) if seg_cwd is not None else Path.cwd()
            cand = Path(dest).expanduser()
            resolved_dest = (cand if cand.is_absolute() else (base_dir / cand)).resolve()
            if state_file is not None:
                sf_resolved = Path(state_file).resolve()
                if resolved_dest == sf_resolved or resolved_dest == sf_resolved.parent:
                    return True
                if "$" in dest or "`" in dest:
                    return True
                return False
            if target_dir is not None or dest.endswith("/") or resolved_dest.is_dir():
                return True
        return False
    if cmd0 == "dd":
        return any(t.startswith("of=") and "t3-workflow-state.json" in t for t in args)
    if cmd0 == "sed":
        return any(t == "-i" or t.startswith("-i") or t == "--in-place" or t.startswith("--in-place=") for t in args)
    code_text = raw_seg if not heredoc_body else (raw_seg + "\n" + heredoc_body)
    if cmd0 == "perl":
        if any(t == "-i" or (t.startswith("-") and not t.startswith("--") and "i" in t[1:]) for t in args):
            return True
        perl_code = "\n".join(args) + ("\n" + heredoc_body if heredoc_body else "")
        if "t3-workflow-state.json" in perl_code and re.search(
            r"\b(?:unlink|rename|truncate|sysopen|chmod|chown|link|symlink|spew|spew_utf8|spew_raw|write_file|append_file)\b"
            r"|\bopen\b[^;\n]*(?:'[^';\n]*(?:>|\+<)[^';\n]*'|\"[^\";\n]*(?:>|\+<)[^\";\n]*\"|q[qx]?\s*[^\w\s][^;\n]*(?:>|\+<))",
            perl_code,
        ):
            return True
        return False
    if cmd0 in ("python", "python3", "node", "ruby") or re.match(r"^python3\.\d+$", cmd0):
        if "t3-workflow-state.json" not in code_text:
            return False
        write_code_re = re.compile(
            r"\b(?:write_text|write_bytes|json\.dump|os\.replace|os\.rename|os\.remove|os\.unlink|"
            r"os\.truncate|os\.open|os\.chmod|os\.chown|shutil\.|"
            r"writeFile|writeFileSync|appendFile|appendFileSync|truncateSync|unlinkSync|rmSync|renameSync|openSync|"
            r"fs\.(?:promises\.)?(?:open|writeFile|appendFile|truncate|unlink|rm|rename)|"
            r"File\.write|File\.delete|File\.unlink|File\.truncate|FileUtils\.|"
            r"O_WRONLY|O_RDWR|O_TRUNC|O_CREAT|O_APPEND)\b"
            r"|\.(?:unlink|truncate)\s*\("
            r"|open\s*\([^,)]+,\s*(?:0[xXoObB][0-9a-fA-F]+|[1-9][0-9]*)\b"
            r"|open\s*\([^)]*['\"][rbtU]*[wax+][rwaxbtU+]*['\"]"
            r"|\b(?:File|IO)\.open\b[^;\n]*['\"][rbtU]*[wax+][rwaxbtU+]*['\"]"
            r"|mode\s*=\s*['\"][rbtU]*[wax+][rwaxbtU+]*['\"]"
        )
        return bool(write_code_re.search(code_text))
    if cmd0 in SHELL_BINARIES and heredoc_body and "t3-workflow-state.json" in heredoc_body:
        for line in heredoc_body.splitlines():
            line_s = line.strip()
            if line_s and "t3-workflow-state.json" in line_s:
                ltoks = _strip_shell_grammar(
                    _read_shell(line_s, dialect=invocation_error.resolve_command_dialect(line_s))[1]
                )
                if _segment_mutates_state_file(line_s, ltoks):
                    return True
    return False


def _detect_segment_tampering(raw_seg, tokens, ctx, *, heredoc_body="", seg_cwd=None):
    """Detect direct state-file writes or child-worktree state-mutation commands on one segment."""
    if "t3-workflow-state.json" in raw_seg or (heredoc_body and "t3-workflow-state.json" in heredoc_body):
        is_official = any(
            executable_basename(t) in ("t3-workflow-state.sh", "t3-test-gate.py", "panel.py", "t3-quality.py")
            for t in tokens
        )
        if not is_official and _segment_mutates_state_file(
            raw_seg, tokens, heredoc_body=heredoc_body, seg_cwd=seg_cwd, state_file=ctx.get("stateFile")
        ):
            return (
                "STATE_TAMPERING_FORBIDDEN",
                "Direct modification of t3-workflow-state.json is forbidden; use t3-workflow-state.sh or t3-test-gate.py.",
            )

    if ctx["role"] == "child-delegate":
        if any(executable_basename(t) == "t3-test-gate.py" for t in tokens):
            forbidden_ops = {
                "unlock-final", "grant-override", "record-full-failure",
                "record-failure-cause", "abort-run",
            }
            if any(op in forbidden_ops for op in tokens):
                return (
                    "CHILD_WORKTREE_CANNOT_UNLOCK",
                    "Child delegate worktrees are permanently locked to focused-only and cannot mutate host testGate state.",
                )
        if any(executable_basename(t) == "t3-workflow-state.sh" for t in tokens) and "update-test-gate" in tokens:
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


def _already_verified(tg, head_sha, tier, suite_key=None, *, target_command_suite_key=None, target_command_tier=None,
                      evidence_kind=VERIFICATION):
    """Per-(HEAD, canonical suiteKey) dedup with I-26 unified failure-obligation bypass.
    Delegates directly to resolve_unsatisfied_obligations so unrelated repo-wide passes never block
    re-running a suite that satisfies an unsatisfied failure obligation on current HEAD. An obligation that a pass of
    this kind cannot settle is no reason to repeat it.
    """
    from policy import build_evidence
    from policy.invocation_error import needs_repo_wide_unlock, suite_satisfies_unsatisfied_obligation

    if suite_key and suite_satisfies_unsatisfied_obligation(tg, head_sha, suite_key, evidence_kind):
        return None
    if not suite_key and tier == "repo-wide" and needs_repo_wide_unlock(
        tg, head_sha, evidence_kind, target_suite_key=target_command_suite_key, target_tier=target_command_tier
    ):
        return None

    # Only the same build repeats a build. No other pass stands for it, and it stands for no test.
    if evidence_kind == BUILD:
        return build_evidence.passed_build(tg, head_sha, suite_key or target_command_suite_key)

    for rec in reversed(tg.get("verifiedFullRuns") or []):
        if rec.get("headSha") != head_sha:
            continue
        if suite_key and rec.get("commandHash") == suite_key:
            return rec
        if tier == "repo-wide" and rec.get("tier") == "repo-wide":
            return rec
    return None


def _evaluate_segment_in_ctx(cwd, start, raw_seg, tokens, ctx, env_overrides=None, heredoc_body=""):
    """Decide about one segment of a text that starts in `cwd`. The segment itself starts in `start`."""
    seg_cwd = _working_directory(start, tokens)
    tamper = _detect_segment_tampering(raw_seg, tokens, ctx, heredoc_body=heredoc_body, seg_cwd=seg_cwd)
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

    decision = decide_segment(raw_seg, tokens, ctx["policy"])
    tier, fw, cnt, hint = decision[:4]
    heavy = decision.heavy_reason
    skey = suite_identity_hash(start, ctx["info"]["worktreeRoot"], tokens, env_overrides=env_overrides)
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
        "heavyReason": heavy,
        "evidenceKind": decision.evidence_kind,
        "matchedSegment": raw_seg,
        "effectiveCwd": str(seg_cwd),
        "suiteKey": skey,
        "unwrappedTokens": list(tokens),
        "context": ctx,
    }

    if tier in ("non-test", "focused"):
        return dict(base_res, allowed=True, code="ALLOWED_" + tier.upper().replace("-", "_"), reason="Allowed.")

    if heavy:
        from policy import heavy_build
    if ctx["role"] == "child-delegate" and heavy:
        return dict(
            base_res,
            allowed=False,
            code="CHILD_DELEGATE_FOCUSED_ONLY",
            reason=(
                f"'{command_summary(raw_seg)}' is a heavy build ({heavy_build.LABELS[heavy]}). A child delegate worktree "
                f"({ctx.get('matchedBy', 'delegate')}) cannot run it. Only the host runs heavy builds, once in final-gate."
            ),
            hint="Report to the host that this build is needed. Use a Debug build or focused tests here.",
        )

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

    prev = _already_verified(tg, head, tier, skey, evidence_kind=decision.evidence_kind)
    if prev is not None and not is_override:
        return dict(
            base_res,
            allowed=False,
            code="ALREADY_VERIFIED_FOR_HEAD",
            reason=(
                f"HEAD {head[:12]} already passed this {prev['tier']} "
                f"{'build' if decision.evidence_kind == BUILD else 'suite'} at {prev['recordedAt']} "
                f"({prev['durationMs']}ms). Reuse existing evidence instead of re-running on unchanged HEAD."
            ),
            hint="Cite the recorded verification evidence for this HEAD, run a different required suite, or commit new changes before re-verifying.",
        )

    if not lease_ok:
        code = "REPO_WIDE_FORBIDDEN_IN_STAGE" if tier == "repo-wide" else "TASK_FULL_FORBIDDEN_IN_STAGE"
        extra = ""
        if tg.get("lease") and tg["lease"].get("headSha") != head:
            extra = f" (previous final-gate lease for {tg['lease']['headSha'][:12]} expired because HEAD moved to {head[:12]})"
        if heavy:
            return dict(
                base_res,
                allowed=False,
                code=code,
                reason=(
                    f"'{command_summary(raw_seg)}' is a heavy build ({heavy_build.LABELS[heavy]}) and is deferred to final-gate. "
                    f"It is blocked in stage '{stage}' (scope={effective_scope}, HEAD={head[:12]}){extra}."
                ),
                hint=_heavy_hint(_managed_arguments(raw_seg, skey, ctx["info"]["worktreeRoot"], cwd, start), tier)
                + (f" {hint}" if hint else ""),
            )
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
                f"{'Repo-wide heavy build' if heavy else 'Unfiltered repo-wide test run'} ({fw}) is blocked even in final-gate "
                f"(HEAD={head[:12]}). Final-gate unlocks task-scoped full tests (Red-team + change-affected suites), "
                "not whole-repository suites, unless explicitly authorized via operator policy or grant-override."
            ),
        )

    return dict(
        base_res,
        allowed=True,
        code="ALLOWED_FINAL_GATE",
        leasePurpose=lease["purpose"],
        reason=f"Allowed by active {lease['purpose']} lease for HEAD {head[:12]}.",
    )


# The keywords of buildoutputs.detect. The hook loads that package only for a command with one of them.
BUILD_KEYWORDS = ("xcodebuild", "-derivedDataPath", "--build-path", "--scratch-path", "--output-dir")


def _build_segments(command, cwd, places, ctx_for):
    """What the build output observer reads of a command text or a list of arguments. It has its own reader, because
    `expand_commands` also finds what only might run."""
    from buildoutputs import shell
    peel = functools.partial(invocation_error.peel_command_wrappers, peel_xcrun_exec_flags=True)
    found = []
    for words, directory, is_certain in shell.read(command, os.path.abspath(cwd), peel):
        # Without a proven directory, it can belong to the task of each place that the gate has found.
        cwds = places if directory is None else [Path(directory).resolve()]
        found.append({"words": words, "directory": directory, "isCertain": is_certain, "cwds": cwds,
                      "contexts": [ctx_for(place) for place in cwds]})
    return found


def _places(expanded, cwd):
    return list(dict.fromkeys([Path(cwd).resolve(), *(_working_directory(start, tokens)
                                                      for starts, _, tokens, *_ in expanded for start in starts)]))


def build_segments(argv, cwd):
    """What the build output observer reads from a process that starts without a shell."""
    return _build_segments(argv, cwd, _places(expand_commands(shlex.join(argv), cwd, start_dirs=True), cwd),
                           functools.cache(discover_context))


def evaluate_command(command, cwd, trace=None):
    """Evaluate EVERY expanded segment against ALL its candidate worktree contexts."""
    expanded = expand_commands(command, cwd, trace=trace, start_dirs=True)
    ctx_cache = {}

    def ctx_for(path_obj):
        key = str(path_obj)
        if key not in ctx_cache:
            found = []
            ctx_cache[key] = discover_context(path_obj, found)
            if trace and found:
                trace.seen[str(path_obj.expanduser().resolve())] = (found[0], ctx_cache[key])
        return ctx_cache[key]

    # Only for the build output observer. Callers remove this key from what they print.
    builds = {}
    if any(word in command for word in BUILD_KEYWORDS):
        try:
            builds["buildSegments"] = _build_segments(command, cwd, _places(expanded, cwd), ctx_for)
        except Exception:   # What only the observer reads never changes the decision.
            pass

    best_allowed = None
    governed_worktrees = []
    full_invocation_count = 0
    any_governed = False
    for starts, raw_seg, tokens, env_overrides, heredoc_body in expanded:
        seg_had_full = False
        for start in starts:
            ctx = ctx_for(_working_directory(start, tokens))
            if ctx is None:
                continue
            any_governed = True
            wt_str = str(ctx["info"]["worktreeRoot"])
            if wt_str not in governed_worktrees:
                governed_worktrees.append(wt_str)
            res = _evaluate_segment_in_ctx(Path(cwd).resolve(), start, raw_seg, tokens, ctx, env_overrides=env_overrides,
                                           heredoc_body=heredoc_body)
            if not res["allowed"]:
                res["governedWorktrees"] = governed_worktrees
                res["fullSuiteCount"] = full_invocation_count
                return res
            if res["tier"] in ("task-full", "repo-wide"):
                seg_had_full = True
            if best_allowed is None or TIER_RANK.get(res["tier"], -1) > TIER_RANK.get(best_allowed["tier"], -1):
                best_allowed = res
        if seg_had_full:
            full_invocation_count += 1

    if best_allowed is not None:
        best_allowed["governedWorktrees"] = governed_worktrees
        best_allowed["fullSuiteCount"] = full_invocation_count
        return {**best_allowed, **builds}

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
                "effectiveCwd": str(Path(cwd).resolve()),
                "suiteKey": command_hash(command),
                "governedWorktrees": [str(init_ctx["info"]["worktreeRoot"])],
                "context": init_ctx,
                **builds,
            }

    return {
        "allowed": True,
        "governed": False,
        "code": "UNGOVERNED",
        "tier": "non-test",
        "reason": "No active Yoyo workflow state governs this workspace.",
        "governedWorktrees": [],
        **builds,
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

class ConflictError(ValueError):
    pass


class RunGoneError(ValueError):
    """The activeRun is no longer the run that the caller has started."""


class Unchanged:
    """The result of a transition that has nothing to store."""

    def __init__(self, value):
        self.value = value


LOCK_IS_BUSY = "the state lock is busy"


def _run_limited(args, *, cwd, env, seconds):
    """Run a command and end its whole group at the limit, so that no part of it writes later."""
    return run_limited_command(args, cwd=cwd, env=env, seconds=seconds)


def _save_test_gate_cas(worktree_root, tg, expected_revision, seconds=None):
    """Write `tg` if its revision is still the expected one. `seconds` limits the wait for the lock and the write."""
    script = ROOT / "scripts/t3-workflow-state.sh"
    args = [
        "bash", str(script), "update-test-gate",
        "--expected-revision", str(int(expected_revision)),
        "--json", encode(tg),
    ]
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    if seconds is None:
        proc = subprocess.run(
            args, cwd=worktree_root, capture_output=True, text=True,
            encoding="utf-8", errors="replace", timeout=20, env=env,
        )
    else:
        # The helper needs a moment beside its wait for the lock.
        env["T3_WF_LOCK_WAIT_MS"] = str(max(0, int(seconds * 1000)))
        proc = _run_limited(args, cwd=worktree_root, env=env, seconds=max(0.0, seconds) + 0.3)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "update-test-gate failed").strip()
        if "STATE_CONFLICT" in err:
            raise ConflictError(err)
        raise ValueError(err)
    return proc.stdout.strip()


def _require_host_context(cwd):
    # Always verify process cwd is NOT a child delegate (prevents --cwd <host> privilege escalation).
    proc_ctx = discover_context(os.getcwd())
    if proc_ctx is not None and proc_ctx["role"] == "child-delegate":
        raise ValueError("CHILD_WORKTREE_CANNOT_UNLOCK: child delegate process cannot mutate host testGate state")
    ctx = discover_context(cwd)
    require(ctx is not None, "no active Yoyo workflow state in this worktree")
    require(ctx["role"] == "host", "CHILD_WORKTREE_CANNOT_UNLOCK: operation allowed only in host worktree")
    return ctx


def _mutate_host_test_gate(cwd, mutator, before_save=None):
    """Execute a read-validate-commit transition with monotonic-revision CAS retries under flock.

    `before_save` is called before each write."""
    for _ in range(5):
        ctx = _require_host_context(cwd)
        wt = ctx["info"]["worktreeRoot"]
        tg = json.loads(json.dumps(ctx["state"]["testGate"]))
        tg.setdefault("activeRun", None)
        expected_rev = int(tg.get("revision", 0))
        tg["revision"] = expected_rev
        result = mutator(ctx, tg)
        if isinstance(result, Unchanged):
            return ctx, result.value
        if before_save:
            before_save()
        try:
            _save_test_gate_cas(wt, tg, expected_rev)
            return ctx, result
        except ConflictError:
            continue
    raise ValueError("STATE_CONFLICT: concurrent testGate updates exceeded retry limit")


def _pause_in_progress():
    return ValueError("PAUSE_IN_PROGRESS: a report that pauses this task is being written. Wait a moment and retry")


def _admit(cwd, evaluate, *, system=None, checkpoint=None):
    """Write what `evaluate(ctx, tg)` admits. An older run that is its only obstacle is ended first, outside the CAS.

    `evaluate` names that run with Unchanged(OlderRun). It is then asked once more, with the state after the end."""
    from policy import pause_fence, stale_run
    notify = checkpoint or (lambda name: None)
    is_first = True
    # A resumed task starts nothing before the pause of its last report is finished.
    pause = pause_fence.finish_pause(_require_host_context(cwd)["info"]["worktreeRoot"], system=system,
                                     checkpoint=checkpoint)
    if pause["status"] == "incomplete":
        raise ValueError(f"CANCELLATION_INCOMPLETE: the pause of this task is not finished: {pause['reason']}. "
                         "Retry, or end its run with abort-run --kill")
    if pause["status"] == "held":
        raise _pause_in_progress()

    def _apply(ctx, tg):
        nonlocal is_first
        if tg.get("pause"):
            raise _pause_in_progress()
        result = evaluate(ctx, tg)
        if is_first:
            is_first = False
            notify("evaluated")
        return result

    ctx, result = _mutate_host_test_gate(cwd, _apply, lambda: notify("issue-try"))
    if isinstance(result, stale_run.OlderRun):
        stale_run.end_older_run(ctx["info"]["worktreeRoot"], result.run, system=system, checkpoint=checkpoint)
        _, result = _mutate_host_test_gate(cwd, _apply, lambda: notify("issue-try"))
        if isinstance(result, stale_run.OlderRun):
            raise stale_run.run_in_progress(result.run, "it started during this operation, so retry")
    return result


def _require_clean_tree(worktree_root):
    porc = git(worktree_root, "status", "--porcelain=v1", "--untracked-files=all", "--ignore-submodules=none")
    rest = [line for line in porc.splitlines() if line.strip() and not re.match(r"^\?\? \.cr-loop-handoff-round-[0-9]+\.md$", line)]
    require(not rest, "working tree must be clean for final-gate operation")


def _has_head_code_defect(tg, head):
    """Return the first diagnosed code-defect on `head` (never maskable by a later env diagnosis)."""
    for f in (tg.get("failureHistory") or []):
        if f.get("headSha") == head and f.get("causeCategory") in CODE_DEFECT_CAUSES:
            return f
    return None


def _verify_cr_final_gate(ctx, *, cr_base=None, allow_superseded_run=False):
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
        raise ValueError("CR_CONVERGENCE_REQUIRED: stage3-final requires initialized and converged t3-cr-loop state")
    require(cr_script.is_file(), "t3-cr-state.sh missing for stage3-final verification")
    base = cr_base or ctx["state"]["taskMeta"].get("baseRef") or ctx["state"]["taskMeta"].get("targetBranch")
    require(bool(base), "stage3-final unlock requires --base or taskMeta.baseRef when CR state is active")
    proc = subprocess.run(
        ["bash", str(cr_script), "verify-final-gate", "--base", base, "--head", ctx["info"]["head"],
         *(["--allow-superseded-run"] if allow_superseded_run else [])],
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


def unlock_final(cwd, *, purpose, reason, allow_repo_wide=False, max_runs=4, ttl_seconds=0, cr_base=None, target_command=None,
                 system=None, checkpoint=None):
    from policy import stale_run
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
        # The CR gate refuses every recorded run, so its unlock also clears an older one that has no process left.
        older = stale_run.older_run(tg.get("activeRun"), head, keeps_dead=purpose != "stage3-final", system=system)
        _require_clean_tree(wt)

        defect = _has_head_code_defect(tg, head)
        if defect is not None:
            raise ValueError(
                f"CODE_DEFECT_REQUIRES_NEW_HEAD: failure on HEAD {head[:12]} was diagnosed as "
                f"'{defect['causeCategory']}'; commit a fix on a new HEAD before re-unlocking final-gate"
            )

        if allow_repo_wide:
            require(
                bool(ctx["policy"].get("allowRepoWideInFinalGate")),
                "REPO_WIDE_UNAUTHORIZED: --allow-repo-wide requires trusted policy allowRepoWideInFinalGate=true (or explicit grant-override)",
            )
            tgt_skey = None
            tgt_tier = None
            tgt_kind = VERIFICATION
            if isinstance(target_command, str) and target_command.strip():
                tgt_skey, tgt_tier, tgt_kind = read_command(target_command, cwd, ctx, "--target-command")
            prev_rw = _already_verified(
                tg, head, "repo-wide", target_command_suite_key=tgt_skey, target_command_tier=tgt_tier,
                evidence_kind=tgt_kind,
            )
            if prev_rw is not None:
                raise ValueError(
                    f"ALREADY_VERIFIED_FOR_HEAD: HEAD {head[:12]} already passed repo-wide at {prev_rw['recordedAt']}"
                    + ("" if tgt_skey else ". For a different build, name it with --target-command '<command>'")
                )

        active_delegates = [d for d in (ow.get("allDelegates") or []) if d.get("terminalState") == "active"]
        if purpose == "stage3-final":
            require(stage == "stage3-cr-pr",
                    f"stage3-final unlock requires stage3-cr-pr (got {stage})")
            _verify_cr_final_gate(ctx, cr_base=cr_base, allow_superseded_run=older is not None)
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
            require(not active_delegates, f"cannot unlock direct-final while {len(active_delegates)} active delegate(s) remain")
            require(ms.get("activeMergeIntent") is None, "cannot unlock direct-final while activeMergeIntent is open")
        elif purpose == "standard-final":
            require(meta.get("workflowTier") == "single-track" and stage in ("stage2-implementing", "stage2-calibrated"),
                    "standard-final requires workflowTier=single-track in stage2-implementing or stage2-calibrated")
            require(bool(meta.get("implementationAuthorized")), "implementationAuthorized must be true for standard-final")
            require(not active_delegates, f"cannot unlock standard-final while {len(active_delegates)} active delegate(s) remain")
            require(ms.get("activeMergeIntent") is None, "cannot unlock standard-final while activeMergeIntent is open")
        if older:
            return Unchanged(older)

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
            "issuedRevision": tg["revision"] + 1,
        }
        return {"unlocked": True, "head": head, "scope": "final-gate", "lease": tg["lease"]}

    return _admit(cwd, _apply, system=system, checkpoint=checkpoint)


def grant_override(cwd, *, reason, allow_repo_wide=False, allow_planning_baseline=False, runs=1, ttl_seconds=1800,
                   system=None, checkpoint=None):
    require(isinstance(reason, str) and reason.strip(), "non-empty --reason is required for override")
    require(type(runs) is int and 1 <= runs <= 5, "override runs must be 1..5")
    from policy import stale_run

    def _apply(ctx, tg):
        head = ctx["info"]["head"]
        stage = ctx["state"]["stage"]
        meta = ctx["state"]["taskMeta"]
        require(stage not in ("completed", "cleaned-up"), f"cannot grant override while stage is '{stage}'")
        if stage == "stage1-planning":
            require(allow_planning_baseline,
                    "OVERRIDE_STAGE_DENIED: grant-override in stage1-planning requires explicit --allow-planning-baseline")
        else:
            require(not allow_planning_baseline,
                    "OVERRIDE_STAGE_DENIED: --allow-planning-baseline is limited to stage1-planning")
            require(bool(meta.get("implementationAuthorized")),
                    "OVERRIDE_UNAUTHORIZED: implementationAuthorized must be true before granting override")
        require(tg["pendingFailureDiagnosis"] is None,
                "PENDING_FAILURE_DIAGNOSIS_REQUIRED: record root cause via record-failure-cause first")
        defect = _has_head_code_defect(tg, head)
        if defect is not None:
            raise ValueError(
                f"CODE_DEFECT_REQUIRES_NEW_HEAD: failure on HEAD {head[:12]} was diagnosed as "
                f"'{defect['causeCategory']}'; commit a fix on a new HEAD before granting override"
            )
        older = stale_run.older_run(tg.get("activeRun"), head, refuses_same_state=False, system=system)
        if older:
            return Unchanged(older)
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
            "issuedRevision": tg["revision"] + 1,
        }
        tg["overrides"].append({
            "headSha": head,
            "allowRepoWide": bool(allow_repo_wide),
            "reason": reason.strip(),
            "grantedAt": issued.strftime("%Y-%m-%dT%H:%M:%SZ"),
        })
        return {"overrideGranted": True, "head": head, "lease": tg["lease"]}

    return _admit(cwd, _apply, system=system, checkpoint=checkpoint)


def claim_active_run(cwd, *, command, tier, suite_key, pid=None, pgid=0, expected_stage=None,
                     evidence_kind=VERIFICATION, system=None, checkpoint=None, watch=None):
    """Internal atomic activeRun claim under flock. A live run of this HEAD refuses, one of another HEAD is ended first."""
    from policy import process_identity, stale_run
    require(tier in TIERS, "invalid run tier")
    owner_pid = int(pid) if pid is not None else os.getpid()
    require(owner_pid > 0, "valid pid required")
    owner_pgid = max(0, int(pgid or 0))
    system = system or process_identity.SYSTEM
    # A group of another parent gets no identity, so no process ever signals it.
    identities = {"runnerStart": system.start_identity(owner_pid),
                  "groupStart": process_identity.child_group_identity(owner_pgid, system=system) if owner_pgid else None}

    def _apply(ctx, tg):
        wt = ctx["info"]["worktreeRoot"]
        head = ctx["info"]["head"]
        require(expected_stage is None or ctx["state"]["stage"] == expected_stage,
                "stage changed before run claim, re-evaluate the command")
        _require_clean_tree(wt)
        tree_hash = git(wt, "rev-parse", "--verify", f"{head}^{{tree}}")
        lease_ok, lease = _lease_valid(tg, head)
        require(lease_ok, "no active valid final-gate lease for current HEAD")
        require(tg["pendingFailureDiagnosis"] is None, "PENDING_FAILURE_DIAGNOSIS_REQUIRED")

        older = stale_run.older_run(tg.get("activeRun"), head, system=system)

        cmd_h = command_hash(command)
        is_override = lease.get("purpose") == "override"
        if tier in ("task-full", "repo-wide") and not is_override:
            prev = _already_verified(tg, head, tier, suite_key, evidence_kind=evidence_kind)
            if prev is not None:
                raise ValueError(
                    f"ALREADY_VERIFIED_FOR_HEAD: HEAD {head[:12]} already passed this {prev['tier']} suite at {prev['recordedAt']}"
                )
        if older:
            return Unchanged(older)

        run_id = str(uuid4())
        tg["activeRun"] = {
            "runId": run_id,
            "pid": owner_pid,
            "pgid": owner_pgid,
            "headSha": head,
            "treeHash": tree_hash,
            "tier": tier,
            "suiteKey": suite_key,
            "commandHash": cmd_h,
            "commandSummary": command_summary(command),
            "startedAt": now_utc(),
            **{key: value for key, value in identities.items() if value},
        }
        if "issuedRevision" in lease:
            tg["activeRun"]["issuedRevision"] = lease["issuedRevision"]
        if watch:
            tg["activeRun"]["watch"] = watch
        return {"claimed": True, "runId": run_id, "pid": owner_pid, "pgid": owner_pgid, "headSha": head, "treeHash": tree_hash, "suiteKey": suite_key}

    return _admit(cwd, _apply, system=system, checkpoint=checkpoint)


def update_active_run_pgid(cwd, *, run_id, pgid, system=None, before_save=None):
    """Attach the process group of the waiting launcher to the activeRun. Without True, the command must not start."""
    from policy import process_identity
    if not isinstance(pgid, int) or pgid <= 0:
        return False
    # Without an identity the run is allowed, and no other process ever signals it.
    identity = process_identity.child_group_identity(pgid, system=system)

    def _apply(ctx, tg):
        ar = tg.get("activeRun")
        if not isinstance(ar, dict) or ar.get("runId") != run_id:
            return Unchanged(False)
        ar["pgid"] = pgid
        if identity:
            ar["groupStart"] = identity
        return True

    try:
        return _mutate_host_test_gate(cwd, _apply, before_save)[1]
    except (ValueError, OSError, subprocess.TimeoutExpired):
        return False


def release_unstarted_run(cwd, *, run_id):
    """Remove the claim of a run whose command never started. The lease and its count stay."""
    def _apply(ctx, tg):
        ar = tg.get("activeRun")
        if (not isinstance(ar, dict) or ar.get("runId") != run_id or ar.get("cancel")
                or (ar.get("watch") or {}).get("termination")):
            return Unchanged(None)
        tg["activeRun"] = None
        return None

    try:
        _mutate_host_test_gate(cwd, _apply)
    except (ValueError, OSError, subprocess.TimeoutExpired):
        # The record has no living process, so the next claim takes its place.
        pass


def _unverified_run(ar, reason):
    pid, pgid = ar.get("pid") or 0, ar.get("pgid") or 0
    if is_windows():
        inspect_hint = windows_unverified_run_guidance(pid, pgid)
    else:
        inspect_hint = f"ps -A -o pid,ppid,pgid,uid,lstart,command | awk '$1=={pid} || $3=={pgid}'"
    return ValueError(
        f"ACTIVE_RUN_UNVERIFIED: activeRun {ar['runId']} (pid={pid}, pgid={pgid}) is not proven to be yours or to have "
        f"ended, so nothing was signalled: {reason}. Inspect it with: {inspect_hint}. "
        "End what is left of it yourself, then repeat abort-run without --kill"
    )


def _process_alive(ar):
    return ValueError(
        f"ACTIVE_RUN_PROCESS_ALIVE: activeRun {ar['runId']} (pid={ar['pid']}, pgid={ar['pgid']}) is still running; "
        "wait for exit or pass --kill")


def abort_active_run(cwd, *, run_id=None, kill_alive=False, seconds=None, system=None, checkpoint=None):
    """Clear a run whose processes are proven gone and revoke the lease. With kill_alive, end an owned run before."""
    from policy import stale_run
    ctx = _require_host_context(cwd)
    gate = stale_run.Gate(ctx["info"]["worktreeRoot"], stale_run.CANCEL_SECONDS if seconds is None else seconds,
                          system, checkpoint)
    try:
        return _abort(gate, run_id, kill_alive)
    except stale_run.Expired as exc:
        raise ValueError(f"CANCELLATION_INCOMPLETE: {exc}. Repeat abort-run --kill") from None


def _abort(gate, run_id, kill_alive):
    from policy import process_identity, stale_run
    tg = gate.read() or {}
    ar, lease = tg.get("activeRun"), tg.get("lease")
    require(isinstance(ar, dict), "no activeRun to abort")
    require(not run_id or ar.get("runId") == run_id, "activeRun runId mismatch")
    result = {"aborted": True, "runId": ar["runId"]}

    def _end(run):
        """End or settle the run, and tell the caller why that was not possible."""
        ended = stale_run.cancel_run(gate.worktree, run["runId"], stale_run.OPERATOR_ABORT, start=tg,
                                     seconds=gate.remaining(), system=gate.system, checkpoint=gate.checkpoint,
                                     allow_signal=bool(kill_alive))
        if ended["status"] == stale_run.ALIVE:
            raise _process_alive(run)
        if ended["status"] == stale_run.RETAINED:
            raise _unverified_run(run, ended["reason"])
        if ended["status"] == stale_run.INCOMPLETE:
            raise stale_run.Expired(ended["reason"])
        if ended["status"] == stale_run.SETTLED:
            result["settledDuringAbort"] = True

    def _is_timed_out(run):
        return stale_run.has_termination_marker(run) and not run.get("cancel")

    if _is_timed_out(ar):
        # Its group needs no proof when it has ended, and its timeout is recorded instead of a cancellation.
        _end(ar)
        gate.write(_finish_abort(ar, lease), "abort-try")
        return result
    seen = gate.observe(ar)
    if seen.status == process_identity.OWNED_LIVE and not kill_alive:
        raise _process_alive(ar)
    if seen.status == process_identity.UNKNOWN and not (kill_alive and seen.is_pending or ar.get("cancel") and seen.group_ended):
        raise _unverified_run(ar, seen.reason)
    if seen.status != process_identity.PROVEN_GONE or ar.get("cancel"):
        _end(ar)

    saw_marker = False

    def _finish(stored):
        nonlocal saw_marker
        current = stored.get("activeRun")
        saw_marker = isinstance(current, dict) and current.get("runId") == ar["runId"] and _is_timed_out(current)
        # A timeout has won since the first look. Nothing is written over it, not even the revision.
        return None if saw_marker else _finish_abort(ar, lease)(stored)

    gate.write(_finish, "abort-try")
    if saw_marker:
        _end(ar)
        gate.write(_finish_abort(ar, lease), "abort-try")
    return result


def _finish_abort(ar, lease):
    """The last write of an abort: clear a run without an intent and revoke the lease that the abort has found."""
    from policy import stale_run

    def _finish(stored):
        current, changed = stored.get("activeRun"), False
        if (isinstance(current, dict) and current.get("runId") == ar["runId"] and not current.get("cancel")
                and not stale_run.has_termination_marker(current)):
            stored["activeRun"] = None
            changed = True
        # A lease from after the start of this abort belongs to another decision and stays.
        if lease and stored.get("lease") and stored["lease"].get("issuedRevision") == lease.get("issuedRevision"):
            stale_run.drop_lease(stored)
            changed = True
        return True if changed else None

    return _finish


# ---- timeouts ----
WATCH_SECONDS, WATCH_URGENT_SECONDS = 15.0, 1.0
WATCH_WRITE_SECONDS = 2.0
TIMEOUT_WRITE_SECONDS = 3.0
TIMED_OUT_HISTORY = 20
TIMEOUT_DETAILS = ("lastLockWaitAt", "lockWaitedSeconds", "lastHolderStalledAt", "holderStalledCount",
                   "lastHolderStalledPid")
# What a storage call of the supervisor can raise. None of it may stop the end of the group or the exit.
STORAGE_PROBLEMS = (ValueError, KeyError, TypeError, OSError, subprocess.SubprocessError)

# How a timeout has ended the group of a run. `termination` and `watch` are the frozen facts, `has_marker` tells whether
# they were stored before the first signal. `is_cancelled` leaves everything to a cancellation that came first.
# `processes` is None without a readable list.
TimeoutEnd = namedtuple("TimeoutEnd", "termination watch group_ended outcome signals processes has_marker is_cancelled")


def record_timeout(tg, run, outcome, output_evidence_digest=None):
    """Close a run with a termination marker in `tg`. The caller has proven that its group has ended.

    `outcome` tells how it ended. Without the collected output, the optional digest is left out."""
    from policy import stale_run
    watch = run["watch"]
    termination = watch["termination"]
    if stale_run.owns_lease(run, tg.get("lease")) or not tg.get("lease"):
        stale_run.drop_lease(tg)
    tg["activeRun"] = None
    shared = {key: termination[key] for key in ("activityAtTrigger", "progressAfterLastLockWait", "elapsedMs", "quietMs",
                                                "lockWaitProtectedMs", "triggeredAt")}
    row = {**{key: run[key] for key in ("runId", "headSha", "treeHash", "commandSummary")}, **shared,
           "timeoutStatus": termination["status"], "groupOutcome": outcome,
           "planningBaseline": termination["planningBaseline"], "endedAt": now_utc(),
           **{key: watch[key] for key in ("lastHolderStalledPid", "holderStalledCount") if key in watch}}
    earlier = [item for item in tg.get("timedOutRuns") or [] if item["runId"] != run["runId"]]
    tg["timedOutRuns"] = [*earlier, row][-TIMED_OUT_HISTORY:]
    if termination["planningBaseline"]:
        return
    pending = {
        "headSha": run["headSha"],
        "tier": run["tier"] if run["tier"] in ("task-full", "repo-wide") else "task-full",
        "actualTier": run["tier"],
        "gateRevision": int(tg.get("revision", 0)) + 1,
        "runId": run["runId"],
        "spawnFailureKind": None,
        "commandHash": run["suiteKey"],
        "commandSummary": run["commandSummary"],
        "exitCode": invocation_error.TIMEOUT_EXIT_CODE,
        "durationMs": termination["elapsedMs"],
        "failedAt": now_utc(),
        "diagnosisRequired": True,
        "evidenceKind": termination["evidenceKind"],
        # The command ran until the limit, so a wrong invocation is never the cause.
        "preExecUsageRejected": False,
        "timeoutStatus": termination["status"],
        "timeout": {**{key: watch[key] for key in (*TIMEOUT_KEYS, "quietSource", "wallSource")}, **shared,
                    "groupOutcome": outcome, **{key: watch[key] for key in TIMEOUT_DETAILS if key in watch}},
    }
    if output_evidence_digest:
        pending["outputEvidenceDigest"] = output_evidence_digest
    tg["pendingFailureDiagnosis"] = pending


def _has_timeout_record(tg, run_id):
    return any(isinstance(row, dict) and row.get("runId") == run_id and row.get("timeoutStatus")
               for row in (*(tg.get("timedOutRuns") or []), tg.get("pendingFailureDiagnosis"),
                           *(tg.get("failureHistory") or [])))


def _store_if_active(gate, run_id, change):
    """Apply `change(tg, run)` to the run. Returns (answer, error) with the answer stored, cancelled, gone, marked (only
    the termination marker is there) or None.

    A write can succeed and its helper still miss the time limit, so the stored state has the last word."""
    from policy import stale_run
    answer = None

    def _apply(tg):
        nonlocal answer
        run = stale_run._active(tg, run_id)
        if stale_run._is_cancelled(tg, run_id) or run and run.get("cancel"):
            answer = "cancelled"
        elif run is None:
            answer = "gone"
        else:
            change(tg, run)
            answer = "stored"
            return True
        return None

    error = None
    try:
        gate.write(_apply, "timeout-try")
    except STORAGE_PROBLEMS as exc:
        answer, error = None, str(exc) or type(exc).__name__
        tg = gate.read()
        run = stale_run._active(tg, run_id)
        if tg is None:
            # Only a readable state, or none at all, shows that the claim has disappeared.
            path = gate.git_dir / "t3-workflow-state.json"
            answer = None if path.exists() and _read_workflow_state_file(path) is None else "gone"
        elif stale_run._is_cancelled(tg, run_id) or run and run.get("cancel"):
            answer = "cancelled"
        elif run is None:
            answer = "gone"
        elif stale_run.has_termination_marker(run):
            answer = "marked"
    return answer, error


def watch_publisher(cwd, run_id, pgid, watch, warn, *, system=None):
    """Publishes the activity of this run while it is the active one and nobody ends it."""
    from policy import stale_run

    def publish(snapshot):
        def change(tg):
            run = stale_run._active(tg, run_id)
            if (run is None or run.get("cancel") or stale_run.has_termination_marker(run)
                    or (run.get("pid"), run.get("pgid")) != (os.getpid(), pgid)):
                return None
            run["watch"] = snapshot
            return True

        try:
            return stale_run.Gate(cwd, WATCH_WRITE_SECONDS, system).write(change, None)
        except STORAGE_PROBLEMS:
            return False

    return WatchPublisher(watch, publish, warn)


class WatchPublisher:
    """Stores the changed activity now and then, beside the supervisor and never for a deadline.

    `publish(snapshot)` returns True, False after a failure, or None when the run takes no more activity."""

    def __init__(self, watch, publish, warn):
        self._watch, self._publish, self._warn = watch, publish, warn
        self._stop = threading.Event()
        self._last, self._at, self._urgent, self._failures = None, watch.clock(), 0, 0
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        """No write begins after this. One in flight loses its CAS against the terminal write, or that one repeats."""
        self._stop.set()

    def _run(self):
        while not self._stop.wait(0.25):
            if not self.step():
                return

    def step(self):
        """One look at the clock. False when nothing more is to be published."""
        now, urgent = self._watch.clock(), self._watch.urgent
        if self._watch.frozen:
            return False
        if now - self._at < (WATCH_URGENT_SECONDS if urgent > self._urgent else WATCH_SECONDS):
            return True
        snapshot, self._at, self._urgent = self._watch.snapshot(), now, urgent
        if snapshot == self._last:
            return True
        stored = self._publish(snapshot)
        if stored:
            self._last, self._failures = snapshot, 0
        elif stored is False:
            self._failures += 1
            if self._failures == 3:
                self._warn("[T3_TEST_GATE_WATCH] The activity of this run cannot be stored at the moment, so status "
                           "shows an older one. The run and its timeouts continue.\n")
        return stored is not None


def end_timed_out_run(launch, watch, *, cwd=None, run_id=None, evidence_kind=VERIFICATION, is_planning=False,
                      system=None, checkpoint=None):
    """End the group of a run that has reached a deadline and return the TimeoutEnd. Without `run_id` nothing is stored.

    The marker is stored before the first signal, so a death of this process leaves a record that others can settle. A
    locked state holds this back for a limited time only, because the command can hold a build lock of the machine."""
    from policy import process_identity, stale_run
    system = system or process_identity.SYSTEM
    notify = checkpoint or (lambda name: None)
    pgid = launch.proc.pid
    notify("timeout")
    run = {"pid": os.getpid(), "pgid": pgid, "startedAt": now_utc()}
    for key, identity in (("runnerStart", system.start_identity(os.getpid())),
                          ("groupStart", process_identity.child_group_identity(pgid, system=system))):
        if identity:
            run[key] = identity
    limit = stale_run.Limit(1.0, system)
    members = limit.observe(run).members
    processes = system.run_group_rows(run, 1.0)
    frozen = watch.freeze()
    termination = {**frozen, "phase": "terminating", "evidenceKind": evidence_kind, "planningBaseline": is_planning,
                   "members": [{"pid": pid, "start": start} for pid, start in members]}
    snapshot = watch.snapshot()
    answer = None
    if run_id:
        def mark(_, stored):
            stored["watch"] = {**snapshot, "termination": termination}
            if "groupStart" in stored:
                run["groupStart"] = stored["groupStart"]

        try:
            answer, _ = _store_if_active(stale_run.Gate(cwd, TIMEOUT_WRITE_SECONDS, system, notify), run_id, mark)
        except STORAGE_PROBLEMS:
            pass  # The settlement tries again after the group has ended, and reports the error.
        if answer in ("stored", "marked"):
            notify("timeout-marked")
    end = TimeoutEnd(termination, snapshot, False, None, [], processes, answer in ("stored", "marked"),
                     answer == "cancelled")
    if end.is_cancelled:
        # The one who cancelled ends the group. If that process has died, its intent is continued here.
        if not launch.has_ended(stale_run.CANCEL_SECONDS / 2):
            stale_run.cancel_run(cwd, run_id, stale_run.OPERATOR_ABORT, system=system)
        if launch.has_ended():
            launch.wait()
        return end
    limit = stale_run.Limit(stale_run.CANCEL_SECONDS, system, notify)
    sent = []
    has_ended = False
    try:
        # A managed group without a proof gets no signal. An unmanaged one is at least the own child of this process.
        seen, members = stale_run.end_group(limit, run, members, sent, own_child=None if run_id else launch.forward)
        has_ended = seen.group_ended
    except stale_run.Expired:
        pass
    if launch.has_ended():
        launch.wait()
        if hasattr(launch, "is_job_empty"):
            has_ended = has_ended or launch.is_job_empty()
        else:
            has_ended = has_ended or system.is_run_absent(run)
    termination = dict(termination, members=[{"pid": pid, "start": start} for pid, start in members])
    notify("timeout-ended")
    return end._replace(termination=termination, group_ended=has_ended, signals=sent,
                        outcome=stale_run.outcome_of(sent) if has_ended else "incomplete")


def settle_timed_out_run(cwd, run_id, end, output_evidence_digest, *, system=None, checkpoint=None):
    """Store the end of a timed out run. Returns {"stateConfirmation", "persistenceError"?} or {"cancelled": True}.

    Raises RunGoneError when the claim has disappeared and nothing shows that the timeout came first."""
    from policy import stale_run

    def change(tg, run):
        if end.group_ended:
            run["watch"] = {**end.watch, "termination": end.termination}
            record_timeout(tg, run, end.outcome, output_evidence_digest)
        else:
            run["watch"] = {**end.watch, "termination": {**end.termination, "phase": "incomplete"}}
            if stale_run.owns_lease(run, tg.get("lease")):
                stale_run.drop_lease(tg)

    if end.is_cancelled:
        return {"cancelled": True}
    stored = None
    try:
        gate = stale_run.Gate(cwd, TIMEOUT_WRITE_SECONDS, system, checkpoint)
        answer, error = _store_if_active(gate, run_id, change)
        stored = gate.read()
    except STORAGE_PROBLEMS as exc:
        answer, error = None, str(exc) or type(exc).__name__
    if answer == "cancelled":
        return {"cancelled": True}
    if answer == "stored" or _has_timeout_record(stored or {}, run_id):
        return {"stateConfirmation": "confirmed"}
    if answer == "gone" and not end.has_marker:
        raise RunGoneError("the claim of this run has disappeared and no timeout of it is recorded")
    return {"stateConfirmation": "unconfirmed", **({"persistenceError": error} if error else {})}


def settle_active_run(
    cwd,
    *,
    run_id,
    command,
    tier,
    suite_key,
    exit_code,
    duration_ms,
    final_check=False,
    spawn_failure_kind=None,
    pre_exec_usage_rejected=None,
    output_evidence_digest=None,
    evidence_kind=VERIFICATION,
    heavy_reason=None,
    before_save=None,
):
    """Atomically settle a claimed final-gate run verifying runId, tier, suiteKey, commandHash, and zero drift.

    Stage 1 uses managed execution for diagnostics only. Final verification failures
    revoke the lease and record pendingFailureDiagnosis even on worktree drift.
    Passing final-gate runs (including focused suites and --final-check commands) persist
    verification evidence in verifiedFullRuns so delivery checks work for small/focused tasks too.
    """
    from policy import build_evidence, stale_run
    require(isinstance(run_id, str) and run_id.strip(), "run_id required")
    require(type(duration_ms) is int and duration_ms >= 0, "duration_ms must be non-negative int")
    require(type(exit_code) is int, "exit_code must be int")

    def _apply(ctx, tg):
        wt = ctx["info"]["worktreeRoot"]
        live_head = ctx["info"]["head"]
        ar = tg.get("activeRun")
        if any(row.get("runId") == run_id for row in tg.get("cancelledRuns") or []):
            return Unchanged({"cancelled": True, "recorded": False})
        if not isinstance(ar, dict) or ar.get("runId") != run_id:
            raise RunGoneError("UNVERIFIED_PASS_REQUIRES_ACTIVE_RUN: no matching claimed activeRun for runId")
        # The intent was committed first, so this result does not count.
        if ar.get("cancel"):
            return Unchanged({"cancelled": True, "recorded": False})
        require(ar.get("tier") == tier, f"activeRun tier mismatch (claimed={ar.get('tier')}, settled={tier})")
        require(ar.get("suiteKey") == suite_key, "activeRun suiteKey mismatch")
        require(ar.get("commandHash") == command_hash(command), "command does not match claimed activeRun")
        expected_head = ar["headSha"]
        expected_tree = ar["treeHash"]

        tg["activeRun"] = None

        live_tree = git(wt, "rev-parse", "--verify", f"{live_head}^{{tree}}")
        porc = git(wt, "status", "--porcelain=v1", "--untracked-files=all", "--ignore-submodules=none")
        dirty = [line for line in porc.splitlines() if line.strip() and not re.match(r"^\?\? \.cr-loop-handoff-round-[0-9]+\.md$", line)]
        drifted = (live_head != expected_head) or (live_tree != expected_tree) or bool(dirty)

        # State transitions cannot cross a live claim and clear leases on leaving planning.
        # This also handles old planning overrides without changing persisted state.
        planning = ctx["state"]["stage"] == "stage1-planning"
        lease = tg.get("lease")
        if not lease:
            tg["scope"] = "focused-only"
        elif stale_run.owns_lease(ar, lease):
            if exit_code != 0 or drifted:
                stale_run.drop_lease(tg)
            elif planning or tier in ("task-full", "repo-wide"):
                if lease["remainingRuns"] > 1:
                    lease["remainingRuns"] -= 1
                else:
                    stale_run.drop_lease(tg)

        if planning:
            return {"planningBaseline": True, "drifted": drifted, "recorded": False}

        next_rev = int(tg.get("revision", 0)) + 1
        if exit_code != 0:
            record_tier = tier if tier in ("task-full", "repo-wide") else "task-full"
            suffix = " [drifted]" if drifted else ""
            pending = {
                "headSha": expected_head,
                "tier": record_tier,
                "actualTier": tier,
                "gateRevision": next_rev,
                "runId": run_id,
                "spawnFailureKind": spawn_failure_kind,
                "commandHash": suite_key,
                "commandSummary": command_summary(command + suffix),
                "exitCode": max(1, exit_code),
                "durationMs": duration_ms,
                "failedAt": now_utc(),
                "diagnosisRequired": True,
                "evidenceKind": evidence_kind,
            }
            if pre_exec_usage_rejected is not None:
                pending["preExecUsageRejected"] = bool(pre_exec_usage_rejected)
            if isinstance(output_evidence_digest, str) and output_evidence_digest:
                pending["outputEvidenceDigest"] = output_evidence_digest
            tg["pendingFailureDiagnosis"] = pending
            return {"drifted": drifted, "failureRecorded": True, "pendingFailureDiagnosis": pending}

        if drifted:
            return {
                "drifted": True,
                "recorded": False,
                "reason": "POST_RUN_DRIFT_INVALIDATES_PASS: HEAD or working tree changed during final-gate execution",
            }

        # Every passing managed final-gate run (including focused suites and non-test build/lint retries)
        # persists verification evidence so post-diagnosis per-suite recovery and --require-verified succeed.
        record_tier = tier if tier in ("task-full", "repo-wide") else "task-full"
        entry = {
            "headSha": expected_head,
            "tier": record_tier,
            "actualTier": tier,
            "gateRevision": next_rev,
            "commandHash": suite_key,
            "commandSummary": command_summary(command),
            "durationMs": duration_ms,
            "recordedAt": now_utc(),
        }
        entry = build_evidence.record_pass(tg, entry, evidence_kind, heavy_reason)
        return {"drifted": False, "recorded": True, "entry": entry, "scope": tg["scope"]}

    _, res = _mutate_host_test_gate(cwd, _apply, before_save)
    return res


def record_full_failure(cwd, *, command, tier, exit_code, duration_ms):
    require(tier in ("task-full", "repo-wide"), "tier must be task-full or repo-wide")
    require(type(exit_code) is int and exit_code >= 1, "exit_code must be >= 1")
    require(type(duration_ms) is int and duration_ms >= 0, "duration_ms must be non-negative int")

    def _apply(ctx, tg):
        require(ctx["state"]["stage"] != "stage1-planning",
                "Record planning baseline failures in the task plan, outside final verification")
        ar = tg.get("activeRun")
        if _active_run_is_alive(ar) or ar and (ar.get("cancel") or (ar.get("watch") or {}).get("termination")):
            raise ValueError(f"RUN_ALREADY_IN_PROGRESS: cannot overwrite live activeRun {ar['runId']}")
        require(
            tg.get("pendingFailureDiagnosis") is None,
            "PENDING_FAILURE_DIAGNOSIS_REQUIRED: resolve existing failure diagnosis before recording another failure",
        )
        head = ctx["info"]["head"]
        skey, _, kind = read_command(command, cwd, ctx)
        pending = {
            "headSha": head,
            "tier": tier,
            "commandHash": skey,
            "commandSummary": command_summary(command),
            "exitCode": exit_code,
            "durationMs": duration_ms,
            "failedAt": now_utc(),
            "diagnosisRequired": True,
            "evidenceKind": kind,
        }
        tg["scope"] = "focused-only"
        tg["lease"] = None
        tg["activeRun"] = None
        tg["pendingFailureDiagnosis"] = pending
        return {"failureRecorded": True, "pendingFailureDiagnosis": pending}

    _, res = _mutate_host_test_gate(cwd, _apply)
    return res


def record_failure_cause(
    cwd,
    *,
    category,
    summary,
    prevention_hint,
    corrected_command=None,
    reclassify_legacy=False,
    evidence_file=None,
    original_command=None,
):
    require(category in FAILURE_CAUSES, f"category must be one of: {', '.join(FAILURE_CAUSES)}")
    require(isinstance(summary, str) and summary.strip(), "non-empty --summary is required")
    require(isinstance(prevention_hint, str) and prevention_hint.strip(), "non-empty --prevention is required")

    def _classify_corrected(ctx, raw_cmd, source_hash, source_tier, tg, head, *, replace_idx=None, candidate_base=None):
        from policy import build_evidence
        from policy.invocation_error import TIER_RANK, resolve_unsatisfied_obligations

        require(
            isinstance(raw_cmd, str) and raw_cmd.strip(),
            "INVOCATION_ERROR_MISSING_CORRECTED_COMMAND: --corrected-command is required for category=invocation-error",
        )
        c_hash, c_tier, c_kind = read_command(raw_cmd, cwd, ctx, "--corrected-command")
        require(c_hash != source_hash, "INVOCATION_CHAIN_CYCLE: --corrected-command resolves to the same suite as the failed command")
        source_kind = build_evidence.failure_kind(candidate_base or {})
        require(
            c_kind == source_kind,
            f"CORRECTION_KIND_MISMATCH: the failed command is recorded as {source_kind} and --corrected-command is "
            f"{c_kind}. A build corrects only a build, and a test only a test. "
            "A failure without a recorded kind counts as verification",
        )
        eff_source_tier = source_tier if source_tier in TIER_RANK else "task-full"
        require(
            TIER_RANK.get(c_tier, 0) >= TIER_RANK.get(eff_source_tier, 2),
            f"INVOCATION_ERROR_TIER_DOWNGRADE: --corrected-command tier '{c_tier}' cannot be lower than failed command tier '{eff_source_tier}'",
        )
        # Dry-run cycle check against current HEAD failureHistory BEFORE mutating persisted state (C10).
        preview_hist = list(tg.get("failureHistory") or [])
        preview_rec = dict(candidate_base or {})
        preview_rec.update(
            headSha=head,
            tier=eff_source_tier if eff_source_tier in ("task-full", "repo-wide") else "task-full",
            actualTier=eff_source_tier,
            commandHash=source_hash,
            causeCategory="invocation-error",
            correctedCommandHash=c_hash,
            correctedTier=c_tier,
            gateRevision=int(tg.get("revision", 0)) + 1,
            diagnosedAt=now_utc(),
        )
        if replace_idx is not None:
            preview_hist[replace_idx] = preview_rec
        else:
            preview_hist.append(preview_rec)
        resolved = resolve_unsatisfied_obligations({"failureHistory": preview_hist, "verifiedFullRuns": []}, head)
        require(
            not resolved.get("cycleError"),
            f"{resolved.get('cycleError')}: --corrected-command introduces an invocation-error chain cycle on current HEAD",
        )
        return c_hash, c_tier

    def _has_modern_capture(rec):
        return (
            isinstance(rec, dict)
            and (
                bool(rec.get("runId"))
                or "preExecUsageRejected" in rec
                or "outputEvidenceDigest" in rec
            )
        )

    def _apply(ctx, tg):
        from policy.invocation_error import verify_legacy_evidence_file

        next_rev = int(tg.get("revision", 0)) + 1
        if reclassify_legacy:
            require(category == "invocation-error", "--reclassify-legacy is only supported for category=invocation-error")
            require(
                isinstance(evidence_file, str) and evidence_file.strip(),
                "LEGACY_EVIDENCE_REQUIRED: --reclassify-legacy requires --evidence-file proving pre-execution argument rejection",
            )
            head = ctx["info"]["head"]
            pending = tg.get("pendingFailureDiagnosis")
            if isinstance(pending, dict):
                require(
                    not _has_modern_capture(pending),
                    "LEGACY_RECLASSIFY_NOT_ELIGIBLE: pending failure already has modern managed capture evidence",
                )
                orig_cmd = pending.get("commandSummary")
                ev_sha = verify_legacy_evidence_file(
                    evidence_file,
                    exit_code=pending["exitCode"],
                    duration_ms=pending["durationMs"],
                    command=orig_cmd,
                )
                src_tier = pending.get("actualTier") or pending.get("tier") or "task-full"
                c_hash, c_tier = _classify_corrected(
                    ctx, corrected_command, pending["commandHash"], src_tier, tg, pending["headSha"],
                    candidate_base=pending,
                )
                record_item = {
                    "headSha": pending["headSha"],
                    "tier": pending["tier"],
                    "commandHash": pending["commandHash"],
                    "exitCode": pending["exitCode"],
                    "durationMs": pending["durationMs"],
                    "failedAt": pending["failedAt"],
                    "causeCategory": "invocation-error",
                    "correctedCommandHash": c_hash,
                    "correctedTier": c_tier,
                    "reclassificationEvidenceSha256": ev_sha,
                    "gateRevision": next_rev,
                    "summary": summary.strip(),
                    "preventionHint": prevention_hint.strip(),
                    "diagnosedAt": now_utc(),
                }
                for opt_k in ("actualTier", "evidenceKind"):
                    if pending.get(opt_k):
                        record_item[opt_k] = pending[opt_k]
                tg["failureHistory"].append(record_item)
                tg["pendingFailureDiagnosis"] = None
            else:
                candidates = [
                    (i, f) for i, f in enumerate(tg.get("failureHistory") or [])
                    if f.get("headSha") == head
                    and f.get("causeCategory") not in CODE_DEFECT_CAUSES
                    and f.get("causeCategory") != "invocation-error"
                    and not _has_modern_capture(f)
                ]
                require(bool(candidates), "no eligible legacy non-code-defect failure on current HEAD to reclassify")
                idx, old_rec = candidates[-1]
                orig_cmd = old_rec.get("commandSummary")
                if not (isinstance(orig_cmd, str) and orig_cmd.strip()):
                    require(
                        isinstance(original_command, str) and original_command.strip(),
                        "LEGACY_ORIGINAL_COMMAND_REQUIRED: archived failureHistory record lacks commandSummary; pass --original-command matching its recorded commandHash",
                    )
                    orig_cmd = original_command.strip()
                    cand_hashes = {command_hash(orig_cmd), read_command(orig_cmd, cwd, ctx)[0]}
                    try:
                        orig_spec = parse_final_gate_invocation(orig_cmd, None, cwd)
                        cand_hashes.add(
                            suite_identity_hash(
                                orig_spec["cwd"], ctx["info"]["worktreeRoot"],
                                orig_spec["argv"], orig_spec["env_overrides"],
                            )
                        )
                        # Baseline archive hash compat for pre-expansion `env -S` records (C5).
                        leg_cwd, leg_env, leg_argv = _peel_env_and_wrappers(
                            orig_spec["exec_argv"], orig_spec["exec_cwd"], expand_env_split=False,
                        )
                        if leg_argv:
                            merged_leg_env = dict(orig_spec["exec_env"])
                            merged_leg_env.update(leg_env)
                            cand_hashes.add(
                                suite_identity_hash(
                                    leg_cwd, ctx["info"]["worktreeRoot"], leg_argv, merged_leg_env,
                                )
                            )
                    except ValueError:
                        pass
                    require(
                        old_rec["commandHash"] in cand_hashes,
                        "LEGACY_ORIGINAL_COMMAND_MISMATCH: --original-command does not match archived record commandHash",
                    )
                ev_sha = verify_legacy_evidence_file(
                    evidence_file,
                    exit_code=old_rec["exitCode"],
                    duration_ms=old_rec["durationMs"],
                    command=orig_cmd,
                )
                src_tier = old_rec.get("actualTier") or old_rec.get("tier") or "task-full"
                c_hash, c_tier = _classify_corrected(
                    ctx, corrected_command, old_rec["commandHash"], src_tier, tg, old_rec["headSha"],
                    replace_idx=idx, candidate_base=old_rec,
                )
                record_item = dict(old_rec)
                record_item["causeCategory"] = "invocation-error"
                record_item["correctedCommandHash"] = c_hash
                record_item["correctedTier"] = c_tier
                record_item["reclassificationEvidenceSha256"] = ev_sha
                record_item["gateRevision"] = next_rev
                record_item["summary"] = summary.strip()
                record_item["preventionHint"] = prevention_hint.strip()
                record_item["diagnosedAt"] = now_utc()
                tg["failureHistory"][idx] = record_item
            return {
                "diagnosed": True,
                "reclassifiedLegacy": True,
                "record": record_item,
                "requiresNewHead": _has_head_code_defect(tg, record_item["headSha"]) is not None,
                "nextAction": "Re-unlock final-gate and run the corrected command to verify recovery on current HEAD.",
            }

        pending = tg.get("pendingFailureDiagnosis")
        require(isinstance(pending, dict), "no pending final-gate failure diagnosis to resolve")
        record_item = {
            "headSha": pending["headSha"],
            "tier": pending["tier"],
            "commandHash": pending["commandHash"],
            "exitCode": pending["exitCode"],
            "durationMs": pending["durationMs"],
            "failedAt": pending["failedAt"],
            "gateRevision": next_rev,
            "causeCategory": category,
            "summary": summary.strip(),
            "preventionHint": prevention_hint.strip(),
            "diagnosedAt": now_utc(),
        }
        for opt_k in ("actualTier", "runId", "spawnFailureKind", "preExecUsageRejected", "outputEvidenceDigest",
                      "evidenceKind", "timeoutStatus", "timeout"):
            if opt_k in pending:
                record_item[opt_k] = pending[opt_k]
        if category == "invocation-error":
            require(
                bool(pending.get("runId")) and pending.get("preExecUsageRejected") is True,
                "INVOCATION_ERROR_EVIDENCE_REQUIRED: category=invocation-error requires a managed activeRun with positive preExecUsageRejected proof (use --reclassify-legacy --evidence-file for legacy records)",
            )
            src_tier = pending.get("actualTier") or pending.get("tier") or "task-full"
            c_hash, c_tier = _classify_corrected(
                ctx, corrected_command, pending["commandHash"], src_tier, tg, pending["headSha"],
                candidate_base=pending,
            )
            record_item["correctedCommandHash"] = c_hash
            record_item["correctedTier"] = c_tier
        tg["failureHistory"].append(record_item)
        tg["pendingFailureDiagnosis"] = None
        requires_new_head = category in CODE_DEFECT_CAUSES or _has_head_code_defect(tg, pending["headSha"]) is not None
        return {
            "diagnosed": True,
            "record": record_item,
            "requiresNewHead": requires_new_head,
            "nextAction": (
                "Fix the root cause, verify with focused tests, commit a new HEAD (and re-converge in CR if Stage 3), then unlock-final."
                if requires_new_head
                else (
                    "Invocation error recorded; unlock-final and run the corrected command on current HEAD."
                    if category == "invocation-error"
                    else "Environment/flaky issue recorded; stabilize environment then unlock-final to retry."
                )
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


def format_hook_response(harness, allowed, block_message="", notice=None):
    """Return (exit_code, stdout_text, stderr_text) for the target harness.

    Pass-through (allowed=True) NEVER emits explicit auto-approval overrides so normal
    interactive permission prompts are preserved on all harnesses. A notice for an allowed command
    adds context without a decision. Antigravity has no known channel for it.
    """
    if allowed and notice and harness != "antigravity":
        payload = {"hookSpecificOutput": {"hookEventName": "PreToolUse", "additionalContext": notice}}
        return 0, json.dumps(payload, ensure_ascii=False), ""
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
    verify_ordinary_parent(path)
    require(not is_symlink_or_reparse_point(path), f"refusing symlink config: {path}")
    payload = (json.dumps(data, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
    atomic_write_bytes(path, payload, mode=0o600, private=False)


def _hook_command_for(harness, script_path):
    q = shlex.quote(str(script_path))
    return f"[ -f {q} ] || exit 0; exec python3 -B {q} hook --harness {harness}"


def _is_yoyo_hook_entry(entry):
    if not isinstance(entry, dict):
        return False
    cmd = entry.get("command", "")
    return isinstance(cmd, str) and HOOK_MARKER in cmd


def _install_claude_or_codex(config_path, harness, script_path, mode):
    expected_cmd = _hook_command_for(harness, script_path)
    exists = config_path.exists()
    if exists or is_symlink_or_reparse_point(config_path):
        require(not is_symlink_or_reparse_point(config_path) and config_path.is_file(), f"unsafe config path: {config_path}")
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
    expected_cmd = _hook_command_for("antigravity", script_path)
    exists = config_path.exists()
    if exists or is_symlink_or_reparse_point(config_path):
        require(not is_symlink_or_reparse_point(config_path) and config_path.is_file(), f"unsafe config path: {config_path}")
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
    payload = {"ok": ok, "mode": mode, "results": results}
    if mode == "install":
        ginfo = _git_info(script.parent)
        if ginfo and ginfo["gitDir"] != ginfo["gitCommonDir"]:
            payload["warning"] = (
                f"Installed hooks from linked worktree '{ginfo['worktreeRoot']}'. "
                "Removing this worktree will silently disable the hook (fail-open); "
                "prefer installing from a persistent clone or versioned snapshot."
            )
    return payload
