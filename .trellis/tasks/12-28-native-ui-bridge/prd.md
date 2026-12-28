# PRD: Unified Loopback Native UI Bridge API & T3 >= 0.1.17 Capability Fallback

Target branch: `main`. Baseline: `6a94feb6af9d763e5803222cacce1aae8d15da8d`. Workflow tier: full TDD. CR tier: standard. Implementation and publishing are authorized.

"Goal", "Locked Decisions", "Non-Goals" and "Remaining Assumptions" are copied verbatim from the user-confirmed launch command. They are the authority. Everything after them elaborates and must not contradict them. Reviews and later stages must read scope boundaries from here. The locked product decisions must not be asked again. Only a conflict with codebase or architecture facts or a new blocking trade-off may be escalated.

The approved interaction design (`UI_SIGN_OFF=completed`, 2026-12-27) and the verified facts about T3 Code v0.1.17 are in the appendix "Approved interaction contract" at the end.

## Goal

Design and implement Layer 1 of the Yoyo Native Embedded UI architecture inside the yoyo repository: a unified local loopback Native UI Bridge API plus T3 Code (>= 0.1.17) Custom Frontend capability detection with lossless fallback to existing standalone HTML panels and chat interaction.

Note: This Layer 1 task builds the Python backend Bridge API, CLI/service lifecycle, and version/capability fallback inside yoyo; it does NOT render a UI app itself (Layer 2 companion repo yoyo-t3-frontend consumes this API).

## Locked Decisions

1. Two-Layer Decoupled Architecture:
   - Layer 1 (this task, inside yoyo) exposes a single unified loopback HTTP+JSON Bridge API bound strictly to 127.0.0.1 with per-session bearer/access token authentication, strict CORS/origin validation, and zero direct disk/git access from the frontend.
   - All reads and mutations reuse existing yoyo disk state, locks, validation rules, and CLI/module contracts (kerrigan, communication/groups, model-settings, autonomous audit/standing rules, retry breakpoints). Never bypass Coordinator/Dispatcher single-writer or authorization gates.
2. Five-Module Unified Bridge API Contracts (aligned with yoyo-native-ui.md):
   - Kerrigan Hub (总台): snapshot of local repositories/coordinators on the bus, active asking item + queued items, structured options, one-line reply dispatch, new-request composer, first-use hub enablement, explicit two-step confirmation metadata for irreversible actions (e.g. merge approval), and thread-link handoff for chat-only actions (visual picking, credentials/login).
   - Project Group Board (项目组): task lifecycle segments (plan, implement, review, deliver), focus task selection, cross-link to the matching Kerrigan Hub confirmation item (single approval entry point), and explicit post-merge settle/cleanup confirmation action.
   - Autonomous Audit (自主审阅): decisions grouped by category with full option lists and risk tiers, mark-seen/confirm actions, standing auto-approve rule management (create/scope-change/revoke + usage history), and overnight patrol log view.
   - Breakpoint Retry (断点重试): dual-line conversation + code breakpoint timeline, label/save/remove round, per-model reasoning effort selection, reusable preset combos (apply/save/delete), key diff summary, and explicit two-step adoption confirmation with option to keep non-adopted candidates.
   - Model Settings (模型设置): 4-layer scope cascade (global -> project -> group -> task), 15-role model/reasoning-effort reads and saves, preset save/delete, and external-tool UI design prompt notes.
   - Explicitly keep debugging/evaluation features (retry candidate evaluation/export, issue-class/cause grouping, model recommendation profile refresh) in existing standalone web panels rather than duplicating them into the embedded bridge.
3. T3 Code >= 0.1.17 Capability Detection & Lossless Fallback:
   - Implement clean version/capability detection (detecting T3 Code >= 0.1.17 and whether the Yoyo Custom Frontend bridge consumer is enabled/connected vs older T3 versions or disconnected state).
   - When T3 >= 0.1.17 with Custom Frontend enabled: expose the unified bridge discovery/lifecycle contract for Layer 2.
   - When T3 < 0.1.17 or Custom Frontend is unavailable/disconnected: fall back losslessly to existing standalone HTML panels (model-settings, autonomous audit, retry) and standard chat/Kerrigan interaction with clear non-intrusive status and zero regression.
