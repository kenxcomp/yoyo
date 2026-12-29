# Native UI Bridge, contract version 1

The bridge is a local HTTP+JSON service for an embedded Yoyo UI in T3 Code 0.1.17 or newer. It serves five modules: hub, project groups, autonomous audit, breakpoint retry and model settings. It renders nothing. The UI is a separate custom frontend (Layer 2) with its own discovery helper. Without a connected frontend nothing changes: the web panels, Kerrigan and the coordinator chats work as before.

`scripts/t3-native-bridge.py` is the only entry point. It needs Python 3.9 and no packages. All values in the examples are samples.

## 1. Command line

Each command prints one JSON object on one line with a text field `outcome`. Exit 0 is a determined outcome, exit 1 an outcome marked with `*`, which needs another attempt or a person. Exit 2 is a usage or input error: standard output is empty, and standard error has one line that starts with `t3-native-bridge:`. No output holds the bearer or a lease.

| Command | Outcomes |
|---|---|
| `start [--dev-origin ORIGIN]` | `started`, `already_running`, `replaced`, `busy`*, `draining`*, `failed`* with `reason` |
| `status` | `running`, `draining`, `not_running` (with `staleRecord`: true or false), `busy`* |
| `stop` | `stopped`, `not_running`, `draining`*, `busy`* |
| `capability` | `capability` with the fields of section 8 |
| `register-context` | `registered`, `not_running`*, `busy`*, `draining`* |
| `settle-preview --repo PATH --group ID --task ID` | `preview`, `unavailable`* with `reason` |

- `started`, `already_running`, `replaced` and `running` have `service`: `{instanceId, contractVersion, source, pid, address, port, startedAt}`.
- `start` returns when the service answers. It compares `source`, the digest of the installed plugin's Python files. A service with another `source` is drained and replaced. `--dev-origin` allows one more exact origin of a development server, for example `http://127.0.0.1:5173`. A running service with other origins is replaced too.
- `stop` and `start` wait up to 30 seconds for the end of a running service. After that they return `draining` and leave it to finish.
- `busy`: a live process holds the lifetime lock and does not answer or fails the identity check. It is never killed.
- `failed` has the reason `runtime_directory_unsafe` (a symlink, a foreign owner, a wider mode, or a place inside a Git checkout) or `start_failed`.
- `register-context` reads JSON from standard input (section 6). `settle-preview` needs no service and changes nothing (section 9.2).
- `serve` is internal. `start` runs it as `sys.executable -B <script> serve` with the inherited environment. The bearer is in neither the arguments nor the environment.

## 2. Files

The private folder is `~/.config/t3-workflow/native-bridge/<K>/`. `<K>` is the first 16 hex digits of the SHA-256 of the canonical T3 home (`T3CODE_HOME`, otherwise `~/.t3`). Folders have mode 0700 and files 0600.

| Entry | Content |
|---|---|
| `discovery.json` | `{schema: 1, contractVersion, source, instanceId, pid, startIdentity, address: "127.0.0.1", port, controlSocket, bearer, startedAt}`. The only file with the bearer. Removed at the end of its instance |
| `startup.lock`, `lifetime.lock` | Locks for the start and for the life of one service |
| `c.sock` | Control socket. If its path is longer than 100 bytes, it is `/tmp/yoyo-nb-<uid>/<K>.sock` |
| `contexts.json` | Admitted repositories, at most 200, the least recently registered leaves first. No token, catalog or run |
| `operations/<instance ID>/<operation ID>.json` | Journal of direct writes (section 5) |

The service ends after 30 minutes without an authenticated request, a live lease or an admitted operation. `stop`, SIGTERM, SIGINT, the idle end and a replacement drain in the same way. New work is refused with `draining`. Requests that read or wait for a lock end within 10 seconds. An owner write that has begun runs to its end.

## 3. Control socket

One connection carries one JSON object, ended by a line feed, of at most 1 MiB. The reply is one JSON line: `{"ok": true, …}` or `{"ok": false, "error": {"code", "message"}}`. Every request has `op` and `version: 1`. Unknown fields are refused with `invalid_request`.

| `op` | Fields | Reply |
|---|---|---|
| `status` | | `service`, `draining` |
| `stop` | `instanceId` | `draining: true` |
| `context.register` | `projectPages`, `threads` (section 6) | `repositories`, `skipped` |
| `settle.preview` | `repository` (path), `groupId`, `taskId` | as the command |
| `lease.issue` | `instanceId`, `consumerId`, `contractVersion`, `frontendDigest` | `lease`, `expiresInSeconds: 45` |
| `lease.renew` | `instanceId`, `lease` | `expiresInSeconds: 45` |
| `lease.revoke` | `instanceId`, `lease` | |

