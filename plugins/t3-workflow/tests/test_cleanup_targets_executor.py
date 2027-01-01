from itertools import combinations
import json

from cleanup_targets_support import BRANCH, REF, SCRIPTS, TARGETS, TASK, WORKER, TargetFixture, fixture


class CleanupTargetsExecutor(TargetFixture):
    def test_each_selection_and_idempotent_replay(self):
        for size in range(4):
            for selection in combinations(TARGETS, size):
                with self.subTest(selection=selection), fixture() as case:
                    path = case.standalone()
                    other = case.tree("unrelated")
                    case.publish("unrelated")
                    before, unrelated = case.git_state(path), case.git_state(other, "refs/heads/feat/unrelated")
                    operation = case.prepare(path, *selection)["operationId"]
                    case.finish_standalone(path)
                    case.install_git_hook("")
                    result = case.execute(operation)
                    deleted = set(selection)
                    if "worktree" not in deleted:
                        deleted.discard("localBranch")
                    case.assert_rows(result, {
                        name: ("deleted", None) if name in deleted else
                        ("retained", "worktree_retained" if name in selection else "not_selected")
                        for name in TARGETS
                    })
                    self.assertEqual(case.mutations(), [name for name in TARGETS if name in deleted])
                    case.assert_targets(path, before, deleted)
                    self.assertEqual(case.git_state(other, "refs/heads/feat/unrelated"), unrelated)
                    self.assertEqual(case.execute(operation)["rows"], result["rows"])
                    self.assertEqual(case.mutations(), [name for name in TARGETS if name in deleted])

    def test_remote_only_shared_vetoes(self):
        """D5: a remote-only request is bound by shared vetoes."""
        for reason in ("tracked_changes", "untracked_changes", "index_visibility_unknown",
                       "cleanup_unfinished", "resource_open", "local_tip_moved", "remote_tip_moved",
                       "remote_unreachable", "remote_destination_ambiguous", "default_branch_unproven",
                       "protected_branch", "merge_unproven"):
            with self.subTest(reason=reason), fixture() as case:
                path = case.standalone(merged=reason != "merge_unproven")
                operation = case.prepare(path, "remoteBranch")["operationId"]
                if reason != "cleanup_unfinished":
                    case.finish_standalone(path)
                if reason == "tracked_changes":
                    (path / "task.txt").write_text("tracked edit\n")
                elif reason == "untracked_changes":
                    (path / "untracked.txt").write_text("untracked file\n")
                elif reason == "index_visibility_unknown":
                    case.git("update-index", "--assume-unchanged", "task.txt", at=path)
                    (path / "task.txt").write_text("hidden edit\n")
                elif reason == "resource_open":
                    case.child(path, disposition="active")
                elif reason == "local_tip_moved":
                    case.commit(path, "after-prepare.txt")
                elif reason == "remote_tip_moved":
                    case.git("update-ref", REF, "refs/heads/main", at=case.bare)
                elif reason == "remote_unreachable":
                    case.git("config", "remote.origin.url", str(case.tmp / "absent-origin"))
                elif reason == "remote_destination_ambiguous":
                    case.git("config", "--add", "remote.origin.pushurl", str(case.bare))
                    case.git("config", "--add", "remote.origin.pushurl", str(case.tmp / "second-origin"))
                elif reason == "default_branch_unproven":
                    case.git("update-ref", "--no-deref", "HEAD", "refs/heads/main", at=case.bare)
                elif reason == "protected_branch":
                    case.git("symbolic-ref", "HEAD", REF, at=case.bare)
                before = case.git_state(path)
                result = case.execute(operation)
                case.assert_reason(result, "remoteBranch", reason)
                case.assert_targets(path, before)

    def test_clean_bisect_vetoes_attached_detached_and_remote_only(self):
        """D15: an active bisect is a shared veto even when status is clean."""
        for detached, selection in ((False, TARGETS), (True, ("worktree",)), (False, ("remoteBranch",))):
            with self.subTest(detached=detached, selection=selection), fixture() as case:
                path = case.standalone()
                case.commit(path, "bisect-point.txt")
                case.merge("task")
                case.publish()
                if detached:
                    case.git("switch", "--detach", at=path)
                    case.host.thread(WORKER)["branch"] = None
                operation = case.prepare(path, *selection)["operationId"]
                if detached:
                    # The workflow state can only be written on the task branch.
                    case.git("switch", BRANCH, at=path)
                case.finish_standalone(path)
                if detached:
                    case.git("switch", "--detach", at=path)
                private = case.workflow_file(path).parent
                case.git("bisect", "start", "--no-checkout", at=path)
                case.git("bisect", "bad", "HEAD", at=path)
                case.git("bisect", "good", "HEAD~2", at=path)
                self.assertEqual(case.git("status", "--porcelain", at=path), "")
                log = private / "BISECT_LOG"
                saved = log.read_bytes()
                before = case.git_state(path)
                answer = case.execute(operation)
                for target in selection:
                    case.assert_reason(answer, target, "git_operation_active")
                case.assert_targets(path, before)
                self.assertEqual(log.read_bytes(), saved)

    def test_ignored_inventory_discloses_copies_and_retains_new_copy(self):
        """D12: even an identical copy made after the inventory freeze blocks local deletion."""
        path = self.standalone()
        (self.repo / ".git/info/exclude").write_text("cache.bin\nnew.bin\n.env\noutput/\n")
        for folder in (self.repo, path):
            (folder / "cache.bin").write_bytes(b"identical")
        prepared = self.prepare(path, *TARGETS)
        self.assertEqual(prepared["rows"][0]["inventory"], {"copies": ["cache.bin"], "unknown": []})
        self.finish_standalone(path)
        for folder in (self.repo, path):
            (folder / "new.bin").write_bytes(b"also identical")
        before = self.git_state(path)
        answer = self.execute(prepared["operationId"])
        self.assert_reason(answer, "worktree", "ignored_files_present")
        self.assert_reason(answer, "localBranch", "worktree_retained")
        self.assertEqual(answer["rows"][2]["status"], "deleted")
        self.assert_targets(path, before, ("remoteBranch",))
        self.assertEqual((path / "new.bin").read_bytes(), b"also identical")

    def test_ignored_unknown_and_conditional_build_output(self):
        for entry in (".env", "task.local", "output/built"):
            for cleared in (False, True):
                with self.subTest(entry=entry, cleared=cleared), fixture() as case:
                    path = case.standalone()
                    (case.repo / ".git/info/exclude").write_text(".env\ntask.local\noutput/\n")
                    ignored = path / entry
                    ignored.parent.mkdir(exist_ok=True)
                    ignored.write_bytes(b"fixture material")
                    prepared = case.prepare(path, *TARGETS)
                    self.assertEqual(prepared["rows"][0]["disposition"], "conditional")
                    self.assertTrue(prepared["rows"][0]["inventory"]["unknown"])
                    case.finish_standalone(path)
                    if cleared:
                        ignored.unlink()
                        if entry.startswith("output/"):
                            ignored.parent.rmdir()
                    before = case.git_state(path)
                    answer = case.execute(prepared["operationId"])
                    if cleared:
                        case.assert_targets(path, before, TARGETS)
                        self.assertEqual([r["status"] for r in answer["rows"]], ["deleted"] * 3)
                    else:
                        case.assert_reason(answer, "worktree", "ignored_files_present")
                        case.assert_reason(answer, "localBranch", "worktree_retained")
                        case.assert_targets(path, before, ("remoteBranch",))
                        self.assertEqual(ignored.read_bytes(), b"fixture material")

    def test_lock_retains_only_local_targets(self):
        path = self.standalone()
        operation = self.prepare(path, *TARGETS)["operationId"]
        self.finish_standalone(path)
        self.git("worktree", "lock", "--reason", "fixture lock", path)
        before = self.git_state(path)
        answer = self.execute(operation)
        self.assert_reason(answer, "worktree", "worktree_locked")
        self.assert_reason(answer, "localBranch", "worktree_retained")
        self.assertEqual(answer["rows"][2]["status"], "deleted")
        self.assert_targets(path, before, ("remoteBranch",))
        self.assertIn("locked fixture lock", self.git("worktree", "list", "--porcelain"))

    def test_exclusive_use_direct_ancestor_and_sibling(self):
        """D14: a shared shell does not exempt its other child."""
        for sibling in (False, True):
            with self.subTest(sibling=sibling), fixture() as case:
                path = case.standalone()
                operation = case.prepare(path, *TARGETS)["operationId"]
                case.finish_standalone(path)
                directory, _ = case.observe("--operation", operation)
                before = case.git_state(path)
                runner = """
import json, os, pathlib, subprocess, sys
mapping, worktree, repo, command = sys.argv[1:]
paths = {os.getpid(): worktree}
child = None
if command == "sibling":
    child = subprocess.Popen([sys.executable, "-B", "-c", "import sys; sys.stdin.read()"],
                             cwd=worktree, stdin=subprocess.PIPE)
    paths[child.pid] = worktree
pathlib.Path(mapping).write_text(json.dumps(paths))
print(json.dumps(child.pid if child else None), flush=True)
try:
    sys.exit(subprocess.call(json.load(sys.stdin), cwd=repo))
finally:
    if child is not None:
        child.stdin.close()
        child.wait(timeout=5)
"""
                argv = ["python3", "-B", str(SCRIPTS / "t3-cleanup-targets.py"),
                        "run", "--operation", operation, "--evidence", str(directory)]
                output = case.run_process(["python3", "-B", "-c", runner, case.cwd_map, path,
                                           case.repo, "sibling" if sibling else "ancestor"],
                                          path, data=json.dumps(argv), timeout=55)
                sibling_pid, result = map(json.loads, output.splitlines())
                self.assertEqual(result.get("status"), "finished", result)
                if sibling:
                    row = case.assert_reason(result, "remoteBranch", "worktree_in_use")
                    self.assertRegex(row["detail"], rf"(?i)\b{sibling_pid}\s+[^\s,]*python")
                    case.assert_targets(path, before)
                else:
                    case.assert_targets(path, before, TARGETS)

    def test_second_active_thread_retains_remote_only_selection(self):
        path = self.standalone()
        operation = self.prepare(path, "remoteBranch")["operationId"]
        self.finish_standalone(path)
        self.host.add("other-worker", worktreePath=str(path), branch=BRANCH)
        self.host.message("other-worker", "Another task uses this checkout")
        before = self.git_state(path)
        result = self.execute(operation)
        self.assert_reason(result, "remoteBranch", "worktree_in_use")
        self.assert_targets(path, before)

    def test_skip_worktree_hides_tracked_changes(self):
        path = self.standalone()
        operation = self.prepare(path, "remoteBranch")["operationId"]
        self.finish_standalone(path)
        self.git("update-index", "--skip-worktree", "task.txt", at=path)
        (path / "task.txt").write_text("hidden edit\n")
        before = self.git_state(path)
        self.assert_reason(self.execute(operation), "remoteBranch", "index_visibility_unknown")
        self.assert_targets(path, before)

    def test_protected_main_and_foreign_checkouts_remain(self):
        with self.subTest("main"), fixture() as case:
            path = case.repo
            case.git("fetch", "-q", path, "+refs/heads/main:refs/heads/main", at=case.bare)
            case.host.add(WORKER, worktreePath=str(path), branch="main")
            before = case.git_state(path, "refs/heads/main")
            choice = case.file(case.saved_choice("remoteBranch"))
            entry = case.entry(path, fallback="main")
            evidence, _ = case.observe(*entry)
            answer = case.target("prepare", *entry, "--choice", choice, "--evidence", evidence, status="prepared")
            row = answer["rows"][2]
            self.assertEqual((row["disposition"], row["reason"]), ("keep", "protected_checkout"))
            case.assert_targets(path, before, ref="refs/heads/main")
        with self.subTest("another repository"), fixture() as case:
            foreign = case.new_repo("foreign")
            case.host.add(WORKER, worktreePath=str(foreign), branch="main")
            before = case.git("rev-parse", "HEAD", at=foreign)
            choice = case.file(case.saved_choice("remoteBranch"))
            answer = case.target("prepare", *case.entry(foreign, fallback="main"), "--choice", choice,
                                 "--evidence", case.new_evidence(), status="refused")
            self.assertEqual(answer["reason"], "subject_unknown")
            self.assertEqual(case.git("rev-parse", "HEAD", at=foreign), before)
        with self.subTest("another repository at the registered path"), fixture() as case:
            path = case.standalone()
            operation = case.prepare(path, *TARGETS)["operationId"]
            case.finish_standalone(path)
            path.rename(case.tmp / "moved-task")
            case.new_repo("foreign").rename(path)
            before = case.git_state(path)
            answer = case.execute(operation)
            for target in TARGETS:
                case.assert_reason(answer, target, "foreign_repository")
            case.assert_targets(path, before)

    def test_protected_master_task_branch_retains_remote_ref(self):
        path = self.tree(TASK)
        self.publish()
        self.host.add(WORKER, worktreePath=str(path), branch=BRANCH)
        self.git("branch", "-m", "master", at=path)
        self.workflow(path)
        master = "refs/heads/master"
        self.git("fetch", "-q", self.repo, f"{master}:{master}", at=self.bare)
        self.host.thread(WORKER)["branch"] = "master"
        before = self.git_state(path, master)
        operation = self.prepare(path, "remoteBranch")["operationId"]
        self.finish_standalone(path)
        result = self.execute(operation)
        self.assert_reason(result, "remoteBranch", "protected_branch")
        self.assert_targets(path, before, ref=master)
