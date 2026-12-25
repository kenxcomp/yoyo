# PRD: Sidebar Thread Isolation & Webpanel environment-port Support

Target branch: `main`. Baseline: `75c8244ab1746c944cdf0adc7708e111e25115a9`. Tier: high-risk, full TDD. Status: planning only.

The four sections from "Goal & User Scenario" through "Remaining Assumptions" are copied verbatim from the user-confirmed launch command. They are the authority. Everything after them elaborates and must not contradict them. Reviews and later stages must read scope boundaries from here.

## Goal & User Scenario
Implement Phase A of sidebar organization & local HTML panel cross-device compatibility: (1) upgrade all existing local HTML panels to support T3 Code's environment-port preview target (accepting both localhost:<port> and 127.0.0.1:<port> with strict Host/Origin/token security preserved), and (2) add native T3 sidebar thread isolation & lifecycle hygiene for t3-branch-coordinator and t3-branch-dispatcher so Coordinator threads stay pinned and clean at top-level while Dispatcher and Worker threads are isolated into a single shared collapsible background group, settled on idle turns, and archived after verified task cleanup.

1. Native Mac & iOS Sidebar Clarity: Currently t3_thread_launch inherits the caller's T3 sidebar group, causing every Coordinator group to be cluttered by its Dispatcher and Worker threads (N x 3 rows). On both macOS and iOS T3 Code, the user wants a clean top list of pinned Coordinator threads and a single shared collapsible background group holding all Dispatchers and Workers across repositories.
2. Local Webpanel environment-port Compatibility: T3 Code's preview_open(target: {kind: 'environment-port', ...}) opens loopback panels as http://localhost:<port>/#<token> (sending Host: localhost:<port> and Origin: http://localhost:<port>). Existing panels (webpanel/loopback.py used by autonomous_audit and retry, plus model-settings/panel.py) currently reject localhost:<port> with HTTP 403 because they only allow 127.0.0.1:<port>. Updating all existing panels to support environment-port prepares a unified loopback transport for desktop T3 Browser and for the upcoming Phase B Coordinator Hub PR.

## Locked Decisions
1. Coordinator Top-Level Pinning: Each Coordinator thread stays as a standalone top-level thread and is pinned (t3_thread_organize action='pin'), without wrapping it in an extra outer group.
2. Single Shared Collapsible Background Group: Define one deterministic, shared T3 sidebar group constant/helper (stable UUID + clear name + Lucide icon, e.g. 'Background · Dispatchers & Workers') across repositories. Immediately after launching any Dispatcher (from t3-branch-coordinator) or Worker (from t3-branch-dispatcher), ungroup it from any inherited group and group it into this single shared background group.
3. Background Lifecycle Hygiene (Settle on Idle, Archive on Verified Cleanup): Empirical T3 Code probes verified that snooze and settle both auto-clear on t3_thread_send, whereas archive rejects t3_thread_send with thread_not_sendable. Therefore: (a) Dispatcher threads call t3_thread_organize(action='settle') on themselves at turn end when idle with no remaining open work; (b) Worker threads are archived (t3_thread_organize action='archive') ONLY after task.settle cleanup verification and host settlement succeed (settle-cleanup --confirm-organized), never while active or pending; never archive an active Dispatcher.
4. Historical Sidebar Tidy Flow: Provide a safe, repeatable sidebar tidy helper/procedure (invokable from t3-branch-coordinator) that organizes pre-existing Coordinator / Dispatcher / Worker threads across projects into the above layout (pinning active Coordinators, moving Dispatchers and active Workers into the shared background group, and archiving already-settled historical Workers) without touching unrelated user threads or destroying user-managed non-coordinator groups.
5. Webpanel environment-port Support & Security Floor: In plugins/t3-workflow/webpanel/loopback.py and plugins/t3-workflow/model-settings/panel.py (and all callers: autonomous_audit, retry, model-settings), keep binding strictly to 127.0.0.1, preserve #token / X-Panel-Token, single-header validation, CSP/no-store headers, and write Origin checks. Extend Host validation to accept either '127.0.0.1:<port>' or 'localhost:<port>' (exactly one Host header), and require write Origin to equal 'http://' + matched_host (rejecting cross-host mixing such as Host: localhost with Origin: http://127.0.0.1). When --t3-preview is passed, emit preview_open-compatible target JSON: {"target": {"kind": "environment-port", "port": <port>, "protocol": "http", "path": "/#<token>"}, "open": true, "reuseExistingTab": false}. Keep open-external / plain URL fallback working (supporting both legacy {"url": ...} and new {"target": ...} launch JSON on open-external stdin, and validating both 127.0.0.1 and localhost loopback URLs). Update t3-model-settings, t3-autonomous-mode, and t3-retry SKILL.md docs accordingly.
6. Two-PR Split: Phase A ships in this PR alone; Phase B (read-only cross-repo Coordinator Hub HTML panel + chat Markdown digest for iOS) is explicitly deferred to a separate follow-up PR.

