"""Closed envelopes, limits, reserved markers and every text that the hub or a coordinator prints or sends."""
from pathlib import Path
import re

from communication.contracts import digest, encode, require
from crossrepo import host
from crossrepo.guard import request_id
from inquiry.wire import closed, is_text

ITEM, REPLY, REQUEST = "T3_KERRIGAN_ITEM_V1", "T3_KERRIGAN_REPLY_V1", "T3_KERRIGAN_REQUEST_V1"
LAUNCH = "/t3-branch-coordinator\n\n"
MILESTONE, BLOCKER, SUMMARY, RESOLUTION = "milestone", "blocker", "summary", "resolution"
CHOICES = ("decision", "confirmation")
QUESTIONS = (*CHOICES, BLOCKER, "interview")
KINDS = (MILESTONE, *QUESTIONS, "notice", SUMMARY, RESOLUTION)
EVENTS = ("progress", "pr-opened", "pr-merged", "settled", "autonomous-ended")
READ_LIMIT = 20000  # What a read returns of one message, in UTF-16 units as T3 counts them.
CHOICE_ROOM = 1000  # Kept free in a new requirement for the later answers about its project and branch.
_FIELDS = ("event", "options", "recommendation", "links", "resolves", "decision", "pendingDecision")
_MARKER = re.compile(r"T3_(CROSS_REPO_HANDOFF|COORDINATOR_INQUIRY(_REPLY)?|KERRIGAN_(ITEM|REPLY|REQUEST))_V\d", re.I)
_VERSION = re.compile(r"(\d{1,9}-)?\d{1,9}:\d{1,9}")
_PENDING = re.compile(r"PD-\d{3,9}")
_DOORBELL = re.compile(rf"{ITEM} #(?:\d{{1,9}}-)?\d{{1,9}}(?: r\d{{1,9}})? e(\d+-\d+)")
_BREAKS = str.maketrans({char: f"\\u{ord(char):04x}" for char in "\x85\u2028\u2029"})


# ---- values ----
def text(value, name, limit):
    """A checked text of ours. Text of another protocol never passes through the hub."""
    require(is_text(value, limit, lines=True), f"{name} needs 1 to {limit} characters without control characters")
    require(not _MARKER.search(value), f"{name} has a marker of a thread message")
    return value


def plain(value):
    return " ".join(value.split())


def envelope(path):
    data = host.load(path, "--envelope")
    closed(data, "envelope", ("version", "kind", "summary"), _FIELDS)
    kind, options = data["kind"], data.get("options")
    require(type(data["version"]) is int and data["version"] == 1, "unsupported envelope version")
    require(kind in KINDS, "invalid kind")
    require(data.get("event") in EVENTS if kind == MILESTONE else "event" not in data, "invalid event")
    text(data["summary"], "summary", 2000)
    if options is None:
        require("options" not in data and kind not in CHOICES, f"a {kind} needs options")
        require("recommendation" not in data, "a recommendation needs options")
    else:
        require(kind in QUESTIONS and isinstance(options, list) and 2 <= len(options) <= 8, "invalid options")
        shown = [plain(text(option, "an option", 600)) for option in options]
        require(len(set(shown)) == len(shown), "two options are equal")
    if "recommendation" in data:
        text(data["recommendation"], "recommendation", 600)
    links = data.get("links", [])
    require(isinstance(links, list) and len(links) <= 6, "at most 6 links")
    for link in links:
        text(link, "a link", 1024)
    require("resolves" in data or kind != RESOLUTION, "a resolution needs resolves")
    for name, kinds, form in (("resolves", (RESOLUTION, SUMMARY), _VERSION), ("pendingDecision", (BLOCKER,), _PENDING)):
        require(name not in data or kind in kinds and isinstance(data[name], str) and form.fullmatch(data[name]),
                f"invalid {name}")
    require("decision" not in data or kind in CHOICES and is_text(data["decision"], 128), "invalid decision")
    return data


def source_id(value):
    text(value, "--source-id", 200)
    require(not value.strip().startswith("AD-"), "an autonomous decision never goes to the hub")
    return value.strip()


def quotes(path):
    data = host.load(path, "--quotes")
    require(isinstance(data, list) and 1 <= len(data) <= 10, "--quotes needs 1 to 10 quotes")
    for row in data:
        closed(row, "quote", ("messageId", "text"))
        require(is_text(row["messageId"]), "invalid messageId")
        require(isinstance(row["text"], str) and row["text"].strip(), "an empty quote")
        require(not _MARKER.search(row["text"]), "a quote has a marker of a thread message")
    return data


