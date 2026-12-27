"""Compare registered outputs, a cleanup receipt and the disk. It reads only registered paths and the managed root."""
from collections import Counter
from dataclasses import dataclass, field
from functools import cached_property
import os

from communication.contracts import decode, digest
from communication.state import workflow

from . import discovery, paths

THRESHOLD_BYTES = 50_000_000
MAX_ENTRIES = 4096
RETAINED, GONE = "retained", ("deleted", "already_absent")
# Above this number, one finding for the managed root replaces those for its children.
_MAX_UNFINISHED_CHILDREN = 100
_REASONS = ("too_many_outputs", "evidence_removed", "state_damaged", "root_unproven", "unfinished", "unverified_entries")
_STATE_KEYS = ("worktreeRoot", "gitCommonDir", "taskBranch", "buildRootId")
_NEXT = {
    "missing_disposition": ["Add an entry for this path: deleted, already_absent, or retained with a reason",
                            "Set the disposition of its row to what is on the disk"],
    "row_mismatch": ["Set the row to cleaned if the path is gone, or to retained if it exists"],
    "still_present": ["Report the path as retained with a reason, and set its row to retained",
                      "Delete it only if the checks of t3-task-cleanup allow it"],
    "missing_reason": ["Add a reason to the retained entry"],
    "contradictory_entry": ["Report each path once, and only with what is on the disk now"],
    "root_unproven": ["Add a retained entry with a reason for the managed root. Do not scan or delete it"],
    "unexplained_directory": ["Report the path as retained with a reason",
                              "Delete it only if the checks of t3-task-cleanup allow it"],
    "scan_incomplete": ["Report the path as retained with a reason"],
}


def parents(path):
    while path != "/":
        path = os.path.dirname(path)
        yield path


class Tree:
    """Fast questions about containment for thousands of resolved paths."""

    def __init__(self, items):
        self.items = set(items)
        self.above = {parent for item in self.items for parent in parents(item)}

    def covers(self, path):
        return path in self.items or any(parent in self.items for parent in parents(path))

    def touches(self, path):
        return path in self.above or self.covers(path)


@dataclass
class Row:
    data: dict
    spelled: str
    path: str
    exists: object          # None if the path could not be examined
    linked: bool
    leads_nowhere: bool     # a link without anything behind it

    @property
    def is_evidence(self):
        return self.data.get("class") == "evidence"

    @property
    def disposition(self):
        return self.data["disposition"]

    @property
    def is_settled_by_disk(self):
        return self.disposition != "active" and self.exists is False


@dataclass
class Entry:
    data: dict
    path: str
    exists: object = None
    is_known: bool = False  # registered, or in the managed root
    leads_nowhere: bool = False


@dataclass
class Disk:
    """What was found for one state at one moment."""
    state: dict
    root: str
    status: object          # of the managed root, None if it could not be examined
    rows: list
    children: object        # paths in the proven root without its marker, None if they could not be listed

    @cached_property
    def root_paths(self):
        """The managed root as findings name it and, if it is behind a symlink, as its row was resolved."""
        return {self.root, *(row.path for row in self.rows if row.spelled == self.root)}

    @cached_property
    def covered(self):
        """What the rows below the root cover. A child that is a symlink is known only by its spelling. A row for the
        root itself accounts for its findings but does not replace the scan, and a row above it says nothing."""
        return Tree(name for row in self.rows for name in (row.path, row.spelled)
                    if self.root and name != self.root and paths.inside(name, self.root))

    @cached_property
    def is_root_registered(self):
        return any(row.path in self.root_paths for row in self.rows)

    def in_root(self, path):
        return path in self.root_paths or self.root is not None and paths.inside(path, self.root)


@dataclass
class Result:
    findings: list = field(default_factory=list)
    reasons: set = field(default_factory=set)
    unverified: list = field(default_factory=list)      # paths of entries that nobody may read
    needed: int = 0                                     # entries of the smallest complete receipt
    unfinished: int = 0

    @property
    def reason(self):
        return next((name for name in _REASONS if name in self.reasons), None)


def bare(state):
    return {key: state[key] for key in _STATE_KEYS if key in state}


def registry_digest(state, root_status):
    """What a settlement is based on. It is compared again under the locks."""
    return digest([state["ownership"]["buildOutputs"], state.get("buildRootId"), state["createdAt"], root_status])


