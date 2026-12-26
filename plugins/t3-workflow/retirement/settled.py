"""Leftovers of a settled task: which ones the user may accept, and when they no longer keep their Worker."""
from communication.group_store import is_settled_hold
from sidebar import archive, records

CLOSED_ITEM = "closed_group_item"


def qualifies(unit, group, task_id):
    """Whether the task is settled, its cleanup is proven and nobody has worked on it since then."""
    use = next((use for use in unit.scope.repository.uses if use.group is group and use.task_id == task_id), None)
    return (use is not None and use.entry.get("status") == "settled" and use.intent.get("settled") is True
            and use.flow.get("pendingGroupConvergence") is None and not archive.cleanup_failures(use)
            and not any(item.use is use for view in unit.workers.values() for item in view.uncleaned))


def is_dead_hold(unit, group, command_id):
    """Whether nobody can execute this command any more, so that no wake of the Dispatcher can start it."""
    command = group["commands"][command_id]
    return is_settled_hold(group, command) and qualifies(unit, group, command.get("taskId"))


def _is_waived(unit, row, accepted):
    group, name = unit.scope.repository.find(row.group_id), f"{row.group_id}/{row.item_id}"
    if not row.own or not (is_dead_hold(unit, group, row.item_id) if row.code == "open_command"
                           else qualifies(unit, group, row.task_id)):
        return False
    # A closed group has one name for a command and a decision with the same ID, so it says nothing about either.
    both = all(row.item_id in dict(found) for found in (records.open_commands(group), records.open_decisions(group)))
    return f"{row.code}:{name}" in accepted or not both and f"{CLOSED_ITEM}:{name}" in accepted


def waived(unit, key, accepted, exempt=None):
    """Which of `open_command` and `open_decision` no longer count for this Worker.

    `accepted` are the names of accepted blockers. One item that is not accepted, or that is no leftover of the
    Worker's own settled tasks, keeps its code.
    """
    rows = archive.reaching(unit.scope.repository, key, exempt)
    return {row.code for row in rows} - {row.code for row in rows if not _is_waived(unit, row, accepted)}
