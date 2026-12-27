# TDD contract: observability-shadow-coverage

Sources: `prd.md`, `design.md` (SHA-256 `857f6e27…`), `implement.md` in this directory. This file fixes the interface that Red tests and Blue implements. Where this file is silent, `design.md` decides. Paths are relative to `plugins/t3-workflow/` unless they start with `plugins/`, `README` or `CLAUDE.md`. If a point here contradicts the design, stop and report it. Do not choose silently.

## 1. Shared wiring (Host, frozen for both roles)

`tests/home_isolation.py` exists in the contract commit. `isolate_home(case, *, metrics=False) -> Path` replaces `HOME` and the XDG directories, sets `T3_WORKFLOW_METRICS` to `0` (or `1` with `metrics=True`) and restores the environment through `addCleanup` (or `addClassCleanup` for a class). Suites outside `tests/` reach it with `sys.path.append(<plugins/t3-workflow/tests>)`. Append, never insert at the front.

This file was listed under Blue in `implement.md`. It moved to the Host because Red imports it before the Blue patch exists.

## 2. Test IDs

Run from the repository root:

```bash
env PYTHONPATH=plugins/t3-workflow/tests python3 -B -m unittest -v test_shadow_policy test_delivery_feedback test_phantom_cleanup test_observation_isolation
```

The test gate accepts at most three modules in one focused run. During Stage 2 run one to three modules at a time. The complete command belongs to the final gate.

| File and class | Methods | Baseline |
| --- | --- | --- |
| `test_shadow_policy.ShadowPolicy` | `test_every_brief_shape_stores_one_event`, `test_new_events_have_known_order`, `test_marked_policy_representations`, `test_existing_operator_row_is_kept`, `test_derived_floor_is_never_a_downgrade`, `test_collection_failure_never_changes_prepare`, `test_retry_adds_no_policy_event` | Red |
| `test_delivery_feedback.DeliveryFeedback` | `test_group_feedback_after_legacy_merge`, `test_feedback_scope_evidence`, `test_prepared_but_unbound_task_is_refused`, `test_second_incident_after_conflict`, `test_silence_stays_unknown` | Red |
| `test_phantom_cleanup.PhantomCleanup` | `test_preview_changes_nothing`, `test_signature_and_protections`, `test_named_project`, `test_unsafe_paths_are_kept`, `test_cleanup_keeps_concurrent_writers`, `test_interrupted_cleanup_is_finished` | Red |
| `test_observation_isolation.ObservationIsolation` | `test_every_test_class_is_classified`, `test_sentinel_store_stays_empty`, `test_guard_rejects_unisolated_copies` | Red |

Red must fail at an assertion that states the missing behavior, not at an import, a fixture error or a missing attribute. A test that mixes retained and new behavior asserts the new behavior too, so that it is Red as a whole. Examples: `test_retry_adds_no_policy_event` first asserts that the initial prepare of a brief without risk stored exactly one marked row, `test_existing_operator_row_is_kept` asserts one `.conflict` audit file after the prepare, and refusal tests assert the reason code and an accepted counterpart.

Retained behavior that must pass before and after: the existing suites, explicit-tier refusals, ungrouped v1 prepares, `t3-policy.py --record`, legacy `feedback` and `import`, `prune`, annotation, rows without provenance fields.

Common fixture: `tests/observation_support.py`, class `ObservationFixture(unittest.TestCase)`, whose `setUp` calls `isolate_home(self, metrics=True)` first.

## 3. Policy events

Schema, defaults, floors and validator rules are in `design.md`, "Grouped launch policy projection". Fixed names:

- `assessment_source`: `coordinator` | `derived`. `reviewer_order_source`: `declared` | `default`. `policy_version` = 1. Event ID `initial-strategy`.
- Event identity in the store is unchanged: file `<digest("quality/" + digest(event_id))>.json`, audit files `.replay` and `.conflict`.
- `policy/shadow.py` exports `publish(*, project, coordinator, task, launch, tier, actual) -> bool`. `launch` is the unmodified brief (`risk`, `reviewers`, `meta`), `tier` the CR tier or `None`, `actual` the accepted strategy. It can raise. `t3-flow.py` imports it lazily with `from policy import shadow` inside the fail-open boundary and calls `shadow.publish(...)` after the commit.
- `policy.routing.check_evidence(risk, reviewers)` is the shared evidence check. `policy/dispatch.py` calls it as `routing.check_evidence(...)`, and the projection calls `routing.evaluate(...)`, both through the module attribute, so that a test-only patch in a child process can make them raise or count calls. With collection disabled the optional path calls no evaluator.
- A failed evidence check, for any exception, gives `assessmentStatus: "invalid"` in the flow record. A missing risk keeps the present `"missing"` value, and an unset tier with shadow off keeps the present record without this field.