def read_root(scanner, state, git_dir):
    return scanner.one("root", state=bare(state), git_dir=str(git_dir))


def read_disk(scanner, state, git_dir):
    # The root comes first, so that blocked outputs elsewhere do not hide it.
    root = paths.managed_root(state)
    status = read_root(scanner, state, git_dir) if root else paths.NONE
    children = [] if status in (paths.NONE, paths.ABSENT) else None
    if status == paths.PROVEN:
        children = scanner.one("children", path=root)
        if children is not None:
            children = [path for path in children if os.path.basename(path) != paths.MARKER]
    registered = state["ownership"]["buildOutputs"]
    spelled = [paths.absolute(row["path"], state["worktreeRoot"]) for row in registered]
    rows = [Row(row, name, found["path"], found["exists"], found["link"], found["exists"] and not found["target"])
            if found else Row(row, name, name, None, False, False)
            for row, name, found in zip(registered, spelled, scanner.ask({"op": "probe", "path": name}
                                                                         for name in spelled))]
    # The registry changes all rows of one resolved path together, so they are one output here too.
    there = {row.path: row.leads_nowhere for row in rows if row.exists}
    for row in rows:
        if row.path in there:
            row.exists, row.leads_nowhere = True, there[row.path]
    return Disk(state, root, status, rows, children)


def _entries(scanner, disk, receipt):
    given = receipt.get("buildOutputs") or []
    spelled = [paths.absolute(item["path"], disk.state["worktreeRoot"]) for item in given]
    by_name = {name: row for row in disk.rows for name in (row.path, row.spelled)}
    unknown = [name for name in spelled if name not in by_name]
    resolved = dict(zip(unknown, scanner.ask({"op": "resolve", "path": name} for name in unknown)))
    # The findings name the managed root by this path, also if it is behind a symlink.
    if disk.root in resolved:
        resolved[disk.root] = disk.root
    found = []
    for item, name in zip(given, spelled):
        row = by_name.get(name) or by_name.get(resolved.get(name))
        if row:
            found.append(Entry(item, row.path, row.exists, True, row.leads_nowhere))
            continue
        path = resolved.get(name) or name
        is_readable = disk.status in (paths.PROVEN, paths.ABSENT) or path == disk.root and disk.status is not None
        found.append(Entry(item, path, is_known=disk.in_root(path) and is_readable))
    asked = [entry for entry in found if entry.is_known and entry.exists is None and disk.in_root(entry.path)]
    for entry, probe in zip(asked, scanner.ask({"op": "probe", "path": entry.path} for entry in asked)):
        entry.exists = probe and probe["exists"]
    return found


def _finding(code, path, size=None):
    size = size or {}
    return {"code": code, "path": path, "allocatedBytes": size.get("allocatedBytes"),
            "complete": bool(size.get("complete")), "next": _NEXT[code]}


def _row_codes(row, entry_paths, retained, is_covered):
    """The findings of one row without its size."""
    codes = []
    if row.disposition == "active" or row.exists and row.disposition != RETAINED:
        codes.append("row_mismatch")
    if row.is_evidence:
        return codes
    if row.path not in entry_paths and not is_covered and not row.is_settled_by_disk:
        codes.append("missing_disposition")
    if row.exists is None and row.path not in retained and not is_covered:
        codes.append("scan_incomplete")
    return codes


def _entry_codes(entry, count, retained, evidence):
    codes = []
    item = entry.data
    if item["disposition"] == RETAINED:
        if not item.get("reason"):
            codes.append("missing_reason")
        is_wrong = entry.is_known and entry.exists is False
    else:
        if entry.is_known and entry.exists:
            codes.append("still_present")
        is_wrong = (bool(item.get("remainingBytes")) or entry.path in evidence.items or entry.path in evidence.above
                    or entry.path in retained.above)
    if is_wrong or count > 1:
        codes.append("contradictory_entry")
    return codes


