"""What differs between the entries: who may delete, and what proves that the steps before the deletion are complete."""
from communication.contracts import digest
from communication.group_store import load_verified_frozen_command
from inquiry import probe
from retirement import gitfacts
from sidebar import archive, records
from sidebar.layout import LOCAL

from . import choice, claims, facts as local, journal, observe, usage
from .eligibility import Subject
from .journal import SETTLEMENT

ARCHIVED = {"already_archived", "thread_not_listed"}
GONE_BEFORE = "already_absent", "it was gone before this cleanup started"
WORKFLOW_STATE = "t3-workflow-state.json"


class Refused(ValueError):
    """The command itself is not allowed, with its code."""


class Entry:
    """The parts of a workflow that the executor asks for. The defaults are those of a cleanup that a Worker has ended."""
    is_own = False                      # whether the invoking thread and process may work in the target
    wait_seconds = usage.WAIT_SECONDS   # an archived provider process can live on for a moment
    threads = ()                        # the host reads that `prove` needs
    leads = ()                          # the Coordinators whose host reads `protected` needs while the worktree is there
    exempt = {}                         # the workflow that may own the worktree

    def admit(self, record):
        """Raise `Refused` when the operation may not start yet. It runs under the lock of the operations."""

    def refresh(self):
        """Read `leads` again."""

    def protected(self, threads):
        """Further checkouts that are never removed. `threads` are the host reads of `leads`."""
        return ()

    def unready(self):
        """Why the records of the workflow do not allow the deletion, as (code, detail), or None."""

    def prove(self, found, threads):
        """Add what the host reads say against the deletion."""

    def absent(self, _target):
        """The row of a local target that is gone without an attempt."""
        return GONE_BEFORE

    def prove_absence(self, found):
        """Add what speaks against the branches when the worktree is gone without an attempt."""

    def fence(self):
        """Raise `Refused` when the authority has ended since the start of this run."""


class Settlement(Entry):
    """A settled group task whose cleanup command has frozen the choice."""

    def __init__(self, repository, group, command, use, worker, path):
        self.repository, self.group, self.command, self.use, self.path = repository, group, command, use, path
        self.key = worker
        self.threads = (worker[1],)
        self.exempt = {"task": (group["groupId"], command["taskId"])}
        self._protected = None

    def protected(self, _threads):
        """The checkout of the Coordinator, as far as the host shows it now."""
        if self._protected is None:
            is_known, lead = observe.live_thread(self.group["leadThreadId"])
            self._protected = (lead["worktreePath"],) if is_known and lead and lead["worktreePath"] else ()
        return self._protected

    def unready(self):
        intent = self.use.intent if self.use else {}
        if self.key[0] != LOCAL:
            return "linked_machine", f"the Worker is on {self.key[0]}"
        if intent.get("commandId") != self.command["commandId"] or intent.get("settled") is not True or not intent.get(
                "cleanupRunId"):
            return "cleanup_unfinished", "the cleanup of this command is not settled"
        if not probe.is_same(intent.get("expectedWorktree"), self.path):
            return "ownership_unproven", "the settled cleanup was for another worktree"
        return None

    def prove(self, found, threads):
        reasons = archive.worker_failures(self.repository, [], self.key, self.use, threads[self.key[1]], None,
                                          "thread_not_listed")
        if "already_archived" not in reasons or set(reasons) - ARCHIVED:
            left = [reason for reason in reasons if reason not in ARCHIVED]
            found.add("archive_unproven", ", ".join(left) or "the thread is not archived")


