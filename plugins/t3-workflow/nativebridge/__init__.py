"""Local Native UI Bridge, contract version 1 (references/native-ui-bridge.md). It serves data and renders nothing."""
from pathlib import Path

CONTRACT = 1
PLUGIN_ROOT = Path(__file__).resolve().parents[1]
# How long a write waits for each lock of an owner.
LOCK_WAIT = 5.0
STATUS = {code: status for status, codes in {
    400: ("bad_request", "invalid_request", "invalid_cursor"),
    401: ("unauthorized", "lease_required"),
    403: ("host_refused", "origin_refused", "preflight_refused"),
    404: ("unknown_route", "unknown_context", "unknown_target", "unknown_operation"),
    405: ("method_not_allowed",), 413: ("too_large",), 415: ("unsupported_media_type",),
    409: ("state_changed", "scope_changed", "dispatcher_context", "instance_changed", "consumer_mismatch",
          "operation_conflict", "operation_expired", "confirmation_required", "confirmation_invalid", "lease_revoked",
          "facts_missing", "facts_expired", "chat_only", "integration_unproven", "owner_refused", "records_damaged"),
    426: ("contract_unsupported",), 503: ("busy", "capacity", "draining"), 500: ("internal",),
}.items() for code in codes}


class Refused(Exception):
    """A closed error code. `message` is ours and never holds a path, a secret or recorded text."""

    def __init__(self, code, message=None, data=None):
        super().__init__(code)
        self.code, self.message = code, message or code.replace("_", " ").capitalize() + "."
        self.data = data

    @property
    def error(self):
        return {"code": self.code, "message": self.message}


def is_busy(exc):
    """Whether an owner gave up waiting for a lock. Every one of them words it like `group_store.wait_flock`."""
    return isinstance(exc, ValueError) and "lock busy" in str(exc)


def envelope(service, status, *, data=None, revision=None, cursor=None, error=None):
    reply = {"version": CONTRACT, **({"instanceId": service.instance} if service else {}), "status": status,
             "revision": revision, "data": data, "nextCursor": cursor}
    return {**reply, "error": error} if error else reply


def status_of(code):
    return {409: "conflict", 503: "busy"}.get(STATUS[code], "error")
