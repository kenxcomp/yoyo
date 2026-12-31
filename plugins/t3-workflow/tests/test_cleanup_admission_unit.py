"""Unit tests of the targets in a settlement: their admission, the workflow proof and the end of the operation."""
import json
import os
from unittest.mock import patch

from retirement_support import DISPATCHER, LEAD, TASK, WORKER
from settlement_support import SettlementSupport
from sidebar_support import CLEANUP
from test_retirement_phases import RetirementExecutionFixture
from cleanup_targets import choice, commands, execute, prompts, remote
from cleanup_targets.store import Store
from communication import cleanup_admission, group_commands, groups
from policy import cleanup_preferences
from policy.cleanup_preferences import TARGETS
from retirement import gitfacts

ALL = dict.fromkeys(TARGETS, True)
DONE, NO_ORIGIN = ("deleted", None), ("skipped", "no_origin")


def flags(*names):
    return {name: name in names for name in TARGETS}


class SettlementTargets(SettlementSupport, RetirementExecutionFixture):
    """A group task in a repository without an origin."""

    def setUp(self):
        super().setUp()
        self.git("config", "--remove-section", "remote.origin")
        self.threads = self.tmp / "threads"
        self.threads.mkdir()
        self.shim("t3", f'exec cat "{self.threads}/$3.json"')
        self.store = Store((self.repo / ".git").resolve())
        self.payload = None

    def saved(self, targets=None):
        """A choice from the saved profile of this HOME."""
        view = cleanup_preferences.read("")
        cleanup_preferences.change("", choice.TASK, ["global"], {**(targets or ALL), "dontAskAgain": True}, view["revision"])
        return choice.saved(cleanup_preferences.read("")["profiles"][choice.TASK], choice.TASK)

    def selected(self, gid, targets=None, tasks=(TASK,)):
        """A choice that the user made in the picker of the host."""
        view = cleanup_preferences.view({"global_layer": {}, "project": {}}, "")
        prompt = prompts.ask(self.store, choice.TASK, LEAD, [f"task:{gid}/{task}" for task in tasks], view)
        labels = prompt["labels"]["en"]
        picked = [labels[number] for number, name in enumerate(TARGETS) if (targets or ALL)[name]]
        answer = {"channel": "native", "promptId": prompt["promptId"], "threadId": LEAD, "question": prompt["text"]["en"],
                  "options": labels, "selected": picked, "answered": True}
        return prompts.seal(self.store, prompt["promptId"], LEAD, answer)["choice"]

    def identity(self, path, **fields):
        return {"worktreePath": os.path.realpath(path), "taskBranch": f"feat/{TASK}",
                "expectedHeadSha": self.git("rev-parse", "HEAD", at=path), "targetRef": "refs/heads/main",
                "ignored": {"copies": [], "unknown": []}, **fields}

    def member(self, *args, **kwargs):
        path = super().member(*args, **kwargs)
        self.path = path
        return path

    def try_submit(self, gid, field, *, command="settle", path=None, source="user-confirmed", **payload):
        body = {"version": 1, "groupId": gid, "targetRef": "refs/heads/main", "commandId": command, "op": "task.settle",
                "authSource": source, "evidenceRef": "test", "taskId": TASK, "workerThreadId": WORKER}
        data = {"worktreePath": str(path or self.path), "cleanupTargets": field, **payload}
        return group_commands.submit(self.repo, body, payload=data, lead_thread=LEAD)

    def assert_refused(self, code, *args, **kwargs):
        files = {path: path.read_bytes() for path in (self.repo / ".git").rglob("*.json")}
        with self.assertRaisesRegex(ValueError, code) as caught:
            self.try_submit(*args, **kwargs)
        # `t3-flow.py` hides the text of a subclass.
        self.assertIs(type(caught.exception), ValueError)
        self.assertEqual({path: path.read_bytes() for path in (self.repo / ".git").rglob("*.json")}, files)

    def check(self, gid, field, source):
        """The admission alone, for a source whose command needs more fields."""
        command = {"groupId": gid, "commandId": "x", "taskId": TASK, "op": "task.settle", "authSource": source,
                   "targetRef": "refs/heads/main"}
        payload = {"worktreePath": str(self.path), "cleanupTargets": field}
        return cleanup_admission.before_submit(self.repo, command, payload)(self.record(gid))

    def integrate_into_the_task(self):
        """Another active group that has the branch of this task as its target."""
        groups.bootstrap(self.repo, target_ref=f"refs/heads/feat/{TASK}", lead_thread="another-lead", project="p",
                         inherit_prefs=False)


