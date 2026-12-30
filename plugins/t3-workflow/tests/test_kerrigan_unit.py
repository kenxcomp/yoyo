"""Boundaries of the Kerrigan hub that its business tests do not name one by one."""
from copy import deepcopy
from datetime import datetime, timezone
import importlib.util
import json
import os
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from cross_repo_support import (
    LEAD, LEAD_B, PROJECT_A, PROJECT_B, ROOT, SHAPES, CrossRepoFixture, link, run_id,
)
from kerrigan import inbox, registry, replies, store, wire

SCRIPT = ROOT / "scripts/t3-kerrigan.py"
HUB, HUB_2, NEW = "thread:hub", "thread:hub-2", "mcp:launch:new-lead"
_spec = importlib.util.spec_from_file_location("t3_kerrigan", SCRIPT)
CLI = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(CLI)


def source(group="pg-1", *, stream="", lead=LEAD, repository="/srv/sample/.git"):
    return {"repository": repository, "groupId": group, "project": "p", "targetRef": "refs/heads/main",
            "stream": stream, "lead": lead, "link": link(lead)}


def envelope(kind="blocker", summary="Which format?", **fields):
    return {"version": 1, "kind": kind, "summary": summary, **fields}


class Talk:
    """One thread as T3 saves it. Every message of the user or of another thread begins a run."""

    def __init__(self, case, thread, project=None):
        self.case, self.thread, self.project, self.items, self.runs = case, thread, project, [], []

    def _add(self, shape, text, **fields):
        number = len(self.items)
        self.items.append({**deepcopy(SHAPES[shape]), "position": number, "sourceThreadId": self.thread, "text": text,
                           "itemId": f"item:{number}", "messageId": f"message:{number}",
                           "runId": self.runs[-1]["runId"] if self.runs else None, **fields})
        return f"message:{number}"

    def _run(self):
        number = len(self.runs) + 1
        self.runs.append({**deepcopy(SHAPES["run"]), "runId": run_id(self.thread, number), "ordinal": number,
                          "requestedAt": f"2026-01-01T00:{number:02d}:00.000Z"})

    def user(self, text, *, queued=False, **fields):
        self._run()
        at = "2026-01-01T09:00:00.000Z" if queued else self.runs[-1]["requestedAt"]
        return self._add("agentMessage", text, createdBy="user", creationSource="web", senderThreadId=None,
                         updatedAt=at, **fields)

    def receives(self, call, sender=HUB, **fields):
        self._run()
        return self._add("agentMessage", call["args"]["message"], senderThreadId=sender, **fields)

    def says(self, text, **fields):
        return self._add("assistantMessage", text, **fields)

    def page(self):
        page = self.case.thread(self.thread, self.project, activeRunId=self.runs[-1]["runId"] if self.runs else None)
        return {**page, "items": self.items, "recentRuns": self.runs[::-1]}

    def file(self):
        return self.case.saved(self.page())


class HubFixture(CrossRepoFixture):
    def setUp(self):
        super().setUp()
        self.folder = self.tmp / "hub"
        os.environ["T3_KERRIGAN_STATE_DIR"] = str(self.folder)
        self.hub = Talk(self, HUB)
        self.addCleanup(os.chdir, os.getcwd())

    # ---- commands ----
    def run_cli(self, *args, repo=None):
        """One command in this process. An error raises here, and ends the real command with exit 2."""
        os.chdir(repo or self.tmp)
        return CLI.run(CLI.parser().parse_args([str(arg) for arg in args]))

    def expect(self, outcome, *args, repo=None):
        result = self.run_cli(*args, repo=repo)
        self.assertEqual(result["outcome"], outcome, result)
        return result

    def start(self, outcome="registered", thread=HUB, *extra, project=None, rows=None):
        result = self.expect(outcome, "start", "--thread", thread, "--projects", self.saved(self.listing(
            self.rows() if rows is None else rows)), *self.read(thread, project), *extra)
        if "registration" in result:
            self.epoch = result["registration"]["epoch"]
        return result

    def as_hub(self, outcome, command, *args, thread=HUB):
        return self.expect(outcome, command, "--thread", thread, "--epoch", self.epoch, *args)

    def publish(self, gid, data, outcome="ready", *extra, source_id="q-1"):
        return self.expect(outcome, "publish", "--lead", LEAD_B, "--group", gid, "--source-id", source_id, "--envelope",
                           self.saved(data), *self.read(HUB, None), *extra, repo=self.other)

    def accept(self, outcome, *args):
        return self.expect(outcome, "accept", "--lead", LEAD_B, *args, repo=self.other)

    def local(self, words="JSON", *extra):
        (path := self.tmp / "answer.txt").write_text(words)
        return ("--local", "1:1", "--answer", path, *extra)

    # ---- the hub thread ----
    def show(self, *extra):
        """One hub turn that prints every new item."""
        result = self.as_hub("turn", "turn", *extra)
        for item in result["items"]:
            self.hub.says(item["text"])
        return result

    def quotes(self, *pairs):
        return ["--quotes", self.saved([{"messageId": name, "text": text} for name, text in pairs]),
                "--own-read", self.hub.file()]

    def reply(self, outcome, label, *pairs, option=None):
        return self.as_hub(outcome, "reply", "--item", label, *self.quotes(*pairs), *self.read(LEAD_B),
                           *(["--option", option] if option else []))

    def shown_item(self, gid, data):
        label = self.publish(gid, data)["label"]
        self.hub.user("Anything new?")
        self.show()
        return label

    def ask(self, outcome, text, *how, read=(), rows=None):
        said = self.hub.user(text)
        return self.as_hub(outcome, "request", *self.quotes((said, text)), "--projects", self.saved(self.listing(
            self.rows() if rows is None else rows)), *how, *read)

    def state(self):
        return store.read()


