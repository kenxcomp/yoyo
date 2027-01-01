"""Decisions, lanes, ordered actions, the Dry-Run, the plan digest and the changes that a confirmed plan allows."""
from dataclasses import dataclass, field
from functools import cached_property
import os

from communication import settlement
from communication.contracts import digest
from sidebar import layout, observations

from . import gitfacts, listings, preflight, scope as ownership
from .messages import ordinal

GROUPED, DIRECT, ARCHIVE_ONLY, NONE, RETAINED = "grouped", "direct", "archive-only", "none", "retained"


@dataclass
class Step:
    phase: str
    step: str
    subject: str
    target: object = field(default=None, repr=False)

    @property
    def shown(self):
        return {"phase": self.phase, "step": self.step, "subject": self.subject}

    @property
    def key(self):
        """(environment, thread) that the step acts on. A step without a thread has its subject there."""
        target = self.target[0] if isinstance(self.target, tuple) else self.target
        return getattr(target, "key", (layout.LOCAL, self.subject))

    @property
    def action(self):
        """The step with everything that decides what it does, as the ledger stores it."""
        target = self.target[1].name if isinstance(self.target, tuple) else \
            sidebar_group(self.target) if self.step == "ungroup-worker" else None
        return [self.step, ownership.subject(self.key), target]


class Decision:
    """The blockers of the unit after the user's acceptances."""

    def __init__(self, unit, acceptances, *, retained=None):
        """`retained` is the stored decision of a confirmed plan that is being executed."""
        wanted, running = set(acceptances), retained is not None
        found = preflight.Evaluation(unit, retained or frozenset(), running=running, accepted=wanted)
        self.retained = retained if running else self._retained(unit, found, wanted)
        if self.retained and not running:
            # A retained Worker needs no cleanup, which changes what its group allows.
            found = preflight.Evaluation(unit, self.retained, accepted=wanted)
            self.retained = self._retained(unit, found, wanted)
        self.blockers, self.accepted = [], []
        for row in found.blockers:
            name = f"{row['code']}:{row['subject']}"
            if row["decisions"] and name in wanted:
                wanted.discard(name)
                self.accepted.append({**row, "decision": row["decisions"][0]})
            else:
                self.blockers.append(row)
        self.unmatched = sorted(wanted)

    @staticmethod
    def _retained(unit, found, wanted):
        kept = set()
        for view in unit.workers.values():
            codes = found.codes(view.subject)
            retain = {code for code in codes if preflight.is_retain(code)}
            if retain and "thread_busy" not in codes and all(f"{code}:{view.subject}" in wanted for code in retain):
                kept.add(view.subject)
        return frozenset(kept)

    @property
    def names(self):
        return [f"{row['code']}:{row['subject']}" for row in self.accepted]


def lane(view, retained):
    if view.subject in retained:
        return RETAINED
    if view.archived:
        return NONE
    if not view.uncleaned:
        return ARCHIVE_ONLY
    return GROUPED if view.uncleaned[0].kind == ownership.ACTIVE else DIRECT


def sidebar_group(view):
    """The ID of the sidebar group that the Worker must leave before its archive, or None."""
    found = observations.group_id(view.row) if view.row else None
    return None if found == layout.BACKGROUND_GROUP["id"] else found


def _worker_steps(view, retained):
    way = lane(view, retained)
    if way in (RETAINED, NONE) or not view.thread or not view.row:
        return []
    thread, steps = view.key[1], []
    settle = Step("A", "settle-worker", thread, view)
    if way != GROUPED and view.run and view.thread["latestRunId"] == view.run and not view.thread["settled"]:
        steps.append(settle)
    order = sorted(view.uncleaned, key=lambda item: (item.scope_name, item.task_id))
    for item in order:
        if way == GROUPED:
            steps.append(Step("A", "settle-task", item.name, (view, item)))
        else:
            steps += [Step("A", "send-cleanup", thread, (view, item)), settle]
    if sidebar_group(view):
        steps.append(Step("A", "ungroup-worker", thread, view))
    return [*steps, Step("A", "archive-worker", thread, view)]


