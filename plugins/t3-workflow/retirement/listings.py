"""Thread listings: which projects are listed, and what one listing or its page chain proves."""
from itertools import repeat

from communication import host_response
from communication.contracts import require
from sidebar import observations

ALL = "*"
# What the listings can miss: a child that is idle, but has background work or waits for input. The Dry-Run names it.
IDLE_CHILDREN = "idle_children"
# Every status of the host that `sidebar/archive.py` does not call idle.
ACTIVE_STATUSES = ("preparing", "queued", "starting", "running", "waiting")


class Incomplete(ValueError):
    """A well-formed result that does not show everything. Any other ValueError here means a malformed one."""


# ---- which projects ----
def _subjects(sources):
    """The projects of several threads, each a set or None for unknown. One listing of all projects covers unknown."""
    return [ALL] if None in sources else sorted(set().union(*sources))


def guessed(projects):
    """{environment: subjects} from the recorded projects of each owned thread."""
    found = {}
    for (environment, _thread), names in projects.items():
        found.setdefault(environment, []).append(names)
    return {environment: _subjects(found[environment]) for environment in sorted(found)}


def living(guess, reads):
    """The subjects of one environment after its owned threads were read.

    `reads` has the thread of each usable read, None for a deleted thread and `...` for an unusable read. A project
    that only the records name is dropped: no owned thread is there, and the host lists no project that it does not know.
    """
    if guess == [ALL] or any(read is ... for read in reads):
        return guess
    return _subjects([{read["projectId"]} if observations.is_text(read.get("projectId")) else None
                      for read in reads if read and not read["archived"]])


# ---- pages ----
def _pages(result):
    """The pages of a result, or None for a plain array of rows."""
    pages = [result] if isinstance(result, dict) else result
    require(isinstance(pages, list), "not a listing")
    if not pages or not all(isinstance(page, dict) and "threads" in page for page in pages):
        return None
    require(all(isinstance(page["threads"], list) for page in pages), "invalid threads")
    return pages


def _is_count(value):
    return type(value) is int and value >= 0


def _cursor(value):
    """None, an offset, or a text that is no offset. The host sends numbers, and a saved page may hold them as text."""
    if value is None or _is_count(value):
        return value
    require(isinstance(value, str) and value, "invalid nextCursor")
    return int(value) if value.isascii() and value.isdigit() and str(int(value)) == value else value


def _check_chain(pages):
    """A cursor is the offset of the next row, so the pages themselves show whether one of them is missing."""
    if not all(_is_count(page.get("total")) for page in pages):
        raise Incomplete("a page shows no total")
    if not all("nextCursor" in page for page in pages):
        raise Incomplete("a page shows no nextCursor")
    cursors, offset = [_cursor(page["nextCursor"]) for page in pages], 0
    if cursors[-1] is not None:
        raise Incomplete("the listing has more pages")
    for page, cursor in zip(pages[:-1], cursors):
        offset += len(page["threads"])
        # The host ends a listing with null, so a cursor at the page's own total or without progress contradicts itself.
        if not page["threads"] or cursor != offset or offset >= page["total"]:
            raise Incomplete("the pages do not follow each other")
    last = pages[-1]
    if last["threads"]:
        if offset + len(last["threads"]) != last["total"]:
            raise Incomplete("the last page does not end at its total")
    elif len(pages) > 1 or last["total"]:
        # It does not show its offset, so a page before it can be missing.
        raise Incomplete("the last page is empty")


def _rows(raw, projects=repeat(None)):
    """{thread ID: row}. `projects` has the project of the page of each row, or None."""
    rows = {}
    for item, project in zip(raw, projects):
        found = host_response.listing_row(item, project)
        row = {**observations.project_row(found), "parent": found["parentThreadId"],
               "waits": found["blockedOnThreadWait"], "showsRun": found["showsRun"]}
        require(rows.setdefault(row["threadId"], row) == row, "two different rows for one thread")
    return rows


def _read_pages(pages):
    _check_chain(pages)
    projects = [host_response.page_project(page) for page in pages]
    rows = _rows([row for page in pages for row in page["threads"]],
                 [project for page, project in zip(pages, projects) for _row in page["threads"]])
    # Only between two requests can a thread come, go or appear twice.
    if len(pages) == 1 and len(rows) != pages[0]["total"]:
        raise Incomplete("the page has fewer threads than its total")
    return rows


def read(result, subject):
    """{thread ID: row} of a complete listing of the project, or of all projects."""
    pages = _pages(result)
    rows = _rows([result] if isinstance(result, dict) else result) if pages is None else _read_pages(pages)
    if subject != ALL:
        require(all(page.get("projectId") in (None, subject) for page in pages or ())
                and all(row["projectId"] == subject for row in rows.values()), "a listing of another project")
    return rows


def read_active(result):
    """The rows of one complete response. Between two pages an active thread could move out of sight."""
    pages = _pages(result)
    require(pages is not None, "not a listing page")
    if len(pages) > 1:
        raise Incomplete("the active threads are not one page")
    return _read_pages(pages)


def check_totals(result):
    """The rule for a run that was confirmed before its Dry-Run named `idle_children`: nothing moved between pages."""
    pages = _pages(result) or ()
    listed = {row["threadId"] for page in pages for row in page["threads"]}
    if any(page["total"] != len(listed) for page in pages):
        raise Incomplete("the listing changed while it was read")