- `consumerId` has 8 to 64 characters of `A-Za-z0-9_-`. A second lease for the same consumer revokes its first one. At most 8 leases are live. A ninth is refused with `capacity`.
- `frontendDigest` is the SHA-256 in hex of the `customFrontend` value in `<T3 home>/userdata/desktop-settings.json`, encoded as JSON with sorted keys, without spaces and without ASCII escapes. Another value is refused with `frontend_changed`, a missing setting with `frontend_not_configured`, another instance with `instance_changed`.
- A lease with a `contractVersion` other than 1 is accepted so that the detection can name it. Every route then answers `contract_unsupported`.
- Renewing or revoking an unknown or expired lease gives `lease_required`.
- A consumer ID or the bearer alone proves nothing. The helper checks the renderer and holds its lease only while the renderer answers.

## 4. HTTP

The service listens on `127.0.0.1` at a free port. Each response closes its connection. The checks run in this order, before the route is looked up or an owner is read:

1. Framing: one request line and at most 16 KiB of headers within 5 seconds. `Transfer-Encoding`, a repeated `Host`, `Origin`, `Authorization`, `Content-Type`, `Content-Length` or `X-Yoyo-Lease`, a body on `GET` and a malformed length are `bad_request`.
2. `Host` is exactly `127.0.0.1:<port>`, else `host_refused`.
3. `Origin` is `t3code://app`, `t3code-dev://app` or the `--dev-origin`, else `origin_refused`.
4. `OPTIONS` ends here. With `Access-Control-Request-Method` `GET` or `POST` and only `authorization`, `content-type` and `x-yoyo-lease` in `Access-Control-Request-Headers`, the answer is 204 without a body for every path. Otherwise it is `preflight_refused`.
5. `Authorization: Bearer <bearer>`, else `unauthorized`.
6. `X-Yoyo-Lease: <lease>` for everything except `GET /v1/health`, else `lease_required`. This includes expired and revoked leases.
7. The path, the method, then the body.

A response to an allowed origin has `Access-Control-Allow-Origin` with that origin. Every response has `Vary: Origin`, `Cache-Control: no-store` and `X-Content-Type-Options: nosniff`. A preflight also has `Access-Control-Allow-Methods: GET, POST` and `Access-Control-Allow-Headers: authorization, content-type, x-yoyo-lease`.

A body is `application/json`, at most 256 KiB, read within 5 seconds, without repeated members, non-finite numbers, more than 32 levels or unknown fields. At most 8 requests are admitted at a time, and 2 that need much Git work. The next one gets `capacity`.

### Envelope

```json
{"version": 1, "instanceId": "sample-instance", "status": "ok", "revision": "sample-revision", "data": {}, "nextCursor": null}
```

`status` is one of `ok`, `empty` (readable, holds nothing), `missing` (never used or no longer there), `busy`, `damaged`, `partial` (usable, `data.problems` names the rest), `pending`, `uncertain`, `conflict` and `error`. `error` is `{"code", "message"}`. `message` is short, in English and without paths or recorded text. Answers to checks 1 to 6 have no `instanceId`. A damaged or busy component is HTTP 200 with that status, so that the other modules stay usable. `problems` is a list of `{"scope", "code"}`.

Lists have at most 100 entries for each page. `limit` (1 to 100) and `cursor` select a page. `nextCursor` is opaque, belongs to one instance and is null on the last page.

### Error codes

| HTTP | `error.code` |
|---|---|
| 400 | `bad_request`, `invalid_request`, `invalid_cursor` |
| 401 | `unauthorized`, `lease_required` |
| 403 | `host_refused`, `origin_refused`, `preflight_refused` |
| 404 | `unknown_route`, `unknown_context`, `unknown_target`, `unknown_operation` |
| 405, 413, 415 | `method_not_allowed`, `too_large`, `unsupported_media_type` |
| 409, `status: conflict` | `state_changed`, `scope_changed`, `dispatcher_context`, `instance_changed`, `consumer_mismatch`, `operation_conflict`, `operation_expired`, `confirmation_required`, `confirmation_invalid`, `lease_revoked`, `facts_missing`, `facts_expired`, `chat_only`, `integration_unproven`, `owner_refused`, `records_damaged` |
| 426 | `contract_unsupported` (a path under another version, or a lease of one) |
| 503 | `busy`, `capacity`, `draining` |
| 500 | `internal` |

`state_changed` has the current projection in `data.current`. `dispatcher_context` has `data.link` of the lead. `owner_refused` has `data.reason`, the short text of the owner.

