"""Read-only non-autonomous Watchdog aggregator across all active groups & tasks (I-14, I-31)."""
from . import drift, kenotex_signal
from .group_store import autonomous_group_paths, read_private_json, scan_groups


def _is_group_autonomous_enabled(repo, group):
    sess_file, _ = autonomous_group_paths(repo, group["groupId"], group["targetRef"])
    if not sess_file.is_file() or sess_file.is_symlink():
        return False
    try:
        data = read_private_json(sess_file)
        return (data.get("enabled") is True
                and data.get("groupId") == group["groupId"]
                and data.get("targetRef") == group["targetRef"])
    except Exception:
        return False


def run_watchdog(repo, *, include_autonomous=False):
    """Strictly read-only unpaginated drift scan across all active non-autonomous groups (AC-7)."""
    active = [g for g in scan_groups(repo, strict=False) if g.get("status", "active") == "active"]
    kctx = kenotex_signal.KenotexCommandContext(total_budget_sec=2.0)
    checked = []
    skipped_autonomous = []
    groups_with_drift = []
    total_drifts = 0
    for g in active:
        gid = g["groupId"]
        if not include_autonomous and _is_group_autonomous_enabled(repo, g):
            skipped_autonomous.append({"groupId": gid, "targetRef": g["targetRef"], "stream": g.get("stream", "")})
            continue
        summary = drift.compute_group_drift(repo, g, kenotex_ctx=kctx)
        item = {
            "groupId": gid,
            "targetRef": g["targetRef"],
            "stream": g.get("stream", ""),
            "epoch": g.get("epoch"),
            "totalTasksScanned": summary["totalTasksScanned"],
            "hasDrift": summary["hasDrift"],
            "groupDrifts": summary["groupDrifts"],
            "taskDrifts": summary["taskDrifts"],
            "receiptErrors": summary["receiptErrors"],
        }
        checked.append(item)
        if summary["hasDrift"]:
            groups_with_drift.append(item)
            total_drifts += len(summary["groupDrifts"]) + sum(
                len(td["drifts"]) for td in summary["taskDrifts"].values()
            )
    return {
        "readOnly": True,
        "checkedGroupsCount": len(checked),
        "skippedAutonomousGroups": skipped_autonomous,
        "groupsWithDrift": groups_with_drift,
        "totalDriftCount": total_drifts,
    }