class Admission(SettlementTargets):
    def test_a_saved_choice_has_to_be_the_current_one(self):
        gid = self.unit()
        path = self.member(gid)
        field = {**self.saved(), "identity": self.identity(path)}
        self.saved(flags("worktree"))
        self.assert_refused("profile_changed", gid, field)
        field = {**self.saved(), "identity": self.identity(path)}
        self.check(gid, field, "autonomous-policy")
        first = self.try_submit(gid, field)
        self.saved(flags())         # A replay follows its frozen envelope.
        self.assertTrue(self.try_submit(gid, field)["idempotent"])
        self.assertFalse(first.get("idempotent"))

    def test_a_user_choice_serves_one_request(self):
        gid = self.unit()
        path = self.member(gid)
        chosen = self.selected(gid, flags("worktree"))
        field = {**chosen, "identity": self.identity(path)}
        for source in ("autonomous-policy", "standing-rule", "system-refresh"):
            with self.assertRaisesRegex(ValueError, "source_refused"):
                self.check(gid, field, source)
        self.assert_refused("selection_mismatch", gid, {**field, "targets": ALL})
        self.assert_refused("selection_subject", gid, {**self.selected(gid, tasks=("other",)), "identity": self.identity(path)})
        self.assertTrue(self.try_submit(gid, field)["submitted"])
        self.assertTrue(self.try_submit(gid, field)["idempotent"])
        self.assert_refused("selection_consumed", gid, field, command="settle-2")

    def test_the_identity_has_to_be_the_live_task(self):
        gid = self.unit()
        path = self.member(gid)
        chosen, good = self.saved(), self.identity(path)
        for change in ({"worktreePath": str(self.repo)}, {"taskBranch": "main"}, {"expectedHeadSha": "a" * 40},
                       {"targetRef": "refs/heads/next"}):
            with self.subTest(change=change):
                self.assert_refused("identity_mismatch", gid, {**chosen, "identity": {**good, **change}})
        self.assert_refused("identity_invalid", gid, {**chosen, "identity": None})
        self.assert_refused("choice_invalid", gid, {**chosen, "identity": good, "more": 1})
        self.assert_refused("choice_invalid", gid, None)
        self.assert_refused("retirement_owned", gid, {**chosen, "identity": good}, archiveBy="lead")
        self.assert_refused("task_not_local", gid, {**chosen, "identity": good}, environmentId="linked")
        self.commit(path, "later")
        self.assert_refused("identity_mismatch", gid, {**chosen, "identity": good})

    def test_an_empty_choice_has_no_identity(self):
        gid = self.unit()
        self.member(gid)
        self.assertTrue(self.try_submit(gid, {**self.saved(flags()), "identity": None})["submitted"])

    def test_other_commands_and_payloads_are_not_touched(self):
        for op, payload in (("task.steer", {"cleanupTargets": 1}), ("task.settle", None), ("task.settle", {})):
            check = cleanup_admission.before_submit("/nonexistent", {"op": op}, payload)
            self.assertIsNone(check({})())


