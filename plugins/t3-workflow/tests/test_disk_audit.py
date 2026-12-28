import json
import os
import time
from unittest.mock import patch

from build_output_support import BuildFixture, FLOW, allocated_file, row
from sidebar_support import git_snapshot


class Auditing(BuildFixture):
    def setUp(self):
        super().setUp()
        self.system = self.tmp / "system"
        self.system.mkdir()
        self.outside = self.tmp / "outside"
        self.outside.mkdir()

    def audit(self, *, json_output=True):
        options = ["--json"] if json_output else []
        output = self.success(self.process(FLOW, "disk-audit", "--system-root", self.system,
                                           *options, at=self.outside, timeout=17))
        if not json_output:
            return output
        result = json.loads(output)
        self.assertEqual(result.get("version"), 1, result)
        return result

    def audit_worktree(self, name, *, stage="completed", repo=None):
        repo = repo or self.repo
        path = self.home / ".t3/worktrees" / repo.name / name
        path.parent.mkdir(parents=True, exist_ok=True)
        self.git("worktree", "add", "-q", "-b", f"feat/{name}", path, "main", at=repo)
        if stage:
            self.workflow(path, stage=stage)
        return path

    def grouped(self):
        gid = self.unit()
        path = self.audit_worktree("grouped", stage="cleaned-up")
        with patch.object(self, "tree", return_value=path):
            self.member(gid, state=False)
        return path, self.start_job(gid, path)

    def categories(self, audit):
        return {value["path"]: value for value in audit["rows"]}

    def test_every_category_in_two_repositories(self):
        qa = self.audit_worktree("qa")
        other = self.new_repo("other")
        unknown = self.audit_worktree("unknown", stage="cleaned-up", repo=other)
        settled, job = self.grouped()
        self.submit_receipt(job)
        self.settle(job)
        self.settle(job, "--confirm-organized")
        active, retained = (self.tmp / name for name in ("active", "retained"))
        active.mkdir()
        retained.mkdir()
        self.add(qa, row(active))
        self.add(unknown, row(retained, "retained"))
        root = self.build_path(qa).parent
        orphan = root / "orphan"
        allocated_file(orphan / "data", 12_208)
        external = self.system / "Library/Developer/CoreSimulator/Images"
        allocated_file(external / "runtime" / "data", 12_208)
        report = self.audit()
        values = self.categories(report)
        for path, category in ((qa, "awaiting_qa"), (settled, "settled_worktree"),
                               (unknown, "unproven_settlement"), (active, "active_output"),
                               (retained, "retained_output"), (orphan, "orphan_output"), (external, "external")):
            with self.subTest(category=category):
                self.assertEqual(values.get(str(path), {}).get("category"), category)
        self.assertNotEqual(values[str(qa)]["repository"], values[str(unknown)]["repository"])
        self.assertEqual(values[str(external)]["entryCount"], 1)
        self.assertTrue(values[str(external)]["oldestModifiedAt"])
        self.assertEqual(values[str(external)]["oldestModifiedAt"], values[str(external)]["newestModifiedAt"])

    def test_category_of_each_state_and_intent(self):
        active = self.audit_worktree("running", stage="stage2-implementing")
        missing = self.audit_worktree("missing", stage=None)
        qa = self.audit_worktree("review")
        unproven = self.audit_worktree("legacy", stage="cleaned-up")
        path, job = self.grouped()
        initial = self.audit()
        values = self.categories(initial)
        for absent in (active, missing):
            self.assertNotIn(str(absent), values)
        self.assertEqual(values[str(qa)]["category"], "awaiting_qa")
        self.assertEqual(values[str(unproven)]["settlement"], "unknown")
        self.assertEqual(values[str(unproven)]["category"], "unproven_settlement")
        self.assertEqual(values[str(path)]["cleanup"], "unfinished")
        self.submit_receipt(job)
        self.assertEqual(self.settle(job).get("action"), "organize_once")
        pending = self.categories(self.audit())[str(path)]
        self.assertEqual((pending["category"], pending["cleanup"]), ("awaiting_qa", "unfinished"))
        self.settle(job, "--confirm-organized")
        self.assertEqual(self.categories(self.audit())[str(path)]["category"], "settled_worktree")
        self.workflow_file(path).unlink()
        self.assertEqual(self.categories(self.audit())[str(path)]["category"], "unproven_settlement")

    def test_replaced_state_is_never_settled(self):
        path, job = self.grouped()
        self.submit_receipt(job)
        self.settle(job)
        result = self.settle(job, "--confirm-organized")
        self.assertIn("stateId", result.get("buildOutputCheck", {}), result)
        self.assertEqual(result["buildOutputCheck"]["stateId"], self.state(path)["buildRootId"])
        self.assertEqual(self.categories(self.audit())[str(path)]["category"], "settled_worktree")
        before = self.state(path)
        init = {"stage": "cleaned-up", "taskMeta": before["taskMeta"]}
        self.workflow_state("init", "--force", "--file", self.file(init), at=path)
        self.edit_state(path, createdAt=before["createdAt"])
        self.assertEqual(self.categories(self.audit())[str(path)]["category"], "unproven_settlement")
        branch = self.git("branch", "--show-current", at=path)
        self.git("worktree", "remove", path)
        self.git("worktree", "add", "-q", path, branch)
        self.workflow(path, stage="cleaned-up")
        self.edit_state(path, createdAt=before["createdAt"])
        self.assertEqual(self.categories(self.audit())[str(path)]["category"], "unproven_settlement")
        legacy = self.state(path)
        legacy.pop("buildRootId")
        self.workflow_file(path).write_text(json.dumps(legacy))
        self.assertEqual(self.categories(self.audit())[str(path)]["settlement"], "unknown")

    def test_nothing_is_changed(self):
        path, _ = self.grouped()
        target = path / "cache"
        target.mkdir()
        (target / "data").write_bytes(b"disk bytes")
        self.add(path, row(target, "retained"))
        external = self.home / ".codex"
        allocated_file(external / "logs", 12_208)
        lock = self.workflow_file(path).with_name("t3-workflow-state.lock")
        group_locks = list((self.repo / ".git/t3-project-groups-v1").rglob("*.lock"))
        with self.hold_locks([lock, *group_locks]), self.traced_git() as calls:
            before = git_snapshot(self.tmp)
            result = self.audit()
            self.assertEqual(git_snapshot(self.tmp), before)
            self.assertTrue(result["complete"])
        self.assertEqual(calls, [])

    def test_sizes_count_each_byte_once(self):
        path = self.audit_worktree("sizes")
        outer = path / "outer"
        nested = outer / "nested"
        inner_file = nested / "data"
        allocated_file(inner_file, 3)
        os.link(inner_file, outer / "same-data")
        external = self.tmp / "unregistered"
        allocated_file(external, 38)
        (outer / "outside-link").symlink_to(external)
        self.add(path, row(outer))
        self.add(path, row(nested, "retained"))
        report = self.audit()
        values = self.categories(report)
        self.assertTrue(report["complete"])
        self.assertEqual(values[str(nested)]["allocatedBytes"],
                         sum(p.lstat().st_blocks * 512 for p in (nested, inner_file)))
        seen = set()
        allocated = 0
        for item in [path, *path.rglob("*")]:
            stat = item.lstat()
            key = (stat.st_dev, stat.st_ino)
            if key not in seen:
                allocated += stat.st_blocks * 512
                seen.add(key)
        self.assertEqual(report["totals"]["allocatedBytes"], allocated)
        self.assertEqual(report["totals"]["externalBytes"], 0)

    def test_time_limit_gives_a_partial_result(self):
        path = self.audit_worktree("blocked")
        blocked = path / "blocked"
        blocked.mkdir()
        self.add(path, row(blocked, "retained"))
        self.audit_worktree("finished")
        probe = self.tmp / "blocked-scan"
        with self.instrument(f"""
import os
import time
from unittest.mock import patch
original = os.scandir
def scandir(path='.'):
    if not isinstance(path, int) and os.fsdecode(path) == {str(blocked)!r}:
        open({str(probe)!r}, 'w').close()
        time.sleep(60)
    return original(path)
os.scandir = scandir
"""):
            start = time.monotonic()
            report = self.audit()
        self.assertTrue(probe.exists())
        self.assertLess(time.monotonic() - start, 15)
        self.assertEqual(report["limits"], {"totalSeconds": 10, "perRootSeconds": 2, "maxEntries": 250_000})
        self.assertFalse(report["complete"])
        self.assertTrue(report["totals"]["partial"])
        self.assertTrue(report["notes"] or any(not r["complete"] for r in report["rows"]))

    def test_damaged_records_only_give_notes(self):
        damaged = self.audit_worktree("damaged")
        healthy = self.audit_worktree("healthy")
        self.workflow_file(damaged).write_text("{")
        report = self.audit()
        self.assertIn(str(healthy), self.categories(report))
        self.assertNotIn(str(damaged), self.categories(report))
        self.assertTrue(report["notes"])

    def test_text_output_names_the_same_rows(self):
        self.audit_worktree("text-qa")
        self.audit_worktree("text-unknown", stage="cleaned-up")
        values = self.categories(self.audit())
        self.assertEqual(len(values), 2)
        output = self.audit(json_output=False)
        for path in values:
            self.assertIn(path, output)
