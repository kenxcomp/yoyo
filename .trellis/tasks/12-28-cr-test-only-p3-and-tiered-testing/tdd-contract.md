# TDD contract: cr-test-only-p3-and-tiered-testing

Sources: `prd.md`, `design.md`, `implement.md` in this directory. This file fixes the interface that Red tests and Blue implements. Where it is silent, `design.md` decides. `CR/` is `plugins/t3-cr-loop/`, `WF/` is `plugins/t3-workflow/`, `<ROUND>` is the directory that `prepare` prints as `ROUND_DIR`.

Work from the repository root. Read only your own worktree and these files. Never read sibling worktrees or their refs. Every test uses a private HOME. The machine is often under heavy load, so run one focused command at a time and never start several suites at once. A timeout under load is not a result.

## 1. Test IDs

All are methods of `ReviewCapture` in `CR/scripts/test-cr-contributions.py`. Run:

```bash
python3 -B plugins/t3-cr-loop/scripts/test-cr-contributions.py -v ReviewCapture.<method> ...
```

| Method | Acceptance |
| --- | --- |
| `test_prompt_states_rule_of_each_tier` | AC1 |
| `test_test_only_p2_converges_in_ui_light` | AC2 |
| `test_council_test_only_p2_converges` | AC3, I-1 |
| `test_production_or_unclear_evidence_blocks` | AC4, I-3 |
| `test_severe_finding_disables_reclassification` | AC5, I-2 |
| `test_core_test_gap_blocks_outside_ui_light` | AC6 |
| `test_reclassified_finding_blocks_when_p3_counts` | AC7 |
| `test_finish_is_stable_after_policy_change_and_interruption` | AC8, I-5 |
| `test_round_without_policy_snapshot_keeps_old_rules` | AC9, I-6 |
| `test_receipts_and_report_show_both_severities` | AC10, I-4 |
| `test_inconsistent_audit_is_refused` | AC10 |
| `test_reopened_class_counts_effective_severity` | AC10 |

All 12 are Red on the baseline: each fails at an assertion about missing behavior, not at an import, a fixture error, a `KeyError` or a missing file. A test about retained behavior also asserts a part that is new, for example a control finding of section 4 that is reclassified. The 17 existing methods of the class pass before and after.

## 2. Round policy in `<ROUND>/meta`

`prepare` writes these nine `key=value` lines, each once: `severity_policy=test-only-v1`, `cr_tier`, `skip_p3`, `round_cap`, `max_step_backs`, `max_rounds`, `max_class_reopens`, `max_cycles`, `risk_prompt_round`.

- None of the nine present: a round of an older version. `finish` resolves policy as before and never reclassifies.
- All nine present and valid: `finish` uses these values for classification and for every gate calculation. Changed environment or config does not matter. `CR_TIER` as used by `routine_enabled` and persisted escalation stays live.
- Anything else (some missing, one twice, unknown policy or tier, a value that is not an integer or not 0/1 for `skip_p3`): `finish` exits nonzero with a message on stderr, publishes nothing, and the round stays active.

## 3. Prompt

The five header lines stay byte-identical. The next line is `Review tier: <tier>`, followed by an empty line. It appears once. In every purpose and mode the severity block has these lines, with the P0 and P1 lines, the `Severity (classify strictly; ...)` line and the proportionality line unchanged:

```text
  - P2: Real defects that fail P1's bar — e.g. narrow/sub-frame concurrency races, fail-closed/zero-wrong-write edge cases recoverable by retry, platform/OS API limits, measurable perf regressions, or non-breaking UX/copy imprecision.
  - P3: Minor defensive or cleanup items.
- Every P1 or P2 MUST name a concrete defect in production code. <TIER RULE>
- Without a production defect these are P3: assertion strictness, test style, missing synthetic edge tests, missing mutation proof, and assumptions about a narrow test environment.
- Judge a test that damages real data or an external system by that damage in every tier, and name the affected data or system.
- UI polish (styling, animation, color, copy, localized layout): do NOT request host-rendered pixel-sampling harnesses or mutation cycles. Report layout, pixel or snapshot tests that still expect a removed or redesigned UI as P3, unless they hide a production defect.
```

