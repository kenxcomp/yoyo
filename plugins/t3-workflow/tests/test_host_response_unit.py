"""The decoder of T3 host answers: full rows of 0.1.17 and the CLI beside the compact rows of 0.1.18."""
import json
from pathlib import Path
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from communication import host_response as host
from inquiry import asking
from sidebar import observations

AT = "2026-01-02T03:04:05.000Z"
PAGE = "project-sample"
THREAD = "thread-sample"

# Literal answers for one idle thread. The compact form leaves out each field that has its default value.
FULL_ROW = {
    "threadId": THREAD, "projectId": PAGE, "title": "Sample", "status": "completed", "settled": False,
    "settledAt": None, "snoozed": False, "snoozedUntil": None, "pinned": False, "waitingForInput": False,
    "blockedOnThreadWait": False, "pendingBackgroundTasks": [], "interactionMode": "default",
    "latestRunId": "run:thread:sample:ordinal:2", "parentThreadId": None, "relationshipToParent": None,
    "linkedPullRequest": None, "pullRequests": [], "pullRequestCount": 0, "openPullRequestCount": 0, "updatedAt": AT}
COMPACT_ROW = {"threadId": THREAD, "title": "Sample", "status": "completed", "settledAt": None, "snoozedUntil": None,
               "updatedAt": AT}
ROW_MARKERS = {name: FULL_ROW[name] for name in (
    "pinned", "waitingForInput", "blockedOnThreadWait", "pendingBackgroundTasks", "pullRequests", "pullRequestCount",
    "openPullRequestCount", "linkedPullRequest", "parentThreadId", "relationshipToParent", "interactionMode",
    "projectId")}
FULL_ITEM = {
    "position": 0, "itemId": "item-1", "type": "user_message", "runId": "run:thread:sample:ordinal:1",
    "visibility": "local", "sourceThreadId": THREAD, "status": "completed", "messageId": "message-1",
    "createdBy": "user", "creationSource": "web", "title": None, "text": "Hello", "textTruncated": False,
    "updatedAt": AT}
COMPACT_ITEM = {
    "position": 0, "itemId": "item-1", "type": "user_message", "runId": "run:thread:sample:ordinal:1",
    "messageId": "message-1", "createdBy": "user", "creationSource": "web", "text": "Hello", "updatedAt": AT}
ITEM_MARKERS = [("visibility", "local"), ("sourceThreadId", THREAD), ("status", "completed"), ("textTruncated", False),
                *((name, value) for name in ("messageId", "createdBy", "creationSource", "title")
                  for value in (None, ""))]
FULL_PROJECT = {
    "id": PAGE, "title": "Sample", "workspaceRoot": "/srv/sample", "archivedAt": None, "deletedAt": None,
    "pinnedAt": None, "repositoryIdentity": {
        "canonicalKey": "git.example/team/sample", "name": "sample", "displayName": "team/sample",
        "locator": {"remoteUrl": "git@git.example:team/sample.git"}}}
COMPACT_PROJECT = {"id": PAGE, "title": "Sample", "workspaceRoot": "/srv/sample",
                   "repositoryIdentity": {"canonicalKey": "git.example/team/sample"}}


def without(value, *names):
    return {name: item for name, item in value.items() if name not in names}