def steps(unit, retained, reclaim=frozenset()):
    """Every step that is left, in order. Each phase follows from facts, so an earlier one cannot be skipped.

    `reclaim` has the Workers with cleanup targets that are not finished."""
    found = []
    for view in unit.workers.values():
        found += _worker_steps(view, retained)
        if view.subject in reclaim:
            found.append(Step("A", "reclaim-targets", view.subject, view))
    enabled = [session for session in unit.sessions if session["enabled"]]
    found += [Step("B", "delete-schedule", session["schedule"], session)
              for session in sorted(enabled, key=lambda row: row["schedule"])
              if (unit.schedules or {}).get(session["schedule"]) == unit.scope.thread]
    found += [Step("B", "disable-session", session["id"], session) for session in enabled]
    found += [Step("B", "close-group", group["groupId"], group) for group in unit.scope.groups
              if ownership.is_active(group)]
    for dispatcher in sorted(unit.scope.dispatchers, key=lambda row: row.thread):
        thread = unit.thread(dispatcher.thread)
        if thread and not thread["archived"]:
            found.append(Step("C", "archive-dispatcher", dispatcher.thread, dispatcher))
    found.append(Step("D", "deliver-summary", unit.scope.thread))
    if (unit.row(unit.own_key) or {}).get("pinned"):
        found.append(Step("D", "unpin-self", unit.scope.thread))
    return [*found, Step("D", "archive-self", unit.scope.thread)]


# The fact that asks for a step, as `changes` names it when nobody has confirmed the step.
FIELDS = {"settle-task": "cleanup", "send-cleanup": "cleanup", "settle-worker": "settled",
          "ungroup-worker": "sidebarGroup", "archive-worker": "archived", "reclaim-targets": "targets",
          "delete-schedule": "schedule", "disable-session": "enabled", "close-group": "status",
          "archive-dispatcher": "archived", "unpin-self": "pinned"}


def still_open(confirmed, left):
    """(open actions, [{subject, field}]): what the facts still ask for, and what they ask for without a confirmation.

    `confirmed` are the open actions so far, so an action that was done once is confirmed no longer.
    """
    kept, found, end = [], [], len(confirmed)
    # One step can occur several times for a subject. Its later occurrences are the open ones.
    for step in reversed(left):
        place = next((i for i in reversed(range(end)) if confirmed[i] == step.action), None)
        if place is not None:
            kept, end = [step.action, *kept], place
        elif step.step != "unpin-self" or left[0].phase == "D":
            # A tidy between the steps may pin the Coordinator for a while. Only phase D has a step for the pin.
            found = [{"subject": step.action[1], "field": FIELDS[step.step]}, *found]
    return kept, found


# ---- Dry-Run ----
def _link(unit, thread, *names):
    links = [group.get(name) for group in unit.scope.groups for name, owner in names if group.get(owner) == thread]
    return next((link for link in links if link), None)


def _thread_row(key, role, thread, way, **fields):
    row = {"threadId": key[1], "environmentId": key[0], "role": role, "link": None, "branch": None, "prUrl": None,
           "worktree": None, "status": thread["status"] if thread else None, "mergeProof": None, "lane": way,
           "notes": []}
    if thread:
        row.update(branch=thread.get("branch"), worktree=thread["worktreePath"], link=thread.get("link"))
    row.update({name: value for name, value in fields.items() if value is not None})
    return row


def _notes(view):
    notes = []
    if view.thread and (ordinal(view.thread["latestRunId"]) or 0) > view.thread["runCount"]:
        notes.append("lost_message_not_checked")
    if view.archived:
        notes.append("already-archived")
        if view.uncleaned:
            notes.append("cleanup-not-proven")
    if view.place.kind == gitfacts.MISSING and not view.uncleaned:
        notes.append("already-reclaimed")
    if view.place.kind == gitfacts.VALID and not view.tree_error:
        if view.place.state is None and view.uncleaned:
            notes.append("no_workflow_state")
        elif view.place.state and view.place.state["ownership"]["simulators"]:
            notes.append("simulator_not_checked")
    return notes


def threads(unit, retained):
    thread = unit.coordinator
    found = [_thread_row(unit.own_key, "coordinator", thread, ARCHIVE_ONLY,
                         link=_link(unit, unit.scope.thread, ("leadLink", "leadThreadId")))]
    for view in unit.workers.values():
        prs = view.pull_requests or []
        found.append(_thread_row(
            view.key, "worker", view.thread, lane(view, retained), branch=view.place.branch, worktree=view.place.path,
            prUrl=next(iter(view.place.urls), None) or (prs[0]["url"] if prs else None), mergeProof=view.merge_proof,
            notes=_notes(view)))
    for dispatcher in sorted(unit.scope.dispatchers, key=lambda row: row.thread):
        thread = unit.thread(dispatcher.thread)
        archived = bool(thread and thread["archived"])
        way = NONE if archived or unit.evidence.is_deleted((layout.LOCAL, dispatcher.thread)) else ARCHIVE_ONLY
        found.append(_thread_row(
            (layout.LOCAL, dispatcher.thread), dispatcher.role, thread, way,
            link=_link(unit, dispatcher.thread, ("dispatcherLink", "activeDispatcherThreadId")),
            notes=["already-archived"] if archived else []))
    return found