## 5. Actions

A `POST` to a module has this body. Fields that an action does not name in sections 9.1 to 9.5 are refused.

```json
{"version": 1, "instanceId": "sample-instance", "operationId": "6f1c2a34-5b6d-4e7f-8a9b-0c1d2e3f4a5b",
 "action": "snapshot.rename", "target": {"checkoutId": "sample-checkout", "threadId": "sample-thread"},
 "expected": "sample-revision", "params": {"snapshotId": "snap-1", "label": "Before the retry"}}
```

- **Preparations** (`*.prepare`) have no `operationId`. They return `data.confirmation` (`{id, expiresInSeconds: 60}`), `data.expected` and `data.preview`. The confirmation is bound to the instance, consumer, action, target, parameters and state. It works once. An expired, used or foreign one, and one with another target or other parameters, is `confirmation_invalid`. An attempt that does not fit the confirmation leaves it usable. An expired or revoked lease drops the unused confirmations of its consumer.
- **Instructions** (`*.instruction`, `chat.link`) have no `operationId` and change nothing. `data.instruction` is `{kind, threadId, link, text}`, and `data.completion` says which record will show the result. `kind` is `compose` (put `text` into the composer of `threadId`), `openThread` or `newThread`. The user submits. The bridge never reports an instruction as done.
- **Direct writes** need a random UUID as `operationId` and `expected`, the revision that the client has shown. They return `data.operation` and, if readable, `data.current`.

`operation` is `{operationId, module, action, state, result, error, leftovers, offers}`.

| `state` | Meaning | Envelope `status` |
|---|---|---|
| `completed` | The effect is recorded | `ok` |
| `pending` | Still running | `pending` |
| `refused` | Ended without an effect, `error` says why | `conflict`, or `busy`, with the HTTP code of `error` |
| `failed` | Ended without the requested effect. `error.code` is `owner_failed` (the owner reported an error and undid its work) or `interrupted` (the process ended) | `error` |
| `interrupted` | An adoption that never wrote to the checkout. It can be resumed or cancelled | `uncertain` |
| `uncertain` | An adoption that may have written. The user decides | `uncertain` |

A `POST` answers when the write has ended, also if the client has disconnected in between. A repeat until then gets `pending`. Every recorded operation except a refused one is HTTP 200.

| Received | Answer |
|---|---|
| Known ID, same payload | The recorded operation |
| Known ID, other payload | `operation_conflict` |
| Unknown ID, current `instanceId` | A new operation |
| Another `instanceId`, or an ID that an earlier instance knows | `operation_expired` |

This is decided before the confirmation, the facts and the expected state are read, so a repeat with a used confirmation gets the recorded operation.

`GET /v1/operations/{id}` also finds operations of earlier instances for 30 days and classifies unfinished ones from the owner's record. It repeats and removes nothing. A refusal before the operation is recorded (checks 1 to 7, `confirmation_*`, `facts_*`, `unknown_*`, `capacity`, `draining`) leaves its ID unused. Any other answer finishes the ID, and a new attempt needs a new one. After 10,000 operations the instance refuses writes with `capacity`.

A write waits at most 5 seconds for each owner lock and is then refused with `busy`. Directly before the first effect, with all owner locks held, it checks the expected state and the lease once. If the lease has ended by then, the result is `lease_revoked` and nothing has changed. If the write has begun, neither a revocation nor a stop interrupts it.

`leftovers` lists what a crash left in the repository: `[{"kind": "ref" | "worktree", "name": "…"}]`. The bridge keeps it.

## 6. Contexts

`register-context` and `context.register` take at least one of these fields:

```json
{"version": 1,
 "projectPages": [{"requestedCursor": null, "page": {"projects": [{"id": "P1", "title": "Sample", "workspaceRoot": "/sample/repo", "archivedAt": null, "deletedAt": null}], "nextCursor": null}}],
 "threads": [{"threadId": "sample-thread", "projectId": "P1", "checkout": "/sample/repo"}]}
```

`projectPages` is a complete page chain of `t3_project_list`. `threads` has at most 200 entries, and `projectId` may be null. A path must be inside a Git checkout. The reply has `repositories` (`[{repositoryId, name}]`) and `skipped` (`[{projectId, threadId, reason}]` with the reason `not_a_checkout` or `unreadable`). A skipped row was not admitted, although the outcome is `registered`. Registered contexts survive a restart. Each repository keeps the 100 checkouts that were registered last, and registering a known checkout again counts. Repositories in the Kerrigan state are admitted too. HTTP never adds a repository.