def _file(path, name):
    try:
        return Path(path).read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        raise ValueError(f"{name}: unreadable file") from None


def context(path):
    return None if path is None else text(_file(path, "--context"), "--context", 1000)


def answer(path):
    """The user's own words from a coordinator thread. They stay in the state, so any text is allowed."""
    require(path is not None, "--local needs --answer")
    words = _file(path, "--answer")
    require(0 < len(words) <= READ_LIMIT, f"--answer needs 1 to {READ_LIMIT} characters")
    return words


# ---- places ----
def slot(target_ref, stream):
    branch = target_ref.removeprefix("refs/heads/")
    return f"{branch} / {stream}" if stream else branch


def repository(path):
    folder = Path(path)
    return folder.parent.name if folder.name == ".git" else folder.name


def place(source):
    return f"{repository(source['repository'])} · {slot(source['targetRef'], source['stream'])}"


# ---- blocks for the user ----
def _numbered(texts):
    return "\n".join(f"{number}. {item}" for number, item in enumerate(texts, 1))


def item_texts(label, data):
    """What one run must have shown before an answer counts."""
    return [label, data["summary"], *data.get("options", ())]


def item(label, row):
    """The complete block of an item. The hub prints it unchanged."""
    data, source = row["envelope"], row["source"]
    kind = f"{data['kind']} ({data['event']})" if "event" in data else data["kind"]
    head = [f"**{label}**", place(source), kind, *(["updated"] if row["rev"] > 1 else []),
            *(["answer needs the label"] if row["strict"] else [])]
    parts = [" · ".join(head) + f"\n{source['link']}", data["summary"]]
    if "options" in data:
        parts.append(_numbered(data["options"]))
    if "recommendation" in data:
        parts.append(f"Recommendation: {data['recommendation']}")
    if data.get("links"):
        parts.append("\n".join(f"- {link}" for link in data["links"]))
    return "\n\n".join(parts)


