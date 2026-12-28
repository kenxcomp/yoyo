# Execution plan: Native UI Bridge Layer 1

Requirements and locked decisions are in `prd.md`. The contract is in `design.md` (invariants I-1 to I-10 and the acceptance table). Paths are relative to `plugins/t3-workflow/` unless they start with `plugins/`, `docs/`, `README`, `CLAUDE.md` or `.trellis/`.

## Scope boundaries

`prd.md` holds the Locked Decisions, Non-Goals and Remaining Assumptions verbatim in English. Stage 3 passes those three sections through `--scope-brief`. Two later product decisions are settled as well: (F1) pairing lasts for the current renderer session and reconnects automatically across bridge restarts, and (F2) a companion-owned helper is an installation dependency for embedded mode, built in the Layer 2 repository.

Do not change `buildoutputs/` or `observability/`. Do not build a renderer or the helper. Do not reopen these accepted limits:

- (a) A write to the workflow state between the Worker's `check-inputs` and a later removal is not detected. This is today's behavior of the shared cleanup skill.
- (b) Leftovers of a crash during create or plan are listed and kept. The bridge removes nothing.
- (c) The size is above the PRD target: 15 production files and at most 3,000 production lines.
- (d) Cleanup sizes, push updates and cancellation of running operations are not in the first version.

## File ownership

| Owner | Files | Work |
| --- | --- | --- |
| Red | `tests/native_bridge_support.py`, `tests/test_native_bridge_transport.py`, `tests/test_native_bridge_lifecycle.py`, `tests/test_native_bridge_snapshots.py`, `tests/test_native_bridge_writes.py`, `tests/test_native_bridge_instructions.py`, `tests/test_native_bridge_authority.py`, `tests/test_native_bridge_adoption.py`, `tests/test_native_bridge_capability.py`, `tests/test_native_bridge_fallback.py` | Business tests through the real CLI, HTTP listener, control socket, stores and Git repositories |
| Blue | `nativebridge/`, `scripts/t3-native-bridge.py`, the owner changes below, `tests/test_native_bridge_unit.py`, `tests/test_native_bridge_contract.py`, `tests/test_install.py`, references, skills, installer, plugin metadata, READMEs, `docs/agent-architecture.md`, `CLAUDE.md` | Implementation, unit tests, documentation |

The lists do not overlap. Blue may change `tests/test_install.py` only to add the new runtime files. All other existing tests stay unchanged, including `retry/test_retry.py` and `retry/test_panel.py`.

Production files of the package (14, plus the CLI): `__init__.py`, `paths.py` (private directory, discovery), `lifecycle.py` (locks, start, drain, idle), `control.py` (socket, leases, start check), `contexts.py`, `capability.py`, `server.py` (transport and headers), `router.py` (operation table, envelope), `operations.py` (journal, confirmations), `hub.py`, `project_groups.py`, `audit.py`, `retry_adapter.py`, `model_settings.py`.

Changes in existing owners are small and optional for current callers:

| File | Change |
| --- | --- |
| `retry/store.py`, `retry/snapshots.py` | Wait limit, start check, given snapshot, session and backup IDs, a checkout lock that is already held, no repository-wide prune, and the corrected order in `cleanup_session_worktrees` for all callers |
| `model-settings/settings.py`, `model-settings/profiles.py` | Wait limit, start check, revision-only result, display values without a catalog |
| `policy/preferences.py`, `autonomous_audit/confirmations.py`, `standing/store.py` | Start check, and a wait limit where the lock blocks today |
| `autonomous_audit/sessions.py`, `sidebar/records.py` | Bounded enumeration for the bridge |

Red uses only commands, routes, exit codes, output keys, reason codes and record shapes, which step 1 freezes. Barriers and process ends use a wrapper for `git` on `PATH` or a patch in a child process. No production flag is added for tests. A simulator plays the Layer 2 helper and renderer.

## Steps

1. Write `references/native-ui-bridge.md`: routes, control operations, action variants, limits, error and reason codes, sample-only examples. Freeze the test IDs in the TDD contract. Record the baseline of the affected suites.
2. Desktop check with the installed T3 Code 0.1.17 or newer (see "Desktop gate"). Record the result before step 6.
3. Red writes the tests. New behavior is Red because the CLI and package do not exist. The cleanup order in `retry/store.py` is Red against today's code. Retained behavior is recorded as preserved, never as Red.
4. Blue: `paths`, `lifecycle`, `control`, `server`, `router`, `contexts` and the CLI (AC1 to AC3).
5. Blue: `capability` and the five read projections (AC4, AC9). These two parts can run in parallel.
6. Blue: hub and group instructions with `settle-preview`, and the message rules in the Kerrigan and coordinator skills (AC6, AC7).
7. Blue: `operations`, the start check, then the audit and settings writers with the group lock (AC5).
8. Blue: the owner corrections in `retry/`, first the cleanup order alone with the existing retry suites, then the retry adapter and adoption (AC8).
9. Merge Red first, confirm Red, merge Blue, confirm Green for each ID.
10. Documentation, skill routing (embedded entry only when the detector says `embedded`), installer list, plugin metadata, READMEs in both languages, ADR and the new commands in `CLAUDE.md` (AC10, AC11).
11. Run the verification below on the final commit.

