"""The owner's side: one answer to the inquiry that started the running run (`answer`)."""
import subprocess
import time

from communication import host_response
from communication.contracts import require
from crossrepo import host
from retirement import gitfacts, ledger, listings, messages

from . import gates, peers, probe, release, sessions, wire
from .asking import PAGE, READ_LIMIT
from .journal import ADMITTED, ADMITTING, ANSWERED, RECEIVED, RELEASING, Journal, leftover

UNCONFIRMED = "release_unconfirmed"


class Evidence:
    """Saved host results. Each is judged once, so both evaluations use the same ones. A missing one is empty."""

    def __init__(self, args, near, projects, lead):
        self.files = {"--read": near.reads, "--listing": host.Reads(args.listing, READ_LIMIT),
                      "--pr": host.Reads(args.pr, READ_LIMIT)}
        self.projects, self.lead, self.known, self.needed = projects, lead, {}, []

    def _load(self, option, name, tool, **args):
        if (option, name) not in self.known:
            reason = self.files[option].missing(name)
            if reason:
                self.needed.append(({"tool": tool, "args": args, "save": f"{option} {name}"}, name, reason))
            self.known[option, name] = {} if reason else host.load(self.files[option].files[name], option)
        return self.known[option, name]

    def settle(self):
        """Report all missing results together."""
        if self.needed:
            raise gates.Missing(self.needed)

    def thread(self, name):
        """The thread object. A deleted thread has no field."""
        if name == self.lead["threadId"]:
            return self.lead
        data = self._load("--read", name, "t3_thread_read", threadId=name)
        row = data.get("thread") or {}
        require(row.get("threadId") == name or data.get("code", "thread_not_found") == "thread_not_found" and not row,
                f"--read: not a read of thread {name}")
        try:
            return host_response.header(row)
        except ValueError as exc:
            raise ValueError(f"--read: {exc} of thread {name}") from None

    def pull_request(self, url):
        """The state of a pull request."""
        repository, number = gitfacts.hosted_repository(url)[1], int(url.rpartition("/")[2])
        data = self._load("--pr", url, "pull_request_read", repository=repository, number=number)
        require(not data or data.get("url", "").rstrip("/").lower() == url.lower(), f"--pr: not {url}")
        return str(data.get("state")).lower()

    def rows(self):
        """{thread ID: row} of the complete listings of all projects of this repository."""
        found = {}
        for project in self.projects:
            data = self._load("--listing", project, "t3_thread_list", projectId=project, includeSubagents=True,
                              limit=100)
            for name, row in (listings.read(data, project) if data else {}).items():
                require(found.setdefault(name, row) == row, "--listing: two different rows for one thread")
        return found


# ---- the message ----
def _running(page, lead, run):
    """The message of another agent that started the running run."""
    require(run and page.holds_start_of(run), "the own read does not show the start of a running run")
    asked = [item for item in page.items if item["type"] == "user_message" and item["runId"] == run]
    marked = [item for item in asked if wire.marked_id(messages.text_of(item)) and not messages.is_cut([item])
              and host_response.is_local(item, lead) and wire.is_text(item.get("senderThreadId"))
              and (item.get("createdBy"), item.get("creationSource")) == ("agent", "mcp")]
    require(len(marked) == 1 and marked[0] is asked[0], "no single inquiry started the running run")
    return marked[0]


# ---- the stored answer ----
def _shown(reply):
    return {"outcome": "reply", "status": reply["status"], "reply": reply, "text": wire.render_reply(reply)}


