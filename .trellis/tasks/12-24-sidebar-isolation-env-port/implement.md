# Implementation Plan: Sidebar Isolation and environment-port Panels

Read `prd.md` first, then `design.md`. The design is the contract. If the code or the host contradicts it, stop and report; do not adapt silently. Paths are relative to `plugins/t3-workflow/` unless they start elsewhere.

## Status and approvals

- **Design review.** Closed by user decision after round 5, the automatic limit. The round 5 fixes (D7, D10, D13) had no independent review. Write and run their guard tests before the code that depends on them.
- **Wording.** The `stage` row in design section 3.1 names only Dispatcher launches. Section 4.1 governs: a legacy Coordinator also runs `stage` before it launches a Worker.

Approving this plan approves these three points:

1. **Automatic Worker archive with a known limit.** T3 cannot check and archive in one step. A message accepted between the check and the archive is cancelled. The follow-up check restores the thread and reports that the message must be sent again. If the turn also stops in between, recovery only reports it.
2. **References from other repositories.** A hand-written command in another repository that names an archived Worker is refused when sent, and reported. `unarchive` restores the Worker.
3. **Host checks with disposable threads.** Step 1 creates at most four short-lived threads in this project, groups and pins only those threads, and archives them at the end. It touches no other thread.

The alternative to 1 and 2 is to leave cleaned Workers settled in the background group and never archive them automatically.

## Ground rules

- Python 3 standard library only. Run Python with `python3`. No new dependency.
- New sidebar logic goes in `sidebar/`. `communication/groups.py` is already over 500 lines, so only the two extracted functions change there.
- Tests use temporary Git repositories, temporary settings directories and an in-memory host. They never read or change real group records, real settings or the user's sidebar.
- Concurrency tests use real processes and barriers, never sleeps.
- `test_groups.py` and `test_flow.py` stay unchanged. If one fails, fix the code.
- Panels and sidebar behavior go in separate commits, so either can be reverted alone.

## Steps

### Step 1. Check host facts
- [ ] Check each fact in design section 3.3 with disposable threads, plus `ungroup` of a loose thread and whether group changes keep a pin.
- [ ] Two facts have not been observed yet: an archived thread can still be read, and a thread keeps `worktreePath` after its worktree is removed.
- [ ] Record the observed fields, without private titles or paths, as test fixtures for the in-memory host.
- [ ] Archive the disposable threads.
- **Stop:** if a fact is false, report it and return to planning. Do not start step 5.

### Step 2. Red contract tests
- [ ] Panels: extend `tests/test_webpanel.py`, `tests/test_autonomous_panel.py`, `retry/test_panel.py`, `model-settings/test_launch.py` and `model-settings/test_settings.py` with the design section 7 panel cases.
- [ ] Sidebar: add `tests/test_sidebar.py` and `tests/test_sidebar_tidy.py`, driven through `scripts/t3-sidebar.py` on files written by the existing commands.
- [ ] Change only the retired assertions named in design section 7.
- **Check:** new tests fail because the behavior is missing, not because of setup errors. Characterization tests of `is_open_task` pass on unmodified code.

### Step 3. Shared panel transport
- [ ] `webpanel/loopback.py`: the functions in design section 2.1, with both hosts and a request-local match.
- [ ] `retry/panel.py`, `scripts/t3-retry.py` and `scripts/t3-autonomous-panel.py`: shared stdin fallback. The autonomous `--url` option keeps working.
- **Check:** `test_webpanel.py`, `test_autonomous_panel.py`, `test_autonomous_audit.py`, `test_standing_groups.py` and `retry/test_panel.py`.

### Step 4. Model settings panel
- [ ] `model-settings/panel.py`: subclass `loopback.Handler`, remove the duplicate transport code, and keep routes, limits, status codes and localized errors.
- **Check:** all `model-settings` tests, including path-based loading.

### Step 5. Sidebar basics
- [ ] `communication/groups.py`: extract `overlay_v2_task` and `task_is_open` with no behavior change, as its own commit.
- [ ] `sidebar/layout.py`, `sidebar/records.py`, `sidebar/observations.py` and the `stage`, `pin`, `place`, `idle` and `envelope` commands.
- [ ] The confirmation check of design section 5.3, shared by `pin` and `place`.
- **Check:** definition, reading, idle and new-launch tests, including the legacy launch. Finish these before step 6.

### Step 6. Archive and tidy
- [ ] `archive-worker` and `archive-check` with the single predicate of design section 4.5.
- [ ] `sidebar/tidy.py` and the `tidy` command: work items only, with `--done` and `--limit`.
- **Check:** archive, interruption, tidy and convergence tests.

