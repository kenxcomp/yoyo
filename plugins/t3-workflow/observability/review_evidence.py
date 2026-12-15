"""One interpretation of native CR receipts for annotations and reporting."""
from collections import defaultdict
from typing import NamedTuple


def review_order(events):
    """A lost start preserves prior knowledge from the earliest surviving receipt."""
    starts = [e for e in events if e["kind"] == "cr_start"]
    first = starts[0] if len(starts) == 1 else min(events, key=lambda e: e["at"])
    return first["at"], first["round"]


def close_time(end):
    """A publication timestamp is only an upper bound on native closure."""
    closed = end.get("closed_ms")
    return closed if closed and closed <= end["at"] else None


class Route(NamedTuple):
    provider: str
    model: str
    effort: str
    scope: str
    purpose: str
    risk: str
    verified: bool
    version: str
    problem: str

    def could_match(self, other):
        """Missing dimensions cannot prove that a billed attempt was unrelated."""
        for field in ("provider", "model", "scope", "purpose", "risk", "problem", "version"):
            left, right = getattr(self, field), getattr(other, field)
            if field in ("risk", "problem") and "unknown" in (left, right):
                continue
            if left and right and left != right:
                return False
        return not (self.verified == other.verified and self.effort and other.effort
                    and self.effort != other.effort)


class Attempt(NamedTuple):
    slot: str
    number: int
    receipts: list
    candidates: set
    state: str
    dispatched: bool
    has_completion: bool

    @property
    def route(self):
        return next(iter(self.candidates))

    @property
    def team_receipts(self):
        if self.state != "ambiguous":
            return self.receipts
        # A single verified usage record still establishes team expenditure.
        usage = [e for e in self.receipts if e["kind"] == "cr_usage"]
        return usage if len(usage) == 1 else []


class Review:
    def __init__(self, events):
        self.rows = defaultdict(list)
        groups = defaultdict(list)
        for event in events:
            kind = event["kind"]
            self.rows[kind].append(event)
            if kind in ("cr_slot", "cr_usage"):
                groups[event["slot"], event["attempt"]].append(event)
        self.start = self.rows["cr_start"][0] if len(self.rows["cr_start"]) == 1 else None
        self.end = self.rows["cr_end"][0] if len(self.rows["cr_end"]) == 1 else None
        self.scope = events[0].get("scope", "") if events else ""
        self.slots = (self.start or {}).get("slots", [])
        self.attempts = [self._attempt(*key, rows) for key, rows in sorted(groups.items())]
        completed = defaultdict(list)
        for attempt in self.attempts:
            if attempt.has_completion and attempt.slot in self.slots:
                completed[attempt.slot].append(attempt)
        # A finding names a slot. Even a disputed completion competes for attribution.
        self.valid = {}
        for slot, results in completed.items():
            if len(results) == 1 and results[0].state == "completed":
                route = results[0].route
                # Anonymous reporters still represent independent slots.
                self.valid[slot] = route if route.provider and route.model else ("", slot)
        self.ambiguous_slots = len(completed) - len(self.valid)
        self.closed = bool(self.end and self.end["status"] in ("completed", "partial"))
        findings = self.rows["cr_finding"]
        self.intact = (self.closed and bool(self.valid) and self.end["findings"] == len(findings)
                       and all(e["slot"] in self.valid for e in findings))
        self.complete = (self.intact and self.end["status"] == "completed"
                         and len(self.valid) == len(self.slots)
                         and all(a.state != "ambiguous" for a in self.attempts))

    def route(self, event=None):
        e = event or {}
        start = self.start or {}
        return Route(e.get("provider", ""), e.get("model", ""), e.get("effort", ""),
                     self.scope, start.get("purpose", ""), start.get("risk", "unknown"),
                     e.get("kind") == "cr_usage" or e.get("verified", False),
                     e.get("version", ""), start.get("problem", "unknown"))

    def _attempt(self, slot, number, receipts):
        statuses = {e["status"] for e in receipts if e["kind"] == "cr_slot"}
        terminal = statuses - {"claimed", "dispatched"}
        # A usage receipt verifies the execution for this identity only.
        routes = {self.route(e) for e in receipts}
        verified = {(r.provider, r.model) for r in routes if r.verified}
        candidates = {r for r in routes if r.verified or (r.provider, r.model) not in verified}
        if len(candidates) != 1 or len(terminal) > 1 or (self.start and slot not in self.slots):
            state = "ambiguous"
        elif not statuses:
            state = "orphan_usage"
        else:
            state = next(iter(terminal), "incomplete")
        return Attempt(slot, number, receipts, candidates, state, "dispatched" in statuses,
                       "completed" in terminal)
