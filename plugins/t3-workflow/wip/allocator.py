"""Pure rules over the registry: FIFO tickets, offers, leases, ends and the recovery registration.

Nothing here reads a file, a clock or a preference. The caller holds the registry lock and publishes the result.
"""
from copy import deepcopy
from uuid import uuid4

from .origins import project_key
from .storage import task_of

OFFER_SECONDS = 10 * 60
DEFER_LIMIT = 4 * 60 * 60
TICK_SECONDS = 15 * 60
STALE_SECONDS = 45 * 60
IDLE, ARMING, ARMED, STALE, UNAVAILABLE = "idle", "arming", "armed", "stale", "unavailable"


def new_id(prefix):
    return f"{prefix}-{uuid4().hex[:16]}"


# ---- the recovery registration ----
def registration(registry, now):
    recovery = registry["recovery"]
    if recovery["armId"] is None:
        return IDLE
    if recovery["unavailable"]:
        # Another host may have the tools, so the mark is not for ever.
        return STALE if now - (recovery["createdAt"] or 0) > STALE_SECONDS else UNAVAILABLE
    if recovery["confirmedAt"] is None:
        return ARMING
    return STALE if now - max(recovery["confirmedAt"], recovery["tickAt"] or 0) > STALE_SECONDS else ARMED


def ensure_arm(registry, now):
    """A waiting transition always has a registration, and a silent schedule is replaced by a new ID."""
    if registration(registry, now) in (IDLE, STALE):
        registry["recovery"] = {"armId": new_id("arm"), "createdAt": now, "confirmedAt": None, "tickAt": None,
                                "unavailable": False}


def mark_unavailable(registry, now):
    """The host of the caller has no schedule tools."""
    ensure_arm(registry, now)
    if not registry["recovery"]["unavailable"]:  # A repeated report does not extend the mark.
        registry["recovery"].update(unavailable=True, createdAt=now)


def confirm_arm(registry, arm_id, now, *, tick=False):
    recovery = registry["recovery"]
    if arm_id is None or recovery["armId"] != arm_id:
        return False
    recovery.update(confirmedAt=recovery["confirmedAt"] or now, unavailable=False)
    if tick:
        recovery["tickAt"] = now
    elif registration(registry, now) == STALE:
        recovery["confirmedAt"] = now
    return True


def has_obligation(registry):
    """Whether a waiting transition, an undelivered wake or an unconfirmed reservation needs the schedule (I-10)."""
    return bool(registry["tickets"] or registry["wakes"]
                or any(row["state"] == "reserved" or any(item["pending"] for item in row["commands"])
                       for row in registry["leases"]))


def retire(registry):
    """The ID whose schedules may be deleted now, or None. The registry forgets it before the host does."""
    arm_id = registry["recovery"]["armId"]
    if arm_id is not None:
        registry["recovery"].update(armId=None, createdAt=None, confirmedAt=None, tickAt=None, unavailable=False)
    return arm_id


def end_wait(registry):
    """The last step of a change: the unavailable mark ends with the wait it was made for."""
    if registry["recovery"]["unavailable"] and not has_obligation(registry):
        retire(registry)


# ---- capacity ----
class Usage:
    """Leases and offers against both ceilings. A ceiling of 0 or None is none.

    Rows name the Git common directory of their project, `limits` its key in the preferences.
    """

    def __init__(self, registry, limits):
        self.limit, self.projects = limits
        self.leases, self.offers = {}, {}
        for row in registry["leases"]:
            self.add(row["project"], self.leases)
        for row in registry["tickets"]:
            if row["offer"]:
                self.add(row["project"], self.offers)

    @staticmethod
    def add(project, rows, count=1):
        rows[project] = rows.get(project, 0) + count

    def ceiling(self, project):
        return self.projects.get(project_key(project))

    def used(self, project=None):
        return sum(rows.get(project, 0) if project else sum(rows.values()) for rows in (self.leases, self.offers))

    def blocked(self, project):
        """Why no further run of this project fits, or None."""
        for limit, scope, reason in ((self.limit, None, "global_full"), (self.ceiling(project), project, "project_full")):
            if limit and self.used(scope) >= limit:
                running = self.leases.get(project, 0) if scope else sum(self.leases.values())
                return reason if running >= limit else "older_ticket"
        return None

    def over(self, project):
        limits = ((self.limit, self.used()), (self.ceiling(project), self.used(project)))
        return any(limit and used > limit for limit, used in limits)


