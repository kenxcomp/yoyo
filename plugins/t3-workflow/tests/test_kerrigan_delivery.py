"""What the hub tells the user, and what a later turn, takeover or continuation still knows about it."""
import json
import unittest
from unittest.mock import patch

from cross_repo_support import LEAD_B, PROJECT_B, link
from kerrigan import inbox, replies, requests, store, wire
from test_kerrigan_unit import NEW, HubFixture, Talk, envelope, source


class Telling(HubFixture):
    def setUp(self):
        super().setUp()
        self.gid = self.coordinator()
        self.start()

    def test_pruning_spares_what_the_user_was_not_told(self):
        with patch.object(store, "KEPT", 2), store.change() as state:
            for number in range(5):
                row = store.add(state, store.ITEMS, store.INFO, identity=f"i{number}", sourceId="s", rev=1, digest="d",
                                source=source(), envelope=envelope("notice"), strict=False, listed=number > 1)
                row["endedAt"] = 1 + number
            for number in range(4):
                row = store.add(state, store.REQUESTS, store.CLOSED, id=f"kq-{number}", quotes=[], reason="failed",
                                reported=number > 0)
                row["endedAt"] = 1 + number
        state = self.state()
        self.assertEqual([row["identity"] for row in state["items"]], ["i0", "i1", "i3", "i4"])
        self.assertEqual([row["id"] for row in state["requests"]], ["kq-0", "kq-2", "kq-3"])

    def test_an_end_is_told_until_the_batch_was_shown(self):
        label = self.shown_item(self.gid, envelope())
        self.accept("accepted", "--group", self.gid, *self.local())
        self.edit(self.gid, lambda record: record.update(status="closed"), self.other)
        first = self.show()
        self.assertEqual([row["label"] for row in first["closed"]], [label])
        again = self.show()
        self.assertEqual(again["closed"], first["closed"])
        # An older batch confirms nothing.
        third = self.show("--shown", first["batch"])
        self.assertEqual(third["closed"], first["closed"])
        self.assertEqual(self.show("--shown", third["batch"])["closed"], [])

    def test_many_ends_and_items_share_one_output(self):
        with store.change() as state:
            for number in range(5):
                store.add(state, store.REQUESTS, store.CLOSED, id=f"kq-{number}", reason="failed",
                          quotes=[{"text": "x" * 7000}])
        self.publish(self.gid, envelope())
        turns = [self.as_hub("turn", "turn")]
        while turns[-1]["more"]:
            turns.append(self.as_hub("turn", "turn", "--shown", turns[-1]["batch"]))
        self.assertEqual([(len(row["closed"]), len(row["items"])) for row in turns], [(2, 0), (2, 0), (1, 1)])

    def test_a_sent_answer_stays_visible(self):
        label = self.shown_item(self.gid, envelope())
        said = self.hub.user("Take JSON")
        sent = self.reply("ready", label, (said, "Take JSON"))
        # The thread was compacted, so no turn confirmed the batch.
        self.start("reentered")
        result = self.as_hub("turn", "turn")
        self.assertEqual(result["items"], [])
        for row in (*result["open"], *self.as_hub("retired", "retire")["open"]):
            self.assertEqual((row["label"], row["state"], row["replyId"], row["quotes"]),
                             (label, "open", sent["replyId"], ["Take JSON"]))
            self.assertIn("answer sent, not confirmed", row["line"])
        self.assertEqual(len(result["open"]), 1)

    def test_a_turn_names_the_target_of_a_free_message(self):
        target = {"groupId": self.gid, "project": PROJECT_B, "link": link(LEAD_B)}
        self.publish(self.gid, envelope())
        first = self.as_hub("turn", "turn")
        item = first["items"][0]
        waiting = self.as_hub("turn", "turn", "--shown", first["batch"])["open"][0]
        for row in (item, waiting):
            self.assertEqual({name: row[name] for name in target}, target)
        sent = self.ask("ready", "Also add XML", "--project", item["project"], "--group", item["groupId"],
                        read=self.read(LEAD_B))
        self.assertEqual(sent["hostCall"]["args"]["threadId"], LEAD_B)
        waiting = self.as_hub("turn", "turn")["requests"][0]
        self.assertEqual({name: waiting[name] for name in target}, target)

    def test_a_new_lead_learns_the_first_local_answer(self):
        self.publish(self.gid, envelope(options=["JSON", "CSV"]))
        with self.assertRaisesRegex(ValueError, "names no option"):
            self.accept("accepted", "--group", self.gid, *self.local("The third", "--option", 3))
        self.accept("accepted", "--group", self.gid, *self.local("The first", "--option", 1))
        again = self.accept("already_accepted", "--group", self.gid, *self.local("No, CSV", "--option", 2))
        first = {"quotes": ["The first"], "option": 1, "optionText": "JSON"}
        self.assertEqual(again["answer"], first)
        self.edit(self.gid, lambda record: record.update(leadThreadId=NEW), self.other)
        found = self.expect("evidence_required", "route", "--lead", NEW, "--group", self.gid, repo=self.other)
        self.assertEqual(found["items"][0]["answer"], first)


