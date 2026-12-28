# TDD contract: pre-PR visual fidelity gate

Frozen with `plugins/t3-workflow/references/visual-gate.md` (commands, statuses, reason codes, shapes) and `plugins/t3-workflow/references/visual-judge.schema.json`. `design.md` gives the reasons, the order of steps and the complete case lists (section 13). `implement.md` gives the mandatory guards. Where the design and the reference differ in form, the reference wins. Where they differ in behavior, stop and report. Paths are relative to `plugins/t3-workflow/` unless they start with `plugins/`, `docs/` or `.trellis/`.

`BASELINE` is `f5739c8e50a3c0a915f97ca47eb4962dcc5a13c3`. Golden comparisons run the plugins of that commit from `git archive` in a temporary folder.

## 1. Interpretation of the design

- The group entry of a `task.launch` gets `visualGateVersion: 1` and `sourceRepository` only if its payload activates the gate. An ungated launch keeps its entry unchanged (I-9). `sourceRepository` is `""` without an `origin`.
- `not_required` has the reasons `no_marker`, `released` and `activation_uncommitted`.
- The newest run decides. If newer captures exist, the result is `missing` with `captures_not_judged`. A changed fingerprint, contract or design is reported first, as `stale`.
- An approved waiver covers only the run in its request.
- `--batch` gives `judge-start` the client request ID and, through the receipt, the role.
- In the autonomous session, a refused waiver ID stays refused. A category other than `visual-fidelity-waiver` is always refused with `queue-pending` when the input contains a waiver.
- `RW-` numbers have three digits, as `AD-` and `PD-`.
- The stub `scripts/t3-visual-gate.py` prints `{"outcome": "not_implemented"}` with exit 0 for any arguments. Blue replaces it.

## 2. Points that tests rely on

- Exit codes and outputs are as in the reference, section 2. Tests compare `reason` codes, never the wording of `message` or `next`, except where the reference names a command that `next` contains.
- `git` is found through `PATH`. Tests put wrappers there for barriers, for a stop after a write, and to count processes. The gate reads HEAD through `git` after it has read its other inputs and before it calls `update-visual-gate`, so a wrapper can move HEAD in between.
- A test may stop `prepare` between the marker writes and the commit of the record by patching `communication.store.os.replace` in a child process that runs `scripts/t3-flow.py`.
- The hook reads JSON on stdin: `python3 -B scripts/t3-test-gate.py hook`, with a Claude `PreToolUse` payload of the tool `Bash`. Tests count `git` processes with the wrapper, and file opens with `sys.addaudithook` from a `sitecustomize.py` on `PYTHONPATH`. The baseline is measured in the same way.
- `HOME` is a temporary folder. The evidence folder follows `HOME`.
- Batch receipts are created with the real `model-settings/panel.py batch --roles UI_A` or `CR_REVIEWER`.
- PNG and JPEG files are built from bytes in the test. The gate reads only headers and digests, and needs no image library.
- A gated launch card and a late activation card contain `references/visual-gate.md`. The launch card also contains `t3-visual-gate.py status`.
- `record["visualGate"]` is `{"v": 1, "source": "mockup" | "explicit" | "late"}` plus `waivers` after an approval.
- `historicalVisualGates[]` in a group record has `{groupId, groupScopeId, taskId, branch, sourceRepository}`.
- A `patch` or `init` with the key `visualGate` is exit 2.
- The Markdown report has the heading `## 已拒绝的视觉豁免`, the offline archive the card title `已拒绝的视觉豁免`, and the panel state the key `refusedWaivers`, only if there is an entry. The label of the category is `视觉还原豁免`.
- `autoDecisions[]` entries of a waiver have `visualWaiver`. `refusedWaivers[]` entries have the fields of a decision plus `refusedAt`, `visualWaiver`, `reason` and `next`.

## 3. Test IDs

New behavior, Red on the contract commit. IDs are `<module>.<class>.<method>`. One method covers its row of the design with subtests.

`test_visual_gate_flow.Activation` (AC2, AC1)
- `test_mockup_and_token_gate_a_new_launch`
- `test_queued_launch_before_the_upgrade_stays_ungated` (D2)
- `test_other_transports_refuse_a_gated_launch` (D6)
- `test_existing_checkout_is_gated_before_bind` (D3)
- `test_late_activation_needs_the_flag_and_the_payload`
- `test_late_activation_marks_every_registered_worktree` (D3)
- `test_late_activation_and_upsert_interleave` (D3, barrier)
- `test_interrupted_activation_leaves_the_ungated_baseline` (D5, barrier)

`test_visual_gate_flow.Contracts` (AC3)
- `test_committed_plan_rules_are_required_for_stage_2`
- `test_each_contract_source` (D7)
- `test_contract_file_cannot_narrow` (D9)
- `test_later_contract_is_additive`

`test_visual_gate_flow.Gates` (AC6, AC7)
- `test_every_state_at_every_enforcement_point`
- `test_fingerprint_reuse_and_staleness`
- `test_stage_2_pass_then_test_commit_then_ui_commit`
- `test_consume_checks_under_the_task_lock` (I-4)
- `test_final_gate_without_the_evaluator_refuses`
- `test_accepted_receipt_stores_the_verdict` (I-10)

`test_visual_gate_flow.Resuming` (I-11)
- `test_stop_after_stage_3_recalibration_can_resume` (D1)
- `test_waiver_stage_matches_what_can_resume` (D1)
- `test_stage_3_fail_waiver_and_completion`