class Case:
    """One valid inquiry of a live lead, from its admission to the stored answer."""

    def __init__(self, args, near, repository, group, data, lead):
        self.args, self.near, self.repository, self.group = args, near, repository, group
        self.data, self.name, self.lead, self.store = data, data["inquiryId"], lead, Journal(repository.common)

    def run(self):
        record = self.store.read(RECEIVED, self.name)
        if record and record["envelope"] != self.data:
            return self._refused("invalid_inquiry")
        if not (record and record["reply"]):
            reason = self._refusal(record)
            if reason and self.store.read(RECEIVED, self.name) is None:
                return self._refused(reason)
            with self.store.lock(RECEIVED):
                record = self.store.read(RECEIVED, self.name)
                if record["reply"] is None:
                    step = self._save(record, gates.DECLINED, reason) if reason else (
                        self._resource if self.data["kind"] == wire.OCCUPANCY else self._fact)(record)
                    if step:
                        return step
        # The audit outcome follows the stored answer and can be repeated.
        sessions.conclude(self.store, RECEIVED, self.name, ".", self.group["leadThreadId"])
        return _shown(self.store.read(RECEIVED, self.name)["reply"])

    def _refused(self, reason):
        return _shown(wire.reply(self.name, self.data["target"], gates.DECLINED, reason))

    def _save(self, record, status, reason=None, evidence=None, state=ANSWERED):
        """Store the only answer. The caller holds the lock."""
        reply = wire.reply(self.name, self.data["target"], status, reason, evidence)
        wire.render_reply(reply)
        self.store.write(RECEIVED, self.name, {**record, "state": state, "reply": reply})

    # ---- admission ----
    def _refusal(self, record):
        """Why nothing is evaluated, or None after the inquiry and its audit entry are stored."""
        if record and record["state"] == RELEASING:
            return None
        if time.time() > wire.moment(self.data["deadline"]):
            return "deadline_passed"
        if self.data["kind"] == wire.OCCUPANCY and not wire.is_canonical(self.data["resource"]):
            return "invalid_resource"
        try:
            if ledger.is_active(ledger.load(self.repository.common, self.group["leadThreadId"])):
                return "owner_retiring"
        except ledger.Damaged:
            return "owner_retiring"
        try:
            # A session file can be damaged since the last call, so each call checks them. A stored identity stays.
            audit = sessions.bind(".", self.group, self.name)
            # A release also needs an entry in a session that was enabled only after the first call.
            if record is None or record["audit"] is None and self.data["kind"] == wire.OCCUPANCY:
                self._store_identity(audit)
        except (ValueError, OSError, subprocess.SubprocessError):
            return "session_unverified"
        try:
            sessions.admit(self.store, RECEIVED, self.name, ".", self.group)
        except (ValueError, OSError, KeyError, subprocess.SubprocessError):
            return "audit_failed"
        return None

    def _store_identity(self, audit):
        with self.store.lock(RECEIVED):
            record = self.store.read(RECEIVED, self.name) or {
                "version": 1, "state": ADMITTING, "inquiryId": self.name, "envelope": self.data, "audit": None,
                "commit": None, "attempt": None, "reply": None}
            if record["audit"] is None and record["state"] in (ADMITTING, ADMITTED):
                self.store.write(RECEIVED, self.name, {
                    **record, "audit": audit, "state": ADMITTING if audit else ADMITTED})

    # ---- a fact ----
    def _fact(self, record):
        ref = self.group["targetRef"]
        code, commit = gitfacts.git(".", "rev-parse", "-q", "--verify", f"{ref}^{{commit}}", ok=(0, 1, 128))
        commit = commit.strip()
        if code:
            return self._save(record, gates.DECLINED, "ref_unresolved")
        if self.args.fact is None or record["commit"] is None:
            self.store.write(RECEIVED, self.name, {**record, "commit": commit})
            return {"outcome": "fact_required", **wire.subject_of(self.data), "ref": ref, "commit": commit}
        found = host.load(self.args.fact, "--fact")
        if isinstance(found, dict) and set(found) == {"declined"}:
            require(wire.is_text(found["declined"]), "--fact: invalid text")
            return self._save(record, gates.DECLINED, "fact_declined", {"message": found["declined"]})
        wire.closed(found, "fact", ("answer", "references"))
        wire.check_answer(found)
        if commit != record["commit"]:
            return self._save(record, gates.DECLINED, "ref_moved")
        return self._save(record, "fact_answered", evidence={**found, "ref": ref, "commit": commit})

    # ---- a resource ----
    def _is_interrupted(self, resource, budget):
        """Whether a release of this holder began for another inquiry and has no known result, also after `_recover`.

        A file can have other paths.
        """
        rows = [row["attempt"]["registration"] for row in self.store.rows(RECEIVED) if (
            row["state"] == RELEASING or row["reply"] and row["reply"]["reason"] == UNCONFIRMED) and (
            row["envelope"]["resource"]["kind"] == resource["kind"] == wire.LOCKFILE
            or wire.key(row["envelope"]["resource"]) == wire.key(resource))]
        seen = probe.look(resource, budget) if rows else None
        return any(probe.fits(row, seen) for row in rows)

    def _recover(self, record, resource):
        """An interrupted release is observed and never repeated."""
        free = probe.state(resource, probe.Budget(peers.PROBE_SECONDS)) == probe.FREE
        return self._save(record, gates.DECLINED, UNCONFIRMED, {
            "resourceNowFree": free, "leftover": leftover(record)})

    def _resource(self, record):
        resource = {name: self.data["resource"][name] for name in ("kind", "id")}
        if record["state"] == RELEASING:
            return self._recover(record, resource)
        checkouts, budget, state = tuple(gitfacts.worktrees(".")), probe.Budget(peers.PROBE_SECONDS), ANSWERED
        rows = [*self.near.projects_of(self.repository), *self.near.unchecked]
        # The own project can be archived and missing in the saved projects, but its threads still count.
        projects = dict.fromkeys([*(row.get("id") or row["projectId"] for row in rows), self.group["project"]])
        evidence = Evidence(self.args, self.near, list(projects), self.lead)
        try:
            if self._is_interrupted(resource, budget):
                return self._save(record, gates.DECLINED, "prior_release_unconfirmed")
            started = time.monotonic()
            facts = gates.gather(self.repository, self.group, resource, checkouts, evidence, budget,
                                 resource["kind"] in release.ACTIONS)
            verdict = gates.evaluate(facts)
            if verdict[0] is None and time.monotonic() - started > release.SECONDS:
                # The second evaluation would not end in time either.
                verdict = gates.DECLINED, "time_budget", verdict[2]
            elif verdict[0] is None:
                state, *verdict = release.release(self, record, facts, evidence, verdict[2])
        except gates.Missing as exc:
            return peers.evidence_required(exc.args[0])
        except probe.Unverifiable:
            verdict = gates.DECLINED, "holder_unverifiable", None
        except probe.OutOfTime:
            verdict = gates.DECLINED, "time_budget", None
        return self._save(self.store.read(RECEIVED, self.name), *verdict, state=state)


