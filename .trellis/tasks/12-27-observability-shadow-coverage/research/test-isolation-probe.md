# Test isolation probe

Method: each test entry point ran alone on baseline `f5739c8` with a fresh temporary `HOME` whose `~/.config/t3-workflow/strategy.json` sets `metrics: true`, and with `T3_WORKFLOW_METRICS` unset. After the run the observation rows below that `HOME` were counted. The user's real store was not written to.

Limits: the machine was heavily loaded (load average 400 to 800), so the durations are upper bounds. The first pass stopped at a time limit with 74 of 76 files done, and a second pass ran the rest and the entry points that need a direct start. The `T3_WORKFLOW_METRICS=1` case was not measured.

## Result

One file writes observations: `plugins/t3-workflow/tests/test_invocation_error.py` (4 project directories, 22 rows). Every other finished file wrote none.

## Local phantom directories (read-only aggregate, 2026-12-28)

282 project directories hold the two scope digests of the invocation-error fixture (`t-coord` / `t-worker`). Days since their last write: 0 days: 28, 1: 28, 2: 20, 3: 8, 4: 20, 5: 4, 6: 8, 9: 4, 10: 162. None is older than 10 days.

## Table

| Rows | Project dirs | Exit | Seconds | File |
|---|---|---|---|---|
| 0 | 0 | 5 | 0 | `plugins/t3-cr-loop/scripts/test-cr-contributions.py` |
| 0 | 0 | 0 | 50 | `plugins/t3-cr-loop/scripts/test-t3-cr-context.sh` |
| 0 | 0 | 0 | 230 | `plugins/t3-cr-loop/scripts/test-t3-cr-standing.sh` |
| 0 | 0 | 5 | 0 | `plugins/t3-tri-plan/scripts/test-blind-v2.py` |
| 0 | 0 | 0 | 119 | `plugins/t3-tri-plan/scripts/test-t3-tri-plan.sh` |
| 0 | 0 | 0 | 22 | `plugins/t3-workflow/benchmarks/test_replay.py` |
| 0 | 0 | 0 | 13 | `plugins/t3-workflow/model-settings/test_batches.py` |
| 0 | 0 | 0 | 11 | `plugins/t3-workflow/model-settings/test_bridge.py` |
| 0 | 0 | 0 | 9 | `plugins/t3-workflow/model-settings/test_launch.py` |
| 0 | 0 | 0 | 2 | `plugins/t3-workflow/model-settings/test_personal_feedback.py` |
| 0 | 0 | 0 | 1 | `plugins/t3-workflow/model-settings/test_plan_resume.py` |
| 0 | 0 | 0 | 5 | `plugins/t3-workflow/model-settings/test_profiles.py` |
| 0 | 0 | 0 | 3 | `plugins/t3-workflow/model-settings/test_research.py` |
| 0 | 0 | 0 | 8 | `plugins/t3-workflow/model-settings/test_settings.py` |
| 0 | 0 | 0 | 2 | `plugins/t3-workflow/observability/test_comparisons.py` |
| 0 | 0 | 0 | 7 | `plugins/t3-workflow/observability/test_contribution.py` |
| 0 | 0 | 0 | 1 | `plugins/t3-workflow/observability/test_contribution_races.py` |
| 0 | 0 | 0 | 3 | `plugins/t3-workflow/observability/test_insights.py` |
| 0 | 0 | 0 | 0 | `plugins/t3-workflow/observability/test_observations.py` |
| 0 | 0 | 0 | 3 | `plugins/t3-workflow/observability/test_quality.py` |
| 0 | 0 | 0 | 0 | `plugins/t3-workflow/observability/test_review_stats.py` |
| 0 | 0 | 1 | 1 | `plugins/t3-workflow/policy/test_gate.py` |
| 0 | 0 | 1 | 0 | `plugins/t3-workflow/policy/test_scope.py` |
| 0 | 0 | 0 | 0 | `plugins/t3-workflow/recommendations/test_recommendations.py` |
| 0 | 0 | 0 | 25 | `plugins/t3-workflow/retry/test_panel.py` |
| 0 | 0 | 0 | 183 | `plugins/t3-workflow/retry/test_retry.py` |
| 0 | 0 | 0 | 132 | `plugins/t3-workflow/scripts/test-t3-autonomous-state.sh` |
| 0 | 0 | 0 | 63 | `plugins/t3-workflow/scripts/test-t3-handoff.sh` |
| 0 | 0 | 0 | 32 | `plugins/t3-workflow/scripts/test-t3-workflow-state.sh` |
| 0 | 0 | 0 | 14 | `plugins/t3-workflow/tests/test_autonomous_archive.py` |
| 0 | 0 | 0 | 22 | `plugins/t3-workflow/tests/test_autonomous_audit.py` |
| 0 | 0 | 0 | 29 | `plugins/t3-workflow/tests/test_autonomous_panel.py` |
| 0 | 0 | 0 | 206 | `plugins/t3-workflow/tests/test_cross_repo.py` |
| 0 | 0 | 0 | 409 | `plugins/t3-workflow/tests/test_cross_repo_groups.py` |
| 0 | 0 | 0 | 32 | `plugins/t3-workflow/tests/test_cross_repo_host.py` |
| 0 | 0 | 0 | 56 | `plugins/t3-workflow/tests/test_cross_repo_unit.py` |
| 0 | 0 | 0 | 9 | `plugins/t3-workflow/tests/test_drift.py` |
| 0 | 0 | 0 | 191 | `plugins/t3-workflow/tests/test_flow.py` |
| 0 | 0 | 0 | 85 | `plugins/t3-workflow/tests/test_groups.py` |
| 0 | 0 | 0 | 64 | `plugins/t3-workflow/tests/test_install.py` |
| 22 | 4 | 0 | 68 | `plugins/t3-workflow/tests/test_invocation_error.py` |
| 0 | 0 | 0 | 7 | `plugins/t3-workflow/tests/test_kenotex_signal.py` |
| 0 | 0 | 0 | 0 | `plugins/t3-workflow/tests/test_loopback_unit.py` |
| 0 | 0 | 0 | 241 | `plugins/t3-workflow/tests/test_peer_inquiry.py` |
| 0 | 0 | 1 | 491 | `plugins/t3-workflow/tests/test_peer_inquiry_release.py` |
| 0 | 0 | 1 | 460 | `plugins/t3-workflow/tests/test_peer_inquiry_unit.py` |
| 0 | 0 | 0 | 1 | `plugins/t3-workflow/tests/test_policy.py` |
| 0 | 0 | 0 | 74 | `plugins/t3-workflow/tests/test_reconcile.py` |
| 0 | 0 | 0 | 163 | `plugins/t3-workflow/tests/test_retirement_flow.py` |
| 0 | 0 | 0 | 9 | `plugins/t3-workflow/tests/test_retirement_listing_unit.py` |
| 0 | 0 | 0 | 671 | `plugins/t3-workflow/tests/test_retirement_phases.py` |
| 0 | 0 | 0 | 208 | `plugins/t3-workflow/tests/test_retirement_plan_unit.py` |
| 0 | 0 | 0 | 259 | `plugins/t3-workflow/tests/test_retirement_recovery.py` |
| 0 | 0 | 0 | 36 | `plugins/t3-workflow/tests/test_retirement_shared.py` |
| 0 | 0 | 0 | 1143 | `plugins/t3-workflow/tests/test_retirement_unit.py` |
| 0 | 0 | 0 | 0 | `plugins/t3-workflow/tests/test_routing_diagrams.py` |
| 0 | 0 | 0 | 199 | `plugins/t3-workflow/tests/test_settlement.py` |
| 0 | 0 | 0 | 376 | `plugins/t3-workflow/tests/test_settlement_unit.py` |
| 0 | 0 | 0 | 125 | `plugins/t3-workflow/tests/test_sidebar.py` |
| 0 | 0 | 0 | 73 | `plugins/t3-workflow/tests/test_sidebar_tidy.py` |
| 0 | 0 | 0 | 54 | `plugins/t3-workflow/tests/test_sidebar_unit.py` |
| 0 | 0 | 0 | 118 | `plugins/t3-workflow/tests/test_standard.py` |
| 0 | 0 | 0 | 92 | `plugins/t3-workflow/tests/test_standing_authority.py` |
| 0 | 0 | 0 | 133 | `plugins/t3-workflow/tests/test_standing_concurrency.py` |
| 0 | 0 | 0 | 78 | `plugins/t3-workflow/tests/test_standing_group_rules.py` |
| 0 | 0 | 0 | 195 | `plugins/t3-workflow/tests/test_standing_groups.py` |
| 0 | 0 | 0 | 14 | `plugins/t3-workflow/tests/test_standing_store.py` |
| 0 | 0 | 0 | 119 | `plugins/t3-workflow/tests/test_standing_workflow_subject.py` |
| 0 | 0 | 0 | 30 | `plugins/t3-workflow/tests/test_stop_guard.py` |
| 0 | 0 | 0 | 16 | `plugins/t3-workflow/tests/test_tdd.py` |
| 0 | 0 | 0 | 161 | `plugins/t3-workflow/tests/test_test_gate.py` |
| 0 | 0 | 0 | 0 | `plugins/t3-workflow/tests/test_test_scope.py` |
| 0 | 0 | 0 | 16 | `plugins/t3-workflow/tests/test_transport.py` |
| 0 | 0 | 0 | 1 | `plugins/t3-workflow/tests/test_webpanel.py` |

