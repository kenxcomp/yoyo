"""The two audit entries of one side in the autonomous session that was enabled when its part of the inquiry began.

The identity of an entry is stored before the entry is written, and its decision ID after it. So a retry finds a
committed entry again, also when that session is closed by then.
"""
import subprocess

from autonomous_audit import view
from autonomous_audit.sessions import Source
from communication.contracts import ROOT, encode, require
from crossrepo import discovery, guard
from standing import context

from . import journal

SCRIPT = ROOT / "scripts/t3-autonomous-state.sh"
CATEGORY = "peer-inquiry"
WRITTEN, CLOSED = "written", "closed"


def bind(repo, group, inquiry):
    """The identity for a new entry, or None without an enabled session. A damaged session file raises."""
    active = guard.enabled_session(repo, group)
    if active is None:
        return None
    session, selector = active
    folder = "groups" if selector[0] == "--group" else "sessions"
    return {"sessionId": session["sessionId"], "selector": selector, "slot": f"{folder}/{session['coordinatorKey']}",
            "threadId": group["leadThreadId"], "threadLink": discovery.lead_link(group) or group["leadThreadId"],
            "dedupeKey": f"{CATEGORY}-{inquiry}", "decisionId": None, "outcome": None}


def covered(ctx, group, audit):
    """Whether an enabled session has the entry of this inquiry. It starts no process, so it can run under locks.

    It reads every session file first, so a damaged one raises also when the entry exists.
    """
    found = [guard._read_session(ctx, group, folder, key, owner)
             for folder, key, owner, _selector in guard._session_files(group)]
    return audit is not None or not any(data and data["enabled"] for data in found)


def _find(repo, audit, key):
    """The ID of a committed entry, or None when a readable closed session has none."""
    ctx = context.resolve(repo)
    project = ctx.base / ctx.project_key
    data = Source(audit["sessionId"], project / f"{audit['slot']}.json",
                  project / "archive" / f"{audit['sessionId']}.json").load()
    for row in view.records(data, "autoDecisions"):
        if row.get("threadId") == audit["threadId"] and row.get("dedupeKey") == key:
            return row["id"]
    require(data.get("enabled") is False, "the autonomous session did not take the audit entry")
    return None


def _write(repo, audit, key, fields, lead):
    """Write one entry once. Return its ID, or None when the session was closed without it.

    `lead` is the live lead, who may write now. The entry keeps the thread with which the inquiry began, so an inquiry
    that spans a rotation still finds its own entries.
    """
    entry = {"category": CATEGORY, "threadId": audit["threadId"], "threadLink": audit["threadLink"], "dedupeKey": key,
             "riskLevel": "low", **fields}
    own = ["--lead", lead] if audit["selector"][0] == "--group" else []
    proc = subprocess.run(["bash", str(SCRIPT), "record-decision", "--session", audit["sessionId"], *audit["selector"],
                           *own, "--json", encode(entry)], cwd=repo, capture_output=True, text=True, timeout=60)
    if proc.returncode:
        return _find(repo, audit, key)
    return dict(line.partition("=")[::2] for line in proc.stdout.splitlines())["DECISION_ID"]


def _first_entry(inquiry, folder):
    asking = folder == journal.SENT
    choice = "Ask the coordinator of the other group once" if asking else "Answer after the checks of the owner"
    return {"summary": f"Peer inquiry {inquiry} ({'asked' if asking else 'received'})",
            "availableOptions": [choice, "Use another resource" if asking else "Decline", "Leave it to the user"],
            "recommendedChoice": choice,
            "rationale": "One bounded question between coordinators. If no outcome entry follows, the audit panel of "
                         "this session and the status command show the outcome.",
            "evidence": {"inquiryId": inquiry, "status": f"t3-peer-inquiry.py status --inquiry {inquiry}"}}


def admit(store, folder, name, repo, group):
    """Complete the first entry of a stored inquiry. Return the record."""
    for _attempt in range(3):
        record = store.read(folder, name)
        audit = record["audit"]
        if audit is None or audit["decisionId"]:
            return record
        decision = _write(repo, audit, audit["dedupeKey"], _first_entry(record["inquiryId"], folder),
                          group["leadThreadId"])
        # Nothing was done under a session that closed without the entry, so the session of now takes its place.
        completed = {**audit, "decisionId": decision} if decision else bind(repo, group, record["inquiryId"])
        with store.lock(folder):
            record = store.read(folder, name)
            if record["audit"] == audit:
                record["audit"] = completed
                if folder == journal.RECEIVED and (completed is None or decision):
                    record["state"] = journal.ADMITTED
                store.write(folder, name, record)
    raise ValueError("the autonomous session changes too often")


def name_of(folder, record):
    """The file name of an inquiry record without its suffix."""
    if folder == journal.RECEIVED:
        return record["inquiryId"]
    return journal.sent_name(record["source"]["groupId"], record["eventId"])


def outcome_of(folder, record):
    """The final outcome or reply status, or None while the inquiry is open."""
    done = record["final"] if folder == journal.SENT else record["reply"]
    return done and done["outcome" if folder == journal.SENT else "status"]


def outcomes(common, session):
    """{(thread ID, decision ID): outcome or `open`} of the readable inquiries of one session, for its audit panel."""
    store, found = journal.Journal(common), {}
    for folder, name in [(folder, name) for folder in (journal.SENT, journal.RECEIVED) for name in store.names(folder)]:
        try:
            record = store.read(folder, name)
        except ValueError:
            continue
        if record["audit"] and record["audit"]["sessionId"] == session:
            found[record["audit"]["threadId"], record["audit"]["decisionId"]] = outcome_of(folder, record) or "open"
    return found


def is_pending(folder, record):
    audit = record["audit"]
    return bool(audit and audit["decisionId"] and not audit["outcome"] and outcome_of(folder, record))


def conclude(store, folder, name, repo, lead):
    """Write the outcome entry to the original session. Return `written`, `closed`, or None while it stays pending."""
    record = store.read(folder, name)
    if not is_pending(folder, record):
        return None
    audit, outcome = record["audit"], outcome_of(folder, record)
    done = record["final"] if folder == journal.SENT else record["reply"]
    shown = done["evidence"] if folder == journal.RECEIVED else {}
    evidence = {"inquiryId": record["inquiryId"], "decisionId": audit["decisionId"], "outcome": outcome,
                "reason": done["reason"] or "none", "holderBefore": encode(shown.get("holderBefore")),
                "stateAfter": encode(shown.get("stateAfter"))}
    try:
        written = _write(repo, audit, audit["dedupeKey"] + "-outcome", {
            "summary": f"Outcome of peer inquiry {record['inquiryId']}: {outcome}", "availableOptions": [outcome],
            "recommendedChoice": outcome, "rationale": f"This is the result of {audit['decisionId']}.",
            "evidence": evidence}, lead)
    except (ValueError, OSError, KeyError, subprocess.SubprocessError):
        return None
    with store.lock(folder):
        record = store.read(folder, name)
        record["audit"]["outcome"] = WRITTEN if written else CLOSED
        store.write(folder, name, record)
    return record["audit"]["outcome"]
