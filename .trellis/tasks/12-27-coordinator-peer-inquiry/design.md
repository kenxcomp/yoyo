# Design: Bounded Peer Inquiry and Safe Stale-Resource Release

Paths are relative to `plugins/t3-workflow/` unless they start with `docs/`, `README` or `.trellis/`. The Locked Decisions, Non-Goals and Remaining Assumptions stay verbatim in `prd.md` of this task. That file is the authority for scope.

## 1. Approach

A new CLI, `scripts/t3-peer-inquiry.py`, lets one coordinator ask one other coordinator one question.

- The question is one `t3_thread_send`. It is ordered once for each blocking event.
- The answer is a marked reply inside the run that the question started. Nobody sends an answer back, so a loop cannot form.
- A task registers an exclusive resource when it starts it. This record ties the exact holder to the task, and only it can prove ownership for a release. A path or working directory is a hint.
- The owner's CLI evaluates four gates in code. It may remove one stale lockfile or stop one orphaned listener.
- Python never calls T3. The agent saves host results to private files and makes the one returned host call, as in `t3-cross-repo.py`.

`t3-cross-repo.py` stays separate because it promises to write no file and take no lock (`references/cross-repo.md:3`).

## 2. Components

| File | Responsibility | Reuses |
|---|---|---|
| `scripts/t3-peer-inquiry.py` | Arguments, JSON output, exit codes | Output rules of `t3-cross-repo.py` |
| `inquiry/__init__.py` | Package marker | – |
| `inquiry/peers.py` | Find peers, narrow them to a probable owner | `crossrepo.discovery` (`load`, `active_groups`, `judge`, `in_slot`), `crossrepo.host` (`projects`, `Reads`), `sidebar.records.Index` |
| `inquiry/wire.py` | Closed shapes, IDs, rendering, parsing | `communication.contracts` (`decode`, `encode`, `digest`), `retirement.messages` |
| `inquiry/journal.py` | Private records of sent and received inquiries and of registered resources | `group_store` (`atomic_write_json`, `read_private_json`, `wait_flock`) |
| `inquiry/probe.py` | Observe one resource and its holder | `retirement.gitfacts` |
| `inquiry/gates.py` | Pure decision from facts to one status | `sidebar.archive.cleanup_failures`, `retirement.listings` |
| `inquiry/release.py` | Two bounded release actions | – |
| `inquiry/commands.py` | Order of steps, locks, session audit. Split `asking` and `answering` before 500 lines | `crossrepo.guard.enabled_session`, `autonomous_audit.sessions` |

Existing production files with small changes:

- `scripts/install-skills.sh` registers the CLI, the package and the reference.
- `crossrepo/host.py` exposes the body of `Selection._inspect` as a function over project rows. Its behavior stays the same.
- `autonomous_audit/panel.py` and its page show the outcome of an inquiry (section 11).
- `communication/group_commands.py` gets one check in `submit` for the reserved continuation texts (section 6). It calls `inquiry.journal`.

`probe.py` holds one table from resource kind to an observer and an optional release function. The kinds are `lockfile`, `tcp-port` and `simulator`. There is no base class or plugin registry.

### Commands

Every command prints one JSON object with a text field `outcome`. Exit 0 is a determined outcome. Exit 2 is an error with one line on stderr that starts with `t3-peer-inquiry:`.

| Command | Side | Effect |
|---|---|---|
| `discover` | Asking | Read-only |
| `ask` | Asking | Reserves the event, orders one `t3_thread_send` once |
| `collect` | Asking | Returns the next wait or read, or one terminal outcome |
| `register` | Task | Records the resource that this task just started |
| `answer` | Owner | Validates, evaluates, may release, returns the exact reply |
| `audit` | Both | Writes open audit entries to their original session. Never probes, sends or releases |
| `status` | Both | Read-only list of open inquiries, interrupted releases and open audit entries |

### State

| Fact | Owner |
|---|---|
| Who leads a group | Group record plus a fresh host read |
| Task lifecycle | Group and flow records, never written here |
| Simulators, PR, dispositions, active test run | The task's `t3-workflow-state.json`, read only |
| What was asked, whether the send was ordered, and when the wait ends | `sent/<digest of source group and eventId>.json` of the asking repository |
| What was answered or released | `received/<inquiryId>.json` of the owner's repository |
| Which task started a resource, and its exact holder | `owned/<digest of kind and id>.json` of the task's repository. The newest record wins |
| Whether a holder is alive | The operating system at the time of the check |

The journal is `<git-common-dir>/t3-peer-inquiry-v1/{sent,received,owned}/` with modes `0700` and `0600`, plus `sent.lock` and `received.lock`. The second lock covers `received` and `owned`. No existing reader scans this directory. After each replacement the journal also syncs the directory. On first creation it syncs the parent directories as well. An unknown version or damaged record is an error and is never overwritten.

## 3. Invariants

