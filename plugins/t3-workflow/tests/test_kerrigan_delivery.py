"""What the hub tells the user, and what a later turn, takeover or continuation still knows about it."""
import json
import unittest
from unittest.mock import patch

from cross_repo_support import LEAD_B, PROJECT_A, PROJECT_B, ROOT, link
from kerrigan import inbox, registry, replies, requests, store, wire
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

    def test_open_names_an_item_that_waits_for_a_later_page(self):
        for number in range(3):
            self.publish(self.gid, envelope(summary=f"Question {number}?"), source_id=f"q-{number}")
        self.publish(self.gid, envelope("notice"), source_id="n-1")
        with patch.object(inbox, "OUTPUT_LIMIT", 1):
            first = self.as_hub("turn", "turn")
            second = self.as_hub("turn", "turn", "--shown", first["batch"])
        self.assertEqual([[row["label"] for row in first[name]] for name in ("items", "open")], [["#1"], ["#2", "#3"]])
        self.assertEqual([[row["label"] for row in second[name]] for name in ("items", "open")], [["#2"], ["#1", "#3"]])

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

    def test_a_local_answer_can_be_corrected_until_a_command_exists(self):
        self.publish(self.gid, envelope(options=["JSON", "CSV"]))
        with self.assertRaisesRegex(ValueError, "names no option"):
            self.accept("accepted", "--group", self.gid, *self.local("The third", "--option", 3))
        first = self.accept("accepted", "--group", self.gid, *self.local("The first", "--option", 1))
        self.assertEqual(self.accept("already_accepted", "--group", self.gid, *self.local("The first", "--option", 1)),
                         {**first, "outcome": "already_accepted"})
        second = self.accept("accepted", "--group", self.gid, *self.local("No, CSV", "--option", 2))
        self.assertEqual(second["commandPrefix"], first["commandPrefix"])
        answer = {"quotes": ["No, CSV"], "option": 2, "optionText": "CSV"}
        self.assertEqual(second["answer"], answer)
        self.edit(self.gid, lambda record: record["commands"].update({
            first["commandPrefix"] + "1": {"status": "pending"}}), self.other)
        before = self.state()
        late = self.accept("in_progress", "--group", self.gid, *self.local("Still JSON", "--option", 1))
        self.assertEqual((late["answer"], self.state()), (answer, before))
        self.edit(self.gid, lambda record: record.update(leadThreadId=NEW), self.other)
        found = self.expect("evidence_required", "route", "--lead", NEW, "--group", self.gid, repo=self.other)
        self.assertEqual(found["items"][0]["answer"], answer)

    def test_a_correction_sees_what_happened_before_the_lock(self):
        self.edit(self.gid, lambda record: record.setdefault("decisions", {}).update(pick={"status": "open"}), self.other)
        self.publish(self.gid, envelope("decision", options=["JSON", "CSV"], decision="pick"))
        claim = self.accept("accepted", "--group", self.gid, *self.local("The first", "--option", 1))
        before, read = self.state(), wire.answer

        def meanwhile(change):
            def answer(path):
                self.edit(self.gid, change, self.other)
                return read(path)
            return patch.object(wire, "answer", answer)

        with meanwhile(lambda record: record["commands"].update({claim["commandPrefix"] + "1": {"status": "pending"}})):
            late = self.accept("in_progress", "--group", self.gid, *self.local("No, CSV", "--option", 2))
        self.assertEqual(late["answer"], claim["answer"])
        self.edit(self.gid, lambda record: record["decisions"]["pick"].update(status="resolved"), self.other)
        self.accept("in_progress", "--group", self.gid, *self.local("No, CSV", "--option", 2))
        self.edit(self.gid, lambda record: record["decisions"]["pick"].update(status="open"), self.other)
        with meanwhile(lambda record: (record["commands"].clear(), record["decisions"]["pick"].update(
                status="resolved"))):
            self.accept("decision_closed", "--group", self.gid, *self.local("No, CSV", "--option", 2))
        self.assertEqual(self.state(), before)

    def test_an_option_never_hides_a_refusal(self):
        other = self.coordinator(target="main", stream="docs", lead=NEW)
        self.publish(self.gid, envelope("notice"))
        for outcome, args in (("wrong_target", ("--lead", NEW, "--group", other)),
                              ("unknown_item", ("--lead", LEAD_B, "--group", self.gid))):
            self.expect(outcome, "accept", *args, *self.local("Yes", "--option", 4), repo=self.other)

    def test_retire_tells_every_end_and_every_request(self):
        label = self.shown_item(self.gid, envelope())
        self.accept("accepted", "--group", self.gid, *self.local("Take JSON"))
        asked = self.ask("origin_missing", "Export the data", "--project", PROJECT_A)
        self.edit(self.gid, lambda record: record.update(status="closed"), self.other)
        result = self.as_hub("retired", "retire")
        self.assertEqual([(row["label"], row["unconfirmed"], row["quotes"]) for row in result["closed"]],
                         [(label, True, ["Take JSON"])])
        self.assertIn("not sent yet · Export the", result["unfinished"][0]["line"])
        self.assertEqual(result["unfinished"][0]["label"], asked["label"])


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
            with self.assertRaisesRegex(ValueError, "do not fit into one message"):
                message(text)

    def test_a_message_that_is_too_long_changes_nothing(self):
        gid = self.coordinator()
        self.start()
        label = self.shown_item(gid, envelope())
        long = '"' * 7000
        said = self.hub.user(long)
        before = self.state()
        with self.assertRaisesRegex(ValueError, "do not fit .* coordinator thread"):
            self.reply("ready", label, (said, long))
        self.assertEqual(self.state(), before)

    def test_a_requirement_that_is_too_long_is_refused_before_it_is_stored(self):
        self.start()
        before = self.state()
        for words in ("x" * 9500, '"' * 7000, "\U0001f600" * 5000):
            with self.assertRaises(ValueError) as raised:
                self.ask("none", words, "--project", PROJECT_B)
            self.assertRegex(str(raised.exception), "do not fit into one message.*Nothing was stored either")
            self.assertNotIn("coordinator thread", str(raised.exception))
        self.assertEqual(self.state(), before)

    def longest(self):
        """The most characters of a new requirement that are accepted."""
        low, high = 1, wire.READ_LIMIT
        while high - low > 1:
            middle = (low + high) // 2
            try:
                wire.check_requirement([{"text": "x" * middle}], None)
                low = middle
            except ValueError:
                high = middle
        return low

    def test_the_longest_requirement_can_still_be_confirmed(self):
        self.start()
        asked = self.ask("none", "x" * self.longest(), "--project", PROJECT_B)
        self.hub.says(asked["text"])
        long = "Yes " + "y" * 3000
        said, before = self.hub.user(long), self.state()
        with self.assertRaisesRegex(ValueError, "#1 is still open.*shorter answer.*dismiss #1"):
            self.as_hub("ready", "request", "--continue", asked["label"], *self.quotes((said, long)),
                        "--projects", self.saved(self.listing(self.rows())), "--choose", 1)
        self.assertEqual(self.state(), before)
        sent = self.confirm("ready", asked["label"])
        self.assertEqual(sent["hostCall"]["tool"], "t3_thread_launch")
        self.assertLessEqual(len(sent["hostCall"]["args"]["message"]), wire.READ_LIMIT)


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

    def test_an_end_that_a_command_told_is_told_again_only_after_an_interruption(self):
        """The first number is from before the end, also when no turn has run yet."""
        self.coordinator()

        def dismiss():
            label = self.ask("ready", "Export the data", "--project", PROJECT_B, read=self.read(LEAD_B))["label"]
            said = self.hub.user("Drop it")
            return self.as_hub("dismissed", "dismiss", "--item", label, *self.quotes((said, "Drop it")))

        for end in (lambda: self.ask("not_registered", "Export it", "--project", "unknown-project"), dismiss):
            earlier = self.state()["batch"]["number"]
            ended = end()
            self.assertEqual(self.as_hub("turn", "turn", "--shown", ended["batch"])["closed"], [])
            ended = end()
            result = self.as_hub("turn", "turn", "--shown", earlier + 1)
            self.assertEqual([row["label"] for row in result["closed"]], [ended["label"]])
            self.assertEqual(self.as_hub("turn", "turn", "--shown", result["batch"])["closed"], [])

    def test_an_end_that_a_command_told_has_a_receipt(self):
        """A page that was printed ends with its receipt. The next batch of a command then has only the new end."""
        gid = self.coordinator()
        self.publish(gid, envelope("notice"))

        def batch():
            state = self.state()
            return state["batch"], wire.receipt(store.epoch(state), state["batch"])

        self.hub.user("News?")
        page = self.as_hub("turn", "turn")
        self.assertEqual((page["batch"], page["receipt"]), (batch()[0]["number"], batch()[1]))
        ended = self.ask("not_registered", "Export it", "--project", "unknown-project")
        self.assertEqual((ended["batch"], ended["receipt"]), (batch()[0]["number"], batch()[1]))
        self.assertEqual((batch()[0]["items"], batch()[0]["closed"]), ([[1, 1]], [["requests", 2]]))
        self.hub.says(f"{page['receipt']}\n{ended['receipt']}")
        ended = self.ask("not_registered", "Export it again", "--project", "unknown-project")
        self.assertEqual((batch()[0]["items"], batch()[0]["closed"]), ([], [["requests", 3]]))
        self.hub.says(ended["receipt"])
        label = self.ask("ready", "Export the data", "--project", PROJECT_B, read=self.read(LEAD_B))["label"]
        said = self.hub.user("Drop it")
        args = ("dismiss", "--item", label, *self.quotes((said, "Drop it")))
        for closed in ([["requests", 4]], [["requests", 4]] * 2):      # The repeat reads no transcript.
            ended = self.as_hub("dismissed", *args)
            self.assertEqual((ended["batch"], ended["receipt"]), (batch()[0]["number"], batch()[1]))
            self.assertEqual(batch()[0]["closed"], closed)
            self.hub.says(ended["receipt"])
        self.assertEqual(self.state()["registry"]["refresh"]["last"]["batch"], ended["batch"])
        quiet = self.as_hub("turn", "turn", "--own-read", self.hub.file())
        self.assertEqual((quiet["items"], quiet["closed"]), ([], []))
        self.assertNotIn("receipt", quiet)

    def test_a_branch_waits_for_the_project(self):
        asked = self.ask("ambiguous", "Export the data", "--name", "repo-b")
        self.hub.says(asked["text"])
        before = self.state()
        said = self.hub.user("On main")
        with self.assertRaisesRegex(ValueError, "the project comes first"):
            self.as_hub("none", "request", "--continue", asked["label"], *self.quotes((said, "On main")), "--projects",
                        self.saved(self.listing(self.rows())), "--branch", "main")
        self.assertEqual(self.state(), before)

    def test_an_unfinished_request_shows_its_words(self):
        self.coordinator()
        self.ask("ready", "Export the data as JSON", "--project", PROJECT_B, read=self.read(LEAD_B))
        line = self.as_hub("turn", "turn")["requests"][0]["line"]
        for part in ("#1", "main", "sent, not confirmed", "Export the", link(LEAD_B)):
            self.assertIn(part, line)

    def test_a_chosen_remote_project_keeps_the_documented_fields(self):
        case = requests.Case(None, None, "#1", {"selection": {}}, {
            "environmentId": "env-2", "project": "p-2", "workspaceRoot": "/srv/remote"}, None)
        with store.change() as state:       # The offer of a linked environment needs no saved listing here.
            case.row = store.add(state, store.REQUESTS, store.CHOOSING, id="kq-1", statements=[], quotes=[],
                                 selection={})
        with patch.object(requests.registry, "fence"), self.assertRaises(store.Stop) as raised:
            case._project()
        self.assertEqual(raised.exception.result, {
            "outcome": "remote_only", "projectId": "p-2", "environmentId": "env-2", "workspaceRoot": "/srv/remote",
            "batch": 1})

    def test_a_failure_is_a_new_doorbell_only_once(self):
        target = {**source(repository=str(self.other / ".git")), "groupId": None}
        with store.change() as state:
            for number in range(3):
                store.add(state, store.REQUESTS, store.CLAIMED, id=f"kq-{number}", epoch=self.epoch, statements=[],
                          quotes=[{"text": "Export the data"}], target=target, claimedBy=LEAD_B)

        def fail(label):
            return self.accept("failed", "--failed", label, "--reason", "No access").get("hostCall")

        normal = fail("#1")
        with store.change() as state:
            state["registry"]["turns"] = registry.REFRESH_TURNS
            registry.note_batch(state)
        fresh = fail("#2")
        self.assertEqual([call["args"].get("freshContext") for call in (normal, fresh)], [None, True])
        self.start("reentered")
        before = self.state()
        self.assertEqual([fail("#1"), fail("#2")], [normal, fresh])
        self.assertEqual(self.state(), before)
        # Without an active hub there was no call that a repeat could return.
        self.as_hub("retired", "retire")
        self.assertIsNone(fail("#3"))
        self.start()
        with store.change() as state:
            state["registry"]["turns"] = registry.REFRESH_TURNS
        self.assertNotIn("freshContext", fail("#3")["args"])
        self.assertNotIn("refresh", self.state()["registry"])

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


