"""Saved answers to "which targets may a cleanup delete", one profile per workflow.

The profiles live in the strategy document outside of its known layer keys, so only this module interprets them. A project
entry replaces the whole global profile. An invalid entry that wins gives no values at all, never those of the other scope.
"""
from communication.contracts import digest, require

from . import preferences

TARGETS = ("worktree", "localBranch", "remoteBranch")
DONT_ASK = "dontAskAgain"
WORKFLOWS = ("taskCleanup", "coordinatorCleanup")
SCOPES = ("global", "project")
STALE = "strategy changed, reload before saving"
DAMAGED = "strategy_damaged"


def is_profile(value):
    return (isinstance(value, dict) and value.keys() == {*TARGETS, DONT_ASK}
            and all(type(flag) is bool for flag in value.values()))


def _layer(data, scope, project):
    return data["global_layer"] if scope == "global" else data["project"].get(project, {})


def _profile(data, project, workflow):
    entries = {scope: _layer(data, scope, project) for scope in SCOPES}
    stored = [scope for scope in SCOPES if workflow in entries[scope]]
    invalid = [scope for scope in stored if not is_profile(entries[scope][workflow])]
    configured = {scope: dict(entries[scope][workflow]) if scope in stored and scope not in invalid else None
                  for scope in SCOPES}
    source = stored[-1] if stored else None
    status = "not_configured" if source is None else "invalid" if source in invalid else "configured"
    return {"configured": configured, "invalid": invalid, "effective": configured[source] if source else None,
            "source": source, "status": status, "diagnostic": "profile_invalid" if status == "invalid" else None}


def view(data, project):
    """Both profiles of one strategy document. `project` is a project key, or empty outside of a repository."""
    return {"revision": digest([project, data]), "projectKey": project, "status": "ok", "diagnostic": None,
            "profiles": {workflow: _profile(data, project, workflow) for workflow in WORKFLOWS}}


def _unavailable(project):
    profile = {"configured": dict.fromkeys(SCOPES), "invalid": [], "effective": None, "source": None,
               "status": "unavailable", "diagnostic": DAMAGED}
    return {"revision": None, "projectKey": project, "status": "unavailable", "diagnostic": DAMAGED,
            "profiles": {workflow: {**profile, "configured": dict(profile["configured"]), "invalid": []}
                         for workflow in WORKFLOWS}}


def read(project):
    try:
        return view(preferences._read(), project)
    except (ValueError, OSError, RecursionError):
        return _unavailable(project)


def automatic(profile):
    """The values of a profile view that select targets without a question, else None."""
    values = profile["effective"]
    return values if values and values[DONT_ASK] else None


def change(project, workflow, scopes, value, revision):
    """Store one complete profile in `scopes`, or remove it with None. Return the saved document.

    Everything else in the document stays as it is."""
    require(workflow in WORKFLOWS, "unknown cleanup profile")
    require(scopes and all(scope in SCOPES for scope in scopes), "a cleanup profile has the scope global or project")
    require("project" not in scopes or preferences.KEY.fullmatch(project), "the project scope needs a Git repository")
    require(value is None or is_profile(value), "a cleanup profile needs exactly its four true or false values")
    with preferences.locked_strategy() as path:
        data = preferences._read()
        require(view(data, project)["revision"] == revision, STALE)
        for scope in scopes:
            layer = _layer(data, scope, project)
            if value is not None:
                layer[workflow] = dict(value)
                if scope == "project":
                    data["project"][project] = layer
            elif workflow in layer:
                del layer[workflow]
                if scope == "project" and not layer:
                    del data["project"][project]
        preferences._write_atomic(path, data)
    return data
