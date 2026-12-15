"""Host-side net patch checks. The Host still verifies runner evidence and worktree ownership."""
import re
from pathlib import PurePosixPath

from communication.contracts import require
from communication.state import git


def audit_patch(root, role, contract, candidate, paths):
    """Use literal Git paths, including both sides of a rename. Never apply a patch."""
    require(role in ("blue", "red"), "unknown TDD role")
    require(isinstance(paths, dict) and set(paths) == {"implementation", "unit", "integration"},
            "supply disjoint implementation, unit and integration paths")
    owner = {}
    for kind, names in paths.items():
        require(isinstance(names, list), "path list required")
        for name in names:
            require(isinstance(name, str) and name and name.isprintable() and
                    name == name.strip() and PurePosixPath(name).as_posix() == name and
                    not name.startswith("/") and ".." not in PurePosixPath(name).parts,
                    "expected a literal repository-relative file")
            require(name not in owner, "overlapping ownership")
            owner[name] = "red" if kind == "integration" else "blue"
    for sha in (contract, candidate):
        require(isinstance(sha, str) and re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", sha)
                and git(root, "rev-parse", "--verify", sha + "^{commit}") == sha,
                "expected an exact commit")
    require(git(root, "merge-base", contract, candidate) == contract, "wrong contract base")
    raw = git(root, "diff", "--no-renames", "--name-only", "-z", contract, candidate, "--")
    require(raw.endswith("\0"), "empty or incomplete net patch")
    files = raw[:-1].split("\0")
    require(all(owner.get(f) == role for f in files), "net patch crosses frozen role paths")
    return dict(role=role, candidate=candidate, files=files,
                tree=git(root, "rev-parse", candidate + "^{tree}"))


def reusable_red(root, red, merged, evidence, *, contract, ids, command, environment):
    """Compare the actual Git trees, not commit names or a self-reported digest."""
    if not isinstance(evidence, dict) or not isinstance(ids, list) or not ids:
        return False
    if not all(isinstance(x, str) and x.strip() for x in ids) or len(set(ids)) != len(ids):
        return False
    if not (command.strip() and environment.strip() and evidence.get("environment") == environment
            and evidence.get("command") == command and evidence.get("head") == red):
        return False
    outcomes = evidence.get("outcomes")
    if not isinstance(outcomes, dict) or outcomes != dict.fromkeys(ids, "assertion-failed"):
        return False
    if not all(re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", x) for x in (contract, red, merged)):
        return False
    return (git(root, "rev-parse", "HEAD") == merged
            and git(root, "cat-file", "-t", red) == "commit"
            and git(root, "merge-base", contract, red) == contract
            and git(root, "merge-base", contract, merged) == contract
            and not git(root, "status", "--porcelain=v1", "--untracked-files=all", "--ignore-submodules=none")
            and git(root, "rev-parse", red + "^{tree}") == git(root, "rev-parse", merged + "^{tree}"))