class Projects(unittest.TestCase):
    def test_an_omitted_nullable_field_is_null(self):
        row = host.project(without(COMPACT_PROJECT, "repositoryIdentity"))
        self.assertEqual([row[name] for name in ("archivedAt", "deletedAt", "pinnedAt", "repositoryIdentity")],
                         [None] * 4)
        self.assertEqual(host.project(FULL_PROJECT), FULL_PROJECT)
        self.assertEqual(host.project({**COMPACT_PROJECT, "archivedAt": AT})["archivedAt"], AT)

    def test_a_present_value_is_checked(self):
        for change in ({"id": ""}, {"title": None}, {"workspaceRoot": 1}, {"archivedAt": False}, {"deletedAt": 0},
                       {"pinnedAt": " "}, {"repositoryIdentity": "x"}, {"repositoryIdentity": {"canonicalKey": 1}},
                       {"repositoryIdentity": {"name": 1}}, {"repositoryIdentity": {"locator": "x"}},
                       {"repositoryIdentity": {"locator": {"remoteUrl": 1}}}):
            for base in (FULL_PROJECT, COMPACT_PROJECT):
                with self.subTest(change), self.assertRaisesRegex(ValueError, "^invalid project row$"):
                    host.project({**base, **change})
        for value in (None, [], "x", *(without(COMPACT_PROJECT, name) for name in ("id", "title", "workspaceRoot"))):
            with self.subTest(value), self.assertRaisesRegex(ValueError, "^invalid project row$"):
                host.project(value)

    def test_only_a_locator_makes_an_identity_complete(self):
        self.assertFalse(host.has_reduced_identity(host.project(FULL_PROJECT)))
        self.assertTrue(host.has_reduced_identity(host.project(COMPACT_PROJECT)))
        self.assertFalse(host.has_reduced_identity(host.project(without(COMPACT_PROJECT, "repositoryIdentity"))))
        self.assertEqual(host.remote_url(host.project(FULL_PROJECT)), "git@git.example:team/sample.git")
        for identity in (None, {"canonicalKey": "k"}, {"canonicalKey": "k", "locator": None},
                         {"canonicalKey": "k", "locator": {}}, {"canonicalKey": "k", "locator": {"remoteUrl": " "}}):
            with self.subTest(identity):
                self.assertIsNone(host.remote_url(host.project({**COMPACT_PROJECT, "repositoryIdentity": identity})))

    def test_only_a_host_with_a_path_is_a_hosted_key(self):
        for key, path in (("git.example/team/sample", "team/sample"), ("git.example/a/b/c", "a/b/c"),
                          ("Git.Example/Team/Sample.git", "Team/Sample.git")):
            with self.subTest(key):
                self.assertEqual(host.hosted_path(key), path)
        for key in (None, "", "git.example", "git.example/sample", "git.example//sample", "git.example/../sample",
                    "/srv/git/sample", "localhost/team/sample", "file:///srv/team/sample", "git.example/te%61m/sample",
                    "git.example/team/sam ple", "git.example/team/sample/", "helper::git.example/team/sample"):
            with self.subTest(key):
                self.assertIsNone(host.hosted_path(key))