| Route | Content |
|---|---|
| `GET /v1/contexts` | The envelope is `missing` while no repository is admitted. `data.repositories`: `[{repositoryId, name, status, checkouts}]` with `status` `ok` or `missing`, and `checkouts` `[{checkoutId, name, branch, projects: [{projectId, title}], threads: [threadId]}]` |
| `POST /v1/contexts` | Body `{version, instanceId, checkoutId, threadId, catalog, runs}`. At least one of `catalog` and `runs` is needed, and `threadId` for `runs` |

`catalog` is the result of `orchestrator_capabilities` with `providers`. `runs` is `recentRuns` of one `t3_thread_read`: unique `runId` and `ordinal`, a `status`, at most 200. The thread must be known. The answer has `data.catalog` and `data.runs`, each `{expiresInSeconds}` or null. A catalog lasts 5 minutes and runs 60 seconds. They are kept in memory and are never proof of a user decision. A write that needs them is refused with `facts_missing` or `facts_expired`.

A thread is **known** for a checkout if it is registered there, or if a group of its repository records it as lead or Dispatcher. Every other `threadId` in a request is `unknown_context`, as is an unknown `checkoutId` or `repositoryId`.

`repositoryId`, `checkoutId` and session handles are opaque and belong to one instance. After a restart the client reads them again. No request field over HTTP is used as a path.

## 7. Health, consumer and operations

| Route | Content |
|---|---|
| `GET /v1/health` | `data.service` as in section 1 and `data.capability` as in section 8. Needs no lease and renews nothing |
| `POST /v1/consumer` | Body `{version, instanceId, consumerId}`. The hello of the renderer, repeated every 15 seconds. The ID must belong to the lease, else `consumer_mismatch`. `data` is `{helloExpiresInSeconds: 45, capability}` |
| `GET /v1/operations/{id}` | Section 5 |

## 8. Capability

```json
{"mode": "fallback", "reason": "frontend_not_configured", "contractVersion": 1,
 "t3": {"version": "0.1.17", "source": "runtime", "supported": true, "minimum": "0.1.17", "installedVersion": null},
 "frontend": {"configured": false, "kind": null},
 "connection": {"lease": false, "hello": false},
 "fallback": {"hub": {"kind": "chat", "skill": "t3-kerrigan"}, "groups": {"kind": "chat", "skill": "t3-branch-coordinator"},
              "audit": {"kind": "panel", "skill": "t3-autonomous-mode"}, "retry": {"kind": "panel", "skill": "t3-retry"},
              "models": {"kind": "panel", "skill": "t3-model-settings"}}}
```

`mode` is `embedded` or `fallback`. The first match gives the reason:

| Observation | `reason` |
|---|---|
| `userdata/server-runtime.json` missing, unreadable, without a live process, or older than the process that has its `pid` now | `runtime_unknown` |
| `serverVersion` is not SemVer | `version_unknown` |
| `serverVersion` is below `0.1.17`. A pre-release such as `0.1.17-beta.1` is below it, build metadata is ignored | `version_unsupported` |
| `userdata/desktop-settings.json` unreadable, or `customFrontend` is neither `{directory}` nor `{server, publicKey}` | `frontend_unknown` |
| `customFrontend` absent or null, or the settings file absent | `frontend_not_configured` |
| A live lease for this source and contract, and a hello of the same consumer within 45 seconds | `connected`, the only one with `mode: embedded` |
| A live lease with another contract version | `contract_mismatch` |
| A readable frontend directory whose `yoyo-frontend.json` is missing or has an `appId` other than `yoyo-t3-frontend` | `other_frontend` |
| No service is running | `service_unavailable` |
| A lease of this instance has expired or was revoked and none is live, or the hello of a live lease has expired | `connection_expired` |
| Anything else, including every development server | `consumer_not_connected` |

`t3.version` is null when it is unknown. `frontend.kind` is `directory`, `server` or null. `installedVersion` comes from a bounded `t3 --version`, only on the command line, and decides nothing. The detection starts no service, writes nothing and ends within 3 seconds.

## 9. Modules

| Module | `missing` | `empty` | `partial` | `damaged` |
|---|---|---|---|---|
| Hub | No state yet | Registered, nothing open and nothing handled today | A group of an item cannot be read | The state is damaged |
| Groups | No repository is admitted | No group | A record of one repository cannot be read | Nothing can be read |
| Audit | | No session and no rule | A session, the rules, a receipt or a usage record cannot be read | |
| Retry | | No snapshot, combo or session | A candidate's files cannot be read | The store is damaged |
| Models | | | The strategy file cannot be read (`policy.status`) | The settings file is damaged |

Everything else is `ok`. In `problems`, `scope` is a handle, a session or group ID, or a field name of the module, and `code` is `damaged`, `unreadable` or `busy`.

