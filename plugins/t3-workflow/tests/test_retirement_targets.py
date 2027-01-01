"""Target-aware retirement through the real confirmation and command surfaces."""

import json
import os
import shlex

from cleanup_targets_support import BRANCH, LEAD, PROFILES, SCRIPTS, TARGETS, TASK, WORKER, TargetFixture, fixture


class RetirementTargetsFixture(TargetFixture):
    def setup_retirement(self, *selection, hosted=False, standalone=False):
        if standalone:
            self.gid = None
            self.path = self.version1(state=True)
        else:
            self.gid = self.unit()
            self.path = self.member(self.gid, state=True)
        self.publish()
        self.invoker = LEAD
        if hosted:
            self.configure_hosted()
        self.choice = self.file(self.saved_choice(*selection, workflow=PROFILES[1]))
        return self.path

    def target_scope(self):
        answer = self.retire("scope", "--thread", LEAD, "--targets", self.choice)
        self.assertNotEqual(answer.get("status"), "refused", answer)
        return answer

    def collect_targets(self, *, directory=None, drop=(), fill=True):
        directory = directory or self.new_evidence()
        for _ in range(7):
            answer = self.retire("collect", "--thread", LEAD, "--targets", self.choice, "--dir", directory)
            self.assertIn("collection", answer, answer)
            if not fill:
                break
            written = [self.write_raw(directory, request) for request in answer["missing"]
                       if request["kind"] not in drop]
            if not any(written):
                break
        else:
            self.fail(f"Retirement evidence did not converge: {answer}")
        return directory, answer

    def target_preflight(self, *, evidence=None, verdict="clean"):
        evidence = evidence or self.collect_targets()[0]
        plan = self.retire("preflight", "--thread", LEAD, "--evidence", evidence, "--targets", self.choice)
        self.assertIn(plan.get("verdict"), (verdict,) if verdict else ("clean", "blocked"), plan)
        self.assertIn("evidenceNeeded", plan, plan)
        return plan

    def target_confirm(self, plan):
        return self.retire("confirm", "--thread", LEAD, "--plan", plan["digest"], "--targets", self.choice,
                           "--evidence", self.collect_targets()[0])

    def approve_targets(self):
        plan = self.target_preflight()
        self.show(plan)
        self.host.say(plan["code"])
        result = self.target_confirm(plan)
        self.assertTrue(result.get("confirmed"), result)
        return {**plan, **result}

    def until_target(self, step="reclaim-targets"):
        steps, answer = self.drive(until=step)
        self.assertEqual((answer.get("state"), (answer.get("action") or {}).get("step")),
                         ("action", step), (steps, answer))
        return steps, self.with_summary(answer)

    @staticmethod
    def with_summary(answer):
        """The action, with the facts of the final summary that `next` returns beside it."""
        return {**answer["action"], **({"summary": answer["summary"]} if answer["summary"] else {})}

    def state(self):
        return self.retire("status", "--thread", LEAD)

    def display_rows(self, plan, worker=WORKER):
        dry = plan["dryRun"]
        rows = [row for row in dry["targets"] if row["worker"] == worker]
        rows.extend(row for row in dry["stays"] if row["kind"] == "cleanup_target" and row["worker"] == worker)
        self.assertCountEqual([row["target"] for row in rows], TARGETS)
        for row in rows:
            self.assertIn(row["text"], plan["mustInclude"])
            self.assertIn(row.get("disposition", "keep"), row["text"])
            if row["reason"]:
                self.assertIn(row["reason"], row["text"])
        return {row["target"]: row for row in rows}

    def action_argv(self, action, directory):
        self.assertEqual(action["kind"], "command", action)
        self.assertEqual(action.get("files"), {}, action)
        self.assertEqual(action["argv"], ["python3", "-B", str(SCRIPTS / "t3-cleanup-targets.py"),
                                         "run", "--retirement", LEAD, "--action", action["id"],
                                         "--evidence", "{evidence}"])
        return [str(directory) if arg == "{evidence}" else arg for arg in action["argv"]]

    def action_evidence(self, action, **kwargs):
        return self.observe("--retirement", LEAD, "--action", action["id"], **kwargs)[0]

    def run_reclaim(self, action, *, status="finished", directory=None):
        directory = directory or self.action_evidence(action)
        result = json.loads(self.run_process(self.action_argv(action, directory), self.repo, timeout=55))
        self.assertEqual(result.get("status"), status, result)
        return result

    def perform(self, action):
        if action["step"] == "reclaim-targets":
            self.run_reclaim(action)
            return "ok"
        return super().perform(action)

    def summary_rows(self, action):
        self.assertEqual(action["step"], "deliver-summary", action)
        rows = action["summary"]["targets"]
        self.assertCountEqual([(row["worker"], row["target"]) for row in rows], [(WORKER, t) for t in TARGETS])
        for row in rows:
            self.assertIn(row["text"], action["mustInclude"])
            self.assertIn(row["status"], row["text"])
            if row["reason"]:
                self.assertIn(row["reason"], row["text"])
        return {row["target"]: row for row in rows}