Do not release between steps 4 and 9.

## Test and acceptance mapping

The complete case list of each row is in the acceptance table of `design.md`. It is part of this plan.

| Acceptance | Red business proof | Blue proof |
| --- | --- | --- |
| AC1 | `test_native_bridge_transport.py`: raw sockets against the real listener | Header and framing table |
| AC2 | `test_native_bridge_transport.py`, `test_native_bridge_writes.py` (revocation) | Directory and staging cases |
| AC3 | `test_native_bridge_lifecycle.py`: real processes, signals and locks | Drain and idle rules with a fake clock |
| AC4 | `test_native_bridge_snapshots.py`: file, ref and index inventory before and after each read | Projections of damaged and partial input |
| AC5 | `test_native_bridge_writes.py`: panel and bridge writes on equal fixtures, races, repeats | Journal and precondition table |
| AC6 | `test_native_bridge_instructions.py`: messages through the real Kerrigan and group commands | Message builder, label and limit checks |
| AC7 | `test_native_bridge_authority.py`: route inventory, confirmations, settle handoff | Confirmation expiry and binding |
| AC8 | `test_native_bridge_adoption.py`: real `RetryStore`, Git and process ends | Adoption table |
| AC9 | `test_native_bridge_capability.py`: one case for each reason | SemVer precedence |
| AC10 | `test_native_bridge_fallback.py` and the existing panel, owner and skill suites | - |
| AC11 | `test_install.py` with temporary targets | `test_native_bridge_contract.py`: reference and router agree |

Affected retained behavior: the three panels and their CLIs, `RetryStore` for the panel and `t3-retry.py`, `Settings.change` and `save_preferences`, confirmations and standing rules, sidebar records, group creation and `task.settle`, Kerrigan replies and requests, coordinator retirement, and the installer.

## Implementation checks from the design review

- [ ] D10 [SHOULD_FIX] {"entrypoint":"POST /v1/retry/action, POST /v1/models/action and the CLI stop command against the running service with real stores","expected":"The request returns busy within the limit, the owner records and Git refs are unchanged, other modules still answer, and stop ends the service within the drain budget with no remaining process.","invariant":"A direct bridge write waits for an owner lock only up to its configured limit, then returns busy with no effect, and a waiting request never blocks service shutdown.","scenario":"A separate process holds the retry store lock, the checkout adoption lock, the model-settings lock or the strategy lock in turn while a bridge write is sent, and stop is then requested."}
- [ ] D8 [SHOULD_FIX] {"entrypoint":"Submit through the actual T3 0.1.17 or newer custom frontend composer, read the saved transcript through t3_thread_read, and invoke t3-kerrigan.py reply and accept --reply.","expected":"The normal and fresh strict messages pass the existing transcript and receiver checks and produce matching accepted reply records. The queued strict message produces no accepted reply and prompts for fresh human confirmation.","invariant":"Only an actual T3 user message in the designated hub thread can authorize the existing reply path, and a strict reply requires fresh eligible input.","scenario":"Have the hub print the complete item in an earlier run. Submit the bridge's normal instruction and then a strict instruction to an idle hub after the second confirmation. Repeat the strict case with a queued submission."}

Notes on these rows, which are copied unchanged from the ledger:

- D10 uses a helper process that holds each lock. It also needs a check that no bridge path reaches a lock without a limit.
- D8 needs the installed desktop app. See the next section.

## Desktop gate

D8 and the desktop part of AC2 cannot be proven by fixtures or by the simulator. They need the installed T3 Code, a custom frontend and the user's desktop session. Layer 2 does not exist yet.

- [ ] Verify with a minimal local test page or an unmodified T3 frontend build, outside the repository, that the preflight and the first request from `t3code://app` reach the bridge.
- [ ] Verify D8 with real messages in a separate test hub. Do not answer real pending items and do not change the user's frontend choice without asking the coordinator first.
- [ ] Record each part as proven or open. An open part is reported to the coordinator through `decision.required`. It is never counted as Green and never replaced by a fixture.

Until both are proven, no document says that the embedded UI works. Without a live lease the detector never returns `embedded`, so users keep the panels and chat.

## Mandatory guards from the design review

The Coordinator closed the review after five rounds with `dispose_and_close_review` and asked for proof of the retry recovery rules by tests in Stage 2. The last design revision (D18) had no independent review. **These guards are therefore conditions for Stage 2, not suggestions.** If one cannot be made green as the design describes, stop and report plan drift. Do not weaken the test.

