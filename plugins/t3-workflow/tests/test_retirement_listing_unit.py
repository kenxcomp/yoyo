"""Unit tests of the host facts of a retirement: run counts, listing pages, listed projects and merged rows."""
from copy import deepcopy
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from sidebar_support import DISPATCHER, HOST, LEAD, LOCAL, REMOTE, TASK, WORKER

from sidebar import archive
from retirement import admission, evidence, facts, gitfacts, listings, plan, scope
from retirement_support import RetirementFixture


def thread(**fields):
    return {**deepcopy(HOST["show"]["thread"]), **fields}


def reads(row):
    """The thread of one read, or the code that makes it unusable."""
    try:
        return evidence._read_thread({"thread": row}, {"subject": row["threadId"]}, None)
    except evidence.Unusable as exc:
        return exc.code
    except ValueError:
        return "evidence_invalid"


def row(name, project="project-a", **fields):
    return {**deepcopy(HOST["listRow"]), "threadId": name, "projectId": project, **fields}


def page(names, total, cursor=None, **fields):
    return {"threads": [row(name) for name in names], "total": total, "nextCursor": cursor, **fields}


def lists(result, subject="*"):
    """The listed thread IDs, or the code that makes the listing unusable."""
    try:
        return sorted(listings.read(result, subject))
    except listings.Incomplete:
        return "evidence_missing"
    except ValueError:
        return "evidence_invalid"


def without(data, name):
    return {key: value for key, value in data.items() if key != name}


class RunCounts(unittest.TestCase):
    RUN = "run:thread:thread-worker:ordinal:357"

    def test_the_last_number_may_be_ahead_of_the_count(self):
        for count in (354, 357, 358, 0):
            row = thread(latestRunId=self.RUN, runCount=count)
            self.assertEqual(reads(row), row)

    def test_an_unusable_count_or_run_stays_unusable(self):
        for count in (-1, True, "354", None, 3.0):
            with self.subTest(count):
                self.assertEqual(reads(thread(latestRunId=self.RUN, runCount=count)), "evidence_invalid")
        row = thread(latestRunId=self.RUN)
        del row["runCount"]
        self.assertEqual(reads(row), "evidence_missing")
        self.assertEqual(reads(thread(latestRunId="run without number")), "evidence_missing")

    def test_only_a_higher_count_proves_a_lost_message(self):
        def lost(count, latest=self.RUN):
            return facts.WorkerView.lost_message.fget(SimpleNamespace(thread={"runCount": count, "latestRunId": latest}))
        self.assertEqual([lost(count) for count in (354, 357, 358)], [False, False, True])
        self.assertEqual([lost(0, None), lost(1, None)], [False, True])

    def test_the_note_says_when_the_comparison_shows_nothing(self):
        def notes(**fields):
            view = SimpleNamespace(archived=False, uncleaned=[], tree_error=None, thread=thread(**fields),
                                   place=SimpleNamespace(kind=gitfacts.FOREIGN))
            return plan._notes(view)
        self.assertEqual(notes(latestRunId=self.RUN, runCount=354), ["lost_message_not_checked"])
        for fields in ({"latestRunId": self.RUN, "runCount": 357}, {"latestRunId": None, "runCount": 0}):
            self.assertEqual(notes(**fields), [])