## Non-Goals
- Do NOT implement the Phase B Coordinator Hub HTML panel or cross-repo dashboard in this PR.
- Do NOT add mobile-specific canvas zoom/viewport hacks for iOS T3 Browser (cross-device UX relies on T3 native sidebar and native chat).
- Do NOT refactor Workers from top-level threads into delegate_task sub-agents, and do NOT change core Project Group state-machine or receipt contracts.
- Do NOT relax loopback binding (must remain 127.0.0.1), token fragment authentication, or same-host CSRF enforcement.

## Remaining Assumptions
- All sidebar UI organization calls (t3_thread_group, t3_thread_organize pin/settle/archive) are best-effort UI hygiene: failures or unsupported host calls emit concise diagnostic notes and NEVER block or corrupt core t3-flow.py commits, receipts, or merges.
- Keep SKILL.md entry files concise (place shared background group definitions/helpers and tidy logic in Python modules/reference docs rather than bloating SKILL.md).

## UI constraints (from the launch command)
No new visual HTML UI in Phase A; keep existing panel UX intact while switching T3 preview launch to environment-port target and isolating background Dispatcher/Worker threads in T3 native sidebar.

## Background (observed in the current code and host tools)

### Panels
- `plugins/t3-workflow/webpanel/loopback.py` is the shared HTTP shell for `autonomous_audit/panel.py` and `retry/panel.py`. `Handler._single` compares `headers.get_all(name)` with a one-element list. `server.host` is one string, `127.0.0.1:<port>`. `panel_url` accepts only the `127.0.0.1` form, `launch` prints `{"url", "open", "reuseExistingTab"}` for `t3_preview`.
- `plugins/t3-workflow/model-settings/panel.py` has its own server, `panel_url`, `open_external` and `launch`. It uses `headers.get("Host")`/`headers.get("Origin")`, so a repeated header is **not** refused there today. The locked floor requires exactly one Host and one Origin on this panel too. Its tests load the script by path (`runpy`) from the `model-settings` directory, and the module imports siblings by bare name.
- `scripts/t3-retry.py open-external` and `model-settings/panel.py open-external` read launch JSON from stdin and use only `payload["url"]`. `scripts/t3-autonomous-panel.py open-external` takes a required `--url`, which puts the token in process arguments.
- `scripts/t3-autonomous-state.sh panel` always passes `--t3-preview` and forwards the JSON line.
- All panel web code uses relative `fetch` paths and `location.hash`, so the pages do not depend on the host name.
- Existing tests that encode the old contract: `tests/test_webpanel.py`, `tests/test_autonomous_panel.py`, `tests/test_autonomous_audit.py`, `tests/test_standing_groups.py`, `retry/test_panel.py`, `model-settings/test_launch.py`, `model-settings/test_settings.py`.
- Documentation of the old contract: the three named `SKILL.md` files, `references/standing-rules.md` sections 5 and 6, and both plugin READMEs. `t3-model-settings/SKILL.md` currently forbids the environment-port target.

