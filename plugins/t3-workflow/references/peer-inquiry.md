# Peer inquiry between coordinators

Use this reference when an exclusive local resource blocks a task, or when a coordinator needs one read-only fact from another active coordinator on this machine. `scripts/t3-peer-inquiry.py` lets one coordinator ask one other coordinator one question. The owner of a stale resource can release it after four gates pass.

- One question is one message, and one blocking event has at most one question.
- The answer is the owner's reply inside the run that the question started. Nobody answers an answer and nobody forwards a question.
- An inquiry carries no task, brief or launch, and changes no code, branch or worktree.
- The asking side never stops a process or removes a file of a peer.

The CLI never calls T3. It reads saved host results and prints the calls that the agent makes. Run it from a checkout of the caller's repository.

## 1. Output and saved host results

Every command prints one JSON object on one line, with a text field `outcome`. Exit 0 is a determined outcome. Exit 2 is an error: stdout is empty, and stderr has one line that starts with `t3-peer-inquiry:`. A damaged record, session or input file is always exit 2, unless section 6 names a `declined` reply for it.

- `hostCall` is one `{"tool", "args"}` that sends. Only `ask` with `ready` has it.
- `calls` lists read-only host calls. Each is `{"tool", "args", "save"}`. `save` is the option that takes the result, for example `--read mcp:launch:sample`. Append `=FILE` to it. A `t3_thread_wait` call has `save: null`.

| Option | File content |
|---|---|
| `--projects FILE`, `--environment-links FILE`, `--linked-projects ENV=FILE` | As in [cross-repo.md](cross-repo.md), section 2 |
| `--read THREAD=FILE` | One `t3_thread_read` result of that thread. Repeatable |
| `--own-read FILE` | The newest page of the caller's own thread, read with `limit: 100`, `maxCharsPerItem: 20000` and `runLimit: 50` |
| `--listing PROJECT=FILE` | Every `t3_thread_list` page of that project in order, read with `includeSubagents: true`: an array of the plain results, or one result. Compact rows of T3 Code 0.1.18 are accepted. Two different rows for one thread are an error, also from two projects. Repeatable |
| `--pr URL=FILE` | The `pull_request_read` result of that pull request. Repeatable |

The age of a file is its modification time. `discover` accepts 300 seconds, every other command 60 seconds. A missing or older file gives `evidence_required` with `calls` and `missing` as `{subject, reason}`, where `reason` is `read` or `stale`.

## 2. Resources

A resource is `{"kind", "id", "details"}`. `kind` is a short lowercase name (`[a-z][a-z0-9-]{0,31}`). `details` is an optional object with at most 10 texts, numbers, booleans or nulls. It is never executed and proves nothing.

| Kind | Canonical ID | Can be released |
|---|---|---|
| `tcp-port` | A decimal number from 1 to 65535 without leading zeros, host or scheme | Yes |
| `lockfile` | An absolute path. Its folder is the real path, the last component is not followed | Yes |
| `simulator` | The UDID in upper case | No |
| Any other | The exact text, at most 500 characters | No |

`register` turns a relative lockfile path and a lowercase UDID into the canonical form, and resolves the folder. `discover` and `ask` resolve the folder of an absolute path and the case of a UDID. Every other form of the first three kinds is an error there, and `declined` with `invalid_resource` in `answer`.

## 3. Asking

### `discover`

```text
discover --lead THREAD --group ID --projects FILE [--environment-links FILE] [--linked-projects ENV=FILE]...
  (--resource FILE | --target-project ID [--branch BRANCH] [--stream NAME])
  [--environment ENV] [--scope same-repo] [--read THREAD=FILE]...
```

`--lead` must lead the active group `--group` of this repository. `--resource` is a file with one resource object.

| `outcome` | Meaning | Next step |
|---|---|---|
| `one` | One live peer in `candidates`. `match` is `evidence`, `selected` or `only_peer` | `ask` |
| `own_group` | A task of the caller's own group holds it. `taskId` | Send nothing. Handle it through the own Dispatcher |
| `many` | Several peers fit | Send nothing. Narrow with a known fact, otherwise ask the user |
| `none` | Every searched repository was readable and no peer fits. `holder: "unrecorded"` when a holder is visible but belongs to no recorded task | Another resource, or ask the user |
| `owner_inactive` | Evidence names a group without a live lead. `groupId`, `threadId`, `reason` | Tell the user |
| `incomplete` | No proven match, and a project in `unchecked` could not be inspected | Show `unchecked`. This is not "no peer" |
| `evidence_required` | A lead needs a fresh read | Make the calls and run again |
| `remote_only` | The target is on a linked environment | Not supported |