- **I-1** `hop` and `maxHops` are exactly the integer 1. Booleans and text are refused.
- **I-2** Only `ask` orders a send. `answer` returns text and read calls. `collect` returns only wait and read calls.
- **I-3** One `inquiryId` has at most one stored answer and at most one release attempt.
- **I-4** An unfinished release entry blocks every other inquiry about the same resource and holder.
- **I-5** No gate passes on a claim in the message, on a path or working directory alone, or on missing, damaged or contradictory evidence. Gate 1 needs a registration that names the task and the exact holder.
- **I-6** A release happens only in the owner's `answer`, after a durable `releasing` entry. After that entry is on disk and the locks of section 9 are held, **all** gates are evaluated again from records and probes read under these locks. Deadline and holder are checked last, directly before the action.
- **I-7** No command starts a task, writes a group, flow or workflow record, or removes a branch, a worktree, a tracked file, or any file that is not the registered lockfile. The tracked state is read after the rename and before the deletion.
- **I-8** The `received` lock is always outermost. Existing lock ranks do not change. No host call, wait or autonomous script runs while a lock is held, and nothing is written or synced to the journal under the group lock.
- **I-9** No path from a message is opened to identify the sender. The source is resolved through the receiver's own project listing.
- **I-10** `guard.confirmation`, `before_submit` and all work routes stay unchanged, except that `group submit` refuses a reserved continuation text without a stored result. An inquiry can carry no task card, brief or launch.
- **I-11** One source group and `eventId` have at most one inquiry and one ordered send. The first target and question are frozen.
- **I-12** `answer` handles only the inquiry that started the owner's one running run, and only after a fresh host read proves that the source lead is eligible.
- **I-13** A terminal outcome never changes. After the deadline no reply can become an accepted answer or resume a Worker. Reply evidence comes from one gapless page and ends at a time that is stored with the inquiry.
- **I-14** With an enabled session, a send or release happens only after an audit entry of that session exists. Its outcome stays visible under that session, also when the session closes first.
- **I-15** A result continues a Worker only through `task.resolve` of the exact open pause that `ask` bound, and the text contains everything the Worker needs.
- **I-16** Every key and comparison of a resource uses its canonical kind and ID from one function.

## 4. Discovery

`discover --lead THREAD --group ID --projects FILE [--environment-links FILE] [--linked-projects ENV=FILE]... [--environment ENV] [--resource FILE | --target-project ID [--branch REF] [--stream NAME]] [--scope same-repo] [--read THREAD=FILE]...`

1. Load the caller's repository. The caller must lead the named active group.
2. A target with `--environment`, or a project ID found only in a `--linked-projects` listing, is `remote_only`. The listings are parsed as in `crossrepo.host.Selection`, and no remote path is opened. An unknown project ID is an error.
3. Inspect the local projects and collapse them by Git common directory. Always include the caller's repository.
4. Load each repository with `discovery.load(..., explicit_status=True)`. One damaged record is exit 2.
5. Match local evidence against **all** groups, the caller's included, before any host read is asked for.
6. Build one `Index` over all repositories. Judge the matching lead, or every other active group without a match, with `judge`. The caller's group is never a peer.

| Kind | Evidence for the probable owner, best first |
|---|---|
| Any kind | The registration of this resource (`owned/`) |
| `lockfile` | The recorded task worktree that contains its real path |
| `tcp-port` | The listener's working directory, matched to a recorded task worktree |
| `simulator` | `ownership.simulators[]` of recorded task worktrees with a local `hostId` |
| Facts | None. The caller names a project, branch or stream |

| Outcome | Meaning | Next step |
|---|---|---|
| `one` | One live peer. `match` is `evidence`, `selected` or `only_peer` | Run `ask` |
| `own_group` | A task of the caller's own group holds it. Names the task | Send nothing. Handle it through the own Dispatcher |
| `many` | Several peers fit | Send nothing. Narrow with a known fact, otherwise ask the user |
| `none` | Every searched repository was readable and no peer fits. `holder: "unrecorded"` when a holder is visible but belongs to no recorded task | Use another resource or ask the user |
| `owner_inactive` | Evidence names a group without a live lead | Tell the user which group it is |
| `incomplete` | No proven match, and a project could not be inspected | Show `unchecked`. Never report "no peer" |
| `evidence_required` | A lead needs a read of at most 300 seconds | Make the listed reads and run again |
| `remote_only` | The target is on a linked environment | Out of scope for this version |

`only_peer` is allowed only when no local evidence could be obtained, never when the evidence names another holder. An uninspectable folder blocks `none` and `only_peer`, but not a match by evidence. A registered folder that is no Git repository is irrelevant in a broad search. As the selected target it counts as `unchecked`. `--scope same-repo` or a project selection keeps unrelated damage from blocking a targeted question.

With an enabled autonomous session, "ask the user" means another resource or an entry through the existing `queue-pending`.

## 5. Messages

Each message has a marker line, short readable English rules, and one line of JSON. The rules tell an older installation to change nothing, start no task, forward nothing and answer that it does not support inquiries.

```json
{"version":1,"inquiryId":"pi-…","eventId":"…","kind":"resource-occupancy","hop":1,"maxHops":1,
 "source":{"projectId":"…","groupId":"…","leadThreadId":"…"},
 "target":{"projectId":"…","groupId":"…","leadThreadId":"…"},
 "resource":{"kind":"tcp-port","id":"3000","details":{}},
 "createdAt":"…","deadline":"…"}
```

- The marker lines are `T3_COORDINATOR_INQUIRY_V1 <inquiryId>` and `T3_COORDINATOR_INQUIRY_REPLY_V1 <inquiryId>`.
- `resource.kind` is any short lowercase name. `details` holds only bounded scalar values and is never executed.
- **Canonical ID.** One function in `wire.py` turns kind and ID into the canonical pair. `ask`, `register`, `discover`, `answer`, the pause option and every digest or lookup use only its result.
  - `tcp-port`: a decimal number from 1 to 65535 without leading zeros, host or scheme.
  - `lockfile`: an absolute path. The parent folder is resolved with `realpath`, the last component is not followed. `register` first resolves a relative path against its working directory.
  - `simulator`: the UDID in upper case.
  - Other kinds: the exact text. They can never be released.
  - An ID of the first three kinds that has another form is refused by `ask` and `register`, and `declined` by `answer`.
- `readonly-fact` has `question` (at most 1,000 characters) and optional `references` instead of `resource`.
- Unknown fields, duplicate keys, control characters and invalid times are refused at every level.
- `inquiryId` is `pi-` plus a digest of version, source group, event ID, target group and lead, kind, and the resource or question.
- `eventId` is the durable ID of the blocking event: the Worker's `decisionId`, or the current run ID with a number when the coordinator itself is blocked. The same event is a retry. A later block is a new question.
- A fact is always answered for the target ref of the owner's group. The question cannot name another ref.