### 9.1 Hub

`GET /v1/hub`. A missing, retired or damaged hub still returns `data.groupDecisions`.

| Field | Content |
|---|---|
| `registration` | `{status: "never" \| "active" \| "retired", threadId, link, epoch}` |
| `bus` | `[{repository, project, groupId, branch, stream, link, open}]`, `open` is the number of open items |
| `active` | The first entry of the open items without a sent answer, or null |
| `queue`, `claimed`, `info` | Items. `queue` has the other open items by generation and number |
| `requests` | `[{label, version, state, outcome, prompt, offers: [text], target, link, line, continuation}]`. `continuation` is `choose`, `branch`, `resume` or null. Null offers only `chat.link`. `choose` takes a branch too, except after the outcome `ambiguous` |
| `today` | `[{label, kind, reason, endedAt, summary, link}]` of items, replies and requests that ended today in local time |
| `historyComplete` | False if older records of today were removed |
| `groupDecisions` | `[{repository, groupId, taskId, decisionId, options, recommendation, link}]`, only without an active hub |

An item is `{label, version, rev, state, kind, event, repository, project, groupId, branch, stream, link, summary, options, recommendation, links, strict, listed, interaction, pendingReply, createdAt}`. `version` is `N:R`, or `G-N:R` after a recovery. `pendingReply` is `{replyId}` or null. `listed` is only a hint that the hub has shown the item.

`interaction` is `{mode: "answer" | "chat", reason}`. A blocker with `pendingDecision` is `chat` with `human_blocker`. An item whose source ID starts with `chat-only:` is `chat` with `marked`. A blocker without options is `chat` with `unclear`. Everything else is `answer` with null.

`POST /v1/hub/action`. `item` and `request` take the `label` or the `version` of the row. `expected` is its `version`.

| Action | `target` | `params` | Result |
|---|---|---|---|
| `reply.prepare` | `{item}` | `{option}` or `{text}` | Confirmation, for strict items only |
| `reply.instruction` | `{item}` | `{option}` or `{text}`, and `confirmation` for a strict item | `compose` |
| `show.instruction` | `{item}` or `{request}` | | `compose` |
| `request.instruction` | `{}` or `{checkoutId, projectId}` | `{text}` | `compose` |
| `continue.instruction` | `{request}` | `{choose}`, `{branch}`, `{branch, stream}` or `{}` | `compose` |
| `enable.instruction` | `{}` | | `newThread` with `/t3-kerrigan` |
| `chat.link` | `{item}`, `{request}` or `{}` for the hub | | `openThread` |

`expected` is left out for `request.instruction`, `enable.instruction` and `chat.link`. `confirmation` is a field of the body beside `params`. An outdated version is `state_changed` with the current item in `data.current`. An answer to a `chat` item is `chat_only`, and an answer to a strict item without a confirmation is `confirmation_required`. Text has 1 to 2,000 characters, may have line breaks, and must hold no marker of a T3 thread message. Without an active hub, only `enable.instruction` and `chat.link` with an item work. The others are `unknown_target`.

The exact texts, with sample values:

```text
Kerrigan #12 r1 [12:1, epoch 0-1] — I choose option 2.
Kerrigan #12 r1 [12:1, epoch 0-1] — My answer: Keep the existing schedule.
Kerrigan #12 r2 [12:2, epoch 0-1] — I explicitly confirm option 1.
Kerrigan #12 r2 [12:2, epoch 0-1] — I explicitly confirm this answer: Merge after the backup.
Kerrigan — Show #12 r2 [12:2, epoch 0-1] in full for my review. This is not an answer.
Kerrigan — New request for project P1: Review the onboarding flow.
Kerrigan — New request: Review the onboarding flow.
Kerrigan #13 r1 [13:1, epoch 0-1] — For my request I choose offer 2.
Kerrigan #13 r1 [13:1, epoch 0-1] — For my request use branch release/2.0.
Kerrigan #13 r1 [13:1, epoch 0-1] — For my request use branch release/2.0, line of work billing.
Kerrigan #13 r1 [13:1, epoch 0-1] — Continue my request.
```

After a recovery the label is `#1-12 r1` and the version `1-12:1`. The hub quotes the whole message.

`completion` is `{module: "hub", version, expects}` with `reply_accepted`, `item_shown`, `request_created`, `request_progress` or `hub_registered`. A reply is accepted only when its record in the hub says so.

### 9.2 Project groups

`GET /v1/groups` with the optional `repositoryId`, `groupId` and `taskId`. Pages count groups.

