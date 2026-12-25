# Cross-Repo Coordinator Discovery, Handoff and Fallback Dispatch: Initial Design

Baseline: `9d6ba615d434b802e166faaefabc99c3d7eb0db8`. Paths are relative to `plugins/t3-workflow/` unless they start elsewhere. The locked decisions of the PRD are not reopened here.

## 1. Summary

Add a small package `crossrepo/` and one CLI, `scripts/t3-cross-repo.py`. The CLI reads Repo B's group records and saved host results, and returns either one exact host call or none. It never calls T3, writes no file and takes no lock.

Direct dispatch reuses `remote-legacy`. Repo B's identity is frozen in the existing immutable `task.launch` envelope. Narrow hooks in the group code check it at submission, binding and cleanup. No schema, record version, lock, store or transport mode is added.

## 2. Verified constraints that shape the design

| Fact | Evidence | Consequence |
|---|---|---|
| `scan_groups` returns `[]` for a dangling store link and does not check `status` | `communication/group_store.py:268,293` | Discovery uses `sidebar.records.load_repository`, which reports both as errors |
| Orphan flow threads have a separate role | `sidebar/records.py:36,328` | The exclusion set names `ORPHAN` explicitly |
| Archived threads are missing from listings but can be read | `tests/fixtures/sidebar-host.json:11` | A direct read proves that a lead is alive. A listing does not |
| Runtime identity and status are stored unchecked | `communication/group_receipts.py:396-408` | Binding needs evidence, and terminal status shortcuts are refused |
| A second launch of a live task can carry another payload | `communication/group_commands.py:175,205` | Admission compares the declared target |
| A cleanup without a binding falls back to the settle command | `communication/group_receipts.py:168,175` | A declared task needs a real binding |
| The merge gate compares the base only by branch name | `communication/group_commands.py:457,463` | `pr.merge` is refused for declared tasks |
| Drift skips every mode except `local-v2` | `communication/drift.py:111` | `drift.py` does not change |
| A local Repo B Worker is a hard `worktree_foreign` blocker | `retirement/facts.py:54-56`, `retirement/preflight.py:24,187` | One narrow classification hook |
| A Dispatcher rotation raises `epoch`; a lead takeover does not | `communication/groups.py:121,215` | `epoch` is not part of the handoff target identity |

## 3. Components

| Module | Responsibility | Lines |
|---|---|---|
| `crossrepo/__init__.py` | Package marker | 1 |
| `crossrepo/host.py` | Project resolution, page-chain check, link and thread evidence with its age | ~160 |
| `crossrepo/discovery.py` | Record eligibility, exclusions, slot filter, outcome | ~130 |
| `crossrepo/payload.py` | Validate the brief, render the handoff forms and the first Worker message | ~120 |
| `crossrepo/routes.py` | Default-branch probe and exact arguments of each route | ~170 |
| `crossrepo/guard.py` | Strict session check, target shape, frozen target lookup, the live check, binding and marker proof | ~210 |
| `scripts/t3-cross-repo.py` | Arguments and JSON output | ~80 |
| Hooks in `group_commands.py`, `group_receipts.py`, `group_cli.py`, `retirement/facts.py` | Calls into `guard` | ~90 |

This is 11 production code files plus the installer, and roughly 930 to 960 lines. That is above the 800-line target. The extra lines are the strict session check, the proof of the first binding, the send intent and the evidence validation. Each protects a fail-closed rule of the PRD. Calibrate the total after step 5 of section 14. If it exceeds 960, cut in this order:

1. The linked-environment project match. Ask the user for the project ID instead.
2. The `pr.merge` hook. Keep it as a Dispatcher rule.
3. The retirement hook. Document the blocker instead.

A declared task is **live** when it has a recorded Worker, one of the statuses `running` and `awaiting_remote_recheck`, and no `cleanupIntent`. `guard.is_live` is the only place that decides this. Every hook of section 8 that depends on the life of a task uses it.

`crossrepo` imports `sidebar`, `communication`, `standing.context`, `standing.location` and `retirement.messages`. Existing modules import only `crossrepo.guard`, lazily inside the hook, as `submit` already does for `delivery`.

### Sources of truth

| Fact | Owner |
|---|---|
| Which coordinators exist | Repo B's group records |
| Whether a lead is alive | A fresh `t3_thread_read` |
| Approved direct-dispatch target | The `task.launch` envelope, through `task.launchCommandId` and its digest |
| Observed Worker, worktree and run | Repo A's task entry |
| Autonomous state | The existing session file |
| Exact arguments of a new coordinator launch | The saved JSON output of the `launch` command |
| Exact arguments of a handoff | A pure function of the request and the rechecked target |
| Exact arguments of a Worker launch, choice or steer | A pure function of the frozen command envelope and the recorded binding |

## Invariants