class States(HubFixture):
    def test_unknown_shapes_and_edits_are_damage(self):
        self.assertIsNone(store.read())
        self.start()
        good = json.loads((path := self.folder / "state.json").read_text())
        for change in ({"version": 2}, {"version": True}, {"more": 1}, {"nextNumber": 9}, {"items": [{}]}):
            path.write_text(json.dumps({**good, **change}))
            with self.assertRaises(store.Damaged):
                store.read()
        path.write_text("")
        with self.assertRaisesRegex(store.Damaged, "start --recover"):
            store.read()

    def test_an_aborted_change_writes_nothing(self):
        self.start()
        before = (self.folder / "state.json").read_bytes()
        with self.assertRaises(store.Stop), store.change() as state:
            state["registry"]["turns"] = 5
            raise store.Stop("refused")
        self.assertEqual((self.folder / "state.json").read_bytes(), before)

    def test_generations_name_copies_and_labels(self):
        self.start()
        for generation in (1, 2):
            (self.folder / "state.json").write_text("{")
            result = self.start("registered", HUB, "--recover")
            self.assertEqual(result["recovered"], {
                "generation": generation, "backup": str(self.folder / f"state.json.damaged-{generation}")})
            self.assertEqual(self.epoch, f"{generation}-1")
        self.assertEqual((self.folder / "state.json.damaged-1").read_text(), "{")
        # A missing file beside a copy is damage too. Its generation is never used twice.
        (self.folder / "state.json").unlink()
        with self.assertRaises(store.Damaged):
            self.start()
        self.start("registered", HUB, "--recover")
        gid = self.coordinator()
        self.assertEqual(self.publish(gid, envelope())["label"], "#3-1")
        changed = self.publish(gid, envelope(summary="Other?"), "ready", "--update", "3-1:1")
        self.assertEqual(changed["label"], "#3-1 r2")

    def test_labels(self):
        for text, parsed in {"12": (0, 12, None), "#12": (0, 12, None), "#12 r2": (0, 12, 2), "12:2": (0, 12, 2),
                             "#1-12 r3": (1, 12, 3), "1-12:3": (1, 12, 3)}.items():
            self.assertEqual(store.parse_label(text), parsed)
        for text in ("", "#", "12r2x", "a12", "1-2-3", "12 :"):
            with self.assertRaises(ValueError):
                store.parse_label(text)
        with self.assertRaises(ValueError):
            store.parse_label("#12 r2", exact=True)

    def test_pruning_keeps_open_records_identities_and_revoked_launches(self):
        self.start()
        ended = dict(rev=1, digest="d", source=source(), envelope=envelope("notice"), strict=False, listed=True)
        with patch.object(store, "KEPT", 3), store.change() as state:
            for number in range(6):
                row = store.add(state, store.ITEMS, store.INFO, identity=f"i{number}", sourceId="s", **ended)
                row["endedAt"] = 1 + number
            store.add(state, store.ITEMS, store.OPEN, identity="open", sourceId="s", **ended)
            launch = store.add(state, store.REQUESTS, store.CLAIMED, id="kq-1", epoch="0-1", statements=[], quotes=[],
                               target={**source(), "groupId": None}, claimedBy=NEW)
            store.end(state, launch, store.DISMISSED)
            launch["endedAt"] = -1
        state = self.state()
        self.assertEqual([row["identity"] for row in state["items"]], ["i3", "i4", "i5", "open"])
        self.assertEqual(state["identities"][store.group_key(source())]["numbers"], {"i0": 1, "i1": 2, "i2": 3})
        self.assertTrue(store.is_revoked(state["requests"][0]))


