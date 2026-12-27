"""The marked cleanup message and receipt of Workers that no Dispatcher can clean: version 1 and closed groups."""
import os
import re

from communication.contracts import decode, digest
from communication.group_store import normalize_worktree_path

from . import gitfacts, messages

LISTS = ("removedWorktrees", "deletedBranches", "retained")
TEXTS = ("marker", "worktreePath", "headSha", "diskFreeSummary", "summary")
FLAGS = ("inputsUnchanged", "gitStatusClean")
RECEIPT = """
Run `python3 -B {cli} check-inputs --expect {digest}` in the worktree before the first deletion.
- If the inputs changed or the check fails, delete nothing and set `inputsUnchanged` and `gitStatusClean` to false.
- Remove only resources that the ownership manifest of this worktree records. Report all others under `retained`.
- Remove also Git's entry of a recorded child worktree whose folder is already gone.
- Record the disposition of every resource in the manifest, also of one that you keep.
- Write no group receipt.

End this run with one JSON object, alone or in one fenced `json` block. All fields are required and no other is allowed:
{{"marker": "{marker}", "worktreePath": "<path>", "headSha": "<commit>", "inputsUnchanged": true, "gitStatusClean": true,
"removedWorktrees": [], "deletedBranches": [], "retained": [], "diskFreeSummary": "<free space>", "summary": "<result>"}}
"""


def marker(plan_digest, item):
    return f"[t3-coordinator-cleanup:{plan_digest[:12]}:{digest(item)[:12]}]"


def message(plan_digest, item, path, head, inputs, cli):
    mark = marker(plan_digest, item.name)
    return "\n".join(["/t3-task-cleanup", mark, f"Task: {item.task_id}", f"Worktree: {path}", f"Expected HEAD: {head}",
                      f"Input digest: {inputs}"]) + "\n" + RECEIPT.format(cli=cli, digest=inputs, marker=mark)


def parse_receipt(text):
    """The closed receipt of a final reply, or None."""
    fenced = re.findall(r"^```json[ \t]*\n(.*?)^```[ \t]*$", text or "", re.DOTALL | re.MULTILINE)
    if len(fenced) > 1:
        return None
    try:
        data = decode(fenced[0] if fenced else text or "")
    except (ValueError, RecursionError):
        return None
    # The list of build outputs is accepted for the Workers of a newer skill text. Nothing here checks it.
    outputs = data.pop("buildOutputs", []) if isinstance(data, dict) else None
    if not isinstance(outputs, list) or set(data) != {*LISTS, *TEXTS, *FLAGS}:
        return None
    valid = (all(isinstance(data[name], str) and data[name].strip() for name in TEXTS)
             and all(isinstance(data[name], bool) for name in FLAGS)
             and all(isinstance(data[name], list) and all(isinstance(x, str) for x in data[name]) for name in LISTS))
    return data if valid else None


def _receipt_failure(receipt, step, local):
    """Why the receipt does not prove this cleanup, or None."""
    before = step["before"]
    try:
        same = normalize_worktree_path(receipt["worktreePath"]) == normalize_worktree_path(before["worktree"])
    except ValueError:
        same = False
    if receipt["marker"] != before["marker"] or not same:
        return "cleanup_failed"
    if not receipt["inputsUnchanged"]:
        return "inputs_changed"
    if not receipt["gitStatusClean"] or receipt["headSha"] != before["head"]:
        return "cleanup_failed"
    # A deleted folder that Git still lists is not removed.
    remaining = [path for path in receipt["removedWorktrees"] if os.path.realpath(path) in local.registered
                 or gitfacts.path_class(path, local.common, local.registered) != gitfacts.MISSING]
    return "cleanup_failed" if remaining else None


def outcome(unit, step):
    """(state, value) of the outstanding cleanup message.

    States: `unsent`, `running`, `failed` with a halt reason, `evidence` with an evidence code and `done` with the
    claimed proof. It counts only when `WorkerView` accepts it, like every proof of the ledger.
    """
    key = step["environmentId"], step["threadId"]
    view = unit.workers.get(key)
    read = unit.evidence.get("messages", key[1], key[0])
    if view is None or not view.thread or read is None:
        return "evidence", "evidence_missing"
    window = read.after_run(step["before"]["latestRunId"])
    if window is None:
        return "evidence", "evidence_missing"
    runs = messages.marked_runs(read, window, step["before"]["marker"], unit.scope.thread)
    if not runs:
        # A new run without the marker is work of somebody else. The comparison of the unit reports it.
        return "unsent", None
    if len(runs) > 1:
        return "failed", "cleanup_ambiguous"
    run = runs[0]
    if view.busy:
        return "running", None
    if view.thread["latestRunId"] != run:
        return "failed", "confirmation_void"
    if read.runs.get(run, {}).get("status") != "completed":
        return "failed", "cleanup_failed"
    receipt = parse_receipt(messages.final_reply(window, run))
    if receipt is None:
        return "failed", "cleanup_receipt_missing"
    failure = _receipt_failure(receipt, step, unit.local)
    if failure or view.tree_error or view.tree is None:
        return "failed", failure or "cleanup_failed"
    return "done", {"thread": key[1], "runId": run, "head": receipt["headSha"], "ownership": view.tree["ownership"],
                    "children": gitfacts.child_rows(view.tree),
                    **{name: receipt[name] for name in (*LISTS, "diskFreeSummary")}}