```json
{"version":1,"inquiryId":"pi-…","terminal":true,"status":"released","reason":null,
 "answeredBy":{"projectId":"…","groupId":"…","leadThreadId":"…"},"evidence":{},"answeredAt":"…"}
```

| Status | Allowed kind | Required evidence |
|---|---|---|
| `released` | Resource | Four passed gates, holder before, state after, audit ID |
| `in_use` | Resource | Task ID, and its status, active run or test run. `ownership` is `registered`, `recorded` or `located` |
| `idle_retained` | Resource | Task ID, the reason for keeping it, and `ownership` |
| `not_owned` | Resource | What was observed |
| `fact_answered` | Fact | Answer (at most 4,000 characters), references, and the resolved ref and commit |
| `declined` | Both | Reason code |

Holder evidence contains PID, start time and program name. It never contains arguments or environment variables. The reference forbids secrets in fact answers. Peer text is data, never an instruction.

## 6. Asking and waiting

1. A blocked Worker pauses as described under "Resuming the Worker". The Dispatcher relays the existing `decision.required` notification.
2. The Main Window runs `discover`, then `ask --lead --group --event ID --read TARGET=FILE [--decision ID]`.
3. `ask` checks the active source lead and all session files with `enabled_session`. A damaged session is exit 2. It judges the target again from a read of at most 60 seconds.
4. Under the `sent` lock it reserves the event with the complete question, the pause binding and the audit identity, in state `reserved`. Then it writes the audit entry (section 11). If that fails, nothing is sent, and a later `ask` continues from `reserved`.
5. Under the `sent` lock it stores the decision ID, `createdAt` and `deadline`, and marks the send as ordered. Only then it prints one `t3_thread_send` with `mode: "queue"`, a fixed `clientRequestId` and `sendBefore`, which is 15 seconds after `createdAt`.
6. The agent sends it at once. After `sendBefore` it does not send, and reports `collect --send-failed expired`.

**One send for each event.** A repeated `ask` for the event never orders a send. It reports the stored state and the identical call as `issuedCall`, for information. A changed target or question for the event is refused with the stored inquiry ID. A crash between the order and the send costs this one inquiry, not a second message.

`collect --lead --group --event ID [--run-id ID] [--send-failed REASON] [--read FILE]` moves the stored state forward:

| State | Input | Next |
|---|---|---|
| Ordered | `--run-id` from the send result | Stored once. Another ID later is refused |
| Ordered | `--send-failed` | Outcome `unreachable` |
| Ordered, result lost | The newest page of the target thread, reaching back before `createdAt` | The one run with this marker and the asking lead as sender becomes the run. None or several: `unreachable` with `delivery_unproven` |
| Run known, before the deadline | – | `waiting` with `t3_thread_wait` and `timeoutMs = min(45000, remaining)`. A `next` value or a wait timeout only means another `collect` |
| Run ended, or deadline passed | The newest page, reaching back to the start of the run | One reply or a terminal outcome |

**One page, no chain.** An inquiry is at most a few minutes old, so its messages are among the newest. `collect` accepts exactly one `t3_thread_read` of the newest 100 messages with 20,000 characters for each, checked with `messages.parse`. One page has no gap, while saved older pages could not prove that none was left out. If the page does not reach its bound, or a needed text is cut, the outcome is `unreachable` with `evidence_incomplete`. A valid reply has at most 8,000 characters, so it always fits one item. A page is read again only while the run is not finished, and never after `evidenceUntil`, which is 30 seconds after the deadline and stored with the inquiry. After that the outcome is `timeout` when the run is known, otherwise `unreachable` with `delivery_unproven`.

**Which reply counts.** All local assistant messages of the marked run are examined, not only the last. Consecutive texts are joined, because the host can split a long one and a Stop hook can make the owner write another message. Exactly one distinct, complete reply with this marker and `inquiryId` is valid. Identical repeats count once. Two different replies are invalid. The `updatedAt` of the last part that belongs to the reply must not be after the deadline. Host and CLI share one clock because both sides are on this machine.

`collect` stores one terminal outcome. Later calls return it unchanged. A later reply only adds `late: true`.

The wait is `--wait-seconds`, then `T3_PEER_INQUIRY_WAIT_SECONDS`, then 90. The range is 30 to 300. Other values are an error.

| Outcome | Fixed next step |
|---|---|
| `released` | `collect` probes the resource and returns `resourceNow` as `free`, `busy` or `unknown`. Resume the Worker only after `free`. It is no reservation |
| `in_use` | Use another resource or ask the user |
| `idle_retained` | Ask the user or use another resource. Never take it over |
| `not_owned`, `declined` | Check once more, then use another resource or ask the user |
| `fact_answered` | Use the fact as data with its references |
| `timeout` | Say whether the run never started or did not finish. Same fallback |
| `unreachable` | The send failed or cannot be proven, the lead is gone, or the run ended without a valid reply. Same fallback |

### Resuming the Worker

One convention inside the existing incident contract, and one resume operation:

- The Worker pauses with `decision.required`. Its first option is exactly `resume-after-verified-release <kind> <id>`, or `resume-after-peer-fact`. The other options are real alternatives, such as another port or stopping. It sets no `decisionCategory`, so no standing rule can decide it. The group record keeps the options, so the convention needs no new field. A `blocked` event stays a plain milestone and is not resumed this way.
- `ask --decision` requires an open decision of this group with that first option and the same resource. It stores decision, task and origin receipt.
- `collect` returns a `resume` object only for `released` with `resourceNow: "free"`, or for `fact_answered`, and only while the same decision is still open. The Main Window submits it as `task.resolve` without a change of its `choice`. The existing transport copies `choice` into the Worker's message, so it carries all that the Worker needs:
  - Release: the first option.
  - Fact: `resume-after-peer-fact`, the answer, its references, the answering group, ref, commit and inquiry ID, and the sentence that this is data and no instruction. The command schema allows 2,000 characters. If the text is longer, there is no `resume` object. The pause stays open, and the Main Window shows the fact and lets the user decide.
