"""The plan block: its parser, the matrix and the contract entry of the state section."""
import hashlib
import os
from pathlib import Path
import re
import stat
import subprocess

from communication.contracts import decode, digest, require

PLATFORMS = ("desktop", "mobile", "web")
DESKTOP_SIZES = ("1280x800", "1800x1100")
RULES = ("betweenSizes", "largeWindow", "maxWidthOrCentering", "alignmentSpacing")
SIZE = re.compile(r"[1-9][0-9]{0,4}x[1-9][0-9]{0,4}")
NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}")
FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")


class Refusal(Exception):
    """An expected refusal with a stable reason code and the next step."""

    def __init__(self, reason, message, next_step):
        super().__init__(message)
        self.reason, self.message, self.next = reason, message, next_step


def fences(text):
    """(info, body) of each top-level fenced block. body is None for a block that is not closed."""
    found, mark, info, body = [], None, "", []
    for line in text.splitlines():
        match = FENCE.fullmatch(line)
        if mark is None:
            if match and not (match[1][0] == "`" and "`" in match[2]):
                mark, info, body = match[1], " ".join(match[2].split()), []
        elif match and match[1][0] == mark[0] and len(match[1]) >= len(mark) and not match[2].strip():
            found.append((info, "\n".join(body)))
            mark = None
        else:
            body.append(line)
    return found + ([(info, None)] if mark else [])


def _invalid(message, reason="block_invalid"):
    raise Refusal(reason, message, "correct the json visual-gate block, then run contract again")


def _names(data, key, pattern):
    values = data[key]
    if not isinstance(values, list) or not all(isinstance(v, str) and pattern.fullmatch(v) for v in values):
        _invalid(f"{key} has an invalid entry")
    return values


def parse(raw):
    """The checked block of a contract source, with its defaults filled in."""
    try:
        blocks = [body for info, body in fences(raw.decode("utf-8")) if info == "json visual-gate"]
    except UnicodeDecodeError:
        _invalid("the contract source is not UTF-8")
    if not blocks:
        _invalid("the contract source has no json visual-gate block", "block_missing")
    if len(blocks) > 1:
        _invalid("the contract source has more than one json visual-gate block", "block_duplicate")
    try:
        data = decode(blocks[0] or "")
    except (ValueError, RecursionError):
        _invalid("the json visual-gate block is no valid JSON")
    if not isinstance(data, dict):
        _invalid("the json visual-gate block is no object")
    data = {"fixedSize": True, "nonUiPaths": [], **data}
    if data["fixedSize"] is True:
        data.setdefault("rules", {})
    if set(data) != {"platform", "fixedSize", "prototypeViewport", "viewports", "states", "themes", "nonUiPaths", "rules"}:
        _invalid("the json visual-gate block misses a field or has an unknown one")
    if type(data["fixedSize"]) is not bool or data["platform"] not in PLATFORMS:
        _invalid("platform or fixedSize is invalid")
    if not isinstance(data["prototypeViewport"], str) or not SIZE.fullmatch(data["prototypeViewport"]):
        _invalid("prototypeViewport is no size such as 1280x800")
    sizes = _names(data, "viewports", SIZE)
    lists = (sizes, _names(data, "states", NAME), _names(data, "themes", NAME))
    rules = data["rules"]
    if not isinstance(rules, dict) or set(rules) - set(RULES) or not all(isinstance(v, str) for v in rules.values()):
        _invalid("rules has an unknown or invalid entry")
    blank = [name for name in RULES if not rules.get(name, "").strip()]
    if data["fixedSize"] and blank:
        _invalid("a fixed-size design needs the rules " + ", ".join(blank), "rule_missing")
    if not all(lists):
        _invalid("a size, state or theme is missing", "matrix_incomplete")
    if data["platform"] == "desktop":
        if not set(DESKTOP_SIZES) <= set(sizes):
            _invalid("desktop needs the viewports " + " and ".join(DESKTOP_SIZES), "matrix_incomplete")
    elif len(set(sizes)) < 2:
        _invalid("mobile and web need two different viewports", "matrix_incomplete")
    if any(len(set(values)) != len(values) for values in lists):
        _invalid("a size, state or theme is listed twice")
    areas = [width * height for width, height in (map(int, size.split("x")) for size in sizes)]
    if data["platform"] != "desktop" and areas != sorted(areas):
        _invalid("list the viewports from compact to large")
    paths = data["nonUiPaths"]
    if not isinstance(paths, list) or not all(isinstance(p, str) and _literal_prefix(p) for p in paths):
        _invalid("nonUiPaths needs literal directory prefixes that end with /")
    return data


def _literal_prefix(path):
    parts = path.split("/")
    return parts[-1] == "" and len(parts) > 1 and not re.search(r"[*?\[\]\\\x00-\x1f]", path) and all(
        part not in ("", ".", "..") for part in parts[:-1])