- **I-1** A refusal, question or error never contains a `hostCall`.
- **I-2** An unreadable record, a missing group status or incomplete host evidence never produces `none`, `one` or `many`.
- **I-3** Discovery writes no file, creates no directory, takes no lock and uses no network.
- **I-4** Only the lead of an active group with fresh proof is a candidate. A thread ID prefix or title never decides this.
- **I-5** The destination of a declared cross-repo Worker has one source, the frozen `crossRepo` object. A Worker is bound only when its first message carries the marker of that launch command.
- **I-6** A bound cross-repo Worker is never replaced, and its task closes only through `task.settle`. Runtime updates move a declared task only from `queued` to a runtime status or between runtime statuses. They never leave a closed status. Settlement leaves no runtime flag and no open decision behind.
- **I-7** Repo A never writes to Repo B's group store.
- **I-8** `autonomous-policy` and standing rules never submit a `task.launch` whose payload `submit` does not validate. Only `local-v2` payloads are validated.
- **I-9** A task without a declared `crossRepo` target behaves exactly as today after its submission. The one exception is a `remote-legacy` task whose launch envelope is damaged. It is refused, because its target cannot be ruled out.
- **I-10** Existing lock order, schemas, record versions, output keys and exit codes do not change.
- **I-11** A message for a new coordinator names the exact slot to bootstrap and never an expected group or lead.
- **I-12** A session file counts as inactive only when it is absent or proves its own identity and its disabled state.
- **I-13** A retry repeats the same call. For `launch` it is the saved output. `handoff`, `worker-launch` and `worker-send` give the same call for the same input, and `handoff` checks its target again each time.
- **I-14** A declared task gets a new decision, choice or steer only while it is live. One decision has at most one open `task.resolve` command.
- **I-15** `worker-launch` and `worker-send` give a call only after its send intent is recorded in the group, and only to the thread that recorded it. The first record wins and stays. A missing thread or message proves nothing.
- **I-16** A declared `task.launch`, `task.resolve` or `task.steer` becomes `completed` only with proof of its effect: the recorded binding, or a completed run of the bound Worker that carries the command's marker.

## 4. CLI contract

Every command prints one JSON object. Exit 0 means a determined outcome, including a question for the user. Exit 2 means an error with a clear message on stderr and no call.

| Command | Main result |
|---|---|
| `resolve` | Repo B and its project, plus projects that could not be checked |
| `discover` | `none`, `one`, `many` or `evidence_required` |
| `handoff` | One `t3_thread_send`, `target_changed` or `evidence_required` |
| `default-branch` | `resolved` or a signal with suggestions |
| `launch` | One `t3_thread_launch`, `slot_occupied` or `groups_changed` |
| `dispatch` | A command and payload file content for `group submit` |
| `worker-launch` | One `t3_thread_launch` for the Dispatcher |
| `worker-send` | One `t3_thread_send` for the Dispatcher: a choice or a steer |