class ListingRows(unittest.TestCase):
    def test_both_forms_give_one_state(self):
        full, compact = host.listing_row(FULL_ROW, PAGE), host.listing_row(COMPACT_ROW, PAGE)
        self.assertEqual({**full, "latestRunId": None, "showsRun": False}, compact)
        self.assertEqual((full["latestRunId"], full["showsRun"]), (FULL_ROW["latestRunId"], True))
        busy = {"status": "running", "settledAt": AT, "pinned": True, "waitingForInput": True,
                "blockedOnThreadWait": True, "pendingBackgroundTasks": [{"id": "x"}], "group": {"id": "g"},
                "parentThreadId": "parent", "relationshipToParent": "subagent"}
        full = host.listing_row({**FULL_ROW, **busy, "settled": True}, PAGE)
        compact = host.listing_row({**COMPACT_ROW, **busy}, PAGE)
        self.assertEqual({**full, "latestRunId": None, "showsRun": False}, compact)

    def test_each_surviving_marker_keeps_the_missing_fields_unknown(self):
        self.assertIs(host.listing_row(COMPACT_ROW, PAGE)["settled"], False)
        for name, value in ROW_MARKERS.items():
            with self.subTest(name):
                row = host.listing_row({**COMPACT_ROW, name: value}, PAGE)
                self.assertIsNone(row["settled"])
                for field in ("projectId", "pinned", "waitingForInput", "blockedOnThreadWait", "pendingBackgroundTasks"):
                    self.assertEqual(row[field], value if field == name else None, field)

    def test_only_the_exact_default_is_a_marker(self):
        for change in ({"pullRequestCount": 1}, {"interactionMode": "plan"}, {"pinned": True}, {"parentThreadId": "x"},
                       {"linkedPullRequest": {"number": 1}}):
            with self.subTest(change):
                self.assertIs(host.listing_row({**COMPACT_ROW, **change}, PAGE)["settled"], False)
        # A page of all projects shows the project in each compact row.
        self.assertIs(host.listing_row({**COMPACT_ROW, "projectId": PAGE})["settled"], False)

    def test_a_row_without_the_shape_of_a_compact_one_stays_unknown(self):
        for raw in (without(COMPACT_ROW, "settledAt"), without(COMPACT_ROW, "snoozedUntil"), without(COMPACT_ROW, "status"),
                    {**COMPACT_ROW, "status": None}, {**COMPACT_ROW, "snoozed": True}, {**COMPACT_ROW, "latestRunId": None},
                    without(FULL_ROW, "settled", "snoozed", "latestRunId")):
            with self.subTest(raw):
                self.assertIsNone(host.listing_row(raw, PAGE)["settled"])

    def test_a_present_null_never_gets_a_default(self):
        for name in ("waitingForInput", "pinned", "blockedOnThreadWait", "pendingBackgroundTasks", "projectId"):
            with self.subTest(name):
                self.assertIsNone(host.listing_row({**COMPACT_ROW, name: None}, PAGE)[name])

    def test_wrong_types_are_refused(self):
        for change in ({"threadId": ""}, {"threadId": None}, {"status": 1}, {"settled": 0}, {"settledAt": False},
                       {"settledAt": ""}, {"snoozedUntil": 1}, {"pinned": 1}, {"waitingForInput": "no"},
                       {"pendingBackgroundTasks": {}}, {"pullRequestCount": True}, {"openPullRequestCount": -1},
                       {"group": "g"}, {"group": {}}, {"archived": 1}, {"archivedAt": True}, {"parentThreadId": ""},
                       {"relationshipToParent": 1}, {"latestRunId": 2}, {"projectId": 1}):
            for base in (FULL_ROW, COMPACT_ROW):
                with self.subTest(change), self.assertRaises(ValueError):
                    host.listing_row({**base, **change}, PAGE)
        for raw in (None, [], "x", without(COMPACT_ROW, "threadId")):
            with self.subTest(raw), self.assertRaises(ValueError):
                host.listing_row(raw, PAGE)

    def test_the_project_comes_from_the_own_page(self):
        self.assertEqual(host.listing_row(COMPACT_ROW, "a")["projectId"], "a")
        self.assertEqual(host.listing_row(COMPACT_ROW, "b")["projectId"], "b")
        self.assertIsNone(host.listing_row(COMPACT_ROW)["projectId"])
        for raw in (FULL_ROW, {**COMPACT_ROW, "projectId": PAGE}):
            with self.assertRaisesRegex(ValueError, "another project"):
                host.listing_row(raw, "other")
        self.assertIsNone(host.page_project({}))
        self.assertIsNone(host.page_project({"projectId": None}))
        self.assertEqual(host.page_project({"projectId": "a"}), "a")
        for value in ("", 1, False):
            with self.subTest(value), self.assertRaises(ValueError):
                host.page_project({"projectId": value})

    def test_a_flag_that_denies_its_time_is_refused(self):
        for change in ({"settled": False, "settledAt": AT}, {"archived": False, "archivedAt": AT},
                       {"archived": True, "archivedAt": None}):
            with self.subTest(change), self.assertRaisesRegex(ValueError, "contradictory"):
                host.listing_row({**FULL_ROW, **change}, PAGE)
        # An old import settled threads without a time.
        self.assertIs(host.listing_row({**FULL_ROW, "settled": True}, PAGE)["settled"], True)

    def test_an_archive_is_shown_or_unknown(self):
        for change, expected in (({}, None), ({"archived": False}, None), ({"archivedAt": None}, None),
                                 ({"archivedAt": AT}, True), ({"archived": True}, True)):
            for base in (FULL_ROW, COMPACT_ROW):
                with self.subTest(change):
                    self.assertIs(host.listing_row({**base, **change}, PAGE)["archived"], expected)

    def test_a_second_pass_changes_nothing(self):
        for raw in (FULL_ROW, COMPACT_ROW, {**COMPACT_ROW, "settledAt": AT, "archivedAt": AT},
                    without(FULL_ROW, "settled", "snoozed", "latestRunId")):
            with self.subTest(raw):
                row = observations.parse_row(raw, PAGE)
                for again in (row, json.loads(json.dumps(row))):
                    self.assertEqual(observations.parse_row(again, PAGE), row)
                    self.assertEqual(observations.project_row(host.listing_row(again, stored=True)), row)
        # A stored row never gets a default, whatever it lacks.
        self.assertIsNone(host.listing_row(COMPACT_ROW, stored=True)["settled"])


