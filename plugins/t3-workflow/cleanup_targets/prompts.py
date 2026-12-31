"""The question which targets to delete, and the proof of its answer.

A prompt lives in the thread that asks it. Only two answers count: the tool result of a native choice, and a numbered reply
that a person wrote directly after the turn that shows the prompt.
"""
from datetime import datetime, timedelta, timezone
import re
from uuid import uuid4

from communication import human_evidence
from policy import cleanup_preferences as preferences
from policy.cleanup_preferences import TARGETS

from . import choice
from .store import PROMPTS, SELECTIONS, Damaged

LIFETIME = timedelta(hours=24)
LABELS = {"en": ["Delete the worktree", "Delete the local branch", "Delete the remote branch",
                 "Remember this selection and do not ask again"],
          "zh": ["删除 worktree", "删除本地分支", "删除远程分支", "记住本次选择，以后不再询问"]}
_TEXT = {
    "en": {"head": "Which targets may the cleanup delete? ({id})", "saved": " (saved)",
           "how": "Reply with the numbers, for example 1 2, or with 0 to delete nothing.",
           "global": "With 4 the selection is saved for all projects.",
           "project": "With 4 the selection is saved for this project.",
           None: "The saved settings are damaged, so 4 cannot be saved."},
    "zh": {"head": "清理时可以删除哪些目标？（{id}）", "saved": "（已保存）",
           "how": "请回复编号，例如 1 2；回复 0 表示什么都不删除。",
           "global": "选择 4 时，会保存为所有项目的设置。",
           "project": "选择 4 时，会保存为本项目的设置。",
           None: "已保存的设置已损坏，因此无法保存第 4 项。"},
}
_NUMBERS = re.compile(r"[1-4](?:[\s,，、]+[1-4])*")
_LISTED = re.compile(r"\s*\d+\s*[.)、]")


class Unanswered(ValueError):
    """An answer that seals nothing, with its reason."""

    def __init__(self, reason):
        super().__init__(reason)
        self.reason = reason


def _require(ok, reason):
    if not ok:
        raise Unanswered(reason)


def _now():
    return datetime.now(timezone.utc)


def _iso(at):
    return at.strftime("%Y-%m-%dT%H:%M:%S.") + f"{at.microsecond // 1000:03d}Z"


def _moment(text):
    return datetime.fromisoformat(text.removesuffix("Z") + "+00:00")


# ---- the question ----
def _render(language, prompt_id, prefill, scope):
    text, flags = _TEXT[language], [*(prefill[name] for name in TARGETS), prefill["remember"]]
    lines = [f"{number}. {label}{text['saved'] if flag else ''}"
             for number, (label, flag) in enumerate(zip(LABELS[language], flags), 1)]
    return "\n".join([text["head"].format(id=prompt_id), *lines, text["how"], text[scope]])


def ask(store, workflow, thread, subjects, view):
    """The saved choice, or a new prompt for these subjects. A thread has at most one live prompt."""
    profile = view["profiles"][workflow]
    known = choice.saved(profile, workflow)
    if known:
        return {"status": "saved", "choice": known, "preference": profile}
    values = profile["effective"] or {}
    prefill = {**{name: values.get(name, False) for name in TARGETS}, "remember": values.get(preferences.DONT_ASK, False)}
    # An invalid entry of the project hides the global one too, so it is the one to replace.
    scope = None if view["status"] != "ok" else (
        "project" if "project" in profile["invalid"] or profile["configured"]["project"] else "global")
    prompt_id, created = f"cleanup-prompt-{uuid4().hex[:12]}", _now()
    record = {"version": 1, "id": prompt_id, "workflow": workflow, "threadId": thread, "subjects": subjects,
              "state": "live", "destination": scope and {"scope": scope, "revision": view["revision"]},
              "text": {name: _render(name, prompt_id, prefill, scope) for name in LABELS},
              "createdAt": _iso(created), "expiresAt": _iso(created + LIFETIME)}
    with store.lock(PROMPTS):
        for name in store.names(PROMPTS):
            try:
                other = store.read(PROMPTS, name)
            except Damaged:
                continue        # It answers no question any more.
            if other["threadId"] == thread and other["state"] == "live":
                store.write(PROMPTS, name, {**other, "state": "superseded"})
        store.write(PROMPTS, prompt_id, record)
    return {"status": "prompt", "promptId": prompt_id, "subjects": subjects, "labels": LABELS, "text": record["text"],
            "prefill": prefill, "destination": record["destination"], "preference": profile,
            "expiresAt": record["expiresAt"]}


# ---- a native choice ----
_NATIVE = {"channel": str, "promptId": str, "threadId": str, "question": str, "options": list, "selected": list,
           "answered": bool}


def _native(answer, record):
    """The numbers of a structured choice of the host."""
    _require(answer.keys() == _NATIVE.keys() and all(type(answer[name]) is kind for name, kind in _NATIVE.items()),
             "answer_unreadable")
    _require(answer["threadId"] == record["threadId"], "thread_mismatch")
    options, selected = answer["options"], answer["selected"]
    _require(answer["promptId"] == record["id"] and record["id"] in answer["question"] and options in LABELS.values(),
             "options_mismatch")
    _require(answer["answered"], "answer_missing")
    _require(all(isinstance(item, str) and item in options for item in selected)
             and len(set(selected)) == len(selected), "answer_unclear")
    return {options.index(item) + 1 for item in selected}, None


# ---- a numbered reply ----
def _runs(messages):
    """The assistant messages by run, in the order of the runs."""
    runs = {}
    for item in messages.items:
        if item["type"] == "assistant_message":
            runs.setdefault(item.get("runId"), []).append(item)
    return runs


