from cleanup_targets_support import BRANCH, TargetFixture, fixture


def page(rows=(), *, cursor=None, truncated=False):
    return {"pullRequests": list(rows), "nextCursor": cursor, "truncated": truncated}


class CleanupTargetsEvidence(TargetFixture):
    def test_host_page_chains_complete_cut_missing_empty_and_foreign(self):
        """D1: a cursor permits a truncated inner page, never a truncated final page."""
        for shape in ("one", "continued", "cut", "missing", "empty", "foreign"):
            with self.subTest(shape=shape), fixture() as case:
                path = case.standalone()
                case.configure_hosted()
                head = case.git("rev-parse", "HEAD", at=path)
                own = case.mcp_pr(case.host.pr(1, BRANCH, head))
                shapes = {
                    "one": [page([own])],
                    "continued": [page(cursor="second", truncated=True), page([own])],
                    "cut": [page([own], truncated=True)],
                    "missing": [{"pullRequests": [own], "truncated": False}],
                    "empty": [page()],
                    "foreign": [page([{**own, "url": "https://github.com/other/repo/pull/1"}])],
                }
                case.pr_pages = shapes[shape]
                before = case.git_state(path)
                directory, first = case.observe(*case.entry(path), fill=False)
                request = next(row for row in first["missing"] if row["kind"] == "target_pr_pages")
                self.assertEqual((request["tool"], request["subject"], request["args"]),
                                 ("pull_request_list", "sample/repo", {"state": "all", "limit": 100}))
                choice = case.file(case.saved_choice("remoteBranch"))
                case.target("prepare", *case.entry(path), "--choice", choice, "--evidence", directory,
                            status="evidence_needed", cwd=path)
                case.observe(*case.entry(path), directory=directory)
                if shape in ("cut", "missing", "foreign"):
                    for _ in range(2):
                        case.observe(*case.entry(path), directory=directory, fill=False)
                    answer = case.prepare(path, "remoteBranch", evidence=directory)
                    self.assertEqual((answer["rows"][2]["disposition"], answer["rows"][2]["reason"]),
                                     ("keep", "evidence_unreadable"), answer)
                    case.assert_targets(path, before)
                else:
                    operation = case.prepare(path, "remoteBranch", evidence=directory)["operationId"]
                    case.finish_standalone(path)
                    answer = case.execute(operation)
                    self.assertEqual(answer["rows"][2]["status"], "deleted", answer)
                    case.assert_targets(path, before, ("remoteBranch",))

    def test_gh_cut_list_falls_back_to_host_reads(self):
        path = self.standalone()
        self.configure_hosted()
        head = self.git("rev-parse", "HEAD", at=path)
        rows = [self.host.pr(i, BRANCH, head) for i in range(1, 102)]
        self.gh_results(rows)
        before = self.git_state(path)
        _, pending = self.observe(*self.entry(path), fill=False)
        self.assertIn("target_pr_pages", [request["kind"] for request in pending["missing"]])
        self.assert_targets(path, before)

    def test_host_collection_identity_count_is_not_a_retry_count(self):
        """D1: empty and repeated collections cannot exhaust the recovery allowance."""
        path = self.standalone()
        self.configure_hosted()
        self.gh_results()
        operation = self.prepare(path, "remoteBranch")["operationId"]
        self.finish_standalone(path)
        self.shim("gh", "exit 1")
        before = self.git_state(path)
        empty = self.new_evidence()
        for _ in range(2):
            result = self.execute(operation, status="evidence_needed", evidence=empty)
            self.assertTrue(result["evidenceNeeded"])
            self.assert_targets(path, before)
        first, _ = self.observe("--operation", operation, fill=False)
        for _ in range(2):
            result = self.execute(operation, status="evidence_needed", evidence=first)
            self.assertIn("target_pr_pages", [row["kind"] for row in result["evidenceNeeded"]])
            self.assert_targets(path, before)
        second, _ = self.observe("--operation", operation, fill=False)
        result = self.execute(operation, evidence=second)
        self.assert_reason(result, "remoteBranch", "evidence_unreadable")
        self.assert_targets(path, before)

    def test_merge_proof_strict_order_and_pull_request_ownership(self):
        """D5: a later merged PR can prove the tip, while a post-merge empty commit cannot."""
        for kind in ("two-merged", "later-commit", "open-head", "fork-head", "open-base", "exact-content"):
            with self.subTest(kind=kind), fixture() as case:
                path = case.standalone(merged=kind in ("open-head", "fork-head", "open-base"))
                initial = case.git("rev-parse", "HEAD", at=path)
                if kind in ("two-merged", "later-commit", "exact-content"):
                    case.git("merge", "--squash", BRANCH)
                    case.git("commit", "-qm", "Squash task")
                    if kind == "two-merged":
                        case.commit(path, "second-pr.txt")
                    elif kind == "later-commit":
                        case.git("commit", "--allow-empty", "-qm", "After merge", at=path)
                    case.publish()
                case.configure_hosted()
                head = case.git("rev-parse", "HEAD", at=path)
                if kind in ("two-merged", "later-commit"):
                    case.host.pr(1, BRANCH, initial)
                    if kind == "two-merged":
                        case.host.pr(2, BRANCH, head)
                if kind in ("open-head", "fork-head"):
                    case.host.pr(3, BRANCH, head, state="OPEN", base="other")["isCrossRepository"] = (
                        kind == "fork-head")
                if kind == "open-base":
                    case.host.pr(4, "other", head, state="OPEN", base=BRANCH)
                case.gh_results()
                before = case.git_state(path)
                operation = case.prepare(path, "remoteBranch")["operationId"]
                case.finish_standalone(path)
                answer = case.execute(operation)
                reason = {"later-commit": "commits_after_merge", "open-head": "pr_open",
                          "open-base": "pr_base_open"}.get(kind)
                if reason:
                    case.assert_reason(answer, "remoteBranch", reason)
                    case.assert_targets(path, before)
                else:
                    self.assertEqual(answer["rows"][2]["status"], "deleted", answer)
                    case.assert_targets(path, before, ("remoteBranch",))

    def test_live_origin_can_prove_merge_and_stale_tracking_cannot(self):
        for live in (False, True):
            with self.subTest(live_origin_contains_head=live), fixture() as case:
                path = case.standalone(merged=False)
                target_base = case.git("rev-parse", "main")
                case.merge("task")
                merged = case.git("rev-parse", "main")
                case.publish()
                if live:
                    case.git("reset", "--hard", target_base)
                    case.git("update-ref", "-d", "refs/remotes/origin/main")
                else:
                    case.git("update-ref", "refs/remotes/origin/main", merged)
                    case.git("update-ref", "refs/heads/main", target_base, at=case.bare)
                before = case.git_state(path)
                operation = case.prepare(path, "remoteBranch")["operationId"]
                case.finish_standalone(path)
                answer = case.execute(operation)
                if live:
                    self.assertEqual(answer["rows"][2]["status"], "deleted", answer)
                    case.assert_targets(path, before, ("remoteBranch",))
                else:
                    case.assert_reason(answer, "remoteBranch", "merge_unproven")
                    case.assert_targets(path, before)

    def test_unavailable_origin_target_object_requires_fetch_without_fetching(self):
        path = self.standalone(merged=False)
        clone = self.clone_origin()
        self.git("merge", "-q", "--no-ff", "-m", "Merge externally", f"origin/{BRANCH}", at=clone)
        tip = self.git("rev-parse", "HEAD", at=clone)
        self.git("fetch", "-q", clone, "+refs/heads/main:refs/heads/main", at=self.bare)
        self.git("cat-file", "-e", tip, expected=1)
        before = self.git_state(path)
        operation = self.prepare(path, "remoteBranch")["operationId"]
        self.finish_standalone(path)
        answer = self.execute(operation)
        row = self.assert_reason(answer, "remoteBranch", "merge_unproven")
        self.assertIn("git fetch", row["detail"])
        self.git("cat-file", "-e", tip, expected=1)
        self.assert_targets(path, before)