def stays(unit, decision, targets=None):
    """Everything that this plan leaves in place. `targets` replaces the two general rows of each worktree."""
    found = targets.kept if targets else []

    def add(kind, subject, reason):
        found.append({"kind": kind, "subject": subject, "reason": reason})

    def ignored(folder, names):
        if names:
            paths = preflight.some([os.path.join(folder, name) for name in names])
            add("ignored_files", folder, f"judged by task cleanup: {paths}")

    for view in unit.workers.values():
        if view.subject in decision.retained:
            add("worker", view.subject, "retained by the user")
        if view.place.kind != gitfacts.VALID or view.tree_error:
            continue
        if targets is None:
            add("worktree", view.place.path, "a Worker keeps its own worktree")
        if view.place.branch and targets is None:
            add("branch", view.place.branch, "a Worker keeps its task branch")
        cleans = lane(view, decision.retained) in (GROUPED, DIRECT)
        for child in view.tree["children"]:
            if child["class"] != gitfacts.MISSING and not (child["removable"] and cleans):
                add("child_worktree", child["path"], "this plan has no cleanup for its Worker" if child["removable"]
                    else "recorded to be kept")
            ignored(child["path"], child["ignored"])
        ignored(view.place.path, view.tree["ignored"])
        owned = view.tree["ownership"] or {"simulators": [], "buildOutputs": []}
        for row in owned["simulators"]:
            if row.get("disposition") in ("retained", "closed"):
                add("resource", str(row.get("udid")), f"simulator recorded as {row['disposition']}, not checked")
        for row in owned["buildOutputs"]:
            if row.get("disposition") in gitfacts.KEPT:
                add("resource", str(row.get("path")), "build output recorded to be kept")
    checkout = (unit.coordinator or {}).get("worktreePath") or unit.local.main
    if checkout:
        add("checkout", checkout, "the checkout of the Coordinator is never removed")
    for row in unit.scope.unproven:
        add("unproven_thread", row["threadId"], row["reason"])
    for item in unit.scope.rejected:
        add("item", item.name, "the launch was rejected and never bound a Worker")
    for row in decision.accepted:
        if row["decision"] in (preflight.ABANDON, preflight.ACKNOWLEDGE):
            add("item", row["subject"], f"{row['code']}: {row['evidence']}")
    return found


# ---- digest and allowed changes ----
RECEIPT = "receipt_unconsumed:"


def contents(rows):
    """{receipt ID: content digest} of (receipt ID, content digest) pairs. Several files can share one ID."""
    found = {}
    for name, content in rows:
        found.setdefault(name, []).append(content)
    return {name: digest(sorted(files)) if len(files) > 1 else files[0] for name, files in found.items()}


def receipts(unit, group):
    return contents((name, content) for _code, name, _task, content in preflight.open_receipts(unit, group))


def without_receipts(names):
    """The accepted names that a ledger may store. A receipt is accepted by its content, which the facts have."""
    return [name for name in names if not name.startswith(RECEIPT)]


def _group_facts(unit, group):
    uses = [use for use in unit.scope.repository.uses if use.group is group]
    return {
        "status": group.get("status", "active"), "epoch": group["epoch"], "targetRef": group["targetRef"],
        "dispatcher": group.get("activeDispatcherThreadId"),
        "commands": {name: [row.get("op"), row.get("status")] for name, row in (group.get("commands") or {}).items()},
        "decisions": {name: row.get("status") for name, row in (group.get("decisions") or {}).items()},
        "tasks": {use.task_id: [use.task.get("status"), use.intent.get("commandId"), use.intent.get("settled")]
                  for use in uses},
        "bindings": {use.task_id: sorted(map(list, use.threads)) for use in uses},
        "flows": {use.task_id: digest(use.flow) for use in uses if use.flow},
        "receipts": receipts(unit, group)}


