"""Pure planner for existing threads. It returns work items, and each item is checked again when it runs."""
from . import archive, layout, observations, placement, records

BACKGROUND = placement.BACKGROUND
DEFAULT_LIMIT = 40


def _identity(item):
    return item["environmentId"], item["threadId"], "archive" if item["kind"] == "archive" else "place"


def done_items(plans):
    """Every item of the earlier plans of this run, by environment, thread and phase."""
    return {_identity(item) for plan in plans
            for item in [*plan["items"], *(i for entry in plan["confirm"] for i in entry["items"])]}


class Planner:
    def __init__(self, repositories, listings, coverage):
        self.repositories = repositories
        self.index = records.Index(repositories)
        self.listings = listings
        self.coverage = coverage
        self.pins, self.moves, self.archives = [], [], []
        self.archived_after_move = set()
        self.confirm, self.leaves, self.skipped, self._blockers = {}, {}, {}, {}
        background = {key for environment in {key[0] for key in listings.rows}
                      for key in listings.members(environment, BACKGROUND)}
        # A recorded thread that no listing shows may be archived. It gets no call, like one that is shown as archived.
        for key in sorted(k for k in listings.rows.keys() | listings.refused
                          if (k in background or self.index.kinds(k)) and not listings.is_archived(k)):
            self._classify(key)

    # ---- classification (design section 5.2) ----
    def _classify(self, key):
        row, problem = self.listings.lookup(key)
        if not self.index.kinds(key):
            return self._skip(key, "unrecorded_in_background")
        problems = [problem] if problem else []
        if self.index.conflicting(key):
            problems.append("role_conflict")
        if self.index.damaged(key):
            problems.append("records_unreadable")
        if row and placement.is_subagent(row):
            problems.append("subagent")
        if problems:
            return self._skip(key, *problems)
        if self.index.kinds(key) & records.COORDINATORS:
            return self._coordinator(key, row)
        return self._background(key, row)

    def _coordinator(self, key, row):
        group = observations.group_id(row)
        lead = self.index.of(key, records.LEAD)
        if not lead:
            # Only `stage` puts a Coordinator in the background group, so that is the only repair here.
            if group == BACKGROUND:
                former = self.index.of(key, records.CLOSED_LEAD, records.FORMER_LEAD)
                self.pins.append(self._item("pin", key, row, (former or self.index.of(key, records.LEGACY))[0]))
            return
        if row["pinned"] is True and group is None:
            return
        if row["settled"] is True:
            return self._skip(key, "settled_by_user")
        item = self._item("pin", key, row, lead[0])
        if group in (None, BACKGROUND):
            self.pins.append(item)
        elif not self._confirmable(key, group, item) and row["pinned"] is not True:
            self.pins.append(item)

    def _background(self, key, row):
        kinds = self.index.kinds(key)
        if kinds & records.DISPATCHERS:
            role = (self.index.of(key, records.DISPATCHER) or self.index.of(key, records.RETIRED))[0]
            return self._move(key, row, role)
        bound = self.index.of(key, records.WORKER)
        if not bound:
            if row["settled"] is not True:
                self._move(key, row, (self.index.of(key, records.HISTORICAL) or self.index.of(key, records.ORPHAN))[0])
            return
        failures = [archive.cleanup_failures(role.use) for role in bound]
        if any("task_open" in found for found in failures):
            return self._move(key, row, bound[0])
        if any("cleanup_unconfirmed" in found for found in failures):
            self._skip(key, "cleanup_unconfirmed")
            return self._move(key, row, bound[0])
        role = next((r for r in bound if r.use.intent["cleanupRunId"] == row["latestRunId"]), bound[0])
        others = [r for r in self.repositories if r is not role.repository]
        reasons = archive.record_failures(role.repository, others, key, role.use)
        reasons += [code for code in archive.row_failures(row, role.use.intent["cleanupRunId"], alone=True)
                    if code not in reasons]
        if archive.is_deferred(role.repository, role.group["groupId"], role.use.task_id):
            reasons.insert(0, "archive_deferred")
        if not reasons:
            self.archives.append(self._item("archive", key, row, role))
        elif reasons == ["in_other_group"]:
            self.archived_after_move.add(key)
            self._move(key, row, role)
        else:
            self._skip(key, *reasons)
            if row["settled"] is not True:
                self._move(key, row, role)

    def _move(self, key, row, role):
        group = observations.group_id(row)
        if group == BACKGROUND:
            return
        item = self._item("move", key, row, role)
        if group is None:
            self.moves.append(item)
            return
        member = placement.staying_member(self.index, self.listings, key, group)
        if member:
            place = {"environmentId": member[0], "projectId": self.listings.shown(member)["projectId"]}
            item["listings"] += [place] if place not in item["listings"] else []
            self.moves.append(item)
            entry = self.leaves.setdefault((key[0], group), self._group(key[0], group, threads=[]))
            entry["threads"].append(key[1])
        else:
            self._confirmable(key, group, item)

    # ---- sidebar groups (design section 5.3) ----
    def _confirmable(self, key, group, item):
        """Put the item behind the user's confirmation, or report why the group cannot be confirmed."""
        scope = (key[0], group)
        members = self.listings.members(*scope)
        if scope not in self._blockers:
            found = [placement.member_problem(self.index, self.listings, member) for member in members]
            self._blockers[scope] = ([] if self.coverage["complete"] else ["incomplete_coverage"]) + sorted(
                {code for code in found if code})
        if self._blockers[scope]:
            self._skip(key, "cannot_leave_group", *self._blockers[scope])
            return False
        entry = self.confirm.setdefault(scope, self._group(*scope, members=[
            {"threadId": m[1], "title": self._title(m), "role": self.index.label(m)} for m in members], items=[]))
        entry["items"].append(item)
        return True

    def _group(self, environment, group, **rest):
        names = [row["group"].get("name") for member in self.listings.members(environment, group)
                 for row in self.listings.rows[member] if observations.group_id(row) == group]
        name = next((n for n in names if observations.is_text(n)), "")
        return {"environmentId": environment, "groupId": group, "name": name, **rest}

    # ---- output ----
    def _title(self, key):
        return self.listings.shown(key).get("title") or ""

    def _skip(self, key, *reasons):
        known = self.skipped.setdefault(key, [])
        known += [code for code in reasons if code not in known]

    def _item(self, kind, key, row, role):
        environment, thread = key
        others = [arg for r in self.repositories if r is not role.repository and r.common and r.has_records
                  for arg in ("--repo", r.cwd)]
        if kind == "archive":
            args = ["archive-worker", "--group", role.group["groupId"], "--task", role.use.task_id,
                    "--thread", thread, *others]
        else:
            args = ["pin" if kind == "pin" else "place", "--thread", thread]
            args += ["--group", role.group["groupId"]] if role.group else []
            args += ["--environment", environment] if environment != layout.LOCAL else []
            # Other records only identify the members of the group that the thread would leave.
            args += others if observations.group_id(row) not in (None, BACKGROUND) else []
        return {"kind": kind, "threadId": thread, "title": self._title(key), "environmentId": environment,
                "projectId": row["projectId"], "cwd": role.repository.cwd, "args": args,
                "listings": [{"environmentId": environment, "projectId": row["projectId"]}]}

    def plan(self, done=frozenset(), limit=DEFAULT_LIMIT):
        def left(items):
            return [item for item in items if _identity(item) not in done]

        # Moves that need a staying Coordinator run before a confirmed Coordinator leaves the same group.
        items, archives = left(self.pins + self.moves), left(self.archives)
        confirm = [dict(entry, items=left(entry["items"])) for _scope, entry in sorted(self.confirm.items())]
        confirm = [entry for entry in confirm if entry["items"]]
        everything = items + [item for entry in confirm for item in entry["items"]] + archives
        counts = {kind: sum(item["kind"] == kind for item in everything) for kind in ("pin", "move", "archive")}
        # The user agrees to these counts, so they include the archive that a move leads to.
        counts["archive"] += sum((item["environmentId"], item["threadId"]) in self.archived_after_move
                                 for item in everything if item["kind"] == "move")
        shown = items if items or confirm else archives
        kept, groups = _limited(shown, confirm, limit)
        remaining = len(shown) + sum(len(e["items"]) for e in confirm) - len(kept) - sum(len(e["items"]) for e in groups)
        moving = {(item["environmentId"], item["threadId"]) for item in kept}
        leaves = [dict(entry, threads=[t for t in entry["threads"] if (entry["environmentId"], t) in moving])
                  for _scope, entry in sorted(self.leaves.items())]
        return {
            "version": 1, "counts": counts, "remaining": remaining, "coverage": self.coverage,
            "items": kept, "confirm": groups, "leaves": [entry for entry in leaves if entry["threads"]],
            "skipped": [{"threadId": key[1], "title": self._title(key), "environmentId": key[0], "reasons": reasons}
                        for key, reasons in sorted(self.skipped.items())],
            "unreadable": [{"cwd": r.cwd, "file": name} for r in self.repositories for name, _error in r.unreadable],
        }


def _limited(items, confirm, limit):
    """Take plain items first, then whole groups while they fit."""
    kept, groups = items[:limit], []
    room = limit - len(kept)
    for entry in confirm if len(kept) == len(items) else ():
        # A group larger than the limit still goes out alone, or the run would never reach it.
        if len(entry["items"]) > room and (kept or groups):
            break
        groups.append(entry)
        room -= len(entry["items"])
    return kept, groups


def load_repositories(roots):
    """One reader per repository. Folders outside Git hold no Project Group. A lost folder is reported."""
    found, seen = [], set()
    for root in roots:
        repository = records.load_repository(root)
        if repository.common is None and not repository.unreadable or repository.common in seen:
            continue
        if repository.common:
            seen.add(repository.common)
        found.append(repository)
    return found