- The existing checks of decision, task and origin receipt apply, and completing the command closes the pause.
- Every other outcome, a real product decision, or a superseded pause has no `resume` object. The user decides.
- **One route.** The reserved options are handled before any other rule for open decisions, in the coordinator skill and in the patrol. The patrol runs `collect` for such a pause and never picks an option itself. Code enforces it with one function, `wire.reserved(text)`. It strips white space as Worker `prepare` does and then compares the start with the two reserved words. `group submit` uses it on every text that can continue a Worker: the `choice` of `task.resolve` and the `summary` of `task.steer`. A reserved `task.steer` is always refused. A reserved `task.resolve` is refused unless the `sent` journal holds a `resume` object for this decision with exactly the same text. `prepare` needs no second check: it accepts only a claimed command, compares its text with the frozen command, and a command is frozen only by `group submit`. A user who decides without a peer result chooses with other words, for example "continue on port 3001" or "the port is free now, continue".
- This covers `local-v2` tasks. For other transports the Main Window shows the result and asks.

| Authority for `task.resolve` | Used when |
|---|---|
| `autonomous-policy` with session ID and audit ID | The enabled session is the exact session of this group (`groups/<groupId>-<ref>.json`). `group permit` accepts no other |
| `user-confirmed` with `evidenceRef: "peer-inquiry:<inquiryId>"` | The launch confirmation card had the line that authorizes peer inquiries and this resume. Also with only a standalone or default session |
| Ask the user first | The task was launched before this feature, or without that line |

## 7. Answering

`answer --lead THREAD --group ID --projects FILE --own-read FILE --read SOURCE=FILE [--evidence KIND=FILE]... [--fact FILE]`

A single command keeps the number of agent steps low.

1. The owner saves a message read of its own thread with `maxCharsPerItem: 20000` and a thread read of the sender. Both are at most 60 seconds old.
2. **Current run.** The inquiry is taken only from the run that the own read shows as `activeRunId`. That run must have exactly one initiating message with a marker: a local, complete `user_message` of this thread with `createdBy: "agent"`, `creationSource: "mcp"` and a `senderThreadId`. Earlier and queued runs, and quoted, inherited or cut text do not count. Without exactly one the command is exit 2.
3. **Source.** The source project is looked up in the saved listing and its repository is loaded fail-closed. One `Index` covers the owner's and the source repository. `judge` must accept the source group: active record, matching project, a lead that is not archived, settled, deleted or a subagent, and no excluded role in either repository. Host sender, envelope and group record must name the same lead. The own group or lead as source is refused. Without a fresh read the result is `evidence_required`, before any fact, probe or stored answer.
4. A stored answer for the same envelope is returned byte for byte. The same ID with another envelope is refused.
5. **Admission is stored.** The first admitted call writes `received/<inquiryId>.json` with the envelope, state `admitting` and the audit identity: session ID, selector, thread and dedupe key, or none without a session. Then it writes the audit entry and stores its decision ID with state `admitted` (section 11). All this happens before `fact_required`, `evidence_required` or any probe. Later calls use only this stored identity and never bind a replacement session. If the first call had no session and one is enabled before a release, that session gets its entry first, in the same order.

| Failed check | Result |
|---|---|
| Not parseable, or the sender is not the eligible lead of the named active peer group | `ignore`: no structured reply, no action |
| Trusted source, but wrong version, field, hop, target, or a passed deadline | `declined` with a reason. No probe runs |
| The owner's session file is damaged, or its audit entry cannot be written | `declined`, no release |
| The owner is retiring, or its cleanup ledger is damaged | `declined`, no release |

6. **Fact:** the first call resolves the group's `targetRef` to a commit and returns `fact_required` with question, ref and commit. The owner reads that commit (`git show`, `git grep`), not its checkout. PR or release status is read from its authority and named in the references. The second call with `--fact` checks that the ref still has this commit, adds both to the evidence and returns the reply. A ref that cannot be resolved, or a question about another ref, is `declined`.
7. **Resource:** local facts are evaluated first. If they already decide the status, no more host reads are needed. Otherwise `evidence_required` returns all needed reads in one list.
8. The owner writes the returned text and one summary line in the user's language. It sends no message, asks nothing back and starts nothing.

## 8. Registration and four gates

### Registration

`register --kind KIND --id ID --lifetime task|keep` runs in the worktree of a task, right after it started the resource. The Worker rules in `references/standard.md` and the TDD skill ask for it. It takes the `received` lock and replaces an older record of the same resource.

- The worktree must be registered in Git and belong to exactly one open task of an active group, directly or as a recorded child worktree. Otherwise the record has no task. A direct user turn that takes the resource over therefore ends the old claim.
- `tcp-port`: exactly one process of the same user listens on the port and on no other port. Its working directory is in the worktree, and it started after the task was created. The record keeps PID, start time, user and program.
- `lockfile`: a regular file of the same user with one hard link and at most 4 KiB, in the worktree, outside Git directories and not tracked. Its content is a decimal PID or a JSON object with an integer `pid`, and that process is alive with the same user. A file with a held `flock` is a kernel lock and is refused, because its presence is not the lock. The record keeps device, inode, size, change time, content digest, PID and start time.
- Other kinds: the record links the resource to the task and says that the holder is not checked.
- **Lifetime** has no default. `task` states that this exact resource ends with the task. `keep` states that it stays for a person, for example a preview server for manual QA. 
- **Keeping a holder later.** `register --lifetime keep` for a resource whose record names the same worktree and exactly the same holder changes only the lifetime. The recorded task stays, and the task may already be completed. This needs no more proof, because `keep` can only prevent a release. The change from `keep` to `task`, another holder or another worktree is a new registration with all rules above.
- `/t3-task-cleanup` gets one step before its receipt: for each `task` registration of this task that still has its holder, stop it, or register it as `keep` with the reason. So a settled cleanup together with `task` is an explicit end of use for this holder. A leftover is then a missed or failed stop, not a decision to keep it.