### `t3-policy.py replay` (both inputs)

New keys, all others keep their meaning: `derived_assessments` (number of derived rows), `derived_floors` (`"actual->recommended"` counts of derived rows) and `reviewer_coverage.derived_with_order`. Derived rows are in none of `compared`, `missing_assessments`, `actual_to_candidate`, `previous_to_candidate`, `with_order`, `unknown_order` or any report or discovery counter. A coordinator row with provenance fields counts under `with_order`, also with an empty order for Direct. An invalid marked event in `--file` gives a non-zero exit. In the repository scan it is `scan.malformed`.

### Quality report (`t3-insights.py`, JSON path `quality`)

`quality.shadow` gets `derived`, `derived_with_order` and `derived_floors`. Derived rows are not in `compared`, `lower`, `same`, `higher`, `comparisons`, `unknown_omissions` or the omission counters. `quality.coverage.with_policy` includes them. The Markdown output names them as floors, not recommendations.

`quality.coverage` gets `delivered_without_feedback`, `feedback_without_gate` and `tasks_without_feedback`. They are counted for every task, also without quality rows. The Markdown output shows them, one count per outcome, and the sentence that "delivered" means an observed final gate.

## 4. `t3-quality.py delivery-feedback`

```text
delivery-feedback --repo REPO (--group ID | --coordinator SCOPE | --workflow FILE) [--task TASK]
                  --outcome clean|regression|reopen|rollback [--event-id ID]
```

Success output on stdout is one JSON object:

```json
{"result": "created", "event_id": "delivery-feedback:initial", "outcome": "clean", "evidence": "flow-record", "final_gate_observed": false}
```

- `result`: `created` (exit 0), `replayed` (exit 0) or `conflict` (exit 1, the saved body stays).
- `evidence`: `flow-record`, `group-task` or `observed-task`, the first that applies in this order.

Refusals print nothing on stdout, exit 1 and write `t3-quality: <code>: <text>` to stderr. They create no file or directory in the observation store. Codes:

| Code | Case |
| --- | --- |
| `collection-disabled` | Metrics are off. |
| `unverified-scope` | Unknown group, unknown scope or a task that no source names. |
| `task-without-launch` | The task is known (group task, flow record or `start`, `command` or other rows) but no bound Worker and no `result` or `gate` row exists. The text names the legacy `feedback` command. |
| `contradictory-record` | Unreadable or damaged flow record, or one of another project, scope, task or group, or version 1 in a grouped scope. |
| `storage-unavailable` | A store directory or ancestor is unsafe or cannot be written. |

Missing or unknown arguments keep the `argparse` exit 2. `--group` or `--coordinator` without `--task`, and `--workflow` with `--task`, are refused with a non-zero exit and zero writes.

## 5. `t3-quality.py cleanup-phantoms`

```text
cleanup-phantoms --repo REPO [--protect-repo REPO ...] [--project DIGEST ...] [--apply]
```

One JSON object on stdout:

```json
{"applied": false, "protection_complete": true, "prerequisite": "…", "limits": "…",
 "candidates": [{"project": "<64 hex>", "basis": "signature", "tasks": 1, "rows": {"quality/test": 5}, "waived": []}],
 "kept": [{"project": "<64 hex>", "reason": "protected"}],
 "leftovers": [{"entry": "<name>", "reason": "interrupted"}],
 "counts": {"removed": 0, "finished": 0, "kept": 1, "remaining": 0}}
```

- `basis`: `signature` or `named`. `waived` lists for a named project the conditions that it does not meet: `content-signature`, `known-repository`.
- `rows` counts originals by `kind`, for quality rows by `quality/<event kind>`.
- `counts.removed`: task directories removed from candidates. `counts.finished`: `.cleanup` entries of an earlier run finished now. `counts.kept` = `len(kept)`. `counts.remaining`: `.cleanup` entries that exist at the end.
- `leftovers` lists the entries that exist at the end (in a preview: now), with reason `interrupted` (can be finished), `busy`, `inode-mismatch` or `unsafe-path`.
- Reasons in `kept`, the first that applies in this order: `unsafe-path`, `unknown-entry`, `pending`, `malformed` (also an orphan audit file), `empty`, `conflict`, `protected`, `signature-mismatch`, `not-idle`. During apply also `busy` and `changed`, with a `task` digest. For a named digest without a directory: `missing`. `conflict`, `protected` and `signature-mismatch` do not apply to a named project. A conflict there is part of the waived `content-signature`.
- Exit 0 if the run did what it reported, also if tasks are kept or an entry is `busy`. Exit 1 if an entry remains for another reason.
- Refusals exit 1, print nothing on stdout, change nothing and write `t3-quality: <code>: <text>` to stderr: `protected-project` (a `--project` digest belongs to an explicit `--protect-repo`), `protection-unavailable` (`--apply` with a repository or an existing settings source that cannot be read and checked). In the second case the preview still works and reports `"protection_complete": false`. An invalid digest is an `argparse` error (exit 2).
- A missing store gives empty lists and exit 0 and creates nothing.

