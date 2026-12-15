"""Select existing runner IDs from a host-supplied inventory, without executing them."""
from collections import defaultdict
from pathlib import PurePosixPath

from communication.contracts import require
from communication.state import git

MODES = ("focused", "task-full", "release")
KINDS = ("unit", "integration", "special", "static")


def _name(value):
    return isinstance(value, str) and value.isprintable() and value == value.strip() and bool(value)


def _ids(values, field):
    require(isinstance(values, (list, tuple)) and all(_name(v) for v in values),
            "expected a list of nonblank identifiers for " + field)
    return set(values)


def changed_files(root, base):
    """Read the actual task checkout, including unstaged retry adoption and untracked files."""
    top = git(root, "rev-parse", "--show-toplevel")
    before = git(top, "rev-parse", "--verify", "--end-of-options", base + "^{commit}")
    git(top, "merge-base", "--is-ancestor", before, "HEAD")
    tracked = git(top, "diff", "--name-only", "--no-renames", "-z", before, "--")
    extra = git(top, "ls-files", "--others", "--exclude-standard", "-z")
    # An unstaged reversal can hide an edit that would still be committed.
    staged = git(top, "diff", "--cached", "--name-only", "--no-renames", "-z", before, "--")
    return set((tracked + staged + extra).split("\0")) - {""}


def select(inventory, mode, changed=(), failed=(), *, files=()):
    """Expand changed modules to their consumers. The host owns the impact assessment."""
    require(mode in MODES, "unknown selection mode")
    require(isinstance(inventory, dict) and inventory.keys() <= {"modules", "expectedTestIds"},
            "invalid test inventory")
    modules = inventory.get("modules")
    require(isinstance(modules, dict) and modules and all(_name(k) for k in modules),
            "missing or invalid modules")

    affected = _ids(changed, "changed")
    unmatched = set(files)
    consumers = defaultdict(set)
    kinds = {}
    for name, group in modules.items():
        # Even a module with no business scenarios must state that explicitly.
        require(isinstance(group, dict) and "integration" in group and
                group.keys() <= {*KINDS, "dependsOn", "paths"}, "invalid module or missing integration list")
        for path in _ids(group.get("paths", []), "paths"):
            parts = PurePosixPath(path)
            require(not parts.is_absolute() and ".." not in parts.parts and path == parts.as_posix()
                    and path != ".", "invalid module path")
            hits = {f for f in files if f == path or f.startswith(path + "/")}
            if hits:
                affected.add(name)
                unmatched.difference_update(hits)
        for dependency in _ids(group.get("dependsOn", []), "dependsOn"):
            require(dependency in modules, "unmapped dependency")
            consumers[dependency].add(name)
        for kind in KINDS:
            for case in _ids(group.get(kind, []), kind):
                require(kinds.setdefault(case, kind) == kind, "test ID has conflicting classifications")

    red = _ids(inventory.get("expectedTestIds", []), "expectedTestIds")
    require(all(kinds.get(case) in ("integration", "special") for case in red),
            "unmapped Red ID or non-business test in expectedTestIds")
    selected = _ids(failed, "failed")
    require(selected <= kinds.keys(), "unmapped failed ID")
    require(not unmatched, "unmapped changed files, expand the inventory or assess manually")
    if mode == "release":
        require(not affected and not selected, "release includes all modules, omit --changed and --failed")
        require("integration" in kinds.values(), "no business integration inventory for release")
        affected = set(modules)
    else:
        require(affected and affected <= modules.keys(), "missing or unmapped changed module")
        pending = list(affected)
        while pending:
            for caller in consumers[pending.pop()] - affected:
                affected.add(caller)
                pending.append(caller)
        if mode == "task-full":
            require("expectedTestIds" in inventory, "task-full requires explicit expectedTestIds")
            selected.update(red)

    for name in affected:
        for kind in KINDS:
            if mode != "release" or kind != "unit":
                selected.update(modules[name].get(kind, []))
    require(selected, "no mapped tests for this scope")
    tests = {kind: [] for kind in KINDS}
    for case in sorted(selected):
        tests[kinds[case]].append(case)
    return dict(mode=mode, affected=sorted(affected), tests=tests)