4. Security, Isolation & Operational Hygiene:
   - Bind strictly to 127.0.0.1 (ephemeral or managed loopback port), store discovery/token metadata in private 0600 files outside git repos, never log or return tokens in reports/chat, enforce atomic writes/locks, and handle clean startup/shutdown/reconnect without leaving zombie processes.
   - Update affected plugin docs, skills, installer manifests (install-skills.sh), and bilingual READMEs accurately.

## Non-Goals

- Do NOT build the Layer 2 T3 Code React/TypeScript frontend fork (apps/web/src/routes/_chat.yoyo.tsx, SidebarChrome.tsx, RightPanelTabs.tsx belong in the separate companion repo yoyo-t3-frontend).
- Do NOT modify T3 Code's chat engine or message rendering.
- Do NOT break or remove existing standalone HTML web panels (model-settings, autonomous audit panel, retry panel) or existing CLI contracts.
- Do NOT touch plugins/t3-workflow/buildoutputs/ or plugins/t3-workflow/observability/ (owned by parallel in-flight tasks).

## Remaining Assumptions

- Keep new production modules cleanly structured under a cohesive package (e.g. plugins/t3-workflow/nativebridge/ or bridge/) with each production file targeting <= 500 lines and clean separation between transport/auth, module adapters, and capability fallback.
- Peer inquiry authorization: if a local resource or missing peer fact blocks execution, the coordinator is authorized to run one bounded read-only peer inquiry and continue from its verified result.

Locked decisions are already aligned with the user: Stage 1 (/t3-tri-plan or written plan) MUST NOT re-ask these locked product decisions (escalate via decision.required in English ONLY if codebase/architecture facts conflict or a new blocking trade-off emerges), and MUST persist the Locked Decisions, Non-Goals, and Remaining Assumptions verbatim in English inside the committed locked plan (prd.md / design.md or planDocRef); Stage 3 (/t3-cr-loop) reads them from the locked plan and passes them via --scope-brief so review boundaries survive freshContext: true.

---

Everything below was derived from the code at the baseline.

## Verified baseline facts

Paths are relative to `plugins/t3-workflow/`.

**Shared panel shell**
- B1. `webpanel/loopback.py` binds `127.0.0.1` on a random port, checks exactly one `Host` (`127.0.0.1:port` or `localhost:port`), an `X-Panel-Token` header with `compare_digest`, and for writes one `Origin` that equals the own host. It logs nothing, limits bodies to 262,144 bytes and ends after an idle time. It has no CORS, no `OPTIONS`, one app per server with two routes, and prints its URL with the token in the fragment. `serve_until_idle` calls `handle_request` in a loop. Request threads come from `ThreadingHTTPServer`.
- B2. The three panels use it: `model-settings/panel.py` (own handler and localized errors), `autonomous_audit/panel.py` (`AuditPanelApp`), `retry/panel.py` (`RetryPanelApp`). `tests/test_webpanel.py` and `tests/test_loopback_unit.py` fix its behavior. An app offers `state()` and `handle_action(body)`. `loopback.Conflict` carries the current state.
- B3. Panels are started by an agent for one repository and one thread. The settings and retry panels receive the live model catalog, and retry also the runs of the thread, through stdin from that agent. No yoyo process can call T3 tools. Only an agent, or a T3 client such as the frontend, can.