class Standalone(Entry):
    """A directly invoked cleanup, whose own thread may still be there. The workflow state proves that the task cleanup has
    ended, and without one the recorded audit does."""
    is_own, wait_seconds = True, 0

    def __init__(self, thread, path, main):
        self.threads, self.path, self.main = (thread,), path, main
        self.refresh()

    def refresh(self):
        # A group can start at any time, also between the evidence and the deletion.
        leads = claims.leads(claims.load(self.main))
        self.is_lead = self.threads[0] in leads
        # Its own group already protects the worktree, so no other one has to be read.
        self.leads = () if self.is_lead else tuple(leads)

    def admit(self, record):
        # An empty choice deletes nothing, so it needs no proof.
        is_proven = record.get("auditedAt") or choice.is_empty(record["choice"])
        directory = None if is_proven else bound_directory(record)
        # A state that is there or not readable is left to the checks of each target.
        if directory and local.is_missing(directory / WORKFLOW_STATE):
            raise Refused("audit_not_recorded")

    def protected(self, threads):
        """The worktree itself while an active Coordinator works in it."""
        found = [threads[name] for name in self.leads if threads.get(name)]
        is_led = self.is_lead or any(lead["worktreePath"] and probe.is_inside(lead["worktreePath"], self.path)
                                     for lead in found)
        return (self.path,) if is_led else ()

    def prove(self, found, threads):
        thread = threads[self.threads[0]]
        if not (thread and thread["worktreePath"] and probe.is_inside(thread["worktreePath"], self.path)):
            found.add("ownership_unproven", "the invoking thread does not work in this worktree")

    def prove_absence(self, found):
        found.add("cleanup_unfinished", "the worktree was gone before the end of its cleanup")


# ---- settlement ----
def _frozen(repository, group_id, command_id):
    """(group, envelope) of a settle command."""
    group = repository.find(group_id)
    command = ((group or {}).get("commands") or {}).get(command_id)
    try:
        frozen = load_verified_frozen_command(repository.cwd, group_id, command_id, command["digest"])
        found = frozen["command"]
        if (found["groupId"], found["commandId"], found["op"]) == (group_id, command_id, "task.settle"):
            return group, frozen
    except (ValueError, OSError, KeyError, TypeError, RecursionError):
        pass
    raise Refused("command_unknown")


def has_targets(frozen):
    """A cleanup of a retirement never deletes targets by itself, whatever its payload says."""
    payload = frozen.get("payload")
    return isinstance(payload, dict) and "cleanupTargets" in payload and payload.get("archiveBy") != "lead"


def settlement(cwd, group_id, command_id, start):
    """(record, entry) of a settle command, or None without targets. `start` returns the record of the operation, or a new
    one that binds the live facts."""
    repository = records.load_repository(cwd)
    group, frozen = _frozen(repository, group_id, command_id)
    if not has_targets(frozen):
        return None
    command = frozen["command"]
    try:
        chosen, identity = choice.decode_payload(frozen["payload"]["cleanupTargets"])
    except choice.Refused as exc:
        raise Refused(exc.code) from None
    use = next((use for use in repository.uses if use.group is group and use.task_id == command["taskId"]), None)
    intent = use.intent if use else {}
    path = identity["worktreePath"] if identity else intent.get("expectedWorktree") or frozen["payload"].get("worktreePath")
    bound = [key for key in ((use.cleaned, *sorted(use.bindings)) if use else ()) if key[1]]
    worker = bound[0] if bound else (LOCAL, command.get("workerThreadId"))
    subject = Subject(path, identity and identity["taskBranch"], identity and identity["expectedHeadSha"],
                      command["targetRef"].removeprefix(journal.HEADS))
    if identity and identity["targetRef"] != command["targetRef"]:
        raise Refused("identity_mismatch")
    name = journal.operation_id(SETTLEMENT, group_id, command_id, digest(frozen))
    binding = {"groupId": group_id, "commandId": command_id, "taskId": command["taskId"], "thread": worker[1]}
    record = start(name, SETTLEMENT, binding, chosen, subject, identity and identity["ignored"])
    return record, Settlement(repository, group, command, use, worker, path)


# ---- standalone ----
def standalone(record):
    identity = record["identity"]
    return Standalone(record["binding"]["thread"], identity["worktreePath"], identity["mainRoot"])


def bound_directory(record):
    """The private Git directory of the worktree that the operation has bound, or None when it is not there any more."""
    identity = record["identity"]
    path, repository = identity["worktreePath"], local.Repository.load(identity["mainRoot"])
    found = local.registration_of(repository, path)
    return gitfacts.git_directory(path, repository.common) if found and found == identity["registration"] else None


def subject_of(path):
    return f"worktree:{path}"