class Headers(unittest.TestCase):
    HEADER = {"threadId": THREAD, "status": "completed", "settled": True, "settledAt": None, "archived": False,
              "latestRunId": None, "activeRunId": None, "runCount": 0, "pendingRequestCount": 0, "worktreePath": None}

    def test_only_required_fields_must_be_there(self):
        self.assertEqual(host.header({"threadId": THREAD}, "threadId"), {"threadId": THREAD})
        self.assertIs(host.header(self.HEADER, *self.HEADER), self.HEADER)
        for name in self.HEADER:
            with self.subTest(name), self.assertRaisesRegex(host.Missing, name):
                host.header(without(self.HEADER, name), *self.HEADER)

    def test_wrong_values_are_invalid_and_not_missing(self):
        for change in ({"threadId": 1}, {"settled": 1}, {"archived": "no"}, {"runCount": True}, {"runCount": -1},
                       {"pendingRequestCount": 1.0}, {"activeRunId": 1}, {"worktreePath": []}, {"settledAt": 0},
                       {"settled": False, "settledAt": AT}, {"archivedAt": AT}, {"archived": True, "archivedAt": None},
                       {"pendingBackgroundTasks": {}},
                       {"waitingForInput": "no"}, {"group": "g"}):
            with self.subTest(change), self.assertRaises(ValueError) as caught:
                host.header({**self.HEADER, **change})
            self.assertNotIsInstance(caught.exception, host.Missing)
        for value in (None, [], "x"):
            with self.subTest(value), self.assertRaises(ValueError):
                host.header(value)

    def test_an_archive_needs_no_time(self):
        self.assertIs(host.header({**self.HEADER, "archived": True})["archived"], True)
        self.assertIs(host.header({**self.HEADER, "archived": True, "archivedAt": AT})["archived"], True)

    def test_a_null_state_proves_nothing(self):
        row = {**self.HEADER, "runCount": None}
        self.assertIsNone(host.header(row)["runCount"])
        with self.assertRaises(ValueError):
            host.header(row, "runCount")


