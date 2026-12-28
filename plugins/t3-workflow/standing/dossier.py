"""Strict decision dossier: the only source of the action a standing authorization runs (SR-I-2)."""
from dataclasses import dataclass
import re

from communication.contracts import decode, digest, encode, require
from communication.contracts import validate as validate_contract
from communication.group_store import normalize_target_ref

from . import registry, schema

SCHEMA = "standing-dossier.schema.json"
MAX_BYTES = 262144
# These evaluator flags restate an effect. The engine sets them, so a dossier may not carry them anywhere.
EFFECT_FLAGS = frozenset({"isDestructive", "isProductionRelease"})
_BLANKS = " \t\n\v\f\r"
# The approval token or the ID of a visual waiver (references/visual-gate.md, section 7).
_WAIVER = re.compile(r"approve-visual-waiver|vw-[0-9a-f]{32}|\"visualWaiver\"", re.IGNORECASE)


class DossierError(ValueError):
    pass


class Refused(ValueError):
    """No standing authorization is possible: the decision goes to the user."""


@dataclass(frozen=True)
class Dossier:
    data: dict

    @property
    def category(self):
        return self.data["category"]

    @property
    def thread_id(self):
        return self.data["threadId"]

    @property
    def labels(self):
        return [option["label"] for option in self.data["availableOptions"]]

    @property
    def action(self):
        """The recommended option's action: exactly what the engine may run."""
        return next(option["action"] for option in self.data["availableOptions"]
                    if option["label"] == self.data["recommendedChoice"])

    def evaluator_payload(self):
        return {**self.data.get("facts", {}), **dict.fromkeys(EFFECT_FLAGS, False), "category": self.category}


def _group_command(command):
    require(isinstance(command, dict) and command.get("authSource") == "standing-rule",
            "group command must carry authSource standing-rule")
    require(not {"autonomousSessionId", "decisionAuditId"} & command.keys(),
            "standing group command cannot carry session fields")
    # The shared contract validates every field; only the authorization source differs here.
    validate_contract("group-command", {**command, "authSource": "user-confirmed"})
    require(normalize_target_ref(command["targetRef"]) == command["targetRef"], "unnormalized targetRef")
    require(command["op"] not in ("task.resolve", "plan.approve") or "decisionId" in command,
            f"{command['op']} requires decisionId")


EXTERNAL = {"group-command.schema.json": _group_command}


def _no_effect_flags(value):
    if isinstance(value, dict):
        require(not EFFECT_FLAGS & value.keys(), "a flag that restates an effect is not allowed; use effects")
        value = list(value.values())
    if isinstance(value, list):
        for item in value:
            _no_effect_flags(item)


def parse(raw):
    """Parse dossier bytes. Effects are only checked for vocabulary here; select_action() refuses them."""
    try:
        require(len(raw) <= MAX_BYTES, "dossier is larger than 262144 bytes")
        data = decode(raw.decode("utf-8"))
        # Escaped lone surrogates parse as JSON but cannot be stored or displayed.
        encode(data).encode("utf-8")
        schema.validate(data, SCHEMA, EXTERNAL)
        _no_effect_flags(data)
        labels = [option["label"] for option in data["availableOptions"]]
        require(len(set(labels)) == len(labels), "duplicate option label")
        require(data["recommendedChoice"] in labels, "recommendedChoice is not one of the options")
        for option in data["availableOptions"]:
            if option["action"]["kind"] == "workflow.advance":
                ref = option["action"]["targetRef"]
                require(normalize_target_ref(ref) == ref, "unnormalized targetRef")
    except (ValueError, RecursionError) as exc:
        raise DossierError(f"invalid dossier: {exc or 'nested too deeply'}") from exc
    return Dossier(data)


def normalize_action(action):
    """Mirror the CR engine's text normalization, so a retry that differs only in layout is the same operation."""
    if action["kind"] != "cr.command":
        return action
    result = {}
    for key, value in action.items():
        if isinstance(value, str):
            value = value.replace("\r", " ").replace("\n", " ").strip(_BLANKS)
        elif isinstance(value, list):
            value = sorted(value, key=lambda item: int(item[1:]))
        result[key] = value
    return result


def action_digest(action):
    return digest(normalize_action(action))


def select_action(dossier, kinds):
    """Return the recommended action if its category, effects and kind allow a standing rule at all."""
    category, action = dossier.category, dossier.action
    if not registry.eligible(category):
        raise Refused(f"category {category[:64]!r} cannot use a standing rule")
    if _WAIVER.search(encode(dossier.data)):
        raise Refused("a visual waiver always needs its own approval")
    if dossier.data["effects"]:
        raise Refused("a decision with a listed effect always needs the user")
    if action["kind"] not in kinds:
        raise Refused(f"this command cannot run a {action['kind']} action")
    if not registry.permits(category, action):
        raise Refused(f"category {category} does not permit {' '.join(map(str, registry.operation(action)))}")
    return action
