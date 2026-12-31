"""Unit tests of the cleanup targets in a retirement: rows, bound facts, step order, transitions and the summary."""
import json
import os
import subprocess
import sys
from unittest.mock import patch

from retirement_support import CLI, LEAD, TASK, WORKER
from sidebar_support import REMOTE
from test_cleanup_targets_unit import HOSTED, late_group
from test_retirement_unit import RunFixture
from cleanup_targets import choice, claims, commands, execute as executor, journal, mutations, observe, remote, usage
from cleanup_targets.store import Store
from communication import groups
from policy import cleanup_preferences
from policy.cleanup_preferences import TARGETS
from retirement import execute, gitfacts, ledger, targets

ALL = dict.fromkeys(TARGETS, True)
OTHER = "thread:other-worker"


def flags(*names):
    return {name: name in names for name in TARGETS}


class End(BaseException):
    """The program ends here, without any cleanup."""


class TargetsRun(RunFixture):
    """A retirement with targets against a local bare origin. The executor runs in this process."""

    def setUp(self):
        super().setUp()
        self.bare = self.tmp / "origin.git"
        self.git("clone", "-q", "--bare", self.repo, self.bare)
        self.git("remote", "set-url", "origin", HOSTED)
        self.shim("ssh-stub", f'case "$*" in *upload-pack*) exec git upload-pack {self.bare};; '
                              f'*receive-pack*) exec git receive-pack {self.bare};; esac')
        self.shim("gh", 'echo "[]"')
        self.threads = self.tmp / "threads"
        self.threads.mkdir()
        self.shim("t3", f'exec cat "{self.threads}/$3.json"')
        self.caller = {**os.environ, "GIT_SSH_COMMAND": str(self.bin / "ssh-stub"), "GIT_SSH_VARIANT": "simple"}
        looked = patch.object(usage, "processes", return_value=[])
        self.processes = looked.start()
        self.addCleanup(looked.stop)
        self.choose()

    @property
    def network(self):
        return remote.Network(self.caller)

    @property
    def store(self):
        return Store((self.repo / ".git").resolve())

    def choose(self, chosen=ALL):
        """Save a profile, and use it from now on."""
        view = cleanup_preferences.read("")
        cleanup_preferences.change("", choice.COORDINATOR, ["global"], {**chosen, "dontAskAgain": True}, view["revision"])
        document = choice.saved(cleanup_preferences.read("")["profiles"][choice.COORDINATOR], choice.COORDINATOR)
        self.option = targets.Option(str(self.file(document)), self.network)

    def tree(self, name, **fields):
        path = super().tree(name, **fields)
        self.git("push", "-q", self.bare, "main", f"feat/{name}")
        return path

    # ---- commands ----
    def retire(self, *args, at=None, expected=0):
        """The planning commands with the option, in this process."""
        if args[0] not in ("scope", "preflight", "confirm") or at or expected:
            return super().retire(*args, at=at, expected=expected)
        gitfacts.isolate_environment()
        options, accepted = dict(zip(args[1::2], args[2::2])), [args[i + 1] for i, a in enumerate(args) if a == "--accept"]
        if args[0] == "scope":
            result = execute.scope(self.repo, LEAD, self.option)
        elif args[0] == "preflight":
            result = execute.run_preflight(self.repo, LEAD, options["--evidence"], accepted, self.option)
        else:
            result = execute.confirm(self.repo, LEAD, options["--plan"], options["--evidence"], accepted, self.option)
        return json.loads(json.dumps(result))

    def answer(self, request):
        return None if request["kind"].startswith("target_") else super().answer(request)

    def evidence(self, *, collect=True, **fields):
        directory = super().evidence(**fields)
        if self.option and collect:
            execute.collect(self.repo, LEAD, directory, self.option)
        return directory

    def rows(self, plan=None):
        """{(worker, target): (disposition, reason)} of the Dry-Run."""
        dry = (plan or self.preflight())["dryRun"]
        found = [((row["worker"], row["target"]), (row["disposition"], row["reason"])) for row in dry["targets"]]
        found += [((row["worker"], row["target"]), ("keep", row["reason"])) for row in dry["stays"]
                  if row["kind"] == "cleanup_target"]
        self.assertEqual(len(found), len(dict(found)), "a target has two rows")
        return dict(found)

    def reasons(self, worker=WORKER, plan=None):
        found = self.rows(plan)
        return [found[worker, target][1] for target in TARGETS]

    # ---- the executor ----
    def execution_evidence(self, action):
        subject = {"retirement": LEAD, "action": action["id"]}
        for (_environment, name) in self.host.threads:
            (self.threads / f"{name}.json").write_text(json.dumps(self.host.read(name)))
        self.outputs += 1
        directory = self.tmp / f"targets-{self.outputs}"
        context = commands.Context(self.repo, self.network)
        for request in commands.collect(context, directory, **subject)["missing"]:
            (directory / "raw").mkdir(exist_ok=True)
            (directory / "raw" / f"{request['id']}.json").write_text(json.dumps(self.answer(request)))
        commands.collect(context, directory, **subject)
        return directory

    def reclaim(self, action, directory=None):
        directory = directory or self.execution_evidence(action)
        return commands.run(commands.Context(self.repo, self.network), directory, retirement=LEAD, action=action["id"])

    def perform(self, action):
        if action["step"] != "reclaim-targets":
            return super().perform(action)
        answer = self.reclaim(action)
        self.assertEqual(answer["status"], "finished", answer)
        return "ok"

    def operations(self):
        return [record for _name, record in journal.Journal(self.store).records()]

    def refs(self, branch=f"feat/{TASK}"):
        """What is left: the worktree, the local branch and the branch on origin."""
        return (self.path.exists(), bool(self.git("for-each-ref", f"refs/heads/{branch}")),
                bool(self.git("for-each-ref", f"refs/heads/{branch}", at=self.bare)))

    def lead(self, folder=None):
        """Another active group. Without a folder the host gives no answer for its Coordinator."""
        self.git("branch", "next", "main")
        groups.bootstrap(self.repo, target_ref="refs/heads/next", lead_thread="another-lead", project="p", inherit_prefs=False)
        if folder:
            self.lead_works_in(folder)

    def lead_works_in(self, folder):
        (self.threads / "another-lead.json").write_text(json.dumps({"thread": {
            **self.host.read(LEAD)["thread"], "threadId": "another-lead", "worktreePath": str(folder)}}))

    def interrupted(self, action):
        """The executor ends directly after Git has removed the worktree."""
        real, directory = mutations.run, self.execution_evidence(action)

        def end(argv, **options):
            real(argv, **options)
            raise End
        with patch.object(mutations, "run", end), patch.object(journal.Journal, "release"), self.assertRaises(End):
            self.reclaim(action, directory)
        # This process stands for the ended one.
        record = self.operations()[-1]
        record["owner"] = record["child"] = None
        journal.Journal(self.store).save(record)