## Non-zero exits

- `test-cr-contributions.py`, `test-blind-v2.py`: unittest discovery does not accept the hyphenated names. They need a direct run.
- `policy/test_scope.py`, `policy/test_gate.py`: runtime modules, not test files. Only the file name matched.
- `test_peer_inquiry_unit.py`, `test_peer_inquiry_release.py`: the release checks answered `declined` and one failure names an exhausted `ps` time budget. The likely cause is the machine load. It is not confirmed by a run on an idle machine.

## Second pass

Same method, started directly instead of through unittest discovery where necessary.

| Rows | Exit | Seconds | File |
|---|---|---|---|
| 0 | 0 | 0 | `plugins/t3-tri-plan/scripts/test-review-budget.pl` |
| 0 | 0 | 0 | `plugins/t3-workflow/model-settings/test_i18n.mjs` |
| 0 | 0 | 0 | `plugins/t3-workflow/tests/test_autonomous_panel_web.mjs` |
| 0 | 0 | 158 | `plugins/t3-tri-plan/scripts/test-blind-v2.py` |
| 0 | 0 | 166 | `plugins/t3-cr-loop/scripts/test-cr-contributions.py` |
| 0 | 0 | 660 | `plugins/t3-workflow/tests/test_retirement_blockers.py` |
| 0 | 0 | 1341 | `plugins/t3-cr-loop/scripts/test-t3-cr-state.sh` |
