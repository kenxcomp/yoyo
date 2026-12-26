# PRD: Cross-Repo Coordinator Discovery, Handoff & Fallback Dispatch

Target branch: `main`. Baseline: `9d6ba615d434b802e166faaefabc99c3d7eb0db8`. Workflow tier: full TDD. CR tier: standard. Implementation and publishing are authorized.

The sections from "Summary" through "Remaining Assumptions" are copied verbatim from the user-confirmed launch command. They are the authority. Everything after them elaborates and must not contradict them. Reviews and later stages must read scope boundaries from here. The locked product decisions must not be asked again. Only a conflict with codebase facts or a new blocking trade-off may be escalated.

## Summary

Implement deterministic cross-repo coordinator discovery, handoff, and fallback dispatch in plugins/t3-workflow/.

## Goal & User Scenario
When a user presents a requirement to Repo A's /t3-branch-coordinator that requires changes in Repo B (either B-only or coupled A+B work), Repo A's coordinator queries Repo B for active coordinators and routes the Repo B portion cleanly without creating duplicate coordinators or unmanaged orphan threads.

## Locked Decisions
1. Active Coordinator Discovery & Filtering (Local Repo B): Resolve local Repo B via t3_project_list (matching workspaceRoot / local Git repo path). Treat ONLY authoritative active Project Groups (status == "active" on Repo B's disk under t3-project-groups-v1/groups/*.json) whose leadThreadId is still active (not settled, not archived) in T3 as active coordinators. Strictly exclude Dispatchers, retired Dispatchers, Workers, subagents, and unbound ordinary chat threads. Fail closed with a clear error if Repo B's group records are corrupt or unreadable (never silently dispatch). If the user explicitly named a target branch/stream in Repo B, filter by that slot; otherwise evaluate 0 / 1 / >1 across all active groups in Repo B.
2. Exactly 1 Active Coordinator Found: Align requirement boundaries and cross-repo contracts in Repo A first (and keep any Repo A work proceeding normally in Repo A's group). Then directly deliver a structured English cross-repo handoff payload (carrying locked decisions, Non-Goals, context, and source reference) asynchronously (non-blocking) to Repo B's matched active coordinator and surface the target thread link to the user. Repo B's coordinator inspects its codebase, reuses locked decisions without re-asking them, and runs its own confirmation card and dispatch.
3. More Than 1 Active Coordinator Found (>1): Pause and ask the user which active coordinator in Repo B to route to, listing each candidate's target branch, stream (if any), and clickable thread link, while offering fallback choices to create a new coordinator on Repo B's remote default branch or perform direct cross-repo dispatch if none fit.
4. Zero Active Coordinators Found (0): Ask the user to choose between two explicit options:
   - (a) Create a new /t3-branch-coordinator on Repo B's remote default branch: auto-detect Repo B's remote default branch deterministically (e.g., origin/HEAD symbolic ref, asking the user only if ambiguous/missing), launch a new top-level thread via t3_thread_launch in Repo B's projectId with worktree strategy on origin/<default-branch> (startFromOrigin: true) using HANDOFF role model resolution (falling back to default/inherited model), pre-filled with /t3-branch-coordinator and the structured cross-repo handoff payload, and return the new thread link to the user.
   - (b) Direct cross-repo dispatch: keep the Repo B task card governed under Repo A's current Project Group via the existing remote-legacy transportMode (through Repo A's confirmation card + group submit), so Repo A's Dispatcher launches the Worker in Repo B's projectId + worktree, tracks runtime state via group remote-state, routes progress/decisions back to Repo A's Main Window, and supports explicit /t3-task-cleanup settlement.
5. Cross-Environment & Autonomous Safety Boundaries:
   - Scope v1 discovery strictly to locally registered T3 projects (local Repo B). If Repo B exists only on a linked remote environment (t3_environment_links) or is not registered in T3, clearly inform the user that authoritative group records cannot be read directly and ask whether to proceed with cross-environment direct dispatch or specify a target thread manually.
   - Under Autonomous Mode (ACTIVE=1), strictly preserve the existing safety boundary that never automatically creates or sends separate tasks: cross-repo handoff, creating a Repo B coordinator, and direct cross-repo dispatch occur ONLY on interactive user trigger; unattended autonomous patrols MUST record a human-confirmation item instead of auto-dispatching to Repo B.

## Non-Goals
- No remote-machine disk probing or automated coordinator discovery over linked environments in v1.
- Do not classify unbound ordinary top-level chat threads as active coordinators.
- Do not introduce cross-group distributed locks, blocking waits from Repo A on Repo B completion, or automated cross-repo merge orchestration.
- Do not break existing group-command.schema.json, t3-flow-v1, or t3-handoff contracts.

## Remaining Assumptions
- New Repo B /t3-branch-coordinator launch resolves model via /t3-model-settings HANDOFF role first, falling back to existing defaults.
- Repo B remote default branch is probed deterministically from origin/HEAD (asking the user only when unavailable or ambiguous).
- CR tier for this task is standard (CR_LOOP_TIER=standard) within single-PR subsystem budget under plugins/t3-workflow/.

## Completion evidence (from the launch command)
- New unit and contract tests for deterministic Repo B coordinator discovery covering 0, 1, and >1 active Project Groups, branch/stream filtering, exclusion of settled/archived/Dispatcher/Worker/ordinary chat threads, fail-closed handling on corrupt or unreadable group records, and unregistered or remote-only Repo B signaling
- New contract tests verifying unique-match structured cross-repo handoff delivery, remote default branch auto-probe and /t3-branch-coordinator launch parameters (including fallback when remote HEAD is ambiguous), remote-legacy cross-repo dispatch and explicit cleanup bindings under Repo A's group, and Autonomous Mode (ACTIVE=1) guard refusing unattended cross-repo auto-dispatch
- Existing regression suites pass cleanly on FINAL_SHA: plugins/t3-workflow/tests/test_groups.py, test_flow.py, test_transport.py, test_sidebar.py, test_install.py, plugins/t3-workflow/scripts/test-t3-handoff.sh, and plugins/t3-workflow/scripts/test-t3-autonomous-state.sh
- Per-ID TDD Red-to-Green proof recorded, Stage 2 Plan Calibration status passed, Stage 3 /t3-cr-loop (tier=standard) converged cleanly, and GitHub PR opened with verified base=main and head == VERIFIED_SHA

---

## Background (observed in the current code and host)

Paths are relative to `plugins/t3-workflow/` unless they start elsewhere. Verify each before relying on it.

- B1. Group records: `<git-common-dir>/t3-project-groups-v1/groups/<slotKey>.json`. `communication/group_store.py` `scan_groups(strict=True)` raises on any corrupt, unsafe or misnamed record and returns `[]` when the store does not exist. `find_groups` filters by `targetRef` and `stream`; an omitted `stream` there matches every stream, while `group board --target X` alone means the unnamed default slot. `validate_group_record` does not check `status`.
- B2. A group record holds `leadThreadId`, `leadLink`, `project`, `environment` (either `local` or this machine's own environment ID), `targetRef`, `stream`, `activeDispatcherThreadId`, `retiredDispatchers`, `historicalExcludedWorkers` and `tasks`. `groups._collect_excluded_workers` computes the Worker set. `sidebar/records.py` gives thread roles per repository without locks and keeps unreadable records as errors.
- B3. `scripts/t3-handoff-thread.sh` `analyze_coordinators` already matches coordinators for one slot, but its contract differs from this feature: it also accepts unbound pending windows by title, it treats a lead that is missing from the thread listing as alive, and it needs a target branch. Its behavior is covered by `scripts/test-t3-handoff.sh` and must not change.
- B4. `t3_project_list` returns `{"projects": [{"id", "title", "workspaceRoot", "repositoryIdentity", "archivedAt", "deletedAt", ...}], "nextCursor"}`. Several projects can point into one repository, a project folder may not be a Git repository, and a folder can be a clone of the same remote at another path. `t3_environment_links` returns `{"environmentId", "links": [...]}`.
- B5. `t3_thread_list` leaves out archived threads, is paginated (`nextCursor`, `total`) and is per project or `allProjects`. `t3_thread_read` returns `thread.settled`, `thread.archived`, `thread.status` and `worktreePath`. `sidebar/observations.py` has strict loaders for saved host results.
- B6. Python in this plugin never calls T3 MCP tools itself. Host results are saved to private files by the agent and passed to a CLI, which returns exact `hostCall` arguments. `communication/transport.py` and `scripts/t3-handoff.sh` are the only code that starts the `t3` CLI or ACP transport.
- B7. A coordinator launched with `t3_thread_launch` has a thread ID that starts with `mcp:launch:`, the same prefix as Workers and Dispatchers. After bootstrap it is a normal `leadThreadId`. Any filter by this prefix would drop real coordinators.
- B8. `model-settings/panel.py handoff --repo <repo>` prints the saved `HANDOFF` role as `provider<TAB>model<TAB>option=value`, or nothing when the role is unset. Settings scope follows the repository given in `--repo`.
- B9. `group submit` accepts `task.launch` with `transportMode: "remote-legacy"` and an arbitrary `payload` object without validating it (only `local-v2` payloads are validated). `references/group-command.schema.json` is closed and must not change. The payload is frozen in the immutable command envelope.
- B10. `group remote-state` stores `environmentId`, `workerThreadId`, `remoteThreadId`, `activeRemoteRunId`, `awaitingRemoteRecheck`, `status`, `worktreePath` and `launchClientRequestId` for a `remote-legacy` task. It does not validate them. `freeze-cleanup`, `bind-cleanup`, `cleanup-receipt --from-dispatcher` and `settle-cleanup` already support `remote-legacy` and refuse a mismatched worker, worktree or environment.
- B11. `skills/t3-branch-dispatcher/SKILL.md` describes `remote-legacy` as a remote or cross-machine Worker. Direct dispatch to a local Repo B uses the same mode with this machine's environment. A Worker in Repo B cannot find Repo A's group through its own Git common directory, so it must not get grouped `_routing` or `t3-flow` sidecar instructions. It reports by thread message with the legacy card (`references/coordinator-templates.md` Section B).
- B12. `skills/t3-coordinator-cleanup` treats a Worker by its environment. For a local `remote-legacy` task in another repository it reports the path as foreign or needs an already settled cleanup.
- B13. Autonomous session files live outside the repository and are read by `scripts/t3-autonomous-state.sh status|show --group --target-ref`. `queue-pending` writes a human-confirmation item with `threadId`, `threadLink`, `blockingPoint`, `riskReason`, `impactAnalysis`, `options`, `recommendedOption` and optional `category` and `dedupeKey`. The session does not say whether the current turn was started by a user or by a patrol. An `ACTIVE=1` session with a user typing in the window is a normal, allowed state.
- B14. `group submit` accepts `authSource: "autonomous-policy"` for `task.launch`. Standing rules never authorize `task.launch` (`communication/contracts.py`).
- B15. `git symbolic-ref refs/remotes/origin/HEAD` is a local cache that can be missing or stale. `git ls-remote --symref origin HEAD` asks the remote.

## Functional requirements

### R1. Repo B resolution
- R1.1 Input is a path, a project ID, or an unambiguous name given by the user, plus the saved `t3_project_list` result and, when needed, `t3_environment_links`. Matching is by project ID, workspace root or the same Git common directory. A title or remote URL alone never selects a project silently.
- R1.2 The result distinguishes at least: local and registered, remote-only, not registered, ambiguous, and Repo B equal to Repo A. Archived or deleted projects do not count as registered. Repo B equal to Repo A returns to the normal same-repo flow.
- R1.3 Incomplete or malformed host results are errors, never an empty result.

### R2. Discovery
- R2.1 Read-only. It writes no file, takes no lock that creates files, and starts no network call in Repo B.
- R2.2 A candidate is an active group whose lead has fresh host evidence of not being settled and not archived. A lead that is missing from the evidence is not silently counted as active or as absent. The design must define the outcome.
- R2.3 A lead that any readable record names as Dispatcher, retired Dispatcher or Worker is never a candidate.
- R2.4 Any corrupt or unreadable group record fails the whole discovery with a clear error, even when another slot was requested.
- R2.5 The slot filter follows the existing canonical `(targetRef, stream)` semantics. The design must define what a branch without a stream means when the user named only the branch, without hiding a named-stream coordinator from the user.
- R2.6 The output is machine-readable, has a stable outcome for 0, 1 and more candidates and for every signal in R1.2, and carries target branch, stream, group ID, thread ID and link for each candidate.

### R3. Handoff to one coordinator
- R3.1 The payload is structured English Markdown or JSON with a version marker, source reference (Repo A project, group, lead thread and link), goal, locked decisions, Non-Goals, context, cross-repo contracts, acceptance evidence and remaining assumptions. It tells the receiver to inspect its codebase, not to re-ask locked decisions, and to run its own confirmation card and dispatch.
- R3.2 Delivery is one queued `t3_thread_send` with a stable `clientRequestId`, so a retry after a lost reply does not deliver twice. Repo A never waits for Repo B.
- R3.3 The target is rechecked right before delivery. If the group closed, was taken over, or the lead was settled or archived since discovery, nothing is sent and discovery runs again.
- R3.4 The receiving coordinator skill has a short intake rule for this payload.

### R4. New Repo B coordinator
- R4.1 The default branch probe returns a branch only when the evidence is unambiguous. Missing, stale or conflicting evidence returns a signal that makes the coordinator ask the user.
- R4.2 The CLI returns the exact `t3_thread_launch` arguments: Repo B `projectId`, worktree strategy on `origin/<default>` with `startFromOrigin: true`, model from the `HANDOFF` role when saved and otherwise no model field or the existing default, a stable `clientRequestId`, and a first message that starts with `/t3-branch-coordinator` followed by the payload.
- R4.3 It must not create a second coordinator for a slot that already has an active group, except when the user chose that explicitly from the more-than-one case. The design must define this case, because `group bootstrap` refuses a second lead on the same slot.

### R5. Direct cross-repo dispatch
- R5.1 The Repo B task is submitted to Repo A's group as `task.launch` with `transportMode: "remote-legacy"` and a frozen payload that names Repo B's project, repository, base and environment, so the Dispatcher cannot launch it in Repo A by mistake.
- R5.2 The Dispatcher launches the Worker in Repo B, records it with `group remote-state`, routes progress and decisions to Repo A's Main Window, and settles it only by an explicit `task.settle` with the existing `remote-legacy` cleanup.
- R5.3 The Worker, worktree and environment binding must be checkable against the frozen Repo B target. A mismatch is refused.
- R5.4 Cross-environment direct dispatch, after the user chose it, uses the same path with the linked `environmentId` and without any claim about Repo B's local disk.

### R6. Autonomous guard
- R6.1 With an active session, handoff, new coordinator and direct dispatch need an explicit statement that the current turn was started by the user. Without it the CLI refuses and returns a ready `queue-pending` item.
- R6.2 The guard is enforced in code for each of the three routes, not only in prose. `authSource: "autonomous-policy"` or a standing rule can never submit a cross-repo launch.
- R6.3 Unreadable or damaged session state refuses. No active session leaves the interactive flow unchanged.

### R7. Skills and docs
- R7.1 The `t3-branch-coordinator` and `t3-branch-dispatcher` skills get a short section. Details live in one on-demand reference file. Asking the user stays in the coordinator skill, in the user's language.
- R7.2 New runtime files are registered in `scripts/install-skills.sh` and covered by `tests/test_install.py`. `README.md`, `README_CN.md` and both plugin READMEs stay in step.

## Compatibility
- Existing schemas, record versions, receipts, lock order, command names, output keys and exit codes do not change. `t3-handoff.sh` output and routing do not change.
- Existing `remote-legacy` tasks without a cross-repo payload keep working in every command.
- Python 3 standard library, Bash 3.2 and core Perl only. No new dependency.
- New production files stay below 500 lines. Files that are already above the limit get only minimal hooks.
- Target size: at most about 12 production files and 600 to 800 production lines. If the design needs more, it must say why and what could be cut.

## Acceptance criteria
- AC1. Discovery on Repo B with 0, 1 and more active groups returns the matching outcome. Closed groups, settled leads and archived leads do not count.
- AC2. A branch or branch and stream filter selects exactly the named slot by the rule of R2.5.
- AC3. Dispatchers, retired Dispatchers, Workers, subagents and unbound chats never appear as candidates. A lead whose ID starts with `mcp:launch:` does.
- AC4. A corrupt, unreadable, unsafe or misnamed group record in Repo B, or incomplete host evidence, fails closed with a clear error and no host call.
- AC5. Unregistered, remote-only and ambiguous Repo B each return their own signal and no host call.
- AC6. One match gives one queued send with the structured payload and a stable `clientRequestId`. The same request again gives the same call. A target that changed since discovery gives no call.
- AC7. The default branch probe covers agreement, missing, stale and unreachable `origin/HEAD`, and a default branch other than `main`.
- AC8. The new coordinator launch has exactly the arguments of R4.2, with and without a saved `HANDOFF` role.
- AC9. A cross-repo `remote-legacy` task goes through submit, claim, launch, `remote-state`, `task.settle`, cleanup receipt and settlement in Repo A's group. A Worker, worktree or environment that does not belong to the frozen target is refused.
- AC10. With an active session and no user trigger, all three routes refuse and return a valid `queue-pending` item that `t3-autonomous-state.sh` accepts. An autonomous or standing cross-repo `task.launch` is refused by `group submit`.
- AC11. Every existing suite named in `CLAUDE.md` passes without weakened assertions.

## Open technical questions for the design
1. Where the new logic lives (for example a new `t3-flow.py group` subcommand set or a separate small CLI) and how it reuses `scan_groups`, `sidebar/records.py`, `sidebar/observations.py` and the handoff payload builder instead of copying them.
2. Which host evidence proves that a lead is active (listing, read or both), how fresh it must be, and how a missing lead is reported.
3. The branch-only filter of R2.5.
4. How R3.3 is checked in the delivery step, and what window remains between the check and the send.
5. How the default branch probe treats a stale local `origin/HEAD` and an unreachable remote.
6. Where the cross-repo target is frozen for `remote-legacy` and which existing functions check it, with the smallest change to `group_commands.py` and `group_receipts.py`.
7. How a turn states that a user triggered it, what this statement can and cannot prove, and how `group submit` stops an autonomous cross-repo launch when the payload does not declare itself as cross-repo.
8. What `t3-sidebar.py` and `t3-coordinator-cleanup` do with a local `remote-legacy` Worker in Repo B, and whether anything there must change now.
