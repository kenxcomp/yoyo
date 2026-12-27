# PRD: t3-kerrigan Machine-Wide Singleton Coordinator UX Hub

Target branch: `main`. Baseline: `f5739c8e50a3c0a915f97ca47eb4962dcc5a13c3`. Workflow tier: full TDD. CR tier: standard. Implementation and publishing are authorized.

The sections from "Summary" through "Remaining Assumptions" and the paragraph after them are copied verbatim from the user-confirmed launch command. They are the authority. Everything after them elaborates and must not contradict them. Reviews and later stages must read scope boundaries from here. The locked product decisions must not be asked again. Only a conflict with codebase facts or a new blocking trade-off may be escalated.

## Summary

Design and implement t3-kerrigan, a machine-wide singleton, repository-independent Coordinator-of-Coordinators UX hub skill and deterministic CLI/state layer for T3 Code, integrate it into t3-branch-coordinator and install-skills.sh, and synchronize all affected bilingual routing diagrams and documentation.

## Goal & User Scenario
A user running multiple active t3-branch-coordinator sessions across different repositories or branches/streams on the same machine wants an optional single front-desk hub thread (skill name: t3-kerrigan) that can be launched from any repository OR a repository-independent scratch thread.
- When an active Kerrigan session exists on this machine: all active local t3-branch-coordinator sessions automatically route their user-facing messages (milestones, pending decisions, launch confirmation cards, text requirement-interview questions) to Kerrigan, and the user can reply or send new requirements to any repository from Kerrigan in one place.
- When NO active Kerrigan session exists (never started, explicitly retired, or the registered Kerrigan thread is settled, archived, or deleted): every t3-branch-coordinator degrades seamlessly to its exact current direct-to-user behavior with zero regression.