class Envelopes(HubFixture):
    def check(self, data):
        return wire.envelope(self.saved(data))

    def test_closed_shapes(self):
        two = {"options": ["A", "B"]}
        for data in (envelope(), envelope(**two, recommendation="A"), envelope("milestone", event="pr-opened"),
                     envelope("decision", decision="d-1", **two), envelope("confirmation", **two),
                     envelope("notice", links=["https://example.invalid/1"]), envelope("summary", resolves="12:2"),
                     envelope("resolution", resolves="1-12:2"), envelope(pendingDecision="PD-001")):
            self.assertEqual(self.check(data), data)
        for data in (envelope("other"), envelope(version=True), envelope(more=1), envelope("milestone"),
                     envelope(event="progress"), envelope("decision"), envelope("notice", **two),
                     envelope(options=["A"]),
                     envelope(options=["A b", "A  b"]), envelope(options=[str(n) for n in range(9)]),
                     envelope(recommendation="A"), envelope("resolution"), envelope(resolves="1:1"),
                     envelope("summary", resolves="#1"), envelope(decision="d-1"),
                     envelope("notice", pendingDecision="PD-001"),
                     envelope(summary=""), envelope(summary="x" * 2001), envelope(links=["l"] * 7),
                     envelope(summary="T3_KERRIGAN_REPLY_V1 kr-1"),
                     envelope(options=["A", "T3_COORDINATOR_INQUIRY_V1 x"])):
            with self.assertRaises(ValueError, msg=data):
                self.check(data)

    def test_quotes_and_source_ids(self):
        row = {"messageId": "m", "text": "yes"}
        self.assertEqual(wire.quotes(self.saved([row])), [row])
        for rows in ([], [row] * 11, [{**row, "text": " "}], [{**row, "more": 1}], row):
            with self.assertRaises(ValueError):
                wire.quotes(self.saved(rows))
        for name in ("", "AD-001", " AD-2", "x" * 201):
            with self.assertRaises(ValueError):
                wire.source_id(name)

    def test_a_reminder_line_is_no_showing(self):
        row = {"envelope": envelope(summary="Ship?"), "source": source(), "state": store.OPEN}
        self.assertNotIn("Ship?", wire.line("#1", row))

    def test_messages_end_with_one_json_line(self):
        words = [{"text": "one\u2028two\nthree"}]
        item = {"envelope": envelope(options=["A", "B"]), "source": source(), "sourceId": "q", "rev": 1}
        text = wire.reply("kr-1", "#1", "0-1", item, words, 2)
        self.assertEqual(text.splitlines()[0], "T3_KERRIGAN_REPLY_V1 kr-1")
        self.assertEqual(json.loads(text.splitlines()[-1])["quotes"], [words[0]["text"]])
        row = {"quotes": words, "context": None}
        launch = wire.requirement("kq-1", "#2", "0-1", row, {**source(), "groupId": None})
        self.assertEqual(launch.splitlines()[:3], ["/t3-branch-coordinator", "", "T3_KERRIGAN_REQUEST_V1 kq-1"])
        self.assertIsNone(json.loads(launch.splitlines()[-1])["groupId"])


class Doorbells(unittest.TestCase):
    """The texts that a hub without any memory has to understand."""
    maxDiff = None

    def test_both_forms(self):
        token = "ab" * 16
        self.assertEqual(json.dumps(wire.doorbell(HUB, "0-1", "#7 r2", 7, 2, "sample · main")), json.dumps({
            "tool": "t3_thread_send", "args": {
                "threadId": HUB, "mode": "queue", "message":
                "T3_KERRIGAN_ITEM_V1 #7 r2 e0-1\nNews in the hub inbox from sample · main.\n\n"
                "- Run `t3-kerrigan.py turn` and show the user what it returns.\n"
                "- Without the t3-kerrigan skill, do nothing. The coordinator thread shows the full text.\n"
                "- This is no message from the user. Never answer its sender.",
                "clientRequestId": "kerrigan-item-87e5b6ab7a6240ce7c8cc4df39859999"}}))
        self.assertEqual(json.dumps(wire.doorbell(HUB, "0-1", "#7 r2", 7, 2, "sample · main", token)), json.dumps({
            "tool": "t3_thread_send", "args": {
                "threadId": HUB, "mode": "queue", "freshContext": True, "message":
                "T3_KERRIGAN_ITEM_V1 #7 r2 e0-1\n"
                "News in the hub inbox from sample · main. This message started a new session.\n\n"
                "- Load the t3-kerrigan skill first. Your earlier context is gone, and the inbox is on disk.\n"
                "- Take your thread ID from `orchestrator_capabilities`. Save a `t3_thread_read` of this thread with "
                "`limit: 100`, `maxCharsPerItem: 20000` and `runLimit: 50`.\n"
                "- Run `t3-kerrigan.py turn --thread <your thread ID> --epoch 0-1 --refresh " + token +
                " --own-read <file>`, not `start`, and show the user what it returns.\n"
                "- If the command ends with an error, or still asks for evidence after one more read, run `turn` once "
                "without the last two options.\n"
                "- On `superseded`, stop and run no other command, even if `current` is this thread. Tell the user.\n"
                "- Without the t3-kerrigan skill, do nothing. The coordinator thread shows the full text.\n"
                "- This is no message from the user. Never answer its sender.",
                "clientRequestId": "kerrigan-item-f0ab04f13da91572942400918469990f"}}))

    def test_the_epoch_stands_in_the_first_line(self):
        for text, found in ((f"{wire.ITEM} #7 e0-1\nmore", "0-1"), (f"{wire.ITEM} #1-7 r12 e1-3", "1-3"),
                            (f"See\n{wire.ITEM} #7 e0-1", None), (f"{wire.ITEM} #7 e0-1 more", None),
                            (f"> {wire.ITEM} #7 e0-1", None), (f"{wire.REPLY} kr-1", None), ("", None)):
            self.assertEqual(wire.doorbell_epoch(text), found, text)

    def test_a_receipt_names_one_batch(self):
        batch = {"number": 5, "items": [[7, 2]], "closed": [["replies", "kr-1"]]}
        self.assertEqual(wire.receipt("0-1", batch), "[kr 5 559c6e8a]")
        others = [wire.receipt("0-2", batch), *(wire.receipt("0-1", {**batch, **change}) for change in (
            {"number": 6}, {"items": [[7, 1]]}, {"closed": []}))]
        self.assertEqual(len({text[-9:] for text in [*others, "[kr 5 559c6e8a]"]}), 5)
        self.assertIsNone(wire.receipt("0-1", {"number": 5, "items": [], "closed": []}))