def answer(args):
    repository, group = peers.own_group(args)
    reason = host.Reads([f"{args.lead}={args.own_read}"], READ_LIMIT).missing(args.lead)
    if reason:
        return peers.evidence_required([(peers.thread_call(args.lead, "--own-read", **PAGE), args.lead, reason)])
    saved = host.load(args.own_read, "--own-read")
    page = messages.parse([saved], args.lead)
    lead = host_response.header(saved["thread"])
    item = _running(page, args.lead, lead.get("activeRunId"))
    try:
        data = wire.parse_inquiry(messages.text_of(item))
    except (ValueError, RecursionError):
        return {"outcome": "ignore", "reason": "no_inquiry"}
    near, own = peers.Neighbours(args, repository, READ_LIMIT), peers.peer(group)
    sender, source = item["senderThreadId"], data["source"]
    if sender != source["leadThreadId"] or sender == args.lead or source["groupId"] == args.group:
        return {"outcome": "ignore", "reason": "sender_is_no_peer_lead"}
    step, reason = near.check(source)
    if step or reason:
        return step or {"outcome": "ignore", "reason": reason}
    marked = wire.marked_id(messages.text_of(item))
    reason = wire.refusal(data, marked, own)
    if reason:
        return _shown(wire.reply(marked, own, gates.DECLINED, reason))
    return Case(args, near, repository, group, data, lead).run()
