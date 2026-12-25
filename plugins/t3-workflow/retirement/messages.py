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

    def since(self, keep, before=lambda item: True):
        """Items from the first one that `keep` accepts, or None when the read may miss some or a text is cut.

        The read reaches far enough when it holds an item that `before` accepts ahead of the window, or the start of
        the thread.
        """
        start = next((i for i, item in enumerate(self.items) if keep(item)), len(self.items))
        window = self.items[start:]
        if (not self.whole and not any(before(item) for item in self.items[:start])
                or any(item.get("textTruncated") is not False for item in window)):
            return None
        return window

    def _from(self, first):
        """Items from run number `first` onward. An item without a run says nothing about the runs before it."""
        def number(item):
            return ordinal(item.get("runId"))
        return self.since(lambda item: (number(item) or 0) >= first, lambda item: number(item) is not None)

    def holds_start_of(self, run_id):
        """Whether the read reaches back to the first item of this run."""
        first = ordinal(run_id)
        return self.whole or first is not None and any(
            (ordinal(item.get("runId")) or first) < first for item in self.items)

    def since_run(self, run_id):
        first = ordinal(run_id)
        return None if first is None else self._from(first)

    def after_run(self, run_id):
        last = ordinal(run_id) if run_id else 0
        return None if last is None else self._from(last + 1)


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


def _is_from_user(item):
    """Whether the message carries the user's name. A scheduled prompt says nothing about what the user wants now."""
    return (item["type"] == "user_message" and item.get("createdBy") == "user"
            and not str(item.get("messageId")).startswith(SCHEDULED))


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
    # Whatever the user wrote last holds.
    ended = [item["position"] for item in window if _is_from_user(item) and not _is_code(item, code)]
    after = max([*ended, -1 if used is None else used])
    found = [item for item in window if _is_code(item, code) and item["position"] > after]
    reason = "confirmation_missing"
    for item in reversed(found):
        failure = human_failure(messages, item)
        if failure is None:
            return item, None
        reason = failure if reason == "confirmation_missing" else reason
    return None, reason


def _shown_until(items, texts):
    """The index of the message with which the thread has shown all `texts`, or None.

    The host can split a long text over several messages.
    """
    shown = ""
    for index, item in enumerate(items):
        if item["type"] == "assistant_message":
            shown += "\n" + text_of(item)
            if all(text in shown for text in texts):
                return index
    return None


def display_failure(messages, reply, code, texts):
    """Why no single run showed all `texts` of a plan with this `code` before the user's `reply`, or None."""
    runs = {}
    for item in messages.items:
        if item["type"] == "assistant_message" and item.get("runId") and item["position"] < reply["position"]:
            runs.setdefault(item["runId"], []).append(item)
    if any(_shown_until(items, texts) is not None for items in runs.values()):
        return None

    def is_cut(items):
        return any(item.get("textTruncated") is not False for item in items)
    showing = {run: items for run, items in runs.items() if any(code in text_of(item) for item in items)}
    if showing:
        unseen = any(is_cut(items) or not messages.holds_start_of(run) for run, items in showing.items())
    else:
        # Any part that was not read can be the showing itself.
        unseen = not messages.whole or any(map(is_cut, runs.values()))
    return "evidence_missing" if unseen else "plan_not_shown"


def summary_reply(messages, issued_run, must_include, code):
    """The state of the final summary: `missing`, `hidden`, `silent`, `other` or `confirmed`."""
    window = messages.since_run(issued_run)
    if window is None:
        return "missing"
    end = _shown_until(window, must_include)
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
