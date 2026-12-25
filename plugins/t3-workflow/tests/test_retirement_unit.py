"""Unit tests of the retirement run: confirmation, ledger, one verified step at a time, and its halts."""
from contextlib import contextmanager
from copy import deepcopy
import json
import shutil
import subprocess
import sys
from types import SimpleNamespace
import unittest
import unittest.mock

from retirement_support import LEDGER
from sidebar_support import BACKGROUND, CLEANUP, DISPATCHER, LEAD, LOCAL, MANUAL, REMOTE, ROOT, TASK, WORKER
from test_retirement_plan_unit import UnitFixture

from communication import group_store
from retirement import direct, execute, gitfacts, ledger, messages, phases, preflight
from sidebar import archive


class RunFixture(UnitFixture):
    """Runs `confirm` and `next` in this process. The happy paths of `CompleteRuns` use the real command line."""

    def retire(self, *args, at=None, expected=0):
        if at or expected or args[0] not in ("confirm", "next", "status"):
            return super().retire(*args, at=at, expected=expected)
        options = dict(zip(args[1::2], args[2::2]))
        if args[0] == "status":
            result = execute.status(self.repo, LEAD)
        elif args[0] == "next":
            result = execute.next_step(self.repo, LEAD, options["--evidence"], options.get("--result"))
        else:
            result = execute.confirm(self.repo, LEAD, options["--plan"], options["--evidence"], list(args[8::2]))
        return json.loads(json.dumps(result))

    @contextmanager
    def attempt(self, **labels):
        """One case of many from the same start. Repository, records, ledger and host are put back at its end."""
        saved, host, deleted = self.tmp, deepcopy(self.host), set(self.deleted)
        while saved.exists():  # an attempt inside another one
            saved = saved.with_name(f"{saved.name}-saved")
        shutil.copytree(self.tmp, saved, symlinks=True)
        try:
            with self.subTest(**labels):
                yield
        finally:
            shutil.rmtree(self.tmp)
            saved.rename(self.tmp)
            self.host, self.deleted = host, deleted

    @property
    def common(self):
        return self.repo / ".git"

    def ledger_file(self):
        return next((self.common / LEDGER).glob("*.json"))

    def stored(self):
        return ledger.load(self.common, LEAD)

    def calls(self, action):
        return [args for tool, args in self.host.calls if args.get("action") == action or tool == action]

    def later(self):
        """The issuing run ends, and an agent message starts the next run of the Coordinator."""
        self.host.message(LEAD, "Milestone")

    def grouped(self, **fields):
        gid = self.unit()
        self.path = self.member(gid, **fields)
        return gid

    def until(self, step, *accept):
        """A confirmed run up to the returned action `step`, which is not executed."""
        self.approve(*accept)
        steps, answer = self.drive(until=step)
        self.assertEqual((answer["state"], (answer["action"] or {}).get("step")), ("action", step), (steps, answer))
        return answer["action"]

    def assert_halt(self, answer, reason, subject=None, *, final=True):
        self.assertEqual((answer["state"], answer["reason"], answer["final"]), ("halt", reason, final), answer)
        self.assertTrue(answer["message"])
        self.assertIsNone(answer["action"])
        if subject:
            self.assertEqual(answer["subject"], subject)
        if final:
            before = list(self.host.calls)
            self.later()
            again = self.next()
            self.assertEqual((again["state"], again["reason"], again["final"]), ("halt", reason, True))
            self.assertEqual(self.host.calls, before)
            self.assertEqual(self.retire("status", "--thread", LEAD)["halt"], reason)

    def assert_void(self, answer, subject, field):
        self.assertEqual((answer["state"], answer["reason"]), ("halt", "confirmation_void"), answer)
        self.assertIn({"subject": subject, "field": field}, answer["changes"])
        self.assertTrue(answer["final"])


class Ledgers(RunFixture):
    def new(self):
        return ledger.save(self.common, LEAD, ledger.new(self.common, LEAD, None), expected=0)

    def test_it_is_private_and_every_write_needs_the_last_revision(self):
        self.assertIsNone(ledger.load(self.common, LEAD))
        self.assertFalse((self.common / LEDGER).exists())
        first = self.new()
        path = self.ledger_file()
        self.assertEqual((path.stat().st_mode & 0o777, path.parent.stat().st_mode & 0o777), (0o600, 0o700))
        second = ledger.save(self.common, LEAD, {**first, "deletedSchedules": ["a"]}, expected=first["revision"])
        self.assertEqual(self.stored(), second)
        with self.assertRaises(ledger.Conflict):
            ledger.save(self.common, LEAD, first, expected=first["revision"])
        self.assertEqual(self.stored(), second)
        self.assertIsNone(ledger.load(self.common, "another"))

    def test_every_kind_of_damage_is_found_and_never_replaced(self):
        good = self.new()
        path = self.ledger_file()
        text = path.read_text()
        elsewhere = self.tmp / "elsewhere.json"
        elsewhere.write_text(text)
        elsewhere.chmod(0o600)

        def link():
            path.unlink()
            path.symlink_to(elsewhere)
        cases = [lambda: path.write_text("{"), lambda: path.write_text(text.replace('"completed": false', '"completed": true')
                                                                      .replace('"completed":false', '"completed":true')),
                 lambda: path.write_text(json.dumps({**good, "extra": 1})), lambda: path.chmod(0o644), link]
        for number, damage in enumerate(cases):
            with self.subTest(number):
                path.unlink()
                path.write_text(text)
                path.chmod(0o600)
                self.assertEqual(self.stored(), good)
                damage()
                before = path.read_bytes()
                with self.assertRaises(ledger.Damaged):
                    self.stored()
                with self.assertRaises(ledger.Damaged):
                    ledger.save(self.common, LEAD, good, expected=good["revision"])
                self.assertEqual(path.read_bytes(), before)
                self.assertEqual(self.retire("status", "--thread", LEAD)["state"], "damaged")

    def test_a_damaged_ledger_stops_confirm_and_next_but_not_the_preflight(self):
        self.unit()
        self.approve()
        plan = self.clean()
        self.ledger_file().write_text("{}")
        self.assertEqual(self.clean()["digest"], plan["digest"])
        self.host.say(plan["code"])
        self.assertEqual(self.confirm(plan)["reasons"], ["ledger_damaged"])
        self.assert_halt(self.next(), "ledger_damaged", final=False)
        self.assertEqual(self.ledger_file().read_text(), "{}")


class Confirmation(RunFixture):
    def setUp(self):
        super().setUp()
        self.gid = self.unit()

    def refused(self, plan, *accept):
        answer = self.confirm(plan, *accept)
        self.assertEqual((answer["confirmed"], answer["confirmationId"], answer["digest"]), (False, None, None))
        return answer["reasons"]

    def test_only_a_person_who_answers_now_can_confirm(self):
        plan = self.clean()
        code = plan["code"]
        self.assertEqual(self.refused(plan), ["confirmation_missing"])
        for text in (f"Do not do {code}", f"{code} no", code[:-1], "yes"):
            self.host.say(text)
            self.assertEqual(self.refused(plan), ["confirmation_missing"], text)
        for fields in ({"creationSource": "cli"}, {"creationSource": "mcp"}, {"createdBy": "agent"},
                       {"senderThreadId": DISPATCHER}, {"messageId": "scheduled-task-message:1"},
                       {"visibility": "inherited"}, {"sourceThreadId": "parent"}):
            self.host.say(code, **fields)
            self.assertEqual(self.refused(plan), ["confirmation_not_human"], fields)
        self.host.say(code, queued=True)
        self.assertEqual(self.refused(plan), ["confirmation_queued"])
        self.assertFalse((self.common / LEDGER).exists())
        self.host.say(f"`{code}`\n", creationSource="mobile")
        self.host.message(LEAD, "A milestone arrives before the check")
        answer = self.confirm(plan)
        self.assertEqual((answer["confirmed"], answer["reasons"], answer["digest"]), (True, [], plan["digest"]))
        self.assertEqual(self.retire("status", "--thread", LEAD),
                         {"state": "active", "phase": "A", "confirmationId": answer["confirmationId"],
                          "outstanding": None, "halt": None})

    def test_a_later_message_of_the_user_withdraws_the_code(self):
        plan = self.clean()
        self.host.say(plan["code"])
        self.host.say("Wait, not yet")
        self.assertEqual(self.refused(plan), ["confirmation_missing"])
        self.host.say(plan["code"])
        self.host.say("Patrol", messageId="scheduled-task-message:7")
        self.host.message(LEAD, "Milestone")
        self.assertTrue(self.confirm(plan)["confirmed"])

    def test_one_message_confirms_once(self):
        first = self.approve()
        self.assertEqual(self.refused(first), ["confirmation_missing"])
        self.host.say(first["code"])
        second = self.confirm(first)
        self.assertTrue(second["confirmed"])
        self.assertNotEqual(first["confirmationId"], second["confirmationId"])

    def test_the_plan_must_be_the_shown_one(self):
        plan = self.clean()
        self.host.say(plan["code"])
        self.assertEqual(self.refused({"digest": "0" * 64}), ["plan_changed"])
        self.host.message(DISPATCHER, "Work")
        self.assertEqual(self.refused(plan), ["not_clean"])
        self.host.finish(DISPATCHER)
        self.assertEqual(self.retire("confirm", "--thread", LEAD, "--plan", plan["digest"], "--evidence",
                                     self.evidence(drop=("messages",)))["reasons"], ["evidence_missing"])
        self.assertTrue(self.confirm(plan)["confirmed"])

    def test_the_user_must_have_seen_the_plan(self):
        plan = self.preflight()
        texts = plan["mustInclude"]

        def cut():
            self.host.items[LOCAL, LEAD][-1]["textTruncated"] = True

        def show(*parts):
            for part in parts:
                self.host.reply(LEAD, "\n".join(part))
        cases = {
            "never": (lambda: None, "plan_not_shown"),
            "one text is missing": (lambda: show(texts[:-1]), "plan_not_shown"),
            "only the code is missing": (lambda: show(texts[1:]), "plan_not_shown"),
            "over two runs": (lambda: (show(texts[:2]), self.later(), show([texts[0], *texts[2:]])), "plan_not_shown"),
            "by the user": (lambda: self.host.say("\n".join(texts)), "plan_not_shown"),
            "by another agent": (lambda: self.host.message(LEAD, "\n".join(texts)), "plan_not_shown"),
            "a cut text": (lambda: (show(texts[:-1]), cut()), "evidence_missing"),
            "the code itself is cut": (lambda: (show(texts[1:]), cut()), "evidence_missing"),
            "over two messages": (lambda: show(texts[:2], texts[2:]), None),
            "before a milestone": (lambda: (show(texts), self.later()), None)}
        for name, (display, reason) in cases.items():
            with self.attempt(shown=name):
                display()
                self.host.say(plan["code"])
                if reason:
                    self.assertEqual(self.refused(plan), [reason])
                    self.assertFalse((self.common / LEDGER).exists())
                else:
                    self.assertTrue(self.confirm(plan)["confirmed"])
        self.host.say(plan["code"])
        self.show(plan)
        self.assertEqual(self.refused(plan), ["plan_not_shown"])
        self.host.say(plan["code"])
        self.assertTrue(self.confirm(plan)["confirmed"])

    def test_the_whole_run_that_showed_the_plan_must_be_read(self):
        plan = self.preflight()
        self.later()
        for part in plan["mustInclude"][1:], plan["mustInclude"][:1]:
            self.host.reply(LEAD, "\n".join(part))
        self.host.say(plan["code"])

        def confirm(count):
            """Read only the newest `count` messages."""
            def change(request, envelope):
                if request["kind"] == "messages":
                    envelope["result"] = self.host.pages(LEAD, size=count)[:1]
            return self.confirm(plan, evidence=self.evidence(mutate=change))["reasons"]
        self.assertEqual([confirm(count) for count in (1, 2)], [["evidence_missing"]] * 2)
        self.assertEqual(confirm(3), [])
        # The run is read from its start, and it shows only the code.
        self.host.message(LEAD, "Milestone")
        self.host.items[LOCAL, LEAD] = [item for item in self.host.items[LOCAL, LEAD]
                                        if plan["mustInclude"][1] not in item["text"]]
        self.host.say(plan["code"])
        self.assertEqual((confirm(5), confirm(6)), (["evidence_missing"], ["plan_not_shown"]))

    def test_an_outstanding_step_blocks_a_new_confirmation(self):
        plan = self.approve()
        self.assertEqual(self.next()["state"], "action")
        self.host.say(plan["code"])
        self.assertEqual(self.refused(plan), ["run_outstanding"])

    def test_next_needs_a_confirmation(self):
        self.assert_halt(self.next(), "no_confirmation", final=False)