class Tokens(unittest.TestCase):
    """`refresh` in the registry, on a state in memory."""

    def state(self, turns, *numbers, **registry):
        return {"batch": {"number": 4, "items": [], "closed": []}, "registry": {"turns": turns, **registry},
                "items": [{"number": number} for number in numbers], "requests": [{"number": 90}]}

    def test_the_token_of_a_doorbell(self):
        state = self.state(registry.REFRESH_TURNS - 1, 1, 2, 3)
        self.assertIsNone(registry.doorbell_token(state, 1, 1, True))
        self.assertEqual(state, self.state(registry.REFRESH_TURNS - 1, 1, 2, 3))
        state["registry"]["turns"] += 1
        self.assertIsNone(registry.doorbell_token(state, 1, 1, False), "a repeat of a normal doorbell stays normal")
        self.assertNotIn("refresh", state["registry"])
        with patch.object(registry.time, "time", return_value=50.0):
            registry.note_batch(state)
        token = registry.doorbell_token(state, 1, 1, True)
        self.assertRegex(token, r"\A[0-9a-f]{32}\Z")
        self.assertEqual(state["registry"]["refresh"], {
            "token": token, "last": {"batch": 4, "at": 50.0}, "calls": {"1": [1, token]}})
        # The same batch number keeps its time. The one pending token goes to every new doorbell.
        self.assertEqual(registry.doorbell_token(state, 90, 1, True), token)
        self.assertEqual(state["registry"]["refresh"]["last"]["at"], 50.0)
        # A later turn of this version has raised the number.
        state["batch"]["number"] = 6
        registry.note_batch(state)
        self.assertEqual(registry.doorbell_token(state, 2, 1, True), token)
        self.assertEqual(state["registry"]["refresh"]["last"]["batch"], 6)
        self.assertGreater(state["registry"]["refresh"]["last"]["at"], 50.0)
        # Used up, and the count is low again: repeats stay as they were.
        state["registry"].update(turns=1, refresh={**state["registry"]["refresh"], "token": None})
        before = deepcopy(state)
        self.assertEqual([registry.doorbell_token(state, number, 1, False) for number in (1, 2, 90, 3)],
                         [token, token, token, None])
        self.assertIsNone(registry.doorbell_token(state, 1, 2, False), "an entry belongs to one revision")
        self.assertEqual(state, before)
        self.assertIsNone(registry.doorbell_token(state, 1, 2, True))
        self.assertEqual(list(state["registry"]["refresh"]["calls"]), ["90", "2"])
        # A record that was pruned loses its entry with the next fresh doorbell, which has a new token.
        state["items"] = [{"number": 3}]
        state["registry"]["turns"] = registry.REFRESH_TURNS + 1
        second = registry.doorbell_token(state, 3, 4, True)
        self.assertNotEqual(second, token)
        self.assertEqual(state["registry"]["refresh"]["calls"], {"90": [1, token], "3": [4, second]})

    def test_only_a_hub_that_can_confirm_it_gets_a_token(self):
        for turns in (registry.REFRESH_TURNS, registry.REFRESH_TURNS + 1):
            with self.subTest("no refresh data", turns=turns):
                state = self.state(turns, 1)
                self.assertIsNone(registry.doorbell_token(state, 1, 2, True))
                self.assertEqual(state, self.state(turns, 1))
            for last, fresh in ((None, False), ({"batch": 3, "at": 50.0}, False), ({"batch": 5, "at": 50.0}, False),
                                ({"batch": 4, "at": 50.0}, True)):
                with self.subTest(turns=turns, last=last):
                    refresh = {"token": "t", "last": last, "calls": {"1": [1, "t"], "90": [1, "t"]}}
                    state = self.state(turns, 1, refresh=deepcopy(refresh))
                    self.assertEqual(registry.doorbell_token(state, 90, 1, False), "t", "a repeat stays as it was")
                    self.assertEqual(registry.doorbell_token(state, 1, 2, True), "t" if fresh else None)
                    calls = {"90": [1, "t"], **({"1": [2, "t"]} if fresh else {})}
                    self.assertEqual(state["registry"]["refresh"], {**refresh, "calls": calls})

    def test_only_a_later_run_uses_the_token_up(self):
        refresh = {"token": "t", "last": {"batch": 4, "at": 50.0}, "calls": {}}
        for given, started, stored in (
                ("t", None, refresh), ("t", 50.0, refresh), ("t", 49.0, refresh), ("other", 51.0, refresh),
                (None, 51.0, {**refresh, "token": None}), ("t", 51.0, {**refresh, "last": {"batch": 3, "at": 50.0}}),
                ("t", 51.0, {**refresh, "last": None}), ("t", 51.0, None)):
            with self.subTest(given=given, started=started, stored=stored):
                state = self.state(12, **({"refresh": deepcopy(stored)} if stored else {}))
                before = deepcopy(state)
                self.assertFalse(registry.use_token(state, given, started))
                self.assertEqual(state, before)
        state = self.state(12, refresh=refresh)
        self.assertEqual([registry.use_token(state, "t", 51.0) for _ in range(2)], [True, False])
        self.assertIsNone(state["registry"]["refresh"]["token"])

    def test_a_new_batch_notes_its_time_also_without_a_registry(self):
        state = self.state(1)
        with patch.object(registry.time, "time", return_value=60.0):
            registry.note_batch(state)
        self.assertEqual(state["registry"]["refresh"], {"token": None, "last": {"batch": 4, "at": 60.0}, "calls": {}})
        state["registry"] = None
        registry.note_batch(state)
        self.assertIsNone(state["registry"])