class Planned(TargetsRun):
    def test_every_target_has_one_row_and_all_of_it_is_disclosed(self):
        self.grouped()
        plan = self.preflight()
        self.assertEqual((plan["verdict"], plan["evidenceNeeded"]), ("clean", []), plan["blockers"])
        head = self.git("rev-parse", "HEAD", at=self.path)
        self.assertEqual(self.rows(plan), {(WORKER, target): ("delete", None) for target in TARGETS})
        for row in plan["dryRun"]["targets"]:
            for text in (row.get("path") or row["ref"], "delete", head):
                self.assertIn(text, row["text"])
            self.assertIn(row["text"], plan["mustInclude"])
        self.assertFalse([row for row in plan["dryRun"]["stays"] if row["kind"] in ("worktree", "branch")])
        self.assertIn("checkout", [row["kind"] for row in plan["dryRun"]["stays"]])
        steps = [(row["step"], row["subject"]) for row in plan["dryRun"]["actions"]]
        self.assertEqual(steps[steps.index(("archive-worker", WORKER)) + 1], ("reclaim-targets", WORKER))

    def test_kept_targets_are_named_with_their_reason(self):
        self.grouped()
        self.choose(flags("localBranch", "remoteBranch"))
        plan = self.preflight()
        self.assertEqual(self.reasons(plan=plan), ["not_selected", "worktree_retained", None])
        kept = [row for row in plan["dryRun"]["stays"] if row["kind"] == "cleanup_target"]
        self.assertEqual([set(row) for row in kept], [{"kind", "subject", "reason", "worker", "target", "text"}] * 2)
        self.assertEqual([row["subject"] for row in kept], [str(self.path.resolve()), f"refs/heads/feat/{TASK}"])
        for row in kept:
            self.assertTrue({row["text"], row["subject"]} <= set(plan["mustInclude"]))
            self.assertIn("keep", row["text"])
            self.assertIn(row["reason"], row["text"])
        self.choose(flags())
        plan = self.preflight()
        self.assertEqual(self.reasons(plan=plan), ["not_selected"] * 3)
        self.assertNotIn("reclaim-targets", [row["step"] for row in plan["dryRun"]["actions"]])

    def test_ignored_files_are_named_one_by_one(self):
        self.grouped()
        for name in (".env", "cache"):
            (self.path / name).write_text("same\n")
        (self.repo / ".env").write_text("same\n")
        (self.repo / ".git/info/exclude").write_text(".env\ncache\n")
        plan = self.preflight()
        self.assertEqual(self.rows(plan)[WORKER, "worktree"], ("conditional", "ignored_files_present"))
        for name in (".env", "cache"):
            place = str(self.path.resolve() / name)
            self.assertEqual(len([text for text in plan["mustInclude"] if text.startswith(place)]), 1)

    def test_the_copies_of_a_kept_worktree_are_no_deletion(self):
        self.grouped()
        (self.repo / ".git/info/exclude").write_text(".env\n")
        for root in (self.repo, self.path):
            (root / ".env").write_text("same\n")
        self.git("worktree", "lock", self.path)
        plan = self.preflight()
        self.assertEqual(self.reasons(plan=plan), ["worktree_locked", "worktree_retained", None], plan["blockers"])
        self.assertFalse([text for text in plan["mustInclude"] if ".env" in text])
        self.assertEqual([row["target"] for row in plan["dryRun"]["targets"]], ["remoteBranch"])

    def test_untracked_files_keep_every_target(self):
        """A later cleanup can remove them, but the retirement executes only the rows that it has confirmed."""
        self.grouped()
        (self.path / "scratch").touch()
        self.assertEqual(self.rows(), {(WORKER, target): ("keep", "untracked_changes") for target in TARGETS})

    def test_the_target_branch_of_an_active_group_stays(self):
        self.grouped()
        groups.bootstrap(self.repo, target_ref=f"refs/heads/feat/{TASK}", lead_thread="another-lead", project="p",
                         inherit_prefs=False)
        self.lead_works_in(self.repo)
        self.assertEqual(self.reasons(), ["protected_branch"] * 3)

    def test_another_coordinator_in_the_worktree_keeps_it(self):
        self.grouped()
        self.lead()
        for folder, reason in ((self.repo, None), (self.path, "protected_checkout"), (self.path / "sub", "protected_checkout")):
            with self.subTest(folder=folder):
                self.lead_works_in(folder)
                self.assertEqual(self.reasons(), [reason] * 3)

    def test_a_coordinator_without_an_answer_keeps_everything(self):
        self.grouped()
        self.lead()
        directory = self.evidence()
        plan = self.preflight(evidence=directory)
        self.assertEqual((plan["verdict"], [row["subject"] for row in plan["evidenceNeeded"]]), ("blocked", ["another-lead"]))
        for _collection in range(observe.TRIES - 1):
            execute.collect(self.repo, LEAD, directory, self.option)
        plan = self.preflight(evidence=directory)
        self.assertEqual((plan["verdict"], plan["evidenceNeeded"]), ("clean", []), plan["blockers"])
        self.assertEqual(self.reasons(plan=plan), ["evidence_unreadable"] * 3)

    def test_a_workflow_that_starts_during_the_reads_of_the_host(self):
        for running, reason in ((claims.running, "evidence_unreadable"), (late_group, "owned_by_workflow")):
            with self.subTest(reason=reason):
                self.setUp()
                self.assert_late_group_counts(running, reason)

    def assert_late_group_counts(self, running, reason):
        self.grouped()
        self.lead(self.repo)
        self.git("branch", "later", "main")
        real, load, seen = observe.live_thread, observe.load, []

        def look(name):
            seen.append(name)
            return real(name)

        def late(*args, **options):
            facts = load(*args, **options)
            groups.bootstrap(self.repo, target_ref="refs/heads/later", lead_thread="late", project="p", inherit_prefs=False)
            return facts
        with patch.object(observe, "live_thread", look), patch.object(observe, "load", late), patch.object(
                claims, "running", running):
            self.assertEqual(self.reasons(), [reason] * 3)
        self.assertEqual(seen, ["late"])       # The evidence has the other one, and the own one is bound in another way.

    def test_what_changes_the_digest(self):
        self.grouped()
        (self.repo / ".git/info/exclude").write_text(".env\n")
        first = self.preflight()["digest"]
        self.assertEqual(self.preflight()["digest"], first)
        # Unrelated work on the target branch changes nothing that the user has confirmed.
        self.commit(self.repo, "unrelated")
        self.git("push", "-q", self.bare, "main")
        self.assertEqual(self.preflight()["digest"], first)
        seen = {first}
        for change in (lambda: (self.path / ".env").write_text("x"), lambda: (self.repo / ".env").write_text("x"),
                       lambda: self.git("push", "-q", self.bare, f":feat/{TASK}"),
                       lambda: self.git("symbolic-ref", "HEAD", "refs/heads/trunk", at=self.bare),
                       lambda: self.choose(flags("worktree"))):
            change()
            found = self.preflight()["digest"]
            self.assertNotIn(found, seen)
            seen.add(found)

    def test_missing_evidence_blocks_and_is_named(self):
        self.grouped()
        plan = self.preflight(evidence=self.evidence(collect=False))
        self.assertEqual(plan["verdict"], "blocked")
        self.assertEqual({row["kind"] for row in plan["evidenceNeeded"]},
                         {"target_origin", "target_pr_head", "target_pr_base"})
        self.assertEqual(plan["reasons"], ["evidence_missing"])
        self.assertEqual({tuple(row["for"]) for row in plan["evidenceNeeded"]}, {("preflight", "confirm")})
        plan = self.clean()
        self.host.say(plan["code"])
        self.assertEqual(self.confirm(plan, evidence=self.evidence(collect=False))["reasons"], ["evidence_missing"])

    def test_a_refused_choice_refuses_every_command(self):
        self.grouped()
        directory = self.evidence()
        cleanup_preferences.change("", choice.COORDINATOR, ["global"], {**flags(), "dontAskAgain": True},
                                   cleanup_preferences.read("")["revision"])
        found = execute.scope(self.repo, LEAD, self.option)
        self.assertEqual((found["status"], found["reasons"], found["requests"]), ("refused", ["profile_changed"], []))
        self.assertEqual(execute.collect(self.repo, LEAD, directory, self.option),
                         {"collection": None, "written": [], "missing": []})
        found = self.preflight(evidence=directory)
        self.assertEqual((found["verdict"], found["reasons"], found["evidenceNeeded"]), ("refused", ["profile_changed"], []))
        found = self.confirm({"digest": "a" * 64}, evidence=directory)
        self.assertEqual((found["confirmed"], found["reasons"]), (False, ["profile_changed"]))

    def test_workers_whose_targets_always_stay(self):
        gid = self.unit()
        self.path = self.member(gid)
        self.member(gid, task="far", worker=OTHER, environment=REMOTE)
        plan = self.preflight()
        self.assertEqual({name for (worker, _target), (_way, name) in self.rows(plan).items() if worker != WORKER},
                         {"linked_machine"})
        (self.path / "dirty").write_text("x")
        plan = self.preflight(f"worktree_dirty:{WORKER}")
        self.assertEqual(self.reasons(plan=plan), ["worker_retained"] * 3)
        (self.path / "dirty").unlink()
        with patch.object(claims, "running", return_value="another group"):
            self.assertEqual(self.reasons(), ["owned_by_workflow"] * 3)

    def test_a_shared_worktree_belongs_to_the_last_worker(self):
        gid = self.unit()
        self.path = self.member(gid)
        self.launch_record(gid, task="second", worker=OTHER, status="completed")
        self.edit(gid, lambda group: group["tasks"]["second"].update(worktreePath=str(self.path)))
        self.host.add(OTHER, worktreePath=str(self.path), branch=f"feat/{TASK}")
        plan = self.preflight()
        first, last = sorted((WORKER, OTHER))
        self.assertEqual(plan["verdict"], "clean", plan["blockers"])
        self.assertEqual(self.reasons(first, plan), ["owned_by_workflow"] * 3)
        self.assertEqual(self.reasons(last, plan), [None] * 3)
        steps = [(row["step"], row["subject"]) for row in plan["dryRun"]["actions"]]
        self.assertEqual([row for row in steps if row[0] == "reclaim-targets"], [("reclaim-targets", last)])
        self.assertLess(steps.index(("archive-worker", first)), steps.index(("reclaim-targets", last)))