class Pages(unittest.TestCase):
    """Every row of the page table. A cursor is the offset of the next row."""
    INVALID, MISSING = "evidence_invalid", "evidence_missing"

    def check(self, cases, subject="*"):
        for name, (result, expected) in cases.items():
            with self.subTest(name):
                self.assertEqual(lists(result, subject), expected)

    def test_malformed_pages(self):
        good = page("a", 1)
        self.check({"threads is no list": ({**good, "threads": {}}, self.INVALID),
                    "a page and a row": ([good, row("b")], self.INVALID),
                    "a row and a page": ([row("b"), good], self.INVALID),
                    "an empty object": ({}, self.INVALID),
                    "an empty page of an invalid project": ({**page("", 0), "projectId": 1}, self.INVALID),
                    "a text": ("threads", self.INVALID)})

    def test_totals(self):
        for total in (None, -1, True, "1", 1.0):
            self.check({repr(total): (page("a", total), self.MISSING)})
        self.check({"absent": (without(page("a", 1), "total"), self.MISSING),
                    "absent on an earlier page": ([without(page("a", 2, 1), "total"), page("b", 2)], self.MISSING)})

    def test_cursors(self):
        two = page("b", 2)
        self.check({"absent": (without(page("a", 1), "nextCursor"), self.MISSING),
                    "absent on an earlier page": ([without(page("a", 2), "nextCursor"), two], self.MISSING),
                    "opaque on the last page": (page("a", 1, "more"), self.MISSING),
                    "number on the last page": (page("a", 2, 1), self.MISSING),
                    "null on an earlier page": ([page("a", 2), two], self.MISSING),
                    "opaque on an earlier page": ([page("a", 2, "more"), two], self.MISSING)})
        for cursor in (True, False, -1, 1.0, "", [], {}):
            self.check({f"{cursor!r} last": (page("a", 1, cursor), self.INVALID),
                        f"{cursor!r} earlier": ([page("a", 2, cursor), two], self.INVALID)})

    def test_adjacent_pages(self):
        first, second, third = page("ab", 5, 2), page("cd", 5, 4), page("e", 5)
        self.check({"complete": ([first, second, third], list("abcde")),
                    "decimal text": ([page("a", 2, "1"), page("b", 2)], ["a", "b"]),
                    "no canonical number": ([page("a", 2, "01"), page("b", 2)], self.MISSING),
                    "a middle page is missing": ([first, third], self.MISSING),
                    "the first page is missing": ([second, third], self.MISSING),
                    "the last page is missing": ([first, second], self.MISSING),
                    "wrong order": ([second, first, third], self.MISSING),
                    "a cursor at its own total": ([page("a", 1, 1), page("b", 2)], self.MISSING),
                    "a page without progress": ([page("", 2, 0), page("ab", 2)], self.MISSING),
                    "a page twice": ([first, first, second, third], self.MISSING)})

    def test_the_last_page(self):
        self.check({"short of its total": ([page("a", 3, 1), page("b", 3)], self.MISSING),
                    "beyond its total": ([page("a", 1, 1), page("b", 1)], self.MISSING),
                    "empty": ([page("a", 1, 1), page("", 1)], self.MISSING),
                    "empty with total 0": ([page("a", 1, 1), page("", 0)], self.MISSING),
                    "only page, nothing listed": (page("", 0), []),
                    "only page, rows missing": (page("", 1), self.MISSING)})

    def test_a_set_that_changed_between_two_pages(self):
        self.check({"grew": ([page("ab", 3, 2), page("cd", 4)], list("abcd")),
                    "shrank": ([page("ab", 5, 2), page("cd", 4)], list("abcd")),
                    "moved": ([page("ab", 4, 2), page("bc", 4)], list("abc"))})

    def test_one_page_cannot_change(self):
        self.check({"repeated": (page("aa", 2), self.MISSING), "fewer": (page("a", 2), self.MISSING),
                    "in a list": ([page("a", 1)], ["a"])})

    def test_two_different_rows_of_one_thread(self):
        other = {**page("", 3), "threads": [row("b", status="running"), row("c")]}
        self.check({"across pages": ([page("b", 3, 1), other], self.INVALID),
                    "in an array": ([row("b"), row("b", status="running")], self.INVALID)})

    def test_a_malformed_parent(self):
        for parent in (7, True, [], {}, "", " "):
            self.check({repr(parent): ({**page("", 1), "threads": [row("a", parentThreadId=parent)]}, self.INVALID)})
        for parent in (None, "thread-coordinator"):
            self.check({repr(parent): ({**page("", 1), "threads": [row("a", parentThreadId=parent)]}, ["a"])})

    def test_an_array_without_pages(self):
        self.check({"rows": ([row("a"), row("b")], ["a", "b"]), "empty": ([], [])})

    def test_a_listing_of_one_project(self):
        foreign = {**page("a", 2), "threads": [row("a"), row("b", "project-b")]}
        self.check({"its rows": (page("a", 1, projectId="project-a"), ["a"]), "no page project": (page("a", 1), ["a"]),
                    "another page project": (page("a", 1, projectId="project-b"), self.INVALID),
                    "a foreign row": (foreign, self.INVALID),
                    "a foreign row in an array": (foreign["threads"], self.INVALID),
                    "a row without project": ([row("a", None)], self.INVALID)}, "project-a")
        self.check({"every project": (foreign, ["a", "b"])})