- [ ] D1, I-3: `test_native_bridge_writes`: Hold each owner lock, admit a confirmed write, revoke the lease over the control socket, release the lock: lease_revoked and no owner effect. Revoke after the start check: the owner write completes or rolls back.
- [ ] D2, I-6: `test_native_bridge_writes`: Send the same operation ID twice, with another payload and after a restart: the recorded outcome, operation_conflict and operation_expired, and never a second owner effect.
- [ ] D3, I-8: `test_native_bridge_lifecycle`: Register a repository without Kerrigan or Yoyo records, restart the service and read it again without a new command.
- [ ] D4, I-10: `test_native_bridge_authority`: Real cleanup path: after the lead submitted the settle command, add a child resource, move a child HEAD or mark a child as retain; check-inputs reports a change and nothing is deleted.
- [ ] D5, I-6: `test_native_bridge_adoption`: Interrupt an adoption with keepOthers between the checkout change and the final record, restart and finalize: every candidate worktree remains and no patch is applied twice.
- [ ] D6, I-6: `test_native_bridge_adoption`: Change a candidate after adoption; stop after the first removal, and in a second run inside a removal, once with the .git file gone. The saved post-cleanup ref keeps the changed content, a complete repeat finishes, and a changed or unreadable directory is retained.
- [ ] D7, I-5: `test_native_bridge_instructions`: Feed the numbered, branch and interrupted continuation of a request through the real Kerrigan commands, also for a prompt that only the embedded view has shown.
- [ ] D11, I-9: `test_native_bridge_lifecycle`: Stop, signal and replace the service during a real git apply: the owner write completes or rolls back, and the checkout is never left half-written.
- [ ] D12, I-5: `test_native_bridge_instructions`: Feed the strict free answer, a queued first revision and requests with and without a T3 project ID through the real reply and request commands with saved transcripts.
- [ ] D13, I-3: `test_native_bridge_capability`: Run one detection case for each reason of the ordered table, including a readable frontend directory with another appId and a development server; only a live lease gives embedded.
- [ ] D14, I-5: `test_native_bridge_writes`: Pause real group creation after its copy of the model settings and attempt a save for the founding thread; no successful save stays behind in the thread layer. Bind a Dispatcher while a write waits; it is refused with unchanged records.
- [ ] D15, I-4: `test_native_bridge_writes`, `test_native_bridge_snapshots`: Delete a preset with an expired catalog and a followed profile: completed result with the new revision and no second effect on a repeat. Select each of two live sessions, rotate one, and refuse a handle from another scope.
- [ ] D18, I-6: `test_native_bridge_adoption`: Edit a candidate after an unwritten interruption and resume: preview and applied patch are the same pinned result. End the process after the final session record and before the journal entry is completed: the lookup attributes the adoption to its operation only.

Retry recovery needs these additional cases in `test_native_bridge_adoption`, all against the real store:

- [ ] Every row of the adoption table is built as a real owner state. The result shown is right, and `resolve_session` accepts every offered action, with the one refusal named there.
- [ ] End the process at each durable boundary: after a candidate pin, after the pending record, after `writeStarted`, during the apply, after the final record, after each pin, record write and removal of the cleanup, and inside a removal.
- [ ] The panel and `t3-retry.py cleanup` give the same output and exit codes as before the corrected cleanup order.
- [ ] A cancelled session and a session with another winner are never shown as adopted.

Classes without a named guard:

- [ ] D9: `test_native_bridge_lifecycle`: a long `HOME` and `T3CODE_HOME` use the short socket path, and an unsafe directory is refused.
- [ ] D16: `test_native_bridge_writes`: a planned session has an empty problem and reason.
- [ ] D17: line and file budget, see below.

Further invariants: I-1 (AC1), I-2 (AC2) and I-7 (AC10).

## Verification

Smallest scope while working: the new test files, then `retry/`, `model-settings/`, `test_policy.py`, `test_autonomous_*`, `test_standing_*`, `test_sidebar*`, `test_groups.py`, `test_kerrigan*`, `test_retirement_*`, `test_webpanel.py` and `test_loopback_unit.py`. On the final commit run every command of the Verification section in `CLAUDE.md` from the repository root, without changed assertions. Independent suites may run at the same time.

- [ ] Race tests of D1, D10, D11 and D14: 20 passes in a row, stop at the first failure.
- [ ] `git diff` below `buildoutputs/` and `observability/` is empty.
- [ ] Python 3.9 and the standard library only.
- [ ] Every new production file has fewer than 500 lines. Report new and total lines against the budget of 15 files and 3,000 lines. `retry/store.py`, `retry/snapshots.py` and `model-settings/profiles.py` are already above 500 lines and get only local changes.
- [ ] No test leaves a service process, socket, worktree or lock behind.
- [ ] Published files contain no private path, token, thread ID or real project name.
- [ ] `install-skills.sh` with a temporary `--target`, then `--check` and `--uninstall`.

## Stop conditions

Stop and report through `decision.required` when a guard above cannot be met, an existing test would need another assertion, the budget is exceeded by more than 20 percent, or a change below `buildoutputs/` or `observability/` seems necessary.
