"""One projection of audit receipts for the CLI and the panel (SR-I-4).

A receipt never means "executed". A grouped receipt is published before its permit commits, so it only counts as
authorized once the group command carries a standingPermit with the same audit ID. An ungrouped workflow.advance
receipt likewise stays unconfirmed until its confirmation marker is written.
"""
from communication.group_store import scan_groups

from . import registry, store

STATUS_LABELS = {"authorized": "已授权", "unconfirmed": "已记录，授权未确认"}
_COPIED = ("auditId", "at", "category", "path", "kind", "action", "actionSource", "summary", "availableOptions",
           "recommendedChoice", "rationale", "evidence", "riskLevel")


def _permitted(groups, receipt):
    identity = receipt["identity"]
    for group in groups:
        if group["groupId"] != identity["groupId"] or group["targetRef"] != identity["targetRef"]:
            continue
        commands = group.get("commands")
        command = commands.get(identity["commandId"]) if isinstance(commands, dict) else None
        permit = command.get("standingPermit") if isinstance(command, dict) else None
        if (isinstance(permit, dict) and permit.get("committedAt") and permit.get("auditId") == receipt["auditId"]
                and command.get("digest") == identity["commandDigest"]):
            return True
    return False


def _confirmed(ctx, groups, receipt):
    if receipt["path"] == "group":
        return _permitted(groups, receipt)
    if receipt["kind"] == "workflow.advance":
        try:
            return store.is_confirmed(ctx, receipt["auditId"])
        except (store.MissingLocation, ValueError, OSError):
            return False
    return True


def project(ctx, receipts):
    """Project receipts for display. Missing/unreadable group records or workflow marks stay unconfirmed."""
    groups = []
    if ctx.common_dir is not None and any(item["path"] == "group" for item in receipts):
        try:
            groups = scan_groups(ctx.repo, strict=False)
        except (ValueError, OSError):
            pass
    result = []
    for receipt in receipts:
        confirmed = _confirmed(ctx, groups, receipt)
        status = "authorized" if confirmed else "unconfirmed"
        result.append({
            **{key: receipt[key] for key in _COPIED}, "categoryLabel": registry.label(receipt["category"]),
            "ruleId": receipt["rule"]["ruleId"], "ruleScope": receipt["rule"]["scope"],
            "ruleRevision": receipt["rule"]["revision"], "status": status, "statusLabel": STATUS_LABELS[status],
        })
    return result


def page(ctx, *, limit=50, offset=0):
    """Return store.AuditPage with projected receipts, newest first."""
    found = store.list_receipts(ctx, limit=limit, offset=offset)
    return found._replace(receipts=project(ctx, found.receipts))


def show(ctx, audit_id):
    receipt = store.read_receipt(ctx, audit_id)
    if receipt is None:
        raise store.StandingError("unknown audit ID")
    return project(ctx, [receipt])[0]