Settings sources are `~/.config/t3-workflow/strategy.json` (`project` map) and `~/.config/t3-workflow/model-settings.json` (`projects` map). Red reads the present key derivation from the settings code.

Idle: every original's `timestamp_ms` and every file's `mtime` is at least 24 h old and not in the future.

### System-call seams

`observability/cleanup.py` does its work in the process of `t3-quality.py` and calls `fcntl.flock`, `os.rename`, `os.unlink` and `os.rmdir` through the module attribute. The scan takes no lock. Per task the order is: `fcntl.flock(fd, LOCK_EX | LOCK_NB)`, checks, one `os.rename` into `.cleanup`, `os.unlink` for each file, `os.rmdir` of the coordinator, of the project and last of the `.cleanup` entry. `observability/store.py` keeps `fcntl.flock` through the module attribute. Red builds barriers with a child process that patches these attributes and then runs the real script with `runpy`. No production flag exists for tests.

`directory()` retries for up to two seconds in total per process of an automatic recorder. Measure time inside the child around the script, because process start is slow on a loaded machine, and use bounds that separate one budget from three without a tight limit.

## 6. Isolation table

The unit is the class. Kinds and the structural rule are in `design.md`, "Test isolation". The first statement of `setUp` or `setUpClass` can be an expression or an assignment, for example `self.home = isolate_home(self, metrics=True)`. A direct call `Base.setUp(self)` of a verified fixture counts like `super().setUp()`.

**`helper`**: Blue adds the call as the first statement to exactly these classes. Later code in the same `setUp` that sets its own HOME stays.

- `plugins/t3-cr-loop/scripts/test-cr-contributions.py`: `ReviewCapture`
- `plugins/t3-tri-plan/scripts/test-blind-v2.py`: `Blind`
- `model-settings/`: `test_bridge.NativeFixture`, `test_launch.LaunchIntegration`, `test_personal_feedback.PersonalFeedback`, `test_research.ResearchPreferencesTest`, `test_settings.PanelTests`
- `observability/`: `test_comparisons.Comparisons`, `test_contribution.Contributions`, `test_contribution_races.CaseWrites`, `test_insights.Insights`, `test_observations.Observations`, `test_quality.Quality`
- `recommendations/test_recommendations.Recommendations`
- `retry/`: `test_panel.RetryPanelTests`, `test_retry.RetryEngine`
- `tests/`: `fixtures/standing/support.Sandbox`, `sidebar_support.SidebarFixture`, `standing_group_support.GroupFixture`, `test_drift.DriftAndWatchdogTest`, `test_flow.FlowFixture`, `test_groups.ProjectGroupInvariantsTest`, `test_install.Installation`, `test_invocation_error.TestInvocationErrorAC8` (with `metrics=True`), `test_kenotex_signal.KenotexSignalTest`, `test_policy.Policy` (new `setUp`), `test_reconcile.ReconcileSuiteTest`, `test_sidebar_unit.RepositoryCase`, `test_standing_store.StandingCase`, `test_stop_guard.StopGuardSuiteTest`, `test_test_gate.WorkflowTestGateIntegrationTests`, `test_transport.TransportSuiteTest`, `observation_support.ObservationFixture` (Red)

**`fixture`**: every class that inherits from one of them, directly or through a listed fixture.

**`exempt`**: no path to a recorder.

- `benchmarks/test_replay.Replay`, `model-settings/test_launch.LaunchTests` (patched `Popen`), `observability/test_review_stats.ReviewStats`
- `tests/`: `test_autonomous_audit.ViewModel` and `.OfflinePage`, `test_cross_repo.CoordinatorIntakeTests`, `test_cross_repo_unit.Files` with its subclasses, `.ProbeTests` and `.ShapeTests`, `test_loopback_unit.LoopbackHelpers`, `test_peer_inquiry_unit.CanonicalIds`, `.ClosedShapes`, `.Gates` and `.Probing`, `test_retirement_listing_unit.RunCounts`, `.Pages`, `.ActiveChildren`, `.Projects`, `.RecordedProjects` and `.Unit`, `test_retirement_plan_unit.PlanFacts`, `test_retirement_unit.ArchivePredicate`, `test_routing_diagrams.RoutingDiagrams`, `test_settlement_unit.Ownership`, `.ReceiptState`, `.Reaching` and `.GroupChanges`, `test_sidebar_unit.ExtractedRulesTest` and `.ObservationsTest`, `test_standing_group_rules.PermitFormTest`, `test_test_gate.ClassifierTests`, `test_test_scope.ScopeTests` (starts only `git` and the scope helper), `test_webpanel.Shell` and `.Launch`
- `test_observation_isolation.ObservationIsolation` (the guard passes an explicit environment to each child)
- `plugins/t3-tri-plan/scripts/test-review-budget.pl`, `model-settings/test_i18n.mjs`, `tests/test_autonomous_panel_web.mjs`

