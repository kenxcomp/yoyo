"""Confirm receipts: the exact decisions of a category that the user has reviewed (standing-rules.md, section 3).

A receipt only records that the user looked. It never changes a decision and nothing waits for it.
"""
from communication.contracts import decode, encode, require
from communication.group_store import now_iso
from standing import schema
from standing.location import MissingLocation, open_directory

from . import view

DIRECTORY, SCHEMA, LIMIT = "confirmations", "autonomous-confirmation.schema.json", 16 * 1024 * 1024


class Outdated(ValueError):
    """The user confirmed something other than the category's current decisions. Nothing changed."""


def _keys(refs):
    return sorted((ref["id"], ref["digest"]) for ref in refs)


def _load(directory, session_id):
    raw = directory.read(f"{session_id}.json", LIMIT)
    if raw is None:
        return {"schemaVersion": 1, "sessionId": session_id, "confirmations": {}}
    try:
        data = schema.validate(decode(raw.decode("utf-8")), SCHEMA)
        require(data["sessionId"] == session_id, "the receipt belongs to another session")
    except (ValueError, RecursionError) as exc:
        # Never replaced automatically: that would drop what the user confirmed earlier.
        raise ValueError(f"确认记录已损坏，没有做任何更改（{exc}）") from exc
    return data


def load(ctx, session_id):
    """{category: receipt}. Read-only."""
    try:
        with open_directory(ctx, ctx.project_key, DIRECTORY) as directory:
            return _load(directory, session_id)["confirmations"]
    except MissingLocation:
        return {}


def covers(receipts, category, refs):
    """Whether every current decision was confirmed with the same content."""
    seen = set(_keys(receipts.get(category, {}).get("decisions", ())))
    return bool(refs) and seen.issuperset(_keys(refs))


def confirm(ctx, source, category, seen, *, start=None):
    """Record the decisions the user saw. They must be exactly the category's current ones.

    `start` is called once under the lock, before the write. It may raise."""
    def check():
        current = view.decision_refs(view.by_category(source.load()).get(category, []))
        if _keys(current) != _keys(seen):
            raise Outdated("这一类的决策已有变化，页面已更新。请核对后再次确认。")

    # Checked first without the lock, so an outdated request creates nothing.
    check()
    with open_directory(ctx, ctx.project_key, DIRECTORY, create=True) as directory:
        with directory.lock(f"{source.session_id}.lock", "confirm_receipts"):
            check()
            data = _load(directory, source.session_id)
            data["confirmations"][category] = {"confirmedAt": now_iso(), "decisions": seen}
            schema.validate(data, SCHEMA)
            if start:
                start()
            directory.replace(f"{source.session_id}.json", (encode(data) + "\n").encode("utf-8"))
            directory.sync_to_root()