**Hub**
- B4. `kerrigan/store.py` keeps one sealed state file with a lock under `~/.config/t3-workflow/kerrigan/` (or `T3_KERRIGAN_STATE_DIR`). `read()` returns the checked state without a lock, None before the first use, or raises `Damaged`. Writes go only through `change()`. Items have `number`, `rev`, `envelope` (`kind`, `summary`, `options`, `recommendation`, `links`, `decision`), `strict`, `source` (repository, group, target ref, stream, lead, link) and a state (`open`, `claimed`, `closed`, `info`).
- B5. `inbox.turn` confirms what the hub thread printed, increases a counter and creates a new batch. It is a write of the hub thread, not a snapshot.
- B6. `replies.reply` accepts an answer only with proof from a saved transcript: each quote is a message that a human typed in the hub thread (`createdBy: user`, `creationSource: web|mobile`, local, no sender thread; see `retirement/messages.py` `human_failure`), at least one is from the running run, and an earlier run had shown the item. A `strict` item (PR merge, destructive Git, release, deletion) also needs one fresh message that names its label. The result is one `t3_thread_send` for the agent to make. `request` and `dismiss` need the same proof. `accept --local` proves nothing itself: the coordinator claims an item with words that the user typed in its own thread.
- B7. `registry.start` needs saved T3 reads of the calling thread and the project list and runs in that thread. Enabling the hub is therefore something that a thread does (`/t3-kerrigan`), not something that a local process can do.
- B8. Without an active hub a coordinator speaks to the user in its own thread. It always writes the full text there too.

**Groups**
- B9. `communication/groups.py` `board(repo, ...)` is a read-only projection of groups with tasks, open decisions, pending commands and receipts, for one repository. It has a 2 second budget for optional Kenotex reads. `crossrepo/discovery.py`, `sidebar/records.py` and `kerrigan/inbox.py` (`survey`) already read groups of several repositories.
- B10. Only `group_commands.submit` admits commands, from the active lead thread (`lead_thread`), with an `authSource`, against closed schemas. The Dispatcher claims and executes them. `task.settle` needs the bound worker and worktree. `group_receipts` freezes a cleanup intent and settles it. No code path lets a third process approve in the name of the user.
- B11. A flow record has transport stages 1 to 3 and the state of the Worker. Direct and Standard tasks have one transport stage. Four display segments are not stored anywhere.

**Autonomous audit and standing rules**
- B12. `AuditPanelApp(ctx, source, scope)` already offers the categories, decisions with all options, digests, correction prompts, `confirm`, `rule.create|move|revoke` with a digest precondition, `audits.page`, patrols, the schedule and pending decisions. "The only place that creates a rule" is this app: a rule starts from a decision that is on display. `sessions.find` selects the session. The panel texts are Chinese.
- B13. A confirmation is bound to decision IDs and digests. Outdated input gives a conflict with the current state.

**Retry**
- B14. `RetryPanelApp(store, models, runs, origin, origin_run_id)` offers `snapshot`, `deleteSnapshot`, `saveCombo`, `deleteCombo`, `planSession`, `diffs`, `resolve`, `cleanupWorktrees` and `exportEval`. `planSession` creates worktrees and prompts. The forks are made by the agent. `resolve` with `adopt` changes the working tree and takes a backup first. `cleanup: false` keeps the other candidates. `confirm_pending` handles an uncertain adoption. A blind session hides the models until it is resolved. `t3-retry` starts only at the user's request.
- B15. State is one file per repository and thread. There is no read of all threads.

**Model settings**
- B16. `Settings(repo, thread, task, scope, models)` has `state()` and `change(request)`. Every write has a `revision` precondition and ends in `Conflict` when it is outdated. The scopes are named `global`, `project`, `thread`, `task`. For a grouped task `thread` is the group scope ID (`group-<groupId>`), which is what the user knows as the project group. `settings.DEFAULTS` has the 15 roles. Saves are checked against the live catalog.
- B17. `uiDesign` and `uiDesignPrompt` are stored by `policy/preferences.py` (`read_preferences`, `save_preferences`) with an own revision. The prompt has at most 1,000 characters.
- B18. `model-settings/bridge.py` exists and is another thing (the adapter for older settings). A new package must not collide with that module name. `model-settings`, `retry` and the scripts put different folders on `sys.path`, and `model-settings` has generic module names (`settings`, `profiles`, `batches`).

**Trust boundary**
- B19. All state belongs to one OS account. Every agent of that account can read private files, also a bridge token. Existing gates therefore never treat "has local access" as "the user said so" where it matters: they ask for the host transcript. Existing panels accept a click as a user decision only for settings, reviews, rules and retry results.
- B20. A message that the frontend sends through T3's own composer path is a real user message in that thread and meets the proof of B6. The bridge cannot create such a message. The frontend can.