An exemption is a claim. Red checks it against the source. A wrong one is reported to the Host with the evidence and moves to `helper`.

**`shell`**: `plugins/t3-cr-loop/scripts/test-t3-cr-context.sh`, `test-t3-cr-standing.sh` and `test-t3-cr-state.sh`, `plugins/t3-tri-plan/scripts/test-t3-tri-plan.sh`, `scripts/test-t3-autonomous-state.sh`, `scripts/test-t3-handoff.sh`, `scripts/test-t3-workflow-state.sh`. Each has the line `export HOME="$TMP/home"` after `TMP=$(mktemp …)`. Before it only comments, `set`, assignments, `trap`, function definitions and `mkdir` are allowed, and `mkdir -p "$HOME"` follows it.

Not test files although the name matches: `policy/test_gate.py`, `policy/test_scope.py`.

Blue adds no new `TestCase` class and no new discovered test file, because the guard table is complete. New unit tests are methods of existing classes. If a new class is unavoidable, report it.

## 7. File lists

Red (integration): `tests/test_shadow_policy.py`, `tests/test_delivery_feedback.py`, `tests/test_phantom_cleanup.py`, `tests/test_observation_isolation.py`, `tests/observation_support.py`.

Blue implementation and documents, and Blue tests: the literal lists in `tdd-paths.json`. Everything else is frozen. The only assertions that Blue changes in existing tests are those of `tests/test_policy.py` that read a comparison from the optional path of `configure()`.

## 8. Rules for both roles

- Never run a suite or a command of this repository with the user's real `HOME`. Start each with `env HOME=<temporary directory>`. Never read, write or clean the real `~/.t3-workflow-observations`. Never run `cleanup-phantoms --apply` outside a temporary HOME.
- Run only the affected files. The machine is heavily loaded, so use generous time limits and no more than two test processes at a time.
- Do not touch `kerrigan/`, `buildoutputs/` or visual-judge files.
- Bounded waits only. Every barrier and child process has a time limit and is cleaned up.

## 9. Host rulings during Stage 2

These settle points that the sections above leave open. They change no requirement.

1. **`observed-task`**: every valid `result` or `gate` row of the exact scope is evidence, whichever command wrote it, because the bound Worker's own `result` command also writes a row. An unbound flow record still wins. `start`, `command`, `schema`, `script`, `receipt`, `recovery`, quality and feedback rows do not count.
2. **Unsafe store root in `cleanup-phantoms`**: a named project is `kept` with `unsafe-path`. Without a named project the command has nothing to report on and is refused with `storage-unavailable`. A named project without a store is `missing`.
3. **Exit code**: exit 1 for a remaining entry applies to `--apply` only. A preview that reports an `interrupted` entry has done what it reported and exits 0. A preview takes no lock, so it never reports `busy`.
4. **Evidence check after the commit**: evidence that cannot be checked, for any exception, gives a `derived` event, in agreement with `assessmentStatus: "invalid"`. An evaluator that fails after a successful check stores no event.
5. **Two policy events in one task** stay ambiguous and excluded, as `references/insights.md` states. `test_derived_floor_is_never_a_downgrade` imported its Critical row into a task that already had one, against this rule. The row now has its own task. No assertion changed.
6. **A group- or world-readable file is `unsafe-path`**, also with an unknown name, because `unsafe-path` comes first in the order of reasons and `test_unsafe_paths_are_kept` already expects it for mode 0644. `test_named_project` created its unknown entry with the default mode 0644, so it met that rule and not `unknown-entry`. The fixture now uses mode 0600. No assertion changed.
7. **Lines before the shell HOME export**: `export NAME=value` is an assignment, and the body of a multi-line function is part of its definition. The guard rejected both, against section 6, and now accepts them. Every other command there is still an issue.
8. **Kerrigan tests of `main`** (added by the rebase): all fixtures inherit from `CrossRepoFixture` and count as `fixture`. `test_kerrigan_delivery.Passing` and `test_kerrigan_unit.Filter` are `exempt`, because they call only `inbox.passes()` with dictionaries.