# ---- lookups ----
def find_lease(registry, admission_id):
    return next((row for row in registry["leases"] if row["admissionId"] == admission_id), None)


def lease_of(registry, origin):
    key = task_of({"origin": origin})
    return next((row for row in registry["leases"] if task_of(row) == key), None)


def find_ticket(registry, ticket_id):
    return next((row for row in registry["tickets"] if row["ticketId"] == ticket_id), None)


def ticket_of(registry, origin):
    key = task_of({"origin": origin})
    return next((row for row in registry["tickets"] if task_of(row) == key), None)


def ordered(registry):
    return sorted(registry["tickets"], key=lambda row: row["sequence"])


def position(registry, ticket):
    return 1 + sum(row["sequence"] < ticket["sequence"] for row in registry["tickets"])


def ended_of(registry, admission_id):
    return next((row for row in registry["ended"] if row["admissionId"] == admission_id), None)


# ---- tickets and offers ----
def _sequence(registry):
    registry["sequence"] += 1
    return registry["sequence"]


def make_ticket(registry, work, now):
    """`work` holds origin, project, mode, operation, stage and ref."""
    return {**deepcopy(work), "ticketId": new_id("ticket"), "sequence": _sequence(registry), "offer": None, "createdAt": now,
            "deferUntil": 0, "deferrals": 0, "unanswered": 0, "escalate": None, "unreachable": False}


def request_ticket(registry, work, now):
    """The ticket of a repeated or new request. A newer key of the same task takes over the place (I-3)."""
    ticket = ticket_of(registry, work["origin"])
    if ticket is None:
        ticket = make_ticket(registry, work, now)
        registry["tickets"].append(ticket)
        return ticket
    ticket.update(deepcopy(work))
    ticket.update(deferUntil=0, deferrals=0, unanswered=0, escalate=None, unreachable=False)
    if ticket["offer"] and now >= ticket["offer"]["at"] + OFFER_SECONDS:
        withdraw(registry, ticket)
    return ticket


def withdraw(registry, ticket):
    if ticket["offer"]:
        offer = ticket["offer"]["offerId"]
        ticket["offer"] = None
        registry["wakes"] = [row for row in registry["wakes"] if row.get("offerId") != offer]


def drop_ticket(registry, ticket):
    withdraw(registry, ticket)
    registry["tickets"].remove(ticket)


def _expire(registry, now):
    for ticket in registry["tickets"]:
        offer = ticket["offer"]
        if not offer or now < offer["at"] + OFFER_SECONDS:
            continue
        wake = next((row for row in registry["wakes"] if row.get("offerId") == offer["offerId"]), None)
        is_delivered = bool(wake and wake["ackedBy"])
        if wake and wake["kind"] == "attention":
            ticket["unreachable"] = not is_delivered
        elif not is_delivered:
            ticket["escalate"] = "wake_undelivered"
        else:
            ticket["unanswered"] += 1
            if ticket["unanswered"] >= 2:
                ticket["escalate"] = "offer_unanswered"
        withdraw(registry, ticket)
        ticket["deferUntil"] = now + min(OFFER_SECONDS * 2 ** min(ticket["deferrals"], 10), DEFER_LIMIT)
        ticket["deferrals"] += 1


def _offer(registry, ticket, now):
    ticket["offer"] = {"offerId": new_id("offer"), "at": now}
    kind = "attention" if ticket["escalate"] else "offer"
    registry["wakes"].append({
        "wakeId": new_id("wake"), "kind": kind, "reason": ticket["escalate"], "offerId": ticket["offer"]["offerId"],
        "ticketId": ticket["ticketId"], "admissionId": None, "origin": deepcopy(ticket["origin"]), "ackedBy": None})


def attention(registry, lease, now):
    """Tell the owner's lead once per long interval that a finished run was never consumed."""
    if (now - lease["attentionAt"] < DEFER_LIMIT
            or any(row["admissionId"] == lease["admissionId"] for row in registry["wakes"])):
        return
    lease["attentionAt"] = now
    registry["wakes"].append({
        "wakeId": new_id("wake"), "kind": "attention", "reason": "receipt_unconsumed", "offerId": None, "ticketId": None,
        "admissionId": lease["admissionId"], "origin": deepcopy(lease["origin"]), "ackedBy": None})


