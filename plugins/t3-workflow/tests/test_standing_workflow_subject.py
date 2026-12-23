import json

from fixtures.standing.support import SCRIPTS, Sandbox, dossier, fields, rule, tree


class WorkflowSubject(Sandbox):
    def workflow(self, verb, payload=None, *options):
        args = ("--json", json.dumps(payload)) if payload is not None else ()
        if verb == "init":
            fixture = self.tmp / "workflow-input.json"
            fixture.write_text(json.dumps(payload))
            args = ("--file", str(fixture))
        return self.good(self.run_command("bash", str(SCRIPTS / "t3-workflow-state.sh"),
                                          verb, *args, *options, cwd=self.task))

    def exercise(self, transition, category, gate=None):
        self.task = self.tmp / "task"
        moved = self.tmp / "moved task"
        self.good(self.run_command("git", "worktree", "add", "-qb", "implementation", self.task))
        self.plan = self.task / "plan.md"
        self.plan.write_text("Original plan\n")
        base = self.git("rev-parse", "HEAD").strip()
        self.git("add", self.plan.name)
        self.git("commit", "-qm", "plan")
        head = self.git("rev-parse", "HEAD").strip()
        self.workflow("init", {"stage": "stage1-planning", "taskMeta": {
            "taskTitle": "Workflow subject fixture", "targetBranch": "main", "baseRef": "main",
            "expectedBaseSha": base, "hasTrellis": False, "planDocRef": self.plan.name,
            "workflowTier": "single-track", "tddExemptReason": "Fixture",
            "planCommitSha": head, "implementationAuthorized": gate is not None,
            "modelConfig": {"HOST": {"providerInstanceId": "codex", "model": "fixture"}},
        }})
        if gate == "stage3":
            self.workflow("patch", {"stage": "stage2-implementing"})
            self.workflow("record-calibration", {
                "status": "passed", "implementedSha": head, "verifiedTests": ["fixture"],
                "alignmentSummary": "Fixture implementation matches the plan.",
            })
        if gate:
            self.assertEqual(fields(self.workflow("check-stage-ready", None, "--for", gate))["READY"], "1")
        self.install_rules({category: rule()})
        subject = self.read_json(self.cli("advance-subject", "--transition", transition,
                                          "--worktree", str(self.task)))
        self.assertEqual((subject["kind"], subject["transition"], subject["worktree"],
                          subject["targetRef"], subject["headSha"]),
                         ("workflow.advance", transition, str(self.task), "refs/heads/main", head))
        self.assertRegex(subject["subjectDigest"], r"^[0-9a-f]{64}$")
        body = dossier(category, subject)
        self.git("branch", "alternate", "main")

        def change_plan():
            self.plan.write_text("Different plan\n")

        def restore_plan():
            self.git("checkout", "--", self.plan.name)

        def change_head():
            self.git("commit", "--allow-empty", "-qm", "new head")

        def restore_head():
            self.git("reset", "--hard", head)

        def change_target(target):
            self.workflow("patch", {"taskMeta": {"targetBranch": target}})

        def move_task(source, destination):
            self.good(self.run_command("git", "worktree", "move", source, destination))

        def readiness(stage):
            self.workflow("patch", {"stage": stage})

        dirty = self.task / "readiness-blocker"
        if gate:
            lose_readiness = lambda: dirty.touch()
            restore_readiness = dirty.unlink
        else:
            lose_readiness = lambda: readiness("stage2-implementing")
            restore_readiness = lambda: readiness("stage1-planning")

        for name, mutate, restore in (
            ("plan", change_plan, restore_plan),
            ("HEAD", change_head, restore_head),
            ("worktree", lambda: move_task(self.task, moved), lambda: move_task(moved, self.task)),
            ("target", lambda: change_target("alternate"), lambda: change_target("main")),
            ("readiness", lose_readiness, restore_readiness),
        ):
            with self.subTest(change=name):
                def refused(operation):
                    before = tree(self.base)
                    self.assertEqual(operation().returncode, 1)
                    self.assertEqual(tree(self.base), before)

                def mutate_and_check(operation):
                    mutate()
                    try:
                        refused(operation)
                    finally:
                        restore()

                mutate_and_check(lambda: self.authorize(body, key=name))
                auth = fields(self.good(self.authorize(body, key=name)))
                check = lambda: self.cli("advance-check", "--audit-id", auth["STANDING_AUDIT_ID"])
                for phase in ("coordinator-handoff", "worker-first-change"):
                    with self.subTest(phase=phase):
                        mutate_and_check(check)
                        self.assertIs(self.read_json(check())["ok"], True)

    def git(self, *args):
        return self.good(self.run_command("git", *args, cwd=self.task)).stdout.decode()

    def test_SR_I_2_D2_plan_approval(self):
        self.exercise("plan-approval", "planning-only-approval")

    def test_SR_I_2_D2_stage_1_to_2(self):
        self.exercise("stage-1-to-2", "stage-advance-1-to-2", "stage2")

    def test_SR_I_2_D2_stage_2_to_3(self):
        self.exercise("stage-2-to-3", "stage-advance-2-to-3", "stage3")
