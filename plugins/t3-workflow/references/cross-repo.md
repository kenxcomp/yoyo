# Cross-repo coordinator routing

Use this reference when a requirement in Repo A also needs changes in Repo B. `scripts/t3-cross-repo.py` reads Repo B's group records and saved host results. It returns one exact host call or none. It never calls T3, writes no file and takes no lock. Run it from a Repo A checkout.

Asking the user stays in the coordinator skill. The Worker lifecycle stays in the Dispatcher skill. This file holds the commands, formats and recovery rules. A question to another coordinator about a local resource or a fact moves no work and follows [peer-inquiry.md](peer-inquiry.md) instead.

## 1. Output rules

Every command prints one JSON object on one line, with a text field `outcome`.

- Exit 0: a determined outcome, including a question for the user.
- Exit 2: an error. stdout is empty and stderr has one line that starts with `t3-cross-repo:`.
- `hostCall` is `{"tool", "args"}`. It exists only when `outcome` is `ready`. `dispatch` is `ready` without a `hostCall`, because `group submit` is the next step.
- `calls` lists read-only host calls that are still needed: `t3_thread_read`, or `t3_project_read` for a name (section 3). It exists only with `evidence_required`.

Damaged or incomplete input is always exit 2. It never becomes an empty result.

## 2. Saved host results

| Option | File content |
|---|---|
| `--projects FILE` | A JSON array with every `t3_project_list` page of this machine: `[{"requestedCursor": null, "page": {"projects": [...], "nextCursor": 2}}, {"requestedCursor": 2, "page": {...}}]`. The first requested cursor is null, each later one equals the previous `nextCursor`, and the last `nextCursor` is null. The key `nextCursor` must be present in every page |
| `--environment-links FILE` | The `t3_environment_links` result. It needs a text `environmentId` and a `links` list of objects that each have a text `environmentId` |
| `--linked-projects ENV=FILE` | The same page array as `--projects`, read with `environmentId: ENV`. Repeatable |
| `--read THREAD=FILE` | One `t3_thread_read` result of exactly that thread. Repeatable |
| `--worker-read FILE` | Every `t3_thread_read` page of the Worker thread, newest first, back to the page without an `earlierPosition` or with null there: `[{"requestedCursor": null, "page": {...}}, {"requestedCursor": 42, "page": {...}}]`. `requestedCursor` is the `beforePosition` of that read. The first one is null and each later one equals the `earlierPosition` of the page before it. No other key is allowed. A single read that reaches the start of the thread can be saved as its plain page object. Read with `maxCharsPerItem: 20000` and `runLimit: 50` |

The newest page of `--worker-read` must show the project and the worktree. T3 Code 0.1.18 shows only the thread itself on the later pages, and what they repeat must agree with the newest one.

A cut text in `--worker-read` matters only where the missing part could change the proof. Its last visible line never counts as a complete line. A binding needs the complete marker line in the visible part of the oldest user message. For `group complete`, every later user message from `sendIntentBy` that is cut must show the marker of this command as a complete line. Otherwise the read is refused.

Every project needs a text `id`, `title` and `workspaceRoot`. `archivedAt`, `deletedAt`, `pinnedAt` and `repositoryIdentity` can be absent, which means null. T3 Code 0.1.18 leaves them out for a caller inside a thread, and it shows of the repository only the `canonicalKey`. The times are otherwise null or text. One project ID with two different rows is an error, and so is a repeated cursor.

The array of `--projects` and `--linked-projects` can also hold `{"read": ANSWER}` entries at any place, where `ANSWER` is the unchanged answer of `t3_project_read`. Such a read supplies the complete identity of its project for `--name`. Its project must be in the pages, and its ID, title, workspace root, archive state and canonical key must agree with the row there. A difference is an error: collect the listing again. A read without a remote URL changes nothing. Never edit a saved row.

A `--read` file is either a result with a `thread` object, or the host's answer that the thread does not exist: `{"_tag": "OrchestratorMcpFailure", "code": "thread_not_found", ...}`. The `thread` needs the same `threadId`, boolean `settled` and `archived`, a text `projectId` and a present `relationshipToParent` that is null or text. `settled` or `archived` false beside a time of that state is an error. `link` is optional. Anything else is an error.