def _scan_root(scanner, disk, budget, parts=()):
    """(size of each examined path, size of each child that no row covers), with one limit for all of them.

    `parts` are paths that get a size of their own if they lie in such a child. The second result includes them.
    """
    sizes = {child: [] for child in disk.children or () if not disk.covered.covers(child)}
    children = dict.fromkeys(sizes)
    child_of = {path: next((parent for parent in parents(path) if parent in children), None) for path in parts}
    sizes.update({path: [] for path, child in child_of.items() if child and not disk.covered.covers(path)})
    for path in {*sizes, *disk.covered.items}:
        holder = next((parent for parent in parents(path) if parent in sizes), None)
        if holder:
            sizes[holder].append(path)
    asked = scanner.ask({"op": "measure", "path": path, "exclude": inner, "budget": budget}
                        for path, inner in sizes.items())
    sizes = {path: size or {"allocatedBytes": None, "complete": False} for path, size in zip(sizes, asked)}
    children = {child: dict(sizes[child]) for child in children}
    for path in sizes.keys() - children.keys():
        whole = children[child_of[path]]
        whole["allocatedBytes"] = (whole["allocatedBytes"] or 0) + (sizes[path]["allocatedBytes"] or 0)
        whole["complete"] = whole["complete"] and sizes[path]["complete"]
    return sizes, children


def _root_findings(disk, sizes):
    """The findings for the root if nothing accounts for it. `sizes` are those of its unexplained children."""
    if disk.status == paths.UNPROVEN:
        return [_finding("root_unproven", disk.root)]
    if disk.children is None:
        return [_finding("scan_incomplete", disk.root)]
    if disk.is_root_registered:
        return []
    found, unfinished, rest, is_complete = [], [], 0, True
    for child, size in sizes.items():
        amount = size["allocatedBytes"] or 0
        if amount >= THRESHOLD_BYTES:
            found.append(_finding("unexplained_directory", child, size))
            continue
        rest += amount
        is_complete = is_complete and size["complete"]
        if not size["complete"]:
            unfinished.append(_finding("scan_incomplete", child, size))
    if len(unfinished) > _MAX_UNFINISHED_CHILDREN:
        unfinished = [_finding("scan_incomplete", disk.root)]
    if rest >= THRESHOLD_BYTES:
        found.append(_finding("unexplained_directory", disk.root, {"allocatedBytes": rest, "complete": is_complete}))
    return found + unfinished


def _needed(disk, children):
    """({path: row} outside the root, whether the root needs an entry): what the smallest complete receipt reports."""
    rows = [row for row in disk.rows if not row.is_evidence and row.exists is not False]
    outside = {row.path: row for row in rows if not disk.in_root(row.path)}
    return outside, bool(_root_findings(disk, children)) or any(disk.in_root(row.path) for row in rows)


def compare(scanner, disk, receipt):
    """The findings for a receipt, and why a check without findings is not a complete one."""
    entries = _entries(scanner, disk, receipt)
    counts = Counter(entry.path for entry in entries)
    kept = [entry for entry in entries if entry.data["disposition"] == RETAINED]
    retained = {entry.path for entry in kept}
    is_root_retained = not disk.root_paths.isdisjoint(retained)
    # First what was examined, whatever the receipt says about it.
    scanned, children = _scan_root(scanner, disk, "receipt", retained)
    unfinished = {path for path, size in scanned.items() if not size["complete"]}
    unfinished.update(row.path for row in disk.rows if row.exists is None)
    unfinished.update(entry.path for entry in entries if entry.is_known and entry.exists is None)
    if disk.children is None and disk.status != paths.UNPROVEN:
        unfinished.add(disk.root)

    # Then what is not accounted for: (code, path) without duplicates, in the order of rows and entries.
    codes = {}
    for row in disk.rows:
        is_covered = is_root_retained and disk.in_root(row.path)
        codes.update(dict.fromkeys((code, row.path) for code in _row_codes(row, counts, retained, is_covered)))
    # A deleted path can be the target of a link that is still there. Then nothing is left in it.
    kept_there = Tree(entry.path for entry in kept if not entry.leads_nowhere)
    evidence = Tree(row.path for row in disk.rows
                    if row.is_evidence and row.disposition != "cleaned" and not row.leads_nowhere)
    for entry in entries:
        codes.update(dict.fromkeys((code, entry.path)
                                   for code in _entry_codes(entry, counts[entry.path], kept_there, evidence)))
    # The size of a path is needed only once and only for a finding.
    present = {row.path for row in disk.rows if row.exists} | {entry.path for entry in entries
                                                               if entry.is_known and entry.exists}
    measured = [path for path in dict.fromkeys(path for _code, path in codes) if path in present
                and not (path in disk.root_paths and disk.status != paths.PROVEN)]
    sizes = dict(zip(measured, scanner.ask({"op": "measure", "path": path} for path in measured)))
    partial = {path for path, size in sizes.items() if not (size and size["complete"])}
    unfinished |= partial
    codes.update(dict.fromkeys(("scan_incomplete", row.path) for row in disk.rows
                               if row.path in partial and not row.is_evidence and row.path not in retained
                               and not (is_root_retained and disk.in_root(row.path))))
    result = Result([_finding(code, path, sizes.get(path)) for code, path in codes], unfinished=len(unfinished))
    if not is_root_retained:
        result.findings += _root_findings(disk, {child: scanned[child] for child in children if child not in retained})

    result.unverified = [entry.path for entry in entries if not entry.is_known]
    if any(row.is_evidence and (row.exists is False or row.leads_nowhere) for row in disk.rows):
        result.reasons.add("evidence_removed")
    if disk.status == paths.UNPROVEN:
        result.reasons.add("root_unproven")
    if unfinished:
        result.reasons.add("unfinished")
    if (result.unverified or receipt.get("buildOutputsOmitted")
            or any(row.disposition == RETAINED and row.exists is False for row in disk.rows)):
        result.reasons.add("unverified_entries")
    _allow_too_many(disk, result, children)
    return result