**T3 Code**
- B21. See the last section of the appendix: origin `t3code://app`, `connect-src http:`, `Origin` kept for loopback hosts, `customFrontend` in the desktop settings, `serverVersion` in `server-runtime.json`, no outside signal that a custom frontend is running, and stale version files. These files are internal to T3 and can change.

## Requirements

### R1. Transport and security
- R1.1 One bridge per OS account and T3 home serves all five modules and all local repositories. It binds only 127.0.0.1.
- R1.2 Every request needs exactly one allowed `Host`, an allowed `Origin` and the bearer token, compared in constant time. The token is new for every service start. The preflight answers only allowed origins, methods and headers, and gives no data. The allowed origins are a closed list: the T3 desktop origins, plus a development-server origin only when the user configured one explicitly. No wildcard, no reflection of an unknown origin, no credentials mode. No token in a URL.
- R1.3 Requests are bounded: body size, header and read timeouts, number of parallel requests, page sizes. JSON is parsed strictly. Unknown routes, methods, fields and versions are refused. Nothing is read or changed before authentication.
- R1.4 A request never carries a path that the bridge then opens. Repositories, groups, threads and sessions are addressed by identifiers that the bridge itself has issued or found in existing yoyo records. How a repository that has no yoyo state yet becomes addressable is a design question.
- R1.5 Errors have a closed code, a short message and no token, no stack trace and no secret. The token never appears in standard output, logs, process arguments, the environment of children, reports or chat.

### R2. Lifecycle and discovery
- R2.1 A CLI under `scripts/` starts, reports, and stops the service. Starting twice gives the running service, also when two starts race. A stale record of a dead or replaced process is recognized without trusting the PID alone, and is replaced. Stopping ends the process and removes the discovery record of exactly this instance.
- R2.2 The discovery record is a private file (0600 in a 0700 folder) outside every Git repository, written atomically. It has a schema version, the address, the token and an instance identity. The design defines how the Layer 2 page, which has no file access, gets address and token without weakening R1.2 and R1.5, and says exactly what Layer 2 has to do. This is the hardest open point: a solution that needs a change in T3 Code itself is not acceptable, and a solution that hands the token to every web page is not either.
- R2.3 The service ends by itself after a bounded idle time or when it is replaced. It ends on SIGTERM and SIGINT, finishes or cleanly refuses running requests, and leaves no child process and no lock. A crash in the middle of a write leaves the existing stores as they guarantee today.
- R2.4 A consumer that loses the connection can find out whether the service restarted, moved to another port or is gone, and can reconnect without a user action when it is running.
- R2.5 The service works from an installed plugin version. After an update a running older service is recognized and replaced, never used with a newer contract without notice.

### R3. API contract
- R3.1 The API is versioned. One document describes every route, field, error code and state for Layer 2, with examples from sample data. Contract tests compare the implementation with it.
- R3.2 Reads are snapshots without side effects. In particular, reading the hub does not count as a turn, marks nothing as shown and creates no folder. Damaged, missing, busy and empty states are different results. One damaged repository or module never hides the others.
- R3.3 Every mutation carries what the user saw (revision, digest or version) and is refused with the current state when that is outdated. A repeated mutation after a lost reply has no second effect.
- R3.4 A mutation runs through the existing function, lock and validation of its module. No rule is copied into the bridge. Where a function is tied to a panel or a CLI, it is moved or parameterized with identical behavior for the existing callers.
- R3.5 Irreversible or hard-to-undo actions use two steps. The first returns what will happen and a short-lived, single-use confirmation that is bound to the action, its target and the state that was shown. The second needs this confirmation. This applies at least to retry adoption, to the settle/cleanup action and to strict hub items.
- R3.6 Structural texts such as states, reasons and error messages are stable codes, so that Layer 2 can translate them. Recorded texts of agents are untrusted data and are passed as plain strings.