class EarlierWork(TargetsRun):
    """What a plan makes of a Worker that an earlier run has already handled."""

    def test_a_worker_that_is_archived_already(self):
        self.grouped()
        self.until("reclaim-targets")
        self.host.say("Again")
        plan = self.preflight()
        self.assertEqual(self.reasons(plan=plan), [None] * 3, plan["blockers"])
        steps = [row["step"] for row in plan["dryRun"]["actions"]]
        self.assertNotIn("archive-worker", steps)
        self.assertIn("reclaim-targets", steps)
        with patch.object(targets.phases, "is_archived", return_value=False):
            self.assertEqual(self.reasons(), ["archive_unproven"] * 3)

    def test_a_worktree_that_an_earlier_operation_has_deleted(self):
        self.grouped()
        self.choose(flags("worktree"))
        self.until("close-group")
        self.assertEqual(self.refs(), (False, True, True))
        self.host.say("Again")
        self.choose()
        plan = self.preflight()
        self.assertEqual(self.reasons(plan=plan), ["already_absent", None, None], plan["blockers"])
        self.assertEqual([row.get("attribution") for row in plan["dryRun"]["stays"] if row.get("target") == "worktree"],
                         ["executor"])
        # Another thread at the same path has no part in that operation.
        record = self.operations()[0]
        record["binding"]["thread"] = OTHER
        journal.Journal(self.store).save(record)
        self.assertEqual(self.reasons(), ["already_absent", "ownership_unproven", "ownership_unproven"])

    def test_a_standalone_cleanup_explains_the_missing_worktree_of_an_archived_worker(self):
        self.path = self.version1()
        head = self.git("rev-parse", "HEAD", at=self.path)
        subject = targets.Subject(str(self.path.resolve()), f"feat/{TASK}", head, "main")
        self.git("worktree", "remove", self.path)
        self.assertIn(("worktree_missing", WORKER), {(row["code"], row["subject"]) for row in self.preflight()["blockers"]})
        record = journal.new(journal.operation_id("x"), journal.STANDALONE, {"thread": WORKER}, {"targets": ALL}, subject,
                             main=str(self.repo), registration=None, ignored={"copies": [], "unknown": []}, origin=None)
        for row in record["targets"]:
            row["acknowledged"] = True
            journal.finish_row(record, row["target"], None, "", status="deleted", attribution="executor")
        with self.store.lock("operations"):
            journal.Journal(self.store).save(record)
        self.assertIn("worktree_missing", self.preflight()["reasons"])      # its cleanup cannot run any more
        self.host.thread(WORKER)["archived"] = True
        plan = self.preflight()
        self.assertEqual(plan["verdict"], "clean", plan["blockers"])
        self.assertEqual(self.reasons(plan=plan), ["already_absent", "cleanup_unfinished", "cleanup_unfinished"])
        self.option = None
        self.assertIn("worktree_missing", {row["code"] for row in self.preflight()["blockers"]})