The age of a read is the modification time of its file. Save the read immediately before the command. More than 300 seconds is stale for `discover`, more than 60 seconds for `handoff`.

## 3. Select Repo B

`resolve`, `discover`, `handoff`, `default-branch`, `launch` and `dispatch` take the same selection:

```text
--projects FILE (--project ID | --path PATH | --name TEXT)
[--environment ENV] [--environment-links FILE] [--linked-projects ENV=FILE]...
```

- `--project` matches the exact project ID. `--path` matches the real workspace path, or any path in the same Git repository. `--name` matches a title or a repository name and never selects by itself.
- Without `--environment` the projects of this machine are searched first. A project ID that is not here is then searched in the saved linked listings.
- With `--environment ENV` only the saved listing of that linked environment is searched, by exact ID or by the exact `workspaceRoot` text. No local path is opened.
- Archived and deleted projects do not count.
- The selected project and a path given by the user must be readable. Another project that cannot be inspected is only listed in `unchecked`.

| `outcome` | Meaning and fields |
|---|---|
| `local` | `repository` (Git common directory), `projectId`, `workspaceRoot`, `projects` (every project of that repository as `{projectId, title, workspaceRoot}`), `unchecked` |
| `same_repository` | Repo B is Repo A. Continue the normal flow |
| `remote_only` | `environmentId`, `projectId`, `workspaceRoot`. Its records cannot be read from here |
| `not_registered` | `unchecked`, and `linkedUnchecked` with linked environments that have no saved listing |
| `ambiguous` | `candidates` as `{projectId, title, workspaceRoot, environmentId}`. Ask the user, then run again with `--project` |
| `not_a_repository` | `projectId`, `workspaceRoot`. The folder is outside Git |
| `evidence_required` | Only with `--name`. `calls` has one `t3_project_read` for each project that can still match, and `missing` has `{projectId, reason: "full_identity"}` in the same order |

`unchecked` has `{projectId, workspaceRoot}` rows. With several projects in one repository, `projectId` is the requested one, then the one at the exact path, then the one at the main checkout. Otherwise `projectId` and `workspaceRoot` are null. `discover`, `default-branch` and `handoff` still work then. `launch` and `dispatch` return `ambiguous`.

A listing that shows only the canonical key of a project hides its remote URL. The key `host/owner/name` still proves the names `owner/name` and `name`. For a name with `:` or `%`, a name that starts with `/`, `.` or `~`, and a key of another form the command asks for the complete project first, also when another project matches already:

1. Make the `calls`, append each answer as `{"read": ANSWER}` to the array of the listing of the same environment, and run the same command again.
2. The host can answer once with a null `repositoryIdentity`. When `evidence_required` comes again for a project, read it once more.
3. When it comes a third time, ask the user to select the project by ID, path or title. Use `--project` or `--path`, which never ask for a read.

Each later command returns this outcome itself when it is not `local`. The only exception is `dispatch --environment ENV`, which needs `remote_only`.

For `remote_only` and `not_registered`, tell the user that the group records of Repo B cannot be read from this machine. Offer direct dispatch to the linked environment, or a thread that the user names (`handoff --named-thread`). A linked environment alone does not prove that it hosts Repo B.

## 4. `discover`

```text
discover SELECTION [--branch BRANCH [--stream STREAM]] [--read THREAD=FILE]...
```

The command reads the records of Repo A and Repo B. One unreadable record in either repository is an error, also when another slot was requested. Every Repo B group needs an explicit status `active` or `closed`, and two active groups of Repo B must not name the same lead.

Every active group whose lead has no Dispatcher, Worker or orphan role needs one fresh read. The first run therefore normally returns `evidence_required`.

| Filter | Selection |
|---|---|
| None | Every active group |
| `--branch` | Every stream of that branch |
| `--branch` and `--stream NAME` | Exactly that slot, case-insensitive |
| `--branch` and `--stream ""` | The unnamed default slot |
| `--stream` alone | Error |

