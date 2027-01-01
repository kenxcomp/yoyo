"""Saved host answers about a Worker: input limits, freshness, scope and the order of runs."""
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from communication import worker_observations as observations
from communication.worker_observations import classify_run_order, local_of, parse_env_field, utc_seconds

NOW = utc_seconds("2026-01-02T12:00:00Z")
WORKER, WORKTREE = "W1", "/work/task-1"


def run(number):
    return f"run:{WORKER}:ordinal:{number}"


def at(seconds):
    """The timestamp of a moment relative to NOW."""
    from datetime import datetime, timezone
    return datetime.fromtimestamp(NOW + seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def header(**changes):
    return {"threadId": WORKER, "projectId": "p1", "worktreePath": WORKTREE, "status": "completed",
            "latestRunId": run(1), "activeRunId": None, "pendingRequestCount": 0, **changes}


def read(thread=None, *, args=None, stamp=at(-10), recent=None, **changes):
    row = {"tool": observations.READ, "args": {"threadId": WORKER} if args is None else args,
           "result": {"thread": header(**changes) if thread is None else thread}}
    if recent is not None:
        row["result"]["recentRuns"] = recent
    return {**row, "observedAt": stamp} if stamp is not None else row


def failed(code, **args):
    return {"tool": observations.READ, "args": {"threadId": WORKER, **args}, "observedAt": at(-10),
            "result": {"_tag": "OrchestratorMcpFailure", "code": code, "message": "x"}}


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.count = 0

    def file(self, data):
        self.count += 1
        path = self.folder / f"input-{self.count}.json"
        path.write_text(data if isinstance(data, str) else json.dumps(data))
        return str(path)

    def load(self, *rows, **envelope):
        return observations.load([self.file({**envelope, "answers": list(rows)})])

    def observe(self, evidence, *, group=None, record=None, bound=run(1), archived=(), worktree=WORKTREE, worker=WORKER):
        local = local_of({"project": "p1", **(group or {})}, record or {}, worker, worktree)
        return evidence.observe(local, links=evidence.links([worker]), bound_run=bound, archived=set(archived), now=NOW)

    def seen(self, *rows, **options):
        found = self.observe(self.load(*rows), **options)
        return found.state, found.reason

    def reasons(self, paths):
        return [row["reason"] for row in observations.load(paths).unattached_errors()]


class Inputs(Case):
    def test_each_unusable_input_has_one_fixed_reason_and_hides_no_other(self):
        folder, link = str(self.folder), self.folder / "link"
        good = self.file({"answers": [read()]})
        link.symlink_to(good)
        fifo = self.folder / "fifo"
        os.mkfifo(fifo)
        bad = {self.file("{"): "invalid_json", self.file('{"a": 1, "a": 2}'): "invalid_json",
               self.file("[" * 100000): "invalid_json", self.file([]): "unknown_format",
               self.file({"x": 1}): "unknown_format", self.file({"answers": {}}): "invalid_envelope",
               self.file({"_tag": "OrchestratorMcpFailure", "code": "thread_not_found"}): "unattributed_host_failure",
               folder: "not_a_regular_file", str(fifo): "not_a_regular_file", str(link): "unreadable_input",
               str(self.folder / "missing"): "unreadable_input"}
        for path, reason in bad.items():
            with self.subTest(path=path):
                evidence = observations.load([path, good])
                self.assertEqual(evidence.unattached_errors(), [{"source": 0, "reason": reason}])
                self.assertEqual(self.observe(evidence).state, "idle")

    def test_limits_of_bytes_rows_and_reported_errors(self):
        with mock.patch.object(observations, "MAX_BYTES", 20):
            self.assertEqual(self.reasons([self.file({"answers": [read()]})]), ["input_too_large"])
        with mock.patch.object(observations, "MAX_ROWS", 2):
            page = {"threads": [{"threadId": "a"}, {"threadId": "b"}]}
            self.assertEqual(self.reasons([self.file(page)]), ["too_many_rows"])
        rows = [{"tool": 1}] * 30
        self.assertEqual(len(self.load(*rows).unattached_errors()), observations.MAX_ERRORS)

    def test_stdin_is_one_source_and_can_be_named_once(self):
        raw = json.dumps({"answers": [read()]}).encode()
        with mock.patch.object(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(raw))):
            self.assertEqual(self.observe(observations.load(["-"])).state, "idle")
        with self.assertRaisesRegex(ValueError, "at most once"):
            observations.load(["-", "-"])

    def test_defects_belong_to_the_worker_that_they_name(self):
        for row, reason in (({"tool": observations.READ, "args": {"threadId": WORKER}}, "invalid_answer"),
                            (read(thread={"threadId": WORKER}), "malformed_thread_read"),
                            ({"tool": observations.LIST, "observedAt": at(0),
                              "result": {"threads": [{"threadId": WORKER, "settled": "no"}]}}, "malformed_thread_row")):
            with self.subTest(reason=reason):
                evidence = self.load(row)
                self.assertEqual(self.observe(evidence).defects, (reason,))
                self.assertEqual(evidence.unattached_errors(), [])
                evidence = self.load(row)
                self.assertEqual(self.observe(evidence, worker="other").defects, ())
                self.assertEqual([item["reason"] for item in evidence.unattached_errors()], [reason])