class Executed(TargetsRun):
    def test_a_complete_run_and_its_summary(self):
        self.grouped(state=True)
        self.approve()
        steps, answer = self.drive(until="deliver-summary")
        self.assertEqual([name for name, _subject in steps][:4],
                         ["settle-task", "archive-worker", "reclaim-targets", "close-group"], answer)
        self.assertEqual(self.refs(), (False, False, False))
        rows = answer["summary"]["targets"]
        self.assertEqual([(row["worker"], row["target"], row["status"], row["reason"], row["attribution"]) for row in rows],
                         [(WORKER, target, "deleted", None, "executor") for target in TARGETS])
        for row in rows:
            self.assertIn("deleted", row["text"])
            self.assertIn(row["text"], answer["action"]["mustInclude"])
        self.assertFalse([row for row in answer["summary"]["stays"] if row["kind"] == "cleanup_target"])
        steps, _answer = super(RunFixture, self).drive()
        self.assertEqual(steps[-1][0], "archive-self")
        self.assertTrue(self.host.thread(LEAD)["archived"])

    def test_a_direct_worker_and_a_mixed_choice(self):
        self.path = self.version1(state=True)
        self.choose(flags("worktree", "remoteBranch"))
        self.approve()
        steps, answer = self.drive(until="deliver-summary")
        self.assertIn(("reclaim-targets", WORKER), steps, answer)
        self.assertEqual(self.refs(), (False, True, False))
        self.assertEqual([(row["status"], row["reason"]) for row in answer["summary"]["targets"]],
                         [("deleted", None), ("retained", "not_selected"), ("deleted", None)])

    def test_the_action_names_itself_and_only_the_outstanding_one_runs(self):
        self.grouped()
        action = self.until("reclaim-targets")
        self.assertEqual((action["kind"], action["files"]), ("command", {}))
        self.assertEqual(action["argv"], ["python3", "-B", targets.EXECUTOR, "run", "--retirement", LEAD, "--action",
                                          action["id"], "--evidence", "{evidence}"])
        directory = self.execution_evidence(action)
        for name in ("reclaim-targets-000000000000", ""):
            self.assertEqual(self.reclaim({"id": name}, directory)["reason"], "action_not_outstanding")
        self.assertEqual(self.refs(), (True, True, True))
        self.assertEqual(self.operations(), [])
        first = self.reclaim(action, directory)
        self.assertEqual(self.reclaim(action, directory), first)
        found = commands.run(commands.Context(self.repo, self.network), directory, operation=first["operationId"])
        self.assertEqual(found["reason"], "retirement_operation")

    def test_a_ledger_that_ends_during_the_run_stops_the_next_deletion(self):
        self.grouped()
        action, calls = self.until("reclaim-targets"), []
        directory, real = self.execution_evidence(action), targets._outstanding

        def fence(*args):
            calls.append(args)
            if len(calls) == 3:     # the start, the worktree and then the local branch
                raise executor.Refused("action_not_outstanding")
            return real(*args)
        with patch.object(targets, "_outstanding", fence):
            self.assertEqual(self.reclaim(action, directory)["reason"], "action_not_outstanding")
        self.assertEqual(self.refs(), (False, True, True))

    # `attempt` copies the repository, which gives every worktree another registration. So each case is a test here.
    def assert_archive_is_proven_again(self, **change):
        self.grouped()
        action = self.until("reclaim-targets")
        self.host.thread(WORKER).update(change)
        rows = self.reclaim(action)["rows"]
        self.assertEqual({row["reason"] for row in rows}, {"archive_unproven"}, rows)
        self.assertEqual(self.refs(), (True, True, True))

    def test_an_unarchived_worker_keeps_everything(self):
        self.assert_archive_is_proven_again(archived=False)

    def test_a_newer_run_keeps_everything(self):
        self.assert_archive_is_proven_again(latestRunId=self.host.run_id(WORKER, 9), runCount=9)

    def test_no_step_before_the_proven_archive(self):
        self.grouped()
        self.until("archive-worker")
        with patch.object(targets.phases, "is_archived", return_value=False):
            step = execute.plans.Step("A", "reclaim-targets", WORKER)
            local = execute.Local(self.repo, LEAD)
            unit = execute.Unit(local, execute.evidence.Evidence(), {})
            with self.assertRaises(execute.Stop) as stopped:
                targets.Progress(local, self.stored()).action(unit, step)
        self.assertEqual(stopped.exception.reason, "archive_unproven")


