"""Rules file with optimistic digests, and create-only audit receipts (SR-I-4, SR-I-11, SR-I-15).

Every write holds the rules lock and passes the durability barrier before it returns.
"""
from collections import namedtuple
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import re
import secrets

from communication.contracts import decode, digest, encode, require
from communication.group_store import now_iso

from . import registry, schema
from .dossier import EXTERNAL
from .location import MissingLocation, open_directory

RULES_FILE, RULES_LOCK, STANDING_DIR, AUDIT_DIR = "rules.json", "rules.lock", "standing", "standing-audit"
RULES_LIMIT, RECEIPT_LIMIT = 16 * 1024 * 1024, 1024 * 1024
ABSENT = "absent"
SCOPES = ("project", "global")
_RECEIPT_NAME = re.compile(r"(SA-[0-9a-f]{32})\.json")
_IDENTITY_KEYS = {
    "group": {"groupId", "targetRef", "commandId", "commandDigest"},
    "cr": {"projectKey", "branch", "reviewNonce", "round", "head", "base", "actionDigest"},
    "ungrouped": {"projectKey", "threadId", "dedupeKey"},
}

Match = namedtuple("Match", "category rule_id scope revision")
Revocation = namedtuple("Revocation", "rules effective")
AuditPage = namedtuple("AuditPage", "total receipts unreadable")


class StandingError(ValueError):
    pass


class CorruptStore(StandingError):
    """rules.json or a receipt is damaged or unsupported. Never repaired automatically."""


class StaleRules(StandingError):
    """The expected digest is not the current one. Nothing changed."""


class ScopeConflict(StandingError):
    """The destination scope already has a rule for this category. Nothing changed."""


class RuleNotFound(StandingError):
    pass


class IneligibleCategory(StandingError):
    pass


@dataclass(frozen=True)
class Rules:
    data: dict
    digest: str

    def scoped(self, project_key, scope):
        return self.data["global"] if scope == "global" else self.data["projects"].get(project_key, {})

    def effective(self, project_key, category):
        """The one rule that applies: a project rule wins outright over a global rule."""
        if not registry.eligible(category):
            return None
        for scope in SCOPES:
            rule = self.scoped(project_key, scope).get(category)
            if rule:
                return Match(category, rule["ruleId"], scope, rule["revision"])
        return None

    def rows(self, project_key):
        """Rows of `rules list`: every rule that affects this project, in registry order."""
        rows = []
        for category in registry.CATEGORIES:
            for scope in SCOPES:
                rule = self.scoped(project_key, scope).get(category)
                if rule:
                    rows.append({
                        "category": category, "label": registry.label(category), "scope": scope,
                        "ruleId": rule["ruleId"], "revision": rule["revision"],
                        "createdAt": rule["createdAt"], "updatedAt": rule["updatedAt"],
                        "hidden": scope == "global" and category in self.scoped(project_key, "project"),
                    })
        return rows


def load_rules(directory):
    """Read the rules from an open standing directory."""
    raw = directory.read(RULES_FILE, RULES_LIMIT)
    if raw is None:
        return Rules({"schemaVersion": 1, "global": {}, "projects": {}}, ABSENT)
    try:
        data = schema.validate(decode(raw.decode("utf-8")), "standing-rules.schema.json")
    except (ValueError, RecursionError) as exc:
        raise CorruptStore(f"rules.json is damaged or unsupported: {exc}") from exc
    return Rules(data, hashlib.sha256(raw).hexdigest())


def read_rules(ctx):
    """Read-only; creates nothing. A missing file is an empty rule set with digest "absent"."""
    try:
        with open_directory(ctx, STANDING_DIR) as directory:
            return load_rules(directory)
    except MissingLocation:
        return Rules({"schemaVersion": 1, "global": {}, "projects": {}}, ABSENT)


@contextmanager
def rules_lock(ctx, *, create=False):
    """Hold standing_rules exclusively and yield the open standing directory."""
    with open_directory(ctx, STANDING_DIR, create=create) as directory:
        with directory.lock(RULES_LOCK, "standing_rules"):
            yield directory


def _update(ctx, expected_digest, change, *, create=False, start=None):
    """`start` is called once under the lock, before the first effect. It may raise."""
    def current(rules):
        if rules.digest != expected_digest:
            raise StaleRules("the rules changed; reload and try again")
        return rules

    # Checked first without the lock, so a request that cannot succeed creates nothing.
    change(deepcopy(current(read_rules(ctx)).data))
    with rules_lock(ctx, create=create) as directory:
        data = deepcopy(current(load_rules(directory)).data)
        change(data)
        data["projects"] = {key: rules for key, rules in data["projects"].items() if rules}
        schema.validate(data, "standing-rules.schema.json")
        raw = (encode(data) + "\n").encode("utf-8")
        if start:
            start()
        # Proving the parents first means a sync failure there leaves the rules untouched.
        directory.sync_to_root()
        directory.replace(RULES_FILE, raw)
        directory.sync_to_root()
        return Rules(data, hashlib.sha256(raw).hexdigest())


def _ruleset(data, ctx, scope):
    require(scope in SCOPES, "scope must be project or global")
    return data["global"] if scope == "global" else data["projects"].setdefault(ctx.project_key, {})


def _require_eligible(category):
    if not registry.eligible(category):
        raise IneligibleCategory(registry.ineligible_reason(category))