class Confirming(HubFixture):
    def confirm(self, outcome, label):
        said = self.hub.user("Yes, start it")
        return self.as_hub(outcome, "request", "--continue", label, *self.quotes((said, "Yes, start it")), "--projects",
                           self.saved(self.listing(self.rows())), "--choose", 1)


class Limits(Confirming):
    def test_the_receiver_can_read_every_ordered_message(self):
        self.assertEqual(replies.PAGE["maxCharsPerItem"], wire.READ_LIMIT)
        target = {**source(), "groupId": None}

        def message(text):
            return wire.requirement("kq-1", "#1", "0-1", {"quotes": [{"text": text}], "context": None}, target)

        room = (wire.READ_LIMIT - len(message("x" * 10)) + 20) // 2
        self.assertLessEqual(len(message("x" * room)), wire.READ_LIMIT)
        # Escapes count in the JSON line, and an emoji is two units for T3.
        for text in ("x" * (room + 1), '"' * (room - 100), "\U0001f600" * (room - 100)):
            with self.assertRaisesRegex(ValueError, "does not fit into one message"):
                message(text)

    def test_a_message_that_is_too_long_changes_nothing(self):
        gid = self.coordinator()
        self.start()
        label = self.shown_item(gid, envelope())
        long = '"' * 7000
        said = self.hub.user(long)
        before = self.state()
        with self.assertRaisesRegex(ValueError, "#1 does not fit .* coordinator thread"):
            self.reply("ready", label, (said, long))
        self.assertEqual(self.state(), before)
        with self.assertRaisesRegex(ValueError, "#2 does not fit"):
            self.ask("ready", long, "--project", PROJECT_B, read=self.read(LEAD_B))
        self.assertEqual(self.state()["requests"][0]["state"], store.CHOOSING)

    def test_a_shorter_requirement_replaces_one_that_is_too_long(self):
        self.start()
        asked = self.ask("none", '"' * 7000, "--project", PROJECT_B)
        self.hub.says(asked["text"])
        with self.assertRaisesRegex(ValueError, "make it a new request and dismiss #1"):
            self.confirm("ready", asked["label"])
        short = self.ask("none", "Export the data", "--project", PROJECT_B)
        self.as_hub("dismissed", "dismiss", "--item", "#1", *self.quotes(("message:3", "Export the data")))
        self.hub.says(short["text"])
        self.assertEqual(self.confirm("ready", short["label"])["hostCall"]["tool"], "t3_thread_launch")
        self.assertEqual([row["label"] for row in self.as_hub("turn", "turn")["requests"]], [short["label"]])


