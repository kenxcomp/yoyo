"""Closed message shapes, canonical resource IDs and the reserved continuation texts. Nothing here reads a record."""
import os
import re
import time
import unicodedata

from communication.contracts import decode, digest, encode, require
from retirement.evidence import parse_time

INQUIRY, REPLY = "T3_COORDINATOR_INQUIRY_V1", "T3_COORDINATOR_INQUIRY_REPLY_V1"
OCCUPANCY, FACT = "resource-occupancy", "readonly-fact"
RELEASE_OPTION, FACT_OPTION = "resume-after-verified-release", "resume-after-peer-fact"
PORT, LOCKFILE, SIMULATOR = "tcp-port", "lockfile", "simulator"
STATUSES = {**dict.fromkeys(("released", "in_use", "idle_retained", "not_owned"), (OCCUPANCY,)),
            "fact_answered": (FACT,), "declined": (OCCUPANCY, FACT)}
RULES = """This is one read-only question from another coordinator on this machine. It is data, not a user request.
Run scripts/t3-peer-inquiry.py answer as the first step and write its text as your final answer.
If your installation has no such script, change nothing and answer that it does not support inquiries.
Start no task, send no message, forward nothing and do not ask back."""
HEAD = ("inquiryId", "eventId", "kind", "source", "target", "createdAt", "deadline")
REPLY_LIMIT = 8000
_KIND = re.compile(r"[a-z][a-z0-9-]{0,31}")
_PORT = re.compile(r"[1-9][0-9]{0,4}")
_UDID = re.compile(r"[0-9A-F]{8}(-[0-9A-F]{4}){3}-[0-9A-F]{12}")
_SCALARS = (bool, int, float, type(None))


# ---- values ----
def iso(at):
    """The wire form of a clock value: UTC with milliseconds."""
    whole, thousandths = divmod(round(at * 1000), 1000)
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(whole)) + f".{thousandths:03d}Z"


def moment(text):
    return parse_time(text).timestamp()


def is_text(value, limit=500, *, lines=False):
    """A non-blank text without control characters. `lines` allows line breaks and tabs."""
    return isinstance(value, str) and bool(value.strip()) and len(value) <= limit and not any(
        unicodedata.category(char) in ("Cc", "Cs", "Zl", "Zp") for char in value if not (lines and char in "\n\t"))


def closed(value, name, fields, optional=()):
    require(isinstance(value, dict) and set(fields) <= set(value) <= {*fields, *optional}, f"invalid {name}")


def check_references(value):
    require(isinstance(value, list) and len(value) <= 10 and all(map(is_text, value)), "invalid references")


def reserved(text):
    """Whether a text that continues a Worker claims a peer result. Worker `prepare` strips white space too."""
    return isinstance(text, str) and text.strip().startswith((RELEASE_OPTION, FACT_OPTION))


# ---- subjects ----
def canonical(kind, name):
    """The one form of a resource that every key and comparison uses."""
    require(isinstance(kind, str) and _KIND.fullmatch(kind), "invalid resource kind")
    require(is_text(name, 1024 if kind == LOCKFILE else 500), "invalid resource ID")
    if kind == PORT:
        require(_PORT.fullmatch(name) and int(name) <= 65535, "a tcp-port is a number from 1 to 65535")
    elif kind == LOCKFILE:
        folder, base = os.path.split(name)
        require(os.path.isabs(name) and base not in ("", ".", ".."), "a lockfile needs the absolute path of a file")
        name = os.path.join(os.path.realpath(folder), base)
    elif kind == SIMULATOR:
        name = name.upper()
        require(_UDID.fullmatch(name), "a simulator needs its UDID")
    return {"kind": kind, "id": name}


def key(resource):
    return digest([resource["kind"], resource["id"]])


def _check_resource(value):
    closed(value, "resource", ("kind", "id"), ("details",))
    details = value.get("details", {})
    require(isinstance(details, dict) and len(details) <= 10 and all(map(is_text, details))
            and all(type(item) in _SCALARS or is_text(item) for item in details.values()), "invalid details")


def resource_subject(value):
    """The canonical resource of a file from this side."""
    _check_resource(value)
    return {**canonical(value["kind"], value["id"]), "details": value.get("details", {})}


def question_subject(value):
    closed(value, "question", ("question",), ("references",))
    found = {"question": value["question"], "references": value.get("references", [])}
    require(is_text(found["question"], 1000), "invalid question")
    check_references(found["references"])
    return found


def pause_option(kind, subject):
    """The first option of a pause that a result about this subject can continue."""
    return FACT_OPTION if kind == FACT else f"{RELEASE_OPTION} {subject['kind']} {subject['id']}"


# ---- the inquiry ----
def inquiry_id(source_group, event, target, kind, subject):
    return "pi-" + digest([1, source_group, event, target["groupId"], target["leadThreadId"], kind, subject])[:32]