class ActiveChildren(unittest.TestCase):
    def read(self, result):
        try:
            return sorted(listings.read_active(result))
        except listings.Incomplete:
            return "incomplete"
        except ValueError:
            return "invalid"

    def test_only_one_complete_response_counts(self):
        cases = {"one page": (page("ab", 2), ["a", "b"]), "nothing active": (page("", 0), []),
                 "in a list": ([page("a", 1)], ["a"]), "cut": (page("a", 2, 1), "incomplete"),
                 "fewer than its total": (page("a", 2), "incomplete"),
                 "two pages": ([page("a", 2, 1), page("b", 2)], "incomplete"),
                 "an array": ([row("a")], "invalid"), "an empty array": ([], "invalid"), "a number": (7, "invalid")}
        for name, (result, expected) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.read(result), expected)

    def test_a_malformed_parent_hides_no_child(self):
        self.assertEqual(self.read({**page("", 1), "threads": [row("a", status="running", parentThreadId=7)]}), "invalid")

    def test_active_and_idle_statuses_cover_each_other(self):
        self.assertFalse(set(listings.ACTIVE_STATUSES) & set(archive.IDLE_STATUSES))
        self.assertEqual({*listings.ACTIVE_STATUSES, *archive.IDLE_STATUSES}, {
            "preparing", "queued", "starting", "running", "waiting", "idle", "completed", "failed", "cancelled",
            "interrupted"} | set(archive.IDLE_STATUSES))


class Projects(unittest.TestCase):
    def test_the_first_guess(self):
        key, other, far = (LOCAL, "a"), (LOCAL, "b"), (REMOTE, "c")
        cases = [({key: {"p"}, other: {"p"}}, {LOCAL: ["p"]}),
                 ({key: {"p"}, other: {"q", "p"}, far: {"r"}}, {LOCAL: ["p", "q"], REMOTE: ["r"]}),
                 ({key: {"p"}, other: None, far: {"r"}}, {LOCAL: ["*"], REMOTE: ["r"]})]
        for recorded, expected in cases:
            self.assertEqual(listings.guessed(recorded), expected)

    def test_the_reads_decide(self):
        here, moved = thread(projectId="p", archived=False), thread(projectId="q", archived=False)
        gone = thread(projectId="old", archived=True)
        cases = {"every project is real": (["p"], [here, here], ["p"]), "a recorded one is stale": (["p", "x"], [here], ["p"]),
                 "a thread moved": (["p"], [here, moved], ["p", "q"]), "an archived one": (["old", "p"], [here, gone], ["p"]),
                 "a deleted one": (["old", "p"], [here, None], ["p"]), "nothing is left": (["old"], [gone, None], []),
                 "an unusable read": (["p", "x"], [here, ...], ["p", "x"]),
                 "a read without project": (["p"], [here, without(here, "projectId")], ["*"]),
                 "a read with null": (["p"], [thread(projectId=None, archived=False)], ["*"]),
                 "an archived one without project": (["p"], [here, thread(projectId=None, archived=True)], ["p"]),
                 "every project stays": (["*"], [here], ["*"])}
        for name, (guess, reads_, expected) in cases.items():
            with self.subTest(name):
                self.assertEqual(listings.living(guess, reads_), expected)

    def test_a_read_shows_its_project(self):
        for project, expected in (("p", True), (None, True), (7, False), (["p"], False)):
            row_ = thread(projectId=project)
            self.assertEqual(reads(row_), row_ if expected else "evidence_invalid")
        self.assertEqual(reads(without(thread(), "projectId")), without(thread(), "projectId"))


def item(mode="local-direct-legacy", *, kind=scope.ACTIVE, environment=LOCAL, flow=None, project="project-a"):
    group = {"groupId": "g", "project": project, "commands": {}}
    use = SimpleNamespace(group=group, entry={"transportMode": mode}, repository=SimpleNamespace(cwd="."))
    return scope.Item("g/task", kind, "task", (environment, WORKER), flow=flow or {},
                      use=None if kind == scope.VERSION1 else use)