class Freshness(Case):
    def test_per_answer_observed_at_prevents_batch_timestamp_refresh_and_enforces_skew_bounds(self):
        """I-39: the time of a batch never refreshes an answer that has its own time."""
        for age, expected in ((5, None), (6, "future_observation"), (0, None), (-120, None), (-121, "stale_observation")):
            with self.subTest(age=age):
                self.assertEqual(self.seen(read(stamp=at(age)))[1], expected)
        other = dict(read(stamp=at(-1)), args={"threadId": "W2"})
        other["result"] = {"thread": header(threadId="W2")}
        batch = self.load(read(stamp=at(-500)), other, observedAt=at(0))
        self.assertEqual(self.observe(batch).reason, "stale_observation")
        self.assertEqual(self.observe(batch, worker="W2").state, "idle")
        # The time of the envelope counts for an answer without its own.
        self.assertEqual(self.observe(self.load(read(stamp=None), observedAt=at(-119))).state, "idle")
        for stamp in ("yesterday", 5, "2026-01-02T12:00:00", "2026-01-02T12:00:00+02:00", "2026-13-02T12:00:00Z"):
            with self.subTest(stamp=stamp):
                self.assertEqual(self.seen(read(stamp=stamp))[1], "invalid_observed_at")

    def test_an_explicit_null_is_a_broken_time_and_not_a_missing_one(self):
        """I-39: a null neither takes the time of the batch nor counts as an answer without a time."""
        null = {**read(stamp=None), "observedAt": None}
        bare = read(stamp=None)
        for name, row, envelope, expected in (
                ("null in a timed batch", null, dict(observedAt=at(0)), "invalid_observed_at"),
                ("null without a batch time", null, {}, "invalid_observed_at"),
                ("null of the batch", bare, dict(observedAt=None), "invalid_observed_at"),
                ("no time at all", bare, {}, "unverified_capture_time"),
                ("own time in a batch with a null", read(), dict(observedAt=None), None)):
            with self.subTest(case=name):
                self.assertEqual(self.observe(self.load(row, **envelope)).reason, expected)

    def test_a_raw_answer_has_no_verified_time_in_a_file_or_on_stdin(self):
        raw = read()["result"]
        self.assertEqual(self.observe(observations.load([self.file(raw)])).reason, "unverified_capture_time")
        with mock.patch.object(sys, "stdin", SimpleNamespace(buffer=io.BytesIO(json.dumps(raw).encode()))):
            self.assertEqual(self.observe(observations.load(["-"])).reason, "unverified_capture_time")

    def test_utc_seconds(self):
        self.assertEqual(utc_seconds("1970-01-01T00:00:01.5Z"), 1.5)
        self.assertEqual(utc_seconds("1970-01-01T00:00:01+00:00"), 1)
        for text in (None, 1, "", "1970-01-01", "1970-01-01T00:00:01Z\n", "1970-02-30T00:00:01Z"):
            self.assertIsNone(utc_seconds(text))