def _allow_too_many(disk, result, children):
    """A registry that no receipt can hold settles without its missing entries, if every row is true."""
    outside, needs_root = _needed(disk, children)
    result.needed = len(outside) + needs_root
    if result.needed > MAX_ENTRIES and result.findings and all(
            item["code"] in ("missing_disposition", "scan_incomplete") and item["path"] in outside
            and outside[item["path"]].disposition == RETAINED for item in result.findings):
        result.findings = []
        result.reasons.add("too_many_outputs")


# ---- the check of a settlement ----
@dataclass
class Check:
    """One comparison before the locks, and what must still be true under them."""
    worktree: str
    status: str             # verified, unverified or skipped
    reason: object = None
    findings: list = field(default_factory=list)
    git_dir: object = None
    state: object = None    # None for a damaged one
    registry: object = None     # digest of what was compared, None without a state
    details: dict = field(default_factory=dict)

    @property
    def state_id(self):
        return (self.state or {}).get("buildRootId")

    def is_current(self, scanner):
        """Whether the registry is still the one that was compared. A small question gets its own time."""
        git_dir, problem = _locate(self.worktree)
        if self.registry is None:
            return problem == self.reason
        if problem or git_dir != self.git_dir:
            return False
        try:
            if self.state is None:
                return _damage(git_dir) == self.registry
            state = decode(discovery.read(git_dir / paths.STATE_NAME))
            scanner.extend(2)
            return registry_digest(state, read_root(scanner, state, git_dir)) == self.registry
        except discovery.ERRORS:
            return False


def _locate(worktree):
    """(Git directory or None, reason why there is no state to compare or None)."""
    if not os.path.isdir(worktree):
        return None, "worktree_missing"
    try:
        git_dir = discovery.git_dir_of(worktree)
    except discovery.ERRORS:
        return None, "state_missing"
    return git_dir, None if os.path.lexists(git_dir / paths.STATE_NAME) else "state_missing"


def _damage(git_dir):
    """What identifies a damaged state file, also one that cannot be read or is no regular file."""
    try:
        return digest(["content", repr(discovery.read(git_dir / paths.STATE_NAME))])
    except discovery.ERRORS as exc:
        return digest(["unreadable", type(exc).__name__, getattr(exc, "errno", None)])


def check(scanner, worktree, receipt):
    """Compare the state of a worktree on this machine with a receipt and the disk."""
    git_dir, problem = _locate(worktree)
    if problem:
        return Check(worktree, "skipped", problem, git_dir=git_dir)
    damage = _damage(git_dir)
    try:
        discovery.read(git_dir / paths.STATE_NAME)
        state = decode(workflow(worktree, "show", "--allow-branch-mismatch"))
    except (ValueError, OSError):
        return Check(worktree, "unverified", "state_damaged", git_dir=git_dir, registry=damage)
    disk = read_disk(scanner, state, git_dir)
    result = compare(scanner, disk, receipt)
    return Check(worktree, "unverified" if result.reason else "verified", result.reason, result.findings, git_dir, state,
                 registry_digest(state, disk.status),
                 {"neededEntries": result.needed, "unfinishedMeasurements": result.unfinished,
                  "unverifiedEntries": result.unverified})