`outcome` is `none`, `one`, `many` or `evidence_required`. The fields are:

- `candidates`: `{targetRef, stream, groupId, projectId, threadId, link}`, ordered by target, stream and group ID. Save one candidate object unchanged for `handoff --candidate`.
- `otherActive`: the same rows for live coordinators outside the filter.
- `inactive`: `{targetRef, stream, groupId, threadId, reason}`, where `reason` is `settled`, `archived` or `deleted`.
- `excluded`: the same fields, where `reason` is `dispatcher`, `retired_dispatcher`, `worker`, `historical_worker`, `orphan_worker` or `subagent`.
- `activeGroups`: the IDs of all active groups. Pass each one that the user saw to `launch --shown-group`.
- With `evidence_required`: `calls`, and `missing` as `{threadId, reason}` where `reason` is `read`, `stale` or `link`.

`one` goes straight to `handoff`, after the requirement boundary and the contracts are settled. For `many` and `none` the user chooses the route.

A link comes from the host read. The recorded `leadLink` counts only when it contains the lead's thread ID.

## 5. Requirement brief

`handoff` and `launch` take `--brief FILE`, a closed JSON object in English. Every field is required and no text or list may be empty. Write `"None"` when there is nothing to say.

```json
{"goal": "…", "lockedDecisions": ["…"], "nonGoals": ["…"], "context": "…",
 "contracts": ["…"], "acceptanceEvidence": ["…"], "assumptions": ["…"]}
```

The message is Markdown. Its first line is `T3_CROSS_REPO_HANDOFF_V1 <handoffId>`. Then follow the sections Source, Target, Goal, Locked decisions, Non-Goals, Context, Cross-repo contracts, Acceptance evidence, Remaining assumptions and Receiver rules, each as a `## ` heading. Source has `- Project:`, `- Group:`, `- Lead thread:` and `- Link:` lines. The link is the recorded `leadLink`, or the lead's thread ID when none is recorded.

| `- Form:` | Other lines of the Target section |
|---|---|
| `existing` | `- Group:`, `- Target ref:`, `- Stream:`, `- Lead thread:` |
| `new` | `- Project:`, `- Target ref:`, `- Stream:` |
| `named` | `- Thread:`, `- Environment:` |

The empty stream is written as `(default)` and this machine as `local`.

`handoffId` starts with `xh-` and is a digest of source group, request ID and the complete target block. A changed brief needs a new request ID.

`handoff`, `launch` and `dispatch` also take:

- `--group ID`: Repo A's active group.
- `--request-id TEXT`: a durable ID of the source requirement.
- `--user-trigger TEXT`: what the user asked for in this turn (section 9).

## 6. `handoff`

```text
handoff SELECTION --candidate FILE --read THREAD=FILE --brief FILE --group ID --request-id TEXT [--user-trigger TEXT]
handoff --named-thread THREAD [--environment ENV] --read THREAD=FILE --brief FILE --group ID --request-id TEXT [--user-trigger TEXT]
```

- `ready`: `hostCall` is one `t3_thread_send` with `threadId`, `mode: "queue"`, `clientRequestId` (starts with `xrepo-send-`) and `message`. `handoffId` and `target` are also present. Show `target.link` to the user and do not wait for Repo B.
- `target_changed`: `reason`, and `handoffId` of the requested target. The group closed, has another slot or lead, or the lead was settled, archived or deleted or got an excluded role. Run `discover` again.
- `evidence_required`: as in section 4. A missing link counts too.

A Dispatcher rotation does not change the target. The same requirement and target always give the same call.

The second form is only for a thread that the user named after `remote_only` or `not_registered`. It opens no Repo B path. The read needs the same checks and gives `target_changed` for a settled, archived, deleted or subagent thread. A linked `ENV` is part of the `t3_thread_read` and `t3_thread_send` arguments as `environmentId`. The result has `targetSource: "user_named"`.

## 7. `default-branch` and `launch`

`default-branch SELECTION` compares the local `origin/HEAD` with `git ls-remote --symref origin HEAD`. It changes no ref.