- `data.groups`: `[{repositoryId, repository, groupId, project, branch, stream, status, leadThreadId, link, decisions, tasks}]`, active groups first.
- `decisions`: open ones, `[{decisionId, taskId, options, recommendation, createdAt, hubItem}]`. `hubItem` is the version of the open hub item for exactly this repository, group and decision, or null.
- `tasks`: `[{taskId, workerThreadId, phase, state, reason, steps, branch, commit, runId, pr, finished, settle}]`.
- `data.focus`: `{repositoryId, groupId, taskId, decisionId}` or null, over all pages: the oldest open decision, then the lower group and task ID.

`phase` is `plan`, `implement`, `review`, `deliver` or `unknown`. `steps` has these four, each `{name, state}` with `done`, `current`, `open` or `unknown`. Direct and Standard tasks have one stage, which is `implement`, and their `plan` is `unknown` because no plan step is recorded. A task that is completed without a PR has `deliver` with the state `done`. `state` and `reason.code` are:

| `state` | `reason.code` |
|---|---|
| `needs_user` | `decision_open` |
| `waiting` | `command_queued`, `command_held`, `cleanup_requested`, `convergence_pending` |
| `running` | `worker_active` |
| `done` | `settled`, `finished` |
| `unknown` | `no_evidence`, `record_damaged` |

`reason` also has `text`, a short English sentence, or the recorded reason of a hold. Facts without a record are null or `unknown`. `pr` is `{url, state}` with `published`, `integrated` or `unknown`. `settle` is `{available, reason}`. Its reason `task_unfinished` means that the task has not ended. A task counts as finished once its completion, a publication or a completed `pr.merge` is recorded, or its record is closed, for example as rejected. The merge proof is needed in addition.

`POST /v1/groups/action`, target `{repositoryId, groupId, taskId}`:

| Action | Fields | Result |
|---|---|---|
| `settle.prepare` | | `confirmation`, `expected` (the digest) and `preview` |
| `settle.instruction` | `expected`, `confirmation` | `compose` to the lead thread |

`preview` is `{digest, headSha, workerThreadId, integration, changes, worktrees, simulators, buildOutputs}`. `integration` is `{proof}` with `ancestor` or `exact_content`. A worktree is `{path, branch, head, class, removable, disposition, changes}`, and the two last lists have `{name, removable, disposition}`. Without a proof the preparation is `integration_unproven`. Without a digest, or for an unfinished task (`task_unfinished`), it is `owner_refused` with the lead's link. Group merge approval exists only in the hub item.

```text
I confirm post-merge task.settle for group G1, task T1, worker W1, at head H1, preview D1. Recheck the same ownership and merge evidence. Stop if anything changed.
```

`H1` and `D1` stand for the full commit and the full digest. The lead runs `settle-preview --repo PATH --group G1 --task T1`, compares `digest`, `headSha` and `workerThreadId`, and only then submits `task.settle` with `payload.inputDigest`. `completion` is `{module: "groups", groupId, taskId, expects: "settled"}`.

`settle-preview` prints `{outcome: "preview", groupId, taskId, workerThreadId, headSha, digest, integration}`, where `integration` may have `proof: null` and a `reason`. `unavailable` has the reason `unknown_group`, `unknown_task`, `remote_task`, `worktree_missing`, `task_unfinished`, `cleanup_requested` (of an unfinished task) or `inputs_unreadable`.

### 9.3 Audit

`GET /v1/audit` with `checkoutId`, optional `threadId`, optional `session` (a handle) and optional `usageOffset`. With `checkoutId` it lists the sessions of that repository, without it only scoped sessions. A session handle works only with the checkout or scope that it was issued for, else `unknown_target`. The target of an action always has `checkoutId`, so there the handle of a scoped session names its scope by itself.

| Field | Content |
|---|---|
| `sessions` | `[{session, sessionId, status, archived, scoped, scopeLabel, targetBranch, groupId, enabledAt, disabledAt, patrolState}]`. `session` is the handle. `patrolState` is `active` or `idle_paused`, the state of the hourly patrol. Scoped sessions of `--scope` are independent of a repository. `archived` means that only the archive still has the session |
| `selected` | Null, or `{session, categories, pendingDecisions, refusedWaivers, schedule, receipts}`. `receipts` is `ok` or `damaged` |
| `categories` | `[{category, label, eligible, ineligibleReason, confirmed, rule, decisions, revision}]` as in the audit panel, with `decisions[].correctionPrompt` |
| `rules` | `{status, digest, items}` |
| `usage` | `{status, total, offset, limit, items, unreadable}` |
| `patrols` | `[{sessionId, …}]`, newest first, at most 100 |
| `scope` | `{threadId, threadScope, role}` as in section 9.5, null without `threadId` |

