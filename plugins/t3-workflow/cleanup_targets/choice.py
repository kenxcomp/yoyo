"""The one form of a choice of targets, and the rules that admit it.

The admission of group commands uses this module, so nothing here imports the retirement.
"""
import re
import subprocess

from communication import contracts
from communication.contracts import digest
from communication.state import project_key
from policy import cleanup_preferences as preferences
from policy.cleanup_preferences import TARGETS

from .store import SELECTIONS, Damaged

TASK, COORDINATOR = preferences.WORKFLOWS
SAVED, USER = "saved", "user"
FIELDS = {"version", "workflow", "targets", "source", "profile", "selection"}
_DIGEST = re.compile(r"[0-9a-f]{64}")
_SHA = re.compile(r"[0-9a-f]{40}([0-9a-f]{24})?")
_BRANCH_REF = re.compile(r"refs/heads/\S.*")


class Refused(ValueError):
    """A choice that selects nothing, with its code."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def _check(ok, code):
    if not ok:
        raise Refused(code)


def is_flags(value):
    return isinstance(value, dict) and value.keys() == set(TARGETS) and all(type(flag) is bool for flag in value.values())


def _is_reference(value, fields):
    return (isinstance(value, dict) and value.keys() == fields and isinstance(value["digest"], str)
            and _DIGEST.fullmatch(value["digest"]) is not None)


def decode(value, workflow):
    """The checked choice document. Anything else is `choice_invalid`."""
    _check(isinstance(value, dict) and value.keys() == FIELDS and type(value["version"]) is int
           and value["version"] == 1 and value["workflow"] == workflow and is_flags(value["targets"]), "choice_invalid")
    profile, selection = value["profile"], value["selection"]
    if value["source"] == SAVED:
        ok = selection is None and _is_reference(profile, {"scope", "digest"}) and profile["scope"] in preferences.SCOPES
    else:
        ok = (value["source"] == USER and profile is None and _is_reference(selection, {"id", "digest"})
              and isinstance(selection["id"], str))
    _check(ok, "choice_invalid")
    return value


def project_of(cwd):
    """The key of the project preferences, or an empty one where no repository names a project."""
    try:
        return project_key(cwd)
    except (ValueError, OSError, subprocess.SubprocessError):
        return ""


def is_empty(value):
    return not any(value["targets"].values())


def saved(profile, workflow):
    """The choice document of a profile view that answers the question, else None."""
    values = preferences.automatic(profile)
    return values and {"version": 1, "workflow": workflow, "targets": {name: values[name] for name in TARGETS},
                       "source": SAVED, "profile": {"scope": profile["source"], "digest": digest(values)},
                       "selection": None}


def selected(record, workflow):
    """The choice document of a sealed selection record."""
    return {"version": 1, "workflow": workflow, "targets": dict(record["targets"]), "source": USER, "profile": None,
            "selection": {"id": record["id"], "digest": record["digest"]}}


def check_saved(value, project):
    """A saved choice has to be the current one, but only at its admission. Later runs use the frozen choice."""
    current = preferences.read(project)["profiles"][value["workflow"]]
    _check(saved(current, value["workflow"]) == value, "profile_changed")


def sealed_digest(record):
    """The digest of a selection record without its uses, so a use does not change it."""
    return digest({name: value for name, value in record.items() if name not in ("digest", "consumed", "seal")})


def find_selection(store, value, subject, consumer=None, instead=()):
    """The record behind a user's choice. The `consumer` that has used it may use it again, because a replay changes
    nothing, and so may one that replaces a consumer in `instead`. A retirement passes none: its selection serves every
    confirmation of the same thread."""
    try:
        record = store.read(SELECTIONS, value["selection"]["id"])
    except Damaged:
        record = None
    _check(record is not None and record["digest"] == sealed_digest(record) == value["selection"]["digest"]
           and record["workflow"] == value["workflow"], "selection_unknown")
    _check(record["targets"] == value["targets"], "selection_mismatch")
    _check(subject in record["subjects"], "selection_subject")
    _check(consumer is None or record["consumed"].get(subject, consumer) in (consumer, *instead), "selection_consumed")
    return record


def check(store, value, project, subject, consumer=None, instead=()):
    """The rules that a valid document has to pass at its admission. A frozen choice is not checked again."""
    if value["source"] == SAVED:
        check_saved(value, project)
    else:
        find_selection(store, value, subject, consumer, instead)


def consume(store, value, subject, consumer, instead=()):
    """Bind the subject of a record to its first request, so that no other one can use it."""
    with store.lock(SELECTIONS):
        record = find_selection(store, value, subject, consumer, instead)
        if record["consumed"].get(subject) != consumer:
            store.write(SELECTIONS, record["id"], {**record, "consumed": {**record["consumed"], subject: consumer}})


# ---- the identity of a settlement ----
def _is_paths(value):
    return isinstance(value, list) and all(isinstance(item, str) and item for item in value)


def decode_identity(value, targets):
    """The task identity in the payload. It is null exactly when nothing is selected."""
    if not any(targets.values()):
        _check(value is None, "identity_invalid")
        return None
    _check(isinstance(value, dict)
           and value.keys() == {"worktreePath", "taskBranch", "expectedHeadSha", "targetRef", "ignored"}
           and isinstance(value["worktreePath"], str) and value["worktreePath"].startswith("/")
           and (value["taskBranch"] is None or isinstance(value["taskBranch"], str) and value["taskBranch"].strip())
           and isinstance(value["expectedHeadSha"], str) and _SHA.fullmatch(value["expectedHeadSha"])
           and isinstance(value["targetRef"], str) and _BRANCH_REF.fullmatch(value["targetRef"])
           and isinstance(value["ignored"], dict) and value["ignored"].keys() == {"copies", "unknown"}
           and all(map(_is_paths, value["ignored"].values())), "identity_invalid")
    # A detached worktree has no branch that could be deleted.
    _check(value["taskBranch"] is not None or not (targets["localBranch"] or targets["remoteBranch"]),
           "identity_invalid")
    return value


def decode_payload(value):
    """(choice, identity) of `payload.cleanupTargets`."""
    _check(isinstance(value, dict) and value.keys() == {*FIELDS, "identity"}, "choice_invalid")
    chosen = decode({name: item for name, item in value.items() if name != "identity"}, TASK)
    return chosen, decode_identity(value["identity"], chosen["targets"])


def load(path, workflow):
    """The choice document of a file."""
    try:
        with open(path, "rb") as handle:
            value = contracts.decode(handle.read())
    except (OSError, ValueError, RecursionError):
        raise Refused("choice_invalid") from None
    return decode(value, workflow)