def acknowledge(registry, wake_id, target):
    wake = next((row for row in registry["wakes"] if row["wakeId"] == wake_id), None)
    if wake is None:
        return
    if wake["offerId"] is None:
        registry["wakes"].remove(wake)
    else:
        wake["ackedBy"] = target


def allocate(registry, limits, now, claim=None):
    """Withdraw what is not used and give free places to the oldest eligible tickets (I-2).

    `claim` is the ticket of the caller. It is turned into a lease by the caller when this returns True. No place that
    an older ticket could take is given to it.
    """
    _expire(registry, now)
    usage = Usage(registry, limits)
    # A lowered ceiling takes back the youngest offers. Nothing was sent for them.
    for ticket in reversed(ordered(registry)):
        if ticket["offer"] and usage.over(ticket["project"]):
            withdraw(registry, ticket)
            usage.add(ticket["project"], usage.offers, -1)
    is_admitted = False
    for ticket in ordered(registry):
        is_claim = ticket is claim
        if not ticket["offer"]:
            if not is_claim and now < ticket["deferUntil"] or usage.blocked(ticket["project"]):
                continue
            usage.add(ticket["project"], usage.offers)
            if not is_claim:
                _offer(registry, ticket, now)
        is_admitted = is_admitted or is_claim
    for lease in registry["leases"]:
        lease["excess"] = lease["excess"] and usage.over(lease["project"])
    return is_admitted


# ---- leases ----
def _lease(registry, work, *, admission_id, sequence, state, request, commands, ticket, now):
    return {**deepcopy({name: work[name] for name in ("origin", "project", "mode", "operation", "stage", "ref")}),
            "admissionId": admission_id, "revision": 1, "generation": registry["generation"], "sequence": sequence,
            "state": state, "request": request, "threadId": None, "runId": None, "commands": commands, "suspect": False,
            "orphan": False, "excess": False, "reservedAt": now, "attentionAt": 0, "ticket": ticket}


def reserve(registry, ticket, now, *, request, commands, waited):
    """Turn the claimed ticket into a counted reservation, which keeps the ticket until its origin is committed."""
    drop_ticket(registry, ticket)
    lease = _lease(registry, ticket, admission_id=new_id("wip"), sequence=ticket["sequence"], state="reserved",
                   request=request, commands=commands, ticket={**ticket, "waited": waited}, now=now)
    registry["leases"].append(lease)
    return lease


def reuse(lease, work, *, request, commands, now):
    """The same place for the next request of a reservation that was never sent."""
    lease.update(deepcopy({name: work[name] for name in ("origin", "project", "mode", "operation", "stage", "ref")}))
    lease.update(revision=lease["revision"] + 1, request=request, commands=commands, reservedAt=now, runId=None)
    if lease["ticket"]:
        lease["ticket"].update(deepcopy(work))


def confirm(lease):
    lease.update(state="active", ticket=None)
    for item in lease["commands"]:
        item["pending"] = False


def recount(registry, work, limits, now, *, admission_id, request, commands):
    """Count a request again that may already run, also above the ceiling (I-11)."""
    old = lease_of(registry, work["origin"])
    if old:
        release(registry, old)
    ticket = ticket_of(registry, work["origin"])
    if ticket:
        drop_ticket(registry, ticket)
    lease = _lease(registry, work, admission_id=admission_id, sequence=_sequence(registry), state="active", request=request,
                   commands=commands, ticket=None, now=now)
    registry["leases"].append(lease)
    lease["excess"] = limits is not None and Usage(registry, limits).over(lease["project"])
    return lease


def release(registry, lease, *, observed=False):
    """End a lease. An end that only an observation proves is kept, so that no later step counts it again."""
    registry["leases"].remove(lease)
    registry["wakes"] = [row for row in registry["wakes"] if row["admissionId"] != lease["admissionId"]]
    if observed:
        registry["ended"].append({"admissionId": lease["admissionId"], "origin": deepcopy(lease["origin"]),
                                  "request": lease["request"], "commands": [row["commandId"] for row in lease["commands"]]})


def give_back(registry, lease):
    """A provably unsent reservation returns to its ticket with key and sequence."""
    release(registry, lease)
    if lease["ticket"] and ticket_of(registry, lease["origin"]) is None:
        ticket = {name: value for name, value in lease["ticket"].items() if name != "waited"}
        registry["tickets"].append({**ticket, "offer": None, "deferUntil": 0})