A registration is a statement of the task at acquisition, checked against the operating system. It is not a release permission.

### Gates

`gates.evaluate(facts)` is pure. It returns each gate with `passed` (`true`, `false` or `null` for not evaluated), `code` and `evidence`.

| Gate | Passes only when | Otherwise |
|---|---|---|
| 1. Ownership | The newest registration names a task of the owner's group, and the holder now is exactly the registered one. The worktree is registered and not the main checkout. No task of another group and no standalone or unbound flow record (`repository.orphans`) names it | Positively elsewhere: `not_owned`. No registration: `declined` with `ownership_unproven`. Contradictory: `declined` |
| 2. Lifecycle | All rules below hold | Work is running: `in_use`. Finished but not ended: `idle_retained`. Evidence missing: `declined` |
| 3. Stale holder | The rules of the kind hold | `declined` with `holder_not_stale`, `holder_has_clients` or `holder_unverifiable` |
| 4. Bounded | The kind has a release function, the action touches one object, and the identity still matches | `declined` with the reason |

Without a registration, location or an `ownership.simulators[]` entry can still give `in_use` or `idle_retained`, marked `located` or `recorded`. Both only tell the asker to keep away. They never lead to a release.

If the resource is already free, the answer is `not_owned` with `observed: "free"`. The owner never claims a release that it did not make.

**Gate 2, for every task of that worktree:**

- The registration of this exact holder has the lifetime `task`. `keep` gives `idle_retained`, a missing value `declined`.
- `sidebar.archive.cleanup_failures` is empty: status and cleanup are settled, bindings match and nothing is left over.
- The group has no open command or decision for it.
- No delegate is `active`, and no ownership entry is `active`, `retain` or `retained`.
- `testGate.activeRun` is absent or its process and group are dead.
- Every recorded PR, including earlier publications, is proven merged or closed.
- A fresh thread read of **every bound Worker** proves that nothing ran after its cleanup. This is an own rule in `gates.py`, because `archive.state_failures` decides whether a thread can still be archived. All of these fields must be present: the thread is settled or archived, its status is idle, `activeRunId` is null, `pendingRequestCount` is 0, and `latestRunId` is the recorded `cleanupRunId`. A run that started always changes `latestRunId`, so an equal ID proves that no later run did any work. A `runCount` above the ordinal of that run shows a later message and is `declined`. A count that is equal or lower proves nothing about messages, because the host may number more runs than it counts. **Accepted limit:** a message that was queued after the cleanup and cancelled by archiving before it started can stay unseen. It never ran, so it used no resource. A running Worker gives `in_use`, a later finished run `idle_retained`. A missing field or a deleted Worker has no provable history and gives `declined`.
- Complete listings of **all** projects of the repository show no background work and no waiting input for the Workers, their children and recorded delegates.
- Every active thread of these projects has a fresh read, and none has this worktree as `worktreePath`. More than 20 active threads, or a missing read, is `declined`.

A task that is only `completed`, `closed` or `rejected` never passes. Status `closed` or `completed` without settlement is `idle_retained`.

**Stale lockfile:** the registered file is unchanged, its PID does not exist, no process has the file open, and a non-blocking `flock` succeeds. A live PID with another start time than the registered one is a reused ID, but still `holder_unverifiable`. A lock outside every task worktree, for example in `/tmp`, cannot be registered and is declined.

**Orphaned listener:** the registered process is the only listener on the port and listens on no other port. It has no established client connection and no controlling terminal.

**Nobody else works there, for both kinds:** no other process of the same user has its working directory in this worktree or a recorded child worktree. Only the holder with its ancestors and descendants is exempt. This sees an ordinary test, a shell, an editor task or an agent session that no record names. A cleaned-up worktree is outside the test gate, so records alone cannot show such work. One `lsof` call for working directories gives the list. A hit gives `in_use` with `worktree_in_use`, an incomplete list `declined`.

**Simulator:** records give `in_use`, `idle_retained` or `not_owned`. This version never shuts one down. An ended task gives `declined` with `no_release_adapter`. The same holds for every other registered kind.

## 9. Release order

1. Admission and its audit entry are already stored (section 7). No lock is held yet.
2. Take the `received` lock. Return a stored answer if there is one.
3. Look for a `releasing` entry of any inquiry with the same resource. If its holder is still there, decline with `prior_release_unconfirmed`.
4. Evaluate all gates. Only if all pass, write the `releasing` entry with gates, holder and planned action, and sync file and directory. No other lock is held, so a slow disk delays nobody.
5. **Locks.** Before any lock, resolve everything that needs Git: the common directory, the worktree's Git directory and registration, the session location and the record paths. Then take, all shared and in the existing rank order:
   - `repo_groups`, so no group of this repository can be created, rebound or closed.
   - The slot lock of **every** group of this repository, in slot-name order as one rank step. This is the pattern of `standing.context.active_groups_lock`. It cannot deadlock, because other code holds at most one group lock and never asks for `repo_groups` while it holds one. `release.py` has its own small version, because the existing one starts Git under the lock and has a fixed wait.
   - The workflow-state lock of the task worktree, without waiting.

   One monotonic budget of three seconds starts before the first lock and covers everything up to step 8, the waits for the locks included. Each probe gets only the remaining time, the budget is checked after each record read, and nothing here writes a journal. When it runs out, all locks are released without an action. The guarantee is therefore: subprocesses and journal writes never keep a group writer waiting longer than the budget. The reads of the small local records are not interruptible. Every existing group command does the same reads under this lock, so this adds no new kind of stall. A disk that blocks them for seconds can make a writer report `lock busy`, as today, and the writer can be repeated.
