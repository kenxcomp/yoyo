"""Active coordinators of Repo B: eligibility of each lead, the slot filter and the outcome of `discover`."""
import re

from communication.contracts import require
from sidebar import records
from sidebar.layout import LOCAL
from sidebar.placement import is_subagent

from . import host

# A thread with one of these roles leads nothing, whatever its group record says. The first match is the reason.
EXCLUDED = (records.DISPATCHER, records.RETIRED, records.WORKER, records.HISTORICAL, records.ORPHAN)
CANDIDATE, INACTIVE, NO_LEAD, MISSING = "candidate", "inactive", "excluded", "missing"


def load(cwd, *, explicit_status=False):
    """The records of one repository. One unreadable record fails the whole read."""
    found = records.load_repository(cwd)
    require(not found.unreadable, "unreadable records in {}: {}".format(
        found.common or cwd, "; ".join(f"{name} ({error})" for name, error in found.unreadable)))
    for group in found.groups if explicit_status else ():
        # The shared reader takes a missing status for an active group.
        require("status" in group, f"group {group['groupId']} in {found.common} has no status")
    if explicit_status:
        leads = [group["leadThreadId"] for group in active_groups(found)]
        shared = sorted({lead for lead in leads if leads.count(lead) > 1})
        # `group board --lead` of the receiver refuses such a lead too.
        require(not shared, f"several active groups in {found.common} name the same lead: {', '.join(shared)}")
    return found


def load_target(selected):
    """Repo B's records. Every listed project of a `local` outcome was readable."""
    return load(selected["projects"][0]["workspaceRoot"], explicit_status=True)


def active_groups(repository):
    found = [group for group in repository.groups if group["status"] == "active"]
    return sorted(found, key=lambda g: (g["targetRef"], g.get("stream") or "", g["groupId"]))


def in_slot(group, target_ref, stream=None):
    return group["targetRef"] == target_ref and (
        stream is None or (group.get("stream") or "").lower() == stream.lower())


def lead_link(group):
    """The recorded link. A takeover without a new one keeps the link of the previous lead, which is no link."""
    link, lead = group.get("leadLink"), re.escape(group["leadThreadId"])
    return link if isinstance(link, str) and re.search(rf"(?<![\w:%.-]){lead}(?![\w:%.-])", link) else None


def judge(group, index, reads, projects):
    """(state, reason, link) of the lead of an active group."""
    lead = group["leadThreadId"]
    kinds = index.kinds((LOCAL, lead))
    role = next((kind for kind in EXCLUDED if kind in kinds), None)
    if role:
        return NO_LEAD, role, None
    reason = reads.missing(lead)
    if reason:
        return MISSING, reason, None
    row = reads.thread(lead)
    require(row is None or row["projectId"] in {group["project"], *(item["projectId"] for item in projects)},
            f"thread {lead} belongs to a project outside Repo B")
    reason = host.inactive(row)
    if reason:
        return INACTIVE, reason, None
    if is_subagent(row):
        return NO_LEAD, "subagent", None
    link = row.get("link") if host.is_text(row.get("link")) else lead_link(group)
    return (CANDIDATE, None, link) if link else (MISSING, "link", None)


def discover(selected, slot, reads, source="."):
    """`slot` is None for every group. Its stream is None for every stream of the branch.

    `source` is a checkout of Repo A, or None without one.
    """
    repository = load_target(selected)
    index = records.Index([*([] if source is None else [load(source)]), repository])
    groups = active_groups(repository)
    rows = {name: [] for name in ("candidates", "otherActive", "inactive", "excluded")}
    missing = {}
    for group in groups:
        state, reason, link = judge(group, index, reads, selected["projects"])
        row = {"targetRef": group["targetRef"], "stream": group.get("stream") or "", "groupId": group["groupId"]}
        thread = group["leadThreadId"]
        if state in (INACTIVE, NO_LEAD):
            rows["inactive" if state == INACTIVE else "excluded"].append({**row, "threadId": thread, "reason": reason})
            continue
        if state == MISSING:
            missing[thread] = reason
        if state == CANDIDATE or reason == "link":
            wanted = slot is None or in_slot(group, slot["targetRef"], slot["stream"])
            rows["candidates" if wanted else "otherActive"].append(
                {**row, "projectId": group["project"], "threadId": thread, "link": link})
    outcome = "none" if not rows["candidates"] else "one" if len(rows["candidates"]) == 1 else "many"
    return {"outcome": outcome, **rows, "activeGroups": [group["groupId"] for group in groups],
            **(host.evidence_required(missing) if missing else {})}
