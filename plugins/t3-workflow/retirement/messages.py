"""Message pages of one thread, and the proof that a human wrote a message (contract section 6)."""
import re

from communication import host_response
from communication.human_evidence import (
    SCHEDULED, Messages, human_failure, is_cut, is_from_user, ordinal, parse, text_of,
)

__all__ = ["SCHEDULED", "Messages", "consent", "final_reply", "human_failure", "is_cut", "is_launched", "marked_runs",
           "ordinal", "parse", "summary_reply", "text_of"]


def _is_code(item, code):
    return text_of(item).strip(" \t\r\n`") == code


def _shows(shown, text):
    """Whether `text` stands there by itself. A longer number, name or path that contains it is another one."""
    return re.search(rf"(?<![\w/-]){re.escape(text)}(?![\w/-])", shown) is not None


def _showing(messages, texts):
    """(position, None) of the message with which one run has shown all `texts`, or (None, reason).

    The host can split a long text over several messages.
    """
    runs = {}
    for item in messages.items:
        if item["type"] == "assistant_message" and item.get("runId"):
            runs.setdefault(item["runId"], []).append(item)
    for items in reversed(list(runs.values())):
        shown = ""
        for item in items:
            shown += "\n" + text_of(item)
            if all(_shows(shown, text) for text in texts):
                return item["position"], None
    # Only the last run that shows a part of it can be the showing. Older cut texts would block every new attempt.
    parts = [run for run, items in runs.items() if any(_shows(text_of(item), text) for item in items for text in texts)]
    unseen = is_cut(runs[parts[-1]]) or not messages.holds_start_of(parts[-1]) if parts else not messages.whole
    return None, "evidence_missing" if unseen else "plan_not_shown"


def consent(messages, code, texts, run):
    """(message item, None) or (None, reason): the user's reply `code` to the run that showed all `texts`.

    `messages` begins after the bound of the question, and nothing before it counts. Only the last message of the user
    decides, so nothing falls back to an earlier reply. Without one the read must reach back to `run`.
    """
    last = next((i for i in reversed(range(len(messages.items))) if is_from_user(messages.items[i])), None)
    if last is not None:
        item = messages.items[last]
        if is_cut([item]):
            return None, "evidence_missing"
        if _is_code(item, code):
            before = Messages(messages.thread, messages.items[:last], messages.runs, messages.whole)
            reason = human_failure(messages, item) or _showing(before, texts)[1]
            return (None, reason) if reason else (item, None)
    since = messages.items[0 if last is None else last + 1:]
    if any(item["type"] == "user_message" and _is_code(item, code) for item in since):
        return None, "confirmation_not_human"
    unread = last is None and not messages.from_run(run).whole
    return None, "evidence_missing" if unread else "confirmation_missing"


def summary_reply(messages, issued_run, must_include, code):
    """The state of the final summary: `missing`, `hidden`, `silent`, `other` or `confirmed`."""
    part = messages.from_run(issued_run)
    _item, reason = consent(part, code, must_include, issued_run)
    if reason is None:
        return "confirmed"
    shown, hidden = _showing(part, must_include)
    if "evidence_missing" in (reason, hidden):
        return "missing"
    if hidden:
        return "hidden"
    return "other" if any(is_from_user(item) for item in part.after(shown).items) else "silent"


def marked_runs(messages, window, marker, sender):
    """Runs whose message from `sender` has the marker as a line of its own."""
    return list(dict.fromkeys(
        item.get("runId") for item in window if item["type"] == "user_message" and item.get("senderThreadId") == sender
        and marker in text_of(item).splitlines()))


def is_launched(messages, marker, sender):
    """Whether the first user message was written in this thread itself, by `sender` and with this marker line."""
    first = next((item for item in messages.items if item["type"] == "user_message"), None)
    return bool(first and host_response.is_local(first, messages.thread)
                and marked_runs(messages, [first], marker, sender))


def final_reply(window, run_id):
    texts = [text_of(item) for item in window if item.get("runId") == run_id and item["type"] == "assistant_message"]
    return texts[-1] if texts else None