`POST /v1/audit/action`. The target always has `checkoutId`, `threadId` and `threadScope`.

| Action | More in `target` | `params` | `expected` |
|---|---|---|---|
| `confirm` | `session` | `{category, decisions: [{id, digest}]}` | `revision` of the category |
| `rule.create` | `session` | `{category, scope, decisions: [{id, digest}]}` | `rules.digest` |
| `rule.move` | | `{category, from, to}` | `rules.digest` |
| `rule.revoke` | | `{category, scope}` | `rules.digest` |

`scope`, `from` and `to` are `project` or `global`. `decisions` are exactly the displayed ones. A changed category refuses the confirmation and the rule with `state_changed`. A scoped session takes no rule (`owner_refused`).

### 9.4 Retry

`GET /v1/retry` with `checkoutId`, `threadId`, and optionally `sessionId` and `candidateId` for the files of one candidate. `revision` is the state of the whole store.

| Field | Content |
|---|---|
| `facts` | `{catalog, runs}`, each `ok`, `missing` or `expired` |
| `runs` | `[{runId, ordinal, status, provider, model}]` |
| `snapshots` | `[{snapshotId, label, createdAt, sourcePoint, dirtyCount, note, inUse}]` |
| `combos` | `[{name, routes: [{provider, model, effort}]}]` |
| `sessions` | `[{sessionId, snapshotId, createdAt, mode, role, status, outcome, blind, revealed, winnerId, candidates, adoption}]` |
| `candidates` | `[{candidateId, alias, status, elapsedMs, summary, hasWorktree, threadId, provider, model, effort, diff}]`. In a blind session without an outcome, `provider`, `model`, `effort` and `threadId` are null |
| `diff` | `{state, files, added, removed, unknown}` with the state `ok`, `none` or `unavailable`. `unknown` counts binary and unsupported files |
| `adoption` | `{state, offers, cleanup}` as below, null before an adoption |
| `files` | With `candidateId`: `[{path, change, added, removed}]`, pages count files. `added` and `removed` are null for binary files |

`POST /v1/retry/action`, target `{checkoutId, threadId}`:

| Action | `params` | `expected` |
|---|---|---|
| `snapshot.create` | `{anchor, label, note, prompt}` | `revision` |
| `snapshot.rename` | `{snapshotId, label}` | `revision` |
| `snapshot.delete` | `{snapshotId}` | `revision` |
| `combo.save` | `{name, routes}` | `revision` |
| `combo.delete` | `{name}` | `revision` |
| `session.plan` | `{snapshotId}` or `{anchor}`, with `{candidates, mode, blind, prompt, originPrompt, replacePrompt}` | `revision` |
| `session.close` | `{sessionId, outcome, winnerId}` | `revision` |
| `adopt.prepare` | `{kind, sessionId, winnerId, keepOthers}` | |
| `adopt.confirm` | the same `params`, with `confirmation` | `expected` of the preparation |

- `anchor` is `{type: "latest_stable"}`, `{type: "run", runId}` or `{type: "checkpoint", checkpointId}`. The first two need fresh runs. `mode` is `worktree` (default) or `readonly`. `candidates` need a fresh catalog. Optional texts default to `""` and flags to false.
- `session.close` ends a session without an adoption, with the outcome `selected` (with `winnerId`), `all_rejected` or `cancelled`. It removes no worktree.
- `result` has `snapshotId`, `sessionId` or `name`. `session.plan` also returns `result.instruction`, a `compose` to the thread with `Run /t3-retry for existing session S1. Dispatch its pending candidates only. Do not create another session.` The bridge starts no model.

**Adoption.** `kind` is `adopt`, `resume`, `cancel`, `finalize`, `abandon` or `cleanup`. `winnerId` and `keepOthers` are given for `adopt` and left out otherwise. A left out `keepOthers` counts as true. The preview is `{kind, sessionId, winnerId, alias, resultSha, backupId, candidateEdited, keepOthers, others, files, added, removed, destination: {branch, head, dirtyCount}}`. For `resume`, `finalize` and `abandon` it shows the pinned result. `candidateEdited` means that later edits of the candidate, staged ones included, are not part of the adoption. It is null if the candidate's folder is gone or cannot be read. A folder that exists and cannot be read stops `adopt` and `resume`, and a missing one stops `adopt`. `adopt` is also `owner_refused` if the candidate has edits outside its sparse checkout or in files marked skip-worktree, because the retry store does not save them. The confirmation checks this again before the first write. It is `state_changed` if Git would now save other content from the same files, for example after a change of `core.autocrlf`, of an attributes file in any place or of a filter program. A filter program that gives another result each time therefore stops every `adopt`. `destination.head` is null in a repository without a commit.