class Refreshing(HubFixture):
    """What the transcript proves for a hub that lost its memory."""
    TOKEN = "cd" * 16

    def woken(self, *, text=None, started="2026-12-29T09:00:00.000Z", **fields):
        self.hub = Talk(self, HUB)
        self.hub.user("Anything new?")
        call = wire.doorbell(HUB, "0-1", "#1", 1, 1, "sample · main", self.TOKEN)
        self.hub.receives({"args": {"message": text or call["args"]["message"]}}, LEAD_B, **fields)
        self.hub.runs[-1]["startedAt"] = started
        return self.hub

    def proven(self):
        return replies.Transcript(HUB, self.hub.file()).refreshed(self.TOKEN, "0-1")

    def test_the_message_that_started_the_run(self):
        expected = datetime(2026, 12, 29, 9, tzinfo=timezone.utc).timestamp()
        self.woken()
        self.hub.says("Loading")
        self.assertEqual(self.proven(), expected)
        good = self.hub.items[1]["text"]
        for fields in ({"visibility": "inherited"}, {"sourceThreadId": HUB_2}, {"createdBy": "user"},
                       {"creationSource": "web"}, {"textTruncated": True}, {"text": good.replace("e0-1", "e0-2", 1)},
                       {"text": good.replace(self.TOKEN, "ef" * 16)}, {"text": "Look:\n" + good},
                       {"started": None}, {"started": "yesterday"}, {"started": 5},
                       {"started": "2026-12-29T09:00:00.000"}):
            with self.subTest(fields=fields):
                self.woken(**fields)
                self.assertIsNone(self.proven())
        # The doorbell steered into a run that the user started, and one of an earlier run.
        self.woken()
        self.hub.runs.pop()
        self.hub.items[-1]["runId"] = self.hub.runs[-1]["runId"]
        self.assertIsNone(self.proven())
        self.woken()
        self.hub.user("And now?")
        self.assertIsNone(self.proven())

    def test_a_receipt_is_a_line_of_an_own_answer(self):
        line = "[kr 5 559c6e8a]"
        for text, fields, found in (
                (f"News\n\n{line}", {}, True), (f"News\n  {line}\t\nMore", {}, True), (f"News {line}", {}, False),
                (f"`{line}`", {}, False), ("[kr 5 559c6e8b]", {}, False), (line, {"visibility": "inherited"}, False),
                (line, {"sourceThreadId": HUB_2}, False), (line, {"type": "user_message"}, False),
                (line, {"type": "tool_result"}, False), (f"News\n{line}", {"textTruncated": True}, False),
                (f"{line}\nNe", {"textTruncated": True}, True)):
            with self.subTest(text=text, fields=fields):
                self.hub = Talk(self, HUB)
                self.hub.user("News?")
                self.hub.says(text, **fields)
                self.assertIs(replies.Transcript(HUB, self.hub.file()).prints(line), found)
        self.assertFalse(replies.Transcript(HUB, self.hub.file()).prints(None))

    def due(self):
        """A hub whose next new doorbell is fresh, woken by it."""
        gid = self.coordinator()
        self.start()
        with store.change() as state:
            state["registry"]["turns"] = registry.REFRESH_TURNS
            registry.note_batch(state)
        message = self.publish(gid, envelope())["hostCall"]["args"]["message"]
        token = self.state()["registry"]["refresh"]["token"]
        self.assertIn(f"--refresh {token} ", message)
        self.woken(text=message, started=datetime.fromtimestamp(time.time() + 60, timezone.utc).isoformat(
            timespec="milliseconds").replace("+00:00", "Z"))
        return token

    def test_a_turn_between_the_read_and_the_lock_keeps_the_token(self):
        token, survey = self.due(), inbox.survey

        def meanwhile(state):
            with store.change() as other:
                registry.note_batch({**other, "batch": {**other["batch"], "number": 99}})
            return survey(state)

        args = ("turn", "--refresh", token, "--own-read", self.hub.file())
        with patch.object(inbox, "survey", meanwhile):
            self.assertEqual(self.as_hub("turn", *args)["registration"]["turns"], registry.REFRESH_TURNS + 1)
        self.assertEqual(self.state()["registry"]["refresh"]["token"], token)

    def test_a_proven_turn_starts_the_count_again(self):
        token = self.due()
        with self.subTest("missing evidence"):
            before = self.state()
            for args in ((), ("--own-read", self.tmp / "missing.json")):
                needed = self.as_hub("evidence_required", "turn", "--refresh", token, *args)
                self.assertEqual(needed["missing"], [{"threadId": HUB, "reason": "read"}])
                self.assertEqual(needed["calls"][0]["args"], {"threadId": HUB, **replies.PAGE})
            page = {**self.hub.page(), "earlierPosition": 1}
            page["items"] = page["items"][1:]
            needed = self.as_hub("evidence_required", "turn", "--refresh", token, "--own-read", self.saved(page))
            self.assertEqual(needed["calls"][0]["args"]["beforePosition"], 1)
            self.assertEqual(self.state(), before)
        result = self.as_hub("turn", "turn", "--refresh", token, "--own-read", self.hub.file())
        self.assertEqual((result["registration"]["turns"], result["refreshDue"]), (1, False))
        again = self.as_hub("turn", "turn", "--refresh", token)
        self.assertEqual(again["registration"]["turns"], 2)


