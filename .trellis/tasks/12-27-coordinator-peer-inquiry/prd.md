# PRD: General Bounded Peer Inquiry & Safe Stale-Resource Release Between Coordinators

Target branch: `main`. Baseline: `3df8138e3df41cdad7da04e3c1c8c4c76a740e6d`. Workflow tier: full TDD. CR tier: standard. Implementation and publishing are authorized.

The sections from "Summary" through "Remaining Assumptions" are copied verbatim from the user-confirmed launch command. They are the authority. Everything after them elaborates and must not contradict them. Reviews and later stages must read scope boundaries from here. The locked product decisions must not be asked again. Only a conflict with codebase facts or a new blocking trade-off may be escalated.

## Summary

Design and implement a general, resource-agnostic bounded peer inquiry and safe stale-resource self-release protocol between active T3 Branch Coordinators on this machine, and update all affected routing diagrams and bilingual READMEs.

## Goal & User Scenario
When an active Coordinator B (or a Worker under Coordinator B) is blocked on an exclusive shared local resource held by another Coordinator A (e.g., an orphaned/ghost process holding a lockfile, TCP port, local dev server, container, hardware device, or simulator — simulator is ONLY one concrete example, NOT a hardcoded special case) OR needs an authoritative read-only fact/contract/status check from another active Coordinator A (same-repo multi-stream or cross-repo local), Coordinator B can autonomously send a bounded 1-hop structured inquiry to Coordinator A and act on the structured reply without infinite ping-pong or dead-waiting until timeout.