def _without(lines, text):
    """The lines around one showing of `text`, or None when it is not there as whole consecutive lines."""
    wanted = text.split("\n")
    for start in range(len(lines) - len(wanted) + 1):
        if [line.rstrip() for line in lines[start:start + len(wanted)]] == wanted:
            return lines[:start] + lines[start + len(wanted):]
    return None


def _prompt_turn(messages, record):
    """The run that shows the prompt last, and nothing else that a bare number could answer."""
    for run, items in reversed(list(_runs(messages).items())):
        lines = "\n".join(map(human_evidence.text_of, items)).split("\n")
        rest = next(filter(lambda found: found is not None, (_without(lines, text) for text in record["text"].values())),
                    None)
        if run is None or rest is None:
            continue
        # An item that the pages do not show can ask something else in the same turn.
        _require(messages.holds_start_of(run) and not human_evidence.is_cut(items), "prompt_not_shown")
        # The same prompt in the other language asks the same.
        for text in record["text"].values():
            found = _without(rest, text)
            rest = rest if found is None else found
        _require(not any("?" in line or "？" in line or _LISTED.match(line) for line in rest), "prompt_not_alone")
        return run, items
    raise Unanswered("prompt_not_shown")


def _numbered(answer, record):
    """The numbers of the reply to the prompt turn, with the message that holds them."""
    _require(answer.keys() == {"channel", "pages"}, "answer_unreadable")
    pages = answer["pages"]
    heads = [page.get("thread") if isinstance(page, dict) else None for page in pages] if isinstance(pages, list) else []
    _require(not any(isinstance(head, dict) and head.get("threadId") not in (None, record["threadId"])
                     for head in heads), "thread_mismatch")
    try:
        messages = human_evidence.parse(pages, record["threadId"])
    except (ValueError, TypeError, AttributeError, KeyError, RecursionError):
        raise Unanswered("answer_unreadable") from None
    run, shown = _prompt_turn(messages, record)
    after = [item for item in messages.items if item["position"] > shown[-1]["position"]]
    replies = [item for item in after if item["type"] == "user_message"]
    _require(replies, "answer_missing")
    reply = replies[0]
    between = [item for item in after if item["position"] < reply["position"] and item["type"] == "assistant_message"]
    # A message in the middle of the prompt turn was written before the prompt was complete.
    inside = [item for item in messages.items if item["type"] == "user_message"
              and item["position"] > shown[0]["position"]
              and (item.get("runId") == run or item["position"] < shown[-1]["position"])]
    _require(len(replies) == 1 and not between and not inside, "answer_not_next")
    _require(not human_evidence.is_cut([reply]), "answer_cut")
    failure = human_evidence.human_failure(messages, reply)
    _require(failure is None, "answer_queued" if failure == "confirmation_queued" else "answer_not_human")
    text = human_evidence.text_of(reply).strip()
    if text == "0":
        return set(), reply["messageId"]
    _require(_NUMBERS.fullmatch(text), "answer_unclear")
    numbers = re.findall("[1-4]", text)
    _require(len(set(numbers)) == len(numbers), "answer_unclear")
    return set(map(int, numbers)), reply["messageId"]


CHANNELS = {"native": _native, "numbered": _numbered}


# ---- the sealed selection ----
def _live(store, prompt_id, thread):
    try:
        record = store.read(PROMPTS, prompt_id)
    except Damaged:
        record = None
    _require(record is not None, "prompt_unknown")
    _require(record["threadId"] == thread, "thread_mismatch")
    _require(record["state"] == "live", f"prompt_{record['state']}")
    _require(_now() < _moment(record["expiresAt"]), "prompt_expired")
    return record


def _is_used(store, thread, message):
    for name in store.names(SELECTIONS):
        try:
            other = store.read(SELECTIONS, name)
        except Damaged:
            return True         # It could have used this very message.
        if (other["threadId"], other["messageId"]) == (thread, message):
            return True
    return False


def seal(store, prompt_id, thread, answer):
    """Check the answer and store the selection. A refused answer leaves a live prompt live."""
    try:
        with store.lock(PROMPTS):
            record = _live(store, prompt_id, thread)
            channel = answer.get("channel") if isinstance(answer, dict) else None
            _require(isinstance(channel, str) and channel in CHANNELS, "answer_unreadable")
            numbers, message = CHANNELS[channel](answer, record)
            targets = {name: number in numbers for number, name in enumerate(TARGETS, 1)}
            selection = {"version": 1, "id": f"cleanup-selection-{uuid4().hex[:12]}", "workflow": record["workflow"],
                         "threadId": thread, "promptId": prompt_id, "messageId": message, "channel": channel,
                         "subjects": record["subjects"], "targets": targets, "remember": 4 in numbers,
                         "sealedAt": _iso(_now())}
            selection.update(digest=choice.sealed_digest(selection), consumed={})
            with store.lock(SELECTIONS):
                _require(message is None or not _is_used(store, thread, message), "answer_used")
                # An end between the two writes loses the answer, so the user is asked again.
                store.write(PROMPTS, prompt_id, {**record, "state": "answered"})
                store.write(SELECTIONS, selection["id"], selection)
    except Unanswered as exc:
        return {"status": "refused", "promptId": prompt_id, "reason": exc.reason}
    destination = record["destination"] if selection["remember"] else None
    return {"status": "sealed", "promptId": prompt_id, "selectionId": selection["id"], "targets": targets,
            "remember": selection["remember"], "choice": choice.selected(selection, record["workflow"]),
            "save": destination and {
                "scope": destination["scope"], "profile": record["workflow"], "revision": destination["revision"],
                "value": {**targets, preferences.DONT_ASK: True}}}