| `outcome` | Fields |
|---|---|
| `resolved` | `branch` |
| `local_head_missing` | `suggested`: the remote branch |
| `head_stale` | `local` and `remote` |
| `origin_unreachable` | `suggested`: the cached branch, or null |
| `remote_head_missing` | `suggested`: the cached branch, or null |
| `origin_missing` | — |

For every outcome except `resolved`, ask the user and pass the confirmed branch.

```text
launch SELECTION --branch BRANCH [--stream STREAM] [--shown-group ID]... --brief FILE --group ID --request-id TEXT [--user-trigger TEXT]
```

- `slot_occupied`: the slot has an active group. The fields are `groupId`, `targetRef`, `stream`, `threadId` and `link`. Route to that lead or choose a new stream name. This command never takes a slot over.
- `groups_changed`: an active group of Repo B was not passed as `--shown-group`. `activeGroups` and `unshown` list the IDs. Run `discover` again.
- `ready`: `handoffId`, and `hostCall` with one `t3_thread_launch`.

| Argument | Value |
|---|---|
| `projectId` | Repo B's project |
| `title` | `Coordinator <branch>`, or `Coordinator <branch> / <stream>` |
| `workspaceStrategy` | `{"type": "worktree", "baseRef": "origin/<branch>", "startFromOrigin": true}` |
| `modelSelection` | `{"instanceId", "model", "options"}` from the saved `HANDOFF` role of Repo B. `options` is absent without an option, and the field is absent when the role is unset |
| `clientRequestId` | Starts with `xrepo-launch-` |
| `message` | `/t3-branch-coordinator`, an empty line, then the brief in its `new` form |

Save the output of each `launch` to a private file before the host call. A retry repeats the saved `hostCall` and never runs `launch` again. The new coordinator is invisible to `t3-handoff` until it has bootstrapped.

## 8. Direct dispatch

```text
dispatch SELECTION --branch BRANCH --task TASK --card FILE [--model-selection FILE] --group ID --request-id TEXT [--user-trigger TEXT]
```

`--card` is a closed JSON object in English. Every field is required and none may be empty.

```json
{"title": "…", "goal": "…", "lockedDecisions": ["…"], "nonGoals": ["…"],
 "authorization": ["…"], "workspaceRules": ["…"], "completionEvidence": ["…"]}
```

`--model-selection` is `{"instanceId", "model"}` with an optional `options` object of texts and booleans. It is refused for a linked target.

`ready` returns `command`, `payload` and `diskChecked`. Save `command` and `payload` to files and submit them with `group submit --file --payload` after the user confirmed the card. The same input gives the same command. `launch_rejected` with `commandId` means that this exact command was already rejected, and submitting it again would start nothing. When the user wants another try, run `dispatch` with a new `--request-id`. `diskChecked` is false for a linked target, because Repo B's disk was not read. A local Repo B without an `origin` remote is an error.

```json
{"crossRepo": {"version": 1, "projectId": "…", "repository": "<Git common directory, or null when linked>",
               "workspaceRoot": "…", "environmentId": "local", "targetBranch": "main",
               "trigger": {"source": "user", "statement": "…"}},
 "launch": {"title": "…", "message": "…", "modelSelection": {"instanceId": "…", "model": "…", "options": {}}}}
```

Both objects are closed. `trigger` and `modelSelection` are the only optional fields. `launch.message` is the complete first message. Its first line is the marker `[t3-xrepo:<groupId>:<commandId>]`. It names the project, target branch and base `origin/<targetBranch>`, repeats the card, and has the report rule. `group submit` refuses `_routing` and an unfilled `<PLACEHOLDER>` in it.

### Dispatcher steps

A task with a `crossRepo` target is a declared task. It is live when it has a bound Worker, the status `running` or `awaiting_remote_recheck`, and no `cleanupIntent`.