class Replies(UnitFixture):
    """`messages` without a repository state."""

    MUST = ["/tree/a", "branch-a", "continue-1"]

    def state(self, *, run=1, code="continue-1"):
        return messages.summary_reply(messages.parse(self.host.pages(LEAD, size=3), LEAD),
                                      self.host.run_id(LEAD, run), self.MUST, code)

    def test_the_summary_needs_its_full_text_and_the_code_of_a_person(self):
        run = self.host.thread(LEAD)["runCount"]
        self.host.reply(LEAD, "/tree/a")
        self.assertEqual(self.state(run=run), "hidden")
        # The host can split a long text over several messages.
        self.host.reply(LEAD, "branch-a and continue-1")
        self.assertEqual(self.state(run=run), "silent")
        self.host.message(LEAD, "Milestone")
        self.assertEqual(self.state(run=run), "silent")
        self.host.say("continue-1", queued=True)
        self.assertEqual(self.state(run=run), "other")
        self.host.say("continue-1")
        self.assertEqual(self.state(run=run), "confirmed")
        self.host.say("Wait, one question")
        self.assertEqual(self.state(run=run), "other")

    def test_an_item_without_a_run_does_not_show_the_start_of_a_run(self):
        def read(*runs, whole=False):
            items = [{"runId": run and f"r:ordinal:{run}", "textTruncated": False} for run in runs]
            return messages.Messages(LEAD, items, {}, whole)
        self.assertIsNone(read(None, 3).since_run("r:ordinal:3"))
        self.assertIsNone(read(None, 3).after_run("r:ordinal:2"))
        self.assertEqual(len(read(None, 3, whole=True).since_run("r:ordinal:3")), 1)
        self.assertEqual(len(read(2, None, 3).after_run("r:ordinal:2")), 1)

    def test_a_cut_text_or_page_is_no_evidence(self):
        run = self.host.thread(LEAD)["runCount"]
        self.host.reply(LEAD, "\n".join(self.MUST))
        pages = self.host.pages(LEAD, size=1)
        read = messages.parse(pages[:1], LEAD)
        self.assertEqual(messages.summary_reply(read, self.host.run_id(LEAD, run), self.MUST, "c"), "missing")
        self.host.items[LOCAL, LEAD][-1]["textTruncated"] = True
        self.assertEqual(self.state(run=run), "missing")


class CompleteRuns(UnitFixture):
    """The whole way through the real command line, checked at the end state."""

    def finish(self, expected, *accept):
        plan = self.approve(*accept)
        planned = [(row["step"], row["subject"]) for row in plan["dryRun"]["actions"]]
        self.assertEqual([step for step, _subject in planned], expected)
        steps, answer = self.drive()
        self.assertEqual(steps, planned)
        self.assertEqual(answer["action"]["args"], {"action": "archive"})
        self.assertTrue(self.host.thread(LEAD)["archived"])
        calls = list(self.host.calls)
        self.assertEqual((self.next()["state"], self.next()["state"]), ("done", "done"))
        self.assertEqual(self.host.calls, calls)
        status = self.retire("status", "--thread", LEAD)
        self.assertEqual((status["state"], status["outstanding"]), ("completed", None))
        return plan

    def assert_cleaned(self, path, child):
        """The Worker keeps its worktree and branch. Only its recorded child is gone."""
        self.assertTrue((path / ".git").exists())
        self.assertFalse(child.exists())
        self.assertNotIn(f"tmp/{child.name}", self.git("branch", "--format=%(refname:short)"))
        self.assertTrue(self.host.thread(WORKER)["archived"])

    def test_a_grouped_worker(self):
        gid = self.unit()
        path = self.member(gid, v2=True, state=True)
        child = self.child(path)
        self.host.thread(LEAD)["pinned"] = True
        self.host.thread(WORKER)["group"] = dict(MANUAL)
        self.finish(["settle-task", "ungroup-worker", "archive-worker", "close-group", "archive-dispatcher",
                     "deliver-summary", "unpin-self", "archive-self"])
        self.assert_cleaned(path, child)
        self.assertEqual(self.record(gid)["status"], "closed")
        self.assertTrue(self.host.thread(DISPATCHER)["archived"])

    def test_a_direct_worker_of_a_closed_group(self):
        gid = self.unit()
        path = self.member(gid, state=True)
        child = self.child(path)
        self.flow("group", "close", "--group", gid, "--lead", LEAD)
        self.host.thread(WORKER)["group"] = dict(BACKGROUND)
        self.finish(["send-cleanup", "settle-worker", "archive-worker", "archive-dispatcher", "deliver-summary",
                     "archive-self"])
        self.assert_cleaned(path, child)
        self.assertEqual(list((self.repo / ".git/t3-project-groups-v1/receipts").glob("cleanup-*")), [])

    def test_a_version_1_coordinator_with_a_session(self):
        path = self.version1(state=True)
        child = self.child(path)
        session = self.session(schedule="patrol")
        self.finish(["send-cleanup", "settle-worker", "archive-worker", "delete-schedule", "disable-session",
                     "deliver-summary", "archive-self"], f"session_enabled:{session}")
        self.assert_cleaned(path, child)
        self.assertEqual(self.host.schedules, [])

    def test_two_tasks_of_one_worker_and_a_second_worker(self):
        gid = self.unit()
        path = self.member(gid)
        self.launch_record(gid, task="again", status="completed")
        self.member(gid, task="other", worker="worker-2")
        self.assertTrue(path.exists())
        self.finish(["settle-task", "settle-task", "archive-worker", "settle-task", "archive-worker", "close-group",
                     "archive-dispatcher", "deliver-summary", "archive-self"])
        self.assertEqual(len([args for _tool, args in self.host.calls
                              if args.get("action") == "archive" and args.get("threadId") == WORKER]), 1)

    def test_archived_and_retained_threads_get_no_call(self):
        gid = self.unit()
        path = self.member(gid, merged=False)
        self.member(gid, task="done", worker="worker-2", state=True)
        self.host.call("t3_thread_organize", {"action": "archive", "threadId": "worker-2"})
        self.host.calls.clear()
        self.finish(["close-group", "archive-dispatcher", "deliver-summary", "archive-self"], f"merge_unproven:{WORKER}")
        self.assertEqual([args.get("threadId") for _tool, args in self.host.calls], [DISPATCHER, None])
        self.assertFalse(self.host.thread(WORKER)["archived"])
        self.assertTrue(path.exists())

    def test_deleted_threads_that_the_user_accepted(self):
        path = self.member(self.unit())
        self.delete(WORKER)
        self.delete(DISPATCHER)
        self.finish(["close-group", "deliver-summary", "archive-self"], f"thread_deleted:{WORKER}",
                    f"dispatcher_deleted:{DISPATCHER}")
        self.assertEqual([args.get("threadId") for _tool, args in self.host.calls], [None])
        self.assertTrue(path.exists())