def _worker_facts(view):
    thread, tree = view.thread or {}, view.tree if not view.tree_error else None
    return {"items": [item.name for item in view.items], "archived": thread.get("archived"),
            "latestRunId": thread.get("latestRunId"), "runCount": thread.get("runCount"),
            "worktree": view.place.path, "class": view.place.kind, "threadWorktree": thread.get("worktreePath"),
            "head": tree and tree["head"], "branch": tree and tree["branch"], "stage": tree and tree["stage"],
            "ownership": tree and tree["ownership"],
            "children": gitfacts.child_rows(tree) if tree else []}


def baseline(unit):
    """The facts that must stay as they are. Times, titles and the Coordinator's own runs are left out.

    What only a step changes is left out too: `still_open` compares the steps.
    """
    return {
        "groups": {group["groupId"]: _group_facts(unit, group) for group in unit.scope.groups},
        "version1": {item.name: digest(item.flow) for view in unit.workers.values() for item in view.items
                     if item.kind == ownership.VERSION1},
        "unbound": sorted(item.name for item in unit.scope.unbound),
        "workers": {view.subject: _worker_facts(view) for view in unit.workers.values()},
        "dispatchers": {row.thread: [row.group_id, row.active] for row in unit.scope.dispatchers},
        "sessions": {row["id"]: row["schedule"] for row in unit.sessions}, "deleted": unit.deleted}


def _worker_changes(before, after, cleaned, proven, reclaimed=False):
    """Changed fields of one Worker. `cleaned` are the cleanup runs of this confirmation, and `proven` allows a new
    archive. `reclaimed` explains everything that only an existing worktree shows."""
    if reclaimed:
        after = {**after, **{name: before[name] for name in ("class", "head", "branch", "stage", "ownership", "children")}}
    fixed = ["items", "worktree", "threadWorktree", "class", "head", "branch"]
    if not cleaned:
        fixed += ["ownership", "stage", "children"]
    found = [name for name in fixed if before[name] != after[name]]
    if cleaned:
        if not gitfacts.same_manifest(before["ownership"], after["ownership"]):
            found.append("ownership")
        if after["stage"] not in (before["stage"], "cleaned-up"):
            found.append("stage")
        if not gitfacts.same_children(before["children"], after["children"]):
            found.append("children")
    if before["archived"] != after["archived"] and not (after["archived"] and proven):
        found.append("archived")
    # Exactly the cleanup runs may follow the confirmed run, without another one between or after them. A deleted Worker
    # has no run count, and nothing can clean it.
    count = before["runCount"] + len(cleaned) if cleaned else before["runCount"]
    last = max(cleaned, key=lambda run: ordinal(run) or 0) if cleaned else before["latestRunId"]
    if after["runCount"] != count or after["latestRunId"] != last:
        found.append("runs")
    return found


def _settled_decisions(before, group, expected):
    """The questions that a cleanup of this confirmation has closed with its own task. `before` are the confirmed ones."""
    found = set()
    for name, row in (group.get("decisions") or {}).items():
        task, command = settlement.owner(group, row), row.get("resolvedByCommandId")
        intent = ((group.get("tasks") or {}).get(task) or {}).get("cleanupIntent") or {}
        if (before.get(name, "open") == "open" and row.get("status") == "superseded"
                and row.get("resolutionReason") == settlement.REASON and command in expected and expected[command] == task
                and intent.get("commandId") == command and intent.get("settled") is True):
            found.add(name)
    return found


def _group_changes(before, after, expected, closed=frozenset()):
    """Changed fields of one group. `expected` maps the command IDs of this confirmation to their task, and `closed` are
    the answers of `_settled_decisions`."""
    before, after = ({**facts, "decisions": {name: row for name, row in facts["decisions"].items() if name not in closed}}
                     for facts in (before, after))
    found = [name for name in ("epoch", "targetRef", "dispatcher", "decisions", "bindings", "flows")
             if before[name] != after[name]]
    old = {name: row for name, row in after["commands"].items() if name not in expected}
    if old != before["commands"]:
        found.append("commands")
    if set(before["tasks"]) != set(after["tasks"]) or any(
            row != before["tasks"].get(task) and row[1] not in {name for name, owner in expected.items() if owner == task}
            for task, row in after["tasks"].items()):
        found.append("tasks")
    # A new receipt is a blocker of its own, and one that is no longer open needs nobody.
    seen = before.get("receipts") or {}
    if any(seen.get(name, content) != content for name, content in (after.get("receipts") or {}).items()):
        found.append("receipts")
    return found