class PartialRemovals(TargetsRun):
    """A worktree that Git could not delete completely is a result of the plan in this run, and a blocker of the next one."""

    def without_pointer(self, argv, **options):
        if "remove" not in argv:
            return self.run_git(argv, **options)
        (self.path / ".git").unlink()
        return 255

    def reclaimed_in_part(self):
        action, self.run_git = self.until("reclaim-targets"), mutations.run
        with patch.object(mutations, "run", self.without_pointer):
            return [(row["status"], row["reason"]) for row in self.reclaim(action)["rows"]]

    def blockers(self):
        return {(row["code"], row["subject"]) for row in self.preflight()["blockers"]}

    def test_the_run_goes_on_and_its_summary_shows_it(self):
        self.grouped()
        self.assertEqual(self.reclaimed_in_part(), [
            ("retained", "removal_incomplete"), ("retained", "worktree_retained"), ("deleted", None)])
        answer = self.next("ok")
        self.assertEqual((answer["action"] or {}).get("step"), "close-group", answer)
        self.assertIn(("worktree_foreign", WORKER), self.blockers())
        self.assertEqual(self.perform(answer["action"]), "ok")
        _steps, answer = self.drive(until="deliver-summary")
        self.assertEqual([(row["status"], row["reason"]) for row in answer["summary"]["targets"]], [
            ("retained", "removal_incomplete"), ("retained", "worktree_retained"), ("deleted", None)])

    def test_an_executor_that_ends_before_it_records_the_rest(self):
        self.grouped()
        action, self.run_git = self.until("reclaim-targets"), mutations.run
        with patch.object(mutations, "run", self.without_pointer):
            self.interrupted(action)
        self.assertEqual(self.operations()[-1]["targets"][0]["status"], "attempting")
        self.later()
        again = self.next()
        self.assertEqual((again["action"] or {}).get("step"), "reclaim-targets", again)
        self.assertEqual([(row["status"], row["reason"]) for row in self.reclaim(again["action"])["rows"]], [
            ("retained", "removal_incomplete"), ("retained", "worktree_retained"), ("deleted", None)])
        self.assertEqual((self.next("ok")["action"] or {}).get("step"), "close-group")

    def test_the_proof_of_a_direct_worker_holds(self):
        self.path = self.version1(state=True)
        self.assertEqual(self.reclaimed_in_part(), [
            ("retained", "removal_incomplete"), ("retained", "worktree_retained"), ("deleted", None)])
        answer = self.next("ok")
        self.assertEqual(answer["state"], "action", answer)

    def test_a_folder_that_git_cannot_delete(self):
        """The real failure: Git ends the registration, and leaves a folder with its pointer."""
        if os.geteuid() == 0:
            self.skipTest("root can delete everything")
        for chosen, expected in ((flags("worktree"), [("retained", "not_selected")] * 2),
                                 (ALL, [("retained", "worktree_retained"), ("deleted", None)])):
            with self.subTest(chosen=chosen):
                self.setUp()
                self.assert_continues_after_a_failure(chosen, expected)

    def assert_continues_after_a_failure(self, chosen, expected):
        self.grouped()
        folder = self.path / "fixed"
        folder.mkdir()
        (folder / "file").write_text("text")
        self.git("add", "fixed", at=self.path)
        self.git("commit", "-qm", "Add a folder", at=self.path)
        self.git("merge", "-q", "--no-ff", "-m", "Merge", f"feat/{TASK}")
        self.git("push", "-q", self.bare, "main", f"feat/{TASK}")
        self.choose(chosen)
        action = self.until("reclaim-targets")
        folder.chmod(0o555)
        self.addCleanup(lambda: folder.exists() and folder.chmod(0o755))
        self.assertEqual([(row["status"], row["reason"]) for row in self.reclaim(action)["rows"]],
                         [("retained", "removal_incomplete"), *expected])
        self.assertTrue((self.path / ".git").exists())
        self.assertEqual((self.next("ok")["action"] or {}).get("step"), "close-group")
        self.assertIn(("worktree_foreign", WORKER), self.blockers())

    def test_another_repository_in_its_place_ends_the_confirmation(self):
        self.grouped()
        self.reclaimed_in_part()
        self.git("init", "-q", self.path)
        self.assertEqual(self.next("ok")["reason"], "confirmation_void")


