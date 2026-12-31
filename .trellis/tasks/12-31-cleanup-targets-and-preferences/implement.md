# Implementation plan: cleanup targets and persistent preferences

Read `prd.md`, then `design.md`. The design is the contract. If the code or the host contradicts it, stop and report through
`references/incident.md`. Do not adapt it silently. Paths are relative to `plugins/t3-workflow/` unless they start elsewhere.

## Status of the design review

The user closed the review after round 5 (`dispose_and_close_review`). The last fix, D10, had no independent review. Its guard test in
section 4 and those of every other recurring class are obligations of Stage 2. A guard test that fails is a finding about the design or
the code, never a reason to weaken the test.

## 1. Ground rules

- Python standard library only, run with `python3 -B`. No new dependency.
- New production files stay below 500 lines. `retirement/preflight.py`, `execute.py`, `evidence.py` and `plan.py` and
  `communication/group_commands.py` are at or above the limit. They get integration calls only, and the logic goes into new modules.
- Tests use temporary repositories, a local bare origin, an isolated HOME and stubs for `gh`, `t3`, `ps` and `lsof`. No test and no smoke
  run touches a real task worktree, a real branch or the real `~/.config/t3-workflow`.
- Nothing calls the executor from an entry before the executor suite of step 4 is green.
- A skill or a script never holds a second copy of an executor check (R11).

## 2. Ordered steps

Each step ends with its named tests green. Steps 1 and 2 are independent of 3 and 4.

1. **Freeze the contracts.** Add regression fixtures before production changes: a `strategy.json` without and with unknown keys, its
   strategy and WIP revisions, a frozen `task.settle` envelope without targets, cleanup receipts, the digest of `check-inputs`, and a
   confirmed legacy retirement ledger with its `mustInclude`. Verify: they pass on the unchanged code.
2. **Preferences (I-1).**
   - `policy/cleanup_preferences.py`: strict profile decoder, effective view with source, status and diagnostic code, `set`, `clear`,
     `reset`. `policy/preferences.py` only shares its lock, read and replace code. The keys stay out of `KNOWN_LAYER_KEYS`.
   - `scripts/t3-policy.py cleanup read|set|clear|reset`.
   - Panel: `git_project_key`, `cleanup` in `GET /api/state` and in `action=policy`, new `action=cleanup`, new asset
     `model-settings/web/cleanup.js` with the two cards, zh-CN and en texts in `i18n.js`, allowlist in `panel.py`, installer list.
   - Verify: AC1, AC2, AC3.
3. **Shared read-only parts (I-2, I-9).**
   - Move the human-message check to `communication/human_evidence.py`. Retirement imports it from there with unchanged results.
   - `cleanup_targets/choice.py`: prompt and selection records, both channels, the admission table. It imports nothing from retirement.
   - `cleanup_targets/observe.py`: the only producer of origin and PR facts, page rule, ages, `evidenceNeeded`.
   - `cleanup_targets/eligibility.py`: merge-proof order, protection, exclusive use, cleanliness, ignored inventory, unfinished Git
     operations and the reason table with its Veto and Retirement columns as data. `merge_proof` gets optional parameters only.
   - Verify: `test_cleanup_targets_choice.py`, `test_cleanup_targets_evidence.py`, and the existing retirement suites unchanged.
4. **Executor and journal (I-3 to I-8).**
   - `cleanup_targets/journal.py`: private store, operation key, claims, process identity, `attempting` before each mutation, collection
     count. `cleanup_targets/execute.py`: three mutations, reconciliation table, readback.
   - `scripts/t3-cleanup-targets.py`: `prompt`, `choose`, `prepare`, `plan`, `observe`, `run`, `resume`. Add it to the installer.
   - Verify with real Git: AC4 with the complete crash matrix. **Gate: do not start step 5 before this suite is green.**
5. **Settlement and standalone (R9, R20, R23).**
   - Validate `payload.cleanupTargets` in a new module `communication/cleanup_admission.py`, called from `group_commands.submit`: Git reads
     before the group lock, record checks under it.
   - Dispatcher path: settlement, archive, archive proof, executor until terminal rows, command completion, milestone.
   - Standalone path: `prepare` before the internal cleanup, executor as the last command from `MAIN_ROOT`.
   - Verify: AC6.
6. **Retirement (I-10).** Thin adapter `retirement/targets.py`: rows of `plan.targets`, bound facts, the `reclaim-targets` step, its builder
   with the shared archive predicate in `phases.py`, transitions, baseline exception, reclaimed worktrees in a new preflight, Dry-Run and
   summary rows. `--targets` on `scope`, `collect`, `preflight` and `confirm`. Without it every legacy digest and text stays the same.
   Verify: AC5.