class RetirementTargets(RetirementTargetsFixture):
    def test_confirm_before_archive_freezes_reclaim_step_and_requires_code(self):
        """D2: it is frozen while unarchived and issued only after the verified archive."""
        path = self.setup_retirement(*TARGETS)
        before = self.git_state(path)
        plan = self.target_preflight()
        rows = self.display_rows(plan)
        self.assertTrue(all(row.get("disposition") == "delete" for row in rows.values()))
        self.assertTrue(any(row["subject"] == str(self.repo) for row in plan["dryRun"]["stays"]))
        steps = [row["step"] for row in plan["dryRun"]["actions"]]
        self.assertEqual(steps[steps.index("archive-worker") + 1], "reclaim-targets")
        self.assertFalse(self.host.thread(WORKER)["archived"])
        self.show(plan)
        refused = self.target_confirm(plan)
        self.assertFalse(refused["confirmed"], refused)
        self.assertIn("confirmation_missing", refused["reasons"])
        self.assert_targets(path, before)
        self.host.say(plan["code"])
        confirmed = self.target_confirm(plan)
        self.assertTrue(confirmed["confirmed"], confirmed)
        earlier, archive = self.until_target("archive-worker")
        self.assertNotIn(("reclaim-targets", WORKER), earlier)
        self.assertFalse(self.host.thread(WORKER)["archived"])
        self.assert_targets(path, before)
        self.assertEqual(self.perform(archive), "ok")
        issued = self.next("ok")
        self.assertEqual(issued["state"], "action", issued)
        self.assertEqual(issued["action"]["step"], "reclaim-targets")
        self.assertEqual(self.state()["confirmationId"], confirmed["confirmationId"])
        self.assert_targets(path, before)
        result = self.run_reclaim(issued["action"])
        self.assertEqual([row["status"] for row in result["rows"]], ["deleted"] * 3)
        self.assert_targets(path, before, TARGETS)
        advanced = self.next("ok")
        self.assertNotEqual(advanced["state"], "halt", advanced)
        fresh = self.target_preflight()
        self.assertEqual(self.display_rows(fresh)["worktree"]["reason"], "already_absent")

    def test_empty_and_mixed_choices_have_one_dry_run_and_summary_row(self):
        """D11: outcome and reason are disclosed in every target summary row."""
        for selection in ((), ("worktree", "remoteBranch")):
            with self.subTest(selection=selection), fixture(RetirementTargetsFixture) as case:
                path = case.setup_retirement(*selection)
                before = case.git_state(path)
                plan = case.approve_targets()
                dry = case.display_rows(plan)
                self.assertEqual([t for t in TARGETS if dry[t].get("disposition") == "delete"], list(selection))
                _, summary = case.until_target("deliver-summary")
                rows = case.summary_rows(summary)
                for target in TARGETS:
                    expected = ("deleted", None) if target in selection else ("retained", "not_selected")
                    self.assertEqual((rows[target]["status"], rows[target]["reason"]), expected)
                case.assert_targets(path, before, selection)
                # Each component is required within the canonical line, even when all other lines are shown.
                rendered = rows["localBranch"]["text"]
                for omitted in ("retained", "not_selected"):
                    mutated = [line.replace(omitted, "", 1) if line == rendered else line
                               for line in summary["mustInclude"]]
                    case.host.reply(LEAD, "\n".join(mutated))
                    case.host.say(summary["code"])
                    refused = case.next()
                    self.assertNotEqual((refused.get("action") or {}).get("step"), "archive-self", refused)
                    self.assertNotEqual(refused["state"], "done", refused)
                    case.host.message(LEAD, "Show the summary again")
                    _, summary = case.until_target("deliver-summary")
                    rendered = case.summary_rows(summary)["localBranch"]["text"]
                case.perform(summary)
                self.assertEqual(case.next()["action"]["step"], "archive-self")

    def test_ignored_copies_must_be_disclosed_as_absolute_paths(self):
        """D12: the Dry-Run confirmation rejects a missing copy disclosure."""
        path = self.setup_retirement("worktree", "localBranch")
        (self.repo / ".git/info/exclude").write_text("copy-one\ncopy-two\n")
        for folder in (self.repo, path):
            for name in ("copy-one", "copy-two"):
                (folder / name).write_bytes(b"identical")
        before = self.git_state(path)
        plan = self.target_preflight()
        row = self.display_rows(plan)["worktree"]
        self.assertEqual(row["inventory"]["copies"], ["copy-one", "copy-two"])
        omitted = [line for line in plan["mustInclude"] if str(path / "copy-one") in line]
        self.assertEqual(len(omitted), 1)
        self.assertTrue(any(str(path / "copy-two") in line for line in plan["mustInclude"]))
        self.host.reply(LEAD, "\n".join(line for line in plan["mustInclude"] if line not in omitted))
        self.host.say(plan["code"])
        refused = self.target_confirm(plan)
        self.assertFalse(refused["confirmed"], refused)
        self.assertIn("plan_not_shown", refused["reasons"])
        self.assert_targets(path, before)
        self.show(plan)
        self.host.say(plan["code"])
        self.assertTrue(self.target_confirm(plan)["confirmed"])

    def test_no_gh_scope_collect_preflight_confirm_and_same_action_after_expiry(self):
        """D1: recorded PR evidence cannot replace a complete branch search or a fresh execution read."""
        path = self.setup_retirement(*TARGETS, hosted=True, standalone=True)
        before = self.git_state(path)
        merged = self.host.pr(1, BRANCH, before[2])
        self.flow_record(LEAD, task=TASK, worker=WORKER, completedPublication={"prUrl": merged["url"]})
        self.host.pr(2, BRANCH, before[2], state="OPEN", base="other-base")["headRepository"] = "fork/repo"
        scope = self.target_scope()
        # The page chain is only needed after `gh` gave no usable answer, which `collect` finds out.
        directory, collected = self.collect_targets(fill=False)
        for kinds, answer in ((("target_origin", "target_pr_head", "target_pr_base"), scope["requests"]),
                              (("target_pr_pages",), collected["missing"])):
            for kind in kinds:
                requests = [row for row in answer if row["kind"] == kind]
                self.assertTrue(requests, (kind, answer))
                self.assertEqual(requests[0]["for"], ["preflight", "confirm"])
        blocked = self.target_preflight(evidence=directory, verdict="blocked")
        self.assertIn("target_pr_pages", [row["kind"] for row in blocked["evidenceNeeded"]])
        refused = self.retire("confirm", "--thread", LEAD, "--plan", "0" * 64, "--targets", self.choice,
                              "--evidence", directory)
        self.assertFalse(refused["confirmed"], refused)
        self.assertIn("evidence_missing", refused["reasons"])
        directory, _ = self.collect_targets(directory=directory)
        plan = self.target_preflight(evidence=directory)
        self.show(plan)
        self.host.say(plan["code"])
        self.assertTrue(self.target_confirm(plan)["confirmed"])
        _, action = self.until_target()
        evidence = self.action_evidence(action)
        with self.clock_shift(16):
            waiting = self.run_reclaim(action, status="evidence_needed", directory=evidence)
        self.assertTrue(waiting["evidenceNeeded"])
        self.assert_targets(path, before)
        self.assertEqual(self.state()["outstanding"]["step"], "reclaim-targets")
        result = self.run_reclaim(action)
        self.assertEqual(result["operationId"], waiting["operationId"])
        self.assert_targets(path, before, TARGETS)
        self.assertNotEqual((self.next("ok").get("action") or {}).get("step"), "reclaim-targets")

    def test_lsof_missing_timed_out_or_incomplete_retains_and_advances(self):
        """D2: unavailable process evidence continues the valid retirement without reclamation."""
        for mode in ("missing", "timeout", "incomplete"):
            with self.subTest(mode=mode), fixture(RetirementTargetsFixture) as case:
                path = case.setup_retirement(*TARGETS)
                before = case.git_state(path)
                confirmed = case.approve_targets()
                _, action = case.until_target()
                evidence = case.action_evidence(action)
                if mode == "missing":
                    case.shim("lsof", "exit 127")
                elif mode == "timeout":
                    fifo = case.tmp / "lsof-fifo"
                    os.mkfifo(fifo)
                    case.shim("lsof", f"exec /bin/cat {shlex.quote(str(fifo))}")
                else:
                    case.shim("lsof", "printf 'p1\nfcwd\nn/\n'")
                result = case.run_reclaim(action, directory=evidence)
                for name in TARGETS:
                    case.assert_reason(result, name, "evidence_unreadable")
                case.assert_targets(path, before)
                advanced = case.next("ok")
                self.assertNotEqual(advanced["state"], "halt", advanced)
                self.assertEqual(case.state()["confirmationId"], confirmed["confirmationId"])

    def test_legacy_confirmed_ledger_keeps_old_plan_and_commands(self):
        gid = self.unit()
        path = self.member(gid)
        plan = self.approve()
        self.assertNotIn("targets", plan["dryRun"])
        self.assertNotIn("reclaim-targets", [r["step"] for r in plan["dryRun"]["actions"]])
        self.assertIn({"kind": "worktree", "subject": str(path), "reason": "a Worker keeps its own worktree"},
                      plan["dryRun"]["stays"])
        self.assertEqual(self.state()["confirmationId"], plan["confirmationId"])
        _, action = self.until_target("archive-worker")
        self.assertEqual(self.perform(action), "ok")
        self.assertNotEqual((self.next("ok").get("action") or {}).get("step"), "reclaim-targets")


class RetirementTargetsConfirmation(RetirementTargetsFixture):
    def test_modified_choice_requires_a_new_dry_run(self):
        path = self.setup_retirement(*TARGETS)
        before = self.git_state(path)
        plan = self.target_preflight()
        self.show(plan)
        self.host.say(plan["code"])
        self.choice = self.file(self.saved_choice("remoteBranch", workflow=PROFILES[1]))
        modified = self.target_confirm(plan)
        self.assertFalse(modified["confirmed"], modified)
        self.assertIn("plan_changed", modified["reasons"])
        self.assert_targets(path, before)