Reads and preparations leave the repository, its index and its objects unchanged. When the index hides edits behind assume-unchanged marks, is missing, lacks a file of the compared commit, or belongs to the candidate or the checkout of an `adopt`, they use a private copy of it in the system's temporary folder. The copy is removed at once. Only a kill can leave it behind, with file names and object IDs but no file contents.

`adoption.state`, the same in `operation.result.state`:

| Owner record | `operation.state` | `state` | `offers` |
|---|---|---|---|
| Neither pending nor resolved | `failed` | `unchanged` | `adopt` |
| Pending, `writeStarted` is false | `interrupted` | `resumable` | `resume`, `cancel` |
| Pending, `writeStarted` is true or missing | `uncertain` | `uncertain` | `finalize`, `abandon` |
| Resolved with the outcome, winner and backup of this operation | `completed` | `adopted` | `cleanup` if one was requested and is unfinished |
| Resolved otherwise | `failed` | `ended_otherwise` | none, `result.outcome` has the real one |

`cleanup` is `{state, cleaned, retained}` with `not_requested`, `complete` or `incomplete`. It is reported apart from the adoption. The bridge never removes a worktree itself. With `keepOthers: false`, the retry store saves every other result and then removes its worktree. A changed or unreadable directory is retained. If the owner refuses `abandon` because the change has already landed, the result is `owner_refused` and the state stays `uncertain`.

`operation.result` also has `sessionId`, `winnerId`, `preAdoptRef`, `adoptedAt` and `cleanup`.

### 9.5 Models

`GET /v1/models` with `checkoutId`, optional `threadId` and `taskId`. `revision` is the state of the model settings.

| Field | Content |
|---|---|
| `scope` | `{threadId, threadScope, role}`. `role` is `none`, `lead` or `dispatcher`. `threadScope` is the group's scope ID for a lead or Dispatcher, else the thread ID |
| `catalogStatus`, `catalog` | `ok`, `missing` or `expired`, and `[{provider, model, label, efforts, defaultEffort, access}]` |
| `layers` | `{global, project, thread, task}`, each `{ROLE: route or [route]}` |
| `effective` | `{ROLE: {value, origin, managed, available}}` for all 15 roles. `origin` is a layer, `plugin` (the project's own plan or review settings) or `default`. `managed` means that a profile sets it. `available` is null without a catalog |
| `presets` | `{name: roles}` |
| `policy` | `{status, revision, layers, effective}` with `uiDesign` and `uiDesignPrompt` |

A route is `{provider, model, effort}`.

`POST /v1/models/action`, target `{checkoutId, threadId, threadScope, taskId}`. `threadId` and `taskId` may be null.

| Action | `params` | `expected` |
|---|---|---|
| `save` | `{scope, roles}`, optionally with `uiDesign: {mode, prompt, expected}` | `revision` |
| `preset.save` | `{name, roles}` | `revision` |
| `preset.delete` | `{name}` | `revision` |
| `uiDesign.save` | `{scope, mode, prompt}` | `policy.revision` |

- `roles` is the full layer. A missing role is inherited. `mode` is `dual-model`, `external-handoff` or null for inherited.
- `save` and `preset.save` need a fresh catalog. `preset.delete` and `uiDesign.save` do not.
- `result` is `{revision}` for one store. `save` with `uiDesign` has `result.parts`: `{models, uiDesign}`, each `{state, revision, error}`. A conflict in one part keeps the other. The operation is `completed` if at least one part was saved.
- These writes and the audit writes hold the lock of the project groups. If the thread has another scope than `threadScope`, the answer is `scope_changed`. A Dispatcher thread is refused with `dispatcher_context`, and damaged group records with `records_damaged`.

## 10. For the companion frontend

1. The user opens the embedded view. The helper runs `start`, reads `discovery.json`, checks the instance over the control socket and issues a lease.
2. The renderer gets address, instance, bearer and lease over the helper's own channel, keeps them in memory and sends its hello.
3. The helper renews the lease every 15 seconds while the renderer answers with its key. It revokes the lease when the renderer closes or is replaced.
4. After a lost connection the renderer drops the bearer and asks the helper again about every 30 seconds. The pairing lasts as long as the renderer session. A replaced renderer needs a new approval.
5. The frontend directory has `yoyo-frontend.json` with `{"appId": "yoyo-t3-frontend"}`. It can only rule out another frontend and proves no connection.

The bridge assumes that other processes of the same account are trusted, as all of the workflow does.