### Sidebar and group state
- `t3_thread_launch` has no group parameter. A launched thread inherits the caller's sidebar group. `t3_thread_group` takes `action: group|ungroup`, optional `threadId`, optional `environmentId` and `group {id, name, icon}`. Its contract says that a thread in another group needs `ungroup` first, that members repeat the same id, name and icon, and that changing name or icon updates one thread only.
- `t3_thread_organize` accepts `pin, unpin, snooze, unsnooze, settle, unsettle, archive, unarchive, mark_unread`. Omitting `threadId` addresses the calling thread. Settling the calling thread applies at turn end, and a failed turn or a queued message leaves it active.
- `t3_thread_list(allProjects: true)` pages newest first and returns for each thread at least `threadId`, `projectId`, `title`, `status`, `settled`, `snoozed`, `pinned`, optional `group {id, name}` (no icon observed), `parentThreadId`, `relationshipToParent`, `waitingForInput`, `pendingBackgroundTasks` and `createdBy`. A large installation has thousands of threads.
- Project Group records live per repository in `<git-common-dir>/t3-project-groups-v1/groups/*.json` with `leadThreadId`, `previousLeads`, `activeDispatcherThreadId`, `retiredDispatchers`, `environment`, `status` (`active`/`closed`), `tasks`, `commands`, `decisions`, `outbox`, and `historicalExcludedWorkers`. `communication/groups.py` `board` is strictly read-only and projects worker IDs from the v2 flow record. There is no cross-repository registry.
- `communication/group_receipts.py` `settle_cleanup` returns `organize_once`, then `settled` after `--confirm-organized`, and `already_settled` on replay. These return shapes are contracts covered by `tests/test_groups.py`.
- A `completed` flow task (PR delivered) is not cleaned up. Only a task whose `cleanupIntent.settled` is true, or whose status is `settled`, passed verified cleanup.
- Files named in `scripts/install-skills.sh` are checked before installation. New runtime modules and references must be added there, and `tests/test_install.py` covers missing ones.

## Functional requirements

### R1. Panel transport
- R1.1 Both servers bind only to `127.0.0.1` and accept exactly one `Host` that equals `127.0.0.1:<port>` or `localhost:<port>`. Anything else is 403 before static files, routing or token checks: other names, other ports, missing port, duplicates, `[::1]`, upper-case or trailing-dot variants.
- R1.2 A write needs exactly one `Origin` equal to `http://` plus the Host matched on the same request. Mixed pairs are 403 in both directions and never reach the app.
- R1.3 Token comparison, CSP, `no-store`, body limits, content-type rules, idle exit and each panel's status codes and localized messages stay as they are.
- R1.4 `--t3-preview` prints exactly one JSON line with the locked shape for all three panels. Plain and `--no-browser` modes keep printing the `http://127.0.0.1:<port>/#<token>` URL.
- R1.5 `open-external` accepts legacy `{"url"}` and new `{"target"}` JSON on stdin for every panel, and URLs with either host. It opens the existing panel and starts no second server. The payload is untrusted: wrong kind, protocol, path, port, type, or an ambiguous payload with both keys is refused without echoing the token. The autonomous panel's existing `--url` option keeps working.
- R1.6 The change should reduce or at least not widen duplicated security code between the two servers. The design must state whether `model-settings` shares helpers with `webpanel/loopback.py` and why.

### R2. Sidebar layout
- R2.1 One code-owned definition of the shared background group (id, name, icon) is the only source. Skills and references read it instead of repeating the UUID.
- R2.2 After a Coordinator bootstraps or re-enters a group, its thread is pinned and is not left inside a group that this workflow created or inherited. The design must say what happens when the Coordinator already sits in a group that also holds unrelated user threads.
- R2.3 Every new Dispatcher and Worker launch, in every transport mode where the launching agent can reach the thread, is followed by ungroup and group into the background group. Repeats are harmless.
- R2.4 Launch, bind and recovery order stays crash-safe. A sidebar call never comes between a launch and the durable bind that recovery depends on, unless the design shows that it is safe.

### R3. Lifecycle
- R3.1 The Dispatcher settles itself at turn end only when no open work remains. The design must define "open work" as a check on existing group state (at least open commands, open decisions, pending outbox, running workers, unfinished convergence and cleanup) that code computes and tests cover, and say what happens to a Dispatcher that is waiting for a running Worker.
- R3.2 A Worker is archived only after `settle-cleanup --confirm-organized` returned `settled` (or `already_settled` on recovery) for that task and worker thread. The existing `settle` host call stays. An interruption between settle and archive can be recovered by repeating the step.
- R3.3 No path may archive an active Dispatcher, a Coordinator, a Worker with an open or pending task, or a thread that serves another open task or group.
- R3.4 Existing return shapes, schemas, receipts, lock order and record versions stay unchanged. Any additional output is additive and the design must justify it.

