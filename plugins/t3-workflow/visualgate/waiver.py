"""Waivers: the canonical request, who may approve it, and which run it covers."""
import json
import math
import os
from pathlib import Path
import re

from communication import state
from communication.contracts import decode, digest, encode, require, validate

from .captures import read_image
from .contract import Refusal

CATEGORY = "visual-fidelity-waiver"
TOKEN = re.compile(r"approve-visual-waiver\s+vw-[0-9a-f]+")
CAUSES = {
    "os-framework-limit": ("framework", "version", "source"),
    "performance-regression": ("metric", "unit", "direction", "command", "conditions", "accepted", "faithful"),
    "other": (),
}
BOUND = ("fingerprint", "contractDigest", "captureDigest")
AGAIN = "correct the request file, then run waiver-request again"


def folder(gate_id):
    return Path.home() / ".t3/scratch/visual-gate" / gate_id


def store(path, raw):
    """Private evidence file, complete or absent. The same bytes can be stored again."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with os.fdopen(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600), "wb") as handle:
        handle.write(raw)
    os.rename(temporary, path)
    return str(path)


def token(waiver_id):
    return "approve-visual-waiver " + waiver_id


def options(waiver_id):
    return [token(waiver_id), "Fix the finding instead", "Ask a person to look at the screen"]


def check_pause(offered):
    """The ID of the waiver that a pause asks for, or None. It offers exactly the options that every audit record lists."""
    found = TOKEN.search("\n".join(offered))
    waiver_id = found.group().split()[1] if found else None
    require(not found or offered == options(waiver_id), "a pause for a visual waiver needs exactly the options of waiver-request")
    return waiver_id


def identity(request):
    return "vw-" + digest(request)[:32]


def blocking(findings):
    return [f for f in findings if f["severity"] == "blocking"]


def _closed(value, allowed, where):
    if not isinstance(value, dict):
        raise Refusal("cause_invalid" if where == "cause" else "finding_missing", f"{where} is no object", AGAIN)
    extra = sorted(set(value) - set(allowed))
    if extra:
        raise Refusal("field_not_accepted", f"{where} has the unknown field {extra[0]}", AGAIN)


def _cause(cause):
    kind = cause.get("type") if isinstance(cause, dict) else None
    names = CAUSES.get(kind) if isinstance(kind, str) else None
    if names is None:
        raise Refusal("cause_invalid", "cause.type must be " + ", ".join(CAUSES), AGAIN)
    _closed(cause, ("type", "summary", *names), "cause")
    for name in ("summary", *names):
        value = cause.get(name)
        if name in ("accepted", "faithful"):
            good = type(value) in (int, float) and math.isfinite(value) and value > 0
        else:
            good = isinstance(value, str) and bool(value.strip())
        good = good and (name != "direction" or value in ("lower-is-better", "higher-is-better"))
        if not good or (name == "source" and not value.startswith("https://")):
            raise Refusal("cause_invalid", f"cause.{name} is missing or invalid", AGAIN)
    return cause


def build(gate_id, run, captures, findings, data):
    """The request for one failed run. Findings and `before` images come from the record, never from the Worker."""
    _closed(data, ("after", "cause"), "the request")
    after, wanted = data.get("after"), {f["id"]: f for f in blocking(findings)}
    images = {}
    for item in after if isinstance(after, list) else []:
        _closed(item, ("finding", "path"), "after")
        name = item.get("finding")
        if not isinstance(name, str) or name not in wanted or name in images:
            raise Refusal("finding_unknown", f"{name} is no blocking finding of this run, or is listed twice", AGAIN)
        images[name] = item.get("path")
    if set(images) != set(wanted):
        raise Refusal("finding_missing", "no after image for " + ", ".join(sorted(set(wanted) - set(images))), AGAIN)
    cause, before = _cause(data.get("cause")), {i["cell"]: i for i in captures["items"]}
    entries = []
    for name, finding in wanted.items():
        old, new = before[finding["cell"]], read_image(images[name], AGAIN)
        if new["sha256"] == old["sha256"]:
            raise Refusal("image_unchanged", f"the after image of {name} equals its capture", AGAIN)
        entries.append(dict({k: finding[k] for k in ("id", "cell", "dimension", "kind", "scope", "evidence")},
                            before={k: old[k] for k in ("path", "sha256")}, after={k: new[k] for k in ("path", "sha256")}))
    return dict(v=1, gateId=gate_id, runTaskId=run["taskId"], **{k: run[k] for k in BOUND}, findings=entries, cause=cause)


def load(gate_id, waiver_id):
    """The stored request, or None. Its ID is its digest, so a changed file never matches."""
    try:
        request = decode((folder(gate_id) / (waiver_id + ".json")).read_bytes())
        return request if identity(request) == waiver_id else None
    except (OSError, ValueError, RecursionError):
        return None


def covering(record, gate_id, run, findings):
    """The approved waiver that names exactly the blocking findings of this run, or None."""
    for approved in ((record or {}).get("visualGate") or {}).get("waivers") or []:
        request = load(gate_id, approved["id"])
        if (request and request["gateId"] == gate_id and request["runTaskId"] == run["taskId"]
                and all(request[k] == run[k] for k in BOUND)
                and {f["id"] for f in request["findings"]} == {f["id"] for f in blocking(findings)}):
            return approved["id"]
    return None


def live_request(record):
    """(waiver ID, request) of the bound worktree, or (None, None)."""
    from . import gate
    section = gate.load_state(gate.git_dir(record["worker"]), dict(
        owner=record["worker"], branch=record["branch"], coordinator=record["coordinator"], task=record["task"])
    ).get("visualGate") or {}
    asked = section.get("waiverRequest")
    request = load(section["gateId"], asked["id"]) if asked else None
    return (asked["id"], request) if request else (None, None)


def _plain(value):
    """The session engine is written in Perl and can store the last digits of a number differently."""
    def short(raw):
        return format(float(raw), ".12g")
    return json.loads(encode(value), parse_int=short, parse_float=short)


def _audited(repo, session, group_id, audit_id, waiver_id, request):
    from autonomous_audit import sessions
    from standing import context
    source = sessions.find(context.resolve(repo), sessions.Selector(session=session, group=group_id or ""))
    entry = next((d for d in source.load().get("autoDecisions") or [] if d.get("id") == audit_id), None)
    return bool(entry) and (entry.get("category"), entry.get("recommendedChoice")) == (CATEGORY, token(waiver_id)) \
        and entry.get("dedupeKey") == waiver_id and entry.get("availableOptions") == options(waiver_id) \
        and _plain((entry.get("visualWaiver") or {}).get("request")) == _plain(request)


def _authority(repo, record, waiver_id, request, group, command, approval, session, pause_event):
    """The authority of this approval, or None. A steer, a standing permit and a bare flag are never enough."""
    wanted = token(waiver_id)
    if group is not None:
        entry = (group.get("commands") or {}).get(command) or {}
        decision = (group.get("decisions") or {}).get(entry.get("decisionId")) or {}
        # check_flow_write_fence compared the receipt, if the decision has one. A waiver needs it to have one.
        if (entry.get("op") != "task.resolve" or entry.get("authBasis") or decision.get("status") != "open"
                or not decision.get("originReceiptId") or wanted not in (decision.get("options") or [])):
            return None
        if entry["authSource"] == "user-confirmed":
            return "user-confirmed"
        approval = entry.get("decisionAuditId") if decision["options"] == options(waiver_id) else None
        session = entry.get("autonomousSessionId")
    elif approval == "user-confirmed":
        if not pause_event:
            return None
        event = validate("event", decode(Path(pause_event).read_bytes()))
        paused = digest([record["run"], record["command"]["channel"], event]) == record.get("receipt")
        return approval if paused and wanted in event.get("options", []) else None
    elif record["visualGate"].get("offered") != waiver_id:
        return None
    if not approval or not session:
        return None
    return approval if _audited(repo, session, group and group["groupId"], approval, waiver_id, request) else None


def approve(repo, record, text, *, group=None, command=None, approval=None, session=None, pause_event=None):
    """Store the approval in the flow record if this resolution is one. Any other resolution stays as it is."""
    found = TOKEN.search(text)
    if not found:
        require(not (approval or session or pause_event), "visual_waiver_text: the resolution has no approval token")
        return
    require(found.group() == text.strip(), "visual_waiver_text: the resolution must be exactly the approval token")
    from .gate import Closed, evaluate
    try:
        waiver_id, request = live_request(record)
    except Closed as exc:
        raise ValueError("visual_waiver_mismatch: " + exc.reason) from None
    stamp = record.get("visualGate")
    head = state.git(record["worker"], "rev-parse", "HEAD")
    live = evaluate(record["worker"], head, "publish", record) if stamp and waiver_id else {}
    require(live.get("status") in ("failed", "waived") and live["runId"] == request["runTaskId"]
            and text.strip() == token(waiver_id), "visual_waiver_mismatch: the live request has another ID or is outdated")
    require(record.get("event") == "decision.required", "visual_waiver_unauthorized: the task is not paused for a decision")
    try:
        authority = _authority(repo, record, waiver_id, request, group, command, approval, session, pause_event)
    except (OSError, ValueError, KeyError, TypeError):
        authority = None
    require(authority, "visual_waiver_unauthorized: this approval has no valid authority for this pause")
    if all(w["id"] != waiver_id for w in stamp.setdefault("waivers", [])):
        stamp["waivers"].append({"id": waiver_id, "pauseReceipt": record["receipt"], "authority": authority})