## Locked Decisions
1. General, Resource-Agnostic 1-Hop Bounded Peer Inquiry Protocol (T3_COORDINATOR_INQUIRY_V1 / T3_COORDINATOR_INQUIRY_REPLY_V1):
   - Covers active Project Group coordinators on this machine across BOTH same-repo multi-stream (group board --all-streams) and cross-repo local registered projects (reusing t3_project_list + authoritative groups/*.json discovery, strictly excluding Dispatchers, retired Dispatchers, Workers, subagents, settled/archived threads, and failing closed on corrupt/unreadable group records).
   - Supports two general structured inquiry kinds:
     (a) resource-occupancy: uses a general resource descriptor ({kind, id, details}) to query ownership, active status, and safe-release eligibility of ANY exclusive local resource (lockfiles, ports, local services, build/test runners, containers, simulators/devices, etc.). Existing ownership records (such as t3-workflow-state.json ownership metadata when present) act as optional discovery/ownership evidence adapters rather than hardcoding the protocol to simulators.
     (b) readonly-fact: queries authoritative read-only facts from another Coordinator's repo/branch (e.g., API/schema contracts, branch/release status, dependency readiness).
   - Hard anti-ping-pong invariants: strict hop == 1 and maxHops == 1 (reject any hop > 1; receiver MUST NEVER forward to a third coordinator or ask back), deterministic inquiryId for idempotent deduplication, terminal: true on replies (receiver of a reply MUST NEVER reply back), and inquiry NEVER mutates business code or launches new task cards.
2. General Four-Gate Safe Stale-Resource Self-Release (executed ONLY by resource owner A on resource-occupancy inquiries):
   - Coordinator A may self-release and reply status='released' ONLY when ALL FOUR general gates pass:
     (1) Verified ownership: the referenced resource is explicitly owned by a task/worktree under A's group (never touch unowned resources or resources owned by another group).
     (2) Zero active work & non-retained lifecycle: the owning task has no active running Worker/subagent AND is NOT intentionally retained for human verification/QA (e.g., an open/delivered PR warm environment awaiting manual testing, such as a warm device/simulator, running dev server for QA, or retained worktree).
     (3) Confirmed stale/ghost holder: the holder is verified dead (e.g., stale lock whose PID exited) or an orphaned background process left behind by a finished/cancelled/settled task.
     (4) Minimal bounded release only: release ONLY that specific owned resource / clear that stale lock / terminate that specific orphaned holder process; NEVER delete source code, branches, or worktrees; preserve full audit evidence in the reply and local audit log.
   - Otherwise return honest structured status: 'in_use' (with active task/run evidence), 'idle_retained' (intentionally kept warm for human testing — B prompts user or chooses an alternative resource), 'not_owned', 'fact_answered', or 'declined'.
3. Autonomous Trigger Permission, Timeout Fallback & Autonomous Mode (ACTIVE=1) Boundary:
   - Coordinator B may initiate a bounded 1-hop inquiry autonomously in BOTH interactive mode and Autonomous Mode (ACTIVE=1) without asking the user first (under ACTIVE=1, log the inquiry/outcome into the autonomous audit trail while strictly preserving the prohibition against auto-creating/sending separate tasks or mutating peer business code).
   - Workers follow the existing single-writer boundary: a blocked Worker reports the contention to its Dispatcher/Coordinator, and Coordinator B runs the peer inquiry and resumes the Worker (or escalates to the user on in_use / idle_retained / timeout).
   - Enforce a bounded wait timeout (default 90s, configurable). If A is busy, unreachable, unowned, or times out, B MUST NOT hang indefinitely — fail over immediately with timeout/unreachable guidance (suggest switching to an alternative resource or asking the user).
4. Mandatory Routing Diagrams & Bilingual Documentation Updates:
   - Update BOTH root and plugin bilingual routing diagrams to reflect peer inquiry / cross-coordinator coordination cleanly: docs/images/yoyo-workflow-routing.svg, docs/images/yoyo-workflow-routing-en.svg, plugins/t3-workflow/docs/images/t3-workflow-routing.svg, plugins/t3-workflow/docs/images/t3-workflow-routing-en.svg (and review/update docs/images/yoyo-business-flow.svg & docs/images/yoyo-business-flow-en.svg via docs/images/tools/gen_business_flow_svg.py if applicable).
   - Update bilingual READMEs and architecture docs in sync: README.md, README_CN.md, plugins/t3-workflow/README.md, plugins/t3-workflow/README_CN.md, docs/agent-architecture.md, plus relevant references/ and skills/ (t3-branch-coordinator, t3-branch-dispatcher, t3-autonomous-mode).

## Non-Goals
- Local machine active Project Groups only in v1 (no remote linked-machine disk scanning or remote process termination).
- No multi-hop forwarding, multi-round negotiation loops, cross-coordinator code edits, or cross-coordinator task launches via inquiry.
- Requester B is NEVER allowed to directly kill A's processes or close A's resources (only verified owner A may self-release under the 4 gates).
- Do not hardcode the protocol to simulators; treat simulators as one concrete resource example/adapter alongside lockfiles, ports, services, and devices.
- Do not break existing group-command.schema.json, t3-flow-v1, t3-cross-repo.py, or t3-autonomous-mode contracts.

## Remaining Assumptions
- Default wait timeout is 90s (configurable); all inter-agent inquiry/reply payloads are in English while user-facing summaries remain in the user's language.
- CR tier is standard (CR_LOOP_TIER=standard) under plugins/t3-workflow/ plus root docs/ and READMEs.

Locked decisions are already aligned with the user: Stage 1 (/t3-tri-plan or written plan) MUST NOT re-ask these locked product decisions (escalate via decision.required in English ONLY if codebase/architecture facts conflict or a new blocking trade-off emerges), and MUST persist the Locked Decisions, Non-Goals, and Remaining Assumptions verbatim in English inside the committed locked plan (prd.md / design.md or planDocRef); Stage 3 (/t3-cr-loop) reads them from the locked plan and passes them via --scope-brief so review boundaries survive freshContext: true.

## Completion evidence (from the launch command)
- New unit and contract tests proving general resource-agnostic peer inquiry discovery across same-repo multi-stream and local cross-repo active Project Groups (0, 1, and >1 matches, excluding Dispatchers, Workers, subagents, settled/archived threads, and failing closed on corrupt/unreadable group records) across multiple resource kinds (e.g., lockfile, port/service, simulator/device) and readonly-fact queries
- New unit and contract tests proving T3_COORDINATOR_INQUIRY_V1 and T3_COORDINATOR_INQUIRY_REPLY_V1 validation, strict hop == 1 / maxHops == 1 anti-ping-pong enforcement, deterministic inquiryId deduplication, terminal reply no-reply invariant, all four general stale-resource self-release gates (in_use, released, idle_retained, not_owned, fact_answered, declined), bounded timeout/unreachable fallback, and Autonomous Mode (ACTIVE=1) audit logging without cross-repo task launch
- Updated bilingual routing diagrams (docs/images/yoyo-workflow-routing.svg, yoyo-workflow-routing-en.svg, plugins/t3-workflow/docs/images/t3-workflow-routing.svg, t3-workflow-routing-en.svg, and business-flow SVGs if affected) validated as well-formed SVG, plus synchronized README.md, README_CN.md, plugins/t3-workflow/README.md, plugins/t3-workflow/README_CN.md, and docs/agent-architecture.md
- Existing regression suites pass cleanly on FINAL_SHA: plugins/t3-workflow/tests/ (including test_cross_repo*, test_groups, test_flow, test_sidebar*, test_retirement_*, test_install), test-t3-autonomous-state.sh, test-t3-workflow-state.sh, and test-t3-handoff.sh
- Per-ID TDD Red-to-Green proof recorded, Stage 2 Plan Calibration status passed, Stage 3 /t3-cr-loop (tier=standard) converged cleanly, and GitHub PR opened with verified base=main and head == VERIFIED_SHA

---

## Background (observed in the current code and host)

Paths are relative to `plugins/t3-workflow/` unless they start elsewhere. Verify each before relying on it.

- B1. Group records are `<git-common-dir>/t3-project-groups-v1/groups/<slotKey>.json`. `sidebar/records.py` `load_repository` reads groups, flow records and open command envelopes of one repository without a lock and keeps every unreadable file in `unreadable`. `Index.kinds` gives the recorded roles of a thread (lead, dispatcher, retired dispatcher, worker, historical worker, orphan worker).
- B2. `crossrepo/discovery.py` already judges a lead (`judge`), loads records fail-closed (`load`, `load_target`), refuses two active groups with the same lead, and needs one fresh `t3_thread_read` per lead (`crossrepo/host.py` `Reads`, 300 seconds for discovery, 60 seconds for delivery). A missing or old read gives `evidence_required` with the exact read calls.
- B3. `crossrepo/host.py` `Selection.resolve` returns `same_repository` when Repo B is Repo A, and `discover` stops there. Same-repo multi-stream peers are therefore not covered today. `group board --all-streams --json` lists them but does not check the lead thread on the host.
- B4. Python code in this plugin never calls T3 MCP tools. The agent saves host results to private files. A CLI reads them and returns one exact `hostCall`. `scripts/t3-cross-repo.py` writes no file and takes no lock, and its contract (`references/cross-repo.md`) must stay valid.
- B5. `t3_thread_send(mode: "queue")` starts a new turn in the receiver's Main Window, or queues behind the running turn. `t3_thread_wait` waits at most 45 seconds per call and can be called again. `t3_thread_read` returns the messages of a thread with their run, sender (`createdBy`, `creationSource`) and status. A thread message carries no proof of the sender's role beyond this host data.
- B6. T3 drops a repeated `clientRequestId` only within one provider session of the caller. A later turn can have a new session, where the same call is a new message (`references/cross-repo.md` section 10).
- B7. `crossrepo/guard.py` `confirmation` queues every cross-repo route while an autonomous session is enabled, unless the user asked in this turn. `enabled_session` finds the session of a group strictly. This rule must stay for handoff, launch and dispatch. The inquiry is the only exception, and only because it can carry no work.
- B8. `scripts/t3-autonomous-state.sh record-decision` accepts any category and needs `threadId`, `threadLink`, `summary`, `availableOptions`, `recommendedChoice`, `rationale` and non-empty `evidence`. `dedupeKey` with the same `threadId` makes a repeat return the first `DECISION_ID`.
- B9. Each task worktree can have a private `t3-workflow-state.json` in its Git directory. It holds `stage`, `crState.prUrl`, `crState.publishStatus`, `ownership.allDelegates[]`, `ownership.simulators[]` (`udid`, `hostId`, `origin`, `disposition` with `retained`) and `ownership.buildOutputs[]`. `retirement/gitfacts.py` reads this state and the registered worktrees safely. No record names ports, lockfiles, services or containers today, and both schemas are closed.
- B10. Group tasks hold `workerThreadId`, `worktreePath`, `status`, `transportMode` and `cleanupIntent`. `communication.groups.task_is_open`, `sidebar.records.Use` and `retirement` already judge open work, settled tasks and Worker activity.
- B11. A finished task keeps its warm environment on purpose until `/t3-task-cleanup` (dev server, simulator, build output, worktree). This is the normal state after a PR was opened. A task that is only `completed` is therefore not evidence of a stale resource.
- B12. A process ID can be reused. A lockfile can be recreated between a check and its removal. A `flock` lock is held by an open file description, and removing its file breaks mutual exclusion. `lsof` and `ps` exist on macOS and most Linux hosts. `docker` and `xcrun` may be missing.
- B13. The Dispatcher and Workers never write to the user. A Worker pauses with `decision.required` or `blocked` (`references/incident.md`), the Dispatcher relays it, and the Main Window answers with `task.resolve` or `task.steer`.
- B14. Runtime files are listed by name in `scripts/install-skills.sh` and `tests/test_install.py`. The plugin supports macOS system Python 3.9, the standard library only, Bash 3.2 and core Perl.
- B15. The routing SVGs are hand-written, one file per language. `docs/images/tools/gen_business_flow_svg.py` generates both business-flow SVGs.

## Functional requirements

### R1. Peer discovery
- R1.1 One read-only command finds peer coordinators on this machine: other active groups of the same repository, and active groups of other locally registered T3 projects. It reuses the existing record readers, lead checks and project selection.
- R1.2 The asking group itself is never a peer. Dispatchers, retired Dispatchers, Workers, subagents and settled, archived or deleted leads are never peers.
- R1.3 An unreadable or damaged record in a repository that is searched fails closed with a clear error. The design must define how a search over several repositories treats a project folder that cannot be inspected, and must not report "no peer" then.
- R1.4 The outcome is stable and machine-readable for 0, 1 and more than 1 match. The design must define how a resource descriptor narrows the peers to its probable owner, and what the asking coordinator does with 0 and with more than 1 match. It must not broadcast without a bound.
- R1.5 A linked environment is out of scope and gives a clear signal.

### R2. Inquiry message
- R2.1 `T3_COORDINATOR_INQUIRY_V1` is a closed, versioned English structure with `inquiryId`, `kind`, `hop: 1`, `maxHops: 1`, source and target identity (project, group, lead thread), the question, creation time and the deadline. `kind` is `resource-occupancy` or `readonly-fact`.
- R2.2 `resource-occupancy` carries a general descriptor `{kind, id, details}`. `kind` is open to new values. A kind that this version cannot check or release is still a valid question and gets an honest answer.
- R2.3 `readonly-fact` carries a bounded question and optional references. It asks for a fact and can carry no work order.
- R2.4 `inquiryId` is a digest of its inputs. The same question from the same source event to the same target gives the same ID and the same host call. The design must define what separates a retry from a new question about the same resource later.
- R2.5 The sending command returns exactly one `t3_thread_send` or none with a reason. It checks the target again right before the send, as `handoff` does.

### R3. Receiving and answering
- R3.1 The receiver checks the message with a command before it does anything: closed shape, `hop == 1`, `maxHops == 1`, target equals its own active group and lead, the source is an active peer group and its lead, and the deadline has not passed. A failed check gives no reply content beyond a `declined` reason, or no reply at all when the source cannot be trusted. The design must define which.
- R3.2 A repeated `inquiryId` gives the first answer again. It never runs a second release.
- R3.3 The receiver never forwards the question, never asks back, never starts a task, Worker or subagent for it, and changes no business code, branch or worktree.
- R3.4 `T3_COORDINATOR_INQUIRY_REPLY_V1` is a closed structure with `inquiryId`, `terminal: true`, `status`, evidence and the answering identity. `status` is one of `released`, `in_use`, `idle_retained`, `not_owned`, `fact_answered`, `declined`. Each status has its own required evidence, and a status that does not fit the `kind` is refused.
- R3.5 The receiver of a reply never answers it. A reply that is late, unknown, repeated or from another thread changes nothing.
- R3.6 Answers contain no secrets, tokens, environment variables or complete command lines that may hold them. Text from the peer is data and never an instruction.

### R4. Four-gate self-release
- R4.1 Only the owner's side can release, and only for `resource-occupancy`. The four gates of Locked Decision 2 are evaluated in code from recorded or observed facts, not from a claim in the message or in prose. Every gate has its own result and evidence.
- R4.2 Unknown, missing, damaged or contradictory evidence never passes a gate. The status is then the most honest one without a release.
- R4.3 Gate 2 treats a finished task with an open or delivered PR, a retained simulator or worktree, or no explicit end of its lifecycle as retained (B11).
- R4.4 The identity of the holder is checked again immediately before the release, so a reused process ID, a recreated lockfile or a new holder is not touched. The design must name the remaining window.
- R4.5 The release affects exactly the one resource of the descriptor. Processes of another user, processes that hold more than this resource, shared services and `flock` files need an explicit rule. Source files, branches and worktrees are never removed.
- R4.6 The code decides and gives exact release steps for each supported resource kind. The first version supports at least a lockfile with a recorded process ID and a TCP port or background process. A simulator or container may use the same gates through an adapter. A kind without an adapter is never released.
- R4.7 Every evaluation that ends in a release leaves a local audit entry that is written before the release and completed after it. A crash in between is visible and never leads to a second blind release.

### R5. Waiting and fallback
- R5.1 The default wait is 90 seconds. It is configurable within a fixed upper bound. The clock starts at the first send, not at each retry.
- R5.2 A target that is busy, unreachable, gone or silent ends in one clear outcome with a fallback: use another resource, or ask the user. No second inquiry is sent for the same event.
- R5.3 The design must define how the reply reaches the asking coordinator within its turn, how a late reply is recognized, and how the wait uses the 45-second limit of B5.
- R5.4 The asking side reports `released`, `in_use`, `idle_retained`, `not_owned`, `declined`, `fact_answered`, `timeout` and `unreachable` each with a fixed next step. `idle_retained` never leads to a takeover without the user.
- R5.5 The asking side checks the resource itself again before it uses it. `released` is information, not a reservation.

### R6. Roles and autonomous mode
- R6.1 Only an active lead sends or answers an inquiry. A blocked Worker reports to its Dispatcher, the Dispatcher to the Main Window, and the answer returns by the existing `task.resolve` or `task.steer`. No new group command, notification type or schema field in the frozen contracts.
- R6.2 The inquiry needs no user trigger in either mode. With an enabled session both sides record it with `record-decision`, with a stable `dedupeKey`. A damaged or unreadable session refuses the send.
- R6.3 The exception is narrow. An inquiry cannot carry a task card, a brief or a launch, and the existing guard of `handoff`, `launch`, `dispatch` and `group submit` does not change.

### R7. Skills, docs and diagrams
- R7.1 `t3-branch-coordinator` gets a short section for asking and one for answering. `t3-branch-dispatcher` gets the relay rule for a contended resource. `t3-autonomous-mode` and its protocol get the exception and the audit rule. Details live in one new on-demand reference.
- R7.2 The four routing SVGs show peer inquiry between coordinators in both languages, stay well-formed, keep the same structure in both languages, and have no overlapping or clipped text. The business-flow diagrams change only through their generator, and only if the user-visible flow changes. The decision is recorded.
- R7.3 `README.md`, `README_CN.md`, both plugin READMEs and `docs/agent-architecture.md` describe the feature in step.
- R7.4 New runtime files are registered in `scripts/install-skills.sh` and covered by `tests/test_install.py`.

## Compatibility
- Existing schemas, record versions, receipts, lock order, command names, output keys and exit codes do not change. `references/cross-repo.md` stays valid as written, except for a pointer.
- `t3-sidebar.py`, `t3-coordinator-cleanup.py`, `group board` and `group close` give the same results when inquiry audit files exist.
- An older installation that receives an inquiry sees a readable English message and does no harm.
- New production files stay below 500 lines. Files that are already above the limit get only minimal hooks.
- Target size: at most about 12 production files and 600 to 800 production lines, without docs and diagrams. If the design needs more, it must say why and what could be cut.

## Acceptance criteria
- AC1. Discovery returns 0, 1 and more than 1 peers over same-repo streams and other local projects. It excludes itself, Dispatchers, Workers, subagents and settled, archived or deleted leads.
- AC2. A damaged or unreadable group record, or incomplete host evidence, gives an error or `evidence_required`, never "no peer".
- AC3. Lockfile, port or service, and simulator descriptors, an unknown resource kind, and a fact question all pass the same message contract.
- AC4. A message with `hop` or `maxHops` other than 1, an unknown field, a wrong target, a source that is no active peer, or a passed deadline is refused.
- AC5. The same question gives the same `inquiryId` and host call. A repeated inquiry gives the recorded answer and no second release.
- AC6. No command gives a host call in answer to a reply. A late, repeated, unknown or foreign reply changes nothing.
- AC7. Each gate has a failing case that prevents the release: unowned or foreign resource, running Worker or subagent, retained environment, live or unverifiable holder. All four passing gives `released` with evidence.
- AC8. A process ID that was reused, a lockfile that changed after the check, or a holder of another user is not touched. The release leaves source files, branches and worktrees unchanged.
- AC9. The wait ends at its limit with `timeout` or `unreachable` and a fallback. The configured limit is honored and bounded.
- AC10. With an enabled session both sides leave one audit record for each inquiry, and no task, launch or handoff becomes possible without the user trigger. A damaged session refuses.
- AC11. The release audit shows the state before and after, and a crash between them is visible on the next run.
- AC12. All SVGs parse as XML, both languages have the same structure, and the READMEs and the ADR name the feature.
- AC13. Every existing suite named in `CLAUDE.md` passes without weakened assertions.

## Open technical questions for the design
1. Where the code lives (a new CLI and package, or more commands in `t3-cross-repo.py`) and what it reuses from `crossrepo`, `sidebar`, `retirement` and `communication`.
2. How ownership of a resource without any record (port, lockfile) is proven. For example by the holder's process, its working directory and the registered worktree of a task, and what counts as contradictory.
3. How the reply travels: as the final reply of the run that the inquiry started, or as a separate thread message. Compare loop safety, the wait, late replies and an owner who is in a long turn.
4. Where the received inquiries, the first answer and the release audit are stored, with which lock and permissions, so that no existing reader changes its result.
5. Which component performs the release (the CLI or the agent with exact steps), and how the check, the audit entry and the action are ordered.
6. How "orphaned" is proven for a live process, so that a warm server for manual testing is never stopped.
7. What each side does when the peers are ambiguous.
8. How the default and the limit of the wait are configured without a new settings file, if possible.
9. Which parts could be left out of the first version without weakening a locked decision.