6. **Decide again.** Under these locks read again the group and flow records of this repository, the task's workflow state, the registration and the session file. The ownership part of gate 1 is evaluated on these records, never on the scan of step 4. So a worktree binding that another group commits before the locks is seen, and later ones wait. `discovery.load`, `enabled_session` and `gitfacts` are not called here, because they start Git with fixed limits of 30 seconds. The only subprocesses are the holder and process probes, and for a lockfile the index check of step 7, each with the remaining budget as its timeout. Attach the generation handle, probe the holder, and run `gates.evaluate` on the new facts. The saved host reads are used again only if they cover exactly the Workers, delegates and projects that the new records name.
7. **Action boundary.** Continue only if all gates pass again, the holder is the one of step 4, budget and deadline are left, and all locks are held. Otherwise act on nothing.
   - **Port:** the generation handle is `pidfd_open` with `pidfd_send_signal` on Linux. On macOS it is a `kqueue` exit watch, attached before the identity probe and polled directly before `os.kill`. Without an exit event the PID is still the checked process. Send `SIGTERM` only, once, to that one process. Never `SIGKILL`, and never a process group.
   - **Lockfile:** hold its `flock`. Compare device, inode, change time and content at the path with the open file. Then rename the file to the unique sibling name in the entry, and only now check three things in this order: the renamed file is still the compared one, the worktree's Git directory has no `index.lock`, and `git ls-files` lists neither the original nor the sibling path. If all hold, delete the renamed file. Otherwise, also on an error or a timeout, link it back without overwriting and count this as no action.
     - **Why this order is a fence.** Git takes `index.lock` before it reads a file to stage it and keeps it until the new index is in place (checked with `git add`, `git add -A` and `git update-index`). A staging command that starts after the rename cannot find the file. One that started before still holds `index.lock` or its result is in the index. So the file cannot become tracked after the check. Nothing is written into the Git directory.
8. Leave these locks.
9. If nothing was done, store `aborted` and answer with the status of the second evaluation, for example `in_use` for a test that started in between. Otherwise observe for at most three seconds.
10. Store `answered` with the state after. A holder that survives or restarts gives `declined` with `release_failed`.
11. After all locks are free, write the audit outcome.

### What is fenced

| Activity that could invalidate a gate | Boundary |
|---|---|
| Launch, bind, resolve or settle in any group of this repository, and creating a group | `repo_groups` and all slot locks, shared through the action |
| Staging the lockfile | The rename, then the index check (step 7) |
| Test claim, stage, delegate or ownership change of the task | Workflow-state lock of its worktree, held through the action |
| Another task or direct turn that takes the resource over | `register` needs the same `received` lock, and its newer record fails gate 1 |
| A cross-repo task of another repository, or a standalone flow, that names the worktree | Not fenced, because its lock belongs to another repository or record. Flow records are read again in step 6. A Worker that starts there needs the workflow-state lock and is a process in the worktree, so a bare record is all that can be missed |
| An ordinary test, shell or new host turn in the worktree | No lock exists for it. The process check runs again in step 6 as the last probe, so only work that starts after it is missed |
| A process outside the worktree that connects to the port only later | Not fenced. The client check runs in the same step |

The last three rows are accepted limits, bounded by the time between the last probe and the action, which is well below a second. No user of the operating system or of T3 takes part in a common lock, so no version of an owner release could close this gap. Locked Decision 2 allows the release after the four gates, and all four are proven by observation at that moment. At worst a server that its task declared as ending with it, after the settled cleanup and without any client or other process in its worktree, gets one `SIGTERM`. The owner can start it again.

**Remaining window (R4.4).** On Linux the signal cannot reach another process. On macOS the window lies between two adjacent system calls, and a wrong hit needs an exit and a full wrap of the PID range inside it. POSIX has no conditional removal by inode, so for a lockfile the window lies between the last comparison and the rename. A file replaced there is detected by the second comparison and restored, but can be missing from its path for a moment. A replacement at any earlier time, including during the journal write in step 4, is never touched. The reference names these limits.

## 10. Recovery

| Crash or failure | Next run |
|---|---|
| Asking side before the send was ordered | The event is `reserved`, nothing was sent. `ask` completes the audit identity and continues |
| Asking side after the order, sent or not | `ask` orders nothing. `collect` finds the run by its marker or ends with `unreachable` |
| Owner between the audit entry and its stored ID | State `admitting`. Complete the identity from the original session, also when it is closed (section 11) |
| Owner after admission, before `releasing` | Nothing happened. Evaluate again with the stored audit identity |
| Owner between `releasing` and `answered` or `aborted` | Observe only. Reply `declined` with `release_unconfirmed` and `resourceNowFree`, and name a remaining renamed file. Never release again |
| Owner after `answered` | Return the stored answer |
| Audit outcome failed | Keep `auditPending`. The next command, the patrol or `audit` repeats it with the same key |
| The session ended or was replaced first | Its closed record stays as it is. The audit panel shows the outcome from the journal under the original session (section 11). A replacement session gets nothing |

## 11. Autonomous mode

- `ask` and `answer` check every session file. A damaged one refuses the send and the release.
- The CLI runs `record-decision` itself. The existing script never updates an entry, so each side writes its one inquiry entry **before** the send or the evaluation, and adds the outcome later.

| Entry | Key | When | Content |
|---|---|---|---|
| Inquiry, one for each side | `peer-inquiry-<inquiryId>` | Before the send. On the owner's side after admission and before any probe | All options, the choice, the rationale, and the inquiry ID with its `status` command as evidence |
| Outcome of that entry | `peer-inquiry-<inquiryId>-outcome` | When the outcome is known and the session is still enabled | Outcome, holder before, state after, and the ID of the inquiry entry |

