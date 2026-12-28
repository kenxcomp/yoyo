"""Verify subjective comparison events (retry_fork, ui_gate), redaction, insights and personal calibration."""
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.append(str(ROOT / "tests"))

from home_isolation import isolate_home
from communication.state import git, project_key
from observability.comparisons import personal_calibration
from observability.insights import report
from observability.quality import record_quality
from observability.store import digest


MODELS = {
    ("antigravity", "gemini-4-neon"): dict(
        provider="antigravity", model="gemini-4-neon", access="subscribed",
        efforts=["low", "medium", "high"], effortKey="thought_level", defaultEffort="high",
    ),
    ("claudeAgent", "claude-opus-5-5"): dict(
        provider="claudeAgent", model="claude-opus-5-5", access="subscribed",
        efforts=["medium", "high", "xhigh"], effortKey="effort", defaultEffort="high",
    ),
    ("codex", "gpt-6.2-sol"): dict(
        provider="codex", model="gpt-6.2-sol", access="subscribed",
        efforts=["low", "medium", "high", "xhigh"], effortKey="reasoningEffort", defaultEffort="high",
    ),
}


class Comparisons(unittest.TestCase):
    def setUp(self):
        isolate_home(self)
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        env = patch.dict(os.environ, HOME=str(self.home), T3_WORKFLOW_METRICS="1")
        env.start()
        self.addCleanup(env.stop)
        self.repo = self.home / "private-repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        self.project = project_key(self.repo)
        self.scope = dict(project=self.project, coordinator="private-coord", task="private-task")
        self.store = self.home / ".t3-workflow-observations"

    def test_validation_redaction_and_invariants(self):
        base = dict(
            v=1, event_id="cmp-1", kind="comparison", source="retry_fork", role="HOST",
            problem="debugging", reason="buggy_code",
            origin=dict(provider="private-antigravity", model="private-neon", effort="high"),
            candidates=[
                dict(provider="private-claude", model="private-opus", effort="high", elapsed_ms=4200),
                dict(provider="private-codex", model="private-sol", effort="xhigh", elapsed_ms=3100),
            ],
            winner=dict(provider="private-claude", model="private-opus", effort="high"),
            outcome="selected", attempt_round=1, prior_turns=2, eval_candidate=True,
        )
        # Winner must belong to candidates (including exact effort), selected/merged require winner, rejected cannot carry winner (C8).
        self.assertFalse(record_quality(**self.scope, event=dict(base, winner=dict(provider="x", model="y"))))
        self.assertFalse(record_quality(**self.scope, event=dict(base, winner=dict(provider="private-claude", model="private-opus", effort="low"))))
        self.assertFalse(record_quality(**self.scope, event={k: v for k, v in base.items() if k != "winner"}))
        self.assertFalse(record_quality(**self.scope, event=dict(base, outcome="all_rejected")))
        self.assertFalse(record_quality(**self.scope, event=dict(base, note="private text")))
        self.assertFalse(self.store.exists())

        self.assertTrue(record_quality(**self.scope, event=base))
        for path in self.store.rglob("*"):
            if path.is_file():
                self.assertNotIn("private-", path.read_text())

        out = report(self.project, "comparisons", 30)
        comp = out["comparisons"]
        self.assertEqual(comp["totals"]["total"], 1)
        self.assertEqual(comp["totals"]["eval_candidates"], 1)
        self.assertEqual(comp["totals"]["by_source"], {"retry_fork": 1})
        self.assertEqual(comp["totals"]["by_reason"], {"buggy_code": 1})
        self.assertEqual(len(comp["transitions"]["groups"]), 1)
        trans = comp["transitions"]["groups"][0]
        self.assertEqual(trans["origin_model"], digest("private-neon")[:16])
        self.assertEqual(trans["winner_model"], digest("private-opus")[:16])
        self.assertEqual(trans["top_reason"], "buggy_code")

    def test_cli_comparison_ui_gate_and_personal_calibration(self):
        # Record 3 UI blind A/B selections where Opus wins 2 and Neon wins 1.
        for i, winner in enumerate((
            "claudeAgent/claude-opus-5-5@high",
            "claudeAgent/claude-opus-5-5@high",
            "antigravity/gemini-4-neon@high",
        ), 1):
            proc = subprocess.run(
                [sys.executable, "-B", ROOT / "scripts/t3-quality.py", "comparison",
                 "--repo", str(self.repo), "--coordinator", "coord1", "--task", f"ui-{i}",
                 "--event-id", f"ui-ab-{i}", "--source", "ui_gate", "--role", "UI",
                 "--problem", "ui", "--reason", "exploratory_ab", "--blind",
                 "--candidate", "claudeAgent/claude-opus-5-5@high",
                 "--candidate", "antigravity/gemini-4-neon@high",
                 "--winner", winner, "--outcome", "selected"],
                cwd=self.home, text=True, capture_output=True, timeout=10,
            )
            self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
            self.assertEqual(json.loads(proc.stdout), {"accepted": 1, "rejected": 0})

        # Record 3 HOST retry_fork comparisons where Sol rescues Neon.
        for i in range(1, 4):
            self.assertTrue(record_quality(
                project=self.project, coordinator="coord1", task=f"retry-{i}",
                event=dict(
                    v=1, event_id=f"retry-{i}", kind="comparison", source="retry_fork",
                    role="HOST", problem="debugging", reason="buggy_code",
                    origin=dict(provider="antigravity", model="gemini-4-neon", effort="high"),
                    candidates=[
                        dict(provider="codex", model="gpt-6.2-sol", effort="xhigh"),
                        dict(provider="claudeAgent", model="claude-opus-5-5", effort="high"),
                    ],
                    winner=dict(provider="codex", model="gpt-6.2-sol", effort="xhigh"),
                    outcome="selected", attempt_round=1,
                ),
            ))

        # Check CLI markdown insights output includes comparison tables and redacts names.
        md = subprocess.run(
            [sys.executable, "-B", ROOT / "scripts/t3-insights.py", "comparisons",
             "--repo", str(self.repo), "--format", "markdown"],
            cwd=self.home, text=True, capture_output=True, timeout=10,
        )
        self.assertEqual(md.returncode, 0, md.stderr)
        self.assertIn("## Subjective comparisons", md.stdout)
        self.assertIn("## Model replacement flows", md.stdout)
        self.assertNotIn("claude-opus-5-5", md.stdout)

        # Personal calibration reverses hashed routes against live MODELS catalog!
        cal = personal_calibration(self.project, MODELS, days=30, min_samples=3)
        self.assertEqual(cal["totalComparisons"], 6)
        self.assertEqual(cal["uiComparisons"], 3)
        self.assertEqual(cal["retryComparisons"], 3)
        self.assertEqual(cal["roles"]["HOST"]["status"], "ready")
        self.assertEqual(cal["roles"]["HOST"]["selection"], dict(
            provider="codex", model="gpt-6.2-sol", effort="xhigh", effortKey="reasoningEffort"
        ))
        self.assertEqual(cal["roles"]["UI_A"]["status"], "ready")
        self.assertEqual(cal["roles"]["UI_A"]["selection"]["model"], "claude-opus-5-5")
        # UI_B must pick distinct runner-up model for dual-model diversity.
        self.assertEqual(cal["roles"]["UI_B"]["selection"]["model"], "gemini-4-neon")
        self.assertEqual(cal["roles"]["BLUE"]["status"], "empty")

    def test_cancelled_rejected_abandoned_and_unauthorized_roles_guardrails(self):
        # 3 cancelled + 3 all_rejected sessions must NEVER unlock a ready selection or rank abandoned origin #1 (C9).
        for i in range(3):
            self.assertTrue(record_quality(
                project=self.project, coordinator="c", task=f"cancel-{i}",
                event=dict(
                    v=1, event_id=f"cancel-{i}", kind="comparison", source="retry_fork",
                    role="BLUE", problem="debugging", reason="buggy_code",
                    origin=dict(provider="antigravity", model="gemini-4-neon", effort="high"),
                    candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="xhigh")],
                    outcome="cancelled",
                ),
            ))
            self.assertTrue(record_quality(
                project=self.project, coordinator="c", task=f"rej-{i}",
                event=dict(
                    v=1, event_id=f"rej-{i}", kind="comparison", source="retry_fork",
                    role="RED", problem="testing", reason="buggy_code",
                    origin=dict(provider="antigravity", model="gemini-4-neon", effort="high"),
                    candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="xhigh")],
                    outcome="all_rejected",
                ),
            ))

        # 3 decisive CR_REVIEWER wins where an unauthorized model wins 3/3 must NOT be selectable (C10),
        # while a 1/3 winner outranks an origin abandoned 3 times (C9).
        for i in range(3):
            self.assertTrue(record_quality(
                project=self.project, coordinator="c", task=f"cr-{i}",
                event=dict(
                    v=1, event_id=f"cr-{i}", kind="comparison", source="retry_fork",
                    role="CR_REVIEWER", problem="review", reason="poor_quality",
                    origin=dict(provider="antigravity", model="gemini-4-neon", effort="high"),
                    candidates=[
                        dict(provider="claudeAgent", model="claude-opus-5-5", effort="high"),
                        dict(provider="codex", model="gpt-6.2-sol", effort="xhigh"),
                    ],
                    winner=dict(provider="claudeAgent", model="claude-opus-5-5", effort="high") if i < 2
                    else dict(provider="codex", model="gpt-6.2-sol", effort="xhigh"),
                    outcome="selected",
                ),
            ))

        restricted_models = {k: dict(v) for k, v in MODELS.items()}
        restricted_models[("claudeAgent", "claude-opus-5-5")]["unauthorizedRoles"] = ["CR_REVIEWER"]
        cal = personal_calibration(self.project, restricted_models, days=30, min_samples=3)
        self.assertEqual(cal["roles"]["BLUE"]["status"], "empty")
        self.assertIsNone(cal["roles"]["BLUE"]["selection"])
        self.assertEqual(cal["roles"]["RED"]["status"], "empty")
        self.assertIsNone(cal["roles"]["RED"]["selection"])
        # For CR_REVIEWER, Opus is unauthorized so Sol (1/3 winner) must be selected—NEVER abandoned Neon (0/0)!
        self.assertEqual(cal["roles"]["CR_REVIEWER"]["status"], "ready")
        self.assertEqual(cal["roles"]["CR_REVIEWER"]["selection"]["model"], "gpt-6.2-sol")

    def test_unknown_origin_effort_no_fake_rescue_and_ui_b_uses_actual_ui_a_selection(self):
        # 1) Unknown origin effort ("") vs same (provider, model) with effort="high" must NOT count as rescue (C11).
        self.assertTrue(record_quality(
            project=self.project, coordinator="c", task="same-model",
            event=dict(
                v=1, event_id="same-1", kind="comparison", source="retry_fork",
                role="HOST", problem="debugging", reason="other",
                origin=dict(provider="antigravity", model="gemini-4-neon"),
                candidates=[dict(provider="antigravity", model="gemini-4-neon", effort="high")],
                winner=dict(provider="antigravity", model="gemini-4-neon", effort="high"),
                outcome="selected",
            ),
        ))
        out = report(self.project, "comparisons", 30)["comparisons"]
        self.assertEqual(out["transitions"]["groups"], [])
        self.assertEqual(out["routes"]["groups"][0]["rescues"], 0)
        self.assertEqual(out["routes"]["groups"][0]["abandoned"], 0)

        # 2) UI_B must pick distinct runner-up relative to UI_A's actual positive-win selection even when
        # a 0-win candidate has a higher smoothed score than two winning models (C9).
        # Give Sol 0/0 abandoned=0 -> wait: give Sol 0/1 (score 0.25) vs Neon 1/4 (0.3) vs Opus 1/5 (0.25)
        # Or make Neon 0-win via origin only (score 0.500 when abandoned=0? No, 0/1 = 0.25; let's use 3 UI comparisons:
        # 2 wins Opus + 1 win Sol, while Neon has 0 wins and 0 participations? With participations>0 sorting,
        # let's test 2 wins Opus out of 4 (score 2.5/5=0.5), 1 win Sol out of 4 (1.5/5=0.3), and Neon 0 wins out of 1 (0.5/2=0.25).
        # Even stronger: Opus 1/4 (1.5/5=0.30), Sol 1/5 (1.5/6=0.25), Neon 0/0? No, Neon 0/1 -> 0.5/2=0.25;
        # wait: if Neon is 0/0 (not possible as candidate) or 0/0. Let's give Opus 1/6 (1.5/7=0.214), Sol 1/7 (1.5/8=0.1875),
        # and Neon 0/1 (0.5/2=0.25 -> higher score than BOTH Opus and Sol, yet 0 wins!).
        for i in range(6):
            # 6 rounds: round 0 Opus wins, round 1 Sol wins, rounds 2..5 Sol & Opus appear with Neon? Wait:
            # Neon appears once and loses -> 0/1 (score 0.25)! Opus appears 6 times, wins 1 (score 1.5/7=0.214)!
            # Sol appears 6 times, wins 1 (score 1.5/7=0.214) + 1 extra loss (1.5/8=0.1875)!
            # To make all 6 rounds have a valid winner, let a 4th unconfigured model win rounds 2..5!
            if i == 0:
                cands = [dict(provider="claudeAgent", model="claude-opus-5-5", effort="high"),
                         dict(provider="antigravity", model="gemini-4-neon", effort="high")]
                win = cands[0]
            elif i == 1:
                cands = [dict(provider="codex", model="gpt-6.2-sol", effort="high"),
                         dict(provider="claudeAgent", model="claude-opus-5-5", effort="high")]
                win = cands[0]
            else:
                cands = [dict(provider="claudeAgent", model="claude-opus-5-5", effort="high"),
                         dict(provider="codex", model="gpt-6.2-sol", effort="high"),
                         dict(provider="other", model="unlisted-model", effort="high")]
                win = cands[2]
            self.assertTrue(record_quality(
                project=self.project, coordinator="c", task=f"ui-div-{i}",
                event=dict(
                    v=1, event_id=f"ui-div-{i}", kind="comparison", source="ui_gate",
                    role="UI", problem="ui", reason="exploratory_ab",
                    candidates=cands, winner=win, outcome="selected",
                ),
            ))
        cal = personal_calibration(self.project, MODELS, days=30, min_samples=3)
        # Neon has 0/1 (score 0.25, 0 wins); Sol has 1/5 (0.25, 1 win); Opus has 1/6 (0.214, 1 win).
        # UI_A must pick Sol and UI_B must pick distinct Opus (skipping 0-win Neon).
        self.assertEqual(cal["roles"]["UI_A"]["selection"]["model"], "gpt-6.2-sol")
        self.assertEqual(cal["roles"]["UI_B"]["selection"]["model"], "claude-opus-5-5")
        self.assertNotEqual(cal["roles"]["UI_A"]["selection"]["model"], cal["roles"]["UI_B"]["selection"]["model"])

    def test_unknown_effort_abandonment_penalizes_ranked_route_and_single_ui_winner_leaves_ui_b_none(self):
        # 1) Unknown-effort origin Neon abandoned 4 times for Sol must penalize Neon@high (C11).
        for i in range(4):
            self.assertTrue(record_quality(
                project=self.project, coordinator="c", task=f"ab-{i}",
                event=dict(
                    v=1, event_id=f"ab-{i}", kind="comparison", source="retry_fork",
                    role="BLUE", problem="debugging", reason="buggy_code",
                    origin=dict(provider="antigravity", model="gemini-4-neon"),
                    candidates=[dict(provider="codex", model="gpt-6.2-sol", effort="high")],
                    winner=dict(provider="codex", model="gpt-6.2-sol", effort="high"),
                    outcome="selected",
                ),
            ))
        # Neon@high wins 1/1 elsewhere; without abandonment penalty it would have 1.5/2=0.75 vs Sol 4.5/5=0.90;
        # verify abandoned count IS charged to Neon@high!
        self.assertTrue(record_quality(
            project=self.project, coordinator="c", task="ab-win",
            event=dict(
                v=1, event_id="ab-win", kind="comparison", source="retry_fork",
                role="BLUE", problem="debugging", reason="other",
                candidates=[dict(provider="antigravity", model="gemini-4-neon", effort="high")],
                winner=dict(provider="antigravity", model="gemini-4-neon", effort="high"),
                outcome="selected",
            ),
        ))
        # 2) Single UI winner winning 3 times must NEVER collapse UI_B onto UI_A's model (C9).
        for i in range(3):
            self.assertTrue(record_quality(
                project=self.project, coordinator="c", task=f"solo-ui-{i}",
                event=dict(
                    v=1, event_id=f"solo-ui-{i}", kind="comparison", source="ui_gate",
                    role="UI", problem="ui", reason="exploratory_ab",
                    candidates=[
                        dict(provider="claudeAgent", model="claude-opus-5-5", effort="high"),
                        dict(provider="antigravity", model="gemini-4-neon", effort="high"),
                    ],
                    winner=dict(provider="claudeAgent", model="claude-opus-5-5", effort="high"),
                    outcome="selected",
                ),
            ))
        cal = personal_calibration(self.project, MODELS, days=30, min_samples=3)
        neon_row = next(c for c in cal["roles"]["BLUE"]["candidates"] if c["model"] == "gemini-4-neon")
        self.assertEqual(neon_row["abandoned"], 4)
        self.assertEqual(cal["roles"]["BLUE"]["selection"]["model"], "gpt-6.2-sol")
        self.assertEqual(cal["roles"]["UI_A"]["selection"]["model"], "claude-opus-5-5")
        self.assertIsNone(cal["roles"]["UI_B"]["selection"])

        # 3) Unknown-effort origin abandonments across problem types apply cleanly to BOTH omitted-effort
        # and explicit-effort participating buckets without double-counting (C11).
        self.assertTrue(record_quality(
            project=self.project, coordinator="c", task="ab-empty-part-impl",
            event=dict(
                v=1, event_id="ab-empty-part-impl", kind="comparison", source="retry_fork",
                role="BLUE", problem="implementation", reason="other",
                origin=dict(provider="antigravity", model="gemini-4-neon"),
                candidates=[
                    dict(provider="antigravity", model="gemini-4-neon"),
                    dict(provider="codex", model="gpt-6.2-sol", effort="xhigh"),
                ],
                winner=dict(provider="codex", model="gpt-6.2-sol", effort="xhigh"),
                outcome="selected",
            ),
        ))
        cal2 = personal_calibration(self.project, MODELS, days=30, min_samples=3)
        neon_high = next(
            c for c in cal2["roles"]["BLUE"]["candidates"]
            if c["model"] == "gemini-4-neon" and c["observedEffort"] == "high"
        )
        neon_empty = next(
            c for c in cal2["roles"]["BLUE"]["candidates"]
            if c["model"] == "gemini-4-neon" and c["observedEffort"] == ""
        )
        # 4 prior debugging abandonments + 1 implementation abandonment = 5 on BOTH buckets.
        self.assertEqual(neon_high["abandoned"], 5)
        self.assertEqual(neon_empty["abandoned"], 5)


        # 4) Unknown-effort wins keep effort="" (not mislabeled as default "high") and flag default_fallback (C5),
        # while personal_calibrations skips non-comparison folders and visits each folder once (C6).
        from observability.comparisons import personal_calibrations
        from observability.store import record as record_obs
        for i in range(3):
            self.assertTrue(record_quality(
                project=self.project, coordinator="c", task=f"unk-win-{i}",
                event=dict(
                    v=1, event_id=f"unk-win-{i}", kind="comparison", source="retry_fork",
                    role="RED", problem="testing", reason="other",
                    candidates=[dict(provider="antigravity", model="gemini-4-neon")],
                    winner=dict(provider="antigravity", model="gemini-4-neon"),
                    outcome="selected",
                ),
            ))
            self.assertTrue(record_quality(
                project=self.project, coordinator="c", task=f"high-loss-{i}",
                event=dict(
                    v=1, event_id=f"high-loss-{i}", kind="comparison", source="retry_fork",
                    role="RED", problem="testing", reason="other",
                    candidates=[
                        dict(provider="antigravity", model="gemini-4-neon", effort="high"),
                        dict(provider="codex", model="gpt-6.2-sol", effort="xhigh"),
                    ],
                    outcome="all_rejected",
                ),
            ))
        # Add an unrelated non-comparison observation task and verify read_existing skips it.
        from observability.store import digest as obs_digest
        self.assertTrue(record_quality(
            project=self.project, coordinator="c", task="non-comp-task",
            event=dict(v=1, kind="finding", event_id="f-skip-1", reviewer="slot1",
                       finding="C1", severity="P1", outcome="confirmed"),
        ))
        from observability import store as store_mod
        read_calls = []
        orig_read = store_mod.read_existing
        def spy_read(folder):
            read_calls.append(folder)
            return orig_read(folder)
        with patch.object(store_mod, "read_existing", side_effect=spy_read):
            proj_cal, glob_cal = personal_calibrations(self.project, MODELS, days=30, min_samples=3)
        self.assertEqual(len(read_calls), len(set(read_calls)))
        self.assertNotIn(obs_digest("non-comp-task"), [f.name for f in read_calls])
        red_role = proj_cal["roles"]["RED"]
        unk_row = next(c for c in red_role["candidates"] if c["model"] == "gemini-4-neon" and c["observedEffort"] == "")
        high_row = next(c for c in red_role["candidates"] if c["model"] == "gemini-4-neon" and c["observedEffort"] == "high")
        self.assertEqual(unk_row["effort"], "")
        self.assertEqual(unk_row["effortSource"], "default_fallback")
        self.assertEqual(high_row["effort"], "high")
        self.assertEqual(high_row["wins"], 0)
        self.assertEqual(red_role["selectionEffortSource"], "default_fallback")
        self.assertEqual(glob_cal["totalComparisons"], proj_cal["totalComparisons"])

        # 5) C8: Concurrent folder prune (OSError in iterdir) is skipped gracefully without aborting scan.
        from observability import insights as ins_mod
        orig_folders = ins_mod.folders
        def vanished_first(project, health):
            yield Path(self.home) / "vanished-folder-does-not-exist"
            yield from orig_folders(project, health)
        with patch.object(ins_mod, "folders", side_effect=vanished_first):
            proj_after, _ = personal_calibrations(self.project, MODELS, days=30, min_samples=3)
        self.assertEqual(proj_after["totalComparisons"], proj_cal["totalComparisons"])


if __name__ == "__main__":
    unittest.main()