`<TIER RULE>` for `ui-light`:

```text
This tier has no exception: a finding about tests alone is P3. Start its pattern with [test-only:<kind>], where <kind> is assertion, style, synthetic-edge, environment, mutation or obsolete-ui.
```

`<TIER RULE>` for `standard` and `high-risk`:

```text
The only exception, for P2: a real, unverified core business or data-safety behavior. Name that behavior and explain why the existing tests would miss its regression.
```

`narrow-env test-only assumptions` appears in no prompt.

## 4. Guard

It runs in `finish` after all existing verification of the original evidence, only for a round with the policy of section 2 and `cr_tier=ui-light`.

1. **Veto.** Any P0 or P1 in the merged result or in any finding of any valid slot, also a dismissed one: nothing in the round changes.
2. **Claims.** For each merged P2, the merged finding and each contributor from `merged_from` (or the single reviewer's finding) must pass 3 to 5 on its own.
3. **Paths.** `location` and every entry of `instances` is one reference: `path`, `path:line`, `path:line-line` or `path:line:column`. A leading `./` is allowed. The path is a regular tracked file of the reviewed commit and a test file:
   - a directory of the path is named `test`, `tests`, `__tests__`, `Tests` or ends in `Tests` after an uppercase start (`AppUITests`), or
   - the file name matches `test_*.py`, `*_test.py`, `*_test.go`, `test-*.sh`, `test-*.py`, `test-*.mjs`, `*.test.` or `*.spec.` with `js`, `jsx`, `ts`, `tsx`, `mjs`, `cjs`, or `*Tests.swift`.
   - Never a test file: rule files (`REVIEW.md`, `AGENTS.md`, `AGENTS.override.md`, `CLAUDE.md`), any other Markdown file, package manifests, lockfiles, build and CI configuration, also inside a test directory. Directories named `spec` or `fixtures` and names such as `SpeedTest.swift` prove nothing by themselves.
   - Symlinks, submodules, untracked or missing files, absolute paths, `..`, globs, several paths in one string and any other form do not count.
4. **Concern.** `title` or `pattern` states one of the formal concerns below. The marker `[test-only:<kind>]` at the start of `pattern` is optional. With it, a statement of the same kind is still required. An unknown kind or a statement of another kind only does not qualify.
5. **Contradiction.** Any of these in `title`, `pattern`, `still_wrong`, `fix`, `prevent` or `merge_rationale` keeps P2:
   - a file reference that is tracked at the reviewed commit and not a test file, by path or by base name with an extension, also if the branch did not change it, a base name shared by a test and a non-test file, or a path with a directory that is not tracked,
   - an external target such as a URL,
   - a stated product defect, real write, damage or exposure (real or user data, data loss, corruption, wrong result, crash, deadlock, leak, security, credentials, production).
   - The neutral phrases `no production defect`, `no production impact`, `no production change` and `production behavior is correct` are ignored in this check.

A Git or read failure in the guard fails `finish` with a nonzero exit and leaves the round active and retryable.

### Statements that must qualify

Title and pattern pairs, with `still_wrong` empty, `fix` = `Adjust the test`, `prevent` = `Review the test`, and `tests/test_panel.py:1` as location and only instance:

| Kind | `title` | `pattern` |
| --- | --- | --- |
| assertion | `Assertion is too loose` | `The assertion accepts any nonempty label` |
| assertion | `Weak assertion in panel test` | `[test-only:assertion] Weak assertion on the label` |
| style | `Unclear test name` | `Test naming does not follow the suite style` |
| synthetic-edge | `Missing synthetic edge test` | `No test for a contrived empty label` |
| environment | `Test assumes a narrow environment` | `The test assumes the locale of the host` |
| mutation | `Missing mutation proof` | `No mutation proof for the color change` |
| obsolete-ui | `Obsolete snapshot test` | `The snapshot test expects the removed sidebar layout` |

A P2 with `no production defect` added to the `pattern` of any row also qualifies.

### Statements that must not qualify

With the same test-only paths: `Save path is untested` / `No test covers saving a draft`; `Test deletes the real observation store` / `The test clears user records on the host`; `[test-only:style]` before a pattern about a loose assertion with a neutral title; `[test-only:assertion]` before `Save path is untested`; and every qualifying row whose `fix` names a tracked non-test file or whose location or instance is not a test file.

## 5. Results of a reclassification

- Counts, class lists, verdict, gates and ledger headings use P3. Class IDs are allocated as before.
- `merged-result.json`, slot files, `mergedSha256` and `RESULT_JSON` keep the original bytes and severity. A council merge that lowers a contributor's severity is still refused with exit 5.
- `active_round.json` gets `"reclassified": [{"index": 0, "class": "C1", "original": "P2", "effective": "P3", "rule": "ui-test-only-v1"}]`, ordered by `index`. The key is absent when nothing changed.
- The output of `finish` and `<ROUND>/verdict` get one line `RECLASSIFIED=<same array as canonical compact JSON>`. The line is absent when nothing changed.
- `review.md` and `ledger-fragment.md` show the finding as `[P3]` and end its block with `  Reclassified: P2 to P3 by ui-test-only-v1`.
- `finish` stages `review.md` and `ledger-fragment.md` as `<ROUND>/tx/review.md` and `<ROUND>/tx/ledger-fragment.md`. Replay installs them before the `finished` marker. A pending transaction without them, and without `reclassified` in its `active_round.json`, replays as before. With `reclassified` and a missing staged file, replay fails and keeps `pending.tx`.
- Contribution receipts: `severity` P3 and `original_severity` as filed by that slot.
- `t3-cr-report.pl --index`: `finish.RECLASSIFIED` of the round holds the array, the count fields are effective, the key is absent otherwise. The Markdown report contains `C1 P2 to P3` for each entry.
- The report exits nonzero when the array and the evidence disagree: missing or extra entry, duplicate or out-of-range index, class that differs from the ledger fragment, original other than P2, effective other than P3, unknown rule, or a verdict line that differs from the array. The observer rejects the same cases and records no finding from them.
- With `skip_p3=0` the finding blocks as P3: `VERDICT=dirty`, `P2=0`, `P3=1`, its class in `RISK_CLASSES`, and `accept-risk` works.
- `RECURRING` keeps counting history. The blocking reopen count skips it as any P3 with `skip_p3=1`.

## 6. File lists

- **Red**: `CR/scripts/test-cr-contributions.py`.
- **Blue implementation**: `CR/scripts/` `CRSeverity.pm`, `t3-cr-state.sh`, `parse-review.pl`, `cr-tx.sh`, `t3-cr-observe.py`, `t3-cr-report.pl`, `install-skills.sh`; `CR/references/review-protocol.md`, `CR/references/edge-cases.md`, `CR/README.md`, `CR/README_CN.md`; `WF/references/` `test-scope.md`, `policy.md`, `coordinator-templates.md`, `standard.md`, `stage2.md`, `requirement-interview.md`; `WF/skills/t3-branch-coordinator/SKILL.md`, `WF/skills/t3-tdd-adversarial/SKILL.md`; `plugins/t3-tri-plan/references/` `plan-protocol.md`, `blind-design-prompt.md`, `design-review-prompt.md`.
- **Blue unit**: `CR/scripts/test-t3-cr-context.sh`, `CR/scripts/test-t3-cr-state.sh`, `WF/tests/test_install.py`.

Every other path is frozen. `WF/.codex-plugin/plugin.json` and `CR/.codex-plugin/plugin.json` belong to the Host.
