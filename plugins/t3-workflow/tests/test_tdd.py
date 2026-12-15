"""Real patch boundaries and red-only replay on a private test repository."""

from test_flow import FlowFixture
from communication.state import git
from policy import tdd


class TDDAudit(FlowFixture):
    def setUp(self):
        super().setUp()
        self.meta.update(workflowTier="tdd", testCommand="runner A", expectedTestIds=["A"])
        self.first()
        self.workflow("patch", stage="stage2-implementing", mergeState=dict(contractSha=self.sha))
        self.paths = dict(implementation=["main file"], unit=["test_unit"], integration=["test_integration"])

    def commit(self, filename):
        (self.worker / filename).write_text("content")
        git(self.worker, "add", "--", filename)
        git(self.worker, "commit", "-qm", "candidate")
        return git(self.worker, "rev-parse", "HEAD")

    def test_disjoint_blue_unit_and_red_business_changes(self):
        head = self.commit("test_unit")
        def audit(role, ok=True):
            return self.cli("audit-patch", "--candidate", head, "--role", role, "--paths",
                            self.file("paths", self.paths), where=self.worker, ok=ok)
        self.assertEqual(audit("blue")["files"], ["test_unit"])
        audit("red", ok=False)
        self.paths["integration"].append("test_unit")
        audit("blue", ok=False)
        self.paths["integration"].pop()
        head = self.commit("test_integration")
        for role in ("red", "blue"):
            audit(role, ok=False)
        head = self.commit(" main file")
        with self.assertRaisesRegex(ValueError, "frozen role"):
            tdd.audit_patch(self.worker, "blue", git(self.worker, "rev-parse", "HEAD^"), head, self.paths)

    def test_red_only_equivalence_includes_uncommitted_changes_and_actual_outcomes(self):
        red = self.commit("test_integration")
        git(self.worker, "commit", "-q", "--allow-empty", "-m", "equivalent host merge")
        merged = git(self.worker, "rev-parse", "HEAD")
        self.workflow("patch", mergeState=dict(postRedHead=merged))
        proof = dict(head=red, environment="platform/version", command="runner A",
                     outcomes={"A": "assertion-failed"})
        def reuse(candidate=red, **overrides):
            return self.cli("reuse-red", "--candidate", candidate, "--evidence",
                            self.file("proof", dict(proof, **overrides)), "--environment", "platform/version",
                            where=self.worker)["reuse"]
        self.assertTrue(reuse())
        tree = git(self.worker, "rev-parse", "HEAD^{tree}")
        self.assertFalse(reuse(candidate=tree, head=tree))
        self.workflow("patch", mergeState=dict(contractSha=merged))
        self.assertFalse(reuse())
        self.workflow("patch", mergeState=dict(contractSha=self.sha))
        for changes in (dict(command="other"), dict(environment="stale"), dict(head=merged),
                        dict(outcomes={}), dict(outcomes={"A": "skipped"})):
            self.assertFalse(reuse(**changes))
        (self.worker / "test_integration").write_text("candidate adoption")
        self.assertFalse(reuse())
        changed = self.commit("main file")
        self.workflow("patch", mergeState=dict(postRedHead=changed))
        self.assertFalse(reuse())