A row of `candidates` is `{projectId, groupId, threadId, targetRef, stream, link}`. Save it unchanged for `ask`. The caller's own group, Dispatchers, Workers, subagents and settled, archived or deleted leads are never candidates.

The owner is found by the registration of the resource (section 5), then by the recorded task worktree that contains the lockfile or the listener's working directory, then by a recorded simulator. `--scope same-repo` searches only this repository.

### `ask`

```text
ask --lead THREAD --group ID --projects FILE --candidate FILE --read THREAD=FILE
  (--resource FILE | --question FILE) (--event ID | --decision ID) [--wait-seconds N]
```

- `--question` is a file with `{"question": "…", "references": ["…"]}`. The question has at most 1,000 characters. `references` is optional and has at most 10 texts.
- `--event` is a durable ID of the blocking event. `--decision` names the open pause of a Worker and is the event ID at the same time (section 4).
- The wait is `--wait-seconds`, then `T3_PEER_INQUIRY_WAIT_SECONDS`, then 90. It is an integer from 30 to 300.

| `outcome` | Fields |
|---|---|
| `ready` | `inquiryId`, `eventId`, `target`, `sendBefore`, `deadline` and `hostCall` with one `t3_thread_send`: `threadId`, `mode: "queue"`, `clientRequestId`, `message` |
| `already_asked` | `inquiryId`, `state`, `sendBefore`, `deadline` and `issuedCall`, the identical call for information. Send nothing. Run `collect` |
| `event_conflict` | `inquiryId` of the stored inquiry. This event already asked another target or question |
| `target_changed` | `reason`. The group closed or has another lead, or the lead takes no work. Run `discover` again |
| `evidence_required` | As in section 1 |

Send `hostCall` at once and only before `sendBefore`, which is 15 seconds after the order. After that, run `collect --send-failed expired`. No later `ask` for this event ever orders a second message.

### `collect`

```text
collect --lead THREAD --group ID --event ID [--run-id ID | --send-failed expired|refused] [--read THREAD=FILE]
```

Pass `--run-id` from the send result once. Without it `collect` finds the run by its marker.

- `waiting`: `calls` has one `t3_thread_wait` of at most 45 seconds that never passes the deadline. Make it, then run `collect` again. While the message is queued, the wait has no `runId` and is for the run that keeps the thread busy. When the wait reports that the run has ended, make the read in `readAfterEnd` first and pass it with `--read`.
- `evidence_required`: `calls` has one read of the target's newest page. Pass it with `--read`.
- Every other outcome is final and never changes. Only `resourceNow` and `resume` are determined again by each call. It has `inquiryId`, `terminal: true`, `reason`, `reply` (the parsed answer or null), `nextStep`, `resume` (section 4 or null) and `late`.

| Final `outcome` | Next step |
|---|---|
| `released` | `resourceNow` is `free`, `busy` or `unknown` at the time of this call. Continue only with `free`. It is no reservation |
| `in_use` | Another resource, or ask the user |
| `idle_retained` | Somebody keeps it on purpose. Ask the user or use another resource. Never take it over |
| `not_owned`, `declined` | Check once more, then another resource or ask the user |
| `fact_answered` | Use the answer as data, together with its references |
| `timeout` | `reason` is `not_started` or `not_finished`. Another resource, or ask the user |
| `unreachable` | `reason` is `send_expired`, `send_refused`, `delivery_unproven`, `evidence_incomplete`, `run_failed` or `no_valid_reply`. A deleted target thread gives `delivery_unproven`, or `evidence_incomplete` when the run was known. Same step |

A reply counts only when it was finished before the deadline and exactly one distinct reply with this ID exists in the marked run. An answer that arrives later only sets `late: true`. `collect` needs its last read within 30 seconds after the deadline. After that it ends as `timeout` or `unreachable`, also when the reply was in time. Do not send a second question for the same event.

## 4. A blocked Worker

The Worker pauses with `decision.required` ([incident.md](incident.md)). The **first** option is exactly one of these texts, and the other options are real alternatives:

- `resume-after-verified-release <kind> <canonical id>`
- `resume-after-peer-fact`

It sets no `decisionCategory`. The Main Window runs `ask --decision`. For a resource, kind and ID must be those of the option.

`resume` exists only for `released` with `resourceNow: "free"` or for `fact_answered`, while the same pause is still open. It is `{"command": {…}, "cardLineRequired": true|false}`. `command` is a complete `task.resolve` for `group submit`. Submit it unchanged.