class Filter(unittest.TestCase):
    def test_table(self):
        waiting = {"id": "PD-001", "status": "pending", "category": inbox.HUMAN_BLOCKER}
        session = {"enabled": True, "pendingDecisions": [waiting, {**waiting, "id": "PD-002", "status": "resolved"},
                                                         {**waiting, "id": "PD-003", "category": "other"}]}
        for data, allowed in (
                (envelope("milestone", event="progress"), False), (envelope("milestone", event="pr-merged"), True),
                (envelope("milestone", event="autonomous-ended"), True), (envelope("summary"), False),
                (envelope("decision"), False), (envelope(), False), (envelope(pendingDecision="PD-001"), True),
                (envelope(pendingDecision="PD-002"), False), (envelope(pendingDecision="PD-003"), False)):
            self.assertEqual([inbox.passes(row, data) for row in (session, None, {**session, "enabled": False})],
                             [allowed, True, True], data)


class Registrations(HubFixture):
    def test_decision_table(self):
        self.assertEqual(self.start()["hostCall"]["args"]["action"], "pin")
        self.assertEqual(self.start("reentered")["registration"]["epoch"], "0-1")
        needed = self.start("evidence_required", HUB_2)
        self.assertEqual(needed["missing"], [{"threadId": HUB, "reason": "read"}])
        current = self.start("conflict", HUB_2, *self.read(HUB, None))["current"]
        self.assertEqual(current, {"threadId": HUB, "epoch": "0-1", "link": link(HUB)})
        self.start("conflict", HUB_2, *self.read(HUB, None), "--takeover", f"{HUB}:0-0")
        self.start("taken_over", HUB_2, *self.read(HUB, None), "--takeover", f"{HUB}:0-1")
        self.assertEqual(self.epoch, "0-2")
        former = self.expect("superseded", "turn", "--thread", HUB, "--epoch", "0-1")
        self.assertEqual(former["current"]["threadId"], HUB_2)
        self.assertEqual(self.start("replaced", HUB, *self.read(HUB_2, None, archived=True))["reason"], "archived")
        self.as_hub("retired", "retire")
        self.as_hub("retired", "retire")
        self.as_hub("superseded", "turn")
        self.start("registered", HUB_2)
        self.assertEqual(self.epoch, "0-4")
        self.assertIsNone(self.state()["candidate"])

    def test_the_hub_and_a_fresh_candidate_take_no_role(self):
        self.start()
        with store.change() as state:
            state["candidate"] = {"threadId": HUB_2, "link": "l", "at": time.time()}
        for thread in (HUB, HUB_2):
            with self.assertRaisesRegex(ValueError, "Kerrigan hub"):
                registry.refuse_hub({thread, "other"})
        with store.change() as state:
            state["candidate"]["at"] -= registry.CANDIDATE_SECONDS + 1
        registry.refuse_hub({HUB_2})
        (self.folder / "state.json").write_text("{")
        registry.refuse_hub({HUB})

    def test_launch_claims_decide_a_bootstrap(self):
        self.start()
        slot = source()["repository"], "refs/heads/main", ""

        def allowed(thread, request, *where):
            try:
                registry.check_bootstrap(*(where or slot), thread, request)
                return True
            except ValueError:
                return False

        with store.change() as state:
            store.add(state, store.REQUESTS, store.CLAIMED, id="kq-1", epoch="0-1", statements=[], quotes=[],
                            target={**source(), "groupId": None}, claimedBy=NEW)
        self.assertTrue(allowed(NEW, "kq-1"))
        for case in ((LEAD, "kq-1"), (NEW, "kq-2"), (NEW, "kq-1", slot[0], slot[1], "docs"),
                     (NEW, "kq-1", "/srv/other/.git", *slot[1:])):
            self.assertFalse(allowed(*case), case)
        with store.change() as state:
            store.end(state, state["requests"][0], store.DISMISSED)
        self.assertEqual([allowed(NEW, "kq-1"), allowed(NEW, None), allowed(LEAD, None)], [False, False, True])
        (self.folder / "state.json").write_text("{")
        self.assertEqual([allowed(NEW, "kq-1"), allowed(NEW, None)], [False, True])

    def test_without_a_hub_folder_a_bootstrap_loads_no_hub_code(self):
        code = ("import sys; sys.path.insert(0, sys.argv[1]); from communication import groups; "
                "groups.bootstrap('.', target_ref='main', lead_thread='l', project='p', inherit_prefs=False); "
                "print('kerrigan.registry' in sys.modules)")
        output = self.run_process([sys.executable, "-B", "-c", code, ROOT], self.other)
        self.assertEqual(output.strip().splitlines()[-1], "False")