class Scope(Case):
    def test_local_environment_matching_with_lead_link_anchor_and_args_env(self):
        """I-35: a broken value never means this machine, and one anchor decides for all answers."""
        link = lambda name, thread: f"[x](t3-thread://v2/{name}/{thread})"
        from communication.lead_evidence import environment_of
        self.assertEqual(environment_of({"link": link("env-a", WORKER)}), "env-a")
        for host in (False, 0, [], {}, [7], [[]]):
            with self.subTest(host=host):
                self.assertEqual(self.seen(read(), record={"host": host})[1], "invalid_environment_value")
        for host in (None, ["local", "p1"], [None, "p1"], ["", "p1"]):
            with self.subTest(host=host):
                self.assertEqual(self.seen(read(), record={"host": host})[0], "idle")
        for value in (7, False, [], {}):
            with self.subTest(argument=value):
                self.assertEqual(self.seen(read(args={"threadId": WORKER, "environmentId": value}))[1],
                                 "invalid_environment_value")
        anchored = {"environment": "local", "leadLink": link("env-a", "L1")}
        shown = lambda name, **args: read(args={"threadId": WORKER, **args}, link=link(name, WORKER))
        for name, row, options, expected in (
                ("literal local with a concrete anchor", shown("env-a"), dict(group=anchored), None),
                ("named anchor", shown("env-a", environmentId="env-a"), dict(group=anchored), None),
                ("no link with an anchor", read(), dict(group=anchored), None),
                ("foreign link", shown("env-b"), dict(group=anchored), "environment_mismatch"),
                ("foreign argument", shown("env-a", environmentId="env-b"), dict(group=anchored), "environment_mismatch"),
                ("two anchors", shown("env-a"), dict(group=anchored, record={"host": ["env-b", "p1"]}),
                 "conflicting_environment_anchor"),
                ("unanchored argument", read(args={"threadId": WORKER, "environmentId": "env-b"}), {},
                 "environment_mismatch"),
                ("unanchored link with the same project", shown("env-b"), {}, None)):
            with self.subTest(case=name):
                self.assertEqual(self.seen(row, **options)[1], expected)
        bare = {name: value for name, value in header(link=link("env-b", WORKER)).items()
                if name not in ("projectId", "worktreePath")}
        self.assertEqual(self.seen(read(bare))[1], "unverified_environment_link")
        self.assertEqual(self.seen(shown("env-a"), shown("env-b"))[1], "conflicting_environment_link")
        self.assertEqual(self.seen(failed("thread_not_found")), ("gone", None))
        self.assertEqual(self.seen(failed("thread_not_found", environmentId="env-b"))[1], "environment_mismatch")
        self.assertEqual(self.seen(failed("timeout"))[1], "host_failure")

    def test_environment_field(self):
        for value, expected in ((None, ("local", None)), (" local ", ("local", None)), ("", ("local", None)),
                                ("env", ("concrete", "env")), (0, ("invalid", None)), (False, ("invalid", None))):
            self.assertEqual(parse_env_field(value), expected)

    def test_an_answer_about_another_thread_project_or_worktree(self):
        self.assertEqual(self.seen(read(projectId="p2"))[1], "project_mismatch")
        self.assertEqual(self.seen(read(worktreePath="/work/other"))[1], "worktree_mismatch")
        self.assertEqual(self.seen(read(args={"threadId": "W2"}))[1], "thread_mismatch")
        self.assertEqual(self.observe(self.load(read()), worker="W9"), observations.Observation("unknown"))


class Liveness(Case):
    def test_idle_needs_every_field_and_work_is_a_veto(self):
        for name in ("activeRunId", "pendingRequestCount"):
            thread = header()
            del thread[name]
            with self.subTest(missing=name):
                self.assertEqual(self.seen(read(thread))[1], "missing_liveness_evidence")
        for changes in (dict(activeRunId=""), dict(pendingRequestCount=False), dict(pendingRequestCount=None)):
            with self.subTest(changes=changes):
                found = self.observe(self.load(read(**changes)))
                self.assertEqual(found.state, "unknown")
                self.assertTrue(found.reason == "missing_liveness_evidence" or found.defects, found)
        for name in ("waitingForInput", "blockedOnThreadWait", "pendingBackgroundTasks"):
            with self.subTest(null=name):
                self.assertEqual(self.seen(read(**{name: None}))[1], "missing_liveness_evidence")
        for changes in (dict(status="running"), dict(activeRunId=run(1)), dict(pendingRequestCount=1),
                        dict(waitingForInput=True), dict(blockedOnThreadWait=True),
                        dict(pendingBackgroundTasks=[{"taskId": "b"}])):
            with self.subTest(work=changes):
                self.assertEqual(self.seen(read(**changes)), ("busy", None))
                self.assertEqual(self.seen(read(), read(**changes))[1], "conflicting_answers")
        self.assertEqual(self.seen(read(), failed("thread_not_found"))[1], "conflicting_answers")

    def test_a_listing_can_only_show_work(self):
        def listing(stamp=at(-1), **row):
            page = {"projectId": "p1", "threads": [{"threadId": WORKER, "title": "x", "status": "completed",
                                                    "pinned": False, "settled": False, "snoozed": False,
                                                    "archived": False, **row}]}
            answer = {"tool": observations.LIST, "args": {}, "result": page}
            return answer if stamp is None else {**answer, "observedAt": stamp}
        self.assertEqual(self.seen(listing()), ("unknown", None))
        self.assertEqual(self.seen(listing(stamp=None)), ("unknown", "unverified_capture_time"))
        self.assertEqual(self.seen(listing(status="running")), ("busy", None))
        self.assertEqual(self.seen(listing(), read())[0], "idle")
        self.assertEqual(self.seen(listing(status="running"), read())[1], "conflicting_answers")

    def test_the_newest_usable_answer_wins(self):
        found = self.observe(self.load(read(stamp=at(-5), latestRunId=run(2)), read(stamp=at(-50))))
        self.assertEqual((found.latest_run, found.relation, found.observed_at), (run(2), "later", at(-5)))

    def test_a_damaged_run_page_never_makes_an_idle_worker(self):
        whole = {"runId": run(1), "ordinal": 1, "status": "completed", "startedAt": at(-60)}
        self.assertEqual(self.seen(read(recent=[whole]))[0], "idle")
        later = {"runId": run(2), "ordinal": 2, "status": "cancelled", "startedAt": None}
        self.assertEqual(self.seen(read(recent=[later, whole]))[0], "idle")
        for name, page in (("no status", [{key: value for key, value in whole.items() if key != "status"}]),
                           ("null status", [{**whole, "status": None}]),
                           ("null ordinal", [{**whole, "ordinal": None}]),
                           ("broken start", [{**whole, "startedAt": 5}]),
                           ("invalid start string", [{**whole, "startedAt": "bad"}]),
                           ("cancelled after its start", [{**later, "startedAt": at(-30)}, whole])):
            with self.subTest(case=name):
                self.assertEqual(self.seen(read(recent=page)), ("unknown", "unorderable_run_id"))