### R4. Authority (follows from B6, B10, B19 and B20)
- R4.1 The bridge never creates a stronger authority than exists today. A bearer token proves a local client, not a decision of the user. Answers to hub items, new requests, hub enablement, merge approval and settle/cleanup keep their existing proof and their existing writers.
- R4.2 For these actions the bridge returns a closed instruction for the frontend: the target thread and the exact message that the frontend submits through T3's own composer path as the user's message, or a new thread to open, or a link to open. The bridge checks and binds the content first (item, version, option, strictness, target) and says how its completion will be visible. It never reports such an action as done before the existing records show it.
- R4.3 The instruction must work with the existing `t3-kerrigan`, coordinator and Dispatcher rules, including the rule that an earlier run showed the item and the rule for strict items. The design traces a normal reply, a strict reply, an item that the hub thread has not shown yet, an outdated item and a missing hub from the click to the accepted record. Skill texts are extended only where that trace needs it.
- R4.4 Actions that a panel already accepts from a click today (seen, rules, retry, settings) may run directly in the bridge, with the same preconditions as in the panel.

### R5. Modules
- R5.1 Hub: registration state (never used, active, retired, damaged, busy), the bus of repositories and coordinators, the active item, the queue in a stable order, strict and chat-only marks, handled items of the day, reply, new request with project choice, enablement. When no hub is active, open decisions of the groups remain visible with a link to their coordinator.
- R5.2 Project group: groups over all known repositories, tasks with the four segments and a display state with a reason, a deterministic focus task, detail with steps, pull request, branch, commit and run, a cross-link to the hub item of the same decision, finished tasks, and settle/cleanup with a preview of what will be removed. The approval of a merge exists only in the hub item. What cannot be derived from records is reported as unknown and never guessed.
- R5.3 Audit: the content of B12 for a selectable session, including rules and patrols without a session.
- R5.4 Retry: timeline of runs and snapshots, keep, name and remove, combos, plan with effort for each model, optional blind mode, running and finished candidates, diff summary with added and removed lines per file, adoption in two steps with keep-the-others, and an uncertain adoption. `exportEval`, evaluation flags and grouping by problem and cause are not offered. How the forks are started after `planSession` follows R4.2.
- R5.5 Models: all four layers with the effective value and its origin for each of the 15 roles, save, reset to inherited, presets, UI design mode and prompt note. Recommendation refresh, profiles and research consent are not offered.
- R5.6 Where a module needs facts that only T3 has (model catalog, runs of a thread, thread and project IDs), the design defines who supplies them, how they are validated, bounded and aged, and what is refused without them. Facts from the frontend are untrusted input and never proof of a user decision.

### R6. Capability detection and fallback
- R6.1 One read-only command and one module answer: T3 version and its source, whether it is at least 0.1.17, whether a custom frontend is configured, whether the Yoyo frontend is connected, and the resulting mode with a closed reason. Unknown, unreadable or implausible input never gives "embedded".
- R6.2 "Configured" and "connected" are different facts. Connected is proven only by a recent authenticated request of the consumer that identifies itself with a compatible contract version. It ends after a short time without requests.
- R6.3 Version comparison is numeric and handles pre-release and build suffixes. The design states how `0.1.17-beta.x` is treated and why.
- R6.4 Each mode names its fallback: the existing panel commands for settings, audit and retry, and chat or Kerrigan for the rest. The skills that open these panels use the detection only to choose the entry, in as few words as possible, and behave exactly as today when it fails, is missing or gives anything but "embedded". The panels stay available in every mode on explicit request.
- R6.5 Detection is fast and bounded, starts no service, and changes nothing.

### R7. Quality, docs and installation
- R7.1 The existing panels, their tests and all CLI contracts stay unchanged. Shared code may move only with identical behavior.
- R7.2 New production code is a cohesive package with files of at most 500 lines and separate modules for transport and authentication, lifecycle, capability, and one adapter for each module. Python standard library only, compatible with the versions that the repository supports.
- R7.3 The installer, its `--check`, the plugin metadata, the plugin READMEs and root READMEs in both languages, the affected skills, `docs/agent-architecture.md` and the repository map in `CLAUDE.md` describe the feature in step. The documents say clearly that the embedded UI needs the separate Layer 2 frontend and that nothing changes for users without it.
- R7.4 No private path, token, thread ID or real project name in published files. Examples use sample data.

