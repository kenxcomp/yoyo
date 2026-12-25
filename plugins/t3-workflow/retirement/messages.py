"""Message pages of one thread, and the proof that a human wrote a message (contract section 6)."""
from dataclasses import dataclass
import re

from communication.contracts import require

_ORDINAL = re.compile(r"ordinal:(\d+)$")
SCHEDULED = "scheduled-task-message:"


def ordinal(run_id):
    """The number at the end of a run ID, or None."""
    found = _ORDINAL.search(run_id) if isinstance(run_id, str) else None
    return int(found.group(1)) if found else None


@dataclass
class Messages:
    """All items of the read, oldest first."""
    thread: str
    items: list
    runs: dict
    whole: bool      # nothing precedes the oldest item

    def since(self, keep):
        """Items from the first one that `keep` accepts, or None when the read may miss some or a text is cut.

        The read reaches far enough when it holds an item before the window or the start of the thread.
        """
        start = next((i for i, item in enumerate(self.items) if keep(item)), len(self.items))
        window = self.items[start:]
        if start == 0 and not self.whole or any(item.get("textTruncated") is not False for item in window):
            return None
        return window

    def since_run(self, run_id):
        first = ordinal(run_id)
        return None if first is None else self.since(lambda item: (ordinal(item.get("runId")) or 0) >= first)

    def after_run(self, run_id):
        last = ordinal(run_id) if run_id else 0
        return None if last is None else self.since(lambda item: (ordinal(item.get("runId")) or 0) > last)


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
        require("earlierPosition" in page and (before is None or type(before) is int), "invalid earlierPosition")
        items = page["items"] + items
        for run in page.get("recentRuns") or []:
            require(isinstance(run, dict) and isinstance(run.get("runId"), str), "invalid run")
            runs.setdefault(run["runId"], run)
    return Messages(thread, items, runs, before is None)


def text_of(item):
    return item["text"] if isinstance(item.get("text"), str) else ""


def _is_code(item, code):
    return text_of(item).strip(" \t\r\n`") == code


def human_failure(messages, item):
    """Why this message does not count as written by a human just now, or None."""
    human = (item["type"] == "user_message" and item.get("visibility") == "local"
             and item.get("sourceThreadId") == messages.thread and item.get("createdBy") == "user"
             and item.get("creationSource") in ("web", "mobile") and item.get("senderThreadId") is None
             and isinstance(item.get("messageId"), str) and not item["messageId"].startswith(SCHEDULED))
    if not human:
        return "confirmation_not_human"
    # A queued message can be edited by an agent. T3 then sets a later time than the start of its run.
    started = messages.runs.get(item.get("runId"), {}).get("requestedAt")
    return None if started and started == item.get("updatedAt") else "confirmation_queued"


def confirmation(messages, code, active_run, used):
    """(message item, None) or (None, reason). `used` is the position of the message of an earlier confirmation."""
    window = messages.since(lambda item: _is_code(item, code))
    if not any(_is_code(item, code) for item in messages.items):
        window = messages.since_run(active_run) if active_run else messages.items if messages.whole else None
    if window is None:
        return None, "evidence_missing"
    found = [item for item in window if _is_code(item, code) and (used is None or item["position"] > used)]
    reason = "confirmation_missing"
    for item in reversed(found):
        failure = human_failure(messages, item)
        if failure is None:
            return item, None
        reason = failure if reason == "confirmation_missing" else reason
    return None, reason


def summary_reply(messages, issued_run, must_include, code):
    """The state of the final summary: `missing`, `hidden`, `silent`, `other` or `confirmed`."""
    window = messages.since_run(issued_run)
    if window is None:
        return "missing"
    shown, end = "", None
    for index, item in enumerate(window):
        if item["type"] != "user_message":
            shown += "\n" + text_of(item)
            if end is None and all(part in shown for part in must_include):
                end = index
    if end is None:
        return "hidden"
    # Milestones and other agent messages are expected. Whatever carries the user's name must be the code.
    replies = [item for item in window[end + 1:] if item["type"] == "user_message" and item.get("createdBy") == "user"]
    if not replies:
        return "silent"
    return "confirmed" if _is_code(replies[-1], code) and human_failure(messages, replies[-1]) is None else "other"


def marked_runs(messages, window, marker, sender):
    """Runs whose message from `sender` has the marker as a line of its own."""
    return list(dict.fromkeys(
        item.get("runId") for item in window if item["type"] == "user_message" and item.get("senderThreadId") == sender
        and marker in text_of(item).splitlines()))


def final_reply(window, run_id):
    texts = [text_of(item) for item in window if item.get("runId") == run_id and item["type"] == "assistant_message"]
    return texts[-1] if texts else None