1. `group claim`, then `group complete --status dispatched`. This stores `sendIntentAt` and `sendIntentBy` once on the command. Nothing may be sent before it. For a target on this machine it first takes a slot of the [machine-wide cap](wip-cap.md), counted for Repo B. `queued_for_wip_slot` records no intent: repeat the command after the wake. A linked target is not counted.
2. `worker-launch --group ID --command ID --dispatcher THREAD --epoch N`. `ready` has one `t3_thread_launch` with `projectId`, `title`, `message`, `workspaceStrategy`, `clientRequestId` (starts with `xrepo-worker-`), `notifyOnCompletion: true`, an optional `modelSelection` and, only for a linked target, `environmentId`. `already_bound` has `workerThreadId` and no call.
3. Read the new thread from the start, save the pages as in section 2 and bind it: `group remote-state … --environment ENV --remote-thread THREAD --worktree PATH --worker-read FILE`. The oldest user message must have the marker as a line of its own and come from `sendIntentBy`. Thread, project and worktree must match the frozen target.
4. `group complete`. It needs the binding. The run still works then, so its slot stays taken. When it ends, also with a decision, repeat `group complete --worker-read FILE` with the new pages. This changes nothing on the completed command and frees the slot.

`worker-send --group ID --command ID --dispatcher THREAD --epoch N` does the same for a claimed `task.resolve` or `task.steer` with a send intent. `ready` has one `t3_thread_send` to the bound Worker with `threadId`, `mode: "queue"`, `clientRequestId` (starts with `xrepo-worker-send-`), `message` and, only for a linked target, `environmentId`. The first line of the message is the marker of this command, and the frozen `choice` or `summary` follows. After the send, wait for the run. `group complete --worker-read FILE` then needs exactly one completed run with that marker from `sendIntentBy`.

On this machine a task has one slot. While an earlier run holds it, `group complete --status dispatched` of a `task.resolve` answers `wip_observation_required`. Read the named thread, run `observeCommand` and repeat the command. A `task.steer` joins a run that still works with `--worker-read` and the pages that show it as `running`. `remote-state` never frees the slot. A `task.resolve` cannot be completed before it was dispatched (`wip_dispatch_missing`).

Use this declared form for every task in another repository of this machine. An undeclared `remote-legacy` launch is neither refused nor counted.

Both commands return `reconcile_required` with `sendIntentBy` and without a call when another thread recorded the intent, or when the intent is more than 300 seconds old. They fail without a claim in the current epoch or without the intent.