def changes_of(before, view, cleaned, archived):
    """The changes of one Worker. The arguments are those of `changes`."""
    fields = _worker_changes(before["workers"][view.subject], _worker_facts(view), cleaned.get(view.subject, ()),
                             view.subject in archived)
    return [{"subject": view.subject, "field": name} for name in fields]


def changes(before, unit, expected, cleaned, archived, reclaimed=frozenset()):
    """[{subject, field}] for everything that differs from the baseline and is not a result of the plan.

    `expected` maps each group ID to its command IDs, `cleaned` maps each Worker to its new cleanup runs, and `archived`
    has the Workers whose archive is proven. The cleanup of the targets has removed the worktrees of `reclaimed`.
    """
    after, found = baseline(unit), []
    for kind in ("groups", "workers"):
        for name in sorted(set(before[kind]) ^ set(after[kind])):
            found.append((name, kind))
    for name in sorted(set(before["groups"]) & set(after["groups"])):
        ours, confirmed = expected.get(name, {}), before["groups"][name]
        closed = _settled_decisions(confirmed["decisions"], unit.scope.repository.find(name), ours)
        found += [(name, item) for item in _group_changes(confirmed, after["groups"][name], ours, closed)]
    for name in sorted(set(before["workers"]) & set(after["workers"])):
        found += [(name, item) for item in _worker_changes(before["workers"][name], after["workers"][name],
                                                           cleaned.get(name, ()), name in archived,
                                                           name in reclaimed)]
    for kind in ("version1", "unbound"):
        if before[kind] != after[kind]:
            found.append((unit.scope.thread, kind))
    # Closing a group makes its Dispatcher a retired one only in the index, never in the proof.
    for kind in ("dispatchers", "sessions"):
        found += [(name, kind) for name in sorted(set(before[kind]) | set(after[kind]))
                  if before[kind].get(name) != after[kind].get(name)]
    found += [(name, "deleted") for name in sorted(set(before["deleted"]) ^ set(after["deleted"]))]
    return [{"subject": subject, "field": name} for subject, name in found]


class Plan:
    """The complete answer of `preflight`. `select` plans the cleanup targets."""

    def __init__(self, unit, acceptances, select=None):
        self.unit, self.decision = unit, Decision(unit, acceptances)
        self.targets = select(unit, self.decision) if select else None
        self.blockers = self.decision.blockers + [
            preflight.blocker("acceptance_invalid", name, "acceptance", "no current blocker allows this decision")
            for name in self.decision.unmatched]
        if self.targets:
            self.blockers += [preflight.blocker("evidence_missing", request["id"], "evidence", "no usable answer yet")
                              for request in self.targets.missing]
        self.clean = not self.blockers
        self.steps = steps(unit, self.decision.retained, self.targets.workers if self.targets else ()) \
            if self.clean else []
        self.facts = {**baseline(unit), **({"targets": self.targets.bound} if self.targets else {})} if self.clean else None
        self.digest = digest([1, unit.scope.thread, str(unit.local.common), self.facts, sorted(self.decision.names),
                              [step.action for step in self.steps], sorted(self.decision.retained), unit.scope.unproven,
                              *([self.targets.consent] if self.targets else [])]) if self.clean else None

    @property
    def code(self):
        return f"retire-{self.digest[:10]}" if self.clean else None

    @cached_property
    def threads(self):
        return threads(self.unit, self.decision.retained)

    @cached_property
    def stays(self):
        return stays(self.unit, self.decision, self.targets)

    @property
    def must_include(self):
        """The texts that the user must have seen before the confirmation, each once."""
        if not self.clean:
            return []
        return list(dict.fromkeys([
            self.code, *(row["link"] or row["threadId"] for row in self.threads),
            *(f"{number}. {step.step} {step.subject}" for number, step in enumerate(self.steps, 1)),
            *(row["subject"] for row in self.stays), *(self.targets.texts if self.targets else ()),
            *self.decision.names, listings.IDLE_CHILDREN]))

    def report(self):
        return {"verdict": "clean" if self.clean else "blocked",
                "reasons": list(dict.fromkeys(row["code"] for row in self.blockers)), "digest": self.digest,
                "code": self.code, "blockers": self.blockers, "accepted": self.decision.accepted,
                "mustInclude": self.must_include,
                "dryRun": {"threads": self.threads, "actions": [step.shown for step in self.steps], "stays": self.stays,
                           "notChecked": ["other_repositories", listings.IDLE_CHILDREN],
                           **({"targets": self.targets.planned} if self.targets else {})},
                **({"evidenceNeeded": self.targets.missing} if self.targets else {})}