class Transitions(TargetsRun):
    def test_a_failed_observation_keeps_the_targets_and_the_run_goes_on(self):
        self.grouped()
        action = self.until("reclaim-targets")
        self.processes.return_value = ["7 sh"]
        with patch.object(targets.RetirementEntry, "wait_seconds", 0):
            rows = self.reclaim(action)["rows"]
        self.assertEqual({row["reason"] for row in rows}, {"worktree_in_use"})
        self.assertEqual(self.refs(), (True, True, True))
        self.assertEqual(self.next("ok")["action"]["step"], "close-group")

    def test_a_lead_that_gives_no_answer_any_more_changes_nothing_in_next(self):
        """The rows of the executor decide about the Coordinators of now."""
        self.grouped()
        self.lead(self.repo)
        action = self.until("reclaim-targets")
        self.shim("t3", "exit 1")
        with patch.object(observe, "live_thread", side_effect=AssertionError("`next` must not ask the host")):
            self.later()
            answer = self.next()
        self.assertEqual((answer["action"] or {}).get("step"), "reclaim-targets", answer)
        self.shim("t3", f'exec cat "{self.threads}/$3.json"')
        self.lead_works_in(self.path / "sub")
        self.assertNotEqual(answer["action"]["id"], action["id"])
        self.assertEqual({row["reason"] for row in self.reclaim(answer["action"])["rows"]}, {"protected_checkout"})
        self.assertEqual(self.refs(), (True, True, True))

    def test_a_lead_that_gives_no_answer_to_the_executor(self):
        self.grouped()
        self.lead(self.repo)
        action = self.until("reclaim-targets")
        (self.threads / "another-lead.json").unlink()
        answer = self.reclaim(action)
        self.assertEqual([row["subject"] for row in answer.get("evidenceNeeded", ())], ["another-lead"], answer)
        answer = self.reclaim(action)
        self.assertEqual({row["reason"] for row in answer["rows"]}, {"evidence_unreadable"}, answer)
        self.assertEqual(self.refs(), (True, True, True))
        self.assertEqual(self.next("ok")["action"]["step"], "close-group")

    def assert_ends_the_confirmation(self, reason, change):
        self.grouped()
        action = self.until("reclaim-targets")
        change()
        left = self.refs()
        self.assertEqual({row["reason"] for row in self.reclaim(action)["rows"]}, {reason})
        self.assertEqual(self.refs(), left)
        self.assert_void(self.next("ok"), WORKER, reason)
        self.host.say("Go on")
        self.assertNotIn(None, self.reasons()[:1])

    def test_a_moved_branch_on_origin_ends_the_confirmation(self):
        self.assert_ends_the_confirmation("remote_tip_moved", lambda: self.git(
            "push", "-q", "-f", self.bare, f"main:feat/{TASK}"))

    def test_a_branch_that_is_on_origin_again_ends_the_confirmation(self):
        """The expected commit does not help: the user has confirmed that origin has no such branch."""
        self.grouped()
        self.git("push", "-q", self.bare, f":feat/{TASK}")
        action = self.until("reclaim-targets")
        self.git("push", "-q", self.bare, f"feat/{TASK}")
        rows = self.reclaim(action)["rows"]
        self.assertEqual([row["reason"] for row in rows], ["confirmed_facts_changed"] * 2 + ["already_absent"], rows)
        self.assertEqual(self.refs(), (True, True, True))
        self.assert_void(self.next("ok"), WORKER, "confirmed_facts_changed")

    def test_a_branch_that_origin_loses_changes_nothing(self):
        self.grouped()
        action = self.until("reclaim-targets")
        self.git("push", "-q", self.bare, f":feat/{TASK}")
        self.assertEqual([(row["status"], row["reason"]) for row in self.reclaim(action)["rows"]],
                         [("deleted", None), ("deleted", None), ("skipped", "already_absent")])
        self.assertEqual(self.next("ok")["action"]["step"], "close-group")

    def test_another_default_branch_ends_the_confirmation(self):
        def change():
            self.git("branch", "trunk", "main", at=self.bare)
            self.git("symbolic-ref", "HEAD", "refs/heads/trunk", at=self.bare)
        self.grouped()
        action = self.until("reclaim-targets")
        change()
        self.assertEqual({row["reason"] for row in self.reclaim(action)["rows"]}, {"confirmed_facts_changed"})
        self.assertIn("default branch", self.operations()[0]["targets"][0]["detail"])
        self.assert_void(self.next("ok"), WORKER, "confirmed_facts_changed")

    def test_a_removal_by_hand_ends_the_confirmation(self):
        self.assert_ends_the_confirmation("confirmed_facts_changed", lambda: self.git("worktree", "remove", self.path))

    def test_a_living_executor_is_waited_for(self):
        self.grouped()
        action = self.until("reclaim-targets")
        self.interrupted(action)
        with patch.object(journal, "liveness", return_value=journal.LIVE):
            answer = self.next()
        self.assertEqual((answer["state"], answer["reason"], answer["subject"]), ("wait", "cleanup_running", WORKER))

    def test_an_interrupted_operation_is_finished_by_the_repeated_step(self):
        self.grouped()
        action = self.until("reclaim-targets")
        self.interrupted(action)
        self.assertEqual(self.refs(), (False, True, True))
        self.later()
        again = self.next()
        self.assertEqual(again["action"]["step"], "reclaim-targets", again)
        self.assertNotEqual(again["action"]["id"], action["id"])
        answer = self.reclaim(again["action"])
        self.assertEqual([(row["status"], row["attribution"]) for row in answer["rows"]],
                         [("skipped", "unknown"), ("deleted", "executor"), ("deleted", "executor")])
        self.assertEqual(len(self.operations()), 1)
        self.assertEqual(self.next("ok")["action"]["step"], "close-group")

    def halted(self):
        """Both runs of the executor have ended between the removal and its record."""
        self.grouped()
        self.interrupted(self.until("reclaim-targets"))
        self.later()
        self.assertEqual(self.next()["action"]["step"], "reclaim-targets")
        self.later()
        self.assert_halt(self.next(), "result_unknown", WORKER)

    def test_a_new_confirmation_reclaims_the_branches(self):
        self.halted()
        with patch.object(journal, "liveness", return_value=journal.LIVE):
            self.assertEqual(self.reasons(), ["already_absent", "ownership_unproven", "ownership_unproven"])
        self.host.say("Go on")
        plan = self.preflight()
        self.assertEqual(self.reasons(plan=plan), ["already_absent", None, None], plan["blockers"])
        row = next(row for row in plan["dryRun"]["stays"] if row.get("target") == "worktree")
        self.assertEqual(row["attribution"], "unknown")
        self.assertIn("unknown", row["text"])
        self.assertEqual(self.refs(), (False, True, True))
        self.approve()
        _steps, answer = self.drive(until="deliver-summary")
        self.assertEqual([(row["status"], row["reason"], row["attribution"]) for row in answer["summary"]["targets"]], [
            ("skipped", "already_absent", "unknown"), ("deleted", None, "executor"), ("deleted", None, "executor")])
        self.assertEqual(self.refs(), (False, False, False))

    def test_a_removal_without_an_attempt_leaves_the_branches(self):
        self.grouped()
        self.until("reclaim-targets")
        self.git("worktree", "remove", self.path)
        self.later()
        self.assertEqual(self.next()["reason"], "confirmation_void")
        self.host.say("Go on")
        self.assertEqual(self.reasons(), ["already_absent", "ownership_unproven", "ownership_unproven"])


