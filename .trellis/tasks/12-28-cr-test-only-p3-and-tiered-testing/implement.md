# Execution plan: test-only CR findings and risk-tiered testing

Requirements and locked decisions are in `prd.md`. The contract is in `design.md` (invariants I-1 to I-6). Paths are relative to the repository root. `CR/` stands for `plugins/t3-cr-loop/` and `WF/` for `plugins/t3-workflow/`.

## Scope boundaries

`prd.md` holds the Locked Decisions, Non-Goals and Remaining Assumptions verbatim. Stage 3 passes those three sections through `--scope-brief`. Anything outside them is a separate task.

- Files that the native UI bridge introduces (`WF/nativebridge/`, `WF/scripts/t3-native-bridge.py`, `WF/references/native-ui-bridge.md`, `WF/tests/native_bridge_support.py`, `WF/tests/test_native_bridge_*.py`) stay untouched.
- Three shared files that the bridge also edits need a small hunk here. On 2026-12-28 the bridge changed `WF/references/coordinator-templates.md` at line 199 (C2), `WF/skills/t3-branch-coordinator/SKILL.md` at lines 153 and 173, and `WF/tests/test_install.py` at lines 102 to 106. Our hunks go elsewhere: B3 and the tier routing, Step 2.3, and the `t3-cr-loop` rows of the runtime file list near line 158.
- The `knobs.tier` gap in `CR/references/config.schema.json` stays as it is.
- This task removes no UI feature, so it has no inventory of obsolete UI tests of its own.

## File ownership

| Owner | Files | Work |
| --- | --- | --- |
| Red | `CR/scripts/test-cr-contributions.py` | Business tests in the existing class `ReviewCapture`, through the real `t3-cr-state.sh`, `t3-cr-report.pl` and observer. The class is already classified in the isolation guard, so no new entry is needed. |
| Blue | `CR/scripts/CRSeverity.pm` (new), `t3-cr-state.sh`, `parse-review.pl`, `cr-tx.sh`, `t3-cr-observe.py`, `t3-cr-report.pl`, `install-skills.sh` (all in `CR/scripts/`) | Implementation |
| Blue | `CR/scripts/test-t3-cr-context.sh`, `CR/scripts/test-t3-cr-state.sh`, `WF/tests/test_install.py` | Classifier table and context test in the short context suite, changed prompt assertions in the state suite, `CRSeverity.pm` in the runtime file list |
| Blue | `WF/references/test-scope.md`, `policy.md`, `coordinator-templates.md`, `standard.md`, `stage2.md`, `requirement-interview.md`, `WF/skills/t3-branch-coordinator/SKILL.md`, `WF/skills/t3-tdd-adversarial/SKILL.md` | Testing rules and routing |
| Blue | `plugins/t3-tri-plan/references/plan-protocol.md`, `blind-design-prompt.md`, `design-review-prompt.md` | Inventory of obsolete UI tests |
| Blue | `CR/references/review-protocol.md`, `CR/references/edge-cases.md`, `CR/README.md`, `CR/README_CN.md` | CR rules in both languages |

The lists do not overlap. If a retained assertion in the Red file has to change, the Host decides and records it in the contract.

## Steps

### Phase A: contract and Red

1. Host: write `tdd-contract.md` in this directory. Freeze the test IDs below, the `meta` keys, the audit fields, the `RECLASSIFIED` key, the rule name `ui-test-only-v1`, the optional marker syntax, the recognized unmarked forms with examples, and the file lists above.
2. Red: write the tests of the mapping table. Each must fail on the baseline at an assertion about the missing behavior. A test of mostly retained behavior (AC4, AC5, AC6, AC7, AC9) also asserts a part that is new, for example a qualifying control finding, so that it is Red as a whole.
3. Record the baseline result of each ID.

### Phase B: policy and prompt

4. Write the policy snapshot in `cmd_prepare`, and read it in `finish` with the legacy path for rounds without it. A partial, duplicated or unknown snapshot is an error. Routine eligibility, persisted escalation, risk disposition and publication keep reading live policy.
5. Change the severity block of `write_prompt` for the three tiers. `Review tier:` follows the unchanged five-line header, because `t3-cr-context.pl` requires that header byte for byte. Keep P0, the P1 dual bar and proportionality as they are. Update the phrase assertions in `test-t3-cr-state.sh`.

### Phase C: guard and publication

6. Write `CRSeverity.pm`: veto for any P0 or P1 first, then path evidence at the reviewed commit, then the narrative. It returns indices and changes nothing itself. Register it in `install-skills.sh` and `test_install.py`.
7. Call it in `finish` after the raw binding has passed, on one path for one reviewer and for a council. Then render once through `parse-review.pl` with the validated indices.
8. Stage `review.md`, `ledger-fragment.md` and the audit array with the verdict under `tx/`. Every later reader and writer of these two files in `finish` (rule-file render, ledger build, `blocking_reopened`) uses the staged copy. Clear old staged files at the start of each attempt. Extend `recover_pending_tx` to install them before the `finished` marker, and accept a transaction without them.
9. Reconcile `t3-cr-observe.py` and `t3-cr-report.pl` through the audit array. Without the array their checks stay as they are.
10. Checkpoint: all Red IDs Green, `test-cr-contributions.py` and `test-t3-cr-context.sh` pass. Commit.

### Phase D: documents

11. Write the testing rules once in `test-scope.md`. The other workflow documents link to it and add only what their reader does.
12. Write the routing text (Direct, `single-track` with `tddExemptReason`, Standard, CR tier `ui-light`) in `policy.md`, `coordinator-templates.md` and the coordinator skill. Auto stays shadow-only and the safety floors stay.
13. Add the inventory of obsolete UI tests to planning (three Tri-Plan files), its execution to `stage2.md` and the TDD skill, and the checklist item to `review-protocol.md`.
14. Update both CR READMEs together and remove the retired P2 wording in both.
15. Versions: raise `version` in the `plugin.json` of a changed plugin only if the history of that file shows this practice for a behavior change. `WF/.codex-plugin/plugin.json` is also edited by the bridge, so leave it alone unless the release needs it.

