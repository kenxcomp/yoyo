import json
from pathlib import Path
import shlex

from visual_gate_support import VisualFixture, fields


class Rollback(VisualFixture):
    def inventory(self):
        result = self.visual("status", "--repo", at=self.repo)
        return {Path(row["path"]): row for row in result["worktrees"]}

    def archive(self, worktree, row):
        self.assertFalse(row["diagnostic"])
        command = shlex.split(row["command"])
        offset = command.index("reset")
        self.assertEqual(command[offset + 1], "--confirm")
        state = Path(row["stateFile"])
        original = json.loads(state.read_text())
        result = self.success(self.wf(*command[offset:], at=worktree))
        archived = Path(fields(result)["ARCHIVED"])
        self.assertTrue(archived.is_file())
        self.assertFalse(state.exists())
        self.assertEqual(json.loads(archived.read_text())["visualGate"], original["visualGate"])
        if not self.git("branch", "--show-current", at=worktree):
            self.git("switch", "-qc", "feat/after-detach", at=worktree)
        self.success(self.wf("init", root=self.legacy(), at=worktree,
                             body=dict(taskMeta=original["taskMeta"])))
        self.assertTrue(archived.is_file())

    def test_retained_worktrees_are_archived_in_one_pass(self):
        paths = {}
        for name in ("completed", "cleaned", "detached", "reused"):
            with self.subTest(worktree=name):
                path = self.linked(name)
                self.standalone(at=path)
                self.visual("contract", "--file", self.contract_file(), "--design", self.design(), at=path)
                stage = "cleaned-up" if name == "cleaned" else "completed"
                self.success(self.wf("patch", body={"stage": stage}, at=path))
                if name == "detached":
                    self.git("checkout", "--detach", at=path)
                elif name == "reused":
                    self.git("switch", "-qc", "feat/next", at=path)
                    self.git("branch", "-D", "feat/reused", at=path)
                paths[path] = name
        rows = self.inventory()
        self.assertEqual(set(rows), set(paths))
        for path, name in paths.items():
            with self.subTest(worktree=name):
                self.assertEqual("--force" in shlex.split(rows[path]["command"]), name in ("detached", "reused"))
                self.archive(path, rows[path])
        self.assertEqual(self.inventory(), {})

    def test_moved_worktree_is_diagnosed_then_archived(self):
        self.standalone()
        self.install_contract()
        self.success(self.wf("patch", body={"stage": "completed"}))
        relocated = self.home / "relocated"
        self.git("worktree", "move", self.worker, relocated, at=self.repo)
        row = self.inventory()[relocated]
        self.assertEqual(row["diagnostic"], "worktree_moved")
        self.assertIsNone(row["command"])
        self.assertEqual(Path(row["storedRoot"]), self.worker)
        self.git("worktree", "move", relocated, self.worker, at=self.repo)
        self.archive(self.worker, self.inventory()[self.worker])
        self.assertEqual(self.inventory(), {})