| Rule for a declared task | Effect |
|---|---|
| Status through `remote-state` or `task-state` | Only `running` and `awaiting_remote_recheck`, first from `queued` and later between these two. Thread, environment, worktree and launch request ID never change |
| `task.resolve`, `task.steer`, a new `decision.required` | Only while the task is live. One decision has at most one open `task.resolve` |
| `plan.approve`, `stage.advance`, `pr.merge` | Refused. The task has no flow record, and Repo B's own process merges its PR |
| A second `task.launch` | Only for a rejected task without a recorded Worker, and with a new `--request-id` |
| `group complete --status rejected` after the send intent | `--error` must begin with `host_refused:` (the first and only call was definitely refused, only by `sendIntentBy`), `run_ended:` (a choice or steer whose marked run is failed, cancelled or interrupted in `--worker-read`) or `user_confirmed_absent:` |
| `group freeze-cleanup` | Needs the recorded Worker, worktree and environment, and no open `task.resolve` or `task.steer` of the task |
| `group settle-cleanup` | Also clears the recheck flag. The leftovers of the task are closed as for every task ([communication](communication.md#settlement-closes-the-leftovers-of-a-task)) |

### Reports and decisions

The Worker reports only in the final reply of each turn. The reply has the marker, a line `Kind: progress`, `Kind: decision` or `Kind: result`, and the full content. A question ends the turn and has at least two options and a recommendation.

1. The first turn wakes the Dispatcher through `notifyOnCompletion`. Later, attach `t3_thread_wait` to the bound Worker. Use `--awaiting-recheck` when the host cannot do this for a linked thread.
2. Read the reply only from the bound thread. Relay progress and results with `group notify` as `milestone`, and a question as `decision.required` with `taskId`. Its `decisionId` is `xd-<Worker run number>-<launch command ID>`, and the `notificationId` adds the epoch. A `decisionId` that the group already has was relayed before, and `group notify` refuses to relay it again.
3. The user decides in Repo A's Main Window. The coordinator submits `task.resolve`, also for a plan approval. Deliver it with `worker-send`. Never use `t3-flow.py prepare` for this task.

Only an explicit `task.settle` ends the task, with the existing `remote-legacy` cleanup. Send the cleanup message to the bound Worker with the frozen `environmentId` when it is linked.

## 9. Autonomous mode

`handoff`, `launch`, `dispatch` and `group submit` check four session files of Repo A in this order: the grouped session, the standalone sessions of the lead and of the `groupScopeId`, and the default session.

| Sessions | Result |
|---|---|
| None enabled | Normal interactive flow |
| Enabled, with `--user-trigger` | Allowed. `dispatch` keeps the statement in `crossRepo.trigger` |
| Enabled, without it | `confirmation_required` with `pendingItem` and `queuePending`, and no call |
| Damaged, contradictory or of another scope | Error |

`queuePending` holds the arguments of `scripts/t3-autonomous-state.sh`, starting with `queue-pending --session ID`. For the grouped session it also has `--lead` with the live lead. Add `--file` with the saved `pendingItem`. Pass `--user-trigger` only when the user asked for the cross-repo work in the current turn. A patrol never passes it. The statement is a declaration and no proof.

`group submit` accepts an autonomous `task.launch` only with `transportMode: "local-v2"`.

## 10. Recovery

| Failure | Recovery |
|---|---|
| Lost reply to a coordinator launch | In the same turn, repeat the saved `hostCall` unchanged. Later, continue as for a lost file |
| Lost file of a coordinator launch | Look in Repo B's project for a thread whose first message has the `handoffId`. Without a match, report it and ask the user |
| Lost reply to a handoff | Run `handoff` again with a new read. The receiver ignores a `handoffId` that it knows. After `target_changed`, look for the returned `handoffId` in all incoming messages of the earlier target before a new route |
| Crash before the send intent | Nothing was sent. Continue with the next step |
| Unclear reply to a Worker launch on this machine, same Dispatcher and same turn | Look it up with `t3_thread_list(clientRequestId)`. Bind the thread that it finds. Otherwise repeat the identical call |
| Unclear reply to a choice or steer on this machine, same Dispatcher and same turn | Read the Worker thread. Without the marker repeat the identical call |
| A linked environment gives an unclear reply, or a later turn or another Dispatcher finds a command with a send intent and no recorded result | Make no call, also when the command still returns one. Look for the marker in the first messages of Repo B's threads, or in the bound Worker thread. Without a match, set `reconcile_required` and tell the user |
| Still no clear result, or more than one thread with the marker | Set `reconcile_required`, tell the user and keep the task open. Never launch a replacement |
| Crash after the binding | Run `group complete` |
| Crash after the slot was taken and before the send intent | Repeat `group complete --status dispatched`, also from a new Dispatcher. It uses the same slot |
| Rotation while a send intent has no match | The rotation goes on. The new Dispatcher sets this command to `reconcile_required` and never replays it. Its slot stays counted until `wip observe` proves the end of the run |

An incomplete read or a missing thread proves nothing.

A live check on 2026-12-26 showed why the turn matters. T3 returned the first thread and the first run for a repeated `clientRequestId` in the same turn. Its code ties the ID to the provider session of the caller, which gets a new random scope when it restarts. After that, `t3_thread_list(clientRequestId)` finds nothing and a repeat is a new request. Linked environments are not checked, so nobody repeats a Worker call there.

## 11. Receiving a handoff

The receiver reads the Target section first and ignores a `handoffId` that it has already accepted.

- `existing`: compare group, target ref, stream and lead with `group board --lead` for its own thread. On a difference decline, do no work and tell the source lead.
- `new`: bootstrap exactly the named target ref and stream, always with an explicit `--stream`, before any other work. Then check that its own group has this slot. If bootstrap is refused, stop before any dispatch and report its own link and the refusal to the source lead. Never take the slot over.
- `named`: run `group board --lead` for its own thread. Continue there only when it leads an active group. Otherwise tell the user and do no work.

Then inspect the codebase, keep the locked decisions without asking them again, and run the normal confirmation card and dispatch.