class SettlementExecution(SettlementTargets):
    def submit(self, gid, command, op, *, payload=None, **fields):
        if op == "task.settle" and self.payload:
            payload = {**payload, "cleanupTargets": self.payload(gid, payload["worktreePath"])}
        return super().submit(gid, command, op, payload=payload, **fields)

    @property
    def context(self):
        network = remote.Network(dict(os.environ))
        return commands.Context(self.repo, network)

    def settled(self, targets=None, *, archive=True, use=None):
        """A task whose settle command carries targets, with its Worker settled and archived."""
        self.payload = use or (lambda _gid, path: {**self.saved(targets), "identity": self.identity(path)
                                                   if any((targets or ALL).values()) else None})
        gid = self.unit()
        self.path = self.tree(TASK)
        self.cleaned(gid)
        if archive:
            self.host.thread(WORKER)["archived"] = True
        return gid

    def show(self, *names):
        for name in names:
            (self.threads / f"{name}.json").write_text(json.dumps(self.host.read(name)))

    def usable(self, **selector):
        self.show(WORKER, LEAD, DISPATCHER)
        self.outputs += 1
        directory = self.tmp / f"targets-{self.outputs}"
        missing = commands.collect(self.context, directory, **selector)["missing"]
        for request in missing:
            (directory / "raw").mkdir(exist_ok=True)
            (directory / "raw" / f"{request['id']}.json").write_text(json.dumps(self.answer(request)))
        self.assertEqual(commands.collect(self.context, directory, **selector)["missing"], [])
        return directory

    def execute(self, gid, directory=None):
        directory = directory or self.usable(group=gid, command=CLEANUP)
        with patch.dict(os.environ):
            gitfacts.isolate_environment()
            return commands.run(self.context, directory, group=gid, command=CLEANUP)

    def outcome(self, answer):
        self.assertEqual(answer["status"], "finished", answer)
        return [(row["status"], row["reason"]) for row in answer["rows"]]

    def test_a_settled_and_archived_task_loses_its_targets(self):
        gid = self.settled()
        before = self.record(gid)
        answer = self.execute(gid)
        self.assertEqual(self.outcome(answer), [DONE, DONE, NO_ORIGIN])
        self.assertFalse(self.path.exists())
        self.complete(gid, CLEANUP)
        self.assertEqual(self.execute(gid, "/nonexistent"), answer)
        self.assertEqual(before["tasks"], self.record(gid)["tasks"])

    def test_every_missing_proof_of_the_workflow_keeps_the_targets(self):
        gid = self.settled(archive=False)
        self.assertEqual(self.outcome(self.execute(gid)), [("retained", "archive_unproven")] * 3)
        self.assertTrue(self.path.exists())

    def test_a_newer_run_after_the_archive_keeps_the_targets(self):
        """D7: the archive of the cleanup is no proof for what the thread did later."""
        gid = self.settled()
        directory = self.usable(group=gid, command=CLEANUP)
        self.host.thread(WORKER)["runCount"] += 1
        self.show(WORKER)
        self.assertEqual(self.outcome(self.execute(gid, directory)), [("retained", "archive_unproven")] * 3)

    def test_the_target_branch_of_an_active_group_keeps_the_targets(self):
        gid = self.settled()
        self.integrate_into_the_task()
        self.assertEqual(self.outcome(self.execute(gid)), [("retained", "protected_branch")] * 3)
        self.assertTrue(self.path.exists())

    def test_an_unsettled_cleanup_keeps_the_targets_without_evidence(self):
        self.payload = lambda _gid, path: {**self.saved(), "identity": self.identity(path)}
        gid = self.unit()
        self.path = self.tree(TASK)
        self.begin_cleanup(gid)
        self.assertEqual(self.outcome(self.execute(gid, "/nonexistent")), [("retained", "cleanup_unfinished")] * 3)

    def test_a_command_without_targets_starts_nothing(self):
        gid = self.unit()
        self.path = self.tree(TASK)
        self.cleaned(gid)
        self.assertEqual(self.execute(gid, "/nonexistent"), {"status": "no_targets", "operationId": None, "rows": []})
        with patch.dict(os.environ):
            found = commands.run(self.context, "/nonexistent", group=gid, command="other")
        self.assertEqual((found["status"], found["reason"]), ("refused", "command_unknown"))
        self.assertFalse(self.store.root.exists())

    def test_an_interrupted_settlement_is_resumed_after_its_command(self):
        """D16: neither the worktree nor an open command is needed."""
        gid = self.settled()
        directory = self.usable(group=gid, command=CLEANUP)
        with patch.object(execute._Run, "_read_back", side_effect=KeyboardInterrupt), \
                self.assertRaises(KeyboardInterrupt):
            self.execute(gid, directory)
        self.assertFalse(self.path.exists())
        name = self.context.book.store.names("operations")[0]
        self.complete(gid, CLEANUP)
        before = self.record(gid)
        with patch.dict(os.environ):
            gitfacts.isolate_environment()
            answer = commands.run(self.context, self.usable(operation=name), operation=name)
        self.assertEqual(self.outcome(answer), [DONE, DONE, NO_ORIGIN])
        self.assertEqual(self.record(gid), before)