class Wording(unittest.TestCase):
    """What a hub session without any memory must find in its documents (KRF-09)."""

    def check(self, path, *phrases):
        words = " ".join((ROOT / path).read_text().split())
        for phrase in phrases:
            with self.subTest(path=path, phrase=phrase):
                self.assertIn(phrase, words)
        self.assertNotRegex(words, r"can be compacted|sets the count back\.|run `start` after it|only old: run `start`|: do the same")

    def test_the_skill(self):
        self.check(
            "skills/t3-kerrigan/SKILL.md", "## After a refresh", "--refresh TOKEN --own-read FILE", "not `start`",
            "run `turn` once without the last two options",
            "latest turn came from an older version gets normal doorbells until its next turn",
            "new read in each run", "`receipt`", "line of its own", "before the next command", "`--shown`",
            "names this same thread", "Never run `start` because a message arrived", "`turn --item LABEL`",
            "without a label", "is named after the refresh", "once after a refresh", "`/compact`", "`refreshDue`")

    def test_the_reference(self):
        self.check(
            "references/kerrigan.md", "[--shown BATCH] [--refresh TOKEN] [--own-read FILE] [--item LABEL]",
            "[kr <batch number> <8 hex digits>]", "`receipt`", "`freshContext: true`", "from the 12th turn on",
            "`refreshDue: true`", "`accept --failed`", "waits for a later page", "never changes the count",
            "does not know these options", "Never run `start` for this", "Never run `start` because a message arrived",
            "a version with refresh support counted the latest turn",
            "right after an upgrade the refresh comes one doorbell later")


if __name__ == "__main__":
    unittest.main()