class Answers(RunFixture):
    """What `next` does after a refusal, without an answer and after a contradicted success."""

    def begin(self, step):
        gid = self.grouped()
        return self.until(step, f"session_enabled:{self.session(gid, schedule='patrol')}")

    def assert_every_answer(self, step, action):
        """All cases of one step, each from the moment after `next` returned it."""
        with self.attempt(step=step, case="refused"):
            answer = self.next("refused")
            if step == "delete-schedule":
                self.assertEqual(answer["action"]["step"], "disable-session")
            else:
                self.assert_halt(answer, "action_refused")
        with self.attempt(step=step, case="no answer in the issuing run"):
            if step != "delete-schedule":
                self.assert_halt(self.next(), "action_refused")
        with self.attempt(step=step, case="a success that the facts deny"):
            if step != "delete-schedule":
                reason = "session_not_disabled" if step == "disable-session" else \
                    "archive_unproven" if step.startswith("archive") else "result_unknown"
                self.assert_halt(self.next("ok"), reason)
        with self.attempt(step=step, case="no answer in a later run"):
            self.later()
            again = self.next()
            self.assertEqual((again["state"], (again["action"] or {}).get("step")), ("action", step), again)
            self.assertNotEqual(again["action"]["id"], action["id"])
            # A replay after a crash uses the same command ID and the same request ID.
            self.assertEqual({**again["action"], "id": action["id"]}, action)
            self.later()
            self.assert_halt(self.next(), "result_unknown")
        with self.attempt(step=step, case="it arrived and nobody saw the answer"):
            self.perform(action)
            count = len(self.host.calls)
            if step != "archive-self":
                self.later()
            answer = self.next()
            self.assertNotEqual((answer["action"] or {}).get("step"), step)
            self.assertNotEqual(answer["state"], "halt", answer)
            self.assertEqual(len(self.host.calls), count)

    def walk(self, *accept):
        self.approve(*accept)
        seen, result = [], None
        while not seen or seen[-1] != "archive-self":
            answer = self.next(result)
            result = None
            if answer["state"] == "wait":
                self.work()
                continue
            self.assertEqual(answer["state"], "action", answer)
            action = answer["action"]
            seen.append(action["step"])
            if action["kind"] != "message":
                self.assert_every_answer(action["step"], action)
            result = self.perform(action)
        return seen

    def test_every_answer_of_every_grouped_step(self):
        gid = self.grouped()
        self.host.thread(LEAD)["pinned"] = True
        self.host.thread(WORKER)["group"] = dict(MANUAL)
        session = self.session(gid, schedule="patrol")
        self.assertEqual(self.walk(f"session_enabled:{session}"), [
            "settle-task", "ungroup-worker", "archive-worker", "delete-schedule", "disable-session", "close-group",
            "archive-dispatcher", "deliver-summary", "unpin-self", "archive-self"])

    def test_every_answer_of_every_direct_step(self):
        self.version1(state=True)
        self.assertEqual(self.walk(), ["send-cleanup", "settle-worker", "archive-worker", "deliver-summary",
                                       "archive-self"])

    def test_a_queued_run_does_not_end_the_issuing_run(self):
        self.begin("archive-worker")
        self.host.message(LEAD, "Milestone", pending=True)
        answer = self.next()
        self.assertEqual((answer["state"], answer["reason"]), ("wait", "issuing_run_active"))
        self.host.finish(LEAD)

    def test_a_schedule_that_stays_disables_the_session_once(self):
        action = self.begin("delete-schedule")
        self.host.refuse_next = "not allowed"
        self.assertEqual(self.perform(action), "refused")
        answer = self.next("refused")
        self.assertEqual(answer["action"]["step"], "disable-session")
        self.assertEqual(answer["action"]["argv"][-1], "failed")
        self.assertEqual(self.perform(answer["action"]), "ok")
        self.assert_halt(self.next("ok"), "schedule_not_deleted", "patrol")

    def test_evidence_problems_leave_the_run_as_it_is(self):
        action = self.begin("archive-worker")
        self.perform(action)
        # A reported result is the only thing that such a call stores.
        before = self.stored()
        self.assertIsNone(before["outstanding"]["answer"])
        self.assertEqual(self.next("ok", evidence=self.evidence(drop=("thread",)))["reason"], "evidence_missing")
        before["outstanding"]["answer"] = "ok"
        after = self.stored()
        self.assertEqual({**after, "revision": 0, "seal": ""}, {**before, "revision": 0, "seal": ""})
        before = after
        for fields in ({"drop": ("listing",)}, {"mutate": lambda _request, envelope: envelope.update(sha256="0")}):
            answer = self.next("ok", evidence=self.evidence(**fields))
            self.assertEqual((answer["state"], answer["final"]), ("halt", False))
            self.assertIn(answer["reason"], ("evidence_missing", "evidence_invalid"))
            self.assertIn(answer["subject"], [row["id"] for row in self.retire("scope", "--thread", LEAD)["requests"]])
        self.assertEqual(self.stored(), before)
        directory = self.evidence()
        self.assertEqual(self.next("ok", evidence=directory)["state"], "action")
        again = self.next(evidence=directory)
        self.assertEqual((again["reason"], again["final"]), ("evidence_stale", False))

    def test_a_reported_result_survives_bad_evidence(self):
        gid = self.unit()
        action = self.until("close-group")

        def report(result):
            answer = self.next(result, evidence=self.evidence(drop=("listing",)))
            self.assertEqual((answer["reason"], answer["final"]), ("evidence_missing", False))
        with self.attempt(case="a later call uses it"):
            report("refused")
            self.later()
            self.assert_halt(self.next(), "action_refused", gid)
        with self.attempt(case="an explicit result replaces it"):
            report("refused")
            self.assert_halt(self.next("ok"), "result_unknown")
        with self.attempt(case="it never reaches another step"):
            self.perform(action)
            report("ok")
            self.assertEqual(self.next()["action"]["step"], "archive-dispatcher")
            self.assertIsNone(self.stored()["outstanding"]["answer"])
            self.later()
            self.assertEqual(self.next()["action"]["step"], "archive-dispatcher")

    def test_a_queued_message_stops_every_step_that_is_not_forced(self):
        self.unit()
        self.approve()

        def assert_queued(answer):
            self.assertEqual((answer["state"], answer["reason"], answer["subject"], answer["final"]),
                             ("wait", "message_queued", LEAD, False), answer)
            self.assertTrue(answer["message"])
        with self.attempt(case="a queued run"):
            self.host.message(LEAD, "Cancel", pending=True)
            assert_queued(self.next())
            self.host.thread(LEAD)["pendingRequestCount"] = 0
            assert_queued(self.next())
            self.host.finish(LEAD)
            self.assertEqual(self.next()["action"]["step"], "close-group")
        with self.attempt(case="the outstanding step is reconciled first"):
            self.perform(self.next()["action"])
            self.host.message(LEAD, "Cancel", pending=True)
            assert_queued(self.next("ok"))
            self.assertIsNone(self.stored()["outstanding"])

    def test_an_interrupted_disable_after_a_failed_deletion_is_issued_again(self):
        session = self.session(self.unit(), schedule="patrol")
        self.until("delete-schedule", f"session_enabled:{session}")
        disable = self.next("refused")["action"]
        self.assertEqual((disable["step"], disable["argv"][-1]), ("disable-session", "failed"))
        # The message that interrupted it does not hold it back.
        self.host.message(LEAD, "Go on")
        again = self.next()["action"]
        self.assertEqual((again["step"], again["argv"]), ("disable-session", disable["argv"]))
        with self.attempt(case="interrupted twice"):
            self.later()
            self.assert_halt(self.next(), "result_unknown", session)
        self.perform(again)
        self.assert_halt(self.next("ok"), "schedule_not_deleted", "patrol")

    def test_a_disable_after_a_failed_deletion_waits_for_a_queued_message(self):
        """The message may cancel the retirement. Whatever run reads it, the pending disable is not lost."""
        session = self.session(self.unit(), schedule="patrol")

        def assert_waits(result=None):
            self.host.thread(LEAD)["pendingRequestCount"] = 1
            for answer in (self.next(result), self.next()):
                self.assertEqual((answer["state"], answer["reason"], answer["subject"]),
                                 ("wait", "message_queued", LEAD), answer)
            self.later()
            self.host.thread(LEAD)["pendingRequestCount"] = 0
            action = self.next()["action"]
            self.assertEqual((action["step"], action["argv"][-1]), ("disable-session", "failed"))
            return action
        self.until("delete-schedule", f"session_enabled:{session}")
        for result in ("ok", None):
            with self.attempt(result=result):
                assert_waits(result)
        with self.attempt(case="the second deletion was refused"):
            self.later()
            self.assertEqual(self.next()["action"]["step"], "delete-schedule")
            assert_waits()
        assert_waits("refused")
        # The interrupted disable waits too, and it keeps its one repetition.
        self.later()
        self.perform(assert_waits())
        self.assert_halt(self.next("ok"), "schedule_not_deleted", "patrol")

    def test_a_refused_step_whose_target_is_gone(self):
        with self.attempt(step="delete-schedule"):
            gid = self.unit()
            self.until("delete-schedule", f"session_enabled:{self.session(gid, schedule='patrol')}")
            group_store.autonomous_group_paths(self.repo, gid, "refs/heads/main")[0].unlink()
            self.assert_halt(self.next("refused"), "schedule_not_deleted", "patrol")
        with self.attempt(step="close-group"):
            # An unbound version 1 record keeps the role while the only group record is damaged.
            flow = self.flow_record(LEAD, event="task.completed")
            record = json.loads(flow.read_text())
            del record["thread"], record["worker"]
            group_store.atomic_write_json(flow, record)
            self.unit()
            self.until("close-group", f"launch_unbound:v1/{TASK}")
            file = next((self.common / "t3-project-groups-v1/groups").glob("*.json"))
            file.write_text("{")
            answer = self.next("refused")
            self.assert_void(answer, file.name, "records_unreadable")

    def test_phases_follow_from_facts_and_not_from_the_ledger(self):
        self.grouped()
        self.approve()
        data = self.stored()
        data["confirmation"]["phase"] = "D"
        data["summary"] = {"mustInclude": ["x"], "code": "continue-x", "issuedRunId": self.host.run_id(LEAD, 1)}
        ledger.save(self.common, LEAD, data, expected=data["revision"])
        answer = self.next()
        self.assertEqual((answer["phase"], answer["action"]["step"]), ("A", "settle-task"))

    def test_two_calls_with_the_same_facts_issue_one_action(self):
        self.unit()
        self.approve()
        directory = self.evidence()
        script = ("import json, sys\nsys.argv = sys.argv[1:]\nsys.path.insert(0, sys.argv[1])\n"
                  "from retirement import execute, ledger\nsave = ledger.save\n"
                  "def wait(*args, **fields):\n    print('ready', flush=True)\n    sys.stdin.readline()\n"
                  "    return save(*args, **fields)\n"
                  "ledger.save = wait\n"
                  "print(json.dumps(execute.next_step(sys.argv[2], sys.argv[3], sys.argv[4], None)))\n")
        argv = [sys.executable, "-B", "-c", script, "x", str(ROOT), str(self.repo), LEAD, str(directory)]
        started = [subprocess.Popen(argv, cwd=self.repo, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
                   for _ in range(2)]
        for process in started:
            self.assertEqual(process.stdout.readline().strip(), "ready")
        answers = [json.loads(process.communicate("\n" * 3)[0].splitlines()[-1]) for process in started]
        self.assertEqual(sorted((row["state"], row["reason"]) for row in answers),
                         sorted([("action", None), ("halt", "evidence_stale")], key=str), answers)


class Races(RunFixture):
    def race(self, step, thread):
        self.grouped()
        action = self.until(step)
        self.host.before_call = lambda: self.host.message(thread, "Late", pending=True)
        self.assertEqual(self.perform(action), "ok")
        answer = self.next("ok")
        self.assertEqual(answer["action"]["args"], {"action": "unarchive", "threadId": thread})
        self.assertEqual(answer["action"]["step"], step.replace("archive", "unarchive"))
        # The restore survives an interrupted run and a message that waits.
        self.later()
        self.host.thread(LEAD)["pendingRequestCount"] = 1
        again = self.next()["action"]
        self.assertEqual({**(again or {}), "id": answer["action"]["id"]}, answer["action"])
        self.perform(again)
        self.assertFalse(self.host.thread(thread)["archived"])
        self.assert_halt(self.next("ok"), "new_run", thread)

    def test_a_message_during_the_worker_archive(self):
        self.race("archive-worker", WORKER)
        # The cancelled message leaves only the run count behind.
        self.assertIn(("lost_message", WORKER), self.blocked())

    def test_a_message_during_the_dispatcher_archive(self):
        self.race("archive-dispatcher", DISPATCHER)

    def test_somebody_else_archived_the_worker(self):
        self.grouped()
        self.until("archive-worker")
        self.host.call("t3_thread_organize", {"action": "archive", "threadId": WORKER}, DISPATCHER)
        self.later()
        self.assertEqual(self.next()["action"]["step"], "close-group")

    def test_an_archive_by_somebody_else_needs_the_same_proof(self):
        self.version1(state=True)
        with self.attempt(case="not cleaned"):
            self.approve()
            self.host.call("t3_thread_organize", {"action": "archive", "threadId": WORKER}, DISPATCHER)
            self.assert_void(self.next(), WORKER, "archived")
        self.perform(self.until("send-cleanup"))
        self.direct_cleanup(WORKER)
        settle = self.next("ok")["action"]
        self.assertEqual(settle["step"], "settle-worker")
        with self.attempt(case="not settled"):
            self.host.call("t3_thread_organize", {"action": "archive", "threadId": WORKER}, DISPATCHER)
            self.later()
            self.assert_void(self.next(), WORKER, "archived")
        self.perform(settle)
        action = self.next("ok")["action"]
        with self.attempt(case="cleaned and settled"):
            self.host.call("t3_thread_organize", {"action": "archive", "threadId": WORKER}, DISPATCHER)
            self.later()
            self.assertEqual(self.next()["action"]["step"], "deliver-summary")
        with self.attempt(case="the step of this run"):
            self.perform(action)
            self.assertEqual(self.next("ok")["action"]["step"], "deliver-summary")
            self.assertEqual(self.stored()["archived"], [WORKER])
            # Whatever the host shows about the archived thread later, this run has archived it.
            self.host.thread(WORKER)["settled"] = False
            self.later()
            self.assertEqual(self.next()["action"]["step"], "deliver-summary")

    def test_a_reused_slot(self):
        gid = self.grouped()
        self.until("archive-dispatcher")
        self.bootstrap(lead="lead-2", dispatcher="dispatcher-2", extra=("--takeover",))
        self.assertIsNone(self.record(gid))
        self.later()
        self.assert_halt(self.next(), "slot_reused", gid)

    def test_a_receipt_after_the_close(self):
        gid = self.grouped()
        action = self.until("close-group")
        self.perform(action)
        receipt = self.publication(gid, self.git("rev-parse", "HEAD", at=self.path))
        self.assert_halt(self.next("ok"), "late_receipt", f"{gid}/{receipt}")
        self.assertIn(("receipt_unconsumed", f"{gid}/{receipt}"), self.blocked())
        steps, _answer = (self.approve(f"receipt_unconsumed:{gid}/{receipt}"), self.drive())[1]
        self.assertEqual(steps[0], ("archive-dispatcher", DISPATCHER))

    def test_a_late_receipt_of_a_reused_slot(self):
        gid = self.grouped()
        self.perform(self.until("close-group"))
        receipt = self.publication(gid, self.git("rev-parse", "HEAD", at=self.path))
        self.bootstrap(lead="lead-2", dispatcher="dispatcher-2", extra=("--takeover",))
        self.assert_halt(self.next("ok"), "late_receipt", f"{gid}/{receipt}")

    def test_a_decision_before_the_close_keeps_the_group(self):
        gid = self.grouped()
        action = self.until("close-group")
        self.decision(gid)
        self.assertEqual(self.perform(action), "refused")
        self.assertEqual(self.record(gid)["status"], "active")
        answer = self.next("refused")
        self.assert_void(answer, f"{gid}/pick", "open_decision")

    def test_an_allowed_change_before_the_close_is_compared_again(self):
        gid = self.grouped()
        action = self.until("close-group")
        self.edit(gid, lambda group: group.update(dispatcherLink="moved"))
        self.assertEqual(self.perform(action), "refused")
        answer = self.next("refused")
        self.assertEqual(answer["action"]["step"], "close-group")
        self.assertNotEqual(answer["action"]["argv"], action["argv"])
        self.assertEqual(self.perform(answer["action"]), "ok")
        self.assertEqual(self.next("ok")["action"]["step"], "archive-dispatcher")


class Changes(RunFixture):
    """A confirmation holds only for the confirmed facts."""

    def test_changes_that_void_the_confirmation(self):
        def rotate():
            self.host.add("dispatcher-2")
            self.bind(gid, "dispatcher-2", extra=("--rotate", "--dead-evidence", "gone"))

        def launch():
            self.host.add("worker-2")
            self.launch_record(gid, task="new", worker="worker-2", status="completed")

        gid = self.grouped()
        cases = {
            "run": (lambda: (self.host.message(WORKER, "More"), self.host.finish(WORKER)), WORKER, "runs"),
            "cancelled run": (lambda: self.host.thread(WORKER).update(runCount=2), WORKER, None),
            "dirty": (lambda: (self.path / "new.txt").write_text("new"), WORKER, "worktree_dirty"),
            "commit": (lambda: self.commit(self.path, "late.txt"), WORKER, "head"),
            "decision": (lambda: self.decision(gid), f"{gid}/pick", "open_decision"),
            "command": (lambda: self.submit(gid, "other", "task.steer", task="other", summary="Other"),
                        f"{gid}/other", "open_command"),
            "epoch": (rotate, gid, "epoch"), "task": (launch, gid, "tasks"),
            "session": (lambda: self.session(gid), None, "session_enabled"),
            "schedule": (lambda: self.host.schedule("new"), "new", "schedule_unknown"),
            "path": (lambda: self.host.thread(WORKER).update(worktreePath="/elsewhere"), WORKER, "threadWorktree")}
        self.approve()
        for name, (change, subject, field) in cases.items():
            with self.attempt(change=name):
                change()
                answer = self.next()
                if name == "cancelled run":
                    self.assert_halt(answer, "lost_message", WORKER)
                    continue
                subject = subject or answer["changes"][0]["subject"]
                self.assert_void(answer, subject, field)
                self.assert_halt(answer, "confirmation_void")
                self.assertEqual(self.host.calls, [])

    def test_a_new_place_in_the_sidebar(self):
        with self.attempt(case="without a place"):
            self.grouped()
            self.approve()
            with self.attempt(case="the Worker joins a group"):
                self.host.thread(WORKER)["group"] = dict(MANUAL)
                self.assert_void(self.next(), WORKER, "sidebarGroup")
            self.host.thread(WORKER)["group"] = dict(BACKGROUND)
            self.assertEqual(self.next()["action"]["step"], "settle-task")
        with self.attempt(case="the Coordinator is pinned"):
            self.unit()
            self.approve()
            self.host.thread(LEAD)["pinned"] = True
            _steps, answer = self.drive()
            self.assert_void(answer, LEAD, "pinned")
        with self.attempt(case="the confirmed places are gone"):
            self.grouped()
            self.host.thread(LEAD)["pinned"], self.host.thread(WORKER)["group"] = True, dict(MANUAL)
            self.approve()
            self.host.thread(LEAD)["pinned"], self.host.thread(WORKER)["group"] = False, None
            self.assertEqual(self.next()["action"]["step"], "settle-task")

    def test_a_worker_that_moves_to_another_sidebar_group(self):
        self.grouped()
        self.host.thread(WORKER)["group"] = dict(MANUAL)

        def move():
            self.host.thread(WORKER)["group"] = {"id": "another", "name": "Another"}
        plan = self.clean()
        with self.attempt(case="before the confirmation"):
            move()
            self.host.say(plan["code"])
            self.assertEqual(self.confirm(plan)["reasons"], ["plan_changed"])
        self.perform(self.until("settle-task"))
        with self.attempt(case="during the cleanup"):
            self.assertEqual(self.next("ok")["reason"], "dispatcher_working")
            move()
            self.work()
            self.assert_void(self.next(), WORKER, "sidebarGroup")
        self.perform(self.drive(until="ungroup-worker")[1]["action"])
        move()
        self.assert_void(self.next("ok"), WORKER, "sidebarGroup")
        self.assertEqual(len(self.calls("ungroup")), 1)

    def test_a_group_or_pin_that_comes_back(self):
        """The plan takes each away once. What the user does after that is not reverted."""
        def group():
            self.host.thread(WORKER)["group"] = dict(MANUAL)

        def pin():
            self.host.thread(LEAD)["pinned"] = True
        self.grouped()
        group(), pin()
        self.perform(self.until("settle-task"))
        with self.attempt(case="the user took the group away during the cleanup"):
            self.host.thread(WORKER)["group"] = None
            self.assertEqual(self.next("ok")["reason"], "dispatcher_working")
            group()
            self.work()
            self.assert_void(self.next(), WORKER, "sidebarGroup")
        with self.attempt(case="the user took the pin away during the cleanup"):
            self.host.thread(LEAD)["pinned"] = False
            self.assertEqual(self.next("ok")["reason"], "dispatcher_working")
            pin()
            self.assert_void(self.drive()[1], LEAD, "pinned")
        self.perform(self.drive(until="ungroup-worker")[1]["action"])
        archive_worker = self.next("ok")["action"]
        self.assertEqual(archive_worker["step"], "archive-worker")
        with self.attempt(case="a group after `ungroup-worker`"):
            group()
            self.later()
            self.assert_void(self.next(), WORKER, "sidebarGroup")
            self.assertEqual(len(self.calls("ungroup")), 1)
        self.perform(archive_worker)
        self.perform(self.drive(until="unpin-self")[1]["action"])
        self.assertEqual(self.next("ok")["action"]["step"], "archive-self")
        pin()
        self.later()
        self.assert_void(self.next(), LEAD, "pinned")
        self.assertEqual(len(self.calls("unpin")), 1)

    def test_a_schedule_that_moves_to_another_thread(self):
        session = self.session(self.unit(), schedule="patrol")
        self.approve(f"session_enabled:{session}")
        with self.attempt(case="before the deletion"):
            self.host.schedules[0]["boundThreadId"] = "another"
            self.assert_void(self.next(), "patrol", "schedule_foreign")
        with self.attempt(case="the deletion was refused"):
            self.assertEqual(self.next()["action"]["step"], "delete-schedule")
            self.host.schedules[0]["boundThreadId"] = "another"
            self.assert_void(self.next("refused"), "patrol", "schedule_foreign")

    def test_a_thread_that_disappears(self):
        with self.attempt(lane="grouped"):
            self.grouped()
            action = self.until("settle-task")
            with self.attempt(thread=DISPATCHER):
                self.delete(DISPATCHER)
                self.assert_void(self.next("refused"), DISPATCHER, "deleted")
            self.perform(action)
            self.delete(WORKER)
            answer = self.next("ok")
            self.assert_void(answer, WORKER, "deleted")
            self.assert_halt(answer, "confirmation_void")
        with self.attempt(lane="direct"):
            self.version1(state=True)
            self.perform(self.until("send-cleanup"))
            self.delete(WORKER)
            # Nobody can read the messages of this thread any more.
            self.assert_void(self.next("ok"), WORKER, "deleted")
            self.assertEqual(self.clean(f"thread_deleted:{WORKER}")["dryRun"]["actions"][0]["step"], "deliver-summary")

    def test_work_of_others_is_no_change(self):
        self.grouped()
        self.approve()
        other = self.bootstrap(lead="lead-2", target="other", dispatcher="dispatcher-2")
        self.submit(other, "x", "task.steer", task="x", targetRef="refs/heads/other", summary="Theirs")
        self.host.add("lead-2")
        self.assertEqual(self.next()["action"]["step"], "settle-task")

    def test_a_decision_during_the_cleanup(self):
        gid = self.grouped()
        self.perform(self.until("settle-task"))
        self.assertEqual(self.next("ok")["reason"], "dispatcher_working")
        self.decision(gid)
        self.work()
        answer = self.next()
        self.assertEqual((answer["state"], answer["reason"]), ("halt", "confirmation_void"), answer)
        self.assertEqual(self.calls("archive"), [])


class GroupedCleanup(RunFixture):
    def begin(self, **fields):
        gid = self.grouped(**fields)
        self.perform(self.until("settle-task"))
        answer = self.next("ok")
        self.assertEqual((answer["state"], answer["reason"]), ("wait", "dispatcher_working"))
        return gid, self.queued_settles(gid)[0]

    def test_a_worker_that_still_runs_and_one_without_a_receipt(self):
        gid, command = self.begin()
        job = self.start_settle(gid, command)
        self.later()
        self.assertEqual(self.next()["reason"], "cleanup_running")
        self.clean_worker(job, receipt=False)
        self.later()
        self.assert_halt(self.next(), "cleanup_receipt_missing", f"{gid}/{TASK}")
        self.assertEqual(self.calls("archive"), [])

    def test_changed_inputs_delete_nothing(self):
        gid, command = self.begin(state=True)
        self.commit(self.path, "late.txt")
        data = self.clean_worker(self.start_settle(gid, command))
        self.assertFalse(data["gitStatusClean"])
        self.later()
        self.assert_halt(self.next(), "inputs_changed", f"{gid}/{TASK}")

    def stored_command(self):
        """The issuing run stores the command and ends before it forwards the wake."""
        gid = self.grouped(state=True)
        action = self.until("settle-task")
        paths = {f"{{{name}}}": str(self.file(value)) for name, value in action["files"].items()}
        submit = [paths.get(argument, argument) for argument in action["argv"]]
        self.run_process(submit, self.repo)
        return gid, action, submit

    def assert_waits(self, answer):
        self.assertEqual((answer["state"], answer["reason"]), ("wait", "dispatcher_working"), answer)

    def assert_repeated(self, answer, action):
        self.assertEqual({**(answer["action"] or {}), "id": action["id"]}, action, answer)
        return answer["action"]

    def reported(self, result):
        """The answer of the command says nothing about its wake."""
        gid, action, _submit = self.stored_command()
        for _ in range(2):
            self.assert_waits(self.next(result))
            self.assertEqual(self.stored()["outstanding"]["id"], action["id"])
        self.later()
        self.assert_repeated(self.next(), action)
        self.later()
        again = self.assert_repeated(self.next(result), action)
        return gid, action, again

    def test_a_reported_success_does_not_end_the_repetition(self):
        gid, action, _again = self.reported("ok")
        self.later()
        with self.attempt(case="the user cancels"):
            self.host.thread(LEAD)["pendingRequestCount"] = 1
            self.assertEqual(self.next("ok")["reason"], "message_queued")
        with self.attempt(case="bad evidence"):
            self.assertEqual(self.next("ok", evidence=self.evidence(drop=("listing",)))["reason"], "evidence_missing")
            self.assert_repeated(self.next(), action)
        name = action["files"]["command"]["commandId"]
        self.edit(gid, lambda group: group["commands"][name].update(status="rejected"))
        self.assert_halt(self.next("ok"), "cleanup_failed", f"{gid}/{TASK}")

    def test_a_reported_refusal_does_not_end_the_repetition(self):
        _gid, _action, again = self.reported("refused")
        self.perform(again)
        self.assert_waits(self.next("refused"))
        self.assertIsNone(self.stored()["outstanding"])
        self.work()
        self.assertEqual(self.next()["action"]["step"], "archive-worker")

    def test_a_wake_that_nobody_sent_is_returned_again(self):
        gid, action, submit = self.stored_command()
        with self.attempt(case="it was sent"):
            self.perform(action)
            self.later()
            self.assert_waits(self.next())
        with self.attempt(case="the unit changed"):
            self.commit(self.path, "late.txt")
            self.later()
            self.assert_void(self.next(), WORKER, "head")
        # The issuing run can still send it. Neither this wait nor a queued message forgets the wake.
        self.assert_waits(self.next())
        self.host.message(LEAD, "Later", pending=True)
        self.host.thread(LEAD).update(activeRunId=None, status="completed")
        self.assertEqual(self.next()["reason"], "message_queued")
        self.host.thread(LEAD)["pendingRequestCount"] = 0
        self.assert_repeated(self.next(), action)
        for repetition in range(3):
            # The repetition creates no second command, so every further interruption is answered the same way.
            if repetition:
                self.run_process(submit, self.repo)
            self.later()
            again = self.assert_repeated(self.next(), action)
        with self.attempt(case="the answer of a repetition was seen"):
            self.assert_waits(self.next("ok"))
            self.later()
            self.assert_repeated(self.next(), action)
        self.assertEqual(self.perform(again), "ok")
        self.assertEqual(len(self.queued_settles(gid)), 1)
        self.assert_waits(self.next("ok"))
        self.work()
        self.assertEqual(self.next()["action"]["step"], "archive-worker")

    def test_a_failed_command(self):
        gid, command = self.begin()
        for status in ("rejected", "held", "reconcile_required"):
            with self.attempt(status=status):
                self.edit(gid, lambda group: group["commands"][command].update(status=status))
                self.later()
                self.assert_halt(self.next(), "cleanup_failed", f"{gid}/{TASK}")

    def test_a_rejected_command_is_planned_again_with_a_new_id(self):
        gid, command = self.begin()
        self.claim(gid, command)
        self.group_flow(gid, "complete", command, "--status", "rejected", "--no-send")
        self.host.finish(DISPATCHER) if self.host.thread(DISPATCHER)["activeRunId"] else None
        self.later()
        self.assert_halt(self.next(), "cleanup_failed", f"{gid}/{TASK}")
        self.until("archive-worker")
        ids = [name for name, row in self.record(gid)["commands"].items() if row["op"] == "task.settle"]
        self.assertEqual(len(ids), 2)

    def test_a_refresh_after_the_cleanup_is_awaited(self):
        gid, _command = self.begin()
        self.work()
        self.request_refresh(gid)
        answer = self.next()
        self.assertEqual((answer["state"], answer["reason"], answer["final"]), ("wait", "refresh_pending", False), answer)
        self.edit(gid, lambda group: group["outbox"][-1].update(state="claimed"))
        self.later()
        self.assertEqual(self.next()["action"]["step"], "archive-worker")

    def test_the_dispatcher_must_be_idle(self):
        gid, command = self.begin()
        self.end_settle_running(gid, command)
        self.later()
        answer = self.next()
        self.assertEqual((answer["reason"], answer["subject"]), ("dispatcher_working", DISPATCHER))
        self.host.finish(DISPATCHER)
        self.later()
        self.assertEqual(self.next()["action"]["step"], "archive-worker")

    def end_settle_running(self, gid, command):
        self.host.message(DISPATCHER, "Wake")
        job = self.start_settle(gid, command)
        self.clean_worker(job)
        self.end_settle(job)


class DirectCleanup(RunFixture):
    def begin(self):
        self.path = self.version1(state=True)
        self.perform(self.until("send-cleanup"))

    def test_waiting_and_a_second_message(self):
        self.begin()
        self.assertEqual(self.next("ok")["reason"], "cleanup_running")
        text = self.host.items[LOCAL, WORKER][-1]["text"]
        self.direct_cleanup(WORKER)
        self.host.call("t3_thread_send", {"threadId": WORKER, "message": text, "clientRequestId": "other"})
        self.host.finish(WORKER)
        self.later()
        self.assert_halt(self.next(), "cleanup_ambiguous", WORKER)

    def test_a_receipt_that_proves_nothing(self):
        cases = [("cleanup_failed", {"marker": "[t3-coordinator-cleanup:0:0]"}), ("cleanup_failed", {"headSha": "1" * 40}),
                 ("cleanup_failed", {"worktreePath": "/elsewhere"}), ("cleanup_failed", {"gitStatusClean": False}),
                 ("inputs_changed", {"inputsUnchanged": False}), ("cleanup_receipt_missing", {"extra": 1}),
                 ("cleanup_receipt_missing", {"summary": 1}), ("cleanup_failed", {"removedWorktrees": [str(self.repo)]})]
        self.begin()
        for reason, change in cases:
            with self.attempt(change=str(change)):
                self.direct_cleanup(WORKER, **change)
                self.later()
                self.assert_halt(self.next("ok"), reason, WORKER)
                self.assertEqual(self.calls("archive"), [])

    def test_the_receipt_must_match_the_worktree(self):
        self.begin()
        self.direct_cleanup(WORKER)
        self.later()
        file = self.workflow_file(self.path)
        cases = {"dirty": lambda: (self.path / "new.txt").write_text("new"),
                 "commit": lambda: self.commit(self.path, "late.txt"),
                 "stage": lambda: self.edit_state(self.path, lambda state: state.update(stage="completed")),
                 "unreadable": file.with_name("t3-workflow-state.lock").unlink,
                 "gone": lambda: self.git("worktree", "remove", "--force", self.path)}
        for name, change in cases.items():
            with self.attempt(change=name):
                change()
                self.assert_halt(self.next("ok"), "cleanup_failed", WORKER)
                self.assertEqual(self.stored()["proofs"], {})
        with self.attempt(change="open resources"), unittest.mock.patch.object(
                gitfacts, "stage_gate", return_value=["active non-terminal delegates remain (1)"]):
            self.assert_halt(self.next("ok"), "cleanup_failed", WORKER)
        self.assertEqual(self.next("ok")["action"]["step"], "settle-worker")

    def test_a_removed_worktree_that_git_still_lists(self):
        self.begin()
        child = self.tmp / "trees" / "listed"
        self.git("worktree", "add", "-q", "--detach", child, "HEAD")
        shutil.rmtree(child)
        self.direct_cleanup(WORKER, removedWorktrees=[str(child)])
        with self.attempt(listed=True):
            self.assert_halt(self.next("ok"), "cleanup_failed", WORKER)
        self.git("worktree", "prune")
        self.assertEqual(self.next("ok")["action"]["step"], "settle-worker")

    def test_more_work_after_the_cleanup(self):
        self.begin()
        self.direct_cleanup(WORKER)
        self.host.message(WORKER, "More work")
        self.host.finish(WORKER)
        self.later()
        self.assert_halt(self.next("ok"), "confirmation_void", WORKER)

    def test_the_proof_survives_a_new_confirmation(self):
        self.begin()
        self.direct_cleanup(WORKER)
        self.later()
        self.assertEqual(self.next("ok")["action"]["step"], "settle-worker")
        self.assert_halt(self.next("refused"), "action_refused")
        plan = self.clean()
        self.assertEqual([row["step"] for row in plan["dryRun"]["actions"]],
                         ["settle-worker", "archive-worker", "deliver-summary", "archive-self"])
        self.approve()
        steps, _answer = self.drive()
        self.assertEqual(len(steps), 4)
        self.assertEqual(len(self.calls("t3_thread_send")), 1)

    def assert_child_is_planned(self, child):
        """The rejected cleanup proves nothing, so a new plan removes the child too."""
        self.assertIn("send-cleanup", [row["step"] for row in self.clean()["dryRun"]["actions"]])
        with self.attempt(case="work in the child"):
            (child / "new.txt").write_text("new")
            self.assertIn(("child_dirty", WORKER), self.blocked())
            self.clean(f"child_dirty:{WORKER}")
        self.approve()
        _steps, answer = self.drive()
        self.assertEqual(answer["action"]["step"], "archive-self")
        self.assertFalse(child.exists())

    def test_a_child_worktree_after_the_cleanup_leaves_no_proof(self):
        self.begin()
        self.direct_cleanup(WORKER)
        with self.attempt(case="before the receipt was read"):
            child = self.child(self.path, "late")
            answer = self.next("ok")
            self.assert_void(answer, WORKER, "children")
            self.assertEqual(self.stored()["proofs"], {})
            self.assert_child_is_planned(child)
        settle = self.next("ok")["action"]
        self.assertEqual(settle["step"], "settle-worker")
        child = self.child(self.path, "late")
        with self.attempt(case="the next step was refused"):
            self.assert_halt(self.next("refused"), "action_refused", WORKER)
            self.assert_child_is_planned(child)
        self.perform(settle)
        self.assert_void(self.next("ok"), WORKER, "children")
        self.assert_child_is_planned(child)

    def test_a_commit_after_the_cleanup_leaves_no_proof(self):
        self.begin()
        self.direct_cleanup(WORKER)
        self.assertEqual(self.next("ok")["action"]["step"], "settle-worker")
        self.assert_halt(self.next("refused"), "action_refused")

        def planned():
            return [row["step"] for row in self.clean()["dryRun"]["actions"] if row["phase"] == "A"]
        self.assertEqual(planned(), ["settle-worker", "archive-worker"])
        # Work without a new run of the Worker.
        self.commit(self.path, "late.txt")
        self.merge(TASK)
        self.assertEqual(planned(), ["send-cleanup", "settle-worker", "archive-worker"])
        self.approve()
        self.assertEqual(self.drive()[0][0], ("send-cleanup", WORKER))
        self.assertEqual(len(self.calls("t3_thread_send")), 2)

    def test_a_removed_child_worktree_that_is_back_leaves_no_proof(self):
        self.path = self.version1(state=True)
        child = self.child(self.path)
        self.perform(self.until("send-cleanup"))
        self.direct_cleanup(WORKER)
        self.assertEqual(self.next("ok")["action"]["step"], "settle-worker")
        self.git("worktree", "add", "-q", "--detach", child, "HEAD")
        self.later()
        self.assert_void(self.next(), WORKER, "children")
        self.assertIn(("child_mismatch", WORKER), self.blocked())

    def test_a_problem_of_another_worker_and_the_proof(self):
        """The comparison of the whole unit comes later than the proof, and a wait for others comes first."""
        gid = self.unit()
        self.member(gid, task="first", worker="a-worker")
        self.begin()
        self.direct_cleanup(WORKER)
        command = next(name for name, row in self.record(gid)["commands"].items() if row["op"] == "task.settle")
        with self.attempt(case="a failure"):
            self.edit(gid, lambda group: group["commands"][command].update(status="held"))
            self.assert_halt(self.next("ok"), "cleanup_failed", f"{gid}/first")
            self.assertEqual(list(self.stored()["proofs"]), [f"v1/{TASK}"])
        with self.attempt(case="a change"):
            self.commit(self.tmp / "trees/first", "late.txt")
            self.assert_void(self.next("ok"), "a-worker", "head")
            self.assertEqual(list(self.stored()["proofs"]), [f"v1/{TASK}"])
        self.host.message(DISPATCHER, "Wake")
        with self.attempt(case="a wait with a new child worktree"):
            self.child(self.path, "late")
            self.assert_void(self.next("ok"), WORKER, "children")
            self.assertEqual(self.stored()["proofs"], {})
        answer = self.next("ok")
        self.assertEqual((answer["state"], answer["reason"]), ("wait", "dispatcher_working"), answer)
        self.assertEqual(list(self.stored()["proofs"]), [f"v1/{TASK}"])
        self.host.finish(DISPATCHER)
        with self.attempt(case="a new child worktree during the wait"):
            self.child(self.path, "late")
            self.assert_void(self.next(), WORKER, "children")
            self.assertIn("send-cleanup", [row["step"] for row in self.clean()["dryRun"]["actions"]])
        self.assertEqual(self.next()["action"]["step"], "settle-worker")

    def test_receipt_text(self):
        good = {"marker": "m", "worktreePath": "/w", "headSha": "1", "inputsUnchanged": True, "gitStatusClean": True,
                "removedWorktrees": [], "deletedBranches": [], "retained": [], "diskFreeSummary": "1", "summary": "s"}
        text = json.dumps(good)
        self.assertEqual(direct.parse_receipt(text), good)
        self.assertEqual(direct.parse_receipt(f"Done.\n```json\n{text}\n```\n"), good)
        for bad in (None, "", "Done", f"{text} and more", f"```json\n{text}\n```\n```json\n{text}\n```", "[]", "[" * 5000,
                    text.replace("true", "1"), json.dumps({key: good[key] for key in list(good)[1:]})):
            self.assertIsNone(direct.parse_receipt(bad), str(bad)[:80])


class Variants(RunFixture):
    """Units with an unusual shape, from the confirmation to the end."""

    def finish(self, *accept):
        self.approve(*accept)
        steps, answer = self.drive()
        self.assertEqual(steps[-1], ("archive-self", LEAD), answer)
        return [step for step, _subject in steps]

    def test_an_accepted_command_and_decision(self):
        gid = self.unit()
        self.submit(gid, "later", "task.steer", task="later", summary="Later")
        self.decision(gid)
        accept = [f"{code}:{subject}" for code, subject in self.blocked()]
        self.assertEqual(self.finish(*accept), ["close-group", "archive-dispatcher", "deliver-summary", "archive-self"])
        self.assertIn("accepted by the user", self.record(gid)["closeReason"])

    def test_an_accepted_open_task_that_moves_before_the_close(self):
        gid = self.unit()
        path = self.member(gid, v2=True, status="running", merged=False)
        self.workflow(path, stage="stage2-implementing")
        accept = [f"{code}:{subject}" for code, subject in self.blocked()]
        action = self.until("close-group", *accept)
        self.assertIn("--force", action["argv"])
        for name, change in {"flow": lambda: self.edit_flow(f"group-{gid}", TASK, run="another"),
                             "task": lambda: self.edit(gid, lambda group: group["tasks"][TASK].update(note="x"))}.items():
            with self.attempt(change=name):
                change()
                self.assertEqual(self.perform(action), "refused")
                self.assertEqual(self.record(gid)["status"], "active")
        self.assertEqual(self.perform(action), "ok")
        self.assertEqual(self.next("ok")["action"]["step"], "archive-dispatcher")

    def test_an_open_legacy_task_with_merged_work_is_settled(self):
        gid = self.grouped(status="running")
        self.assertEqual(self.finish()[:2], ["settle-task", "archive-worker"])
        self.assertEqual(self.record(gid)["status"], "closed")

    def test_a_merged_pull_request_and_ignored_files(self):
        self.grouped(merged=False)
        (self.path / ".gitignore").write_text(".tmp\n")
        self.commit(self.path, ".gitignore", ".tmp\n")
        (self.path / ".tmp").write_text("kept")
        self.host.pr(7, f"feat/{TASK}", self.git("rev-parse", "HEAD", at=self.path))
        plan = self.clean()
        shown = next(row for row in plan["dryRun"]["stays"] if row["kind"] == "ignored_files")
        self.assertIn(str(self.path / ".tmp"), shown["reason"])
        self.assertEqual(preflight.some(["a\udcff.txt"]), "a\\udcff.txt")
        self.assertEqual(self.finish()[0], "settle-task")
        self.assertEqual((self.path / ".tmp").read_text(), "kept")

    def test_a_worker_that_was_cleaned_before(self):
        """An earlier cleanup counts. Work after it makes the task unclean again."""
        gid = self.grouped()
        self.submit(gid, "earlier", "task.settle", workerThreadId=WORKER, payload={
            "worktreePath": str(self.path), "inputDigest": gitfacts.check_inputs(self.path, "0" * 64)["digest"]})
        self.dispatch(gid)
        lanes = [row["lane"] for row in self.clean()["dryRun"]["threads"] if row["role"] == "worker"]
        self.assertEqual(lanes, ["archive-only"])
        with self.attempt(work=False):
            self.assertEqual(self.finish(), ["archive-worker", "close-group", "archive-dispatcher", "deliver-summary",
                                             "archive-self"])
        self.host.message(WORKER, "More work")
        self.host.finish(WORKER)
        self.assertEqual(self.finish()[:2], ["settle-task", "archive-worker"])

    def grouped_after_direct(self, path):
        """The records of the earlier task stay as they are. Its proof answers for them in the archive predicate."""
        self.perform(self.until("send-cleanup"))
        self.direct_cleanup(WORKER)
        self.assertEqual(self.next("ok")["action"]["step"], "settle-worker")
        self.assertEqual(self.next("refused")["reason"], "action_refused")
        gid = self.unit(dispatcher="dispatcher-2")
        self.worktree = path
        self.launch_record(gid, task="second", status="completed", dispatcher="dispatcher-2")
        self.assertEqual(self.perform(self.until("archive-worker")), "ok")
        self.assertEqual(self.next("ok")["action"]["step"], "close-group")

    def test_a_grouped_task_after_a_version_1_cleanup(self):
        self.grouped_after_direct(self.version1(state=True))

    def test_a_grouped_task_after_the_cleanup_of_a_closed_group(self):
        self.grouped_after_direct(self.closed_member("other"))

    def closed_member(self, target):
        """A finished task of a closed group with another target branch."""
        path = self.tree(TASK)
        self.git("branch", target)
        gid = self.unit(target=target)
        self.submit(gid, "launch", "task.launch", targetRef=f"refs/heads/{target}", transportMode="local-direct-legacy")
        self.claim(gid, "launch")
        self.bind_worker(gid, status="completed")
        self.complete(gid, "launch")
        self.close(gid)
        self.host.add(WORKER, worktreePath=str(path), branch=f"feat/{TASK}")
        self.workflow(path)
        return path

    def test_a_remote_worker_with_a_verified_cleanup(self):
        gid = self.unit()
        self.cleaned(gid, environment=REMOTE)
        for item in self.record(gid)["outbox"]:
            if not item["acked"]:
                self.flow("group", "pending-deliveries", "--group", gid, "--ack", item["outboxId"], "--no-send")
        self.complete(gid, CLEANUP)
        subject = f"{REMOTE}/{WORKER}"
        receipt = next((self.common / "t3-project-groups-v1/receipts").glob("cleanup-*.json"))
        with self.attempt(receipt="not verified"):
            data = json.loads(receipt.read_text())
            group_store.atomic_write_json(receipt, {**data, "status": "pending_run_verification"})
            self.assertIn(("remote_cleanup_required", subject), self.blocked())
        link = "[Remote task](t3://thread/remote)"

        def change(request, envelope):
            if (request["kind"], request["environmentId"]) == ("thread", REMOTE):
                envelope["result"]["thread"]["link"] = link
        plan = self.preflight(evidence=self.evidence(mutate=change))
        self.assertIn(link, plan["mustInclude"])
        self.show(plan)
        self.host.say(plan["code"])
        self.assertTrue(self.confirm(plan, evidence=self.evidence(mutate=change))["confirmed"])
        answer = self.next()
        self.assertEqual(answer["action"]["args"],
                         {"action": "archive", "threadId": WORKER, "environmentId": REMOTE}, answer)
        self.assertEqual(self.perform(answer["action"]), "ok")
        close = self.next("ok")["action"]
        self.assertEqual(close["step"], "close-group")
        self.perform(close)
        self.perform(self.next("ok")["action"])
        summary = self.next("ok")
        self.assertIn({"threadId": subject, "link": link}, summary["summary"]["archived"])
        self.assertIn(link, summary["action"]["mustInclude"])

    def test_an_exact_local_squash(self):
        self.grouped(merged=False)
        self.git("merge", "-q", "--squash", f"feat/{TASK}")
        self.git("commit", "-qm", "Squash")
        self.assertEqual(self.clean()["dryRun"]["threads"][1]["mergeProof"], "exact_content")
        self.assertEqual(self.finish()[0], "settle-task")

    def test_a_closed_group_with_an_enabled_session(self):
        gid = self.unit()
        session = self.session(gid, schedule="patrol")
        self.close(gid)
        self.assertEqual(self.finish(f"session_enabled:{session}"),
                         ["delete-schedule", "disable-session", "archive-dispatcher", "deliver-summary", "archive-self"])

    def test_the_default_session_file(self):
        self.version1(state=True)
        self.session()
        own = next(self.home_sessions().glob("*.json"))
        default = own.with_name("default.json")
        with self.attempt(owner="this Coordinator"):
            own.rename(default)
            [(code, session)] = self.blocked()
            self.assertEqual(code, "session_enabled")
            action = self.until("disable-session", f"session_enabled:{session}")
            self.assertEqual(action["argv"][action["argv"].index("--coordinator") + 1], "default")
            self.assertEqual(self.perform(action), "ok")
            self.assertEqual(self.next("ok")["action"]["step"], "deliver-summary")
        with self.attempt(owner="another Coordinator"):
            data = json.loads(own.read_text())
            own.unlink()
            group_store.atomic_write_json(default, {**data, "coordinatorThreadId": "lead-2"})
            self.clean()
        with self.attempt(kind="symlink"):
            own.rename(own.with_name("target"))
            own.symlink_to(own.with_name("target"))
            self.assertEqual({code for code, _subject in self.blocked()}, {"session_unreadable"})

    def home_sessions(self):
        return group_store.autonomous_group_paths(self.repo, "g", "refs/heads/main")[0].parent.with_name("sessions")

    def test_a_reopened_legacy_task_and_a_milestone_before_the_close(self):
        gid = self.grouped()
        action = self.until("close-group")
        cases = {
            "task": lambda: self.bind_worker(gid, status="running", awaiting=True),
            "milestone": lambda: self.flow("group", "notify", "--dispatcher", DISPATCHER, "--no-send", "--file", self.file({
                "version": 1, "groupId": gid, "epoch": 1, "taskId": TASK, "notificationId": "late", "kind": "milestone",
                "terminal": True, "summary": "Late"}))}
        for name, change in cases.items():
            with self.attempt(change=name):
                change()
                before = self.record(gid)
                self.assertEqual(self.perform(action), "refused")
                self.assertEqual(self.record(gid), before)
                self.assertEqual(self.next("refused")["reason"], "confirmation_void")

    def test_a_long_conversation(self):
        """The code can be on an older page, and a run ID needs no page of its own."""
        self.unit()
        plan = self.clean()
        self.host.say(plan["code"])
        for _ in range(45):
            self.host.reply(LEAD, "Working")
        self.assertGreater(len(self.host.pages(LEAD)), 2)
        self.assertTrue(self.confirm(plan)["confirmed"])

    def test_changed_inputs_in_the_direct_lane(self):
        self.path = self.version1(state=True)
        child = self.child(self.path)
        self.perform(self.until("send-cleanup"))
        cases = {"file": lambda: (self.path / "new.txt").write_text("new"),
                 "child": lambda: self.commit(child, "new.txt"),
                 "slot": lambda: self.child(self.path, "second")}
        for name, change in cases.items():
            with self.attempt(change=name):
                change()
                self.direct_cleanup(WORKER)
                self.assertTrue(child.exists())
                self.later()
                self.assert_halt(self.next("ok"), "inputs_changed", WORKER)

    def test_changed_inputs_in_the_grouped_lane(self):
        gid = self.grouped(state=True)
        child = self.child(self.path)
        action = self.until("settle-task")
        cases = {"file": lambda: (self.path / "new.txt").write_text("new"),
                 "child": lambda: self.commit(child, "new.txt"),
                 "slot": lambda: self.child(self.path, "second")}
        for name, change in cases.items():
            with self.attempt(change=name):
                change()
                self.perform(action)
                self.dispatch(gid)
                self.assertTrue(child.exists())
                self.later()
                self.assert_halt(self.next("ok"), "inputs_changed", f"{gid}/{TASK}")

    def test_a_tidy_archive_with_and_without_a_new_commit(self):
        self.grouped()
        self.perform(self.until("settle-task"))
        self.work()
        self.host.call("t3_thread_organize", {"action": "archive", "threadId": WORKER}, DISPATCHER)
        with self.attempt(commit=False):
            self.assertEqual(self.next("ok")["action"]["step"], "close-group")
        with self.attempt(commit=True):
            self.commit(self.path, "late.txt")
            self.assert_void(self.next("ok"), WORKER, "head")


class ArchivePredicate(unittest.TestCase):
    """Which reasons of the archive predicate the proof of a direct cleanup answers."""

    def failures(self, reasons, *, orphans=(), direct="v1/a", broken=(), uncleaned=()):
        key, use = (LOCAL, WORKER), SimpleNamespace(intent={"cleanupRunId": "r:ordinal:2"}, name="g/b")
        others = [SimpleNamespace(intent={}, name=name, threads={key}) for name in broken]
        items = [SimpleNamespace(name="g/b", use=use), SimpleNamespace(name=direct, use=None),
                 *(SimpleNamespace(name=row.name, use=row) for row in others)]
        view = SimpleNamespace(key=key, items=items, runs={"g/b": "r:ordinal:2", direct: "r:ordinal:1"},
                               uncleaned=uncleaned, run="r:ordinal:2", thread={}, row={})
        unit = SimpleNamespace(proofs={direct: {}}, scope=SimpleNamespace(thread=LEAD, repository=SimpleNamespace(
            orphans=list(orphans), uses=[SimpleNamespace(threads={key}, **vars(use)), *others])))
        failing = lambda row: ["task_open"] if row in others else []
        with unittest.mock.patch.object(archive, "worker_failures", return_value=list(reasons)), \
                unittest.mock.patch.object(archive, "cleanup_failures", side_effect=failing):
            return phases.archive_failures(unit, view)

    def test_only_the_own_version_1_records_are_no_orphans(self):
        own = {"version": 1, "coordinator": LEAD, "thread": WORKER}
        self.assertEqual(self.failures(["orphan_record"], orphans=[own]), [])
        for other in ({**own, "coordinator": "lead-2"}, {**own, "version": 2}):
            self.assertEqual(self.failures(["orphan_record"], orphans=[own, other]), ["orphan_record"])
        elsewhere = {**own, "coordinator": "lead-2", "thread": "other"}
        self.assertEqual(self.failures(["orphan_record"], orphans=[own, elsewhere]), [])

    def test_a_proof_answers_only_for_its_own_task(self):
        reasons = [*sorted(preflight.CLEARED), "busy", "open_command"]
        self.assertEqual(self.failures(reasons, direct="c/a", broken=["c/a"]), ["busy", "open_command"])
        self.assertEqual(self.failures(reasons, direct="c/a", broken=["c/a", "c/b"]), reasons)
        self.assertEqual(self.failures(reasons, direct="c/a", broken=["c/a"], uncleaned=["any"]), reasons)


class Ending(RunFixture):
    def begin(self):
        self.unit()
        return self.until("deliver-summary")

    def test_the_summary_names_what_was_done(self):
        gid = self.grouped(state=True)
        child = self.child(self.path)
        action = self.until("deliver-summary")
        self.assertTrue({str(child), "tmp/child", action["code"]} <= set(action["mustInclude"]))
        self.assertEqual(self.stored()["summary"]["code"], action["code"])
        self.assertEqual(self.record(gid)["status"], "closed")

    def test_waiting_for_the_reader(self):
        action = self.begin()
        self.assertEqual(self.next()["reason"], "issuing_run_active")
        self.host.reply(LEAD, "\n".join(action["mustInclude"]))
        self.assertEqual(self.next()["reason"], "summary_reply")
        self.later()
        self.assertEqual(self.next()["reason"], "summary_reply")
        self.host.say(action["code"])
        self.assertEqual(self.next()["action"]["step"], "archive-self")

    def test_a_summary_that_nobody_saw_is_issued_again(self):
        action = self.begin()
        self.later()
        again = self.next()["action"]
        self.assertEqual(again["step"], "deliver-summary")
        self.assertNotEqual(again["code"], action["code"])
        self.perform(again)
        self.assertEqual(self.next()["action"]["step"], "archive-self")

    def test_another_reply_shows_the_summary_again(self):
        action = self.begin()
        self.host.reply(LEAD, "\n".join(action["mustInclude"]))
        self.host.say("What about the other branch?")
        self.assert_halt(self.next(), "summary_unconfirmed", LEAD, final=False)
        again = self.next()["action"]
        self.assertEqual(again["step"], "deliver-summary")
        self.assertNotEqual(again["code"], action["code"])
        self.host.reply(LEAD, "\n".join(again["mustInclude"]))
        self.host.say(action["code"])
        self.assert_halt(self.next(), "summary_unconfirmed", LEAD, final=False)

    def test_a_message_after_the_code_stops_the_self_archive(self):
        action = self.begin()
        self.perform(action)
        self.assertEqual(self.next()["action"]["step"], "archive-self")
        self.host.say("Wait")
        self.assert_halt(self.next(), "summary_unconfirmed", LEAD, final=False)
        self.assertFalse(self.host.thread(LEAD)["archived"])

    def test_a_queued_message_stops_the_self_archive(self):
        self.perform(self.begin())
        self.host.message(LEAD, "Milestone", pending=True)
        self.assert_halt(self.next(), "summary_unconfirmed", LEAD, final=False)

    def test_an_archive_by_hand_is_not_the_end_of_the_run(self):
        self.begin()
        self.host.thread(LEAD).update(archived=True)
        answer = self.next()
        self.assert_void(answer, LEAD, "archived")


del UnitFixture