### R4. Historical tidy
- R4.1 A repeatable helper turns observed threads plus Project Group records from one or more repositories into an ordered plan of host calls. It never calls the host itself and never writes group state. The agent executes the calls.
- R4.2 Classification uses recorded thread IDs. A title, a group name or a missing record is never enough to move, pin or archive a thread.
- R4.3 Unrelated user threads, subagent threads and user-managed groups receive no call. If a record is unreadable or evidence conflicts, the affected threads are left alone and reported, and other repositories still proceed.
- R4.4 Running it again after success yields no calls. Running it after a partial failure yields only the remaining calls. Live status is considered, so a thread that is running, waiting for input or has pending background work is never settled or archived.
- R4.5 The user sees a short summary before calls are made, with counts for pin, move and archive and a list of skipped threads with reasons.

### R5. Best effort
- R5.1 A failed or missing host tool produces one short note. It never changes a command status, receipt, merge decision or exit code of the core flow.

## Compatibility
- Installations update by switching plugin versions while Dispatchers and Workers are running. A new skill must work with a group record written by the baseline version, and a baseline CLI must be able to read records after the new version ran.
- A Dispatcher that never refreshes its skill keeps its old behavior and stays correct.
- Launch JSON from a panel started by the old version (`{"url"}`) still works with the new `open-external`.

## Acceptance criteria
From the launch command, to be proven on the final HEAD:
1. webpanel/loopback.py and model-settings/panel.py accept both 127.0.0.1:<port> and localhost:<port> (rejecting cross-host Host/Origin mismatches, duplicate headers, invalid tokens, and non-loopback hosts), emit environment-port target JSON under --t3-preview, and preserve open-external fallback for both legacy url and new target payloads.
2. Deterministic shared Background group helper/definition, Coordinator pinning + Dispatcher/Worker isolation + Dispatcher idle settle + post-cleanup Worker archive + repeatable historical sidebar tidy procedure are implemented with unit tests and reflected concisely in t3-branch-coordinator, t3-branch-dispatcher, t3-model-settings, t3-autonomous-mode, and t3-retry SKILL.md (and install-skills.sh if new files are added).
3. All new and affected existing test suites pass on final HEAD: test_webpanel.py, test_autonomous_panel.py, retry/test_panel.py, model-settings/test_launch.py, test_groups.py, test_flow.py, test_install.py, and new sidebar hygiene unit tests.

Observable checks that elaborate the above:
- A1 Both servers over real sockets: the full Host x Origin matrix, repeated Host, repeated Origin, missing headers, wrong port and wrong token, for static, state and write requests.
- A2 The three launchers print the same target shape for `--t3-preview`, and the output fed back into that panel's `open-external` opens the same service.
- A3 The background group definition has a valid UUID, name, Lucide icon and allowed color, and appears only once in the plugin's source.
- A4 The idle check returns "do not settle" for each kind of open work and "settle" for a drained group, from records on disk.
- A5 The archive step is offered only after confirmed settlement, and again after an interrupted run.
- A6 The tidy plan covers: active Coordinator in an inherited group, Coordinator already pinned, active Dispatcher, retired Dispatcher, running Worker, delivered but not cleaned Worker, settled Worker, already archived Worker, unrelated thread, user-managed group, subagent, thread recorded in two groups, closed group, corrupt record, and a second run with no calls.
- A7 Retained behavior: group state machine, receipts, merges and cleanup tests pass unchanged except where a test encoded the old panel contract.

Existing assertions that reject `localhost` or expect `{"url": …}` from `--t3-preview` are intentionally retired by locked decision 5. Every other existing assertion stays.

## Open technical questions for the design
1. How the idle check and the archive offer reach the Dispatcher: a new read-only `t3-flow.py group` subcommand, an additive field in existing output, or a separate script.
2. How the tidy helper receives thread observations of a large installation without loading thousands of threads into an agent's context, and how it finds the repositories to read.
3. How a retired Dispatcher and a thread of a closed group are treated by the tidy flow, within locked decisions 3 and 4.
4. What counts as proof that a sidebar group is workflow-created and not user-managed.