## Compatibility
- Record schemas, seals, lock order, receipts, command names, output keys and exit codes of existing modules do not change.
- An installation without Layer 2 behaves exactly as today. No service starts by itself.
- An older or newer Layer 2 gets a clear version refusal instead of partial data.
- Rollback: stopping the service and removing the package leaves all existing records valid.

## Acceptance criteria
- AC1. The service listens on 127.0.0.1 only. Requests with a wrong, missing or repeated `Host`, `Origin` or token are refused before any read, also for unknown routes. Preflight answers only allowed origins.
- AC2. Discovery files have mode 0600 in a 0700 folder outside Git. Symlinks and foreign owners are refused. The token is absent from standard output, standard error, process arguments, error replies and every file except the discovery record.
- AC3. Two parallel starts give one service. Stop, SIGTERM, idle end, crash and restart leave no process, no blocked start and no wrong discovery record. An older version is replaced.
- AC4. Each of the five modules has a snapshot test with real stores, a test for the empty, damaged and busy state, and proof that a read changes no file.
- AC5. Each direct mutation changes the same records as its panel, is refused with an outdated precondition, and has no second effect when it is repeated.
- AC6. Reply, new request, enablement and settle/cleanup give the exact instruction for the frontend. A test feeds the resulting user message through the real Kerrigan functions, for a normal and a strict item, and gets an accepted record. Without that message no record changes.
- AC7. No route can approve a merge, submit a group command or claim a hub item. A confirmation cannot be reused, used after its time, for another target or after a change of the state.
- AC8. Adoption works only in two steps, respects "keep the others", and reports an uncertain adoption as such.
- AC9. The detection gives the right mode and reason for: 0.1.16, 0.1.17, 0.1.18, 0.2.0, a pre-release, an unreadable and a stale version file, no custom frontend, another custom frontend, a configured but not connected frontend, a connected one, and a lost connection.
- AC10. In every mode except "embedded" the existing panel commands and skill flows are the same as at the baseline. The existing suites pass unchanged.
- AC11. The contract document and the implementation agree in routes, fields and codes by test. Installer check, uninstall and both README languages cover the feature.

## Business behavior map

| Behavior | Class | Owner | Coverage |
|---|---|---|---|
| Bridge service, discovery, authentication | new | new package, new CLI | AC1 to AC3 |
| Five module snapshots and mutations | new projection of retained behavior | new adapters over existing modules | AC4 to AC8 |
| Kerrigan reply, request, dismiss, start proofs | retained | `kerrigan/` | existing suites, AC6 |
| Group command admission and Dispatcher execution | retained | `communication/` | existing suites, AC7 |
| Standalone panels | retained | `model-settings/`, `autonomous_audit/`, `retry/`, `webpanel/` | existing suites, AC10 |
| Choice of the entry in the panel skills | changed, only in the mode "embedded" | three skills, coordinator skill if needed | AC9, AC10 |
| Anything retired | none | | |

## Open technical questions for the design
1. How address and token reach the Layer 2 page (R2.2), including the first connection and a reconnect after a restart, and which attacks each step stops or leaves open.
2. The exact messages of R4.2 and the trace of R4.3 with as little change to the skills as possible.
3. Which existing functions are called directly, which need a small extraction, and how the import problem of B18 is solved without changing the existing callers.
4. Who supplies the facts of R5.6, and their lifetime.
5. Process model: threads or processes, per-request deadlines, slow Git operations, and what happens to a long adoption when the client disconnects.
6. How the segments, display states, focus and cleanup preview of R5.2 are derived from B9 to B11.
7. What can be left out of the first version without weakening a locked decision. Target size: at most about 15 production files and 1,500 to 2,200 production lines without docs. More needs a reason.

## Appendix: Approved interaction contract (English digest)

Source: handoff bundle `20261227-184404-yoyo-native-ui` (design note and interactive prototype), approved by the user on 2026-12-27, `UI_SIGN_OFF=completed`. The bundle lives outside the repository. This digest keeps what the bridge must be able to serve or carry out. It contains no visual styling, because Layer 1 renders nothing.