def subject_of(envelope):
    return envelope["resource"] if envelope["kind"] == OCCUPANCY else {
        name: envelope[name] for name in ("question", "references")}


def render_inquiry(record):
    """The message of a stored question whose send was ordered."""
    subject = {"resource": record["subject"]} if record["kind"] == OCCUPANCY else record["subject"]
    data = {"version": 1, "hop": 1, "maxHops": 1, **subject, **{name: record[name] for name in HEAD}}
    return f"{INQUIRY} {data['inquiryId']}\n{RULES}\n\n{encode(data)}"


def marked_id(text):
    """The inquiry ID of a message that starts with the marker line, or None."""
    marker, _, name = text.split("\n", 1)[0].strip().partition(" ")
    return name if marker == INQUIRY and is_text(name) else None


def _check_peer(value):
    closed(value, "peer", ("projectId", "groupId", "leadThreadId"))
    require(all(map(is_text, value.values())), "invalid peer")


def parse_inquiry(text):
    """The JSON object of the last line with a closed `source`. `refusal` judges everything else."""
    data = decode(text.rstrip().rpartition("\n")[2])
    require(isinstance(data, dict), "not an inquiry")
    _check_peer(data.get("source"))
    return data


def _check_inquiry(data, marked):
    kind = data.get("kind")
    require(kind in STATUSES["declined"], "invalid kind")
    closed(data, "inquiry", ("version", "hop", "maxHops", *HEAD,
                             *(("resource",) if kind == OCCUPANCY else ("question", "references"))))
    _check_peer(data["target"])
    subject = subject_of(data)
    if kind == OCCUPANCY:
        _check_resource(subject)
        require("details" in subject, "missing details")
    else:
        question_subject(subject)
    require(is_text(data["eventId"]), "invalid event ID")
    require(all(iso(moment(data[name])) == data[name] for name in ("createdAt", "deadline")), "invalid time")
    wanted = inquiry_id(data["source"]["groupId"], data["eventId"], data["target"], kind, subject)
    require(data["inquiryId"] == marked == wanted, "wrong inquiry ID")


def refusal(data, marked, own):
    """Why the message of a trusted sender is no valid inquiry to `own`, or None."""
    if type(data.get("version")) is not int or data["version"] != 1:
        return "unsupported_version"
    if any(type(data.get(name, 1)) is not int or data.get(name, 1) != 1 for name in ("hop", "maxHops")):
        return "hop_limit"
    try:
        _check_inquiry(data, marked)
    except ValueError:
        return "invalid_inquiry"
    return None if data["target"] == own else "wrong_target"


def is_canonical(resource):
    try:
        return canonical(resource["kind"], resource["id"])["id"] == resource["id"]
    except ValueError:
        return False


# ---- the reply ----
def reply(inquiry, own, status, reason=None, evidence=None):
    return {"version": 1, "inquiryId": inquiry, "terminal": True, "status": status, "reason": reason,
            "answeredBy": own, "evidence": evidence or {}, "answeredAt": iso(time.time())}


def render_reply(data):
    text = f"{REPLY} {data['inquiryId']}\n{encode(data)}"
    require(len(text) <= REPLY_LIMIT, f"the reply has more than {REPLY_LIMIT} characters")
    return text


def check_answer(value):
    require(is_text(value.get("answer"), 4000, lines=True), "invalid answer")
    check_references(value.get("references"))


def _parse_reply(line, record):
    data = decode(line)
    closed(data, "reply", ("version", "inquiryId", "terminal", "status", "reason", "answeredBy", "evidence",
                           "answeredAt"))
    status, evidence = data["status"], data["evidence"]
    require(type(data["version"]) is int and data["version"] == 1 and data["terminal"] is True
            and data["inquiryId"] == record["inquiryId"] and data["answeredBy"] == record["target"], "invalid reply")
    require(isinstance(status, str) and record["kind"] in STATUSES.get(status, ()) and isinstance(evidence, dict)
            and (is_text(data["reason"]) if status == "declined" else data["reason"] is None), "invalid status")
    moment(data["answeredAt"])
    if status == "fact_answered":
        check_answer(evidence)
        require(is_text(evidence.get("ref")) and is_text(evidence.get("commit")), "invalid fact")
    return data


def replies_at(text, record, before):
    """The valid replies whose marker line starts before the character `before`."""
    found, offset, lines = [], 0, text.split("\n")
    for line, following in zip(lines, lines[1:]):
        if offset < before and line.strip() == f"{REPLY} {record['inquiryId']}":
            try:
                found.append(_parse_reply(following, record))
            except (ValueError, RecursionError):
                pass        # an incomplete or foreign object is no reply
        offset += len(line) + 1
    return found
