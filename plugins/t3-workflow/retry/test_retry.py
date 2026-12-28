"""Verify dual-dimensional Git snapshots, isolated candidate worktrees, atomic adoption, cleanup and metrics."""
import os
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.append(str(ROOT / "tests"))

from home_isolation import isolate_home
from observability.insights import report
from retry.snapshots import REF_PREFIX, _git, candidate_diff, delete_snapshot, remove_worktree
from retry.store import RetryStore


class RetryEngine(unittest.TestCase):
    def setUp(self):
        isolate_home(self)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        env = patch.dict(os.environ, HOME=str(self.home), T3_WORKFLOW_METRICS="1")
        env.start()
        self.addCleanup(env.stop)
        self.repo = self.home / "demo-repo"
        self.repo.mkdir()
        _git(self.repo, "init", "-q", "-b", "main")
        (self.repo / ".gitignore").write_text("*.ignored\n", encoding="utf-8")
        (self.repo / "app.py").write_text("def greet():\n    return 'v1'\n", encoding="utf-8")
        _git(self.repo, "add", ".gitignore", "app.py")
        _git(self.repo, "-c", "user.name=demo", "-c", "user.email=demo@local.invalid",
             "commit", "--no-gpg-sign", "-qm", "init")
        self.store = RetryStore(self.repo, "thread-123")

    def test_snapshot_preserves_force_staged_ignored_and_real_index_and_forbids_dynamic_anchor(self):
        # Reject dynamic latest_stable anchor on persisted breakpoints (C6).
        with self.assertRaises(ValueError):
            self.store.create_snapshot(label="bad", source_point=dict(type="latest_stable"))

        # Stage an ignored file via git add -f and create staged vs unstaged diff on app.py (C7).
        (self.repo / "secret.ignored").write_text("forced-staged\n", encoding="utf-8")
        _git(self.repo, "add", "-f", "secret.ignored")
        (self.repo / "app.py").write_text("def greet():\n    return 'staged'\n", encoding="utf-8")
        _git(self.repo, "add", "app.py")
        (self.repo / "app.py").write_text("def greet():\n    return 'unstaged'\n", encoding="utf-8")
        (self.repo / "notes.txt").write_text("untracked\n", encoding="utf-8")
        status_before = _git(self.repo, "status", "--porcelain").stdout

        snap = self.store.create_snapshot(
            label="before refactor",
            source_point=dict(type="run", runId="run:thread:123:ordinal:4"),
            origin=dict(provider="antigravity", model="gemini-4-neon", effort="high"),
            prompt="Refactor greet()",
            note="stuck on edge case",
            eval_candidate=True,
        )
        self.assertTrue(snap["gitRef"].startswith(REF_PREFIX))
        self.assertTrue(snap["indexTreeSha"])
        self.assertEqual(_git(self.repo, "status", "--porcelain").stdout, status_before)
        # Verify force-staged ignored file IS captured in the snapshot tree,
        # AND both working-tree and staged-index trees survive git gc --prune=now (C7).
        tree_files = _git(self.repo, "ls-tree", "-r", "--name-only", snap["gitSha"]).stdout.splitlines()
        self.assertIn("secret.ignored", tree_files)
        self.assertIn("notes.txt", tree_files)
        (self.repo / "app.py").write_text("def greet():\n    return 'overwritten'\n", encoding="utf-8")
        _git(self.repo, "add", "app.py")
        _git(self.repo, "gc", "--prune=now", "-q")
        self.assertEqual(_git(self.repo, "show", f"{snap['gitRef']}:app.py").stdout, "def greet():\n    return 'unstaged'\n")
        self.assertEqual(_git(self.repo, "show", f"{snap['indexCommitSha']}:app.py").stdout, "def greet():\n    return 'staged'\n")

        self.store.delete_snapshot(snap["id"])
        self.assertEqual(self.store.load()["snapshots"], [])
        self.assertNotEqual(_git(self.repo, "rev-parse", "--verify", snap["gitRef"], check=False).returncode, 0)

    def test_worktree_batch_isolation_adopt_lifecycle_cleanup_and_eval_export(self):
        (self.repo / "app.py").write_text("def greet():\n    return 'base-wip'\n", encoding="utf-8")
        snap = self.store.create_snapshot(
            label="wip checkpoint",
            source_point=dict(type="checkpoint", checkpointId="cp-42"),
            origin=dict(provider="antigravity", model="gemini-4-neon", effort="high"),
            prompt="Fix greet() cleanly",
        )
        # Invalid metadata and invalid route effort rejected before creating worktrees (C17).
        with self.assertRaises(ValueError):
            self.store.plan_session(
                snapshot_id=snap["id"], mode="worktree", role="BOGUS_ROLE",
                candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
            )
        with self.assertRaises(ValueError):
            self.store.plan_session(
                snapshot_id=snap["id"], mode="worktree", role="HOST",
                candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="x-high")],
            )

        session = self.store.plan_session(
            snapshot_id=snap["id"],
            mode="worktree",
            role="BLUE",
            problem="debugging",
            reason="buggy_code",
            blind=True,
            prompt="Use TDD",
            candidates=[
                dict(provider="claudeAgent", model="claude-opus-5-5", effort="high"),
                dict(provider="codex", model="gpt-6.2-sol", effort="xhigh"),
            ],
            eval_candidate=True,
        )
        # Supplementary retry instructions preserve original prompt (C13).
        self.assertEqual(session["originPrompt"], "Fix greet() cleanly")
        self.assertEqual(session["retryInstructions"], "Use TDD")
        self.assertIn("Fix greet() cleanly", session["prompt"])
        self.assertIn("Use TDD", session["prompt"])
        # Verify workspace binding metadata (C5).
        c1, c2 = session["candidates"]
        self.assertEqual(c1["dispatchKind"], "worktree_launch")
        self.assertEqual(c1["workspaceStrategy"], {"type": "existing_worktree", "worktreePath": c1["worktreePath"]})

        # Active snapshot cannot be deleted while referenced by unresolved session (C13).
        with self.assertRaises(ValueError):
            self.store.delete_snapshot(snap["id"])

        # Blind session cannot be exported before resolution (C12).
        with self.assertRaises(ValueError):
            self.store.export_eval_case(session["id"])

        # Pending candidates cannot be resolved as selected (C3).
        with self.assertRaises(ValueError):
            self.store.resolve_session(session["id"], outcome="selected", winner_id=c1["id"], adopt=True)

        wt1, wt2 = Path(c1["worktreePath"]), Path(c2["worktreePath"])
        (wt1 / "app.py").write_text("def greet():\n    return 'opus-fix'\n", encoding="utf-8")
        (wt1 / "test_app.py").write_text("assert True\n", encoding="utf-8")
        (wt2 / "app.py").write_text("def greet():\n    return 'sol-fix'\n", encoding="utf-8")

        # Out-of-range elapsed_ms is omitted cleanly rather than dropping comparison metrics (C17).
        self.store.bind_candidate(session["id"], c1["id"], thread_id="fork-1", status="completed", elapsed_ms=3400)
        self.store.bind_candidate(session["id"], c2["id"], thread_id="fork-2", status="completed", elapsed_ms=999_999_999)

        # Winnerless selected must fail (C3).
        with self.assertRaises(ValueError):
            self.store.resolve_session(session["id"], outcome="selected", winner_id="", adopt=True)

        # Resolve from a DIFFERENT worktree of the same repo must fail closed (C2).
        other_wt = self.home / "other-wt"
        _git(self.repo, "worktree", "add", "-q", "--detach", str(other_wt), "HEAD")
        other_store = RetryStore(other_wt, "thread-123")
        with self.assertRaises(ValueError):
            other_store.resolve_session(session["id"], outcome="selected", winner_id=c1["id"], adopt=True)
        self.assertEqual((other_wt / "app.py").read_text(encoding="utf-8"), "def greet():\n    return 'v1'\n")
        self.assertTrue(wt1.exists())

        # Adopt c1 from originating checkout -> clean adopt + preAdopt backup + resultRef preserved + cleanup.
        res = self.store.resolve_session(session["id"], outcome="selected", winner_id=c1["id"], adopt=True, cleanup=True)
        self.assertTrue(res["adopted"]["applied"])
        self.assertTrue(res["adopted"]["preAdoptRef"].startswith(REF_PREFIX))
        self.assertEqual(set(res["cleanedWorktrees"]), {c1["id"], c2["id"]})
        self.assertFalse(wt1.exists() or wt2.exists())
        self.assertTrue(res["session"]["candidates"][1]["resultRef"].startswith(REF_PREFIX))
        self.assertEqual((self.repo / "app.py").read_text(encoding="utf-8"), "def greet():\n    return 'opus-fix'\n")

        # Identical replay is idempotent; conflicting re-resolution is rejected (C3).
        replay = self.store.resolve_session(session["id"], outcome="selected", winner_id=c1["id"], adopt=True)
        self.assertTrue(replay["idempotentReplay"])
        with self.assertRaises(ValueError):
            self.store.resolve_session(session["id"], outcome="selected", winner_id=c2["id"], adopt=False)

        # Post-resolution bind_candidate rejects mutating terminal winner/candidate status (C3).
        with self.assertRaises(ValueError):
            self.store.bind_candidate(session["id"], c1["id"], status="failed")
        with self.assertRaises(ValueError):
            self.store.bind_candidate(session["id"], c2["id"], status="running")

        # Deleting the user breakpoint after resolution STILL keeps eval export valid via session.snapshotRef (C13).
        self.store.delete_snapshot(snap["id"])
        bundle = self.store.export_eval_case(session["id"])
        self.assertEqual(bundle["schemaVersion"], 1)
        self.assertEqual(bundle["originPrompt"], "Fix greet() cleanly")
        self.assertEqual(bundle["retryInstructions"], "Use TDD")
        self.assertIn("Fix greet() cleanly", bundle["prompt"])
        self.assertIn("Use TDD", bundle["prompt"])
        self.assertTrue(bundle["snapshot"]["gitRef"].startswith(REF_PREFIX))

        # Standalone retry session does NOT inflate workflow tasks/without_start/without_gate (C14).
        ins = report(self.store.project_key, "comparisons", 30)
        self.assertEqual(ins["comparisons"]["totals"]["total"], 1)
        self.assertEqual(ins["counts"]["tasks"], 0)
        self.assertEqual(ins["counts"]["without_start"], 0)
        self.assertEqual(ins["counts"]["without_gate"], 0)

    def test_conflict_adoption_fails_closed_without_touching_worktree_or_index(self):
        snap = self.store.create_snapshot(label="base", source_point=dict(type="run", runId="r1"), prompt="edit")
        sess = self.store.plan_session(
            snapshot_id=snap["id"], mode="worktree", role="HOST",
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        wt = Path(sess["candidates"][0]["worktreePath"])
        self.assertFalse((wt / "private.env").exists())
        (wt / "app.py").write_text("def greet():\n    return 'candidate-change'\n", encoding="utf-8")
        self.store.bind_candidate(sess["id"], "c1", status="completed")

        # User commits a conflicting change on the same line after snapshotting (C1).
        (self.repo / "app.py").write_text("def greet():\n    return 'user-conflict'\n", encoding="utf-8")
        _git(self.repo, "add", "app.py")
        _git(self.repo, "-c", "user.name=demo", "-c", "user.email=demo@local.invalid",
             "commit", "--no-gpg-sign", "-qm", "conflict")
        bytes_before = (self.repo / "app.py").read_bytes()
        status_before = _git(self.repo, "status", "--porcelain").stdout

        with self.assertRaises(RuntimeError):
            self.store.resolve_session(sess["id"], outcome="selected", winner_id="c1", adopt=True)

        self.assertEqual((self.repo / "app.py").read_bytes(), bytes_before)
        self.assertEqual(_git(self.repo, "status", "--porcelain").stdout, status_before)

    def test_crlf_and_non_utf8_and_merged_sibling_preservation(self):
        # Preserve CRLF and handle non-UTF-8 files cleanly (C16).
        (self.repo / "win.txt").write_bytes(b"line1\r\nline2\r\n")
        (self.repo / "latin.bin").write_bytes(b"hdr:\xff\xfe\x80\n")
        _git(self.repo, "add", "win.txt", "latin.bin")
        _git(self.repo, "-c", "user.name=demo", "-c", "user.email=demo@local.invalid",
             "commit", "--no-gpg-sign", "-qm", "crlf+bin")

        snap = self.store.create_snapshot(label="bin", source_point=dict(type="run", runId="r2"), prompt="p")
        sess = self.store.plan_session(
            snapshot_id=snap["id"], mode="worktree", role="HOST",
            candidates=[
                dict(provider="claudeAgent", model="claude-opus-5-5", effort="high"),
                dict(provider="codex", model="gpt-6.2-sol", effort="high"),
            ],
        )
        wt1, wt2 = Path(sess["candidates"][0]["worktreePath"]), Path(sess["candidates"][1]["worktreePath"])
        (wt1 / "win.txt").write_bytes(b"line1\r\nupdated\r\n")
        (wt1 / "latin.bin").write_bytes(b"hdr:\xff\xfe\x81\n")
        (wt2 / "extra.py").write_text("sibling = 42\n", encoding="utf-8")
        self.store.bind_candidate(sess["id"], "c1", status="completed")
        self.store.bind_candidate(sess["id"], "c2", status="completed")

        diff = candidate_diff(wt1, snap["gitSha"])
        self.assertEqual(diff["changedCount"], 2)

        # Resolve as merged with cleanup=False keeps sibling worktree AND saves resultRef (C15).
        res = self.store.resolve_session(sess["id"], outcome="merged", winner_id="c1", adopt=True, cleanup=False)
        self.assertEqual((self.repo / "win.txt").read_bytes(), b"line1\r\nupdated\r\n")
        self.assertEqual((self.repo / "latin.bin").read_bytes(), b"hdr:\xff\xfe\x81\n")
        self.assertTrue(wt2.exists())
        self.assertTrue(res["session"]["candidates"][1]["resultRef"].startswith(REF_PREFIX))

        # Explicit cleanup snapshots and removes retained worktrees cleanly.
        cleaned = self.store.cleanup_session_worktrees(sess["id"])
        self.assertEqual(set(cleaned["cleanedWorktrees"]), {"c1", "c2"})
        self.assertFalse(wt2.exists())

        # Test blind mode shuffles BEFORE assigning c1/c2 IDs (C12) and eval_candidate requires prompt (C13).
        with self.assertRaises(ValueError):
            self.store.create_snapshot(label="no-prompt", source_point=dict(type="run", runId="r99"), eval_candidate=True)
        with patch("secrets.SystemRandom.shuffle", side_effect=lambda seq: seq.reverse()):
            shuf = self.store.plan_session(
                snapshot_id=snap["id"], mode="readonly", role="HOST", blind=True,
                candidates=[
                    dict(provider="claudeAgent", model="claude-opus-5-5", effort="high"),
                    dict(provider="codex", model="gpt-6.2-sol", effort="xhigh"),
                ],
            )
        self.assertEqual(shuf["candidates"][0]["id"], "c1")
        self.assertEqual(shuf["candidates"][0]["model"], "gpt-6.2-sol")

    def test_failed_candidate_unmerged_index_and_already_present_edit_and_running_cancel(self):
        # 1) Failed candidate with unmerged index must NOT break adopting completed winner (C3).
        snap = self.store.create_snapshot(label="s3", source_point=dict(type="run", runId="r3"), prompt="fix")
        sess = self.store.plan_session(
            snapshot_id=snap["id"], mode="worktree", role="HOST",
            candidates=[
                dict(provider="claudeAgent", model="claude-opus-5-5", effort="high"),
                dict(provider="codex", model="gpt-6.2-sol", effort="high"),
            ],
        )
        wt1, wt2 = Path(sess["candidates"][0]["worktreePath"]), Path(sess["candidates"][1]["worktreePath"])
        (wt1 / "app.py").write_text("def greet():\n    return 'winner'\n", encoding="utf-8")
        # Create an unmerged index stage entry in failed candidate wt2 so git write-tree fails there.
        blob = _git(wt2, "rev-parse", "HEAD:app.py").stdout.strip()
        _git(wt2, "update-index", "--index-info", input_text=f"100644 {blob} 2\tapp.py\n")
        self.store.bind_candidate(sess["id"], "c1", status="completed")
        self.store.bind_candidate(sess["id"], "c2", status="failed")

        # session_diffs isolates per-candidate errors so healthy c1 diff still loads (C3).
        diffs = self.store.session_diffs(sess["id"])
        self.assertEqual(diffs["c1"]["changedCount"], 1)
        self.assertIn("error", diffs["c2"])

        res = self.store.resolve_session(sess["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=True)
        self.assertTrue(res["adopted"]["applied"])
        self.assertEqual(res["cleanedWorktrees"], ["c1"])
        self.assertEqual(res["retainedWorktrees"], ["c2"])
        self.assertTrue(wt2.exists())
        self.assertEqual(self.store.load()["sessions"][0]["winnerId"], "c1")
        self.assertEqual((self.repo / "app.py").read_text(encoding="utf-8"), "def greet():\n    return 'winner'\n")
        # Clean up wt2 after resetting its index.
        _git(wt2, "reset", "-q")
        self.store.cleanup_session_worktrees(sess["id"])
        self.assertFalse(wt2.exists())

        # 2) Candidate edit already identically applied in main checkout succeeds as empty adopt (C19).
        snap2 = self.store.create_snapshot(label="s4", source_point=dict(type="run", runId="r4"), prompt="same")
        sess2 = self.store.plan_session(
            snapshot_id=snap2["id"], mode="worktree", role="HOST",
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        wt = Path(sess2["candidates"][0]["worktreePath"])
        (wt / "app.py").write_text("def greet():\n    return 'identical'\n", encoding="utf-8")
        (self.repo / "app.py").write_text("def greet():\n    return 'identical'\n", encoding="utf-8")
        self.store.bind_candidate(sess2["id"], "c1", status="completed")
        res2 = self.store.resolve_session(sess2["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=True)
        self.assertTrue(res2["adopted"]["applied"] and res2["adopted"]["empty"])

        # 3) Cancelling while a candidate is running retains its worktree until it exits,
        # and rejects late pending->running after cancel (C3).
        sess3 = self.store.plan_session(
            snapshot_id=snap2["id"], mode="worktree", role="HOST",
            candidates=[
                dict(provider="codex", model="gpt-6.2-sol", effort="high"),
                dict(provider="claudeAgent", model="claude-opus-5-5", effort="high"),
            ],
        )
        wt3 = Path(sess3["candidates"][0]["worktreePath"])
        self.store.bind_candidate(sess3["id"], "c1", status="running")
        res3 = self.store.resolve_session(sess3["id"], outcome="cancelled", cleanup=True)
        self.assertEqual(res3["retainedWorktrees"], ["c1"])
        self.assertTrue(wt3.exists())
        with self.assertRaises(ValueError):
            self.store.bind_candidate(sess3["id"], "c2", status="running")
        self.store.bind_candidate(sess3["id"], "c1", status="cancelled")
        clean3 = self.store.cleanup_session_worktrees(sess3["id"])
        self.assertEqual(clean3["cleanedWorktrees"], ["c1"])
        self.assertFalse(wt3.exists())

        # 4) Both candidate and live checkout deleting the same file adopts cleanly via merge-tree (C19).
        (self.repo / "extra.txt").write_text("keep\n", encoding="utf-8")
        _git(self.repo, "add", "extra.txt")
        _git(self.repo, "-c", "user.name=demo", "-c", "user.email=demo@local.invalid",
             "commit", "--no-gpg-sign", "-qm", "add extra")
        snap_del = self.store.create_snapshot(label="del", source_point=dict(type="run", runId="r5"), prompt="rm")
        sess_del = self.store.plan_session(
            snapshot_id=snap_del["id"], mode="worktree", role="HOST",
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        wt_del = Path(sess_del["candidates"][0]["worktreePath"])
        (wt_del / "app.py").unlink()
        (self.repo / "app.py").unlink()
        (self.repo / "extra.txt").write_text("unrelated-edit\n", encoding="utf-8")
        self.store.bind_candidate(sess_del["id"], "c1", status="completed")
        res_del = self.store.resolve_session(sess_del["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=True)
        self.assertTrue(res_del["adopted"]["applied"] and res_del["adopted"]["empty"])
        self.assertFalse((self.repo / "app.py").exists())
        self.assertEqual((self.repo / "extra.txt").read_text(encoding="utf-8"), "unrelated-edit\n")

    def test_round4_regressions_prompt_freeze_postcleanup_timeout_and_legacy_git_fallback(self):
        import subprocess
        from retry import snapshots as snap_mod

        # 1) C13: supplementary retry constraint alone cannot satisfy evalCandidate/export on promptless snapshot or auto-snapshot.
        blank_snap = self.store.create_snapshot(label="blank", source_point=dict(type="run", runId="r10"), prompt="")
        with self.assertRaises(ValueError):
            self.store.plan_session(
                snapshot_id=blank_snap["id"], mode="readonly", role="HOST",
                prompt="Use TDD", eval_candidate=True,
                candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
            )
        with self.assertRaises(ValueError):
            self.store.plan_session(
                source_point=dict(type="run", runId="r10"), mode="readonly", role="HOST",
                prompt="Use TDD", eval_candidate=True,
                candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
            )
        eval_sess = self.store.plan_session(
            snapshot_id=blank_snap["id"], mode="readonly", role="HOST",
            origin_prompt="Fix sync bug", prompt="Use TDD", eval_candidate=True,
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        self.store.bind_candidate(eval_sess["id"], "c1", status="completed", elapsed_ms=1200, summary="done")
        self.store.resolve_session(eval_sess["id"], outcome="selected", winner_id="c1", eval_candidate=True)
        bundle = self.store.export_eval_case(eval_sess["id"])
        self.assertEqual(bundle["originPrompt"], "Fix sync bug")
        self.assertEqual(bundle["retryInstructions"], "Use TDD")
        self.assertIn("Fix sync bug", bundle["prompt"])
        self.assertIn("Use TDD", bundle["prompt"])

        # 2) C3: bind_candidate freezes elapsed_ms/summary/thread_id after resolution;
        # session_diffs isolates subprocess.TimeoutExpired per candidate.
        with self.assertRaises(ValueError):
            self.store.bind_candidate(eval_sess["id"], "c1", elapsed_ms=9999)
        with self.assertRaises(ValueError):
            self.store.bind_candidate(eval_sess["id"], "c1", summary="tampered")
        with self.assertRaises(ValueError):
            self.store.bind_candidate(eval_sess["id"], "c1", thread_id="late-thread")

        # 3) C20: merged resolve (cleanup=False) preserves resolution-time resultRef/resultSha
        # even if candidate worktree is edited before cleanup_session_worktrees.
        snap_m = self.store.create_snapshot(label="m", source_point=dict(type="run", runId="r11"), prompt="Merge test")
        sess_m = self.store.plan_session(
            snapshot_id=snap_m["id"], mode="worktree", role="HOST",
            candidates=[
                dict(provider="codex", model="gpt-6.2-sol", effort="high"),
                dict(provider="claudeAgent", model="claude-opus-5-5", effort="high"),
            ],
        )
        wt_m1 = Path(sess_m["candidates"][0]["worktreePath"])
        wt_m2 = Path(sess_m["candidates"][1]["worktreePath"])
        (wt_m1 / "app.py").write_text("def greet():\n    return 'at-resolve'\n", encoding="utf-8")
        (wt_m2 / "app.py").write_text("def greet():\n    return 'other'\n", encoding="utf-8")
        self.store.bind_candidate(sess_m["id"], "c1", status="completed")
        self.store.bind_candidate(sess_m["id"], "c2", status="completed")

        real_cand_diff = self.store_cand_diff = snap_mod.candidate_diff
        def flaky_diff(wt, base):
            if str(wt) == str(wt_m2):
                raise subprocess.TimeoutExpired(cmd=["git", "diff"], timeout=10)
            return real_cand_diff(wt, base)
        with patch("retry.store.candidate_diff", side_effect=flaky_diff):
            diffs = self.store.session_diffs(sess_m["id"])
        self.assertEqual(diffs["c1"]["changedCount"], 1)
        self.assertIn("error", diffs["c2"])

        res_m = self.store.resolve_session(sess_m["id"], outcome="merged", winner_id="c1",
                                           adopt=False, cleanup=False, eval_candidate=True)
        orig_sha = res_m["session"]["candidates"][0]["resultSha"]
        orig_ref = res_m["session"]["candidates"][0]["resultRef"]
        self.assertTrue(orig_sha and orig_ref)
        # Mutate wt_m1 AFTER resolution, then clean up.
        (wt_m1 / "app.py").write_text("def greet():\n    return 'post-resolve-edit'\n", encoding="utf-8")
        cleaned_m = self.store.cleanup_session_worktrees(sess_m["id"])
        c1_after = cleaned_m["session"]["candidates"][0]
        self.assertEqual(c1_after["resultSha"], orig_sha)
        self.assertEqual(c1_after["resultRef"], orig_ref)
        self.assertTrue(c1_after.get("postCleanupRef") and c1_after.get("postCleanupSha"))
        self.assertNotEqual(c1_after["postCleanupSha"], orig_sha)
        exported_m = self.store.export_eval_case(sess_m["id"])
        self.assertEqual(exported_m["candidates"][0]["resultSha"], orig_sha)

        # 4) C22: Git < 2.40 fallback when `merge-tree --merge-base` returns unknown option.
        (self.repo / "multi.txt").write_text("line1\nline2\nline3\nline4\nline5\n", encoding="utf-8")
        _git(self.repo, "add", "multi.txt")
        _git(self.repo, "-c", "user.name=demo", "-c", "user.email=demo@local.invalid",
             "commit", "--no-gpg-sign", "-qm", "add multi")
        snap_leg = self.store.create_snapshot(label="leg", source_point=dict(type="run", runId="r12"), prompt="legacy")
        sess_leg = self.store.plan_session(
            snapshot_id=snap_leg["id"], mode="worktree", role="HOST",
            candidates=[
                dict(provider="codex", model="gpt-6.2-sol", effort="high"),
                dict(provider="claudeAgent", model="claude-opus-5-5", effort="high"),
            ],
        )
        wt_ok = Path(sess_leg["candidates"][0]["worktreePath"])
        wt_conf = Path(sess_leg["candidates"][1]["worktreePath"])
        # Candidate 1 edits line 5; main edits line 1 -> non-overlapping 3-way merge.
        (wt_ok / "multi.txt").write_text("line1\nline2\nline3\nline4\nline5-cand\n", encoding="utf-8")
        # Candidate 2 conflicts on line 1.
        (wt_conf / "multi.txt").write_text("line1-conflict\nline2\nline3\nline4\nline5\n", encoding="utf-8")
        (self.repo / "multi.txt").write_text("line1-main\nline2\nline3\nline4\nline5\n", encoding="utf-8")
        self.store.bind_candidate(sess_leg["id"], "c1", status="completed")
        self.store.bind_candidate(sess_leg["id"], "c2", status="completed")

        real_git_bytes = snap_mod._git_bytes
        def legacy_git_bytes(cwd, *args, **kwargs):
            if args and args[0] == "merge-tree" and any(a.startswith("--merge-base=") for a in args):
                return subprocess.CompletedProcess(
                    ["git", *args], 129, b"", b"error: unknown option `merge-base'\nusage: git merge-tree ..."
                )
            return real_git_bytes(cwd, *args, **kwargs)

        with patch.object(snap_mod, "_git_bytes", side_effect=legacy_git_bytes):
            # Conflicting candidate must fail closed leaving working tree and index completely unchanged.
            before_bytes = (self.repo / "multi.txt").read_bytes()
            before_status = _git(self.repo, "status", "--porcelain").stdout
            with self.assertRaises(RuntimeError):
                self.store.resolve_session(sess_leg["id"], outcome="selected", winner_id="c2", adopt=True, cleanup=False)
            self.assertEqual((self.repo / "multi.txt").read_bytes(), before_bytes)
            self.assertEqual(_git(self.repo, "status", "--porcelain").stdout, before_status)

            # Non-conflicting candidate adopts cleanly via direct or isolated 3-way fallback.
            res_ok = self.store.resolve_session(sess_leg["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=True)
            self.assertTrue(res_ok["adopted"]["applied"])
            self.assertEqual((self.repo / "multi.txt").read_text(encoding="utf-8"),
                             "line1-main\nline2\nline3\nline4\nline5-cand\n")

    def test_duplicate_block_conflict_legacy_deletion_origin_precedence_and_cleanup_timeout(self):
        import subprocess
        from retry import snapshots as snap_mod

        # 1) C23: Direct git apply MUST NOT shift a conflicting hunk from block 1 into identical block 2.
        dup_text = (
            "def first():\n    x = 1\n    y = 2\n    return x + y\n\n"
            "def second():\n    x = 1\n    y = 2\n    return x + y\n"
        )
        (self.repo / "dup.py").write_text(dup_text, encoding="utf-8")
        _git(self.repo, "add", "dup.py")
        _git(self.repo, "-c", "user.name=demo", "-c", "user.email=demo@local.invalid",
             "commit", "--no-gpg-sign", "-qm", "add dup")
        snap_dup = self.store.create_snapshot(label="dup", source_point=dict(type="run", runId="r20"), prompt="Edit first")
        sess_dup = self.store.plan_session(
            snapshot_id=snap_dup["id"], mode="worktree", role="HOST",
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        wt_dup = Path(sess_dup["candidates"][0]["worktreePath"])
        (wt_dup / "dup.py").write_text(dup_text.replace("x = 1", "x = 10", 1), encoding="utf-8")
        live_dup = dup_text.replace("x = 1", "x = 20", 1)
        (self.repo / "dup.py").write_text(live_dup, encoding="utf-8")
        self.store.bind_candidate(sess_dup["id"], "c1", status="completed")
        before_status = _git(self.repo, "status", "--porcelain").stdout
        with self.assertRaises(RuntimeError):
            self.store.resolve_session(sess_dup["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=False)
        self.assertEqual((self.repo / "dup.py").read_text(encoding="utf-8"), live_dup)
        self.assertEqual(_git(self.repo, "status", "--porcelain").stdout, before_status)
        self.store.resolve_session(sess_dup["id"], outcome="cancelled", cleanup=True)

        # 2) C19: Git < 2.40 lacking --merge-base still adopts identical deletion via two-commit merge-tree.
        (self.repo / "keep.txt").write_text("v1\n", encoding="utf-8")
        _git(self.repo, "add", "keep.txt")
        _git(self.repo, "-c", "user.name=demo", "-c", "user.email=demo@local.invalid",
             "commit", "--no-gpg-sign", "-qm", "add keep")
        snap_ldel = self.store.create_snapshot(label="ldel", source_point=dict(type="run", runId="r21"), prompt="Delete dup")
        sess_ldel = self.store.plan_session(
            snapshot_id=snap_ldel["id"], mode="worktree", role="HOST",
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        wt_ldel = Path(sess_ldel["candidates"][0]["worktreePath"])
        (wt_ldel / "dup.py").unlink()
        (self.repo / "dup.py").unlink()
        (self.repo / "keep.txt").write_text("v2-live\n", encoding="utf-8")
        self.store.bind_candidate(sess_ldel["id"], "c1", status="completed")
        real_git_bytes = snap_mod._git_bytes
        def no_merge_base(cwd, *args, **kwargs):
            if args and args[0] == "merge-tree" and any(a.startswith("--merge-base=") for a in args):
                return subprocess.CompletedProcess(
                    ["git", *args], 129, b"", b"error: unknown option `merge-base'\nusage: git merge-tree ..."
                )
            return real_git_bytes(cwd, *args, **kwargs)
        with patch.object(snap_mod, "_git_bytes", side_effect=no_merge_base):
            res_ldel = self.store.resolve_session(sess_ldel["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=True)
        self.assertTrue(res_ldel["adopted"]["applied"] and res_ldel["adopted"]["empty"])
        self.assertFalse((self.repo / "dup.py").exists())
        self.assertEqual((self.repo / "keep.txt").read_text(encoding="utf-8"), "v2-live\n")

        # 3) C13: Snapshot's saved originPrompt takes precedence over stale form origin_prompt unless replace_prompt=True.
        snap_b = self.store.create_snapshot(label="task-b", source_point=dict(type="run", runId="r22"), prompt="Task B")
        sess_b = self.store.plan_session(
            snapshot_id=snap_b["id"], mode="readonly", role="HOST",
            origin_prompt="Stale Task A", prompt="Use TDD", eval_candidate=True,
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        self.assertEqual(sess_b["originPrompt"], "Task B")
        self.assertEqual(sess_b["retryInstructions"], "Use TDD")
        self.store.bind_candidate(sess_b["id"], "c1", status="completed")
        self.store.resolve_session(sess_b["id"], outcome="selected", winner_id="c1", eval_candidate=True)
        self.assertEqual(self.store.export_eval_case(sess_b["id"])["originPrompt"], "Task B")

        # 4) C3: Auto-cleanup TimeoutExpired on c1 preserves saved resolution and still cleans c2.
        snap_to = self.store.create_snapshot(label="to", source_point=dict(type="run", runId="r23"), prompt="Timeout cleanup")
        sess_to = self.store.plan_session(
            snapshot_id=snap_to["id"], mode="worktree", role="HOST",
            candidates=[
                dict(provider="codex", model="gpt-6.2-sol", effort="high"),
                dict(provider="claudeAgent", model="claude-opus-5-5", effort="high"),
            ],
        )
        wt_c1 = Path(sess_to["candidates"][0]["worktreePath"])
        wt_c2 = Path(sess_to["candidates"][1]["worktreePath"])
        (wt_c1 / "keep.txt").write_text("v3-win\n", encoding="utf-8")
        self.store.bind_candidate(sess_to["id"], "c1", status="completed")
        self.store.bind_candidate(sess_to["id"], "c2", status="completed")
        real_rm = snap_mod.remove_worktree
        def flaky_rm(repo, wt, **kwargs):
            if str(wt) == str(wt_c1):
                raise subprocess.TimeoutExpired(cmd=["git", "worktree", "remove"], timeout=10)
            return real_rm(repo, wt, **kwargs)
        with patch("retry.store.remove_worktree", side_effect=flaky_rm):
            res_to = self.store.resolve_session(sess_to["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=True)
        self.assertEqual(res_to["retainedWorktrees"], ["c1"])
        self.assertEqual(res_to["cleanedWorktrees"], ["c2"])
        self.assertTrue(wt_c1.exists())
        self.assertFalse(wt_c2.exists())
        self.store.cleanup_session_worktrees(sess_to["id"])
        self.assertFalse(wt_c1.exists())

    def test_hostile_gitconfig_direct_and_three_way_adoption_and_read_only_index(self):
        import subprocess
        from retry import snapshots as snap_mod

        # Structural guard: snapshots.py uses plumbing `diff-tree` and never porcelain `git diff`.
        snap_src = (ROOT / "retry" / "snapshots.py").read_text(encoding="utf-8")
        self.assertNotIn('"diff",', snap_src)
        (self.repo / "README.md").write_text("shared content\n", encoding="utf-8")
        (self.repo / "docs").mkdir()
        (self.repo / "docs" / "README.md").write_text("shared content\n", encoding="utf-8")
        (self.repo / "multi.txt").write_text("line1\nline2\nline3\nline4\nline5\n", encoding="utf-8")
        _git(self.repo, "add", "README.md", "docs/README.md", "multi.txt")
        _git(self.repo, "-c", "user.name=demo", "-c", "user.email=demo@local.invalid",
             "commit", "--no-gpg-sign", "-qm", "nested and multi")

        # Poison BOTH global ~/.gitconfig (with core.excludesFile + hostile diff/color/user) AND repo .git/config.
        global_ignore = self.home / ".gitignore_global"
        global_ignore.write_text("private.env\n", encoding="utf-8")
        (self.home / ".gitconfig").write_text(
            f"[core]\n\texcludesFile = {global_ignore}\n"
            "[diff]\n\tnoprefix = true\n\tmnemonicPrefix = true\n\texternal = /usr/bin/true\n"
            "\tcontext = 0\n\torderFile = /nonexistent/order\n\tignoreSubmodules = all\n"
            "[color]\n\tui = always\n\tdiff = always\n"
            "[user]\n\tuseConfigOnly = true\n",
            encoding="utf-8",
        )
        # C15: Globally ignored private.env (default ~/.gitconfig) AND env_secret.env (via GIT_CONFIG_GLOBAL) MUST NOT enter snapshots.
        (self.repo / "private.env").write_text("SECRET_TOKEN=do-not-capture\n", encoding="utf-8")
        custom_ignore = self.home / ".gitignore_env"
        custom_ignore.write_text("env_secret.env\n", encoding="utf-8")
        custom_gitconfig = self.home / "custom.gitconfig"
        custom_gitconfig.write_text(f"[core]\n\texcludesFile = {custom_ignore}\n", encoding="utf-8")
        (self.repo / "env_secret.env").write_text("ENV_SECRET=do-not-capture\n", encoding="utf-8")
        with patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(custom_gitconfig)}):
            snap_env = self.store.create_snapshot(label="env-ignore", source_point=dict(type="run", runId="r29"), prompt="Env ignore")
            env_files = _git(self.repo, "ls-tree", "-r", "--name-only", snap_env["gitSha"]).stdout.splitlines()
            self.assertNotIn("env_secret.env", env_files)
            sess_env = self.store.plan_session(
                snapshot_id=snap_env["id"], mode="worktree", role="HOST",
                candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
            )
            self.assertFalse((Path(sess_env["candidates"][0]["worktreePath"]) / "env_secret.env").exists())
            self.store.resolve_session(sess_env["id"], outcome="cancelled", cleanup=True)
        (self.repo / "env_secret.env").unlink()
        _git(self.repo, "config", "diff.context", "0")
        _git(self.repo, "config", "diff.orderFile", "/nonexistent/order")
        _git(self.repo, "config", "diff.noprefix", "true")
        _git(self.repo, "config", "diff.ignoreSubmodules", "all")

        # C7: create_snapshot must not mutate or stat-refresh .git/index even when mtime shifts.
        readme = self.repo / "README.md"
        st = readme.stat()
        os.utime(readme, (st.st_atime, st.st_mtime + 5))
        idx_path = self.repo / ".git" / "index"
        idx_before = idx_path.read_bytes()
        snap = self.store.create_snapshot(label="hostile", source_point=dict(type="run", runId="r30"), prompt="Fix docs")
        self.assertEqual(idx_path.read_bytes(), idx_before)
        snap_files = _git(self.repo, "ls-tree", "-r", "--name-only", snap["gitSha"]).stdout.splitlines()
        self.assertNotIn("private.env", snap_files)

        # C1: Direct adoption under diff.noprefix + diff.external + color.ui=always lands nested paths cleanly.
        sess = self.store.plan_session(
            snapshot_id=snap["id"], mode="worktree", role="HOST",
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        wt = Path(sess["candidates"][0]["worktreePath"])
        self.assertFalse((wt / "private.env").exists())
        (wt / "docs" / "README.md").write_text("updated nested docs\n", encoding="utf-8")
        (wt / "tests" / "unit").mkdir(parents=True)
        (wt / "tests" / "unit" / "t.py").write_text("assert 1 == 1\n", encoding="utf-8")
        self.store.bind_candidate(sess["id"], "c1", status="completed")

        diff = candidate_diff(wt, snap["gitSha"])
        self.assertEqual(diff["changedCount"], 2)
        self.assertNotIn("\x1b[", diff["stat"])
        self.assertNotIn("\x1b[", diff["patch"])

        res = self.store.resolve_session(sess["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=True)
        self.assertTrue(res["adopted"]["applied"] and not res["adopted"]["empty"])
        self.assertEqual((self.repo / "README.md").read_text(encoding="utf-8"), "shared content\n")
        self.assertEqual((self.repo / "docs" / "README.md").read_text(encoding="utf-8"), "updated nested docs\n")
        self.assertEqual((self.repo / "tests" / "unit" / "t.py").read_text(encoding="utf-8"), "assert 1 == 1\n")
        self.assertFalse((self.repo / "unit").exists())

        # C1 + C8: 3-way fallback (_two_commit_merge_tree) succeeds under user.useConfigOnly=true + hostile diff config.
        snap2 = self.store.create_snapshot(label="hostile-3way", source_point=dict(type="run", runId="r31"), prompt="Edit line 5")
        sess2 = self.store.plan_session(
            snapshot_id=snap2["id"], mode="worktree", role="HOST",
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        wt2 = Path(sess2["candidates"][0]["worktreePath"])
        (wt2 / "multi.txt").write_text("line1\nline2\nline3\nline4\nline5-cand\n", encoding="utf-8")
        (self.repo / "multi.txt").write_text("line1-main\nline2\nline3\nline4\nline5\n", encoding="utf-8")
        self.store.bind_candidate(sess2["id"], "c1", status="completed")

        real_git_bytes = snap_mod._git_bytes
        def no_merge_base(cwd, *args, **kwargs):
            if args and args[0] == "merge-tree" and any(a.startswith("--merge-base=") for a in args):
                return subprocess.CompletedProcess(
                    ["git", *args], 129, b"", b"error: unknown option `merge-base'\nusage: git merge-tree ..."
                )
            return real_git_bytes(cwd, *args, **kwargs)
        with patch.object(snap_mod, "_git_bytes", side_effect=no_merge_base):
            res2 = self.store.resolve_session(sess2["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=True)
        self.assertTrue(res2["adopted"]["applied"] and not res2["adopted"]["empty"])
        self.assertEqual((self.repo / "multi.txt").read_text(encoding="utf-8"),
                         "line1-main\nline2\nline3\nline4\nline5-cand\n")

    def test_submodule_gitlink_adoption_fails_closed(self):
        # C3: Even under diff.ignoreSubmodules = all, both pure gitlink bumps and mixed (gitlink + file) edits fail closed.
        (self.home / ".gitconfig").write_text("[diff]\n\tignoreSubmodules = all\n", encoding="utf-8")
        sub_src = self.home / "sub-src"
        sub_src.mkdir()
        _git(sub_src, "init", "-q", "-b", "main")
        (sub_src / "lib.py").write_text("VER = 1\n", encoding="utf-8")
        _git(sub_src, "add", "lib.py")
        _git(sub_src, "-c", "user.name=demo", "-c", "user.email=demo@local.invalid",
             "commit", "--no-gpg-sign", "-qm", "sub v1")
        _git(self.repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub_src), "sub")
        _git(self.repo, "-c", "user.name=demo", "-c", "user.email=demo@local.invalid",
             "commit", "--no-gpg-sign", "-qm", "add sub")

        snap = self.store.create_snapshot(label="sub-base", source_point=dict(type="run", runId="r40"), prompt="Bump sub")
        sess = self.store.plan_session(
            snapshot_id=snap["id"], mode="worktree", role="HOST",
            candidates=[
                dict(provider="codex", model="gpt-6.2-sol", effort="high"),
                dict(provider="claudeAgent", model="claude-opus-5-5", effort="high"),
            ],
        )
        wt_pure = Path(sess["candidates"][0]["worktreePath"])
        wt_mixed = Path(sess["candidates"][1]["worktreePath"])
        for wt, ver in ((wt_pure, "VER = 2\n"), (wt_mixed, "VER = 3\n")):
            _git(wt, "-c", "protocol.file.allow=always", "submodule", "update", "--init", "-q", "sub")
            (wt / "sub" / "lib.py").write_text(ver, encoding="utf-8")
            _git(wt / "sub", "add", "lib.py")
            _git(wt / "sub", "-c", "user.name=demo", "-c", "user.email=demo@local.invalid",
                 "commit", "--no-gpg-sign", "-qm", f"sub {ver.strip()}")
            _git(wt, "add", "sub")
        (wt_mixed / "app.py").write_text("def greet():\n    return 'mixed-edit'\n", encoding="utf-8")
        self.store.bind_candidate(sess["id"], "c1", status="completed")
        self.store.bind_candidate(sess["id"], "c2", status="completed")

        sub_sha_before = _git(self.repo, "rev-parse", "HEAD:sub").stdout.strip()
        app_before = (self.repo / "app.py").read_bytes()
        status_before = _git(self.repo, "status", "--porcelain").stdout
        # Pure gitlink update rejected.
        with self.assertRaises(RuntimeError):
            self.store.resolve_session(sess["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=True)
        # Mixed gitlink + normal file update rejected without writing normal file.
        with self.assertRaises(RuntimeError):
            self.store.resolve_session(sess["id"], outcome="selected", winner_id="c2", adopt=True, cleanup=True)
        self.assertEqual(_git(self.repo, "rev-parse", "HEAD:sub").stdout.strip(), sub_sha_before)
        self.assertEqual((self.repo / "app.py").read_bytes(), app_before)
        self.assertEqual(_git(self.repo, "status", "--porcelain").stdout, status_before)
        self.assertTrue(wt_pure.exists() and wt_mixed.exists())

        # C3 step-back: (a) .gitmodules ignore=all with UNSTAGED submodule commit; (b) UNCOMMITTED edit inside submodule.
        _git(self.repo, "config", "-f", ".gitmodules", "submodule.sub.ignore", "all")
        _git(self.repo, "add", ".gitmodules")
        _git(self.repo, "-c", "user.name=demo", "-c", "user.email=demo@local.invalid",
             "commit", "--no-gpg-sign", "-qm", "ignore sub in gitmodules")
        snap_ign = self.store.create_snapshot(label="sub-ign", source_point=dict(type="run", runId="r41"), prompt="Sub dirty")
        sess_ign = self.store.plan_session(
            snapshot_id=snap_ign["id"], mode="worktree", role="HOST",
            candidates=[
                dict(provider="codex", model="gpt-6.2-sol", effort="high"),
                dict(provider="claudeAgent", model="claude-opus-5-5", effort="high"),
            ],
        )
        wt_unstaged = Path(sess_ign["candidates"][0]["worktreePath"])
        wt_uncommitted = Path(sess_ign["candidates"][1]["worktreePath"])
        for wt in (wt_unstaged, wt_uncommitted):
            _git(wt, "-c", "protocol.file.allow=always", "submodule", "update", "--init", "-q", "sub")
        # (a) Commit inside sub WITHOUT `git add sub` in superproject under .gitmodules ignore=all.
        (wt_unstaged / "sub" / "lib.py").write_text("VER = 4\n", encoding="utf-8")
        _git(wt_unstaged / "sub", "add", "lib.py")
        _git(wt_unstaged / "sub", "-c", "user.name=demo", "-c", "user.email=demo@local.invalid",
             "commit", "--no-gpg-sign", "-qm", "sub v4 unstaged")
        # (b) Uncommitted edit inside sub.
        (wt_uncommitted / "sub" / "lib.py").write_text("VER = dirty\n", encoding="utf-8")
        self.store.bind_candidate(sess_ign["id"], "c1", status="completed")
        self.store.bind_candidate(sess_ign["id"], "c2", status="completed")

        with self.assertRaises(RuntimeError):
            self.store.resolve_session(sess_ign["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=True)
        with self.assertRaises(RuntimeError):
            self.store.resolve_session(sess_ign["id"], outcome="selected", winner_id="c2", adopt=True, cleanup=True)
        self.assertTrue(wt_unstaged.exists() and wt_uncommitted.exists())
        # Even all_rejected + cleanup=True MUST retain both dirty-submodule worktrees instead of deleting them!
        rej = self.store.resolve_session(sess_ign["id"], outcome="all_rejected", cleanup=True)
        self.assertEqual(set(rej["retainedWorktrees"]), {"c1", "c2"})
        self.assertEqual(rej["cleanedWorktrees"], [])
        self.assertTrue(wt_unstaged.exists() and wt_uncommitted.exists())

        # C9 Round 4: (c) assume-unchanged on submodule + edit; (d) `git rm --cached sub` + edit left on disk.
        sess_sub2 = self.store.plan_session(
            snapshot_id=snap_ign["id"], mode="worktree", role="HOST",
            candidates=[
                dict(provider="codex", model="gpt-6.2-sol", effort="high"),
                dict(provider="claudeAgent", model="claude-opus-5-5", effort="high"),
            ],
        )
        wt_au = Path(sess_sub2["candidates"][0]["worktreePath"])
        wt_rm = Path(sess_sub2["candidates"][1]["worktreePath"])
        for wt in (wt_au, wt_rm):
            _git(wt, "-c", "protocol.file.allow=always", "submodule", "update", "--init", "-q", "sub")
        _git(wt_au, "update-index", "--assume-unchanged", "sub")
        (wt_au / "sub" / "lib.py").write_text("VER = assume-unchanged-dirty\n", encoding="utf-8")
        _git(wt_rm, "rm", "--cached", "-q", "sub")
        (wt_rm / "sub" / "lib.py").write_text("VER = rm-cached-dirty\n", encoding="utf-8")
        self.store.bind_candidate(sess_sub2["id"], "c1", status="completed")
        self.store.bind_candidate(sess_sub2["id"], "c2", status="completed")
        with self.assertRaises(RuntimeError):
            self.store.resolve_session(sess_sub2["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=True)
        with self.assertRaises(RuntimeError):
            self.store.resolve_session(sess_sub2["id"], outcome="selected", winner_id="c2", adopt=True, cleanup=True)
        rej2 = self.store.resolve_session(sess_sub2["id"], outcome="all_rejected", cleanup=True)
        self.assertEqual(set(rej2["retainedWorktrees"]), {"c1", "c2"})
        self.assertTrue(wt_au.exists() and wt_rm.exists())
        # Deferred cleanup_session_worktrees MUST also retain both dirty-submodule worktrees!
        def_clean = self.store.cleanup_session_worktrees(sess_sub2["id"])
        self.assertEqual(set(def_clean["retainedWorktrees"]), {"c1", "c2"})
        self.assertTrue(wt_au.exists() and wt_rm.exists())

        # C9 Round 5: staged local submodule commit, rm-cached + inner assume-unchanged edit, and new nested git init repo
        # are ALL retained on both immediate cleanup and deferred cleanup (never deleting unrecoverable child .git objects).
        sess_sub3 = self.store.plan_session(
            snapshot_id=snap_ign["id"], mode="worktree", role="HOST",
            candidates=[
                dict(provider="codex", model="gpt-6.2-sol", effort="high"),
                dict(provider="claudeAgent", model="claude-opus-5-5", effort="high"),
                dict(provider="antigravity", model="gemini-4-neon", effort="high"),
            ],
        )
        wt_staged_sub = Path(sess_sub3["candidates"][0]["worktreePath"])
        wt_inner_au = Path(sess_sub3["candidates"][1]["worktreePath"])
        wt_nested_new = Path(sess_sub3["candidates"][2]["worktreePath"])
        # (1) Staged gitlink pointing to new local submodule commit.
        _git(wt_staged_sub, "-c", "protocol.file.allow=always", "submodule", "update", "--init", "-q", "sub")
        (wt_staged_sub / "sub" / "lib.py").write_text("VER = staged-local-commit\n", encoding="utf-8")
        _git(wt_staged_sub / "sub", "add", "lib.py")
        _git(wt_staged_sub / "sub", "-c", "user.name=demo", "-c", "user.email=demo@local.invalid",
             "commit", "--no-gpg-sign", "-qm", "local sub commit")
        _git(wt_staged_sub, "add", "sub")
        # (2) git rm --cached sub + assume-unchanged on file inside sub + edit.
        _git(wt_inner_au, "-c", "protocol.file.allow=always", "submodule", "update", "--init", "-q", "sub")
        _git(wt_inner_au / "sub", "update-index", "--assume-unchanged", "lib.py")
        (wt_inner_au / "sub" / "lib.py").write_text("VER = inner-assume-unchanged\n", encoding="utf-8")
        _git(wt_inner_au, "rm", "--cached", "-q", "sub")
        # (3) Brand-new nested git init repo inside candidate worktree with uncommitted edit.
        nested_dir = wt_nested_new / "nested-repo"
        nested_dir.mkdir()
        _git(nested_dir, "init", "-q", "-b", "main")
        (nested_dir / "notes.py").write_text("secret = 1\n", encoding="utf-8")
        for cid in ("c1", "c2", "c3"):
            self.store.bind_candidate(sess_sub3["id"], cid, status="completed")
        rej3 = self.store.resolve_session(sess_sub3["id"], outcome="all_rejected", cleanup=True)
        self.assertEqual(set(rej3["retainedWorktrees"]), {"c1", "c2", "c3"})
        self.assertEqual(rej3["cleanedWorktrees"], [])
        self.assertTrue(wt_staged_sub.exists() and wt_inner_au.exists() and wt_nested_new.exists())
        def_clean3 = self.store.cleanup_session_worktrees(sess_sub3["id"])
        self.assertEqual(set(def_clean3["retainedWorktrees"]), {"c1", "c2", "c3"})
        self.assertTrue(wt_staged_sub.exists() and wt_inner_au.exists() and wt_nested_new.exists())

    def test_one_shot_claim_failed_metrics_empty_prompt_tree_postcleanup_and_concurrent_adopt(self):
        import threading
        from retry import snapshots as snap_mod

        # C5: Empty effective prompt rejected on both promptless snapshot and auto-snapshot without leaking refs.
        blank = self.store.create_snapshot(label="blank2", source_point=dict(type="run", runId="r50"), prompt="")
        refs_before = _git(self.repo, "for-each-ref", REF_PREFIX).stdout
        with self.assertRaises(ValueError):
            self.store.plan_session(
                snapshot_id=blank["id"], mode="readonly", role="HOST",
                candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
            )
        with self.assertRaises(ValueError):
            self.store.plan_session(
                source_point=dict(type="run", runId="r50"), mode="readonly", role="HOST",
                candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
            )
        self.assertEqual(_git(self.repo, "for-each-ref", REF_PREFIX).stdout, refs_before)

        # C2: pending -> running is strictly one-shot, and bound threadId cannot be overwritten.
        sess = self.store.plan_session(
            snapshot_id=blank["id"], mode="readonly", role="HOST", origin_prompt="Solve task",
            candidates=[
                dict(provider="claudeAgent", model="claude-opus-5-5", effort="high"),
                dict(provider="codex", model="gpt-6.2-sol", effort="high"),
            ],
        )
        self.store.bind_candidate(sess["id"], "c1", status="running")
        with self.assertRaises(ValueError):
            self.store.bind_candidate(sess["id"], "c1", status="running")
        self.store.bind_candidate(sess["id"], "c1", thread_id="fork-first")
        with self.assertRaises(ValueError):
            self.store.bind_candidate(sess["id"], "c1", thread_id="fork-second")

        # C4: Failed candidate is excluded from recorded comparison candidates[].
        self.store.bind_candidate(sess["id"], "c1", status="completed")
        self.store.bind_candidate(sess["id"], "c2", status="failed")
        res = self.store.resolve_session(sess["id"], outcome="selected", winner_id="c1")
        self.assertTrue(res["metricsRecorded"])
        from observability.store import digest
        ins = report(self.store.project_key, "comparisons", 30)
        models_seen = {m["model"] for m in ins["comparisons"]["routes"]["groups"]}
        self.assertEqual(models_seen, {digest("claude-opus-5-5")[:16]})

        # C4: All-failed all_rejected session does not record comparison metrics.
        sess_fail = self.store.plan_session(
            snapshot_id=blank["id"], mode="readonly", role="HOST", origin_prompt="Solve task 2",
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        self.store.bind_candidate(sess_fail["id"], "c1", status="failed")
        res_fail = self.store.resolve_session(sess_fail["id"], outcome="all_rejected")
        self.assertFalse(res_fail["metricsRecorded"])

        # C5: Legacy pre-upgrade session with empty prompt cannot be claimed for dispatch (stays pending).
        sess_legacy = self.store.plan_session(
            snapshot_id=blank["id"], mode="readonly", role="HOST", origin_prompt="temp",
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        raw_state = self.store.load()
        for item in raw_state["sessions"]:
            if item["id"] == sess_legacy["id"]:
                item["prompt"] = ""
                item["originPrompt"] = ""
        self.store._write(raw_state)
        with self.assertRaises(ValueError):
            self.store.bind_candidate(sess_legacy["id"], "c1", status="running")
        reloaded = next(s for s in self.store.load()["sessions"] if s["id"] == sess_legacy["id"])
        self.assertEqual(reloaded["candidates"][0]["status"], "pending")

        # C9: Unmodified worktree produces NO -post ref on cleanup even when commit timestamp advances;
        # legacy record missing resultIndexTreeSha STILL detects staged-only changes via index parent commit.
        snap_post = self.store.create_snapshot(label="post", source_point=dict(type="run", runId="r51"), prompt="Post check")
        sess_post = self.store.plan_session(
            snapshot_id=snap_post["id"], mode="worktree", role="HOST",
            candidates=[
                dict(provider="codex", model="gpt-6.2-sol", effort="high"),
                dict(provider="claudeAgent", model="claude-opus-5-5", effort="high"),
            ],
        )
        wt_post = Path(sess_post["candidates"][0]["worktreePath"])
        wt_staged = Path(sess_post["candidates"][1]["worktreePath"])
        (wt_post / "app.py").write_text("def greet():\n    return 'clean-merge'\n", encoding="utf-8")
        (wt_staged / "app.py").write_text("def greet():\n    return 'worktree-same'\n", encoding="utf-8")
        self.store.bind_candidate(sess_post["id"], "c1", status="completed")
        self.store.bind_candidate(sess_post["id"], "c2", status="completed")
        self.store.resolve_session(sess_post["id"], outcome="merged", winner_id="c1", adopt=False, cleanup=False)
        # Strip resultTreeSha/resultIndexTreeSha from c2 to simulate a pre-upgrade persisted session.
        raw_post = self.store.load()
        for item in raw_post["sessions"]:
            if item["id"] == sess_post["id"]:
                item["candidates"][1].pop("resultTreeSha", None)
                item["candidates"][1].pop("resultIndexTreeSha", None)
        self.store._write(raw_post)
        # Stage a new edit in wt_staged then restore the working file so ONLY the index changed.
        (wt_staged / "app.py").write_text("def greet():\n    return 'staged-only-secret'\n", encoding="utf-8")
        _git(wt_staged, "add", "app.py")
        (wt_staged / "app.py").write_text("def greet():\n    return 'worktree-same'\n", encoding="utf-8")

        future_env = {**snap_mod._COMMIT_ENV, "GIT_AUTHOR_DATE": "2030-01-01T00:00:00Z", "GIT_COMMITTER_DATE": "2030-01-01T00:00:00Z"}
        with patch.dict(snap_mod._COMMIT_ENV, future_env):
            cleaned = self.store.cleanup_session_worktrees(sess_post["id"])
        c1_clean, c2_clean = cleaned["session"]["candidates"]
        self.assertFalse(c1_clean.get("postCleanupRef"))
        self.assertFalse(c1_clean.get("postCleanupSha"))
        self.assertNotEqual(
            _git(self.repo, "rev-parse", "--verify", f"{REF_PREFIX}{sess_post['id']}-c1-post", check=False).returncode,
            0,
        )
        # c2's staged-only change MUST be preserved in -post ref's index parent commit.
        self.assertTrue(c2_clean.get("postCleanupRef") and c2_clean.get("postCleanupSha"))
        self.assertEqual(
            _git(self.repo, "show", f"{c2_clean['postCleanupRef']}^2:app.py").stdout,
            "def greet():\n    return 'staged-only-secret'\n",
        )

        # C6: Concurrent adoption from two different thread stores on the same checkout serializes cleanly.
        (self.repo / "shared.txt").write_text("a1\na2\na3\na4\na5\n", encoding="utf-8")
        _git(self.repo, "add", "shared.txt")
        _git(self.repo, "-c", "user.name=demo", "-c", "user.email=demo@local.invalid",
             "commit", "--no-gpg-sign", "-qm", "add shared")
        store_a = RetryStore(self.repo, "thread-a")
        store_b = RetryStore(self.repo, "thread-b")
        snap_a = store_a.create_snapshot(label="a", source_point=dict(type="run", runId="ra"), prompt="edit top")
        snap_b = store_b.create_snapshot(label="b", source_point=dict(type="run", runId="rb"), prompt="edit bot")
        sa = store_a.plan_session(snapshot_id=snap_a["id"], mode="worktree", role="HOST",
                                  candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")])
        sb = store_b.plan_session(snapshot_id=snap_b["id"], mode="worktree", role="HOST",
                                  candidates=[dict(provider="claudeAgent", model="claude-opus-5-5", effort="high")])
        (Path(sa["candidates"][0]["worktreePath"]) / "shared.txt").write_text("A1\na2\na3\na4\na5\n", encoding="utf-8")
        (Path(sb["candidates"][0]["worktreePath"]) / "shared.txt").write_text("a1\na2\na3\na4\nB5\n", encoding="utf-8")
        store_a.bind_candidate(sa["id"], "c1", status="completed")
        store_b.bind_candidate(sb["id"], "c1", status="completed")

        barrier = threading.Barrier(2)
        errors = []
        def worker(st, sid):
            try:
                barrier.wait(timeout=5)
                st.resolve_session(sid, outcome="selected", winner_id="c1", adopt=True, cleanup=True)
            except Exception as exc:
                errors.append(exc)
        t1 = threading.Thread(target=worker, args=(store_a, sa["id"]))
        t2 = threading.Thread(target=worker, args=(store_b, sb["id"]))
        t1.start(); t2.start()
        t1.join(timeout=30); t2.join(timeout=30)
        self.assertEqual(errors, [])
        self.assertEqual((self.repo / "shared.txt").read_text(encoding="utf-8"), "A1\na2\na3\na4\nB5\n")

    def test_step_back_ignorestat_cancel_bind_resolution_intent_and_plan_rollback(self):
        # 1) C9: core.ignoreStat=true (assume-unchanged) edits are captured on adopt AND deferred cleanup.
        _git(self.repo, "config", "core.ignoreStat", "true")
        snap_ig = self.store.create_snapshot(label="ig", source_point=dict(type="run", runId="r60"), prompt="Edit under ignoreStat")
        sess_ig = self.store.plan_session(
            snapshot_id=snap_ig["id"], mode="worktree", role="HOST",
            candidates=[
                dict(provider="codex", model="gpt-6.2-sol", effort="high"),
                dict(provider="claudeAgent", model="claude-opus-5-5", effort="high"),
            ],
        )
        wt_ig1 = Path(sess_ig["candidates"][0]["worktreePath"])
        wt_ig2 = Path(sess_ig["candidates"][1]["worktreePath"])
        (wt_ig1 / "app.py").write_text("def greet():\n    return 'ignorestat-win'\n", encoding="utf-8")
        (wt_ig2 / "app.py").write_text("def greet():\n    return 'ignorestat-sib'\n", encoding="utf-8")
        self.store.bind_candidate(sess_ig["id"], "c1", status="completed")
        self.store.bind_candidate(sess_ig["id"], "c2", status="completed")

        diff_ig = candidate_diff(wt_ig1, snap_ig["gitSha"])
        self.assertEqual(diff_ig["changedCount"], 1)
        res_ig = self.store.resolve_session(sess_ig["id"], outcome="merged", winner_id="c1", adopt=True, cleanup=False)
        self.assertTrue(res_ig["adopted"]["applied"] and not res_ig["adopted"]["empty"])
        self.assertEqual((self.repo / "app.py").read_text(encoding="utf-8"), "def greet():\n    return 'ignorestat-win'\n")
        self.assertEqual(
            _git(self.repo, "show", f"{res_ig['session']['candidates'][0]['resultRef']}:app.py").stdout,
            "def greet():\n    return 'ignorestat-win'\n",
        )
        # Post-resolve edit under core.ignoreStat=true must be captured into -post before removing wt_ig2.
        (wt_ig2 / "app.py").write_text("def greet():\n    return 'ignorestat-post'\n", encoding="utf-8")
        clean_ig = self.store.cleanup_session_worktrees(sess_ig["id"])
        c2_ig = clean_ig["session"]["candidates"][1]
        self.assertTrue(c2_ig.get("postCleanupRef"))
        self.assertEqual(
            _git(self.repo, "show", f"{c2_ig['postCleanupRef']}:app.py").stdout,
            "def greet():\n    return 'ignorestat-post'\n",
        )
        _git(self.repo, "config", "--unset", "core.ignoreStat")

        # 2) C2: Cancel between claim (`running`) and first threadId bind allows one-time bind, then terminal finish + cleanup.
        snap_cb = self.store.create_snapshot(label="cb", source_point=dict(type="run", runId="r61"), prompt="Cancel race")
        sess_cb = self.store.plan_session(
            snapshot_id=snap_cb["id"], mode="worktree", role="HOST",
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        wt_cb = Path(sess_cb["candidates"][0]["worktreePath"])
        claimed = self.store.bind_candidate(sess_cb["id"], "c1", status="running")
        self.assertFalse(claimed["sessionCancelled"])
        self.store.resolve_session(sess_cb["id"], outcome="cancelled", cleanup=True)
        self.assertTrue(wt_cb.exists())
        # First threadId bind after cancel succeeds and reports sessionCancelled=True; overwriting threadId still fails.
        bound = self.store.bind_candidate(sess_cb["id"], "c1", thread_id="late-t1", thread_link="[late](t3-thread://v2/e/late-t1)")
        self.assertEqual(bound["threadId"], "late-t1")
        self.assertTrue(bound["sessionCancelled"])
        self.assertEqual(bound["sessionOutcome"], "cancelled")
        with self.assertRaises(ValueError):
            self.store.bind_candidate(sess_cb["id"], "c1", thread_id="late-t2")
        # Still running -> cleanup still retains worktree until terminal status recorded.
        still = self.store.cleanup_session_worktrees(sess_cb["id"])
        self.assertEqual(still["retainedWorktrees"], ["c1"])
        self.assertTrue(wt_cb.exists())
        self.store.bind_candidate(sess_cb["id"], "c1", status="cancelled")
        done_cb = self.store.cleanup_session_worktrees(sess_cb["id"])
        self.assertEqual(done_cb["cleanedWorktrees"], ["c1"])
        self.assertFalse(wt_cb.exists())

        # 3) C13: Post-adopt state _write failure locks pendingResolution; replay keeps winner resultSha and original backup+index consistent.
        from retry.snapshots import commit_exists as snap_commit_exists, index_commit_sha_of
        snap_tx = self.store.create_snapshot(label="tx", source_point=dict(type="run", runId="r62"), prompt="Tx test")
        sess_tx = self.store.plan_session(
            snapshot_id=snap_tx["id"], mode="worktree", role="HOST",
            candidates=[
                dict(provider="codex", model="gpt-6.2-sol", effort="high"),
                dict(provider="claudeAgent", model="claude-opus-5-5", effort="high"),
            ],
        )
        wt_tx1 = Path(sess_tx["candidates"][0]["worktreePath"])
        (wt_tx1 / "app.py").write_text("def greet():\n    return 'tx-c1'\n", encoding="utf-8")
        (Path(sess_tx["candidates"][1]["worktreePath"]) / "other.py").write_text("x = 2\n", encoding="utf-8")
        self.store.bind_candidate(sess_tx["id"], "c1", status="completed")
        self.store.bind_candidate(sess_tx["id"], "c2", status="completed")

        real_write = self.store._write
        def fail_final_write(payload):
            if any(s["id"] == sess_tx["id"] and s.get("outcome") for s in payload["sessions"]):
                raise OSError("simulated disk full after adopt")
            return real_write(payload)

        metrics_before = report(self.store.project_key, "comparisons", 30)["comparisons"]["totals"]["total"]
        with patch.object(self.store, "_write", side_effect=fail_final_write):
            with self.assertRaises(OSError):
                self.store.resolve_session(sess_tx["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=True)
        # Checkout has c1's edit, NO metrics emitted yet, and switching to c2 is rejected!
        self.assertEqual((self.repo / "app.py").read_text(encoding="utf-8"), "def greet():\n    return 'tx-c1'\n")
        self.assertEqual(report(self.store.project_key, "comparisons", 30)["comparisons"]["totals"]["total"], metrics_before)
        with self.assertRaises(ValueError):
            self.store.resolve_session(sess_tx["id"], outcome="selected", winner_id="c2", adopt=True, cleanup=True)
        self.assertFalse((self.repo / "other.py").exists())
        # Mutate wt_tx1 AND stage a new file in main checkout BEFORE retrying to verify backup & winner consistency (C13).
        (wt_tx1 / "app.py").write_text("def greet():\n    return 'tx-c1-post-crash-edit'\n", encoding="utf-8")
        (self.repo / "staged_later.txt").write_text("later\n", encoding="utf-8")
        _git(self.repo, "add", "staged_later.txt")
        # Retrying the exact same c1 resolution finishes cleanly with consistent winner resultSha & original preAdopt backup.
        fin_tx = self.store.resolve_session(sess_tx["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=True)
        self.assertTrue(fin_tx["metricsRecorded"])
        self.assertEqual(fin_tx["session"]["winnerId"], "c1")
        self.assertEqual(report(self.store.project_key, "comparisons", 30)["comparisons"]["totals"]["total"], metrics_before + 1)
        pre_ref = fin_tx["session"]["preAdoptRef"]
        self.assertEqual(fin_tx["adopted"]["preAdoptRef"], pre_ref)
        self.assertTrue(snap_commit_exists(self.repo, pre_ref))
        orig_idx_commit = index_commit_sha_of(self.repo, pre_ref)
        self.assertEqual(fin_tx["session"]["preAdoptIndexCommitSha"], orig_idx_commit)
        self.assertEqual(fin_tx["adopted"]["preAdoptIndexCommitSha"], orig_idx_commit)
        self.assertNotIn("staged_later.txt", _git(self.repo, "ls-tree", "-r", "--name-only", orig_idx_commit).stdout.splitlines())
        c1_tx = fin_tx["session"]["candidates"][0]
        self.assertEqual(_git(self.repo, "show", f"{c1_tx['resultRef']}:app.py").stdout, "def greet():\n    return 'tx-c1'\n")
        self.assertEqual(_git(self.repo, "show", f"{c1_tx['postCleanupRef']}:app.py").stdout, "def greet():\n    return 'tx-c1-post-crash-edit'\n")
        _git(self.repo, "rm", "-f", "-q", "staged_later.txt")

        # 3b) C16: Opt-out (--no-metrics / record_metrics=False) is persisted so replay with default record_metrics=True emits NO metrics.
        sess_nm = self.store.plan_session(
            snapshot_id=snap_tx["id"], mode="readonly", role="HOST",
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        self.store.bind_candidate(sess_nm["id"], "c1", status="completed")
        r_nm1 = self.store.resolve_session(sess_nm["id"], outcome="selected", winner_id="c1", record_metrics=False)
        self.assertFalse(r_nm1["metricsRecorded"])
        r_nm2 = self.store.resolve_session(sess_nm["id"], outcome="selected", winner_id="c1")
        self.assertTrue(r_nm2["idempotentReplay"])
        self.assertFalse(r_nm2["metricsRecorded"])
        self.assertEqual(report(self.store.project_key, "comparisons", 30)["comparisons"]["totals"]["total"], metrics_before + 1)

        # And if metrics WERE requested but first publish returned False, replay with --no-metrics stays opted out,
        # while replay with record_metrics=True publishes once.
        sess_rm = self.store.plan_session(
            snapshot_id=snap_tx["id"], mode="readonly", role="HOST",
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        self.store.bind_candidate(sess_rm["id"], "c1", status="completed")
        with patch.object(self.store, "_record_observation", return_value=False):
            r_rm1 = self.store.resolve_session(sess_rm["id"], outcome="selected", winner_id="c1", record_metrics=True)
        self.assertFalse(r_rm1["metricsRecorded"])
        r_rm_optout = self.store.resolve_session(sess_rm["id"], outcome="selected", winner_id="c1", record_metrics=False)
        self.assertTrue(r_rm_optout["idempotentReplay"] and not r_rm_optout["metricsRecorded"])
        self.assertEqual(report(self.store.project_key, "comparisons", 30)["comparisons"]["totals"]["total"], metrics_before + 1)
        r_rm2 = self.store.resolve_session(sess_rm["id"], outcome="selected", winner_id="c1", record_metrics=True)
        self.assertTrue(r_rm2["idempotentReplay"] and r_rm2["metricsRecorded"])
        self.assertEqual(report(self.store.project_key, "comparisons", 30)["comparisons"]["totals"]["total"], metrics_before + 2)

        # C16 Round 5: Resuming pendingResolution with --no-metrics OR legacy pendingResolution lacking recordMetrics emits NO metrics.
        for strip_key, resume_flag in ((False, False), (True, True)):
            sess_pm = self.store.plan_session(
                snapshot_id=snap_tx["id"], mode="worktree", role="HOST",
                candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
            )
            self.store.bind_candidate(sess_pm["id"], "c1", status="completed")
            def fail_final(payload):
                if any(s["id"] == sess_pm["id"] and s.get("outcome") for s in payload["sessions"]):
                    raise OSError("fail after adopt")
                return real_write(payload)
            with patch.object(self.store, "_write", side_effect=fail_final):
                with self.assertRaises(OSError):
                    self.store.resolve_session(sess_pm["id"], outcome="selected", winner_id="c1",
                                               adopt=True, record_metrics=True, cleanup=True)
            if strip_key:
                st_data = self.store.load()
                for item in st_data["sessions"]:
                    if item["id"] == sess_pm["id"]:
                        item["pendingResolution"].pop("recordMetrics", None)
                self.store._write(st_data)
            r_pm = self.store.resolve_session(sess_pm["id"], outcome="selected", winner_id="c1",
                                              adopt=True, record_metrics=resume_flag, cleanup=True)
            self.assertFalse(r_pm["metricsRecorded"])
        self.assertEqual(report(self.store.project_key, "comparisons", 30)["comparisons"]["totals"]["total"], metrics_before + 2)

        # 4) C14: Failing post-checkout hook, failing _write, and session ID collision never delete another session's worktree/ref.
        wt_root = self.repo / ".git" / "t3-retry-worktrees"
        refs_before = _git(self.repo, "for-each-ref", REF_PREFIX).stdout
        hook = self.repo / ".git" / "hooks" / "post-checkout"
        hook.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)
        try:
            with self.assertRaises(RuntimeError):
                self.store.plan_session(
                    snapshot_id=snap_tx["id"], mode="worktree", role="HOST",
                    candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
                )
        finally:
            hook.unlink(missing_ok=True)
        self.assertEqual(list(wt_root.iterdir()) if wt_root.exists() else [], [])
        self.assertEqual(_git(self.repo, "for-each-ref", REF_PREFIX).stdout, refs_before)

        with patch.object(self.store, "_write", side_effect=OSError("disk full on plan")):
            with self.assertRaises(OSError):
                self.store.plan_session(
                    source_point=dict(type="run", runId="r63"), mode="worktree", role="HOST",
                    origin_prompt="Rollback test",
                    candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
                )
        self.assertEqual(list(wt_root.iterdir()) if wt_root.exists() else [], [])
        self.assertEqual(_git(self.repo, "for-each-ref", REF_PREFIX).stdout, refs_before)

        # Simulate session ID collision from another thread store: existing session's ref + worktree + edits stay intact.
        sess_owner = self.store.plan_session(
            snapshot_id=snap_tx["id"], mode="worktree", role="HOST",
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        owner_wt = Path(sess_owner["candidates"][0]["worktreePath"])
        (owner_wt / "unsaved.txt").write_text("keep-me\n", encoding="utf-8")
        other_thread_store = RetryStore(self.repo, "thread-collider")
        other_snap = other_thread_store.create_snapshot(label="os", source_point=dict(type="run", runId="r64"), prompt="Collide")
        with patch("retry.store._short_id", return_value=sess_owner["id"]):
            with self.assertRaises(RuntimeError):
                other_thread_store.plan_session(
                    snapshot_id=other_snap["id"], mode="worktree", role="HOST",
                    candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
                )
        self.assertTrue(owner_wt.exists())
        self.assertEqual((owner_wt / "unsaved.txt").read_text(encoding="utf-8"), "keep-me\n")
        self.assertTrue(snap_commit_exists(self.repo, sess_owner["snapshotRef"]))

        # C14 Round 5: Same-thread auto-snapshot session ID collision leaves ZERO orphan snapshot refs.
        refs_same_before = _git(self.repo, "for-each-ref", REF_PREFIX).stdout
        with patch("retry.store._short_id", return_value=sess_owner["id"]):
            with self.assertRaises(RuntimeError):
                self.store.plan_session(
                    source_point=dict(type="run", runId="r65"), mode="readonly", role="HOST",
                    origin_prompt="Same thread collision",
                    candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
                )
        self.assertEqual(_git(self.repo, "for-each-ref", REF_PREFIX).stdout, refs_same_before)
        self.store.resolve_session(sess_owner["id"], outcome="cancelled", cleanup=True)

    def test_cycle2_round1_readonly_guard_optin_walk_external_save_pending_recovery_and_rmtree(self):
        import subprocess
        from retry import snapshots as snap_mod

        # C1: Readonly retry wraps raw code-editing prompt with explicit non-mutation dispatchPrompt.
        snap_ro = self.store.create_snapshot(
            label="ro-code", source_point=dict(type="run", runId="r70"), prompt="Edit app.py to fix bug",
        )
        sess_ro = self.store.plan_session(
            snapshot_id=snap_ro["id"], mode="readonly", role="HOST",
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        self.assertIn("READ-ONLY RETRY ON SHARED CHECKOUT", sess_ro["dispatchPrompt"])
        self.assertIn("Edit app.py to fix bug", sess_ro["dispatchPrompt"])
        self.assertEqual(sess_ro["prompt"], "Edit app.py to fix bug")
        # C8: Store rejects conflicting snapshot_id + source_point.
        with self.assertRaises(ValueError):
            self.store.plan_session(
                snapshot_id=snap_ro["id"], source_point=dict(type="run", runId="r70"), mode="readonly", role="HOST",
                candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
            )

        # C3: Main-repo create_snapshot does NOT call _find_nested_git_repos; candidate captures DO.
        with patch.object(snap_mod, "_find_nested_git_repos", side_effect=AssertionError("must not walk main repo")):
            snap_fast = self.store.create_snapshot(label="fast", source_point=dict(type="run", runId="r71"), prompt="Fast")
        self.assertTrue(snap_fast["gitRef"].startswith(REF_PREFIX))

        # C5: External editor save on duplicate-block file between backup capture and git apply aborts cleanly.
        dup_text = (
            "def first():\n    x = 1\n    y = 2\n    return x + y\n\n"
            "def second():\n    x = 1\n    y = 2\n    return x + y\n"
        )
        (self.repo / "dup2.py").write_text(dup_text, encoding="utf-8")
        _git(self.repo, "add", "dup2.py")
        _git(self.repo, "-c", "user.name=demo", "-c", "user.email=demo@local.invalid",
             "commit", "--no-gpg-sign", "-qm", "add dup2")
        snap_ext = self.store.create_snapshot(label="ext", source_point=dict(type="run", runId="r72"), prompt="Edit first")
        sess_ext = self.store.plan_session(
            snapshot_id=snap_ext["id"], mode="worktree", role="HOST",
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        wt_ext = Path(sess_ext["candidates"][0]["worktreePath"])
        (wt_ext / "dup2.py").write_text(dup_text.replace("x = 1", "x = 10", 1), encoding="utf-8")
        self.store.bind_candidate(sess_ext["id"], "c1", status="completed")
        real_create_snap = snap_mod.create_snapshot
        ext_saved = dup_text.replace("x = 1", "x = 99", 1)
        def editor_save_after_backup(repo, sid, message="t3-retry snapshot"):
            info = real_create_snap(repo, sid, message=message)
            # Simulate an external editor modifying block 1 right after pre-adopt backup is taken.
            (self.repo / "dup2.py").write_text(ext_saved, encoding="utf-8")
            return info
        status_before = _git(self.repo, "status", "--porcelain").stdout
        with patch.object(snap_mod, "create_snapshot", side_effect=editor_save_after_backup):
            with self.assertRaises(snap_mod.AdoptPreMutationError):
                self.store.resolve_session(sess_ext["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=False)
        # Block 2 MUST NOT be modified, editor's edit to block 1 preserved, and pendingResolution cleared!
        self.assertEqual((self.repo / "dup2.py").read_text(encoding="utf-8"), ext_saved)
        self.assertEqual(_git(self.repo, "status", "--porcelain").stdout, " M dup2.py\n")
        reloaded_ext = next(s for s in self.store.load()["sessions"] if s["id"] == sess_ext["id"])
        self.assertNotIn("pendingResolution", reloaded_ext)
        (self.repo / "dup2.py").write_text(dup_text, encoding="utf-8")
        self.assertEqual(_git(self.repo, "status", "--porcelain").stdout, status_before)

        # C7: Pre-mutation TimeoutExpired and OSError inside adopt_worktree roll back pendingResolution cleanly.
        for exc_obj in (subprocess.TimeoutExpired(cmd=["git"], timeout=30), OSError("temp dir full")):
            with patch.object(snap_mod, "create_snapshot", side_effect=exc_obj):
                with self.assertRaises(snap_mod.AdoptPreMutationError):
                    self.store.resolve_session(sess_ext["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=False)
            st_now = next(s for s in self.store.load()["sessions"] if s["id"] == sess_ext["id"])
            self.assertNotIn("pendingResolution", st_now)

        # C6 + C7: Interrupted pre-write pendingResolution where nested git repo appears blocks resume and allows cancel.
        raw_st = self.store.load()
        for s in raw_st["sessions"]:
            if s["id"] == sess_ext["id"]:
                s["pendingResolution"] = dict(
                    outcome="selected", winnerId="c1", adopt=True,
                    resultSha=s["candidates"][0]["resultSha"], backupId="preadopt-missing", recordMetrics=True,
                )
        self.store._write(raw_st)
        nested = wt_ext / "sneaky-repo"
        nested.mkdir()
        _git(nested, "init", "-q", "-b", "main")
        (nested / "x.txt").write_text("hi\n", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            self.store.resolve_session(sess_ext["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=True)
        # Parent checkout untouched, candidate worktree retained, and pendingResolution cleared so cancel works!
        self.assertEqual((self.repo / "dup2.py").read_text(encoding="utf-8"), dup_text)
        self.assertTrue(wt_ext.exists())
        cancelled = self.store.resolve_session(sess_ext["id"], outcome="cancelled", cleanup=True)
        self.assertEqual(cancelled["retainedWorktrees"], ["c1"])

        # C10: Failing shutil.rmtree retains worktreePath in session state and reports candidate in retainedWorktrees.
        snap_rm = self.store.create_snapshot(label="rm", source_point=dict(type="run", runId="r73"), prompt="Remove fail")
        sess_rm = self.store.plan_session(
            snapshot_id=snap_rm["id"], mode="worktree", role="HOST",
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        wt_rm = Path(sess_rm["candidates"][0]["worktreePath"])
        self.store.bind_candidate(sess_rm["id"], "c1", status="completed")
        self.store.resolve_session(sess_rm["id"], outcome="all_rejected", cleanup=False)
        real_git = snap_mod._git
        def fail_wt_remove(cwd, *args, **kwargs):
            if len(args) >= 2 and args[0] == "worktree" and args[1] == "remove":
                return subprocess.CompletedProcess(["git", *args], 1, "", "locked")
            return real_git(cwd, *args, **kwargs)
        with patch.object(snap_mod, "_git", side_effect=fail_wt_remove), \
                patch.object(snap_mod.shutil, "rmtree", side_effect=PermissionError("read-only")):
            res_rm = self.store.cleanup_session_worktrees(sess_rm["id"])
        self.assertEqual(res_rm["retainedWorktrees"], ["c1"])
        self.assertEqual(res_rm["cleanedWorktrees"], [])
        self.assertTrue(res_rm["session"]["candidates"][0]["worktreePath"])
        self.assertTrue(wt_rm.exists())
        # Retry cleanup once unlocked succeeds cleanly.
        res_rm2 = self.store.cleanup_session_worktrees(sess_rm["id"])
        self.assertEqual(res_rm2["cleanedWorktrees"], ["c1"])
        self.assertFalse(wt_rm.exists())

    def test_cycle2_round2_dir_to_file_mode_full_preimage_uncertain_pending_and_legacy_dispatch(self):
        from retry import snapshots as snap_mod
        from retry import store as store_mod

        # 1) C11: Directory-to-file replacement AND group-exec-only (0o650, Git 100644) file both adopt cleanly.
        (self.repo / "x").mkdir()
        (self.repo / "x" / "a.txt").write_text("inside dir\n", encoding="utf-8")
        (self.repo / "gexec.txt").write_text("v1\n", encoding="utf-8")
        _git(self.repo, "add", "x/a.txt", "gexec.txt")
        _git(self.repo, "-c", "user.name=demo", "-c", "user.email=demo@local.invalid",
             "commit", "--no-gpg-sign", "-qm", "add dir x and gexec")
        os.chmod(self.repo / "gexec.txt", 0o650)

        snap_c11 = self.store.create_snapshot(label="c11", source_point=dict(type="run", runId="r80"), prompt="Replace dir x and edit gexec")
        sess_c11 = self.store.plan_session(
            snapshot_id=snap_c11["id"], mode="worktree", role="HOST",
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        wt_c11 = Path(sess_c11["candidates"][0]["worktreePath"])
        (wt_c11 / "x" / "a.txt").unlink()
        (wt_c11 / "x").rmdir()
        (wt_c11 / "x").write_text("now a regular file\n", encoding="utf-8")
        (wt_c11 / "gexec.txt").write_text("v2\n", encoding="utf-8")
        self.store.bind_candidate(sess_c11["id"], "c1", status="completed")

        res_c11 = self.store.resolve_session(sess_c11["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=True)
        self.assertTrue(res_c11["adopted"]["applied"] and not res_c11["adopted"]["empty"])
        self.assertTrue((self.repo / "x").is_file() and not (self.repo / "x").is_dir())
        self.assertEqual((self.repo / "x").read_text(encoding="utf-8"), "now a regular file\n")
        self.assertEqual((self.repo / "gexec.txt").read_text(encoding="utf-8"), "v2\n")

        # 2) C5: External editor save to duplicate block 1 AFTER _verify_live_paths_unchanged fails atomically
        #    on BOTH direct apply and 3-way merged apply without hunk-shifting into block 2.
        dup_text = (
            "def first():\n    x = 1\n    y = 2\n    return x + y\n\n"
            "def second():\n    x = 1\n    y = 2\n    return x + y\n\n"
            "def tail():\n    return 0\n"
        )
        (self.repo / "dup_race.py").write_text(dup_text, encoding="utf-8")
        _git(self.repo, "add", "dup_race.py")
        _git(self.repo, "-c", "user.name=demo", "-c", "user.email=demo@local.invalid",
             "commit", "--no-gpg-sign", "-qm", "add dup_race")
        snap_c5 = self.store.create_snapshot(label="c5", source_point=dict(type="run", runId="r81"), prompt="Edit first block")
        sess_c5 = self.store.plan_session(
            snapshot_id=snap_c5["id"], mode="worktree", role="HOST",
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        wt_c5 = Path(sess_c5["candidates"][0]["worktreePath"])
        (wt_c5 / "dup_race.py").write_text(dup_text.replace("x = 1", "x = 10", 1), encoding="utf-8")
        self.store.bind_candidate(sess_c5["id"], "c1", status="completed")

        real_git_bytes = snap_mod._git_bytes
        for mode_label, pre_live_text in (
            ("direct", dup_text),
            ("three-way", dup_text.replace("return 0", "return 42")),
        ):
            (self.repo / "dup_race.py").write_text(pre_live_text, encoding="utf-8")
            ext_saved = pre_live_text.replace("x = 1", "x = 99", 1)
            injected = [False]

            def save_right_before_apply(cwd, *args, **kwargs):
                if not injected[0] and "apply" in args and "--index" in args:
                    injected[0] = True
                    (self.repo / "dup_race.py").write_text(ext_saved, encoding="utf-8")
                return real_git_bytes(cwd, *args, **kwargs)

            with patch.object(snap_mod, "_git_bytes", side_effect=save_right_before_apply):
                with self.assertRaises(snap_mod.AdoptPreMutationError, msg=mode_label):
                    self.store.resolve_session(sess_c5["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=False)
            # Block 2 MUST stay `x = 1` (never shifted into block 2), editor edit on block 1 preserved, index clean.
            actual = (self.repo / "dup_race.py").read_text(encoding="utf-8")
            self.assertEqual(actual, ext_saved, msg=mode_label)
            self.assertEqual(actual.count("x = 1\n"), 1, msg=mode_label)
            self.assertEqual(_git(self.repo, "diff", "--cached", "--name-only").stdout.strip(), "")
            st_c5 = next(s for s in self.store.load()["sessions"] if s["id"] == sess_c5["id"])
            self.assertNotIn("pendingResolution", st_c5, msg=mode_label)
        (self.repo / "dup_race.py").write_text(dup_text, encoding="utf-8")
        self.store.resolve_session(sess_c5["id"], outcome="cancelled", cleanup=True)

        # 3) C7: (a) Lock acquisition OSError clears pendingResolution on first attempt.
        (self.repo / "f1.txt").write_text("one\n", encoding="utf-8")
        (self.repo / "f2.txt").write_text("two\n", encoding="utf-8")
        _git(self.repo, "add", "f1.txt", "f2.txt")
        _git(self.repo, "-c", "user.name=demo", "-c", "user.email=demo@local.invalid",
             "commit", "--no-gpg-sign", "-qm", "add f1 f2")
        snap_c7 = self.store.create_snapshot(label="c7", source_point=dict(type="run", runId="r82"), prompt="Edit f1 and f2")
        sess_c7 = self.store.plan_session(
            snapshot_id=snap_c7["id"], mode="worktree", role="HOST",
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        wt_c7 = Path(sess_c7["candidates"][0]["worktreePath"])
        (wt_c7 / "f1.txt").write_text("one-cand\n", encoding="utf-8")
        (wt_c7 / "f2.txt").write_text("two-cand\n", encoding="utf-8")
        self.store.bind_candidate(sess_c7["id"], "c1", status="completed")

        with patch.object(snap_mod, "_checkout_adopt_lock", side_effect=OSError("lock busy")):
            with self.assertRaises(snap_mod.AdoptPreMutationError):
                self.store.resolve_session(sess_c7["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=False)
        st_lock = next(s for s in self.store.load()["sessions"] if s["id"] == sess_c7["id"])
        self.assertNotIn("pendingResolution", st_lock)

        # 3) C7: (b) Post-adopt _write crash + user edits ONE of two adopted files -> state is 'uncertain':
        #    cancel MUST be rejected, and resume hitting AdoptPreMutationError MUST preserve pendingResolution & backup ref.
        real_write = self.store._write
        def fail_final_c7(payload):
            if any(s["id"] == sess_c7["id"] and s.get("outcome") for s in payload["sessions"]):
                raise OSError("disk full after adopt")
            return real_write(payload)
        with patch.object(self.store, "_write", side_effect=fail_final_c7):
            with self.assertRaises(OSError):
                self.store.resolve_session(sess_c7["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=True)
        # Checkout now has both candidate edits; user edits f1.txt before resuming.
        self.assertEqual((self.repo / "f1.txt").read_text(encoding="utf-8"), "one-cand\n")
        self.assertEqual((self.repo / "f2.txt").read_text(encoding="utf-8"), "two-cand\n")
        (self.repo / "f1.txt").write_text("one-user-followup\n", encoding="utf-8")

        st_unc = next(s for s in self.store.load()["sessions"] if s["id"] == sess_c7["id"])
        orig_backup_ref = REF_PREFIX + st_unc["pendingResolution"]["backupId"]
        self.assertEqual(
            snap_mod.pending_adoption_state(self.repo, st_unc["pendingResolution"]["resultSha"], snap_c7["gitSha"], orig_backup_ref),
            "uncertain",
        )
        with self.assertRaises(ValueError):
            self.store.resolve_session(sess_c7["id"], outcome="cancelled", cleanup=True)
        self.assertTrue(wt_c7.exists())
        # Unconfirmed resume on 'uncertain' state MUST pause (RuntimeError) without calling adopt_worktree or clearing pendingResolution!
        with patch.object(store_mod, "adopt_worktree", side_effect=AssertionError("must not auto-apply on uncertain")):
            with self.assertRaises(RuntimeError):
                self.store.resolve_session(sess_c7["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=True)
        st_unc2 = next(s for s in self.store.load()["sessions"] if s["id"] == sess_c7["id"])
        self.assertIn("pendingResolution", st_unc2)
        self.assertEqual(st_unc2["pendingResolution"]["backupId"], st_unc["pendingResolution"]["backupId"])
        self.assertTrue(snap_mod.commit_exists(self.repo, orig_backup_ref))
        # Restoring f1.txt to adopted content returns state to 'landed' and resume finalizes cleanly WITHOUT calling adopt_worktree!
        (self.repo / "f1.txt").write_text("one-cand\n", encoding="utf-8")
        with patch.object(store_mod, "adopt_worktree", side_effect=AssertionError("landed resume must fast-path")):
            fin_c7 = self.store.resolve_session(sess_c7["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=True)
        self.assertEqual(fin_c7["session"]["outcome"], "selected")
        self.assertEqual(fin_c7["session"]["preAdoptRef"], orig_backup_ref)

        # 4) C1: Pre-upgrade persisted readonly session missing dispatchPrompt is hydrated on load() and bind_candidate().
        sess_old = self.store.plan_session(
            snapshot_id=snap_c7["id"], mode="readonly", role="HOST",
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        raw_old = self.store.load()
        for item in raw_old["sessions"]:
            if item["id"] == sess_old["id"]:
                item.pop("dispatchPrompt", None)
        self.store._write(raw_old)
        hydrated = next(s for s in self.store.load()["sessions"] if s["id"] == sess_old["id"])
        self.assertIn("READ-ONLY RETRY ON SHARED CHECKOUT", hydrated["dispatchPrompt"])
        self.assertIn("Edit f1 and f2", hydrated["dispatchPrompt"])
        receipt = self.store.bind_candidate(sess_old["id"], "c1", status="running")
        self.assertIn("READ-ONLY RETRY ON SHARED CHECKOUT", receipt["dispatchPrompt"])
        self.assertIn("Edit f1 and f2", receipt["dispatchPrompt"])
        self.store.bind_candidate(sess_old["id"], "c1", status="cancelled")
        self.store.resolve_session(sess_old["id"], outcome="cancelled")

    def test_cycle2_round3_step_back_matrix(self):
        import shutil
        import subprocess
        from retry import snapshots as snap_mod
        from retry import store as store_mod

        def preadopt_refs():
            return sorted(
                r for r in _git(self.repo, "for-each-ref", "--format=%(refname)", f"{REF_PREFIX}preadopt-*").stdout.splitlines()
                if r.strip()
            )

        # 1) C12 (P0): Mid-write failure (2nd target in read-only dir 0o555) rolls back 1st file cleanly on BOTH direct & 3-way paths!
        (self.repo / "a_file.txt").write_text("a1\na2\na3\na4\na5\n", encoding="utf-8")
        ro_dir = self.repo / "ro_dir"
        ro_dir.mkdir()
        (ro_dir / "b_file.txt").write_text("b1\n", encoding="utf-8")
        _git(self.repo, "add", "a_file.txt", "ro_dir/b_file.txt")
        _git(self.repo, "-c", "user.name=demo", "-c", "user.email=demo@local.invalid",
             "commit", "--no-gpg-sign", "-qm", "add a_file and ro_dir/b_file")

        snap_p0 = self.store.create_snapshot(label="p0", source_point=dict(type="run", runId="r90"), prompt="Edit a and b")
        sess_p0 = self.store.plan_session(
            snapshot_id=snap_p0["id"], mode="worktree", role="HOST",
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        wt_p0 = Path(sess_p0["candidates"][0]["worktreePath"])
        (wt_p0 / "a_file.txt").write_text("A1-cand\na2\na3\na4\na5\n", encoding="utf-8")
        (wt_p0 / "ro_dir" / "b_file.txt").write_text("b2-cand\n", encoding="utf-8")
        self.store.bind_candidate(sess_p0["id"], "c1", status="completed")

        for mode_label, live_a in (
            ("direct", "a1\na2\na3\na4\na5\n"),
            ("three-way", "a1\na2\na3\na4\nA5-live\n"),
        ):
            (self.repo / "a_file.txt").write_text(live_a, encoding="utf-8")
            index_before = (self.repo / ".git" / "index").read_bytes()
            refs_before = preadopt_refs()
            ro_dir.chmod(0o555)
            try:
                with self.assertRaises(snap_mod.AdoptPreMutationError, msg=mode_label):
                    self.store.resolve_session(sess_p0["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=False)
            finally:
                ro_dir.chmod(0o755)
            self.assertEqual((self.repo / "a_file.txt").read_text(encoding="utf-8"), live_a, msg=mode_label)
            self.assertEqual((ro_dir / "b_file.txt").read_text(encoding="utf-8"), "b1\n", msg=mode_label)
            self.assertEqual((self.repo / ".git" / "index").read_bytes(), index_before, msg=mode_label)
            self.assertEqual(preadopt_refs(), refs_before, msg=mode_label)
            st_p0 = next(s for s in self.store.load()["sessions"] if s["id"] == sess_p0["id"])
            self.assertNotIn("pendingResolution", st_p0, msg=mode_label)
        (self.repo / "a_file.txt").write_text("a1\na2\na3\na4\na5\n", encoding="utf-8")
        self.store.resolve_session(sess_p0["id"], outcome="cancelled", cleanup=True)

        # 2) C11 (P1): Global core.autocrlf=true, repo core.filemode=false (100755 with 0o644 on disk), and macOS case-only rename!
        (self.repo / "crlf_f.txt").write_bytes(b"k = 1\r\nv = 2\r\n")
        (self.repo / "exec_fm.sh").write_text("echo v1\n", encoding="utf-8")
        os.chmod(self.repo / "exec_fm.sh", 0o755)
        (self.repo / "readme_case.md").write_text("lower\n", encoding="utf-8")
        _git(self.repo, "add", "crlf_f.txt", "exec_fm.sh", "readme_case.md")
        _git(self.repo, "-c", "user.name=demo", "-c", "user.email=demo@local.invalid",
             "commit", "--no-gpg-sign", "-qm", "add c11 matrix files")

        gcfg = self.home / "c11.gitconfig"
        gcfg.write_text("[core]\n\tautocrlf = true\n[apply]\n\tignoreWhitespace = change\n", encoding="utf-8")
        _git(self.repo, "config", "core.filemode", "false")
        os.chmod(self.repo / "exec_fm.sh", 0o644)
        with patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(gcfg)}):
            snap_m = self.store.create_snapshot(label="c11m", source_point=dict(type="run", runId="r91"), prompt="C11 matrix")
            sess_m = self.store.plan_session(
                snapshot_id=snap_m["id"], mode="worktree", role="HOST",
                candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
            )
            wt_m = Path(sess_m["candidates"][0]["worktreePath"])
            (wt_m / "crlf_f.txt").write_bytes(b"k = 99\r\nv = 2\r\n")
            (wt_m / "exec_fm.sh").write_text("echo v2\n", encoding="utf-8")
            _git(wt_m, "mv", "readme_case.md", "README_CASE.md")
            (wt_m / "README_CASE.md").write_text("UPPER\n", encoding="utf-8")
            self.store.bind_candidate(sess_m["id"], "c1", status="completed")

            idx_before = (self.repo / ".git" / "index").read_bytes()
            res_m = self.store.resolve_session(sess_m["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=True)
            self.assertTrue(res_m["adopted"]["applied"] and not res_m["adopted"]["empty"])
            self.assertEqual((self.repo / "crlf_f.txt").read_bytes(), b"k = 99\r\nv = 2\r\n")
            self.assertEqual((self.repo / "exec_fm.sh").read_text(encoding="utf-8"), "echo v2\n")
            self.assertIn("README_CASE.md", os.listdir(self.repo))
            self.assertEqual((self.repo / "README_CASE.md").read_text(encoding="utf-8"), "UPPER\n")
            self.assertEqual((self.repo / ".git" / "index").read_bytes(), idx_before)
        _git(self.repo, "config", "--unset", "core.filemode")

        # 3) C5 (P2): Mode-only patch + racy external content edit, AND whitespace-only edit under apply.ignoreWhitespace=change!
        (self.repo / "mode_only.sh").write_text("echo 1\n", encoding="utf-8")
        (self.repo / "ws_file.py").write_text("a = 1\nb = 2\n", encoding="utf-8")
        _git(self.repo, "add", "mode_only.sh", "ws_file.py")
        _git(self.repo, "-c", "user.name=demo", "-c", "user.email=demo@local.invalid",
             "commit", "--no-gpg-sign", "-qm", "add mode_only and ws_file")
        snap_c5b = self.store.create_snapshot(label="c5b", source_point=dict(type="run", runId="r92"), prompt="Mode and ws")
        sess_c5b = self.store.plan_session(
            snapshot_id=snap_c5b["id"], mode="worktree", role="HOST",
            candidates=[
                dict(provider="codex", model="gpt-6.2-sol", effort="high"),
                dict(provider="claudeAgent", model="claude-opus-5-5", effort="high"),
            ],
        )
        wt_mo = Path(sess_c5b["candidates"][0]["worktreePath"])
        wt_ws = Path(sess_c5b["candidates"][1]["worktreePath"])
        os.chmod(wt_mo / "mode_only.sh", 0o755)
        (wt_ws / "ws_file.py").write_text("a = 10\nb = 2\n", encoding="utf-8")
        self.store.bind_candidate(sess_c5b["id"], "c1", status="completed")
        self.store.bind_candidate(sess_c5b["id"], "c2", status="completed")

        real_gb = snap_mod._git_bytes
        fired_mo = [False]
        def edit_mode_only_before_apply(cwd, *args, **kwargs):
            if not fired_mo[0] and "apply" in args and "--index" in args:
                fired_mo[0] = True
                (self.repo / "mode_only.sh").write_text("echo 9\n", encoding="utf-8")
            return real_gb(cwd, *args, **kwargs)
        with patch.object(snap_mod, "_git_bytes", side_effect=edit_mode_only_before_apply):
            with self.assertRaises(snap_mod.AdoptPreMutationError):
                self.store.resolve_session(sess_c5b["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=False)
        self.assertEqual((self.repo / "mode_only.sh").read_text(encoding="utf-8"), "echo 9\n")
        self.assertFalse(bool(os.stat(self.repo / "mode_only.sh").st_mode & 0o100))

        fired_ws = [False]
        def edit_ws_before_apply(cwd, *args, **kwargs):
            if not fired_ws[0] and "apply" in args and "--index" in args:
                fired_ws[0] = True
                (self.repo / "ws_file.py").write_text("a  =  1\nb = 2\n", encoding="utf-8")
            return real_gb(cwd, *args, **kwargs)
        with patch.dict(os.environ, {"GIT_CONFIG_GLOBAL": str(gcfg)}), \
                patch.object(snap_mod, "_git_bytes", side_effect=edit_ws_before_apply):
            with self.assertRaises(snap_mod.AdoptPreMutationError):
                self.store.resolve_session(sess_c5b["id"], outcome="selected", winner_id="c2", adopt=True, cleanup=False)
        self.assertEqual((self.repo / "ws_file.py").read_text(encoding="utf-8"), "a  =  1\nb = 2\n")
        self.store.resolve_session(sess_c5b["id"], outcome="cancelled", cleanup=True)

        # 3b) C5 (P2): Simulated mid-write ENOENT ('unable to create file ... No such file or directory') is NOT AdoptPreMutationError!
        self.assertFalse(snap_mod._is_git_apply_check_phase_error("error: unable to create file a/b: No such file or directory"))
        self.assertTrue(snap_mod._is_git_apply_check_phase_error("error: foo.py: does not match index"))

        # 4) C7 (P2): Post-adopt crash + user REVERTS one adopted file -> uncertain pauses auto-write; confirm_pending='finalize' & 'abandon'!
        (self.repo / "u1.txt").write_text("u1-base\n", encoding="utf-8")
        (self.repo / "u2.txt").write_text("u2-base\n", encoding="utf-8")
        _git(self.repo, "add", "u1.txt", "u2.txt")
        _git(self.repo, "-c", "user.name=demo", "-c", "user.email=demo@local.invalid",
             "commit", "--no-gpg-sign", "-qm", "add u1 u2")
        snap_u = self.store.create_snapshot(label="u", source_point=dict(type="run", runId="r93"), prompt="Edit u1 u2")
        for action in ("finalize", "abandon"):
            (self.repo / "u1.txt").write_text("u1-base\n", encoding="utf-8")
            (self.repo / "u2.txt").write_text("u2-base\n", encoding="utf-8")
            sess_u = self.store.plan_session(
                snapshot_id=snap_u["id"], mode="worktree", role="HOST",
                candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
            )
            wt_u = Path(sess_u["candidates"][0]["worktreePath"])
            (wt_u / "u1.txt").write_text("u1-cand\n", encoding="utf-8")
            (wt_u / "u2.txt").write_text("u2-cand\n", encoding="utf-8")
            self.store.bind_candidate(sess_u["id"], "c1", status="completed")
            real_write = self.store._write
            def crash_final(payload):
                if any(s["id"] == sess_u["id"] and s.get("outcome") for s in payload["sessions"]):
                    raise OSError("disk full")
                return real_write(payload)
            with patch.object(self.store, "_write", side_effect=crash_final):
                with self.assertRaises(OSError):
                    self.store.resolve_session(sess_u["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=True)
            # User manually reverts u1.txt back to base while keeping u2.txt!
            (self.repo / "u1.txt").write_text("u1-base\n", encoding="utf-8")
            st_u = next(s for s in self.store.load()["sessions"] if s["id"] == sess_u["id"])
            bref = REF_PREFIX + st_u["pendingResolution"]["backupId"]
            # Normal retry MUST refuse AND MUST NOT overwrite user's reverted u1.txt!
            with self.assertRaises(RuntimeError):
                self.store.resolve_session(sess_u["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=True)
            self.assertEqual((self.repo / "u1.txt").read_text(encoding="utf-8"), "u1-base\n")
            self.assertEqual((self.repo / "u2.txt").read_text(encoding="utf-8"), "u2-cand\n")
            if action == "finalize":
                fin_u = self.store.resolve_session(
                    sess_u["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=True, confirm_pending="finalize",
                )
                self.assertEqual(fin_u["session"]["outcome"], "selected")
                self.assertEqual(fin_u["session"]["preAdoptRef"], bref)
                self.assertEqual((self.repo / "u1.txt").read_text(encoding="utf-8"), "u1-base\n")
            else:
                ab_u = self.store.resolve_session(
                    sess_u["id"], outcome="cancelled", cleanup=True, confirm_pending="abandon",
                )
                self.assertEqual(ab_u["session"]["outcome"], "cancelled")
                self.assertEqual(ab_u["session"]["preAdoptRef"], bref)
                self.assertTrue(snap_mod.commit_exists(self.repo, bref))

        # 4b) C7 (P2): Unwritten rollback after transient snapshotError never persists stale snapshotError!
        sess_se = self.store.plan_session(
            snapshot_id=snap_u["id"], mode="worktree", role="HOST",
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        wt_se = Path(sess_se["candidates"][0]["worktreePath"])
        (wt_se / "u1.txt").write_text("u1-pinned\n", encoding="utf-8")
        self.store.bind_candidate(sess_se["id"], "c1", status="completed")
        # Pin resultSha first via snapshot, then simulate unwritten pendingResolution + nested git repo appearing.
        data_se = self.store.load()
        for s in data_se["sessions"]:
            if s["id"] == sess_se["id"]:
                self.store._snapshot_candidate_worktree(s["id"], s["candidates"][0], base_sha=snap_u["gitSha"])
                s["pendingResolution"] = dict(
                    outcome="selected", winnerId="c1", adopt=True,
                    resultSha=s["candidates"][0]["resultSha"], backupId="preadopt-none", recordMetrics=True,
                )
        self.store._write(data_se)
        snk = wt_se / "tmp-nested"
        snk.mkdir(); _git(snk, "init", "-q", "-b", "main")
        with self.assertRaises(RuntimeError):
            self.store.resolve_session(sess_se["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=False)
        reloaded_se = next(s for s in self.store.load()["sessions"] if s["id"] == sess_se["id"])
        self.assertNotIn("pendingResolution", reloaded_se)
        self.assertNotIn("snapshotError", reloaded_se["candidates"][0])
        shutil.rmtree(wt_se)
        res_se = self.store.resolve_session(sess_se["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=True)
        self.assertTrue(res_se["adopted"]["applied"])

        # 5) C6 (P2): Unified remove_worktree guard protects nested Git repos on post-checkout failure AND batch rollback!
        hook = self.repo / ".git" / "hooks" / "post-checkout"
        hook.write_text("#!/bin/sh\nmkdir -p nested_hook\ngit -C nested_hook init -q -b main\nexit 1\n", encoding="utf-8")
        hook.chmod(0o755)
        try:
            with self.assertRaises(RuntimeError) as ctx_h:
                self.store.plan_session(
                    snapshot_id=snap_u["id"], mode="worktree", role="HOST",
                    candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
                )
        finally:
            hook.unlink(missing_ok=True)
        self.assertIn("nested git repo", str(ctx_h.exception).lower())
        wt_root = self.repo / ".git" / "t3-retry-worktrees"
        retained_dirs = list(wt_root.glob("*/c1/nested_hook/.git"))
        self.assertEqual(len(retained_dirs), 1)
        # Clean up test's retained nested worktree explicitly with allow_nested_git=True.
        snap_mod.remove_worktree(self.repo, str(retained_dirs[0].parent.parent), allow_nested_git=True)

        # Batch rollback: candidate 1 created with nested repo, candidate 2 fails -> candidate 1 retained & reported!
        real_create_wt = store_mod.create_candidate_worktree
        calls = [0]
        def c1_nested_c2_fail(repo, sha, sid, cid):
            calls[0] += 1
            if calls[0] == 1:
                wt = Path(real_create_wt(repo, sha, sid, cid))
                n = wt / "batch_nested"
                n.mkdir(); _git(n, "init", "-q", "-b", "main")
                return str(wt)
            raise RuntimeError("boom on c2")
        with patch.object(store_mod, "create_candidate_worktree", side_effect=c1_nested_c2_fail):
            with self.assertRaises(RuntimeError) as ctx_b:
                self.store.plan_session(
                    snapshot_id=snap_u["id"], mode="worktree", role="HOST",
                    candidates=[
                        dict(provider="codex", model="gpt-6.2-sol", effort="high"),
                        dict(provider="claudeAgent", model="claude-opus-5-5", effort="high"),
                    ],
                )
        self.assertIn("retained worktree(s) with nested git repo(s)", str(ctx_b.exception))
        retained_b = list(wt_root.glob("*/c1/batch_nested/.git"))
        self.assertEqual(len(retained_b), 1)
        snap_mod.remove_worktree(self.repo, str(retained_b[0].parent.parent), allow_nested_git=True)

    def test_cycle2_round4_per_path_0600_rollback_unicode_case_write_started_and_uninit_gitlink(self):
        import stat
        from retry import snapshots as snap_mod
        from retry import store as store_mod

        # 1) C12 (P0): Mid-write failure with concurrent unrelated save rolls back ONLY target files (both written-before-fail & unlinked-before-fail) AND restores 0o600 mode (direct & 3-way)!
        (self.repo / "a_secret_0600.txt").write_text("a1\na2\na3\na4\na5\n", encoding="utf-8")
        (self.repo / "secret_0600.txt").write_text("s1\ns2\ns3\ns4\ns5\n", encoding="utf-8")
        (self.repo / "unrelated_note.txt").write_text("orig-unrelated\n", encoding="utf-8")
        ro_d = self.repo / "ro_r4"
        ro_d.mkdir()
        (ro_d / "blocked.txt").write_text("b0\n", encoding="utf-8")
        _git(self.repo, "add", "a_secret_0600.txt", "secret_0600.txt", "unrelated_note.txt", "ro_r4/blocked.txt")
        _git(self.repo, "-c", "user.name=demo", "-c", "user.email=demo@local.invalid",
             "commit", "--no-gpg-sign", "-qm", "add r4 c12 files")
        os.chmod(self.repo / "a_secret_0600.txt", 0o600)
        os.chmod(self.repo / "secret_0600.txt", 0o600)

        snap_r4 = self.store.create_snapshot(label="r4c12", source_point=dict(type="run", runId="r100"), prompt="Edit secrets and blocked")
        sess_r4 = self.store.plan_session(
            snapshot_id=snap_r4["id"], mode="worktree", role="HOST",
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        wt_r4 = Path(sess_r4["candidates"][0]["worktreePath"])
        (wt_r4 / "a_secret_0600.txt").write_text("A1-cand\na2\na3\na4\na5\n", encoding="utf-8")
        (wt_r4 / "secret_0600.txt").write_text("S1-cand\ns2\ns3\ns4\ns5\n", encoding="utf-8")
        (wt_r4 / "ro_r4" / "blocked.txt").write_text("b1-cand\n", encoding="utf-8")
        self.store.bind_candidate(sess_r4["id"], "c1", status="completed")

        real_run_apply = snap_mod._run_temp_index_apply
        for mode_label, live_a, live_sec in (
            ("direct", "a1\na2\na3\na4\na5\n", "s1\ns2\ns3\ns4\ns5\n"),
            ("three-way", "a1\na2\na3\na4\nA5-live\n", "s1\ns2\ns3\ns4\nS5-live\n"),
        ):
            (self.repo / "a_secret_0600.txt").write_text(live_a, encoding="utf-8")
            (self.repo / "secret_0600.txt").write_text(live_sec, encoding="utf-8")
            os.chmod(self.repo / "a_secret_0600.txt", 0o600)
            os.chmod(self.repo / "secret_0600.txt", 0o600)
            (self.repo / "unrelated_note.txt").write_text("orig-unrelated\n", encoding="utf-8")
            idx_before = (self.repo / ".git" / "index").read_bytes()
            fired = [False]
            def apply_with_concurrent_unrelated_save(top, from_sha, to_tree, delta_raw):
                res = real_run_apply(top, from_sha, to_tree, delta_raw)
                if not fired[0] and not res[0]:
                    fired[0] = True
                    (self.repo / "unrelated_note.txt").write_text("user-saved-concurrently\n", encoding="utf-8")
                return res
            ro_d.chmod(0o555)
            try:
                with patch.object(snap_mod, "_run_temp_index_apply", side_effect=apply_with_concurrent_unrelated_save):
                    with self.assertRaises(snap_mod.AdoptPreMutationError, msg=mode_label):
                        self.store.resolve_session(sess_r4["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=False)
            finally:
                ro_d.chmod(0o755)
            self.assertEqual((self.repo / "a_secret_0600.txt").read_text(encoding="utf-8"), live_a, msg=mode_label)
            self.assertEqual(stat.S_IMODE(os.lstat(self.repo / "a_secret_0600.txt").st_mode), 0o600, msg=mode_label)
            self.assertEqual((self.repo / "secret_0600.txt").read_text(encoding="utf-8"), live_sec, msg=mode_label)
            self.assertEqual(stat.S_IMODE(os.lstat(self.repo / "secret_0600.txt").st_mode), 0o600, msg=mode_label)
            self.assertEqual((ro_d / "blocked.txt").read_text(encoding="utf-8"), "b0\n", msg=mode_label)
            self.assertEqual((self.repo / "unrelated_note.txt").read_text(encoding="utf-8"), "user-saved-concurrently\n", msg=mode_label)
            self.assertEqual((self.repo / ".git" / "index").read_bytes(), idx_before, msg=mode_label)
        (self.repo / "a_secret_0600.txt").write_text("a1\na2\na3\na4\na5\n", encoding="utf-8")
        (self.repo / "secret_0600.txt").write_text("s1\ns2\ns3\ns4\ns5\n", encoding="utf-8")
        (self.repo / "unrelated_note.txt").write_text("orig-unrelated\n", encoding="utf-8")
        self.store.resolve_session(sess_r4["id"], outcome="cancelled", cleanup=True)

        # 2) C11 (P1): Unicode case-only rename é.txt -> É.txt on case-insensitive APFS adopts cleanly!
        (self.repo / "é.txt").write_text("lower-accent\n", encoding="utf-8")
        _git(self.repo, "add", "é.txt")
        _git(self.repo, "-c", "user.name=demo", "-c", "user.email=demo@local.invalid",
             "commit", "--no-gpg-sign", "-qm", "add unicode é.txt")
        snap_uni = self.store.create_snapshot(label="uni", source_point=dict(type="run", runId="r101"), prompt="Rename é to É")
        sess_uni = self.store.plan_session(
            snapshot_id=snap_uni["id"], mode="worktree", role="HOST",
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        wt_uni = Path(sess_uni["candidates"][0]["worktreePath"])
        _git(wt_uni, "mv", "é.txt", "tmp_accent.txt")
        _git(wt_uni, "mv", "tmp_accent.txt", "É.txt")
        (wt_uni / "É.txt").write_text("UPPER-ACCENT\n", encoding="utf-8")
        self.store.bind_candidate(sess_uni["id"], "c1", status="completed")
        idx_before_uni = (self.repo / ".git" / "index").read_bytes()
        res_uni = self.store.resolve_session(sess_uni["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=True)
        self.assertTrue(res_uni["adopted"]["applied"] and not res_uni["adopted"]["empty"])
        import unicodedata
        names_nfc = [unicodedata.normalize("NFC", n) for n in os.listdir(self.repo)]
        self.assertIn("É.txt", names_nfc)
        self.assertEqual((self.repo / "É.txt").read_text(encoding="utf-8"), "UPPER-ACCENT\n")
        self.assertEqual((self.repo / ".git" / "index").read_bytes(), idx_before_uni)

        # 3) C7 (P2): (a) Post-write crash + user reverts ALL adopted files -> writeStarted=True makes state 'uncertain' (blocks auto re-write)!
        (self.repo / "rev1.txt").write_text("r1-orig\n", encoding="utf-8")
        _git(self.repo, "add", "rev1.txt")
        _git(self.repo, "-c", "user.name=demo", "-c", "user.email=demo@local.invalid",
             "commit", "--no-gpg-sign", "-qm", "add rev1")
        snap_ws = self.store.create_snapshot(label="ws", source_point=dict(type="run", runId="r102"), prompt="Edit rev1")
        sess_ws = self.store.plan_session(
            snapshot_id=snap_ws["id"], mode="worktree", role="HOST",
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        wt_ws = Path(sess_ws["candidates"][0]["worktreePath"])
        (wt_ws / "rev1.txt").write_text("r1-cand\n", encoding="utf-8")
        self.store.bind_candidate(sess_ws["id"], "c1", status="completed")
        real_w = self.store._write
        def crash_final_ws(payload):
            if any(s["id"] == sess_ws["id"] and s.get("outcome") for s in payload["sessions"]):
                raise OSError("disk full after adopt")
            return real_w(payload)
        with patch.object(self.store, "_write", side_effect=crash_final_ws):
            with self.assertRaises(OSError):
                self.store.resolve_session(sess_ws["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=True)
        # User reverts rev1.txt 100% back to original content!
        (self.repo / "rev1.txt").write_text("r1-orig\n", encoding="utf-8")
        with self.assertRaises(RuntimeError):
            self.store.resolve_session(sess_ws["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=True)
        # Reverted file MUST NOT be overwritten!
        self.assertEqual((self.repo / "rev1.txt").read_text(encoding="utf-8"), "r1-orig\n")
        ab_ws = self.store.resolve_session(sess_ws["id"], outcome="cancelled", cleanup=True, confirm_pending="abandon")
        self.assertEqual(ab_ws["session"]["outcome"], "cancelled")
        self.assertTrue(ab_ws["session"]["preAdoptRef"].startswith(REF_PREFIX))

        # 3) C7 (P2): (b) Crash AFTER backup created, BEFORE write phase (writeStarted=False) -> confirm_pending='finalize' REJECTED!
        sess_pre = self.store.plan_session(
            snapshot_id=snap_ws["id"], mode="worktree", role="HOST",
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        wt_pre = Path(sess_pre["candidates"][0]["worktreePath"])
        (wt_pre / "rev1.txt").write_text("r1-pre\n", encoding="utf-8")
        self.store.bind_candidate(sess_pre["id"], "c1", status="completed")
        pre_bid = "preadopt-prewrite1"
        snap_mod.create_snapshot(self.repo, pre_bid, message="pre-write backup")
        d_pre = self.store.load()
        for s in d_pre["sessions"]:
            if s["id"] == sess_pre["id"]:
                self.store._snapshot_candidate_worktree(s["id"], s["candidates"][0], base_sha=snap_ws["gitSha"])
                s["pendingResolution"] = dict(
                    outcome="selected", winnerId="c1", adopt=True,
                    resultSha=s["candidates"][0]["resultSha"], backupId=pre_bid,
                    recordMetrics=True, writeStarted=False,
                )
        self.store._write(d_pre)
        with self.assertRaises(ValueError):
            self.store.resolve_session(sess_pre["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=True, confirm_pending="finalize")
        self.assertTrue(wt_pre.exists())
        self.assertEqual((self.repo / "rev1.txt").read_text(encoding="utf-8"), "r1-orig\n")
        self.store.resolve_session(sess_pre["id"], outcome="cancelled", cleanup=True)

        # 4) C6 (P2): Uninitialized 160000 gitlink committed by failing post-checkout hook & batch rollback retains candidate worktree!
        dummy_sha = _git(self.repo, "rev-parse", "HEAD").stdout.strip()
        hook = self.repo / ".git" / "hooks" / "post-checkout"
        hook.write_text(
            f"#!/bin/sh\ngit update-index --add --cacheinfo 160000,{dummy_sha},uninit_sub\n"
            f"git -c user.name=d -c user.email=d@local.invalid commit --no-gpg-sign -qm add-gl\nexit 1\n",
            encoding="utf-8",
        )
        hook.chmod(0o755)
        try:
            with self.assertRaises(RuntimeError) as ctx_gl:
                self.store.plan_session(
                    snapshot_id=snap_ws["id"], mode="worktree", role="HOST",
                    candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
                )
        finally:
            hook.unlink(missing_ok=True)
        self.assertIn("uninit_sub", str(ctx_gl.exception))
        wt_root = self.repo / ".git" / "t3-retry-worktrees"
        retained_gl = [p for p in wt_root.glob("*/c1") if p.is_dir()]
        self.assertEqual(len(retained_gl), 1)
        snap_mod.remove_worktree(self.repo, str(retained_gl[0]), allow_nested_git=True)

        # Batch rollback with uninitialized gitlink on c1 when c2 fails -> c1 retained & reported!
        real_create_wt = store_mod.create_candidate_worktree
        calls = [0]
        def c1_gl_c2_fail(repo, sha, sid, cid):
            calls[0] += 1
            if calls[0] == 1:
                wt = Path(real_create_wt(repo, sha, sid, cid))
                _git(wt, "update-index", "--add", "--cacheinfo", f"160000,{dummy_sha},batch_uninit_sub")
                return str(wt)
            raise RuntimeError("boom on c2")
        with patch.object(store_mod, "create_candidate_worktree", side_effect=c1_gl_c2_fail):
            with self.assertRaises(RuntimeError) as ctx_bgl:
                self.store.plan_session(
                    snapshot_id=snap_ws["id"], mode="worktree", role="HOST",
                    candidates=[
                        dict(provider="codex", model="gpt-6.2-sol", effort="high"),
                        dict(provider="claudeAgent", model="claude-opus-5-5", effort="high"),
                    ],
                )
        self.assertIn("retained worktree(s) with nested git repo(s)", str(ctx_bgl.exception))
        retained_bgl = [p for p in wt_root.glob("*/c1") if p.is_dir()]
        self.assertEqual(len(retained_bgl), 1)
        snap_mod.remove_worktree(self.repo, str(retained_bgl[0]), allow_nested_git=True)

    def test_cycle2_round5_raw_rollback_tristate_pending_and_unified_gitlink(self):
        import stat
        from retry import snapshots as snap_mod

        # 1) C12: Raw disk rollback preserves force-staged ignored file, core.filemode=false mode, and CRLF under core.autocrlf=input!
        (self.repo / ".gitignore").write_text("ignored_tracked.txt\n", encoding="utf-8")
        (self.repo / "ignored_tracked.txt").write_text("ign-v1\n", encoding="utf-8")
        (self.repo / "fm_mode.sh").write_text("echo 1\n", encoding="utf-8")
        (self.repo / "crlf_in.txt").write_bytes(b"line1\r\nline2\r\n")
        ro5 = self.repo / "z_ro5"
        ro5.mkdir()
        (ro5 / "blocked.txt").write_text("b0\n", encoding="utf-8")
        _git(self.repo, "add", ".gitignore", "fm_mode.sh", "crlf_in.txt", "z_ro5/blocked.txt")
        _git(self.repo, "add", "-f", "ignored_tracked.txt")
        _git(self.repo, "-c", "user.name=demo", "-c", "user.email=demo@local.invalid",
             "commit", "--no-gpg-sign", "-qm", "add r5 files")
        _git(self.repo, "config", "core.filemode", "false")
        _git(self.repo, "config", "core.autocrlf", "input")
        # Ensure disk file retains CRLF bytes even under core.autocrlf=input.
        (self.repo / "crlf_in.txt").write_bytes(b"line1\r\nline2\r\n")
        os.chmod(self.repo / "fm_mode.sh", 0o644)

        snap_r5 = self.store.create_snapshot(label="r5", source_point=dict(type="run", runId="r110"), prompt="R5 rollback")
        sess_r5 = self.store.plan_session(
            snapshot_id=snap_r5["id"], mode="worktree", role="HOST",
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        wt_r5 = Path(sess_r5["candidates"][0]["worktreePath"])
        (wt_r5 / "ignored_tracked.txt").write_text("ign-cand\n", encoding="utf-8")
        (wt_r5 / "fm_mode.sh").write_text("echo 2\n", encoding="utf-8")
        os.chmod(wt_r5 / "fm_mode.sh", 0o755)
        _git(wt_r5, "update-index", "--chmod=+x", "fm_mode.sh")
        (wt_r5 / "crlf_in.txt").write_bytes(b"line1-cand\r\nline2\r\n")
        (wt_r5 / "z_ro5" / "blocked.txt").write_text("b1-cand\n", encoding="utf-8")
        self.store.bind_candidate(sess_r5["id"], "c1", status="completed")

        idx_before = (self.repo / ".git" / "index").read_bytes()
        ro5.chmod(0o555)
        try:
            with self.assertRaises(snap_mod.AdoptPreMutationError):
                self.store.resolve_session(sess_r5["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=False)
        finally:
            ro5.chmod(0o755)
        self.assertEqual((self.repo / "ignored_tracked.txt").read_text(encoding="utf-8"), "ign-v1\n")
        self.assertEqual((self.repo / "fm_mode.sh").read_text(encoding="utf-8"), "echo 1\n")
        self.assertEqual(stat.S_IMODE(os.lstat(self.repo / "fm_mode.sh").st_mode), 0o644)
        self.assertEqual((self.repo / "crlf_in.txt").read_bytes(), b"line1\r\nline2\r\n")
        self.assertEqual((self.repo / ".git" / "index").read_bytes(), idx_before)
        _git(self.repo, "config", "--unset", "core.filemode")
        _git(self.repo, "config", "--unset", "core.autocrlf")
        self.store.resolve_session(sess_r5["id"], outcome="cancelled", cleanup=True)

        # 2) C7: (a) writeStarted=False + unrelated edit STILL refuses finalize; (b) legacy missing writeStarted + backup + tree==backup is 'uncertain'.
        sess_t = self.store.plan_session(
            snapshot_id=snap_r5["id"], mode="worktree", role="HOST",
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        wt_t = Path(sess_t["candidates"][0]["worktreePath"])
        (wt_t / "fm_mode.sh").write_text("echo cand\n", encoding="utf-8")
        self.store.bind_candidate(sess_t["id"], "c1", status="completed")
        b_id = "preadopt-r5tristate"
        snap_mod.create_snapshot(self.repo, b_id, message="r5 pre-write")
        d_t = self.store.load()
        for s in d_t["sessions"]:
            if s["id"] == sess_t["id"]:
                self.store._snapshot_candidate_worktree(s["id"], s["candidates"][0], base_sha=snap_r5["gitSha"])
                s["pendingResolution"] = dict(
                    outcome="selected", winnerId="c1", adopt=True,
                    resultSha=s["candidates"][0]["resultSha"], backupId=b_id,
                    recordMetrics=True, writeStarted=False,
                )
        self.store._write(d_t)
        # Save an unrelated file -> writeStarted=False MUST still classify as unwritten and refuse finalize!
        (self.repo / "unrelated_r5.txt").write_text("unrelated\n", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.store.resolve_session(sess_t["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=True, confirm_pending="finalize")
        (self.repo / "unrelated_r5.txt").unlink()
        # Now drop writeStarted key to simulate legacy pendingResolution with existing backup and tree == backup -> 'uncertain'!
        d_leg = self.store.load()
        for s in d_leg["sessions"]:
            if s["id"] == sess_t["id"]:
                s["pendingResolution"].pop("writeStarted", None)
        self.store._write(d_leg)
        with self.assertRaises(RuntimeError):
            self.store.resolve_session(sess_t["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=True)
        self.store.resolve_session(sess_t["id"], outcome="cancelled", cleanup=True, confirm_pending="abandon")

        # 3) C6: Candidate committing a new gitlink then staging its removal (HEAD vs index cancel) is caught by unified _gitlink_changes!
        dummy_sha = _git(self.repo, "rev-parse", "HEAD").stdout.strip()
        sess_gl = self.store.plan_session(
            snapshot_id=snap_r5["id"], mode="worktree", role="HOST",
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        wt_gl = Path(sess_gl["candidates"][0]["worktreePath"])
        (wt_gl / "fm_mode.sh").write_text("echo src-edit\n", encoding="utf-8")
        _git(wt_gl, "update-index", "--add", "--cacheinfo", f"160000,{dummy_sha},cancel_sub")
        _git(wt_gl, "-c", "user.name=d", "-c", "user.email=d@local.invalid", "commit", "--no-gpg-sign", "-qm", "add cancel_sub")
        _git(wt_gl, "rm", "--cached", "-q", "cancel_sub")
        self.store.bind_candidate(sess_gl["id"], "c1", status="completed")
        with self.assertRaises(RuntimeError):
            self.store.resolve_session(sess_gl["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=True)
        self.assertTrue(wt_gl.exists())
        snap_mod.remove_worktree(self.repo, str(wt_gl), allow_nested_git=True)

        # 4) File-to-directory replacement (foo -> foo/bar.txt) handles NotADirectoryError in _capture_disk_entry!
        (self.repo / "f2d").write_text("was-a-file\n", encoding="utf-8")
        _git(self.repo, "add", "f2d")
        _git(self.repo, "-c", "user.name=demo", "-c", "user.email=demo@local.invalid",
             "commit", "--no-gpg-sign", "-qm", "add f2d file")
        snap_f2d = self.store.create_snapshot(label="f2d", source_point=dict(type="run", runId="r111"), prompt="File to dir")
        sess_f2d = self.store.plan_session(
            snapshot_id=snap_f2d["id"], mode="worktree", role="HOST",
            candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
        )
        wt_f2d = Path(sess_f2d["candidates"][0]["worktreePath"])
        (wt_f2d / "f2d").unlink()
        (wt_f2d / "f2d").mkdir()
        (wt_f2d / "f2d" / "bar.txt").write_text("inside-new-dir\n", encoding="utf-8")
        self.store.bind_candidate(sess_f2d["id"], "c1", status="completed")
        res_f2d = self.store.resolve_session(sess_f2d["id"], outcome="selected", winner_id="c1", adopt=True, cleanup=True)
        self.assertTrue(res_f2d["adopted"]["applied"] and not res_f2d["adopted"]["empty"])
        self.assertTrue((self.repo / "f2d").is_dir())
        self.assertEqual((self.repo / "f2d" / "bar.txt").read_text(encoding="utf-8"), "inside-new-dir\n")

    def test_refuses_removing_user_worktree_outside_retry_root(self):
        with self.assertRaises(ValueError):
            remove_worktree(self.repo, str(self.repo))
        with self.assertRaises(ValueError):
            delete_snapshot(self.repo, "refs/heads/main")


if __name__ == "__main__":
    unittest.main()