class Requesting(Confirming):
    def setUp(self):
        super().setUp()
        self.start()

    def ask_continue(self, outcome, label, *how, read=()):
        return self.go_on(outcome, label, self.hub.user("Go on"), *how, *read)

    def go_on(self, outcome, label, said, *how):
        return self.as_hub(outcome, "request", "--continue", label, *self.quotes((said, "Go on")), "--projects",
                           self.saved(self.listing(self.rows())), *how)

    def test_a_request_without_a_choice_goes_on(self):
        gid = self.coordinator()
        broken = self.ask("evidence_required", "Export the data", "--project", PROJECT_B, "--group", gid)
        for how in (("--choose", 1), ("--branch", "main")):
            with self.assertRaisesRegex(ValueError, "no open choice"):
                self.ask_continue("ready", broken["label"], *how)
        said = self.hub.user("Go on")
        sent = self.go_on("ready", broken["label"], said, *self.read(LEAD_B))
        self.assertEqual(self.go_on("ready", broken["label"], said, *self.read(LEAD_B)), sent)
        self.assertEqual(json.loads(sent["hostCall"]["args"]["message"].splitlines()[-1])["quotes"],
                         ["Export the data"])

    def test_an_open_choice_needs_an_answer(self):
        asked = self.ask("none", "Export the data", "--project", PROJECT_B)
        self.hub.says(asked["text"])
        for how in ((), ("--choose", 1, "--branch", "main")):
            with self.assertRaisesRegex(ValueError, "needs --choose or --branch"):
                self.ask_continue("ready", asked["label"], *how)

    def test_an_end_that_the_command_told_is_told_again_only_after_an_interruption(self):
        for shown in (True, False):
            batch = self.as_hub("turn", "turn")["batch"]
            ended = self.ask("not_registered", f"Export the data, {shown}", "--project", "unknown-project")
            result = self.as_hub("turn", "turn", *(["--shown", batch] if shown else []))
            self.assertEqual([row["label"] for row in result["closed"]], [] if shown else [ended["label"]])
        self.assertEqual(self.as_hub("turn", "turn", "--shown", result["batch"])["closed"], [])

    def test_a_chosen_remote_project_keeps_the_documented_fields(self):
        case = requests.Case(None, None, "#1", {"selection": {}}, {
            "environmentId": "env-2", "project": "p-2", "workspaceRoot": "/srv/remote"}, None)
        with store.change() as state:       # The offer of a linked environment needs no saved listing here.
            case.row = store.add(state, store.REQUESTS, store.CHOOSING, id="kq-1", statements=[], quotes=[],
                                 selection={})
        with patch.object(requests.registry, "fence"), self.assertRaises(store.Stop) as raised:
            case._project()
        self.assertEqual(raised.exception.result, {
            "outcome": "remote_only", "projectId": "p-2", "environmentId": "env-2", "workspaceRoot": "/srv/remote"})

    def test_a_former_lead_cannot_fail_the_request_of_its_group(self):
        asked = self.ask("none", "Export the data", "--project", PROJECT_B)
        self.hub.says(asked["text"])
        sent = self.confirm("ready", asked["label"])
        lead = Talk(self, LEAD_B, PROJECT_B)
        lead.receives({"args": {"message": sent["hostCall"]["args"]["message"]}})
        self.accept("accepted", "--request", sent["requestId"], "--own-read", lead.file())
        gid = self.coordinator()
        self.edit(gid, lambda record: record.update(leadThreadId=NEW, previousLeads=[{"threadId": LEAD_B}]), self.other)
        before = self.state()
        self.accept("not_lead", "--failed", asked["label"], "--reason", "Too late")
        self.accept("not_lead", "--done", asked["label"])
        self.assertEqual(self.state(), before)
        self.expect("done", "accept", "--lead", NEW, "--done", asked["label"], repo=self.other)


class Passing(unittest.TestCase):
    def test_a_pending_entry_without_an_id_lets_nothing_pass(self):
        session = {"enabled": True, "pendingDecisions": [{"status": "pending", "category": inbox.HUMAN_BLOCKER}]}
        self.assertFalse(inbox.passes(session, envelope()))


if __name__ == "__main__":
    unittest.main()