7. **Documents (R7, R8, R19 to R24).** The four skills, `references/coordinator-cleanup.md`, `communication.md`, `policy.md`,
   `coordinator-templates.md`, and both READMEs (root and plugin) where they describe the behavior. Limit the old rules "never delete a
   Worker's own worktree or its task branch" to the cases without a selection or with a failed check. Verify: AC8.
8. **Acceptance on `FINAL_SHA`.** The suites of section 5, installer `--check` and `--uninstall` against a temporary `--target`, and the
   host smoke run of section 6.

## 3. Acceptance mapping

Red writes business integration tests through the public commands and real Git. Blue writes the implementation and the `*_unit.py` tests.
Neither edits the files of the other.

| AC | Red business tests | Blue implementation and unit tests |
|---|---|---|
| AC1 (R1-R5) | `tests/test_cleanup_preferences.py`: both profiles in one file, project override, invalid winning entry, stale and simultaneous strategy, WIP and cleanup saves, damaged document | `policy/cleanup_preferences.py`, `tests/test_cleanup_preferences_unit.py`: decoder, revision, atomic-write failure, unknown keys |
| AC2 (R6) | `tests/test_cleanup_policy_cli.py`: real subprocess with JSON for read, set, project override, clear, reset, no repository, `thread` and `task` refused, stale revision | `scripts/t3-policy.py` |
| AC3 (R6) | `tests/test_cleanup_panel.py`: authenticated GET and POST, both scopes, conflict, save directly after a policy save, plain directory gives HTTP 400, asset delivery | `model-settings/` changes, `model-settings/test_settings.py`, `model-settings/test_cleanup_web.mjs` and `test_i18n.mjs` for both languages, keyboard, drafts and scoped reset |
| AC4 (R11-R19) | `tests/test_cleanup_targets_executor.py`, `tests/test_cleanup_targets_evidence.py`: every scenario in the AC4 row of the design, every R14 reason, shared vetoes against a remote-only selection, interruption on both sides of each mutation and each record | `cleanup_targets/`, `scripts/t3-cleanup-targets.py`, `tests/test_cleanup_targets_unit.py`: reason table, key, claims, reconciliation table, page rule |
| AC5 (R7, R10, R21, R22) | `tests/test_retirement_targets.py`: every scenario in the AC5 row of the design with the real `preflight`, `confirm`, `next` and executor | `retirement/targets.py`, integration calls, `tests/test_retirement_targets_unit.py`: rows, digest, transitions, step order |
| AC6 (R9, R20, R23) | `tests/test_cleanup_targets_choice.py`, `tests/test_cleanup_targets_settlement.py`, `tests/test_cleanup_targets_standalone.py`: every scenario in the AC6 row of the design | `communication/cleanup_admission.py`, `communication/human_evidence.py`, `tests/test_cleanup_admission_unit.py` |
| AC7 | Existing suites unchanged, plus the fixtures of step 1 | Installer lists, `tests/test_install.py` |
| AC8 (R7, R8, R20, R21, R23) | `tests/test_cleanup_targets_documents.py`: every command named in the skills exists with these options, and no skill keeps the unlimited old rule | Skills, references, READMEs |

## 4. Codified invariants and guard tests

One item per recurring class of the review. Each needs the named scenario and its expected outcome.

- [ ] **D1 / I-9**. Guard test: tests/test_cleanup_targets_evidence.py: host page chains in the real shape, and a no-gh run of scope, collect, preflight and confirm.
  Details: host page chains in the real shape, and a no-gh run of `scope`, `collect`,
  `preflight` and `confirm`. Expected: an inner page with `truncated: true` is read on, a cut last page is `evidence_unreadable`, missing reads
  appear in `evidenceNeeded`, and after two collections without a usable result the rows are retained. Expired evidence during execution
  gives `evidence_needed`, and the same action then advances once.
- [ ] **D2 / I-10**. Guard test: tests/test_retirement_targets.py: lsof missing, timed out or incomplete leads to retention and the next step.
  Details: `lsof` missing, timed out or incomplete. Expected: all rows of the Worker are
  retained with `evidence_unreadable`, the confirmation stays valid and the next step follows. Also: confirm with an unarchived Worker,
  no `reclaim-targets` before the verified archive, and the same frozen step after it.
- [ ] **D3 / I-2**. Guard test: tests/test_cleanup_targets_choice.py: intervening numbered question, and a payload with other flags than the record.
  Details: an intervening numbered question, and a payload with other flags than the
  record. Expected: both refused, no target selected, nothing published. Also: two prompts and one bare reply, a truncated reply, and an
  accepted Kerrigan claim select nothing.
- [ ] **D10 / I-7**. Guard test: tests/test_retirement_targets.py: both runs end before the terminal row, result_unknown, new preflight and confirm reclaim the remaining branches; without an attempt they stay.
  Details: both executor runs end between the Git removal and the terminal row, and `next` halts
  with `result_unknown`. Expected: the new Dry-Run shows the worktree as `skipped`, `already_absent` with unknown attribution, no branch
  changes before the new confirmation, and then the remaining branches are reclaimed. Without a sealed `attempting` record they stay with
  `ownership_unproven`. Also: the same while the earlier executor or its Git process is alive, which must not count as ended.