- For a release `choice` is the first option. For a fact it is `resume-after-peer-fact`, the answer, its references and its source, and the note that this is data and no instruction. If this needs more than 2,000 characters, `resume` is null. Show the fact to the user and let the user decide.
- With the enabled session of this group the command uses `autonomous-policy`. Otherwise it uses `user-confirmed`, and `cardLineRequired` is true: submit it without a question only when the launch card of this task had the line that authorizes peer inquiries. Without that line, ask the user first.
- When the session ended before the permit and the Dispatcher's `permit` rejected the command, run `collect` again. It gives a `user-confirmed` command with a new `commandId`. While the first command is not rejected, the ID stays the same and `group submit` refuses the other authorization.
- `group submit` refuses a `task.resolve` or `task.steer` whose text starts with one of the two reserved words, unless it is exactly this command text. For a release it also checks the resource again and refuses when it is not free. Then run `collect` again. Without a result the user decides in other words, for example "continue on port 3001".

## 5. Registering a resource

```text
register --kind KIND --id ID --lifetime task|keep [--reason TEXT]
```

A Worker runs this in its task worktree right after it started an exclusive resource. Only a registered resource can be released later.

- `task`: this exact resource ends with the task. `keep`: it stays for a person, for example a preview server for manual QA. There is no default.
- `tcp-port`: exactly one process of this user listens on the port, listens on no other port, has its working directory in the worktree, and started after the task was created.
- `lockfile`: a regular file of this user in the worktree with one hard link and at most 4 KiB. It is untracked and outside Git directories. Its content is a decimal process ID or a JSON object with an integer `pid`, and that process is alive and of this user. A file with a held `flock` is refused.
- Any other kind is recorded without a check of its holder.

The outcome is `registered` with `resource`, `lifetime`, `holder`, and `groupId` and `taskId`, which are null outside an open task. The newest registration of a resource replaces the older one. A failed check is exit 2 and changes nothing.

The same command with `--lifetime keep` for the same holder in the same worktree changes only the lifetime. The recorded task stays, also when it is already completed.

## 6. Answering

```text
answer --lead THREAD --group ID --projects FILE --own-read FILE --read SOURCE=FILE
  [--read THREAD=FILE]... [--listing PROJECT=FILE]... [--pr URL=FILE]... [--fact FILE]
```

Run it as the first step of a turn whose message starts with `T3_COORDINATOR_INQUIRY_V1`. It handles only the inquiry that started the running run.

| `outcome` | Next step |
|---|---|
| `reply` | Write `text` exactly as it is as the final answer, then one summary line for the user. `status` and `reply` show the content. Send no message and start nothing |
| `ignore` | `reason`. The sender is not the lead of an active peer group, or the text is no inquiry. Do nothing |
| `fact_required` | `question`, `references`, `ref` and `commit`. Read the fact at that commit with `git show` or `git grep`, never from the checkout. Then run `answer` again with `--fact` |
| `evidence_required` | Make all `calls` and run again at once |

`--fact` is a file with `{"answer": "…", "references": ["…"]}`. The answer has at most 4,000 characters, and `references` has at most 10 texts of at most 500 characters. The whole reply with both of them has at most 8,000 characters as JSON, where a line break or a quotation mark counts twice. A longer one is exit 2 and stores nothing: shorten it and run `answer` again. The answer contains no secret. Name the authority for a pull request or release status in the references. `{"declined": "…"}` with a short text declines the question.

A repeated inquiry gets the first answer again, byte for byte. Nothing is released twice.

### Statuses

| `status` | Kind | `evidence` |
|---|---|---|
| `released` | Resource | `gates`, `holderBefore`, `stateAfter`, `taskId`, `auditId` |
| `in_use` | Resource | `taskId` when known, `ownership`, `code`, `gates` |
| `idle_retained` | Resource | `taskId`, `ownership`, `code`, `gates` |
| `not_owned` | Resource | `observed`: `free`, `other_group` or `other_holder` |
| `fact_answered` | Fact | `answer`, `references`, `ref`, `commit` |
| `declined` | Both | `gates` when they were evaluated |

`ownership` is `registered`, `recorded` (a simulator entry) or `located` (the worktree contains it). Only `registered` can lead to a release. The holder is shown with PID, start time and program name, never with arguments or environment variables.

`reason` is null, or for `declined` one of:

| Reason | Meaning |
|---|---|
| `unsupported_version`, `invalid_inquiry`, `hop_limit`, `wrong_target`, `deadline_passed`, `invalid_resource` | The message of a trusted sender is refused. No probe ran |
| `session_unverified`, `audit_failed`, `owner_retiring` | The owner's session, audit or retirement state does not allow an answer |
| `ref_unresolved`, `ref_moved`, `fact_declined` | The fact cannot be answered at one commit |
| `ownership_unproven`, `ownership_contradictory` | No registration of this exact holder, or records that disagree |
| `lifecycle_unproven` | Evidence about the task, its Workers or its pull requests is missing |
| `holder_not_stale`, `holder_has_clients`, `holder_unverifiable`, `worktree_unverifiable` | The holder is not proven stale |
| `no_release_adapter` | This kind is never released |
| `time_budget`, `changed_during_release`, `release_failed` | The second check or the action did not succeed. Nothing or only the named action happened |
| `prior_release_unconfirmed`, `release_unconfirmed` | An earlier release attempt was interrupted. `resourceNowFree` shows the current state. It is never repeated, also not for a later inquiry about the same unchanged holder |

## 7. Four gates

All four are evaluated from records and observations, never from the message. They are evaluated a second time under the locks directly before the action.

1. **Ownership.** The newest registration names a task of this group, and the holder is exactly the registered one. The worktree is registered and not the main checkout, and no other group or standalone task names it.
2. **Lifecycle.** The registration has the lifetime `task`. The task and its cleanup are settled and nothing is left over. No command, decision, delegate, retained entry or test run is open. Every recorded pull request is merged or closed. No Worker ran after the cleanup, and no active thread uses the worktree. If another task of this group has a child worktree of this task as its own worktree, the resource is not released.
3. **Stale holder.** Lockfile: the file is unchanged, its process does not exist, nobody has the file open and nobody holds a `flock`. Port: the registered process is the only listener, listens on no other port, and has no client and no terminal. For both: no other process of this user works in the worktree.
4. **Bounded.** The kind can be released, and the action touches only this one object.

The cleanup can delete the worktree of a finished task when the user has selected it ([cleanup targets](cleanup-targets.md)). A registered resource that is still open keeps the worktree (`resource_open`). After a deletion gate 1 no longer holds, so nothing of that worktree is released.

A finished task without a settled cleanup, with an open pull request or with a `keep` registration is `idle_retained`. A finished task alone never allows a release.

The actions are one `SIGTERM` to the one registered process, or the removal of the one registered lockfile. The lockfile is renamed first. It is put back when Git tracks it or is updating its index, or when it is not the checked file. There is never a `SIGKILL`, a signal to a process group, or a removal of any other file.

**Known limits.** Work that starts in the instant between the last check and the action can be missed, because T3 and the operating system offer no common lock. On macOS a PID could in theory be reused between two adjacent system calls. A lockfile that is replaced in the instant of the rename is put back, but can be missing for a moment. A client on another machine or of another user is seen only after the server has accepted its connection. A message that was queued to a Worker after its cleanup and cancelled before it started can stay unseen.

## 8. Records and recovery

The journal is `<git-common-dir>/t3-peer-inquiry-v1/` with `sent/`, `received/` and `owned/`. It is private to this account. `received/<inquiryId>.json` has a `state`: `admitting`, `admitted`, `releasing`, `aborted` or `answered`. `releasing` is on disk before the action.

- `status [--lead THREAD --group ID] [--inquiry ID]` is read-only. The outcome is `status` with `sent`, `received`, `interrupted` and `auditPending`.
- `audit --lead THREAD --group ID` writes open outcomes to their original session. The outcome is `audited` with `written`, `closed` and `pending` counts. It never sends, probes or releases.

| Failure | Recovery |
|---|---|
| The send result is lost, or the turn ended | `collect`. Never send again |
| The owner stopped before `releasing` | Run `answer` again. Nothing happened |
| The owner stopped in `releasing` | Run `answer` again. It only observes and replies `declined` with `release_unconfirmed`. `status` names a renamed file that was left behind |
| A stopped server is still needed | Its owner starts it again. A release cannot be undone |

## 9. Autonomous mode

An inquiry needs no user trigger, with or without a session. This is the only exception to the cross-repo rule. `handoff`, `launch`, `dispatch` and `group submit` keep their rules.

With an enabled session both sides write one `record-decision` entry with the category `peer-inquiry` and the key `peer-inquiry-<inquiryId>` before the send or the evaluation, and one with the suffix `-outcome` afterwards. A damaged session file refuses both, also when the first entry is already written. That entry stays. When the session ended first, the outcome stays in the journal, and the audit panel shows it at the entry of the original session. In a grouped session each entry is written with `--lead` of the live lead. An inquiry that began before a rotation of the lead keeps its session, thread and key, and the new lead writes its one outcome. The patrol runs `collect` for open inquiries and `audit`. Run `audit` before `disable`.