class RunOrder(unittest.TestCase):
    def test_run_order_matrix_is_mutually_exclusive_and_rejects_contradictions(self):
        """I-36: only an ordered page makes a run equal to the bound one or later than it."""
        row = lambda name, number=None, status="completed", **fields: {
            "runId": name, **({} if number is None else {"ordinal": number}), "status": status, **fields}
        stale, broken = (None, "stale_run_generation"), (None, "unorderable_run_id")
        equal, later = ("equal", None), ("later", None)
        for name, latest, bound, archived, recent, expected in (
                ("equal", run(3), run(3), (), None, equal),
                ("later", run(4), run(3), (), None, later),
                ("earlier", run(2), run(3), (), None, stale),
                ("archived", run(2), run(1), (run(2),), None, stale),
                ("no latest run", None, run(1), (), None, stale),
                ("no bound run", run(1), None, (), None, broken),
                ("equal opaque IDs", "a", "a", (), None, equal),
                ("opaque IDs without a page", "b", "a", (), None, broken),
                ("opaque IDs in order", "b", "a", (), [row("b"), row("a")], later),
                ("opaque IDs with ordinals", "b", "a", (), [row("b", 2), row("a", 1)], later),
                ("opaque latest above an older page", "b", "a", (), [row("a", 1)], broken),
                ("latest row below the bound one", "a", "b", (), [row("b"), row("a")], broken),
                ("reversed rows with right ordinals", run(2), run(1), (), [row(run(1), 1), row(run(2), 2)], broken),
                ("wrong ordinal", run(2), run(1), (), [row(run(2), 9), row(run(1), 1)], broken),
                ("the same row twice", run(2), run(1), (), [row(run(2)), row(run(2))], broken),
                ("cancelled before its start", run(2), run(2), (), [row(run(3), 3, "cancelled"), row(run(2), 2)], equal),
                ("cancelled after its start", run(2), run(2), (),
                 [row(run(3), 3, "cancelled", startedAt=at(-5)), row(run(2), 2)], broken),
                ("opaque run cancelled after its start", "a", "a", (),
                 [row("b", status="cancelled", startedAt=at(-5)), row("a")], broken),
                ("older run cancelled after its start", run(2), run(2), (),
                 [row(run(2), 2), row(run(1), 1, "cancelled", startedAt=at(-5))], equal),
                ("newer finished run", run(2), run(2), (), [row(run(3), 3), row(run(2), 2)], broken),
                ("newer started run", run(2), run(2), (), [row(run(3), 3, "running"), row(run(2), 2)], broken),
                ("unknown status", run(2), run(2), (), [row(run(2), 2, "working")], broken),
                ("row without an ID", run(2), run(2), (), [{"ordinal": 2}], broken),
                ("not a page", run(2), run(2), (), {}, broken),
                ("empty page", run(2), run(2), (), [], equal)):
            with self.subTest(case=name):
                self.assertEqual(classify_run_order(latest, bound, set(archived), recent), expected)


if __name__ == "__main__":
    unittest.main()