class RecordedProjects(unittest.TestCase):
    def projects(self, *items, groups=(), unbound=(), key=None):
        unit = scope.Scope(LEAD, groups=[{"groupId": str(n), "project": name} for n, name in enumerate(groups)],
                           unbound=list(unbound), dispatchers=[scope.Dispatcher(DISPATCHER, "0", True)])
        if items:
            unit.workers[items[0].key] = scope.Worker(items[0].key, list(items))
        found = scope.recorded_projects(unit)
        self.assertEqual(set(found), unit.owned_keys)
        self.assertEqual(found[LOCAL, LEAD], found[LOCAL, DISPATCHER])
        return found[key or (items[0].key if items else (LOCAL, LEAD))]

    def test_the_coordinator_and_its_dispatchers(self):
        def record(*host):
            return item(kind=scope.VERSION1, flow={"host": list(host)})
        self.assertEqual(self.projects(groups=("p", "q")), {"p", "q"})
        own = LOCAL, LEAD
        self.assertEqual(self.projects(record("env", "r"), groups=("p",), key=own), {"p", "r"})
        self.assertEqual(self.projects(groups=("p",), unbound=(record("env", "r"),)), {"p", "r"})
        for unknown in (("p", None), ("p", ""), ("p", 7), ()):
            self.assertIsNone(self.projects(groups=unknown))
        self.assertIsNone(self.projects(groups=("p",), unbound=(record("env"),)))

    def test_a_local_worker(self):
        flow = {"host": ["env", "project-b"]}
        self.assertEqual(self.projects(item("local-v2", flow=flow)), {"project-a", "project-b"})
        self.assertEqual(self.projects(item(kind=scope.VERSION1, flow=flow)), {"project-b"})
        for mode in ("local-direct-legacy", "non-shared-legacy"):
            self.assertEqual(self.projects(item(mode)), {"project-a"})
        self.assertEqual(self.projects(item(), item("local-v2", flow=flow)), {"project-a", "project-b"})
        for unknown in (item("local-v2"), item(None), item("local-v2", flow={"host": None}), item(project=None),
                        item("local-v2", flow={"host": [None]}), item(kind=scope.VERSION1, flow={"task": "t"})):
            self.assertIsNone(self.projects(unknown))
            self.assertIsNone(self.projects(item(), unknown))

    def test_a_worker_of_another_repository_or_environment(self):
        from crossrepo import guard
        for environment in (LOCAL, REMOTE):
            far = item(guard.REMOTE_LEGACY, environment=environment)
            for target, expected in ({"projectId": "project-c"}, {"project-c"}), (None, None), ({}, None):
                with patch.object(guard, "frozen_target", return_value=target):
                    self.assertEqual(self.projects(far), expected)
            with patch.object(guard, "frozen_target", side_effect=ValueError("damaged")):
                self.assertIsNone(self.projects(far))
        self.assertIsNone(self.projects(item(environment=REMOTE)))


class Unit(unittest.TestCase):
    """The merged rows of several listings."""

    def unit(self, listed, active=(), threads=(LEAD,), project="p"):
        """`listed` maps a project to its rows, or to None for an unusable listing."""
        found = evidence.Evidence()
        for kind, answers in (("listing", listed), ("active_children", {"*": active})):
            for subject, rows in answers.items():
                found.ids[kind, LOCAL, subject] = f"{kind}-{subject}"
                if rows is not None:
                    found.results[kind, LOCAL, subject] = {r["threadId"]: r for r in listings._rows(rows).values()}
        for name in threads:
            found.ids["thread", LOCAL, name] = f"thread-{name}"
            found.results["thread", LOCAL, name] = thread(**{
                **{key: row(name)[key] for key in ("settled", "status", "latestRunId")}, "threadId": name,
                "projectId": project, "archived": False})
        owned = scope.Scope(LEAD, dispatchers=[scope.Dispatcher(name, "g", True) for name in threads if name != LEAD])
        with patch.object(evidence, "sessions", return_value=([], [])):
            return facts.Unit(SimpleNamespace(cwd=".", scope=owned, places={}), found, {})

    def problems(self, unit):
        return [(code, request) for code, request, _text in unit.evidence.problems]

    def test_the_rows_of_all_listings_are_one_map(self):
        unit = self.unit({"p": [row(LEAD, "p")], "q": [row("other", "q")]})
        self.assertEqual(self.problems(unit), [])
        self.assertEqual(set(unit.rows[LOCAL]), {LEAD, "other"})
        self.assertEqual(unit.row((LOCAL, LEAD))["threadId"], LEAD)

    def test_one_unusable_listing_hides_every_row(self):
        unit = self.unit({"p": [row(LEAD, "p")], "q": None})
        self.assertIsNone(unit.rows[LOCAL])
        self.assertIsNone(unit.row((LOCAL, LEAD)))

    def test_a_thread_in_two_listings(self):
        unit = self.unit({"p": [row(LEAD, "p")], "q": [row(LEAD, "q")]})
        self.assertEqual(self.problems(unit), [("evidence_invalid", "listing-q")])
        self.assertIsNone(unit.rows[LOCAL])

    def test_a_problem_names_a_requested_listing(self):
        for listed, project, expected in (({"p": [], "q": []}, "q", "listing-q"), ({"p": [], "q": []}, "x", "listing-p"),
                                          ({"*": []}, "p", "listing-*")):
            unit = self.unit(listed, project=project)
            self.assertEqual(self.problems(unit), [("evidence_missing", expected)])
            self.assertIsNone(unit.rows[LOCAL])

    def test_the_active_threads_show_children_and_nothing_else(self):
        def child(name, **fields):
            return row(name, "far", parentThreadId=LEAD, **fields)
        own = row(LEAD, "p")
        unit = self.unit({"p": [own, child("idle", status="completed"), child("asks", waitingForInput=True)]},
                         [child("far", status="running"), child("idle", status="running"),
                          row("foreign", status="running"), {**own, "status": "running", "pinned": None}])
        self.assertEqual(self.problems(unit), [])
        self.assertEqual(unit.children, ["asks", "far", "idle"])
        unit = self.unit({"p": []}, [own])
        self.assertEqual(self.problems(unit), [("evidence_missing", "listing-p")])