class CommandLine(TargetsRun):
    def test_the_real_commands_accept_the_choice(self):
        self.grouped()

        def run(*args, expected=0):
            done = subprocess.run([sys.executable, "-B", str(CLI), *map(str, args)], cwd=self.repo, env=self.caller,
                                  capture_output=True, text=True)
            self.assertEqual(done.returncode, expected, done.stderr)
            return json.loads(done.stdout) if expected == 0 else done.stderr
        chosen = ("--thread", LEAD, "--targets", self.option.path)
        scope = run("scope", *chosen)
        self.assertTrue([row for row in scope["requests"] if row["kind"] == "target_origin"])
        directory = self.evidence(scope=scope, collect=False)
        run("collect", *chosen, "--dir", directory)
        plan = run("preflight", *chosen, "--evidence", directory)
        self.assertEqual((plan["verdict"], len(plan["dryRun"]["targets"])), ("clean", 3), plan["blockers"])
        self.assertFalse((self.repo / ".git/t3-cleanup-targets-v1").exists())
        for op, *options in (("next", "--thread", LEAD, "--evidence", directory), ("status", "--thread", LEAD),
                             ("check-inputs", "--expect", "a" * 64)):
            self.assertIn("unrecognized arguments: --targets", run(op, *options, *chosen[2:], expected=2))

    def test_a_plan_without_the_option_has_no_trace_of_it(self):
        self.grouped()
        self.option = None
        plan = self.approve()
        self.assertNotIn("evidenceNeeded", plan)
        self.assertNotIn("targets", plan["dryRun"])
        self.assertFalse({"targets"} & (set(self.stored()["plan"]) | set(self.stored()["plan"]["facts"])))
        self.assertTrue(ledger.is_active(self.stored()))
        _steps, answer = self.drive(until="deliver-summary")
        self.assertNotIn("targets", answer["summary"])
        self.assertTrue(self.path.exists())

    def test_repeating_collect_on_same_folder_terminates_unreadable_preflight(self):
        """C16: repeating collect on one phase folder finishes both preflight and confirm with unreadable Coordinator."""
        self.grouped()
        self.git("branch", "next", "main")
        groups.bootstrap(self.repo, target_ref="refs/heads/next", lead_thread="silent-lead", project="p",
                         inherit_prefs=False)
        directory = self.evidence(collect=False)
        for _ in range(observe.TRIES):
            answer = execute.collect(self.repo, LEAD, directory, self.option)
            if not any(row["subject"] == "silent-lead" for row in answer["missing"]):
                break
        plan = self.preflight(evidence=directory)
        self.assertEqual(plan["verdict"], "clean", plan["blockers"])
        self.assertEqual(self.reasons(plan=plan), ["evidence_unreadable"] * 3)
        self.show(plan)
        self.host.say(plan["code"])
        confirm_dir = self.evidence(collect=False)
        for _ in range(observe.TRIES):
            answer = execute.collect(self.repo, LEAD, confirm_dir, self.option)
            if not any(row["subject"] == "silent-lead" for row in answer["missing"]):
                break
        confirmed = self.confirm(plan, evidence=confirm_dir)
        self.assertTrue(confirmed["confirmed"], confirmed)

    def test_retiring_coordinator_moving_into_worker_after_issue_is_retained(self):
        """C6: live check covers the retiring Coordinator too when it moves into a Worker checkout after issue."""
        self.grouped()
        action = self.until("reclaim-targets")
        self.host.thread(LEAD)["worktreePath"] = str(self.path)
        answer = self.reclaim(action)
        self.assertEqual(answer["status"], "finished")
        self.assertEqual([(row["status"], row["reason"]) for row in answer["rows"]],
                         [("retained", "protected_checkout")] * 3)
        self.assertEqual(self.refs(), (True, True, True))