- [ ] **D11 / I-10**. Guard test: tests/test_retirement_targets.py: one row per target in the Dry-Run and in the summary gate for empty and mixed choices.
  Details: an empty and a mixed choice. Expected: exactly one row per target in the Dry-Run and in
  the final summary, and the message gate fails when an outcome or a reason is missing.
- [ ] **D12 / I-4**. Guard test: tests/test_cleanup_targets_executor.py: new copy after the freeze, and a missing path in the disclosure gate.
  Details: a new copy after the inventory was frozen, and a missing path in the disclosure
  gate. Expected: `ignored_files_present`, worktree and local branch stay, the remote branch is still decided by its own checks, and the
  gate refuses the message.
- [ ] **D14 / I-4**. Guard test: tests/test_cleanup_targets_executor.py: sibling below a shared shell or runtime gives worktree_in_use.
  Details: a sibling process below a shared shell or runtime works inside the target.
  Expected: `worktree_in_use` with process ID and program, nothing deleted. The direct ancestors alone do not block.

Required tests of the classes without codification:

- [ ] **D4**: commit after the submission and after `prepare` gives `local_tip_moved`. A standalone run in a worktree of an unsettled group
  task or an active retirement gives `owned_by_workflow`.
- [ ] **D5**: every shared veto retains the remote ref in a remote-only run. A branch with two merged PRs is accepted, and a commit after the
  last merge is not.
- [ ] **D6**: a cleanup save directly after a policy save works without a reload, and a plain directory cannot save a project profile.
- [ ] **D7**: recovery after the archive continues, and a newer run or an unarchive gives `archive_unproven`.
- [ ] **D8**: the task ref becomes symbolic after the check, and `origin` changes after the probe. Expected: the other branch and the other
  repository are untouched.
- [ ] **D9**: a moved tip and a changed default branch after the issue give a retained row with `void`, and `next` needs a new confirmation.
- [ ] **D13**: `GIT_SSH_COMMAND` reaches the network call while the caller sets `GIT_DIR`.
- [ ] **D15 / I-4**, `tests/test_cleanup_targets_executor.py`: a clean worktree with an active bisect, attached, detached and remote-only.
  Expected: `git_operation_active`, all targets stay, and the bisect state is unchanged.
- [ ] **D16 / I-7**, `tests/test_cleanup_targets_settlement.py`: two interrupted runs after the worktree removal, the command is completed, then
  `resume` from the main checkout. Expected: the remaining branches are handled, and the group record does not change.

Invariants without a recurring class: I-1 by AC1, I-3 by the frozen replay and outstanding-action cases of AC5 and AC6, I-5 by the order and
veto cases of AC4, I-6 by the local and remote race cases of AC4, and I-8 by a test that holds each lock and asserts that no network call
runs under it.

## 5. Affected legacy behavior and verification scope

Must stay the same: strategy, UI design, metrics and WIP values and revisions; settlement, receipt correction and archive guard; `check-inputs`
digest; code gate, `mustInclude` and one use of confirmed actions; legacy confirmed ledgers; child worktree, temporary branch, simulator, build
output and peer-resource rules; `stays` for the Coordinator checkout.

During work, run the suites of the current step. On `FINAL_SHA`, run from the repository root:

```bash
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_cleanup*.py'
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_retirement*.py'
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_settlement*.py'
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_wip*.py'
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_native_bridge*.py'
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_host_compat*.py'
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_kerrigan*.py'
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_sidebar*.py'
(cd plugins/t3-workflow/tests && python3 -B -m unittest test_webpanel test_policy test_standard test_flow test_groups test_project_groups test_install)
python3 -B -m unittest discover -s plugins/t3-workflow/model-settings
node --test plugins/t3-workflow/model-settings/test_i18n.mjs plugins/t3-workflow/model-settings/test_cleanup_web.mjs
bash plugins/t3-workflow/scripts/test-t3-workflow-state.sh
python3 -B plugins/t3-workflow/tests/run_isolation_acceptance.py test_policy test_settlement test_retirement_flow
```

Stage 3 uses review tier `high-risk`.

## 6. Host smoke run

Use one disposable repository with a local bare origin, below a temporary directory. Record what the host really returns for the native picker
result and the message pages, and confirm that the process tree of a standalone run leaves only the direct ancestors of the executor inside the
worktree. If a host cannot prove exclusive use, the correct result is a retained worktree. Report it and do not add an exemption.

## 7. Rollback points

Steps 2, 3 and 4 have no caller in a workflow and can be reverted alone. After steps 5 and 6, follow the Rollback section of the design:
stop issuing target actions, finish or halt outstanding ones with this version, and keep the journals and receipts.