`handoff`, `launch` and `dispatch` also take `--group` (Repo A's group), `--request-id` (a durable ID of the source requirement) and `--user-trigger TEXT`. With an enabled session they can also return `confirmation_required` (section 9).

The agent redirects each `launch` output to a private file before it makes the call. That file is the retry source of section 11.

## 5. Repo B resolution (R1)

1. The agent saves each `t3_project_list` page together with the cursor it requested: `{"requestedCursor": null, "page": {...}}`. The first requested cursor must be null. Each later one must equal the previous `nextCursor`, and the last `nextCursor` must be null. A gap, a repeated cursor, a conflicting project ID or a malformed row is an error.
2. Archived and deleted projects are dropped.
3. Input matches by exact project ID, real workspace path, or the same Git common directory through `sidebar.records.common_directory`. That function raises for a missing folder and for a linked worktree that lost its repository. The rule is per project:
   - The project selected by ID or exact path, and a path given by the user, must be readable. Otherwise the command fails and names it.
   - Any other project that cannot be inspected is not a match. The output lists it under `unchecked`.
4. A title or remote URL alone returns `ambiguous` with candidates, even for one hit. After the user confirms, the command runs again with the project ID.

| Outcome | Meaning |
|---|---|
| `local` | Registered here. Carries the repository, workspace root and project ID |
| `same_repository` | Same common directory as Repo A. Continue the normal flow |
| `remote_only` | Found only in a saved project listing of a linked environment |
| `not_registered` | No match. Names `unchecked` projects and linked environments that were not checked |
| `ambiguous` | Several possible projects, or a match by name only |
| `not_a_repository` | The project folder is outside Git |

A saved `t3_environment_links` result must have a text `environmentId` and a `links` list of objects with a text environment ID. Anything else is an error.

Several projects of one repository are one repository for discovery. A launch prefers the project at the exact given path, then the one at the main checkout. Otherwise the user chooses.

For `remote_only` and `not_registered`, the coordinator says that group records cannot be read. It then offers cross-environment direct dispatch or a thread named by the user (section 7.1, `named`). A linked environment alone never proves that it hosts Repo B.

## 6. Discovery (R2)

1. Load Repo B with `load_repository`. Any `unreadable` entry fails the command and names the file, even when another slot was requested. This includes damaged flow records and open command envelopes, because the exclusions depend on them. Repo A's records are loaded the same way.
2. Require an explicit `status` of `active` or `closed` in every Repo B group. The reused reader treats a missing status as active, so this check is added on top of it. The reader itself does not change. Then build one `records.Index` over both repositories.
3. Take groups whose status is active. If there are none, return `none` without host reads.
4. Move a lead to `excluded` when the index names it as `DISPATCHER`, `RETIRED`, `WORKER`, `HISTORICAL` or `ORPHAN`.
5. Require one saved read per remaining lead, passed as `--read THREAD=FILE`. If any is missing or older than 5 minutes, return `evidence_required` with the exact `t3_thread_read` calls.
6. A read is one of two shapes. Anything else is an error, never an exclusion:
   - The host's definite answer that the thread does not exist: `_tag` is `OrchestratorMcpFailure` and `code` is `thread_not_found`, as in `retirement/evidence.py:133`.
   - A `thread` object with the same `threadId`, boolean `settled` and `archived`, a present `relationshipToParent` that is null or text, and a `projectId`. The project must be the group's own `project` or one of the listed projects in Repo B. `link` is optional. Step 8 handles a missing one.
7. A settled, archived or deleted lead goes to `inactive`. A subagent by `sidebar.placement.is_subagent` goes to `excluded`. That function is called only after the type check of step 6.
8. Every remaining candidate needs a link, because the user must be able to open each thread that is offered. It comes from the host read. The group's `leadLink` is used only when it contains the lead's thread ID, because a takeover without a new link keeps the link of the previous lead. Otherwise the outcome is `evidence_required` with `missing: link` and a new `t3_thread_read` call, and the lead stays in the output. Leads from step 7 need no link.

The filter uses `canonicalize_slot`:

| Input | Selection |
|---|---|
| Nothing | Every active group |
| Branch only | Every stream on that branch, each labelled |
| Branch and stream | Exactly that slot, case-insensitive |
| Branch and explicit empty stream | The unnamed default slot |
| Stream without branch | Refused |

Each candidate carries `targetRef`, `stream`, `groupId`, `projectId`, `threadId` and `link`. The order is stable: target, stream, group ID. The output also lists `otherActive`, `inactive` and `excluded`, so a filter, a settled lead or a role conflict never hides a coordinator from the user. `activeGroups` lists the IDs of all active groups in Repo B for the later `launch`.

Evidence age is the file's modification time. It shows when the result was saved, not when the host answered, so the skill requires the read immediately before the command.

## 7. Routes

### 7.1 One match: handoff (R3)

Repo A first settles the shared contract. Its own work continues in its own group and never waits for Repo B.

The message is English Markdown. Its first line is `T3_CROSS_REPO_HANDOFF_V1 <handoffId>`. The target block has three forms:

| Form | Used by | Target fields | Receiver |
|---|---|---|---|
| `existing` | `handoff` | Group ID, target ref, stream and lead | Compares them with its own board and declines on a difference |
| `new` | `launch` | Project, target ref and stream | Bootstraps exactly this slot first, then checks that its own group has it |
| `named` | `handoff --named-thread` | Thread ID and environment | Runs `group board --lead` for itself. If it leads an active group, it continues there. Otherwise it tells the user and does no work |

An empty stream is written as `(default)`. It is a valid value. The message holds:

- source project, group, lead thread and link
- the target block
- goal, locked decisions, Non-Goals, context, cross-repo contracts, acceptance evidence and remaining assumptions
- receiver rules: inspect the codebase, do not ask locked decisions again, run your own confirmation card and dispatch

A missing or empty required field is an error. The payload never claims UI sign-off and does not use the external design handoff builder.

Immediately before delivery, `handoff` reads Repo B again with the checks of section 6 and needs a lead read that is at most 60 seconds old. Group ID, slot, lead, active status, role and host state must be unchanged. `epoch` is not compared, because a Dispatcher rotation keeps the same coordinator. A difference returns `target_changed`, and discovery starts again.

**A thread named by the user.** This form is only for `remote_only` and `not_registered`. The user gives the exact thread. `handoff --named-thread ID [--environment ID]` opens no Repo B path and claims no discovery. It needs the same fresh read as above: the thread exists, is neither settled nor archived and is not a subagent. A linked `environmentId` is part of both the read and the send. The session rule of section 9 applies. The result is labelled `user_named`.

Otherwise the result is one call:

```json
{"tool": "t3_thread_send", "args": {"threadId": "…", "mode": "queue", "clientRequestId": "xrepo-send-…", "message": "…"}}
```

The `handoffId` and the `clientRequestId` are digests of source group, request ID and the complete target block: form, group, slot and lead for `existing`, thread and environment for `named`. So a new group of the same lead is a new delivery. A changed brief needs a new request ID. For a retry the agent runs `handoff` again with a new read. An unchanged target gives the same call. After a takeover, settlement or closure it gives `target_changed`, the `handoffId` of the original target and no call. The coordinator shows the target link to the user.

A short window remains between the check and the send:

| Change in the window | Result |
|---|---|
| Lead archived | The host refuses the message. Discovery runs again |
| Lead settled | The message wakes it |
| Group closed or taken over | The receiver compares the expected target with its own board, declines and reports back |

The receiver also ignores a `handoffId` that it has already accepted.

### 7.2 More than one match

The coordinator shows target branch, stream and link of each candidate. It also offers a new coordinator or direct dispatch.

### 7.3 New coordinator (R4)

`default-branch` compares `git symbolic-ref --quiet refs/remotes/origin/HEAD` with `git ls-remote --symref origin HEAD`. The remote call has a 10-second timeout and cannot prompt. It never changes a ref.

| Evidence | Outcome |
|---|---|
| Both name the same valid branch | `resolved` |
| Local value missing | `local_head_missing`, suggests the remote branch |
| Values differ | `head_stale`, shows both |
| Remote unreachable | `origin_unreachable`, suggests the cached branch |
| Remote has no single symbolic HEAD, or no `origin` exists | `remote_head_missing` or `origin_missing` |

For every outcome except `resolved`, the coordinator asks the user and passes the confirmed branch to `launch`.

`launch` reads Repo B's group records again. It decides from the records alone, so it needs no host read. `groups.bootstrap` also looks only at the records.

- **The requested slot has an active group.** The result is always `slot_occupied`, with the group, lead and link, whether the lead is live or not. The user routes to that lead or chooses a new stream name. `launch` never takes a slot over and its message never mentions `--takeover`. A user who wants a takeover does it in a Repo B window with the existing bootstrap confirmation, which also covers an old Autonomous patrol.
- **Another active group was not shown to the user.** The agent passes each ID of the last `activeGroups` as `--shown-group`. If the records now hold an active group outside this list, the result is `groups_changed`, and discovery starts again. Groups that were shown, including those outside the requested filter, do not block the launch.

This also covers R4.3. A second coordinator on another slot is possible only after the user saw the existing groups and still chose creation.

The successful call has these arguments:

| Argument | Value |
|---|---|
| `projectId` | Repo B's project |
| `title` | A plain deterministic title that names the branch and stream. It has no routing effect |
| `workspaceStrategy` | `{"type": "worktree", "baseRef": "origin/<branch>", "startFromOrigin": true}` |
| `modelSelection` | From the saved `HANDOFF` role; the field is absent when the role is unset |
| `clientRequestId` | A digest of source group, request ID, project, slot and message |
| `message` | `/t3-branch-coordinator`, a blank line, then the payload in its `new` form |

The model comes from `panel.py handoff --repo <Repo B>`. The child process gets no `T3_MODEL_*` variables, because the panel would read Repo A's thread and task as scope. A panel failure is an error, not an unset role.

Two source windows can still launch for one slot. Repo B's bootstrap lock admits one lead. The `new` form tells a thread whose bootstrap is refused to stop before any dispatch and to report its link and the refusal to the source lead.

A launched coordinator is invisible to `t3-handoff` until it has bootstrapped. `references/cross-repo.md` says so.

### 7.4 Direct dispatch (R5)

`dispatch` returns a `task.launch` command for Repo A's group with `authSource: "user-confirmed"`, `transportMode: "remote-legacy"` and this payload:

```json
{
  "crossRepo": {
    "version": 1, "projectId": "…", "repository": "<git common dir, or null when linked>",
    "workspaceRoot": "…", "environmentId": "local", "targetBranch": "main",
    "trigger": {"source": "user", "statement": "…"}
  },
  "launch": {"title": "…", "message": "<complete first message>", "modelSelection": {"instanceId": "…", "model": "…", "options": {}}}
}
```

Both objects are closed shapes. `launch` has no project, environment or workspace field, so nothing can compete with `crossRepo`. `targetBranch` is the only branch field. The Worker always starts from `origin/<targetBranch>` and targets that branch. A local Repo B without an `origin` remote is refused with a clear error. `trigger` is optional without an enabled session and required with one.

For a local target, `repository` must be the real common directory of `workspaceRoot` and must differ from Repo A's. For a linked target, `environmentId` is the linked ID, `repository` is null and no local path is opened. The output says that Repo B's disk was not checked.

**Everything is frozen at submission.** `dispatch` creates the command ID and renders the complete first message, so nothing has to be added at launch:

- First line: the marker `[t3-xrepo:<groupId>:<commandId>]`.
- Repo B project, target branch and base, rendered from `crossRepo`.
- The task content of the Section B1 card: goal, locked decisions, Non-Goals, authorization, workspace rules and completion evidence.
- The report rule of the existing `remote-legacy` mode: each turn ends with a final reply that has the marker, the kind (`progress`, `decision` or `result`) and the full content. A question ends the turn and has at least two options and a recommendation. The Worker sends no thread message to Repo A, so the message names no address that a rotation could make stale. No `t3-flow` sidecar, no Repo A project key and no grouped `_routing`.

`modelSelection` is optional. For a local target the coordinator may fill it from a `HOST` batch of this group before the confirmation card. For a linked target it is absent, because the local capabilities say nothing about that machine. `submit` checks that the message starts with the marker of this group and command, and refuses `_routing` and an unfilled `<PLACEHOLDER>`.

**Flow in Repo A's group**

1. The user confirms the normal card, and `group submit` freezes the command. This also works while no Dispatcher is bound.
2. The Dispatcher claims the command and records the send intent with the existing `group complete --status dispatched`. The hook of section 8 stores `sendIntentAt` and `sendIntentBy` once.
3. It runs `worker-launch`. This verifies the claim, epoch, digest, `command_id == task.launchCommandId` and that this thread recorded the intent. It takes title, message and model from `launch`, and `projectId`, `workspaceStrategy` (`worktree`, `origin/<targetBranch>`, `startFromOrigin: true`) and, only for a linked target, `environmentId` from `crossRepo`. `notifyOnCompletion` is true. The `clientRequestId` is a digest of group and command ID. The same command always gives the same call. For a bound task the result is `already_bound` without a call.
4. The Dispatcher reads the new thread's messages from the start and runs `group remote-state` with `--worker-read FILE`. Section 8 lists the checks. Then it runs `group complete`, which needs this binding.
5. Only an explicit `task.settle` starts the existing remote cleanup, receipt and settlement.

**Reports and decisions.** The Worker has no flow record, so the round trip uses the existing `remote-legacy` pull:

1. The first turn wakes the Dispatcher through `notifyOnCompletion`. For later turns, and after a rotation, the Dispatcher attaches `t3_thread_wait` to the bound Worker. A host that cannot do this for a linked thread uses the existing `awaiting_remote_recheck`.
2. It reads the final reply with `t3_thread_read` from the bound thread, and only from there. It relays progress and results with `group notify` (`milestone`) and a question with `group notify` (`decision.required`). Every notification of a declared task has its `taskId`.
3. A `decisionId` is `xd-<Worker run number>-<launch command ID>`, and the `notificationId` adds the epoch. If the group already has this `decisionId`, the question was relayed and is not sent again. So a report that is read again after a rotation opens no second decision.
4. The user decides in Repo A's Main Window. The coordinator submits `task.resolve` with that `decisionId`. This also covers a plan approval, because `plan.approve` belongs to the flow record.
5. The Dispatcher claims the command, records the send intent as for a launch and runs `worker-send --command <id>`. This gives one queued `t3_thread_send` to the bound Worker, with the command's marker, the frozen choice, a `clientRequestId` from the command ID and, only for a linked target, the `environmentId`. After the send it reads the Worker thread and runs `group complete --worker-read FILE`. The command and its decision close only when a run with the marker has completed. A queued or running one leaves the command open, and the Dispatcher waits for it as in item 1. Cleanup waits for this proof, so it never overtakes a choice. A `task.steer` takes the same way with its summary. The Dispatcher never calls `t3-flow.py prepare` for this task.
6. Open commands and decisions are recovered from the group record as usual.

## 8. Hooks in existing code

`guard.frozen_target(repo, group, task_id)` returns the verified `crossRepo` object, or `None` for a task without one. It reads nothing and returns `None` unless the task is `remote-legacy` and has a `launchCommandId`. For such a task an unreadable or changed envelope is an error (I-9).

| Place | Check |
|---|---|
| `submit`, `task.launch` | In every mode except `local-v2`, `authSource` must be `user-confirmed`. A declared target is allowed only with `remote-legacy`, must have the closed shape of section 7.4 and must not name Repo A. A second launch command is accepted only for a rejected task that has no recorded Worker. The session rule of section 9 applies |
| `submit`, `task.resolve` and `task.steer` | Refused for a declared task that is not live. `task.resolve` is also refused while another open command resolves the same `decisionId`. The checks run under the group lock. A replay of the same command still returns the existing one |
| `notify`, `decision.required` | After the replay branch, refused for a declared task that is not live. A question that is read after cleanup has started is relayed as a `milestone` |
| `submit`, `pr.merge`, `plan.approve`, `stage.advance` | Refused for a declared task. The task has no flow record, and the user or Repo B's own process merges its PR |
| `complete --status dispatched` | For a `task.launch`, `task.resolve` or `task.steer` of a declared task it records `sendIntentAt` and `sendIntentBy` under the group lock. The first record requires a queued unbound task for a launch, a live task for a choice or steer and, for a choice, a decision that is still open. A later call changes neither field |
| `complete --status completed` | A declared `task.launch` requires the recorded binding of this command. A `task.resolve` or `task.steer` requires the send intent and `--worker-read`, in which `retirement.messages.marked_runs` finds exactly one run ID with the command's marker, sent by `sendIntentBy`, and `recentRuns` shows that run as `completed`. A match without a run ID is no proof. This also covers the default status of `group complete`. A command that is already completed replays as today |
| `complete --status rejected` | With `sendIntentAt`, `--error` must begin with `host_refused:`, `run_ended:` or `user_confirmed_absent:`. `run_ended:` is for a choice or steer whose marked run is `failed`, `cancelled` or `interrupted` in `--worker-read`. Its decision stays open, so the user can answer again with a new command. `host_refused:` is only for the thread in `sendIntentBy`, and only when the host definitely refused the first and only call. After an unclear reply a later error proves nothing about the first call. Then only the user can confirm that no Worker or message exists. Without `sendIntentAt` the present rule applies |
| `set_remote_task_state`, first binding | For a declared task `--worker-read` and `--worktree` are required. The read must reach the start of the thread (`retirement.messages.parse` and its `whole` flag), and the oldest user message must have the exact marker of `task.launchCommandId` as a line of its own and come from `sendIntentBy`. The host may add a line before the text of an agent, so the marker need not be the first line. `marked_runs` already matches this way. This ties the thread to this launch and not only to Repo B. Thread, project and `worktreePath` of the read must match. For a linked target the two path texts must be identical. A local worktree must be a linked worktree of the frozen repository, and neither its main checkout nor a Repo A path. The deterministic launch request ID is stored. A different one is refused |
| `set_remote_task_state`, later calls | Thread, environment, worktree and launch request ID cannot change. An omitted value keeps the stored one. Run and recheck state can change |
| `set_remote_task_state`, status | For a declared task only `running` and `awaiting_remote_recheck` are accepted. An omitted status follows the recheck flag. Everything else is refused, including `queued`. Under the group lock the stored status must be `queued` for the first binding, and one of the two runtime statuses for a later call. A late update of a settled task is refused and changes nothing |
| Environment | For a declared task with a local target, `local` and the group's own environment ID both become `local` before they are stored or compared. This holds in `set_remote_task_state` and in `freeze_cleanup_intent`. A linked ID is compared as it is |
| `freeze_cleanup_intent` | A declared task needs its recorded Worker and worktree, and the frozen environment. The fallback to the settle command is not available. It is refused while a `task.resolve` or `task.steer` of the task is open. The Dispatcher first finishes a sent one and rejects an unsent one. Because both sides use the group lock, either the send intent or the cleanup comes first |
| `settle_cleanup` | When a declared task becomes `settled`, the same transaction clears `awaitingRemoteRecheck`, because no later update may do it and `sidebar/records.py` counts the flag as open work. Its open decisions become `superseded` through `upsert_or_transition_decision`, and their pending `notification.deliver` items get the state `superseded`, so no later flush sends the question. The notification records stay for replay |
| `retirement/facts.py`, `_place` | A Worker is `REMOTE` when every one of its tasks has a declared target. All other Workers keep the present rule. If the envelope cannot be verified, the present rule also applies |

`sendIntentAt` and `sendIntentBy` are additional optional fields of a command entry. Old code ignores them, and no schema or record version covers these entries.

The admission checks run after the existing replay branch, so an already submitted command still replays. Git and session reads happen before the group lock, and a failed read is raised only after the replay branch. The target and current binding are compared again under the lock. The lock order does not change.

`remote-state` and `task-state` share the parser loop, so `--worker-read` is added once and covers both. `complete` gets the same option. It is optional for all other tasks.

Later path checks of a linked Worker keep the existing `normalize_worktree_path`. It resolves local links, but the bound thread and environment already identify the Worker, and the first binding compared the unchanged texts.

## 9. Autonomous guard (R6)

`guard.py` has its own strict, read-only session check. `retirement.evidence.sessions` is not used. It accepts contradictory or wrongly scoped files, because it only displays them.

The check looks at four files: the grouped session, the standalone sessions of the lead and of the `groupScopeId`, and `default.json`. For each file:

1. The files are read through the existing safe reader: `standing.context.resolve` and `standing.location.open_directory`. It refuses links, foreign owners and open session folders, and it accepts the state root and the project folder with the wider mode that released versions created. A missing folder or file is no session.
2. `schemaVersion` must be the integer 1 and not a boolean. `enabled` must be boolean and agree with `status` (`active` or `disabled`). `sessionId` must match the ID pattern of the script, and `coordinatorThreadId` must be text. `projectKey` and `coordinatorKey` must match the file's location.
3. A grouped session must also name this `groupId` and `targetRef`.
4. An enabled `default.json` always counts, whatever its `coordinatorThreadId` is. The released script writes this file both without `--coordinator` and with `--coordinator default`, so its owner does not say whose session it is. Its `queue-pending` arguments use `--coordinator default`.
5. Every other content is damaged state.

| State | Result |
|---|---|
| No enabled session | Unchanged interactive flow |
| Enabled, with a user-trigger statement | Allowed. Direct dispatch keeps the statement in `crossRepo.trigger`. `submit` checks this again, so a session that was enabled after `dispatch` also needs it |
| Enabled, without it | `confirmation_required`, no call, and a ready `pendingItem` with its `queue-pending` arguments |
| Unreadable or damaged | Exit 2 |

The pending item has `threadId`, `threadLink`, `branch`, `blockingPoint`, `riskReason`, `impactAnalysis`, `options`, `recommendedOption` and a `dedupeKey` from route, target and request ID. `threadLink` must not be empty for the shell script, so it is the group's `leadLink`, then the session's `coordinatorLink`, then the lead's thread ID. If several sessions are enabled, the item is for the first in the order of the four files above.

The check runs in `handoff`, `launch` and `dispatch`, and again in `submit` for a declared target. The statement is a declaration by the agent. It stops an unattended patrol that follows its instructions, but it cannot prove who typed.

An undeclared payload cannot be recognized as cross-repo. `submit` validates only `local-v2` payloads. For this reason every autonomous `task.launch` in the other three modes is refused. This is the only deliberate change for undeclared launches. It matches the existing rule that a separate task always needs the user (`skills/t3-autonomous-mode/SKILL.md:17`). Already submitted commands still replay and finish.

## 10. Other consumers

- **Sidebar.** No code change. Archiving a Repo B Worker needs the listing of Repo B's project. Document this in `references/sidebar.md`.
- **Coordinator cleanup.** An unsettled declared Worker reports `remote_cleanup_required`. A settled one with a Dispatcher-verified receipt no longer blocks. Retirement never touches Repo B's worktree.
- **Drift, watchdog and reconcile.** No change.
- **Stop guard in Repo B.** It cannot verify Repo A's cleanup header. The suite must run the real cleanup message of Repo A through `handle_prompt_bind` and `handle_stop` in a Repo B that has its own active group. Neither may block, and Repo B gets no session file.
- **`t3-handoff.sh`.** No change.

## 11. Failure recovery

| Failure | Recovery |
|---|---|
| Lost reply to a coordinator launch | Repeat the saved `hostCall` unchanged, with its original `clientRequestId`. Never run `launch` again for this, because the slot, the model setting or the groups can have changed |
| Lost reply to a handoff | Run `handoff` again with a new read. If the result is `target_changed`, look for the original `handoffId` in all incoming messages of the earlier target before a new route. An incomplete read is no proof |
| Lost file of a coordinator launch | Look for a thread in Repo B's project whose first message has the `handoffId`. One match is the result. Otherwise report it and ask the user |
| Crash after envelope publication and before the group update | Submit the same command again |
| Crash before the send intent is recorded | Nothing was sent, because no call existed. Continue with the next step |
| Unclear reply or crash after the intent of a Worker launch, same Dispatcher | Look up the request with `t3_thread_list(clientRequestId)`. If it finds a thread, bind it. Otherwise run `worker-launch` again and repeat the identical call |
| Crash after the binding and before completion | Run `group complete`. The binding is the proof, and `worker-launch` gives no call |
| Still no clear result | Set `reconcile_required`, tell the user and keep the task open. Never replace it on a miss, because the launch can still be in flight |
| Unclear reply or crash after the intent of a choice or steer, same Dispatcher | Read the Worker thread. A completed run with the marker completes the command, a queued or running one is awaited, and one that ended otherwise is rejected with `run_ended:`. Without the marker repeat the identical call |
| Another Dispatcher takes over a command with a send intent | It gets no call. The host lookup by `clientRequestId` finds only the caller's own launch, and deduplication between callers is not proven. It looks for the marker in the first messages of Repo B's threads, or in the bound Worker thread. A match is handled as in the rows above. Without a match it sets `reconcile_required` and tells the user |
| A command with a send intent must be rejected | Only with one of the three codes of section 8. Without an intent directly |
| More than one thread with the marker | Mark the command `reconcile_required`. Never launch a replacement |
| Crash during settlement | The existing `cleanupIntent` recovery applies |

## 12. Skills, documentation and installation (R7)

- `skills/t3-branch-coordinator/SKILL.md`: a short routing section and the intake rule. The intake rule branches on the target form. For `existing` it compares the target with `group board --lead` and declines on a difference. For `new` it bootstraps the named slot with an explicit `--stream` first. For `named` it continues only when it leads an active group. All three ignore a known `handoffId`, keep locked decisions and run their own card.
- `skills/t3-branch-dispatcher/SKILL.md`: `remote-legacy` also covers a local Repo B. Use `worker-launch` and `--worker-read`, `worker-send`, the recorded send intent and the recovery of section 11 and the decision round trip of section 7.4.
- `references/cross-repo.md`: the only detailed reference.
- Update root `README.md` and `README_CN.md`, both plugin READMEs, `references/sidebar.md` and `docs/agent-architecture.md`.
- Register the script, package and reference in `scripts/install-skills.sh`. Add `crossrepo/*.py`, the script and the reference to `tests/test_install.py`.
- Raise the plugin version from 1.9.0 to 1.10.0.

## 13. Acceptance mapping and tests

New suites: `tests/test_cross_repo.py` and `tests/test_cross_repo_groups.py`. They use real temporary repositories, linked worktrees and a local bare remote. No live T3 call is made.

| AC | Design | Required cases |
|---|---|---|
| AC1 | Section 6 | 0, 1 and 2 groups; closed; settled, archived and deleted lead |
| AC2 | Section 6 filter | Branch with default and named streams; exact slot; case; empty stream; stream without branch; `otherActive` shown |
| AC3 | Section 6, I-4 | Dispatcher, retired, Worker, historical, orphan, subagent and unbound chat excluded; Worker named only in Repo A excluded; `mcp:launch:` lead included |
| AC4 | Sections 5 and 6, I-1 to I-3 | Corrupt, unreadable, misnamed, unsafe and dangling store; bad and missing status; duplicate ID; damage in another slot; missing first page; broken cursor chain; stale or malformed read; missing or non-text `relationshipToParent`; a lead in a foreign project; an eligible lead without any link; a takeover that kept the old `leadLink`; a settled lead without a link beside a healthy candidate; malformed environment links; no call and unchanged file listing |
| AC5 | Section 5 | Not registered, remote-only, ambiguous, name only, archived project, same repository, not a repository; an unrelated project with a deleted folder or a broken worktree is only listed; the same defect in the requested project is an error |
| AC6 | Section 7.1 | Exact call; identical repeat; closed, taken over, settled and archived after discovery; a takeover between an unsent first attempt and its retry gives no call; a closed group and a new group of the same lead have different IDs; an accepted handoff found by its `handoffId` in a later message of an existing coordinator; Dispatcher rotation does not change the target; the `existing` form carries group and lead; the `named` form after `remote_only` and `not_registered`, with a linked environment, without Repo B disk access, and refused without liveness evidence or user trigger |
| AC7 | Section 7.3 probe | Agreement, `develop`, missing, stale, unreachable, no symbolic HEAD, no `origin` |
| AC8 | Section 7.3 launch | With and without `HANDOFF`; Repo A's `T3_MODEL_*` set; panel failure; occupied slot with a live and an inactive lead; a shown group on another slot does not block; a new unshown group does; the `new` form for the default slot and a named stream, without group, lead or takeover; a saved call stays valid after bootstrap and after a changed `HANDOFF` role |
| AC9 | Sections 7.4 and 8 | Full lifecycle through both CLI aliases; wrong thread, project, repository, worktree and environment; another Worker of the same repository without the marker; an incomplete message read; missing `--worktree`; extra workspace fields in `launch`; replaced Worker; second launch of a live and of a bound task; every closed status, `queued` and an unknown word; machine ID and `local` mixed across `remote-state` and cleanup; submission without a Dispatcher; a first message without the marker, with `_routing` or with a placeholder; no call before the send intent; identical repeated `worker-launch` and `worker-send` output, also after a changed `HOST` role; no call for a second Dispatcher; `group complete` without `--status` on a claimed launch, choice and steer without proof; a crash between binding and completion; a failed retry after an unclear first call; `environmentId` on every call to a linked Worker and on none to a local one; an accepted launch with a lost reply and a thread that is not visible yet, with a rotation in between: no rejection, no changed call and no replacement; one decision round trip; two `task.resolve` commands for one decision with a rotation; settlement before the send intent of a choice, and the reverse order; a marked message without a run ID, and a queued, running, cancelled, failed and completed run, each with `complete` and `freeze-cleanup`; an undelivered question before settlement has no call afterwards; a first question after cleanup has started; the same question read again after a rotation; settlement from `awaiting_remote_recheck` with a clear flag afterwards; no open command or decision left after settlement; a runtime update after settlement through both aliases, with and without a status; `plan.approve` and `stage.advance` refused; unbound cleanup; linked environment; `pr.merge` refused |
| AC10 | Section 9 | Three routes refused; the item accepted by the real `t3-autonomous-state.sh` and deduplicated on repeat; empty `leadLink`; contradictory, wrongly scoped, linked and boolean-version session files; ownerless default session; a session created by the real script under `umask 022` is accepted as valid; sessions enabled without a coordinator and with `--coordinator default`, whose `queue-pending` arguments the real script accepts; session enabled between `dispatch` and `submit`; undeclared autonomous launch in every transport mode except `local-v2`, and standing launch, refused |
| AC11 | I-9, I-10 | Every suite in `CLAUDE.md`, with unchanged assertions |

One table-driven test runs every writer of a declared task (`submit`, `complete` with each status, `notify`, `remote-state`, `task-state`, `freeze-cleanup`, `settle-cleanup`, `worker-send`) against each task state (queued, running, awaiting recheck, cleanup frozen, settled, rejected).

Two host facts need one live check with disposable threads before release, because fixtures cannot prove them. It needs the user's permission. The results become fixtures:

1. A repeated `clientRequestId` for send and launch from the same thread gives one message or thread, as the host's tool description says. Check a linked environment too, if one is available. Where this fails or was not checked, nobody repeats a Worker call: the same-Dispatcher rows of section 11 follow the row for another Dispatcher.
2. The stored text, sender and run of an agent-launched first message, and the run order of two queued messages.

Also test a `local-v2` cleanup, a task entry without `launchCommandId` and an undeclared `remote-legacy` task with a damaged envelope. Add a source-contract test that the intake rule covers all three target forms. Also test retirement for settled and unsettled declared Workers, and show that an undeclared local `remote-legacy` Worker keeps its present classification. Record Red-to-Green proof for each ID.

## 14. Implementation order

1. Write failing AC1 to AC5 tests. Then add `host.py`, `discovery.py` and their commands.
2. Add the session check and pending item in `guard.py`. Test them with the real shell script.
3. Add `payload.py` and `handoff` (AC6).
4. Add the branch probe and `launch` (AC7, AC8).
5. Add the target shape, `dispatch` and `worker-launch`. Then add the `submit`, `notify`, `complete`, `remote-state` and cleanup hooks and `worker-send` (AC9, AC10). Run `test_groups.py` after each hook.
6. Check the stop guard in Repo B, then add the retirement hook.
7. Add skills, reference, READMEs, installer entries and version.
8. Run all `CLAUDE.md` suites and the installer cycle with a temporary `--target`.

Steps 1 to 4 do not touch group code. Step 5 can be reviewed on its own.

## 15. Rollback

1. Remove the coordinator skill section to stop new routes.
2. Settle every bound task with a declared target. Reject an unbound one only by the rule of section 11. If its launch is unresolved, wait for the user's decision before the revert.
3. Revert the code. Old code ignores the additional payload key.

If open tasks cannot be settled first, old code can still finish them as `remote-legacy`, but without target checks. The Dispatcher must then compare project and worktree by hand. Handoffs and launched coordinators need no rollback.

## 16. Remaining risks

- **Delivery is not atomic.** T3 has no conditional send. The short evidence age and the receiver check limit the effect.
- **The user trigger is not proof.** A stronger form needs trusted turn origin from the host.
- **Request deduplication depends on the host.** Section 13 has the live check and the fallback. If a result stays unclear, report it and do not create a new ID.
- **Unrelated damage blocks routing.** This is the required fail-closed behavior. The error names the repository and file.