### Phase E: proof

16. Merge Red, confirm Red for each ID, merge Blue, confirm Green for each ID.
17. Calibrate the diff against `design.md`, follow the links from the coordinator, Stage 1, Stage 2, Standard and CR entry points, and trace one example of a removed UI feature through the documents.
18. Run the verification below on the final commit.

## Test and acceptance mapping

Red methods belong to `ReviewCapture` in `CR/scripts/test-cr-contributions.py`.

| Acceptance | Red business proof | Blue proof |
| --- | --- | --- |
| AC1 | `test_prompt_states_rule_of_each_tier`: three tiers in initial, full, incremental, step-back, confirmation and post-rebase rounds | Phrase assertions in `test-t3-cr-state.sh`, header in `test-t3-cr-context.sh` |
| AC2 | `test_test_only_p2_converges_in_ui_light`: `prepare`, `finish`, `next`, `mark-converged` | Classifier table |
| AC3 | `test_council_test_only_p2_converges`: contributors with P2 and P3, and a merge that lowers a P2 itself is still refused | – |
| AC4 | `test_production_or_unclear_evidence_blocks`: mixed and malformed paths, unchanged production file in the prose, evidence in one contributor only, real harm without a path, production file with a test-like name | Classifier table: directories, symlink, traversal, unknown file, marker without support |
| AC5 | `test_severe_finding_disables_reclassification`: P0 and P1 in each tier, and a dismissed P1 of a valid slot | – |
| AC6 | `test_core_test_gap_blocks_outside_ui_light` | – |
| AC7 | `test_reclassified_finding_blocks_when_p3_counts`, including `accept-risk` and an open rule-file edit | – |
| AC8 | `test_finish_is_stable_after_policy_change_and_interruption`: tier, P3 policy and limits changed after `prepare`, failure before publication, pending transaction, council merge at the documented path, no second ledger entry | – |
| AC9 | `test_round_without_policy_snapshot_keeps_old_rules`, and a partial snapshot is an error | – |
| AC10 | `test_receipts_and_report_show_both_severities`, `test_inconsistent_audit_is_refused`, `test_reopened_class_counts_effective_severity` | Context compaction in `test-t3-cr-context.sh` |
| AC11 | None. The PRD excludes tests that search documents for phrases. | Host review in step 17 |
| AC12 | Every suite below | `test_install.py` |

Affected retained behavior: single and council binding, dismissals, partial council, `downgrade-p1`, `accept-risk`, `adjudicate-scope`, routine closure, 4r, step-back, reopen breaker, rule-file holds, `cancel-round`, context compaction, report index and contribution receipts.

## Mandatory guard tests

- [ ] I-1, guard test `test_council_test_only_p2_converges`: slot files, `merged-result.json` and both digests keep their original bytes and severity.
- [ ] I-2, guard test `test_severe_finding_disables_reclassification`: a P0 or P1 in the merge or in any valid slot, also a dismissed one, leaves every P2 as it is.
- [ ] I-3, guard test `test_production_or_unclear_evidence_blocks`: a test path or marker alone never lowers a finding. A test that writes to real user data stays P2 without any production path in the text.
- [ ] I-4, guard test `test_receipts_and_report_show_both_severities`: ledger, verdict, report and receipts agree on the effective severity, and the slot attribution keeps the original.
- [ ] I-5, guard test `test_finish_is_stable_after_policy_change_and_interruption`.
- [ ] I-6, guard test `test_round_without_policy_snapshot_keeps_old_rules`.

## Verification

While working run the affected file only. `test-t3-cr-state.sh` took about 33 minutes in the acceptance run of an earlier task, so run it once per checkpoint that touches the engine. On the final commit run from the repository root:

```bash
python3 -B plugins/t3-cr-loop/scripts/test-cr-contributions.py
bash plugins/t3-cr-loop/scripts/test-t3-cr-context.sh
bash plugins/t3-cr-loop/scripts/test-t3-cr-state.sh
bash plugins/t3-cr-loop/scripts/test-t3-cr-standing.sh
bash plugins/t3-tri-plan/scripts/test-t3-tri-plan.sh
python3 -B plugins/t3-tri-plan/scripts/test-blind-v2.py
python3 -B plugins/t3-workflow/benchmarks/replay.py verify-baseline
python3 -B -m unittest discover -s plugins/t3-workflow/benchmarks
python3 -B -m unittest discover -s plugins/t3-workflow/tests
```

The remaining `t3-workflow` suites in `CLAUDE.md` also belong to AC12. `python3 -B plugins/t3-workflow/tests/run_isolation_acceptance.py` starts every listed suite with bounded parallelism and can supply this evidence. Then run install, `--check` and `--uninstall` of the three `install-skills.sh` scripts with `--target` on a temporary directory.

`test_peer_inquiry_unit.py` and `test_peer_inquiry_release.py` failed on unchanged source under high machine load in an earlier task. If one fails, run it alone and compare with the baseline before calling it a regression.

Stage 3 uses CR tier `standard`.

## Stop conditions

- The guard would need a new field in the closed reply schema, or would act in `standard` or `high-risk`: stop and return to design.
- A retained test needs a weaker P0 or P1 assertion: stop and report.
- A requirement needs a file that the bridge introduces, or a hunk next to one of the bridge's hunks: stop and report.
- A test needs a host-rendered pixel harness or a new test framework: do not build it.
