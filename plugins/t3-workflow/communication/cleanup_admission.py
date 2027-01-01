"""The admission of the cleanup targets in a `task.settle` command, before the command is frozen.

Git is read before the group lock, and the records are checked under it. The user's selection is used directly before the
publication, so a refused command leaves it for the next one.
"""
from contextlib import contextmanager

from cleanup_targets import choice, facts as local
from cleanup_targets.store import ADMISSIONS, Damaged, Store

from .contracts import digest, require
from .group_receipts import authoritative_task_binding
from .group_store import normalize_worktree_path
from .state import common, git, project_key

FIELD = "cleanupTargets"
CONFIRMED = "user-confirmed"
SOURCES = {CONFIRMED: (choice.SAVED, choice.USER), "autonomous-policy": (choice.SAVED,)}


@contextmanager
def _plain_refusal():
    """The group commands show the text of a plain ValueError only, so a refused choice becomes one with its code."""
    try:
        yield
    except choice.Refused as exc:
        raise ValueError(exc.code) from None


def admission_id(group_id, command_id, command, payload):
    """Durable identifier binding a submitted settlement command to its admitted worktree registration."""
    return "ct-admit-" + digest([group_id, command_id, command, payload])[:32]


def _registered(repo, path):
    """(commit, full branch ref or None) of a registered worktree, or None."""
    for block in git(repo, "worktree", "list", "--porcelain", "-z").split("\0\0"):
        fields = dict(line.partition(" ")[::2] for line in block.split("\0") if line)
        if fields.get("worktree") and normalize_worktree_path(fields["worktree"]) == path:
            return fields.get("HEAD"), fields.get("branch")
    return None


class Admission:
    """One request. `check(group)` runs under the group lock and returns the step that uses the selection."""

    def __init__(self, repo, command, payload):
        self.repo, self.command, self.payload = repo, command, payload
        self.error = self.chosen = self.identity = self.live = self.registration = self.store = None
        try:
            # A replay of a published command needs none of these facts, so a failure waits for the check.
            self.chosen, self.identity = choice.decode_payload(payload[FIELD])
            self.store, self.project = Store(common(repo)), project_key(repo)
            if self.identity:
                self.live = _registered(repo, self.identity["worktreePath"])
                self.registration = local.registration_of(local.Repository.load(repo), self.identity["worktreePath"])
        except (ValueError, OSError) as exc:
            self.error = exc.code if isinstance(exc, choice.Refused) else "identity_mismatch"

    @property
    def subject(self):
        return f"task:{self.command['groupId']}/{self.command['taskId']}"

    @property
    def consumer(self):
        """The exact request, so only its replay may use the same selection."""
        return digest([self.command["groupId"], self.command["commandId"], self.command, self.payload])

    def _is_local(self, group):
        from crossrepo import guard
        from sidebar.layout import LOCAL
        from sidebar.records import environment_of
        task = (group.get("tasks") or {}).get(self.command["taskId"]) or {}
        named = task.get("environmentId")
        # Without a name in the task, the binding comes from the flow record, which names this machine.
        flow = None if named else authoritative_task_binding(self.repo, group, self.command["taskId"], strict=True)[2]
        own = {group.get("environment"), flow}
        return (all(environment_of(name, own) == LOCAL for name in (named, self.payload.get("environmentId")))
                and guard.frozen_target(self.repo, group, self.command["taskId"]) is None)

    def _is_same_task(self, group):
        """Whether the identity is the bound worktree of the task with its live branch and commit."""
        found = self.identity
        path = authoritative_task_binding(self.repo, group, self.command["taskId"], strict=True)[1]
        bound = path or self.payload.get("worktreePath")
        branch = found["taskBranch"] and "refs/heads/" + found["taskBranch"]
        return (bool(bound) and normalize_worktree_path(bound) == found["worktreePath"]
                and found["targetRef"] == group["targetRef"] == self.command["targetRef"]
                and bool(self.registration)
                and self.live == (found["expectedHeadSha"], branch))

    def check(self, group):
        require(self.payload.get("archiveBy") != "lead", "retirement_owned")
        require(self.error is None, self.error)
        require(self.chosen["source"] in SOURCES.get(self.command["authSource"], ()), "source_refused")
        require(self._is_local(group), "task_not_local")
        require(self.identity is None or self._is_same_task(group), "identity_mismatch")
        with _plain_refusal():
            choice.check(self.store, self.chosen, self.project, self.subject, self.consumer)
        return self._use

    def _use(self):
        if self.chosen["source"] == choice.USER:
            with _plain_refusal():
                choice.consume(self.store, self.chosen, self.subject, self.consumer)
        if self.identity:
            name = admission_id(self.command["groupId"], self.command["commandId"], self.command, self.payload)
            try:
                with self.store.lock(ADMISSIONS):
                    if self.store.read(ADMISSIONS, name) is None:
                        self.store.write(ADMISSIONS, name, {
                            "version": 1, "id": name,
                            "worktreePath": self.identity["worktreePath"],
                            "registration": self.registration,
                        })
            except Damaged:
                raise ValueError("identity_mismatch") from None


def before_submit(repo, command, payload):
    """The check for the locked group. It returns the last step before the publication."""
    if command["op"] != "task.settle" or not isinstance(payload, dict) or FIELD not in payload:
        return lambda _group: lambda: None
    return Admission(repo, command, payload).check