### Global states

| State | What the embedded UI shows | What it needs from Layer 1 |
|---|---|---|
| Something waits for the user | One question at a time, the rest is queued | Active item and queue, in a stable order |
| All quiet | "Nothing waits for you" and only the new-request field | An explicit empty state, different from an error |
| First use | One sentence and "Open the hub" | Hub not registered or retired, and how to enable it |
| Connection lost | A gap in the line. Running tasks are not affected, answers are still possible in the chats. "Reconnect", a retry about every 30 seconds, and the hint that an agent can start the local service again | Failure that is easy to tell from "empty", cheap health check, restart on a new port |
| Older T3 | No entry point. Questions appear as normal chat, with one line of explanation at the end. Settings-like features open the existing web panels, unchanged | Capability result and fallback targets |

Actions that are hard to take back (merge, adopting a retry result) need a second confirmation. Things that only work in the original chat (picking from images, login) offer only "Open chat". "Go and confirm" in the project group jumps to the same item in the hub: there is one place to approve.

### Modules

1. **Hub (总台).** Repositories hang on one bus with a state each. Item: number, repository and line of work, question, options with an optional short reason, recommended option, why it is asked, optional strict warning ("cannot be undone from here"), or link-only. Answer by option or by one free sentence. New request: free text, then a choice of the project when it is not clear. A collapsed list shows what was handled today.
2. **Project group (项目组).** Four segments: plan, implement, review, deliver. Task states: waits for you, running, waiting for something else (with a plain reason), done. The task that most needs the user is the focus. Detail: steps with state, pull request, and collapsed branch, commit and run. Wrap-up of finished tasks: what will be deleted (worktrees, branches, size), then an explicit confirmation.
3. **Review (审阅).** One decision category at a time: each decision with all options, the choice, the reason, time and risk, and a correction prompt. "Seen" per category. "Do not ask again" with scope project or all projects, not offered for categories without a rule. Separate views: things only the user can do (link to the chat), standing rules with scope change, revocation and usage history, and the night patrol log.
4. **Retry (重试).** Timeline of rounds with conversation and code together. Name and keep a round, or remove it. Choose models, each with its own reasoning effort. Saved combos: use, save, delete. Extra instruction. Optional blind mode. Running, then results with outcome and duration, main changes per file with added and removed lines. Adoption with a second confirmation and the choice to keep the other results.
5. **Models (模型).** Four scopes: all projects, project, project group, this task. Each role shows its effective model and effort and the layer that it comes from. Draft changes, then one save. Presets: apply, save, delete. UI design mode: two models, or external tool with an extra note.

Not moved into the embedded UI: retry evaluation candidates and export, grouping by problem type and cause, and the refresh of model recommendations. They stay in the existing web panels.

### Facts about T3 Code v0.1.17 (checked on 2026-12-28 on the installed app and in the public guide)

- A custom frontend is a desktop feature: **View → Use Custom Frontend…**. The choice is saved in `<T3 home>/userdata/desktop-settings.json` as `customFrontend`: `{"directory": path}` for a build folder or `{"server": url, "publicKey": key}` for a development server. The key is absent when none is chosen. Without a usable source at startup the app uses the bundled frontend, so a saved choice does not prove that it is active.
- The page is served from the origin `t3code://app` (`t3code-dev://app` in development builds). Its content security policy allows `connect-src http:`, so it can call a loopback server. The app removes the synthetic `Origin` header on requests to other hosts but keeps it for loopback hosts. The custom frontend has a different origin than the bridge, so it needs CORS, including the preflight for `Authorization` and JSON bodies.
- The page has no direct file access. The desktop bridge tells the page whether it is a custom frontend (`isCustomFrontend`). There is no T3 command or setting that tells an outside process that a custom frontend is running.
- The version of the running server is in `<T3 home>/userdata/server-runtime.json` (`serverVersion`, also `pid`). `t3 --version` prints `t3 v0.1.17`. On this machine `desktop-last-started-version` says `0.1.16` while 0.1.17 is running, so that file is no evidence.
- `T3CODE_HOME` can move the T3 home.
