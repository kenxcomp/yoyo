"""The table form of the disk audit."""
_TITLES = {
    "awaiting_qa": "Finished tasks without a finished cleanup",
    "settled_worktree": "Worktrees with a settled cleanup",
    "unproven_settlement": "Worktrees that look finished, without a proof",
    "active_output": "Active build outputs",
    "retained_output": "Retained build outputs",
    "orphan_output": "Build outputs that no task explains",
    "external": "Folders of other tools (for information only)",
}


def _size(count, complete=True):
    for unit in ("B", "kB", "MB", "GB"):
        if count < 1000 or unit == "GB":
            text = f"{count:.0f} {unit}" if unit == "B" else f"{count:.1f} {unit}"
            return text if complete else f">= {text}"
        count /= 1000


def _details(row):
    found = []
    if row.get("cleanup"):
        found.append(f"cleanup {row['cleanup']}")
    if row.get("entryCount") is not None:
        found.append(f"{row['entryCount']} entries")
    if row.get("oldestModifiedAt"):
        found.append(f"modified {row['oldestModifiedAt'][:10]} to {row['newestModifiedAt'][:10]}")
    return found + row["notes"]


def render(report):
    totals = report["totals"]
    lines = [f"Tasks: {_size(totals['allocatedBytes'], not totals['partial'])}, "
             f"other tools: {_size(totals['externalBytes'], not totals['partial'])}"]
    for category, title in _TITLES.items():
        rows = [row for row in report["rows"] if row["category"] == category]
        if not rows:
            continue
        lines += ["", title]
        for row in rows:
            owner = f"  [{row['repository']} {row['task']}]" if row["repository"] else ""
            lines.append(f"  {_size(row['allocatedBytes'], row['complete']):>12}  {row['path']}{owner}")
            lines += [f"{'':16}{text}" for text in _details(row)]
    if report["overlaps"]:
        lines += ["", "Counted only once"]
        lines += [f"  {item['path']} is inside {item['inside']}" for item in report["overlaps"]]
    if report["notes"]:
        lines += ["", "Notes", *(f"  {note}" for note in report["notes"])]
    if totals["partial"]:
        lines += ["", ">= marks a lower bound: the limit of time or entries was reached, or something could not be read."]
    lines += ["", "Nothing was changed. Files that share blocks are counted fully, so deleting them can free less."]
    return "\n".join(lines)