class Plans(SettlementTargets):
    def plan(self, gid, chosen, directory=None):
        context = commands.Context(self.repo, remote.Network(dict(os.environ)))
        if directory is None:
            self.outputs += 1
            directory = self.tmp / f"plan-{self.outputs}"
            commands.collect(context, directory, group=gid, task=TASK)
        return commands.plan(context, gid, TASK, chosen, directory)

    def test_the_payload_of_a_plan_is_admitted(self):
        gid = self.unit()
        path = self.member(gid)
        answer = self.plan(gid, self.selected(gid))
        self.assertEqual([(row["disposition"], row["reason"]) for row in answer["rows"]],
                         [("delete", None), ("delete", None), ("keep", "no_origin")], answer)
        self.assertEqual(answer["cleanupTargets"]["identity"], self.identity(path))
        self.assertTrue(self.try_submit(gid, answer["cleanupTargets"])["submitted"])
        with self.assertRaisesRegex(choice.Refused, "selection_consumed"):
            self.plan(gid, {key: value for key, value in answer["cleanupTargets"].items() if key != "identity"})

    def test_every_payload_of_a_plan_is_admitted(self):
        gid = self.unit()
        path = self.member(gid)
        git = lambda *args: self.git(*args, at=path)
        pause = lambda: (git("bisect", "start"), git("checkout", "-q", "--detach", "HEAD~1"))
        for label, change, chosen, is_bound, reason in (
                ("attached", lambda: None, ALL, True, None),
                ("detached", lambda: git("checkout", "-q", "--detach"), flags("worktree"), True, None),
                ("detached with branches", lambda: None, ALL, False, "ownership_unproven"),
                ("paused", lambda: (git("checkout", "-q", f"feat/{TASK}"), git("bisect", "start")), ALL, True,
                 "git_operation_active"),
                ("paused and detached", pause, ALL, False, "git_operation_active"),
                ("paused and detached, the worktree alone", lambda: None, flags("worktree"), False, "git_operation_active")):
            with self.subTest(label):
                change()
                answer = self.plan(gid, self.saved(chosen))
                self.assertEqual((answer["rows"][0]["reason"], answer["cleanupTargets"] is not None), (reason, is_bound))
                if is_bound:
                    self.check(gid, answer["cleanupTargets"], "user-confirmed")
                else:
                    self.assertEqual({row["disposition"] for row in answer["rows"]}, {"keep"})

    def test_the_payload_binds_the_copies_of_a_conditional_worktree(self):
        gid = self.unit()
        path = self.member(gid)
        (self.repo / ".git/info/exclude").write_text(".env\n")
        for root in (self.repo, path):
            (root / ".env").write_text("same")
        (path / "scratch").touch()
        answer = self.plan(gid, self.saved())
        self.assertEqual([(row["disposition"], row["reason"]) for row in answer["rows"]][:2],
                         [("conditional", "untracked_changes")] * 2)
        self.assertEqual(answer["rows"][0]["inventory"]["copies"], [".env"])
        self.assertEqual(answer["cleanupTargets"]["identity"]["ignored"], answer["rows"][0]["inventory"])
        self.check(gid, answer["cleanupTargets"], "user-confirmed")

    def test_the_target_branch_of_an_active_group_is_planned_to_stay(self):
        gid = self.unit()
        self.member(gid)
        self.integrate_into_the_task()
        self.assertEqual([row["reason"] for row in self.plan(gid, self.saved())["rows"]][:2], ["protected_branch"] * 2)

    def test_a_plan_without_targets_needs_no_evidence(self):
        gid = self.unit()
        self.member(gid)
        answer = self.plan(gid, self.saved(flags()), "/nonexistent")
        self.assertEqual([row["reason"] for row in answer["rows"]], ["not_selected"] * 3)
        self.assertIsNone(answer["cleanupTargets"]["identity"])

    def test_a_task_elsewhere_keeps_its_targets(self):
        gid = self.unit()
        self.member(gid, environment="linked")
        answer = self.plan(gid, self.saved())
        self.assertEqual([row["reason"] for row in answer["rows"]], ["linked_machine"] * 3)
        self.assertIsNone(answer["cleanupTargets"])

    def test_a_worktree_that_is_gone(self):
        gid = self.unit()
        self.git("worktree", "remove", self.member(gid))
        self.assertEqual([row["reason"] for row in self.plan(gid, self.saved())["rows"]],
                         ["already_absent", "ownership_unproven", "ownership_unproven"])

    def test_a_standalone_cleanup_of_an_unsettled_task(self):
        """D4: the group still owns the worktree."""
        gid = self.unit()
        path = self.member(gid, status="running")
        context = commands.Context(self.repo, remote.Network(dict(os.environ)))
        answer = commands.prepare(context, path, WORKER, self.saved(), "/nonexistent", "main")
        self.assertEqual([row["reason"] for row in answer["rows"]], ["owned_by_workflow"] * 3, answer)

    def test_unreadable_registration_omits_payload_so_settlement_proceeds(self):
        """C7: a listed worktree with a damaged .git pointer retains targets and omits cleanupTargets."""
        gid = self.unit()
        path = self.member(gid)
        (path / ".git").write_text("not a gitdir pointer\n")
        answer = self.plan(gid, self.saved())
        self.assertEqual(answer["status"], "planned")
        self.assertEqual({row["disposition"] for row in answer["rows"]}, {"keep"})
        self.assertIsNone(answer["cleanupTargets"])
        submitted = super(Plans, self).submit(gid, "settle-ordinary", "task.settle",
                                              payload={"worktreePath": str(path)}, taskId=TASK, workerThreadId=WORKER)
        self.assertTrue(submitted["submitted"])


del SettlementSupport, RetirementExecutionFixture
if __name__ == "__main__":
    import unittest
    unittest.main()