class Messages(unittest.TestCase):
    def test_both_forms_give_one_source(self):
        for raw in (FULL_ITEM, COMPACT_ITEM):
            item = host.message(raw, THREAD)
            self.assertTrue(host.is_local(item, THREAD))
            self.assertIs(item["textTruncated"], False)
            self.assertFalse(host.is_local(item, "another"))

    def test_each_surviving_marker_keeps_the_missing_source_unknown(self):
        # Without the three author fields, so that each of them can be the one marker.
        base = {**without(COMPACT_ITEM, "messageId", "createdBy", "creationSource"), "senderThreadId": "x"}
        self.assertTrue(host.is_local(host.message(base, THREAD), THREAD))
        for name, value in ITEM_MARKERS:
            with self.subTest(name, value=value):
                item = host.message({**base, name: value}, THREAD)
                self.assertFalse(host.is_local(item, THREAD))
                self.assertEqual({"visibility", "sourceThreadId"} & item.keys(), {name} & {"visibility", "sourceThreadId"})

    def test_a_present_source_is_never_replaced(self):
        for change in ({"visibility": "inherited"}, {"visibility": None}, {"sourceThreadId": "another"},
                       {"sourceThreadId": None}, {"visibility": 1}):
            with self.subTest(change):
                self.assertFalse(host.is_local(host.message({**COMPACT_ITEM, **change}, THREAD), THREAD))

    def test_nothing_vouches_for_an_author_or_a_run(self):
        for name in ("createdBy", "creationSource", "messageId", "runId", "senderThreadId"):
            with self.subTest(name):
                self.assertNotIn(name, host.message(without(COMPACT_ITEM, name), THREAD))

    def test_an_offset_always_means_a_cut_text(self):
        for base in (FULL_ITEM, COMPACT_ITEM):
            for change in ({"textTruncated": True}, {"nextTextOffset": 5}, {"nextTextOffset": None},
                           {"nextTextOffset": 5, "textTruncated": False}, {"nextTextOffset": 5, "textTruncated": "no"}):
                with self.subTest(change):
                    self.assertIs(host.message({**base, **change}, THREAD)["textTruncated"], True)
            for value in (None, 0, "no"):
                with self.subTest(value):
                    self.assertEqual(repr(host.message({**base, "textTruncated": value}, THREAD)["textTruncated"]), repr(value))

    def test_wrong_source_types_are_refused_where_they_decide(self):
        host.check_provenance(host.message(COMPACT_ITEM, THREAD))
        for change in ({"visibility": None}, {"sourceThreadId": 1}, {"messageId": 1}, {"createdBy": []},
                       {"creationSource": 0}, {"senderThreadId": False}):
            with self.subTest(change), self.assertRaises(ValueError):
                host.check_provenance({**FULL_ITEM, **change})

    def test_a_wrong_source_type_never_proves_a_local_message(self):
        for base in (FULL_ITEM, COMPACT_ITEM):
            for change in ({"messageId": 1}, {"createdBy": {}}, {"creationSource": []}, {"senderThreadId": True}):
                with self.subTest(change, full=base is FULL_ITEM):
                    self.assertFalse(host.is_local(host.message({**base, **change}, THREAD), THREAD))
        for name in ("messageId", "createdBy", "creationSource", "senderThreadId"):
            with self.subTest(name, legal=True):
                self.assertTrue(host.is_local(host.message(without(COMPACT_ITEM, name), THREAD), THREAD))
                self.assertTrue(host.is_local(host.message({**FULL_ITEM, name: None}, THREAD), THREAD))

    def test_a_question_of_an_unproven_source_proves_no_run(self):
        record = {"runId": None, "inquiryId": "q", "createdAt": AT, "source": {"leadThreadId": "asker"}}
        asked = {**COMPACT_ITEM, "type": "user_message", "text": f"{asking.wire.INQUIRY} q", "createdBy": "agent",
                 "creationSource": "mcp", "senderThreadId": "asker"}

        def find(*changes):
            items = [host.message({**asked, "runId": f"run-{number}", **change}, THREAD)
                     for number, change in enumerate(changes)]
            return asking._find_run(asking.messages.Messages(THREAD, items, {}, True), record, True)

        self.assertEqual(find({}), ("run-0", None))
        for change in ({"createdBy": {}}, {"creationSource": []}, {"messageId": 1}, {"sourceThreadId": 1},
                       {"visibility": "inherited"}, {"sourceThreadId": "another"}):
            with self.subTest(change):
                self.assertEqual(find(change), (None, "delivery_unproven"))
                self.assertEqual(find({}, change), (None, "delivery_unproven"))

    def test_the_answer_of_the_host_is_not_changed(self):
        raw = dict(COMPACT_ITEM)
        item = host.message(raw, THREAD)
        self.assertEqual(raw, COMPACT_ITEM)
        self.assertEqual(host.message(json.loads(json.dumps(item)), THREAD), item)


if __name__ == "__main__":
    unittest.main()