def cells(contract):
    return [f"{size}/{name}/{theme}" for size in contract["viewports"]
            for name in contract["states"] for theme in contract["themes"]]


def block_digest(block, designs, raw=None):
    """A committed plan is bound by its block. A contract file is bound by its bytes too."""
    return digest([block, designs, hashlib.sha256(raw).hexdigest() if raw is not None else None])


def file_sha(path):
    """SHA-256 of a regular file that is no symlink, or None."""
    try:
        with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as handle:
            if stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                return hashlib.sha256(handle.read()).hexdigest()
    except OSError:
        pass
    return None


def source(root, contract, commit):
    """(raw source, whether it is a contract file) of a recorded contract. A committed plan is read at `commit`."""
    ref = contract["planRef"]
    if ref.startswith("/"):
        return Path(ref).read_bytes(), True
    return show(root, commit, ref.split(":", 1)[1]), False


def git_bytes(root, *args):
    """Unchanged output of a git command. state.git would decode and strip it."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    done = subprocess.run(["git", *args], cwd=root, capture_output=True, timeout=30, env=env)
    if done.returncode:
        raise ValueError(f"git {args[0]} failed")
    return done.stdout


def show(root, commit, path):
    return git_bytes(root, "show", "--end-of-options", f"{commit}:{path}")


def in_repo_plans(root, meta, standard):
    """The plan paths of the task inside the repository, relative to its root."""
    if standard or meta["workflowTier"] == "small-direct":
        return []
    if meta["hasTrellis"]:
        return [f"{meta['taskDir'].rstrip('/')}/{name}" for name in ("prd.md", "design.md")] if meta["taskDir"] else []
    ref = meta["planDocRef"]
    if not ref or "://" in ref:
        return []
    path = os.path.relpath(os.path.realpath(os.path.join(root, ref)), os.path.realpath(root))
    if path.startswith("..") or os.path.isabs(path):
        return []
    if not os.path.exists(os.path.join(root, path)):
        try:
            show(root, meta["planCommitSha"] or "HEAD", path)
        except ValueError:
            return []
    return [path]


def _mockup_path(ref):
    return os.path.expanduser(ref.strip().removeprefix("file://"))


def check_mockup(ref):
    """Refuse a new launch whose local mockup is unusable, because no contract could ever name its designs."""
    path = _mockup_path(ref)
    require(not os.path.isabs(path) or os.path.isfile(path) or os.path.isdir(path), "visual_gate_mockup: "
            f"{path} is no existing file or folder. For several files pass the common folder that holds them all")


def local_mockup(root, ref):
    """The canonical path of a uiMockupRef that names a local file or folder, or None."""
    ref = _mockup_path(ref)
    if not ref or "://" in ref:
        return None
    path = os.path.join(root, ref)
    return os.path.realpath(path) if os.path.isabs(ref) or os.path.exists(path) else None


def read_designs(root, mockup, paths):
    approved, designs = local_mockup(root, mockup), {}
    for path in paths:
        real = os.path.realpath(os.path.join(root, path))
        sha = None if os.path.islink(os.path.join(root, path)) else file_sha(real)
        if sha is None:
            raise Refusal("design_invalid", f"{path} is no regular file", "name the approved design file with --design")
        if approved and real != approved and not real.startswith(approved.rstrip("/") + "/"):
            raise Refusal("design_invalid", f"{path} is not below the approved design {approved}",
                          "name the approved design file with --design")
        designs[real] = sha
    return [{"path": path, "sha256": designs[path]} for path in sorted(designs)]


def approved_platforms(constraints):
    tokens = re.split(r"[,\s]+", constraints)
    return [p for p in ("mobile", "web") if "VISUAL_PLATFORM=" + p in tokens] or ["desktop"]


def check_file_scope(block, constraints):
    allowed = approved_platforms(constraints)
    if not block["fixedSize"] or block["nonUiPaths"] or block["platform"] not in allowed:
        raise Refusal("scope_narrowed", "a contract file needs fixedSize true, no nonUiPaths and the platform "
                      + " or ".join(allowed), "correct the contract file, then run contract again")


def check_additive(old, new):
    narrower = [key for key in ("viewports", "states", "themes") if not set(old[key]) <= set(new[key])]
    if not set(new["nonUiPaths"]) <= set(old["nonUiPaths"]):
        narrower.append("nonUiPaths")
    if old["fixedSize"] and not new["fixedSize"]:
        narrower.append("fixedSize")
    if narrower:
        raise Refusal("scope_narrowed", "the contract is narrower than the recorded one: " + ", ".join(narrower),
                      "restore the recorded scope. A contract can only add cells")


def entry(plan_ref, block, designs, raw=None):
    keys = ("platform", "fixedSize", "prototypeViewport", "viewports", "states", "themes", "nonUiPaths")
    return {"planRef": plan_ref, "digest": block_digest(block, designs, raw), **{k: block[k] for k in keys},
            "designs": designs}