def _require_free(rules, category):
    if category in rules:
        raise ScopeConflict("this scope already has a rule for the category")


def create_rule(ctx, category, scope, expected_digest, *, session_id, start=None):
    """Panel only. Returns the new Rules."""
    _require_eligible(category)
    now, rule_id = now_iso(), "SR-" + secrets.token_hex(8)

    def change(data):
        rules = _ruleset(data, ctx, scope)
        _require_free(rules, category)
        rules[category] = {"ruleId": rule_id, "revision": 1, "createdAt": now, "updatedAt": now,
                           "origin": {"via": "panel", "sessionId": session_id}}
        schema.validate(data, "standing-rules.schema.json")
    return _update(ctx, expected_digest, change, create=True, start=start)


def move_rule(ctx, category, source, target, expected_digest, *, start=None):
    """Panel only. Keeps the rule ID and raises its revision. Returns the new Rules."""
    _require_eligible(category)
    require(source != target, "the rule is already in this scope")
    now = now_iso()

    def change(data):
        origin, destination = _ruleset(data, ctx, source), _ruleset(data, ctx, target)
        if category not in origin:
            raise RuleNotFound("no rule for this category in this scope")
        _require_free(destination, category)
        rule = origin.pop(category)
        destination[category] = {**rule, "revision": rule["revision"] + 1, "updatedAt": now}
    return _update(ctx, expected_digest, change, start=start)


def revoke_rule(ctx, category, scope, expected_digest, *, start=None):
    """Returns Revocation(rules, effective); effective is "global" when a global rule now applies."""
    def change(data):
        if _ruleset(data, ctx, scope).pop(category, None) is None:
            raise RuleNotFound("no rule for this category in this scope")
    rules = _update(ctx, expected_digest, change, start=start)
    now_applies = rules.effective(ctx.project_key, category)
    return Revocation(rules, "global" if scope == "project" and now_applies else None)


def audit_id(path, identity):
    return "SA-" + digest({"identity": identity, "path": path})[:32]


def load_receipt(directory, receipt_id):
    """Return a verified receipt from an open standing-audit directory, or None when it does not exist."""
    require(_RECEIPT_NAME.fullmatch(f"{receipt_id}.json"), "invalid audit ID")
    raw = directory.read(f"{receipt_id}.json", RECEIPT_LIMIT)
    if raw is None:
        return None
    try:
        data = schema.validate(decode(raw.decode("utf-8")), "standing-audit.schema.json", EXTERNAL)
        require(set(data["identity"]) == _IDENTITY_KEYS[data["path"]], "identity does not fit the path")
        require(data["auditId"] == receipt_id == audit_id(data["path"], data["identity"]), "wrong audit ID")
    except (ValueError, RecursionError) as exc:
        raise CorruptStore(f"audit receipt {receipt_id} is damaged: {exc}") from exc
    return data


def check_audit_destination(ctx):
    """Raise UnsafeLocation while nothing, not even the rules lock file, has been created (SR-I-17)."""
    try:
        with open_directory(ctx, ctx.project_key, AUDIT_DIR):
            pass
    except MissingLocation:
        pass


def publish_receipt(directory, receipt):
    """Create-only. The caller must still pass directory.sync_to_root() before it authorizes anything."""
    schema.validate(receipt, "standing-audit.schema.json", EXTERNAL)
    raw = (encode(receipt) + "\n").encode("utf-8")
    require(len(raw) <= RECEIPT_LIMIT, "audit receipt is too large")
    require(directory.publish(f"{receipt['auditId']}.json", raw), "audit receipt already exists")


def confirm_receipt(directory, receipt_id):
    """Record that an authorization finished. Call it after sync_to_root(), with the authorization locks held.

    It needs no barrier of its own: a mark lost in a crash only means that the handoff is refused.
    """
    directory.publish(f"{receipt_id}.confirmed", b"")


def is_confirmed(ctx, receipt_id):
    with open_directory(ctx, ctx.project_key, AUDIT_DIR) as directory:
        return directory.read(f"{receipt_id}.confirmed", 0) is not None


def read_receipt(ctx, receipt_id):
    try:
        with open_directory(ctx, ctx.project_key, AUDIT_DIR) as directory:
            return load_receipt(directory, receipt_id)
    except MissingLocation:
        return None


def list_receipts(ctx, *, limit=50, offset=0):
    """Newest first. Damaged receipts are counted in unreadable instead of hiding the rest."""
    require(limit >= 0 and offset >= 0, "limit and offset must not be negative")
    found, unreadable = [], 0
    try:
        with open_directory(ctx, ctx.project_key, AUDIT_DIR) as directory:
            for name in directory.names():
                match = _RECEIPT_NAME.fullmatch(name)
                if not match:
                    continue
                try:
                    receipt = load_receipt(directory, match[1])
                    if receipt:
                        found.append((receipt["at"], directory.modified_ns(name), receipt))
                except (ValueError, OSError):
                    unreadable += 1
    except MissingLocation:
        pass
    # Receipt times have one-second precision, so the file time separates close neighbours.
    found.sort(key=lambda item: (item[0], item[1], item[2]["auditId"]), reverse=True)
    return AuditPage(len(found), [item[2] for item in found[offset:offset + limit]], unreadable)