# ---- the report for the Worker ----
def _verdicts(scanner, disk, state_file):
    """(verdict, reason) for each row. A candidate is only what no rule keeps."""
    state = bare(disk.state)
    guards = scanner.ask({"op": "guard", "path": row.path, "state": state} for row in disk.rows)
    locks = scanner.ask({"op": "locked", "path": row.path} for row in disk.rows)
    others = scanner.one("other_rows", common=state["gitCommonDir"], state_file=str(state_file))
    evidence = Tree(row.path for row in disk.rows if row.is_evidence)
    retained = Tree(row.path for row in disk.rows if row.disposition == RETAINED)
    foreign = Tree(others["paths"] if others else ())

    def reason(row, guard, locked):
        if evidence.touches(row.path):
            return "evidence"
        if retained.touches(row.path):
            return RETAINED
        if row.linked:
            return "symlink"
        if guard:
            return guard
        if locked:
            return "locked"
        if row.exists is None or guard is None or locked is None:
            return "unfinished"
        if others is None or not others["complete"]:
            return "overlap_unknown"
        return "other_task" if foreign.touches(row.path) else None

    found = [reason(*item) for item in zip(disk.rows, guards, locks)]
    return [("keep" if why else "candidate", why) for why in found], locks, others["notes"] if others else []


def _draft(disk, children):
    """The build output fields for a receipt. It always fits, and it leaves out only what `_needed` does not name or
    what no receipt can hold."""
    found = {row.path: "already_absent" if row.exists is False else RETAINED
             for row in disk.rows if not row.is_evidence and not row.is_settled_by_disk}
    unexplained = [] if disk.is_root_registered else [*children]
    order = [*found, *unexplained]
    if disk.children is None or len(order) > MAX_ENTRIES:
        # One entry for the root covers everything in it. What must be reported comes before what is gone.
        there, needs_root = _needed(disk, children)
        has_content = disk.children and any(disk.in_root(path) for path in order)
        order = [*([disk.root] if needs_root or has_content and len(there) < MAX_ENTRIES else []), *there,
                 *(path for path in found if path not in there and not disk.in_root(path))]
    names = {row.path: row.spelled for row in disk.rows}
    items = [{"path": names.get(path, path), "disposition": found.get(path, RETAINED)} for path in order]
    draft = {"buildOutputs": items[:MAX_ENTRIES]}
    if len(items) > MAX_ENTRIES:
        draft["buildOutputsOmitted"] = len(items) - MAX_ENTRIES
    return draft


def report(scanner, state, git_dir, receipt=None):
    """The output of `build-outputs`."""
    disk = read_disk(scanner, state, git_dir)
    result = compare(scanner, disk, receipt) if receipt is not None else Result()
    verdicts, locks, notes = _verdicts(scanner, disk, os.path.join(git_dir, paths.STATE_NAME))
    _, children = _scan_root(scanner, disk, "report")
    unexplained = {} if disk.is_root_registered else children
    explained = [child for child in disk.children or () if child not in unexplained]
    asked = [row.path for row in disk.rows if row.exists] + explained
    sizes = dict(zip(asked, scanner.ask({"op": "measure", "path": path} for path in asked)))

    def size(path):
        return sizes.get(path) or {"allocatedBytes": None, "complete": False}
    rows = [{**row.data, "exists": row.exists, "verdict": verdict, "reason": why,
             **({"allocatedBytes": 0, "complete": True} if row.exists is False else size(row.path)),
             "locked": locked} for row, (verdict, why), locked in zip(disk.rows, verdicts, locks)]
    listed = [{"path": child, **unexplained.get(child, size(child)), "explained": child not in unexplained}
              for child in disk.children or ()]
    if disk.status is None:
        notes.append("The managed root could not be examined")
    if result.unverified:
        notes.append(f"{len(result.unverified)} entries are neither registered nor in the managed root")
    return {"version": 1, "rows": rows, "root": {"path": disk.root, "status": disk.status or paths.UNPROVEN,
                                                 "children": listed},
            "draft": _draft(disk, children), "findings": result.findings, "notes": notes}
