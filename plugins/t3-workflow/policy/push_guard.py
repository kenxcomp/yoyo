"""The visual gate for literal `git push` commands. The hook loads this module only after it found a marker."""
from pathlib import Path
import re
import shlex

from communication import state
from visualgate import gate

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/t3-visual-gate.py"
CONFIG = r"^(remote\..*\.(push|mirror)|push\.default)$"
LITERAL = r"[\w@%+=:,./-]+"  # The shell cannot turn such a word into another remote.
VALUE_OPTIONS = ("--push-option", "--receive-pack", "--exec", "--repo")
OPTIONS = VALUE_OPTIONS + (
    "--all", "--branches", "--mirror", "--tags", "--dry-run", "--delete", "--force", "--force-with-lease",
    "--force-if-includes", "--follow-tags", "--set-upstream", "--porcelain", "--progress", "--prune", "--quiet",
    "--recurse-submodules", "--signed", "--atomic", "--thin", "--verbose", "--verify", "--ipv4", "--ipv6")
BULK = {"--all", "--branches", "--mirror", "--tags"}
SHORT = {"n": "--dry-run", "d": "--delete"}
EXPLICIT = "push one commit with an explicit refspec: <sha>:refs/heads/<branch>"


class Blocked(Exception):
    def __init__(self, code, text):
        super().__init__(text)
        self.code = code


def arguments(args):
    """(options, remote or None, refspecs) of the words after `git push`."""
    options, words, rest = set(), [], list(args)
    while rest:
        word = rest.pop(0)
        if word == "--":
            words += rest
            break
        if word.startswith("--"):
            name, attached, value = word.partition("=")
            matches = [o for o in OPTIONS if o.startswith(name)]
            name = matches[0] if len(matches) == 1 else name
            if name in VALUE_OPTIONS and not attached:
                value = rest.pop(0) if rest else ""
            if name == "--repo":
                options.add("--repo=" + value)
            elif name.startswith("--no-"):
                options.discard("--" + name[5:])
            else:
                options.add(name)
        elif word.startswith("-") and len(word) > 1:
            letters, takes_value, value = word[1:].partition("o")
            options |= {SHORT[letter] for letter in letters if letter in SHORT}
            if takes_value and not value and rest:
                rest.pop(0)
        else:
            words.append(word)
    remote = words[0] if words else next((o[7:] for o in options if o.startswith("--repo=")), None)
    refspecs = []
    for word in words[1:]:
        if refspecs and refspecs[-1] == "tag":
            refspecs[-1] = "refs/tags/" + word
        else:
            refspecs.append(word)
    return options, remote, refspecs


def short(ref):
    return re.sub(r"^(refs/)?heads/", "", ref)


def configured_bulk(root, configs, remote, explicit):
    """The configuration entry that lets this push publish more than one named ref, or None.

    Without a literal remote the entries of every remote count."""
    try:
        found = state.git(root, *(word for value in configs for word in ("-c", value)), "config", "--get-regexp", CONFIG)
    except ValueError:  # Git reports "no entry" as a failure.
        return None
    literal = re.fullmatch(LITERAL, remote or "")
    for line in found.splitlines():
        name, _, value = line.partition(" ")
        if literal and name.rpartition(".")[0] not in ("push", "remote." + remote):
            continue
        mirror = name.endswith(".mirror") and value.lower() not in ("false", "no", "off", "0")
        if mirror or not explicit and (name.endswith(".push") or value == "matching"):
            return name
    return None


def sources(root, options, remote, refspecs, configs):
    """[(source, branch names)] that the push publishes."""
    bulk = options & BULK or {r for r in refspecs if r.lstrip("+") == ":" or "*" in r or r.startswith("^")}
    if bulk:
        raise Blocked("push_bulk", f"visual gate: {sorted(bulk)[0]} publishes more than one named commit. " + EXPLICIT)
    name = configured_bulk(root, configs, remote, bool(refspecs))
    if name:
        raise Blocked("push_bulk", f"visual gate: the Git configuration {name} selects what is pushed. " + EXPLICIT)
    if refspecs:
        pairs = [r.lstrip("+").partition(":") for r in refspecs]
        return [(source, [short(source), short(target)]) for source, _, target in pairs if source]
    branch = state.git(root, "branch", "--show-current")
    try:
        upstream = state.git(root, "config", "--get", f"branch.{branch}.merge")
    except ValueError:
        upstream = branch
    return [("HEAD", [branch, short(upstream)])]


def push_command(root, cwd, remote, marker):
    """The command that publishes the current HEAD with values in place of variables."""
    if not remote or re.search(r"[$`]", remote):
        names = state.git(root, "remote").splitlines()
        remote = "origin" if "origin" in names or not names else names[0]
    branch = state.git(root, "branch", "--show-current") or marker["branch"]
    command = shlex.join(["python3", "-B", str(SCRIPT), "push", "--remote", remote, "--commit",
                          state.git(root, "rev-parse", "HEAD"), "--branch", branch])
    inside = Path(cwd).resolve()
    return command if root in (inside, *inside.parents) else f"cd {shlex.quote(str(root))} && {command}"


def worktree(directory, marker):
    """The checkout that belongs to a Git directory."""
    linked = directory / "gitdir"
    if linked.is_file():
        return Path(linked.read_text().strip()).parent.resolve()
    return directory.parent if directory.name == ".git" else Path(marker["owner"])


def check(push, directory, holder, cwd):
    """Raise Blocked unless every published commit has an open gate."""
    options, remote, refspecs = arguments(push["args"] if push else [])
    if options & {"--dry-run", "--delete"}:
        return
    marker = gate.read_marker(holder)
    root = worktree(directory, marker)
    try:
        gate.resolve(root, refs=(marker["branch"],) if push else (), holder=holder)
    except gate.Closed as exc:
        if exc.status == "not_required":  # Never committed, or for an unknown target also released.
            return
    if push is None:
        raise Blocked("push_destination_unresolved", "visual gate: the repository of this git push cannot be determined. "
                      "Use a literal command: git -C <directory> push <remote> <sha>:refs/heads/<branch>")
    for source, refs in sources(root, options, remote, refspecs, push["configs"]):
        try:
            state.require(not re.search(r"[$`]", " ".join([source, *refs])), "variable")
            commit = state.git(root, "rev-parse", "--verify", "--quiet", "--end-of-options", source + "^{commit}")
        except ValueError:
            raise Blocked("push_source_unresolved", f"visual gate: the hook cannot resolve the refspec source {source!r} "
                          "to a commit. Run this command for the current HEAD:\n"
                          + push_command(root, cwd, remote, marker)) from None
        result = gate.evaluate(root, commit, "publish", refs=refs, holder=holder)
        if result["status"] not in gate.OPEN:
            raise Blocked("push_visual_gate", f"{gate.text(result)}\nPushed commit: {commit}")


def refusal(gated, cwd):
    """(code, text) that stops the command, or None."""
    try:
        for push, directory, holder in gated:
            check(push, directory, holder, cwd)
    except Blocked as exc:
        return exc.code, str(exc)
    except gate.Closed as exc:
        return "push_visual_gate", gate.text(dict(status=exc.status, reason=exc.reason, next=gate.NEXT[exc.reason]))
    return None