## Locked Decisions
1. Thin UX Mux & High Token-Efficiency Role Boundary:
   - Kerrigan is strictly a thin user-interaction multiplexer (inbox, notification relay, reply router, and new-request dispatcher).
   - Kerrigan MUST NEVER read business repository source code, NEVER redo technical/code analysis, and NEVER override or rewrite a Coordinator's technical options or recommendation rationale. Core engineering thinking and decision recommendations stay in each repo's t3-branch-coordinator.
   - To prevent long-lived singleton context bloat and maintain high ROI, Kerrigan persists its singleton registry, pending item inbox, short numeric/alphanumeric item IDs (e.g. #1, #2) mapped to exact (groupId, coordinatorThreadId, repo, branch/stream, item/decision identity), and routing/delivery records on disk under ~/.config/t3-workflow/kerrigan/ (outside any business git repo), using compact structured wire envelopes so Coordinators transmit concise business summaries + options + recommendation + clickable links rather than raw logs or diffs. Support clean context refresh / disk-first state recovery on re-entry without losing pending items.
2. Bidirectional Interaction Scope, Dedicated-UI Handoff & Direct-Chat Handling:
   - All text-based user interactions route through Kerrigan when active: milestones, decision.required cards, launch confirmation cards, multi-turn text requirement interviews, and new user requirements/commands from Kerrigan to Coordinators.
   - Dedicated thread-local UI flows (Step 2a dual-model html_preview mockups, /t3-model-settings panel, /t3-autonomous-mode audit panel, request_secret credential prompts) stay on the owning Coordinator thread: Kerrigan relays a concise notice + clickable direct link to that Coordinator thread so the user clicks over to complete the UI action.
   - If the user intentionally types directly in a specific Coordinator's own window while Kerrigan is active, that Coordinator answers locally in that turn (never turning the user away) AND syncs a compact summary of the interaction/outcome to Kerrigan so Kerrigan's global view remains accurate.
3. Cross-Repo Discovery & Coordinator Bootstrapping from Kerrigan:
   - When the user sends a new requirement to a repository from Kerrigan, reuse the existing local cross-repo discovery logic (t3_project_list + local .git/t3-project-groups-v1 + live t3_thread_read liveness checks):
     * Exactly one matching active Coordinator -> route directly to it.
     * Multiple active branch/stream Coordinators for that repository -> list candidates (branch, stream, link) in Kerrigan for the user to pick.
     * Zero active Coordinators for that repository -> ask the user to confirm the target branch (defaulting cleanly via existing default-branch resolution) and launch a new t3-branch-coordinator thread directly from Kerrigan so the user never has to leave Kerrigan.
4. Zero Interference with Coordinator-to-Coordinator Protocols:
   - Existing peer-to-peer Coordinator protocols — T3_CROSS_REPO_HANDOFF_V1 (t3-cross-repo.py) and T3_COORDINATOR_INQUIRY_V1 / T3_COORDINATOR_INQUIRY_REPLY_V1 (t3-peer-inquiry.py) — MUST remain direct peer-to-peer between Coordinators and NEVER detour through Kerrigan.
5. Skill Name, Machine-Wide Singleton Registry, Takeover & Retirement:
   - Skill name: t3-kerrigan (placed at plugins/t3-workflow/skills/t3-kerrigan/SKILL.md, documented in plugins/t3-workflow/references/kerrigan.md, and wired into plugins/t3-workflow/scripts/install-skills.sh for install, uninstall, and --check).
   - Machine-wide singleton registry stored outside any repo under ~/.config/t3-workflow/kerrigan/ (overridable via env var for isolated tests, using flock locking, threadId, link, environment, status active|retired, epoch, timestamps).
   - Live liveness verification: before relying on a registered Kerrigan, verify the thread is alive (not settled, archived, or deleted) using saved t3_thread_read evidence; stale/dead registrations fail safe to direct-to-user mode and never strand messages.
   - Takeover on duplicate start: if another active live Kerrigan already exists when starting t3-kerrigan in a new thread, prompt with the existing Kerrigan's clickable link and require explicit confirmation before takeover; takeover atomically bumps epoch, marks the prior thread superseded (read-only/no-op on stale turns), and preserves the disk-backed pending inbox cleanly.
   - Explicit retirement/disable: user can retire/stop Kerrigan cleanly, immediately restoring direct-to-user mode across all Coordinators.
6. Autonomous Mode Noise Filtering:
   - While a Coordinator's group has Autonomous Mode active (ACTIVE=1), intermediate autonomous decisions (AD-xxx) MUST NOT spam Kerrigan. Notify Kerrigan ONLY on major business milestones (PR opened/merged/settled), unresolvable physical blockers (Checklist B), or Autonomous Mode disable/summary completion.
7. Synchronized Bilingual Diagrams & Documentation:
   - Update all affected bilingual routing diagrams (docs/images/yoyo-workflow-routing.svg, yoyo-workflow-routing-en.svg, plugins/t3-workflow/docs/images/t3-workflow-routing.svg, t3-workflow-routing-en.svg, and business-flow SVGs if affected) and bilingual docs (README.md, README_CN.md, plugins/t3-workflow/README.md, plugins/t3-workflow/README_CN.md, docs/agent-architecture.md, and CLAUDE.md repository map line if appropriate).

## Non-Goals
- Kerrigan MUST NEVER bypass Coordinators to directly command Dispatchers, Workers, git repositories, or t3-flow-v1 task state machines.
- Do NOT alter or reroute t3-cross-repo.py or t3-peer-inquiry.py peer-to-peer flows through Kerrigan.
- Do NOT implement multi-machine / remote linked-environment Kerrigan synchronization (local machine singleton only; report honestly when a target repo is remote_only or unreadable locally).

## Remaining Assumptions
- Kerrigan pins itself at top level in the T3 sidebar (consistent with active Coordinators) without unpinning or reorganizing repo Coordinators.
- The new CLI (scripts/t3-kerrigan.py backed by modular plugins/t3-workflow/kerrigan/*.py, keeping each production file concise and <= 500 lines) follows the deterministic planner style of t3-cross-repo.py / t3-peer-inquiry.py: it never calls T3 MCP directly, instead reading saved host snapshots and disk state under ~/.config/t3-workflow/kerrigan/ and returning exact single hostCall objects or deterministic next steps.
- Peer inquiry authorization: authorized to use the peer-inquiry protocol if a local resource or peer fact blocks execution.

Locked decisions are already aligned with the user: Stage 1 (/t3-tri-plan or written plan) MUST NOT re-ask these locked product decisions (escalate via decision.required in English ONLY if codebase/architecture facts conflict or a new blocking trade-off emerges), and MUST persist the Locked Decisions, Non-Goals, and Remaining Assumptions verbatim in English inside the committed locked plan (prd.md / design.md or planDocRef); Stage 3 (/t3-cr-loop) reads them from the locked plan and passes them via --scope-brief so review boundaries survive freshContext: true.

## Completion evidence (from the launch command)
- New unit and contract tests proving machine-wide singleton Kerrigan registration, live liveness checks, graceful fallback to direct-to-user mode when absent/retired/settled/archived/deleted, duplicate-start conflict refusal, explicit takeover with epoch fencing and inbox preservation, and explicit retirement
- New unit and contract tests proving compact structured Coordinator-to-Kerrigan upstream delivery (milestones, decision.required, confirmation cards, text interview prompts, dedicated-UI thread links, direct-chat summary sync), short item ID (#N) mapping, Kerrigan-to-Coordinator reply routing with idempotency/replay guards, cross-repo new-request routing (1 match, >1 matches, 0 matches launching a new coordinator), Autonomous Mode noise filtering, and zero interference with cross-repo handoff and peer-inquiry peer-to-peer flows
- install-skills.sh installs, uninstalls, and passes --check for t3-kerrigan alongside all existing skills, and all production files under plugins/t3-workflow/kerrigan/ stay clean and modular
- Updated bilingual routing diagrams (docs/images/yoyo-workflow-routing.svg, yoyo-workflow-routing-en.svg, plugins/t3-workflow/docs/images/t3-workflow-routing.svg, t3-workflow-routing-en.svg, and affected business-flow SVGs) validated as well-formed SVG, plus synchronized README.md, README_CN.md, plugins/t3-workflow/README.md, plugins/t3-workflow/README_CN.md, and docs/agent-architecture.md
- Existing regression suites pass cleanly on FINAL_SHA: plugins/t3-workflow/tests/ (including test_cross_repo*, test_peer_inquiry*, test_groups, test_flow, test_sidebar*, test_retirement_*, test_install), test-t3-autonomous-state.sh, test-t3-workflow-state.sh, and test-t3-handoff.sh
- Per-ID TDD Red-to-Green proof recorded, Stage 2 Plan Calibration status passed, Stage 3 /t3-cr-loop (tier=standard) converged cleanly, and GitHub PR opened with verified base=main and head == VERIFIED_SHA

---

## Background (observed in the current code and host)

Paths are relative to `plugins/t3-workflow/` unless they start elsewhere. Verify each before relying on it.

- B1. Python code in this plugin never calls T3 MCP tools (the one exception is the outbox transport of `communication/transport.py`). The agent saves host results to private files. A CLI reads them and prints one JSON object with a text `outcome` and at most one exact `hostCall`. Exit 2 is an error with one stderr line. `scripts/t3-cross-repo.py` and `scripts/t3-peer-inquiry.py` follow this contract.
- B2. `crossrepo/host.py` has the saved project pages (`projects`), project selection (`Selection`), thread reads with an age limit (`Reads`) and the activity check (`inactive`: deleted, archived or settled). `crossrepo/discovery.py` has fail-closed loading of group records and the check of a lead (`judge`).
- B3. `Selection.__init__` requires that the current directory is a Git checkout of "Repo A", and `resolve` returns `same_repository` when the selected project is that repository. `discovery.discover` loads the records of the current directory too. `routes.handoff`, `launch` and `dispatch` need an active source group (`--group`). Kerrigan has no source group and may run in a scratch folder outside Git, or inside the repository that the user addresses. The existing commands can therefore not be called unchanged from Kerrigan. Their modules can be reused, but the contract of `references/cross-repo.md` and the output of `t3-cross-repo.py` must stay valid.
- B4. `T3_CROSS_REPO_HANDOFF_V1` is a message from one coordinator to another and has a source group and lead. A request from the user through Kerrigan is no such handoff.
- B5. `routes.default_branch` resolves the default branch of a target project, and `routes._handoff_model` reads the saved `HANDOFF` model of the target repository. `launch` refuses an occupied slot and never takes one over.
- B6. All user-facing output of a coordinator is written by the agent as its final reply, following the prose of `skills/t3-branch-coordinator/SKILL.md` (158 lines). No code sits between the coordinator and the user, so routing to Kerrigan is a rule in that skill plus a CLI step. The Dispatcher and Workers never write to the user, and their protocol does not change.
- B7. A coordinator may ask the user with a structured choice tool (`ask_question`, `AskUserQuestion`). Such a call blocks the turn in the coordinator's own thread and is invisible to Kerrigan.
- B8. A `t3_thread_send` arrives as a `user_message` with `createdBy: "agent"`, `creationSource: "mcp"` and the `senderThreadId` of the sender. A message that a human typed has `createdBy: "user"` and `creationSource` `web` or `mobile`. `retirement/messages.py` already separates the two (`human_failure`).
- B9. `$t3-coordinator-cleanup` accepts a confirmation code only from a human message in the coordinator's own thread. A relayed confirmation is refused by design.
- B10. `t3_thread_send(mode: "queue")` starts a turn or queues behind the running one. A send to a settled thread wakes it again. A send to an archived thread is refused. T3 drops a repeated `clientRequestId` only within one provider session of the caller, so a repeat in a later turn can be a second message (`references/cross-repo.md` section 10).
- B11. `t3_thread_send` accepts `freshContext: true`, which starts the receiving thread's turn in a new provider session. The Dispatcher uses this after a threshold of completed operations (`communication/group_outbox.py`, `enqueue_refresh_outbox`).
- B12. An enabled autonomous session makes cross-repo routes wait unless the user asked in this turn (`--user-trigger`, `crossrepo/guard.py`). `guard.enabled_session` finds the session of a group strictly, and a damaged session file is an error.
- B13. `~/.config/t3-workflow/` holds machine-wide private state. The autonomous state root there is overridable with `T3_AUTONOMOUS_STATE_DIR`. `communication/group_store.py` has `ensure_private_dir`, `read_private_json`, `atomic_write_json` and `wait_flock`. Its `file_lock` uses a global lock rank (`lock_rank_guard`).
- B14. Runtime files are listed by name in `scripts/install-skills.sh` and covered by `tests/test_install.py`. `tests/test_routing_diagrams.py` checks that both languages of each routing SVG have the same element structure. The plugin supports macOS system Python 3.9, the standard library only, Bash 3.2 and core Perl.
- B15. The routing SVGs are hand-written, one file per language. `docs/images/tools/gen_business_flow_svg.py` generates both business-flow SVGs.
- B16. Every process of the same OS account can read and write the files under `~/.config/t3-workflow/`. The existing design states that disk fences between threads prevent mistakes and are no protection against a malicious local process (`docs/agent-architecture.md`).

## Functional requirements

### R1. Singleton registry
- R1.1 One registry record per machine and OS account, under `~/.config/t3-workflow/kerrigan/`, with an environment variable to override the root. It holds thread ID, link, environment, status `active` or `retired`, epoch and timestamps. Modes are `0700` and `0600`, writes are atomic, changes happen under one `flock`.
- R1.2 A damaged, foreign-owned or unknown-version record is an error for Kerrigan's own commands and is never overwritten silently. For a coordinator it means direct-to-user mode with a visible note, never a lost message.
- R1.3 Starting in a new thread: without an active registration it registers. With an active registration whose thread is proven dead (settled, archived or deleted by a fresh `t3_thread_read`) it registers with a new epoch and says so. With a live one it returns the link of the existing Kerrigan and changes nothing. Only an explicit takeover flag, set after the user confirmed in that thread, replaces a live one. Without proof either way the command asks for the read.
- R1.4 A takeover raises the epoch in one atomic step and keeps the inbox. Every later write of the superseded thread is refused by thread ID and epoch, and its stale turns do nothing except name the current Kerrigan.
- R1.5 The same thread can start again after compaction or a context refresh. This is a re-entry: same epoch, no new registration, full recovery from disk.
- R1.6 Retirement is explicit, idempotent, and only possible for the registered thread. All coordinators are in direct mode from then on. Items that are still open must stay reachable for the user. The design defines how.

### R2. Coordinator side: choose the route
- R2.1 A coordinator decides the route again each time it is about to address the user. The decision is one deterministic CLI step over the registry and one fresh saved read of the Kerrigan thread. Without a registry the step costs no host call and no output beyond "direct".
- R2.2 Settled, archived, deleted, retired, missing, damaged or unproven means direct. The coordinator then behaves exactly as today.
- R2.3 A message is never only on its way to Kerrigan. When the send fails, or Kerrigan dies before the user has seen or answered an item, the user can still find and answer it in the coordinator's own thread. The design defines how, including the window between the liveness check and the send.
- R2.4 With an active Kerrigan the coordinator uses no blocking choice tool for a question that is routed. It sends the question with its options as text.
- R2.5 Only the active lead of an active group on this machine sends to Kerrigan. Dispatchers, Workers and subagents never do.

### R3. Upstream envelope and inbox
- R3.1 A closed, versioned, compact envelope with an exact kind. The kinds cover at least: milestone, decision, confirmation card, interview question, thread-local UI notice, direct-chat summary, and withdrawal or resolution of an earlier item. The text has fixed length limits. Raw logs, diffs and complete documents do not fit, links do.
- R3.2 Each item carries the source identity (group, coordinator thread, repository, target ref, stream), the coordinator's own durable item identity (for example the `decisionId`), summary, options, recommendation with rationale, and links. The coordinator writes the user-visible text in the user's language, because Kerrigan relays it without a rewrite. Structural fields and rules are English.
- R3.3 The inbox on disk gives every item a short number (`#1`, `#2`, …) that is never reused for another item while it can still be meant by the user. The number maps to the exact source and item identity. The design defines when the content reaches the disk: written by the coordinator before the send, or by Kerrigan on receipt. It states why.
- R3.4 The same item sent twice gives the same number and no second entry. A changed item with the same identity is an update of that number, not a new one. The design defines how an answer to an outdated version is caught.
- R3.5 Informational items need no answer and do not stay in the list of open items. Answered, withdrawn and informational items are pruned by a bounded rule. Open items are never pruned.
- R3.6 Kerrigan shows each item with number, repository, branch or stream, and link. It never changes options, recommendation or rationale. It adds no technical view of its own.

### R4. Reply routing
- R4.1 The user answers in plain language, for example "#3 A, #4 use the recommendation". Kerrigan maps each part to an item number. When the target is not certain it asks. It never guesses between items.
- R4.2 Each reply is one exact `t3_thread_send` to the coordinator recorded for that item. It carries the item identity and version, the user's own words, and the chosen option when there is one.
- R4.3 A reply is recorded before the send. A repeat of the same reply gives the same call and no second effect. An answered, withdrawn or superseded item takes no second answer without a new user statement. An unclear send result is visible after recovery and never leads to a blind second send in a later turn.
- R4.4 Before a send the coordinator is checked with a fresh read: still the active lead of that group, not settled, archived or deleted. After a lead takeover the item follows the group to the new lead. When nobody leads the group, the user is told.
- R4.5 The coordinator checks a reply with a command before it acts: sender is the currently registered Kerrigan, the item is its own, it is open, and the version is the current one. A verified reply counts as the user's answer, with the same authority as text typed in its own window, except for the thread-local cases of R5. A failed check changes nothing.
- R4.6 A free message from the user to a coordinator without an item (a command or a follow-up) uses the same path with the group as the target.

### R5. Thread-local interactions
- R5.1 Step 2a mockups, `/t3-model-settings`, the autonomous audit panel, `request_secret` and the retirement confirmation of `$t3-coordinator-cleanup` (B9) stay in the coordinator's thread. Kerrigan shows a short notice with the direct link. A secret or confirmation code never enters an envelope or the inbox.
- R5.2 When the user types in a coordinator's window while Kerrigan is active, the coordinator answers there in that turn and sends one compact summary. If the exchange settled an open item, that item is closed in Kerrigan. Neither message starts an answer loop.

### R6. New requirements from Kerrigan
- R6.1 The user names a project in words, by ID or by path. Selection, liveness and the 0, 1 and many cases follow the existing discovery logic, without a source group and from any folder, also outside Git. Damaged or incomplete evidence is an error or `evidence_required`, never "no coordinator".
- R6.2 One match: one send to that lead. Several: the candidates with branch, stream and link. None: the branch is confirmed by the user, with the existing default-branch resolution as the suggestion, and one `t3_thread_launch` starts a `t3-branch-coordinator`. An occupied slot is never taken over.
- R6.3 The message carries the user's requirement in the user's own words plus an optional short context. Kerrigan adds no analysis. The receiving coordinator does its own inspection, interview and confirmation card, and these come back to Kerrigan by R2.
- R6.4 The request is recorded before the send or launch with an ID, so that a lost reply is found and never blindly repeated in a later turn.
- R6.5 `remote_only`, `not_registered`, `ambiguous` and unreadable projects are reported as they are.
- R6.6 A request that the user typed in Kerrigan is a user request for the receiving coordinator, also while its autonomous session is enabled.

### R7. Autonomous mode
- R7.1 While the group has an enabled session, only these items go to Kerrigan: PR opened, merged or settled; an unresolvable physical blocker (Checklist B); and the end of autonomous mode with its summary. This filter is enforced in the CLI from the session state and the item kind, not only in prose. `AD-xxx` decisions are refused with a clear outcome.
- R7.2 Kerrigan has no autonomous mode of its own and never decides for the user.

### R8. Separation from other protocols
- R8.1 `T3_CROSS_REPO_HANDOFF_V1`, `T3_COORDINATOR_INQUIRY_V1` and `T3_COORDINATOR_INQUIRY_REPLY_V1` never go through Kerrigan. The Kerrigan CLI refuses such text as item content, and a Kerrigan thread that receives one does nothing and names no peer.
- R8.2 A Kerrigan thread never leads a group and is no Dispatcher or Worker. A thread with one of these roles cannot register as Kerrigan. The design defines how this is checked from a scratch folder, and what happens when a Kerrigan thread is asked to bootstrap a group.
- R8.3 Kerrigan has no command that submits a group command, writes a flow record or touches a repository.

### R9. Token use and context refresh
- R9.1 Kerrigan needs no thread history. One command returns everything for a turn: registration, open items in short form, unfinished replies and requests. Details of one item are read on demand.
- R9.2 The design defines a bounded way to refresh the context of the long-lived Kerrigan thread without losing pending items, and who triggers it.
- R9.3 The coordinator skill grows only by a short section that points to one on-demand reference. A coordinator without an active Kerrigan loads no Kerrigan reference.

### R10. Skill, install, sidebar, docs and diagrams
- R10.1 New skill `skills/t3-kerrigan/SKILL.md`, reference `references/kerrigan.md`, CLI `scripts/t3-kerrigan.py` and package `kerrigan/`. They are registered in `scripts/install-skills.sh` for install, uninstall and `--check`, and in the plugin metadata where skills are listed.
- R10.2 Kerrigan pins its own thread at top level. It moves no other thread. `t3-sidebar.py` tidy leaves the Kerrigan thread alone.
- R10.3 `t3-branch-coordinator` gets the routing rule, the reply rule and the direct-chat rule. `t3-autonomous-mode` gets the filter rule. `t3-branch-dispatcher` changes only if it needs one line that it never contacts Kerrigan.
- R10.4 The four routing SVGs show Kerrigan as the optional hub above the coordinators in both languages, with the direct path to the user still visible. They stay well-formed, have the same structure in both languages and no overlapping or clipped text. The business-flow SVGs change only through their generator, and only if the user-visible flow changes. The decision is recorded.
- R10.5 `README.md`, `README_CN.md`, both plugin READMEs, `docs/agent-architecture.md` and the repository map in `CLAUDE.md` describe the feature in step.

## Compatibility
- Existing schemas, record versions, receipts, lock order, command names, output keys and exit codes do not change. Without a registry nothing changes for a coordinator except one cheap check.
- `t3-cross-repo.py` and `t3-peer-inquiry.py` keep their contracts. Shared functions may move or gain a parameter only with identical behavior for the existing callers.
- An older installation that receives a Kerrigan message sees a readable message and does no harm.
- New production files stay below 500 lines. Files already above the limit get only minimal hooks.
- Target size: at most about 12 production files and 600 to 900 production lines, without docs and diagrams. If the design needs more, it must say why and what could be cut.

## Acceptance criteria
- AC1. Registration, re-entry, refusal on a live duplicate, replacement of a dead one, confirmed takeover with a higher epoch and a kept inbox, and retirement each have a test. Two processes that start at the same time give one active registration.
- AC2. Settled, archived, deleted, retired, missing, damaged and unproven registrations all give direct mode for a coordinator, with a distinct reason.
- AC3. A superseded or retired thread cannot write to the registry, the inbox or the reply log.
- AC4. Every item kind passes the envelope contract. Unknown fields, over-long text, a foreign group, a sender that is no active lead, and peer-protocol text are refused.
- AC5. Numbers are stable over repeats, updates, takeover and recovery. Two items never share a number. Parallel sends from several repositories lose no item.
- AC6. A reply reaches exactly the coordinator of its item. A repeat gives the same call. A second answer, an answer to an old version, an unknown number, a foreign sender and a stale epoch change nothing.
- AC7. After a lead takeover a reply goes to the new lead. With a closed group it is refused with a reason.
- AC8. When a send fails or Kerrigan disappears, no open item is lost for the user, and a coordinator can list its items that were routed and not answered.
- AC9. New-request routing gives one send, a candidate list, or one launch for 1, many and 0 matches, from a repository, from the same repository and from a folder outside Git. `remote_only`, unreadable and damaged records never give "no coordinator".
- AC10. With an enabled session only the allowed items pass. A damaged session file does not hide a message.
- AC11. A direct-chat summary closes the matching open item. No message kind leads to an automatic answer to itself.
- AC12. Handoff and peer inquiry work unchanged with an active Kerrigan, and no Kerrigan command produces one.
- AC13. Install, uninstall and `--check` cover the new skill. SVGs parse, both languages have the same structure, and READMEs and the ADR name the feature.
- AC14. Every existing suite named in `CLAUDE.md` passes without weakened assertions.

## Open technical questions for the design
1. Which side writes the inbox: the coordinator's CLI before the send (outbox pattern), or Kerrigan's CLI on receipt. Compare lost messages, trust, lock contention and the tokens in Kerrigan's thread. If the coordinator writes the disk, say what the thread message still has to carry.
2. How the user keeps access to open items when Kerrigan dies or is retired (R1.6, R2.3), with the least extra text and state.
3. How the authority of a relayed answer is established (R4.5) under the trust boundary of B16, and which answers need more than that, for example a PR merge or a destructive choice.
4. How the existing selection and discovery code is reused without a source group and outside Git (B3), and whether the request message gets its own marker.
5. How fresh the liveness proof must be, and who saves it at what cost per turn.
6. How the context refresh of Kerrigan is triggered (B11) without a race with a message of the user or a queued item.
7. How versions of an item are represented, so that an update, a withdrawal and a late answer are ordered correctly.
8. What a coordinator does with routed open items when its own group is closed, taken over or retired, and whether `$t3-coordinator-cleanup` needs to know.
9. Which parts could be left out of the first version without weakening a locked decision.