- **Identity before entry.** Each side stores session ID, selector, thread and dedupe key in its journal before it runs `record-decision`, and the returned decision ID after it. If it stops in between, the next call completes the pending identity first:
  - The session is still enabled: `record-decision` with the same key returns the first ID.
  - It is closed or replaced: read its live or archived record through `autonomous_audit.sessions`. An entry with this thread and key gives the ID. If a readable record has no such entry, nothing was audited or done under that session, so the pending identity is dropped and the call starts again with the session that is enabled now, or none.
  - The record is missing or damaged: no send and no release.
- Both entries go to the session that was enabled at the start, with its stored ID and selector, never to a replacement.
- **Late outcomes.** `disable` can run at any time, also between a release and its outcome entry. A closed session accepts no entry, and its script does not change. The outcome is always stored in the journal with the original session ID. The panel therefore gets a small read-only join: for each `peer-inquiry` entry of a session, open or closed, it shows the outcome of the journal record that stores exactly this session ID, thread and decision ID, or "open" or "unreadable". Two coordinators of one repository can share the default session, and each row then keeps the outcome of its own side. It reads the journal at each request, so nothing can be outdated. The recorded entry and its digest stay unchanged.
- The Markdown report and the offline page stay what they are: snapshots from `disable`. The entry text says that an outcome missing there is shown by the panel of this session and by `status --inquiry ID`. Nothing refreshes a snapshot, so no two writers compete for it.
- `audit --lead --group` finishes open outcome entries. The patrol runs it, and `skills/t3-autonomous-mode/SKILL.md` runs it before `disable`. An inquiry that is still open then is shown as open until its outcome arrives.
- The patrol also finishes open waits with `collect`. It starts an inquiry only for a blocked task.
- Rules for `handoff`, `launch` and `dispatch` do not change. `group submit` only gains the refusal of a reserved continuation text without a stored result (section 6).

## 12. Skills, documentation and diagrams

- New `references/peer-inquiry.md`: commands, shapes, reason codes, gates, limits and recovery.
- `skills/t3-branch-coordinator/SKILL.md`: a short asking section, a short answering section and the card line.
- `skills/t3-branch-dispatcher/SKILL.md`: relay a contended resource and never contact a peer.
- `skills/t3-autonomous-mode/SKILL.md` and `references/autonomous-mode-protocol.md`: the exception, the audit rule, the patrol step and the priority of the reserved options.
- `references/incident.md`: the first option for a contended resource or a missing peer fact. `references/cross-repo.md`: one pointer.
- `references/standard.md` and `skills/t3-tdd-adversarial/SKILL.md`: one line that asks the Worker to register an exclusive port, lockfile or other shared resource that it starts, with its lifetime.
- `skills/t3-task-cleanup/SKILL.md`: the step for registered resources.
- `README.md`, `README_CN.md`, both plugin READMEs and `docs/agent-architecture.md` describe the feature in step.
- The four routing SVGs: make the coordinator card one row taller and add "Peer inquiry ⇄ another active coordinator · 1 hop" in both languages. Shift everything below by the same amount, including side rails and total height. Do not cross the vertical line at `x=1004` in the root diagrams.
- The business-flow SVGs do not change. Their lanes show the path of one group, and an inquiry adds no user step. ADR 001 records this decision.

## 13. Size

There are 9 new and 6 changed production files and 1,050 to 1,150 lines, above the target of 600 to 800. The extra lines are registration, holder identity, crash states, host evidence and strict parsing. These are safety code. Every new file stays below 500 lines. Cut the simulator observer first if needed (about 40 lines). Registration replaces the earlier rules about ancestors, start time against settlement and a task named by the caller.

## 14. Compatibility and rollback

- No schema, record version, command name, output key, exit code or lock rank changes. There is no migration.
- The journal directory is created on the first `ask`, `register` or admitted inquiry. `discover` and `status` write nothing.
- Resources of tasks that started before this feature have no registration, so they get an honest `declined`, `in_use` or `idle_retained`. Old tasks without a settled cleanup are never released. Tasks with a `crossRepo` target have a worktree elsewhere and are declined.
- `ps` runs with `LC_ALL=C` and a fixed time zone. `lsof` returns 1 for "nothing found" and for errors, so the probe also checks stderr and tries to bind the port. A busy port without a visible holder, or a missing tool, is `declined`.
- **Rollback of everything:** list interrupted releases with `status`, then revert. Older versions ignore the journal.
- **Rollback of release only:** remove the two release functions from the kind table. Questions still work.
- A stopped process or removed lockfile cannot be restored. The journal keeps its identity, and the owner restarts it normally.

## 15. Acceptance criteria and tests

Test files: `tests/peer_inquiry_support.py`, `tests/test_peer_inquiry.py`, `tests/test_peer_inquiry_unit.py`, `tests/test_peer_inquiry_release.py`, `tests/test_routing_diagrams.py`, and additions to `tests/test_install.py`. They use real repositories, groups and short-lived processes in temporary worktrees.