class Requests(RetirementFixture):
    """`scope`, `collect` and `load` ask for the same listings."""

    def setUp(self):
        super().setUp()
        self.gid = self.unit()
        self.member(self.gid)

    def listed(self, requests, kind="listing"):
        return [request for request in requests if request["kind"] == kind]

    def collect(self, directory):
        return admission.collect(self.repo, LEAD, directory)

    def save_missing(self, directory, missing):
        (directory / "raw").mkdir(exist_ok=True)
        for request in missing:
            result = self.answer(request)
            if result is not None:
                (directory / "raw" / f"{request['id']}.json").write_text(json.dumps(result))

    def test_scope_shows_the_recorded_project(self):
        requests = admission.scope(self.repo, LEAD)["requests"]
        listing, active = *self.listed(requests), *self.listed(requests, "active_children")
        self.assertEqual((listing["subject"], listing["args"], listing["argv"]),
                         ("project-1", {"projectId": "project-1", "includeSubagents": True, "limit": 100}, None))
        self.assertEqual((active["subject"], active["argv"]), ("*", None))
        self.assertEqual(active["args"], {"allProjects": True, "includeSubagents": True, "limit": 1000, "statuses": [
            "preparing", "queued", "starting", "running", "waiting"]})

    def test_a_worker_that_lives_elsewhere_costs_one_more_round(self):
        self.host.thread(WORKER)["projectId"] = "project-2"
        self.host.projects = {"project-1", "project-2"}
        directory = self.tmp / "evidence"
        self.save_missing(directory, self.collect(directory)["missing"])
        second = self.collect(directory)["missing"]
        self.assertEqual([(r["kind"], r["subject"]) for r in second], [("listing", "project-2")])
        self.save_missing(directory, second)
        self.assertEqual(self.collect(directory)["missing"], [])
        plan_ = admission.run_preflight(self.repo, LEAD, directory, [])
        self.assertFalse([code for code in plan_["reasons"] if code.startswith("evidence_")], plan_["blockers"])

    def test_an_old_run_keeps_its_wide_listing(self):
        local = facts.Local(self.repo, LEAD)

        def ledger(**fields):
            return {"outstanding": None, "summary": None, "confirmation": {"id": "c"}, "completed": False, "halt": None,
                    "plan": {}, **fields}

        def subjects(data):
            return [request["subject"] for request in self.listed(local.requests(data))]
        self.assertEqual(subjects(ledger()), ["*"])
        for data in (None, ledger(plan={"disclosed": ["idle_children"]}), ledger(completed=True),
                     ledger(halt={"reason": "x"})):
            self.assertEqual(subjects(data), ["project-1"])

        def moved(request, envelope):
            if request["kind"] == "listing":
                rows = envelope["result"]
                envelope["result"] = [{"threads": rows[:1], "total": 9, "nextCursor": 1},
                                      {"threads": rows[1:], "total": len(rows), "nextCursor": None}]
        wanted = local.requests(ledger())
        directory = self.evidence(scope={"collection": evidence.new_collection(LEAD), "requests": wanted}, mutate=moved)
        for fixed, codes in ((False, []), (True, ["evidence_missing"])):
            found = evidence.load(directory, wanted, "preflight", LEAD, local.origin, fixed_totals=fixed)
            self.assertEqual([code for code, _request, _text in found.problems], codes)


if __name__ == "__main__":
    unittest.main()