### Step 7. Installer
- [ ] Register `sidebar/*.py`, `scripts/t3-sidebar.py` and `references/sidebar.md` in `scripts/install-skills.sh`.
- **Check:** `tests/test_install.py`, plus install, `--check` and `--uninstall` with a temporary `--target`.

### Step 8. Skills and documentation
- [ ] `references/sidebar.md`: the procedure, limits and failure notes.
- [ ] Short steps and pointers in the five named `SKILL.md` files. Update the ACP fallback lists in the Coordinator and Dispatcher skills.
- [ ] `references/legacy-coordinator.md`, `references/standing-rules.md` (the `panel` row and section 6), `README.md` and `README_CN.md`.
- **Check:** no document repeats the group UUID or the old `{"url"}` preview output as current behavior.

### Step 9. Final verification
- [ ] Run every suite in the repository `CLAUDE.md` on the final HEAD.
- [ ] Open each of the three panels in T3's Browser through `environment-port` and make one harmless read in each.
- [ ] Run `tidy` twice against real listings, as a plan only. The two plans must match. Running it for real changes the user's sidebar, so that waits for the user's agreement in the Coordinator.

Steps 3–4 and 5–6 can run in parallel. One owner handles steps 7 and 8.

## Red and Blue split

| Owner | Scope |
| --- | --- |
| Red | Business tests of step 2, written from `prd.md` and `design.md` through the public commands and real sockets: Host and Origin matrix, launcher round trips, idle fixtures, archive refusals and interruptions, launch layout, tidy cases and guard tests |
| Blue | Steps 3–8, plus unit tests for `loopback` helpers, record reading, the two extracted functions and coverage computation |

## Acceptance mapping

| Criterion | Proof |
| --- | --- |
| Launch criterion 1, A1, A2 | Steps 2–4: panel suites over real sockets and three launcher round trips |
| Launch criterion 2, A3 | Step 5: definition test and single occurrence of the UUID |
| Launch criterion 2, A4 | Step 5: one idle fixture for each kind of open work |
| Launch criterion 2, A5 | Step 6: archive refusals, interruptions and recovery |
| Launch criterion 2, A6 | Step 6: tidy matrix and an empty second run |
| Launch criterion 2, skills and installer | Steps 7–8: `test_install.py` and document checks |
| Launch criterion 3, A7 | Step 9: all suites, with `test_groups.py` and `test_flow.py` unchanged |

Affected existing behavior: `--t3-preview` output, Host refusal of `localhost:<port>`, the autonomous fallback command, and the Dispatcher's `task.settle` procedure after `settle-cleanup`. Everything else stays as it is.

## Codified invariants and guard tests

- [ ] **D2, I-10** — tests/test_sidebar.py: a decision opened through group notify and still open after settle-cleanup withholds archive from both entry points
- [ ] **D3, I-10** — tests/test_sidebar.py: a started run and a queued run between read and archive both return unarchive; four interruption cases never unarchive or send
- [ ] **D4, I-13** — tests/test_sidebar.py: archive still works with a linked environment, foreign damage or a non-Git project; own-repository damage or a readable foreign reference withholds it
- [ ] **D7, I-12** — tests/test_sidebar_tidy.py: confirm a group, add an unrelated thread from another project, and assert that neither pin nor place returns ungroup
- [ ] **D10, I-8** — tests/test_sidebar_tidy.py: a non-shared-legacy launch, bound and ledger-only, interrupted at every step, ends with a loose pinned Coordinator and the Worker in the background group
- [ ] **D13, I-10** — tests/test_sidebar_tidy.py: a settled cleaned Worker in a manual group moves after confirmation, is archived by the next plan, and the plan after that is empty
- [ ] **D5, I-10** — tests/test_sidebar.py: a Worker or environment changed after cleanup confirmation withholds archive
- [ ] **D6, I-8** — tests/test_sidebar.py: resuming through group claim after confirmation and after the archive sends nothing, settles nothing again and completes the command
- [ ] **D11, I-13** — tests/test_sidebar_tidy.py: a missing project listing, an incomplete page set or an unlisted linked environment prevents group confirmation

Also keep the regression cases for D8 (a forced close never settles) and D9 (repeated host failures end the run). No repository `REVIEW.md` change is needed.

## Rollback

Revert the sidebar commits or the panel commits alone. No record needs migration. Pins and groups can stay. An archived Worker needs `unarchive` before it can receive a message.
