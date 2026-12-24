"""What a paused worker declared about its own question, and the only reader of it (SR-I-2).

Only the worker that pauses knows what it is asking, so these facts live in its receipt. Neither a Dispatcher
notification nor a dossier can supply or relabel them.
"""
from collections import namedtuple
import os

from communication import continuation
from communication.contracts import require
from communication.group_store import ensure_private_dir, read_private_json, receipts_dir

from . import registry, schema
from .dossier import SCHEMA, Refused

KEYS = ("decisionCategory", "decisionEffects", "optionActions")
OPTION_ACTIONS = ("approve-plan", "other")
EFFECTS = tuple(schema.load(SCHEMA)["properties"]["effects"]["items"]["enum"])

DecisionFacts = namedtuple("DecisionFacts", "category effects selected action pause_kind")


def needs(ok, reason):
    if not ok:
        raise Refused(reason)


def check_facts(facts, options):
    require(isinstance(facts, dict) and set(facts) == set(KEYS), f"{', '.join(KEYS)} must appear together")
    category, effects, actions = (facts[key] for key in KEYS)
    require(isinstance(category, str) and category in registry.CATEGORIES, "unknown decisionCategory")
    require(isinstance(effects, list) and all(item in EFFECTS for item in effects)
            and len(set(effects)) == len(effects), "invalid decisionEffects")
    require(isinstance(actions, list) and isinstance(options, list) and len(actions) == len(options)
            and all(item in OPTION_ACTIONS for item in actions),
            "optionActions needs approve-plan or other for each option")
    return facts


def take_facts(incident):
    """Remove the facts from an incident file and return them validated, or None when it has none."""
    found = {key: incident.pop(key) for key in KEYS if key in incident}
    if not found:
        return None
    require(incident.get("event") == "decision.required", "decision facts need a decision.required event")
    return check_facts(found, incident.get("options"))


def selected_index(options, recommendation):
    """The one option whose text is the recommendation, or None when there is no unique one."""
    return options.index(recommendation) if options.count(recommendation) == 1 else None


def _event_receipts(repo, group_id, task_id):
    """Every normal, revised and human-direct receipt of the task by ID. Unlike other readers, it hides nothing."""
    found = {}
    prefixes = continuation.event_receipt_prefixes(group_id, task_id)
    try:
        folder = ensure_private_dir(receipts_dir(repo))
        for name in sorted(os.listdir(folder)):
            kind = next((kind for prefix, kind in prefixes.items() if name.startswith(prefix)), None)
            if kind is None or not name.endswith(".json"):
                continue
            path = folder / name
            data = continuation.validate_receipt_shape(read_private_json(path), kind_hint=kind)
            require(data.get("groupId") == group_id and data.get("taskId") == task_id
                    and data["event"]["task"] == task_id and data.get("receiptId", path.stem) == path.stem
                    and data.get("payloadDigest") in (None, continuation.canonical_payload_digest(data["event"])),
                    "inconsistent receipt")
            found[path.stem] = data
    except (ValueError, OSError, RecursionError) as exc:
        raise Refused("a worker receipt of this task cannot be read") from exc
    return found


def load_decision_facts(repo, record, decision):
    """Return the DecisionFacts behind a stored decision, or raise Refused.

    record is the task's flow record. The caller holds that task's exclusive lock, so no receipt can appear between
    this check and the group commit.
    """
    receipt_id = decision.get("originReceiptId")
    needs(decision.get("originKind") == "worker-pause" and isinstance(receipt_id, str),
          "the decision does not come from a worker pause")
    needs(record.get("groupId") and record.get("task") == decision.get("taskId"), "the task has no matching record")
    receipts = _event_receipts(repo, record["groupId"], record["task"])
    origin = receipts.get(receipt_id)
    needs(origin and continuation.matches_flow_receipt(repo, record, receipt_id)
          and not continuation.is_receipt_rejected(record, receipt_id=receipt_id),
          "the decision does not name the task's current worker receipt")
    event = origin["event"]
    event_digest = continuation.canonical_payload_digest(event)
    needs(record.get("receiptPayloadDigest") in (None, event_digest), "the worker receipt changed")
    needs(event["event"] == "decision.required" and event["options"] == decision.get("options")
          and event["recommendation"] == decision.get("recommendation"),
          "the stored decision differs from the worker's question")
    kind = record.get("pauseKind")
    needs(kind and decision.get("pauseKind") == kind, "the stored pause kind differs from the engine's")
    facts = origin.get("standingFacts")
    try:
        check_facts(facts, event["options"])
    except ValueError as exc:
        raise Refused("the worker did not state complete decision facts") from exc
    needs(all(other.get("standingFacts") == facts for other in receipts.values()
              if continuation.canonical_payload_digest(other["event"]) == event_digest),
          "worker receipts for the same pause disagree")
    index = selected_index(event["options"], event["recommendation"])
    needs(index is not None, "the recommendation does not name exactly one option")
    return DecisionFacts(facts["decisionCategory"], facts["decisionEffects"], event["options"][index],
                         facts["optionActions"][index], kind)
