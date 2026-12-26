"""The requirement brief, the task card, and the messages that are rendered from them."""
from communication.contracts import require
from sidebar.observations import is_text

from . import guard, host

BRIEF = {"goal": str, "lockedDecisions": list, "nonGoals": list, "context": str, "contracts": list,
         "acceptanceEvidence": list, "assumptions": list}
CARD = {"title": str, "goal": str, "lockedDecisions": list, "nonGoals": list, "authorization": list,
        "workspaceRules": list, "completionEvidence": list}
_TITLES = {"goal": "Goal", "lockedDecisions": "Locked decisions", "nonGoals": "Non-Goals", "context": "Context",
           "contracts": "Cross-repo contracts", "acceptanceEvidence": "Acceptance evidence",
           "assumptions": "Remaining assumptions", "authorization": "Authorization",
           "workspaceRules": "Workspace rules", "completionEvidence": "Completion evidence"}
_INTAKE = {
    "existing": ["Compare the Target section with `group board --lead` for your own thread. On a difference decline, "
                 "do no work and tell the source lead."],
    "new": ["Bootstrap exactly the target ref and stream of the Target section first, with an explicit `--stream`. "
            "Then check that your own group has this slot.",
            "If the bootstrap is refused, stop before any dispatch. Report your own thread link and the refusal to "
            "the source lead."],
    "named": ["Run `group board --lead` for your own thread. Continue here only when it leads an active group. "
              "Otherwise tell the user and do no work."],
}
_RULES = ["Ignore this message when you have already accepted its handoff ID.",
          "Inspect your codebase before you plan.",
          "The locked decisions are settled. Do not ask the user about them again.",
          "Run your own confirmation card and dispatch. The source lead does not wait for you."]
_REPORT = ["Report only in the final reply of each turn. Send no thread message to the source repository.",
           "Every final reply has the first line of this message, one line `Kind: progress`, `Kind: decision` or "
           "`Kind: result`, and the full content.",
           "A question ends the turn. It has at least two options and a recommendation."]


def read(path, option, shape):
    """A closed object of texts and lists of texts, none of them empty."""
    data = host.load(path, option)
    require(isinstance(data, dict) and data.keys() == shape.keys(), f"{option} needs exactly: {', '.join(shape)}")
    for name, kind in shape.items():
        value = data[name]
        ok = is_text(value) if kind is str else isinstance(value, list) and value and all(map(is_text, value))
        require(ok, f"{option}: {name} is empty or has a wrong type")
    return data


def _items(rows):
    return "\n".join("- " + "\n  ".join(row.strip().splitlines()) for row in rows)


def _lines(rows):
    return "\n".join(f"- {name}: {' '.join(value.split())}" for name, value in rows)


def _sections(data):
    return [(_TITLES[name], _items(value) if isinstance(value, list) else value.strip())
            for name, value in data.items() if name in _TITLES]


def _render(head, sections):
    return "\n\n".join([head, *(f"## {title}\n{body}" for title, body in sections)])


def target_lines(target):
    """The Target section of each form. The names are part of the contract."""
    slot = [("Target ref", target.get("targetRef", "")), ("Stream", target.get("stream") or "(default)")]
    return [("Form", target["form"]), *{
        "existing": lambda: [("Group", target["groupId"]), *slot, ("Lead thread", target["leadThreadId"])],
        "new": lambda: [("Project", target["projectId"]), *slot],
        "named": lambda: [("Thread", target["threadId"]), ("Environment", target["environmentId"])],
    }[target["form"]]()]


def handoff(handoff_id, source, target, brief):
    """The complete handoff message. `source` is Repo A's group record."""
    lead = source["leadThreadId"]
    origin = [("Project", source["project"]), ("Group", source["groupId"]), ("Lead thread", lead),
              ("Link", source.get("leadLink") or lead)]
    ordered = {name: brief[name] for name in BRIEF}
    return _render(f"T3_CROSS_REPO_HANDOFF_V1 {handoff_id}", [
        ("Source", _lines(origin)), ("Target", _lines(target_lines(target))), *_sections(ordered),
        ("Receiver rules", _items([*_INTAKE[target["form"]], *_RULES]))])


def worker(group_id, command_id, target, card):
    """The complete first message of a directly dispatched Worker."""
    branch = target["targetBranch"]
    where = [("Project", target["projectId"]), ("Target branch", branch), ("Base", f"origin/{branch}")]
    ordered = {name: card[name] for name in CARD}
    return _render(guard.marker(group_id, command_id), [
        ("Task", card["title"].strip()), ("Target", _lines(where)), *_sections(ordered), ("Reports", _items(_REPORT))])
