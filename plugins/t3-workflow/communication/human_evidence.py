"""Message pages of one thread, and the proof that a person wrote a message in the app.

The retirement confirms with it, and the choice of cleanup targets accepts a numbered reply with it.
"""
from dataclasses import dataclass
import re

from . import host_response
from .contracts import require

_ORDINAL = re.compile(r"ordinal:(\d+)$")
SCHEDULED = "scheduled-task-message:"


def ordinal(run_id):
    """The number at the end of a run ID, or None."""
    found = _ORDINAL.search(run_id) if isinstance(run_id, str) else None
    return int(found.group(1)) if found else None


def is_cut(items):
    """Whether a text is not proven to be complete. `parse` has set the flag of each item."""
    return any(item.get("textTruncated") is not False for item in items)


@dataclass
class Messages:
    """The items of a read, or of its part after a bound, oldest first."""
    thread: str
    items: list
    runs: dict
    whole: bool      # nothing that belongs here precedes the oldest item

    def _part(self, start, reached):
        return Messages(self.thread, self.items[start:], self.runs, self.whole or reached)

    def after(self, position):
        """The part after this position, or everything without one."""
        if position is None:
            return self
        start = next((i for i, item in enumerate(self.items) if item["position"] > position), len(self.items))
        return self._part(start, start > 0)

    def _from(self, first):
        """The part from run number `first` onward. An item without a run says nothing about the runs before it."""
        numbers = [ordinal(item.get("runId")) for item in self.items]
        start = next((i for i, number in enumerate(numbers) if (number or 0) >= first), len(numbers))
        return self._part(start, any(number is not None for number in numbers[:start]))

    def from_run(self, run_id):
        return self._from(ordinal(run_id) or 0)

    def after_run(self, run_id):
        """All items after this run, or None when the read may miss some or a text is cut."""
        last = ordinal(run_id) if run_id else 0
        part = None if last is None else self._from(last + 1)
        return part.items if part and part.whole and not is_cut(part.items) else None

    def holds_start_of(self, run_id):
        """Whether the read reaches back to the first item of this run."""
        first = ordinal(run_id)
        return self.whole or first is not None and any(
            (ordinal(item.get("runId")) or first) < first for item in self.items)


def parse(pages, thread):
    """Check the page chain. Raises ValueError for a broken one."""
    require(isinstance(pages, list) and pages, "no message page")
    items, runs, before = [], {}, None
    for number, page in enumerate(pages):
        require(isinstance(page, dict) and isinstance(page.get("items"), list), "invalid message page")
        head = page.get("thread")
        require(isinstance(head, dict) and head.get("threadId") == thread, "a message page of another thread")
        require(number or page.get("hasMore") is False, "the newest message page is missing")
        require(number == 0 or before is not None, "a message page after the oldest one")
        for item in page["items"]:
            require(isinstance(item, dict) and type(item.get("position")) is int
                    and isinstance(item.get("type"), str)
                    and isinstance(item.get("runId"), (str, type(None))), "invalid message item")
        positions = [item["position"] for item in page["items"]]
        require(all(a < b for a, b in zip(positions, positions[1:])) and (
            not positions or before is None or positions[-1] < before), "message pages overlap or are out of order")
        before = page.get("earlierPosition")
        # The host leaves the field out on the oldest page. A read with `afterPosition` never has it, so without the
        # field only position 0 proves the start of the thread.
        require(("earlierPosition" in page or positions[:1] == [0]) and (before is None or type(before) is int),
                "invalid earlierPosition")
        items = [host_response.message(item, thread) for item in page["items"]] + items
        for run in page.get("recentRuns") or []:
            require(isinstance(run, dict) and isinstance(run.get("runId"), str), "invalid run")
            runs.setdefault(run["runId"], run)
    return Messages(thread, items, runs, before is None)


def text_of(item):
    return item["text"] if isinstance(item.get("text"), str) else ""


def is_from_user(item):
    """Whether the message carries the user's name. A scheduled prompt says nothing about what the user wants now."""
    return (item["type"] == "user_message" and item.get("createdBy") == "user"
            and not str(item.get("messageId")).startswith(SCHEDULED))


def human_failure(messages, item):
    """Why this message does not count as written by a human just now, or None."""
    human = (item["type"] == "user_message" and host_response.is_local(item, messages.thread)
             and item.get("createdBy") == "user" and item.get("creationSource") in ("web", "mobile")
             and item.get("senderThreadId") is None
             and isinstance(item.get("messageId"), str) and not item["messageId"].startswith(SCHEDULED))
    if not human:
        return "confirmation_not_human"
    # A queued message can be edited by an agent. T3 then sets a later time than the start of its run.
    started = messages.runs.get(item.get("runId"), {}).get("requestedAt")
    return None if started and started == item.get("updatedAt") else "confirmation_queued"