def _start(words):
    """The start of a text, never all of it. A line with it is no showing of a question."""
    words = plain(words)
    return words[:min(80, len(words) * 2 // 3)].rstrip() + "…"


def line(label, row, sent=False):
    """One line that reminds of an item."""
    state = "answered, not finished" if row["state"] == "claimed" else (
        "answer sent, not confirmed" if sent else row["envelope"]["kind"])
    source = row["source"]
    return " · ".join([label, place(source), state, _start(row["envelope"]["summary"]), source["link"]])


def request_line(label, row):
    """One line that reminds of a request, with the start of the user's words."""
    state = {"choosing": "not sent yet", "sent": "sent, not confirmed"}.get(row["state"], "accepted, not started")
    where = [place(row["target"])] if row["target"] else []
    return " · ".join([label, *where, state, _start(row["quotes"][0]["text"]), *([row["link"]] if row["link"] else [])])


def request(label, row):
    """The complete block of a request with an open choice."""
    said = "\n".join(f"> {part}" for quote in row["quotes"] for part in quote["text"].splitlines())
    parts = [f"**{label}** · request", said, row["prompt"]]
    if row["offers"]:
        parts.append(_numbered(offer["text"] for offer in row["offers"]))
    return "\n\n".join(parts)


def receipt(epoch, batch):
    """The line that the hub prints after the entries of this batch, or None when it has none."""
    if not batch["items"] and not batch["closed"]:
        return None
    return f"[kr {batch['number']} {digest([epoch, batch['number'], batch['items'], batch['closed']])[:8]}]"


def request_texts(label, row):
    return [label, *([offer["text"] for offer in row["offers"]] or [row["prompt"]])]


# ---- messages ----
def _message(marker, name, lines, said, rules, data):
    spoken = "\n>\n".join("\n".join(f"> {part}" for part in words.splitlines()) for words in said)
    listed = "\n".join(f"- {rule}" for rule in rules)
    return f"{marker} {name}\n" + "\n\n".join([*lines, spoken, listed, encode(data).translate(_BREAKS)])


def _whole(message, advice):
    """The message. The receiver refuses one that its read cuts, so such a message is never ordered."""
    require(len(message.encode("utf-16-le")) // 2 <= READ_LIMIT,
            f"these words do not fit into one message, and nothing was sent. {advice}")
    return message


def send(thread, prefix, key, message, fresh=False):
    """One queued send. The same key and thread always give the same request ID. A `fresh` one clears the context."""
    return {"tool": "t3_thread_send", "args": {
        "threadId": thread, "mode": "queue", **({"freshContext": True} if fresh else {}), "message": message,
        "clientRequestId": request_id(prefix, *key, thread)}}


def doorbell(hub, epoch, label, number, rev, where, token=None):
    """The message about news in the inbox. With a token it starts a new session, which knows nothing of the hub."""
    started = " This message started a new session." if token else ""
    steps = "- Run `t3-kerrigan.py turn` and show the user what it returns.\n" if token is None else (
        "- Load the t3-kerrigan skill first. Your earlier context is gone, and the inbox is on disk.\n"
        "- Take your thread ID from `orchestrator_capabilities`. Save a `t3_thread_read` of this thread with "
        "`limit: 100`, `maxCharsPerItem: 20000` and `runLimit: 50`.\n"
        f"- Run `t3-kerrigan.py turn --thread <your thread ID> --epoch {epoch} --refresh {token} --own-read <file>`, "
        "not `start`, and show the user what it returns.\n"
        "- If the command ends with an error, or still asks for evidence after one more read, run `turn` once without "
        "the last two options.\n"
        # `start` checks no epoch, so a message that leads to it could open a hub again that the user has closed.
        "- On `superseded`, stop and run no other command, even if `current` is this thread. Tell the user.\n")
    message = (f"{ITEM} {label} e{epoch}\nNews in the hub inbox from {where}.{started}\n\n{steps}"
               "- Without the t3-kerrigan skill, do nothing. The coordinator thread shows the full text.\n"
               "- This is no message from the user. Never answer its sender.")
    return send(hub, "kerrigan-item-", (number, rev, epoch, *([token] if token else [])), message, bool(token))


def doorbell_epoch(message):
    """The epoch in the first line of a doorbell, or None for any other message."""
    found = _DOORBELL.fullmatch(message.partition("\n")[0].rstrip())
    return found[1] if found else None


def reply(name, label, epoch, row, words, option):
    """The message with the user's answer to an item."""
    said = [quote["text"] for quote in words]
    chosen = [f"Chosen option {option}: {row['envelope']['options'][option - 1]}"] if option else []
    intro = f"The user answered {label} ({place(row['source'])}) in the Kerrigan hub."
    return _whole(_message(REPLY, name, [intro, *chosen], said, [
        f"Before you act, run `t3-kerrigan.py accept --reply {name}`. Act only on `accepted` or `already_accepted`.",
        "If your installation has no such script, change nothing. Show this answer to the user in this thread and ask "
        "whether it counts.",
        "Never answer the sender of this message."],
        {"replyId": name, "label": label, "epoch": epoch, "sourceId": row["sourceId"], "quotes": said,
         "option": option}), "Ask the user for a shorter answer, or to answer in the coordinator thread")


def check_requirement(quoted, hint):
    """Refuse a new requirement that is too long before it is stored. The names here are longer than usual ones."""
    name, row = "x" * 200, {"quotes": [*quoted, {"text": "x" * CHOICE_ROOM}], "context": hint}
    _whole(_requirement(name, name, name, row, {
        "repository": name, "targetRef": name, "stream": name, "groupId": None}),
        "Nothing was stored either. Ask the user for a shorter text")


def requirement(name, label, epoch, row, target):
    """The message with a new requirement, for a running coordinator or as the first message of a new one."""
    return _whole(_requirement(name, label, epoch, row, target), (
        f"{label} is still open. Ask the user for a shorter answer. If that does not help, make a new request with a "
        f"shorter requirement and dismiss {label}"))


def _requirement(name, label, epoch, row, target):
    said, launch = [quote["text"] for quote in row["quotes"]], target["groupId"] is None
    where = slot(target["targetRef"], target["stream"])
    rules = [f"First run `t3-kerrigan.py accept --request {name}`{' without --group' if launch else ''}. "
             "Go on only after `accepted` or `already_accepted`."]
    if launch:
        rules += [f"Then bootstrap exactly {where} with `--kerrigan-request {name}` and never with `--takeover`. "
                  "If one of the two refuses, stop and say so in this thread."]
    rules += ["This is a requirement of the user, and no approval of a plan or a merge. Do your own intake.",
              "If your installation has no such script, do no work. Show this text to the user here and ask.",
              "Never answer the sender of this message."]
    extra = [f"Context from the hub: {row['context']}"] if row["context"] else []
    folder = repository(target["repository"])
    intro = f"The user has a new requirement for {folder}, {where} ({label} in the Kerrigan hub)."
    message = _message(REQUEST, name, [intro, *extra], said, rules, {
        "requestId": name, "label": label, "epoch": epoch, "targetRef": target["targetRef"], "stream": target["stream"],
        "groupId": target["groupId"], "quotes": said, "context": row["context"]})
    return LAUNCH + message if launch else message


def identity(repository_path, group_id, name):
    return digest([repository_path, group_id, name])[:32]