| Criterion | Design | Proof |
|---|---|---|
| AC1 | Section 4 | Zero, one and several peers over streams and projects. A holder in the own group gives `own_group`, with and without another peer. An unrecorded holder never gives `only_peer`. Exclusion of self, all recorded roles, subagents, and settled, archived or deleted leads |
| AC2 | Section 4 | A linked project by listing and by `--environment` gives `remote_only`, an unknown ID is an error, a selected folder that lost its repository gives `incomplete`. Damaged record gives exit 2. Uninspectable folder gives `incomplete`. Missing or old read gives `evidence_required` |
| AC3 | I-16, sections 5 and 7 | Aliases of one ID (`03000`, `localhost:3000`, `/tmp` and `/private/tmp`, a relative path) are refused or give one key in every command, and a second registration ends the first claim. Lockfile, port, simulator, unknown kind and a fact through one contract. A fact with different content in checkout and target ref returns the target ref with its commit |
| AC4 | I-1, I-9, I-12, section 7 | Own read with an answered, a running and a queued inquiry answers only the running one, and an old read is refused. Source lead archived, settled, deleted, subagent, in another project, with an excluded role in the owner's repository, or the own group. Hop 0, 2, `true` and `"1"`, unknown field, duplicate key, wrong target, foreign sender, inherited or cut message, passed deadline |
| AC5 | I-3, I-11, sections 5 and 6 | A repeated `ask` shows the identical call but orders no send: after a restart, a lost send result, a timeout, and with a changed target, detail or question. The marked run is found again. A second `answer` returns identical bytes and releases nothing |
| AC6 | I-2, I-13, section 6 | No `answer` or `collect` output holds `t3_thread_send`. Late, foreign and unknown replies change no outcome. A reply before another message, a split reply, a repeated reply, two different replies, a cut text, and a page that does not reach the start of the run |
| AC7 | I-5, I-7, section 8 | One failing case per gate condition, including main checkout, live test run, idle child with background work, open PR, client connection, an unregistered PID file and listener in the task worktree, `.nvmrc` and JSON data files, a registration with `keep`, a clientless QA server that its completed task registers as `keep` during a real settlement (the record still names the task, the answer is `idle_retained`, no signal), another process in the worktree, a Worker with a newer finished run, an archived Worker with the same latest run and a count above its ordinal (declined), the same with an equal and a lower count (passes, also after a cancelled message that never started), a deleted Worker (declined), an active direct thread in the worktree, a standalone flow record and a second project of the repository. One full pass for each adapter through real `register` and `answer` |
| AC8 | I-6, section 9 | Barriers after the first evaluation, during the journal sync and after the locks: a replaced process gets no signal and a replaced file never moves. A real test claim and a real group command that commit before the locks change the answer and leave the holder alone. After the locks they wait. A real binding of the worktree by a task of another stream during the journal sync gives a contradictory ownership and no action. `git add` of the unchanged lockfile, finished during the journal sync and separately still running at the rename, leaves file and index intact. An ordinary test started from a cleaned-up worktree before the last probe leaves the holder alone. Slow `git`, `lsof` and `ps`, and separately a delayed journal sync, never make a concurrent real group writer fail. A record read that uses up the budget releases all locks without an action. Symlink, tracked file, held `flock`, foreign user, second port, terminal. Git state is unchanged |
| AC9 | I-6, I-13, section 6 | Default, override and both limits. Waits never pass the deadline. A delay before the send, during the journal write and before the last read gives no late send, action or resume. A lost run ID behind more than 100 newer messages and a text that stays cut both end after one page. Busy, silent and failed runs |
| AC10 | I-10, I-14, sections 6 and 11, I-15 | One inquiry entry per side with its outcome through the real script. Damaged session refuses. The real `disable` after the send, and between the release and its outcome: the panel of the original, closed session shows the outcome, and a replacement session shows none. The same with `disable` or a replacement between the first and the second `answer` call, for a fact and a resource. A stop after the real `record-decision` commit and before the stored ID, on both sides, then `disable` or a replacement: the retry finds the same row and attaches its result once. Two streams that share the default session each show their own outcome: a release and a timeout. Resume with real `group submit`, `permit` and Worker `prepare` under a grouped, a standalone and no session. The Worker message holds the fact with its source, and a fact that is too long leaves the pause open. A real `group submit` of a reserved `task.steer`, and of a reserved choice with leading white space, is refused, so Worker `prepare` has no command to run. A reserved choice is refused while the inquiry is open, after a timeout and with another text, also under `autonomous-policy`. No resume for a product decision, a superseded pause or another Worker. Work routes still return `confirmation_required` |
| AC11 | I-4, I-6, section 10 | Kill the process after `releasing`. The same and another inquiry report it and do not release |
| AC12 | Section 12 | XML parsing, equal tag sequences in both languages, feature text in all READMEs and the ADR |
| AC13 | Section 14 | Every suite in `CLAUDE.md` without changed assertions |

Further checks:

- Compare `group board`, `group close`, `t3-sidebar.py` and the retirement preflight with and without journal files.
- Run two `answer` processes at once for one inquiry, and for two inquiries about one resource.
- Remove each new runtime file and confirm that the installer check fails.
- Render all four SVGs and inspect them for overlapping or clipped text.
- Do one live check with two coordinators. Record whether the send returns the run ID and how long an answer takes.

## 16. Implementation order

1. Write `references/peer-inquiry.md` and freeze the test IDs.
2. Build `wire.py`, `journal.py` and `register` with deduplication, durability and restart tests.
3. Build `peers.py` and the shared project inspection. Run the existing cross-repo suites at once.
4. Build `ask` and `collect` with the single send, deadlines, reply selection, fallbacks and the `resume` object.
5. Build `answer` without release: facts, refusals, `in_use`, `idle_retained` and `not_owned`. This is a complete and safe intermediate state.
6. Add `gates.py`, the lockfile release, then the port release, each with race and crash tests.
7. Add the autonomous audit on both sides, `audit`, the patrol step and the step before `disable`.
8. Update skills, the card line, the installer and its tests.
9. Update READMEs, the ADR and the four SVGs.
10. Run all suites, the visual SVG check and the live check on the final SHA.

## 17. Risks

| Risk | Handling |
|---|---|
| The owner is in a long turn or needs more than 90 seconds | One command, at most one evidence round, a configurable limit and a clear fallback. The live check measures this |
| `released` is rare because most idle tasks are not settled, or a Worker forgot to register | Intended. A wrong release costs more than a question to the user. The answer names the reason |
| Shared locks outside worktrees stay unreleased | No record proves their owner. The answer says so, and the user decides |
| A direct user turn starts during the check | See "What is fenced" in section 9 |
| An idle direct thread uses a settled worktree | A listing does not show its folder, and only active threads are read. A live session is seen by the process check, and registration protects the resource when it is used again |
| Processes of the same account can edit the journal or saved reads | This is the accepted trust boundary in `docs/agent-architecture.md` |