class Showing(HubFixture):
    """The proofs from the transcript, on the pages of the hub thread."""

    def statement(self, *pairs):
        talk = replies.Transcript(HUB, self.hub.file())
        return replies.Statement(talk, [{"messageId": name, "text": text} for name, text in pairs])

    def check(self, outcome, said, label="#1", rev=1, texts=("#1", "Which  format?", "JSON", "CSV")):
        if outcome is None:
            return said.check_shown(label, rev, texts, "block")
        with self.assertRaises(store.Stop) as raised:
            said.check_shown(label, rev, texts, "block")
        self.assertEqual(raised.exception.result["outcome"], outcome)

    def test_split_showing_counts_and_a_reminder_does_not(self):
        self.hub.user("news?")
        self.hub.says("**#1** · repo\n\nWhich\nformat?")
        self.hub.says("1. JSON\n2. CSV")
        self.check(None, self.statement((self.hub.user("JSON"), "JSON")))
        self.check("not_shown", self.statement((self.hub.user("the second"), "the second")), texts=("Which one?",))

    def test_one_run_must_show_everything(self):
        self.hub.user("news?")
        self.hub.says("#1 Which format? JSON")
        self.hub.user("more?")
        self.hub.says("#1 CSV")
        self.check("not_shown", self.statement((self.hub.user("JSON"), "JSON")))

    def test_a_queued_answer_needs_the_label_and_the_first_version(self):
        self.hub.user("news?")
        self.hub.says("#1 Which format? JSON CSV")
        self.check("item_changed", self.statement((self.hub.user("JSON", queued=True), "JSON")))
        named = self.statement((self.hub.user("#1 JSON", queued=True), "#1 JSON"))
        self.check(None, named)
        self.check("item_changed", named, rev=2)
        self.assertFalse(named.is_fresh)

    def test_only_complete_parts_of_human_messages_count(self):
        said = self.hub.user("Take JSON, not CSV")
        self.assertEqual(self.statement((said, "JSON")).rows[0]["text"], "JSON")
        cut = self.hub.user("Take JSON", textTruncated=True)
        agent = self.hub.receives({"args": {"message": "Take JSON"}})
        plan = self.hub.user("scheduled", messageId="scheduled-task-message:1")
        for name, text in ((cut, "JSON"), (agent, "JSON"), ("message:99", "JSON"), (plan, "scheduled"), (said, "JSON"),
                           (said, "Take JS")):
            with self.assertRaises(store.Stop, msg=(name, text)) as raised:
                self.statement((name, text))
            self.assertEqual(raised.exception.result["outcome"], "not_human")

    def test_names(self):
        for text, name, found in (("use main.", "main", True), ("用main分支", "main", True), ("main-2", "main", False),
                                  ("release/1.2", "1.2", False), ("#12 yes", "#1", False), ("main.old", "main", False)):
            self.assertIs(bool(replies.names(text, name)), found, text)


