"""`place`, `stage` and `pin`, with the single rule for leaving a sidebar group (design section 5.3)."""
from dataclasses import dataclass

from . import layout, observations, records

BACKGROUND = layout.BACKGROUND_GROUP["id"]
# The listing speaks against every call for the thread. A missing listing does not.
_NO_CALL = ("thread_not_listed", "listing_conflict", "already_archived")


def _shown_row(listings, key):
    """The row of a thread that can still be moved or pinned, or (None, why not)."""
    row, code = listings.lookup(key)
    return (None, "already_archived") if row and row["archived"] else (row, code)


def stays(index, listings, key):
    """A member that keeps a sidebar group alive: a recorded Coordinator or an unrecorded thread."""
    if listings.lookup(key)[1] or index.conflicting(key):
        return False
    kinds = index.kinds(key)
    return not kinds or bool(kinds & records.COORDINATORS)


def staying_member(index, listings, key, group, launched_by=None):
    """The best member that lets a Dispatcher or Worker leave, or None."""
    environment, _thread = key
    launcher = (environment, launched_by)
    found = [m for m in listings.members(environment, group) if m != key
             and (stays(index, listings, m) or m == launcher and not listings.lookup(m)[1])]
    # Coordinators first, so that a plan names the member that a reader expects.
    return min(found, key=lambda m: (m != launcher, not index.kinds(m), m), default=None)


def member_problem(index, listings, key):
    """Why the user cannot confirm a group that holds this member, or None."""
    row, code = listings.lookup(key)
    if code:
        return code
    if not index.kinds(key):
        return "unrelated_member"
    if index.damaged(key):
        return "records_unreadable"
    if index.label(key) is None:
        return "role_conflict"
    return "subagent" if is_subagent(row) else None


def is_subagent(row):
    return row["relationshipToParent"] not in (None, "", "fork")


@dataclass
class Confirmation:
    """The user's agreement to empty one sidebar group, checked again against fresh evidence."""
    group: str
    plan: object
    inventories: list

    def allows(self, index, listings, environment, group):
        if group != self.group or not observations.coverage(self.inventories, listings)["complete"]:
            return False
        agreed = self._agreed(environment)
        return agreed is not None and all(
            key[1] in agreed and member_problem(index, listings, key) is None
            for key in listings.members(environment, group))

    def _agreed(self, environment):
        for entry in self.plan["confirm"] if self.plan else ():
            if entry["groupId"] == self.group and entry["environmentId"] == environment:
                return {member["threadId"] for member in entry["members"]}
        return None


def parse_plan(data):
    """Check the parts of a saved `tidy` output that a later command relies on."""
    def objects(value, *names):
        return isinstance(value, list) and all(
            isinstance(x, dict) and all(observations.is_text(x.get(n)) for n in names) for x in value)
    item = ("kind", "threadId", "environmentId")
    valid = (isinstance(data, dict) and type(data.get("version")) is int and data["version"] == 1
             and objects(data.get("items"), *item) and objects(data.get("confirm"), "groupId", "environmentId")
             and all(objects(e.get("members"), "threadId") and objects(e.get("items"), *item) for e in data["confirm"]))
    if not valid:
        raise ValueError("invalid tidy plan")
    return data


@dataclass
class Context:
    """Evidence of one command. `own` alone decides the thread's role. The others identify group members."""
    own: records.Repository
    others: list
    listings: observations.Listings
    confirmation: Confirmation = None

    def __post_init__(self):
        self.recorded = self.own.index
        self.everyone = records.Index([self.own, *self.others])

    def target_failures(self, key, group_id, wanted):
        """Reasons that stop every call for the thread itself."""
        reasons = []
        if self.own.unreadable:
            reasons.append("records_unreadable")
        if self.everyone.conflicting(key):
            reasons.append("role_conflict")
        if group_id is not None:
            if self.own.find(group_id) is None:
                reasons += [] if self.own.unreadable else ["unknown_group"]
            elif not self.recorded.of(key, *wanted, group_id=group_id):
                reasons.append("not_recorded")
        return reasons

    def leave(self, key, group, launched_by=None, *, coordinator):
        """Reasons why the thread may not leave this sidebar group. None of them means that it may."""
        if group == BACKGROUND:
            return []
        if self.confirmation:
            # A failed confirmation also voids a member that stays: the user agreed to another member list.
            allowed = self.confirmation.allows(self.everyone, self.listings, key[0], group)
            return [] if allowed else ["confirmation_invalid", "cannot_leave_group"]
        if not coordinator and staying_member(self.everyone, self.listings, key, group, launched_by):
            return []
        return ["cannot_leave_group"]


def stage(thread):
    return {"calls": [layout.group(thread)], "reasons": []}


def place(context, key, group_id=None, launched_by=None):
    environment, thread = key
    reasons = context.target_failures(key, group_id, records.DISPATCHERS | records.WORKERS)
    if context.recorded.kinds(key) & records.COORDINATORS:
        reasons.append("recorded_coordinator")
    row, code = _shown_row(context.listings, key)
    if reasons or code in _NO_CALL:
        return {"calls": [], "reasons": reasons + ([code] if code else [])}
    join = layout.group(thread, environment)
    if code:
        # The host refuses this call when the thread is in another group, so it is safe without a listing.
        return {"calls": [join], "reasons": [code] + (["confirmation_invalid"] if context.confirmation else [])}
    group = observations.group_id(row)
    if group == BACKGROUND:
        return {"calls": [], "reasons": ["already_placed"]}
    if group is None:
        return {"calls": [join], "reasons": []}
    refused = context.leave(key, group, launched_by, coordinator=False)
    return {"calls": [] if refused else [layout.ungroup(thread, environment), join], "reasons": refused}


def _leads_now(context, key, group_id):
    """False for a former lead or the lead of a closed group. An unrecorded thread is a legacy Coordinator."""
    if group_id is not None:
        return bool(context.recorded.of(key, records.LEAD, group_id=group_id))
    kinds = context.recorded.kinds(key)
    return not kinds & records.COORDINATORS or bool(kinds & {records.LEAD, records.LEGACY})


def pin(context, thread, group_id=None):
    key = (layout.LOCAL, thread)
    reasons = context.target_failures(key, group_id, records.COORDINATORS - {records.LEGACY})
    kinds = context.recorded.kinds(key)
    # An orphan flow record names a Worker too, but it never outweighs a Coordinator role.
    if kinds & (records.DISPATCHERS | records.WORKERS) or kinds == {records.ORPHAN}:
        reasons.append("recorded_background_role")
    row, code = _shown_row(context.listings, key)
    if reasons or code in _NO_CALL:
        return {"calls": [], "reasons": reasons + ([code] if code else [])}
    group = observations.group_id(row) if row else None
    if not _leads_now(context, key, group_id):
        calls = [layout.ungroup(thread)] if group == BACKGROUND else []
        return {"calls": calls, "reasons": ["not_active_lead"] + ([code] if code else [])}
    calls, reasons = [], [code] if code else []
    if code and context.confirmation:
        reasons.append("confirmation_invalid")
    if group is not None:
        refused = context.leave(key, group, coordinator=True)
        reasons += refused
        calls += [] if refused else [layout.ungroup(thread)]
    if row is None or row["pinned"] is not True:
        calls.append(layout.organize("pin", thread))
    return {"calls": calls, "reasons": reasons if calls or reasons else ["already_placed"]}