`test_visual_gate_push.Hook` (AC8)
- `test_every_push_form_of_a_stale_gate_is_blocked`
- `test_bulk_and_configured_pushes_are_blocked`
- `test_inherited_git_dir_and_changed_directory` (D10)
- `test_unresolved_destination_and_source` (D10)
- `test_documented_forms` (D10)
- `test_child_worktrees` (D3)

`test_visual_gate_push.Release` (AC2)
- `test_abandoned_tasks_release_other_branches` (D4)
- `test_leftover_child_stays_gated` (D4)
- `test_same_branch_stays_gated_after_reset_and_init` (D4)

`test_visual_gate_push.Command` (AC7)
- `test_direct_delivery_stops_before_the_push` (D12)
- `test_exact_commit_branch_and_lease`

`test_visual_gate_state.Section` (AC2, AC5)
- `test_operations_and_revisions`
- `test_init_and_patch_refuse_the_section`
- `test_lost_truncated_and_reset_state_keep_the_gate`
- `test_stage_3_recalibration_keeps_the_stage`

`test_visual_gate_judge.Capturing` (AC4)
- `test_matrix_sizes_and_scales`
- `test_unsafe_and_repeated_images`
- `test_changed_and_missing_evidence`

`test_visual_gate_judge.Judging` (AC5, AC12)
- `test_pass_and_fail_are_recorded`
- `test_invalid_replies`
- `test_frozen_inputs_and_delegate`
- `test_writer_refuses_a_pass_of_another_run` (D8)
- `test_failed_captures_are_not_judged_again` (D18, with 65 sets)
- `test_existing_roles`

`test_visual_gate_waiver.Requesting`
- `test_request_copies_the_findings`
- `test_invalid_requests`

`test_visual_gate_waiver.Approving` (AC11)
- `test_each_authority`
- `test_decision_must_offer_the_token` (D13)
- `test_foreign_and_missing_authority`
- `test_approval_covers_only_its_run`

`test_visual_gate_waiver.Autonomous` (AC9)
- `test_allowed_causes`
- `test_refused_findings_measurements_and_categories`
- `test_source_must_be_confirmed` (D14)
- `test_refusal_is_never_shown_as_adopted` (D15)
- `test_repeated_records`

`test_visual_gate_waiver.Standing` (AC10)
- `test_no_category_carries_a_waiver` (D19)

`test_visual_gate_merge.Merging` (AC7)
- `test_accepted_verdict_without_the_worktree` (D17)
- `test_missing_or_later_commit_holds` (D17)
- `test_wrong_task_and_unreadable_records` (D16)
- `test_reopened_slot_keeps_the_owner` (D16)
- `test_sibling_stream_fork_and_removed_remote` (D16)

`test_visual_gate_rollback.Rollback` (AC14)
- `test_retained_worktrees_are_archived_in_one_pass` (D20)
- `test_moved_worktree_is_diagnosed_then_archived` (D20)

`test_routing_diagrams.RoutingDiagrams` (AC13)
- `test_diagrams_show_the_visual_gate_in_both_languages`
- `test_documents_name_the_visual_gate`

Preserved behavior, green before and after. These are never counted as Red:

- `test_visual_gate_flow.Preserved.test_ungated_tasks_equal_the_baseline` (AC1): outputs, card text, payload digests and state keys of old and new ungated tasks
- `test_visual_gate_push.Preserved.test_ungated_hook_equals_the_baseline` (D11, AC8): output, file opens and processes, with the variants of the D11 row
- `test_visual_gate_state.Preserved.test_damaged_ungated_state_behaves_as_before` (AC1)
- `test_visual_gate_merge.Preserved.test_ungated_merges_equal_the_baseline` (AC7)
- The three existing tests of `test_routing_diagrams.RoutingDiagrams`
- All existing suites

Command, from the repository root:

```bash
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_visual_gate_*.py'
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_routing_diagrams.py'
```

`test_visual_gate_unit.py` belongs to Blue. It is no expected ID.

## 4. Files

| Role | Files |
| --- | --- |
| Red | `tests/visual_gate_support.py`, `tests/test_visual_gate_{flow,push,state,judge,waiver,merge,rollback}.py`, `tests/test_routing_diagrams.py` |
| Blue | Every other file that `implement.md` names for Blue |
| Host | `.trellis/`, `references/visual-gate.md` and `references/visual-judge.schema.json`. A needed change of these two is a contract change: stop and report |

## 5. Documents

- Each of the four routing SVGs has a text element with `Visual Judge` and `pre-PR` (English file) or `视觉评审` and `PR 前` (Chinese file). Both languages have the same sequence of tag names.
- `README.md`, `plugins/t3-workflow/README.md`, `plugins/t3-cr-loop/README.md` and `docs/agent-architecture.md` contain `visual fidelity gate` (any case), and the Chinese READMEs next to them contain `视觉还原门禁`. Both READMEs of `t3-workflow` link `references/visual-gate.md`.
- These files name `t3-visual-gate.py push` for gated tasks: `references/delivery.md`, `references/coordinator-templates.md`, `references/tdd-recovery-and-edge-cases.md`, `skills/t3-tdd-adversarial/SKILL.md`, `plugins/t3-cr-loop/skills/t3-cr-loop-pr/SKILL.md` and its `pr-fallback-and-recovery.md`.

## 6. Baseline

The host records the baseline of the existing suites in `research/baseline.md` of this task. The code before Blue equals `BASELINE`. The hook baseline is measured by the preserved test itself.