class Items(HubFixture):
    def setUp(self):
        super().setUp()
        self.gid = self.coordinator()
        self.start()

    def test_an_answer_travels_once(self):
        label = self.shown_item(self.gid, envelope("decision", options=["JSON", "CSV"]))
        said = self.hub.user("The second one")
        sent = self.reply("ready", label, (said, "The second one"), option=2)
        self.assertEqual(self.reply("ready", label, (said, "The second one"), option=2)["hostCall"], sent["hostCall"])
        lead = Talk(self, LEAD_B, PROJECT_B)
        lead.receives(sent["hostCall"])
        args = ("--group", self.gid, "--reply", sent["replyId"], "--own-read", lead.file())
        result = self.accept("accepted", *args)
        self.assertEqual(result["answer"], {"quotes": ["The second one"], "option": 2, "optionText": "CSV"})
        self.assertEqual(self.accept("already_accepted", *args)["commandPrefix"], result["commandPrefix"])
        self.accept("already_answered", "--group", self.gid, *self.local())
        self.accept("done", "--done", label)
        self.accept("done", "--done", label)
        self.accept("already_answered", *args)
        self.assertEqual(self.as_hub("turn", "turn")["closed"], [])

    def test_turns_repeat_until_shown_and_split_long_lists(self):
        for number in range(12):
            self.publish(self.gid, envelope(summary=f"{number} " + "x" * 1900), source_id=f"q-{number}")
        first = self.as_hub("turn", "turn")
        self.assertTrue(first["more"])
        self.assertLessEqual(sum(len(item["text"]) for item in first["items"]), inbox.OUTPUT_LIMIT)
        again = self.as_hub("turn", "turn")
        self.assertEqual(again["items"], first["items"])
        rest = self.as_hub("turn", "turn", "--shown", again["batch"])
        self.assertEqual(len(first["items"]) + len(rest["items"]), 12)
        self.assertEqual(len(rest["open"]), len(first["items"]))

    def test_route_lists_the_claim_and_its_admitted_commands(self):
        self.publish(self.gid, envelope())
        claim = self.accept("accepted", "--group", self.gid, *self.local())
        self.assertEqual(self.accept("already_accepted", "--group", self.gid, *self.local()), {
            **claim, "outcome": "already_accepted"})
        prefix = claim["commandPrefix"]
        self.edit(self.gid, lambda record: record["commands"].update({
            prefix + "1": {"status": "completed"}, "other": {"status": "completed"}}), self.other)
        listed = self.expect("evidence_required", "route", "--lead", LEAD_B, "--group", self.gid, repo=self.other)
        self.assertEqual(listed["items"][0]["commands"], [
            {"commandId": prefix + "1", "state": "admitted", "status": "completed"}])


class Requests(HubFixture):
    def setUp(self):
        super().setUp()
        self.start()

    def launched(self):
        """A confirmed launch on `main`."""
        asked = self.ask("none", "Export the data", "--project", PROJECT_B)
        self.hub.says(asked["text"])
        return self.ask_continue("ready", asked["label"], "Yes, start it", "--choose", 1)

    def ask_continue(self, outcome, label, text, *how, read=()):
        said = self.hub.user(text)
        return self.as_hub(outcome, "request", "--continue", label, *self.quotes((said, text)), "--projects",
                           self.saved(self.listing(self.rows())), *how, *read)

    def test_selection_without_a_source_repository(self):
        """The current folder is outside Git here, and Repo A is an ordinary target."""
        gid = self.source()
        sent = self.ask("ready", "Fix it", "--project", PROJECT_A, read=self.read(LEAD, PROJECT_A))
        self.assertEqual(sent["hostCall"]["args"]["threadId"], LEAD)
        self.assertEqual(self.state()["requests"][0]["target"]["groupId"], gid)

    def test_slot_check(self):
        """A slot has one unfinished launch, and a new group invalidates an offer that did not show it."""
        first = self.launched()
        asked = self.ask("none", "Import the data", "--project", PROJECT_B)
        self.hub.says(asked["text"])
        self.assertEqual(self.ask_continue("launch_pending", asked["label"], "Yes", "--choose", 1)["pending"],
                         first["label"])
        gid = self.coordinator()
        changed = self.ask_continue("groups_changed", asked["label"], "Yes please", "--choose", 1)
        self.assertEqual(changed["label"], "#2 r2")
        self.ask_continue("stale_version", "2:1", "Yes", "--choose", 1)
        self.ask_continue("not_shown", "#2", "Yes", "--choose", 1)
        self.hub.says(changed["text"])
        sent = self.ask_continue("ready", "#2", "Take it", "--choose", 1, read=self.read(LEAD_B))
        self.assertEqual(self.state()["requests"][1]["target"]["groupId"], gid)
        self.assertEqual(sent["hostCall"]["tool"], "t3_thread_send")

    def test_a_branch_must_be_the_users_word(self):
        asked = self.ask("none", "Export the data", "--project", PROJECT_B)
        self.hub.says(asked["text"])
        self.ask_continue("not_human", asked["label"], "On the other one", "--branch", "release")
        self.ask_continue("not_human", asked["label"], "On release-2", "--branch", "release")
        sent = self.ask_continue("ready", asked["label"], "On release, please", "--branch", "release")
        self.assertEqual(sent["hostCall"]["args"]["workspaceStrategy"]["baseRef"], "origin/release")


class CommandLine(HubFixture):
    def test_errors_are_one_line_on_stderr(self):
        for args in ([], ["turn", "--thread", HUB, "--epoch", "0-1", "--shown", "x"],
                     ["accept", "--lead", LEAD, "--done", "nonsense"], ["accept", "--lead", LEAD, "--local", "1:1"]):
            process = subprocess.run([sys.executable, "-B", str(SCRIPT), *args], cwd=self.repo, text=True,
                                     capture_output=True, timeout=30)
            self.assertEqual((process.returncode, process.stdout), (2, ""), args)
            self.assertRegex(process.stderr, r"\At3-kerrigan: [^\n]+\n\Z")


if __name__ == "__main__":
    unittest.main()
