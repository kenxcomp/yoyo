# Design: sidebar isolation and environment-port panels

## 1. Outcome and scope

Phase A has two independent parts:

1. All three local panels work through T3 Code's `environment-port` preview target. The loopback security floor stays in place.
2. Coordinators are pinned at top level. Dispatchers and Workers move to one shared background group. Idle Dispatchers settle themselves, and Workers are archived after verified cleanup. A repeatable tidy flow organizes existing threads.

There is no Phase B hub, new HTML UI, group-state migration, receipt change or persistent sidebar registry.

Paths below are relative to `plugins/t3-workflow/` unless they start elsewhere.

## Invariants

- **I-1 Loopback only.** Both servers bind only to `127.0.0.1`.
- **I-2 Exact request origin.** Each request has exactly one `Host`: `127.0.0.1:<port>` or `localhost:<port>`. A write has exactly one `Origin`, equal to `http://` plus that request's Host.
- **I-3 Request-local match.** The matched Host is never stored on the server.
- **I-4 One security owner.** `webpanel/loopback.py` owns Host and Origin checks, response headers, URL and target validation, and launch.
- **I-5 No token disclosure.** Validation errors never include the launch payload or token.
- **I-6 One group definition.** The background group ID appears once in plugin source, in `sidebar/layout.py`.
- **I-7 Read-only sidebar helper.** It writes no files, takes no lock and calls no host tool. It never swallows a read error.
- **I-8 Durable state first.** No sidebar call comes between a launch and its durable bind. Placement can resume after any interruption from the records and one listing, with no evidence kept in a turn.
- **I-9 Core isolation.** `t3-flow.py` never imports `sidebar`. A sidebar failure cannot change a command status, receipt, merge decision or core exit code.
- **I-10 Archive proof.** Every archive call passes the one predicate in section 4.5: a confirmed cleanup that matches each current binding of the Worker, and a fresh host read showing that the cleanup run is still its last run. `task.status == "settled"` alone is not enough.
- **I-11 Protected roles.** This feature never archives a Coordinator or Dispatcher, and never settles a Coordinator.
- **I-12 Groups are not emptied.** Titles, group names, missing records and full membership never authorize a call. A thread leaves a group other than the background group only when a listing read just before the call shows a member that stays, or the user confirmed that group in this run and fresh complete listings show no member that the user was not told about. Archive happens only from the background group or from no group.
- **I-13 Fail closed where it matters.** Unreadable, conflicting or incomplete evidence about a thread's own repository or host state produces no archive and no settle for that thread. Damage elsewhere is reported and does not stop other repositories.
- **I-14 No contract drift.** Existing return shapes, schemas, receipts, record versions and lock order stay unchanged.
- **I-15 Tidy plans, commands authorize.** `tidy` returns work items, never host calls. Each item goes through `place`, `pin` or `archive-worker`, which check fresh evidence. One tidy run attempts to place each thread at most once and to archive it at most once.

## 2. Panel transport

### 2.1 Shared functions

Extend `webpanel/loopback.py`:

| Function | Contract |
| --- | --- |
| `Handler.matched_host()` | Returns the single Host if it is in `server.hosts`, otherwise `None` |
| `Handler.origin_matches(host)` | Requires exactly one `Origin`, equal to `"http://" + host` |
| `bind_server(handler)` | Binds `127.0.0.1:0` and sets `host`, `hosts`, `token`, `timeout` and `last_active` |
| `panel_url(value, name)` | Accepts either host, port 1 to 65535, path `/`, and a 43-character URL-safe token |
| `preview_request(url)` | Builds the locked preview object |
| `external_url(payload, name)` | Validates a legacy or target payload and returns a URL |
| `open_external_payload(stream, name)` | Decodes strict JSON, validates it and opens the browser once |
| `launch(...)` | Keeps its signature and prints `preview_request(url)` for `--t3-preview` |

`server.host` remains the canonical `127.0.0.1:<port>` because existing callers and tests use it. `server.hosts` contains both accepted forms.

The Host check runs before static files, routing and token checks. Token comparison, CSP, `no-store`, body limits, content-type rules and idle handling stay unchanged.

### 2.2 Model settings

**R1.6 decision:** `model-settings/panel.py` shares the loopback code. Its `Handler` subclasses `loopback.Handler` and overrides `_handle`.

- Keep its `/api/state` routes, 131072-byte limit, HTTP 400 for a wrong content type, exception mapping and localized errors.
- Remove its duplicate `setup`, `reply`, `panel_url`, `open_external` and launch body.
- Validate capabilities first, then call `loopback.launch(cmd, "面板", payload=caps, ...)`. The messages already match.
- Insert the resolved plugin root into `sys.path` explicitly, without relying on another module's side effect.
- Keep calls to `subprocess.Popen` and `webbrowser.open` as module attributes, because the tests patch them.

### 2.3 Launch and fallback

`serve`, plain mode and existing `--no-browser` modes still print the `127.0.0.1` URL. `--t3-preview` prints one line:

```json
{"target":{"kind":"environment-port","port":49152,"protocol":"http","path":"/#<token>"},"open":true,"reuseExistingTab":false}
```

`external_url` applies these rules:

- The payload is an object with exactly one of `url` or `target`. The existing `open` and `reuseExistingTab` fields are ignored.
- A target has exactly `kind`, `port`, `protocol` and `path`.
- `kind` is `environment-port` and `protocol` is `http`.
- `port` is an integer from 1 to 65535. Booleans, floats and strings are refused.
- `path` is `/#` plus 43 token characters.
- A valid legacy URL opens as supplied. A target opens at `http://127.0.0.1:<port>/#<token>`.
- Duplicate keys, malformed JSON and excessive nesting are refused with a fixed message.

All three `open-external` commands read stdin. The autonomous command keeps `--url` as an optional compatibility path. No fallback starts a second server.

## 3. Sidebar package

Add a separate package and CLI:

| File | Responsibility |
| --- | --- |
| `sidebar/__init__.py` | Package marker |
| `sidebar/layout.py` | Group definition and pure host-call builders |
| `sidebar/records.py` | Lock-free record reading, thread index, idle check and archive predicate |
| `sidebar/observations.py` | Validation of saved host results and computed coverage |
| `sidebar/tidy.py` | Pure planner from records and observations to ordered calls |
| `scripts/t3-sidebar.py` | JSON command line |
| `references/sidebar.md` | Agent procedure and failure handling |

The only group definition is:

```python
BACKGROUND_GROUP = {
    "id": "b7c1e0a4-5d3f-4c92-8e16-2f9a7d60c3b8",
    "name": "Background · Dispatchers & Workers",
    "icon": {"kind": "lucide", "name": "layers", "color": "gray"},
}
```

The ID must not change after release. Skills and references get it from CLI output and never repeat it.

### 3.1 Commands

| Command | Result |
| --- | --- |
| `place --thread T [--group G] [--environment E] [--listing FILE]... [--launched-by L] [CONFIRM]` | Calls that move a Dispatcher or Worker to the background group under section 5.3 |
| `stage --thread T` | A `group` call that puts a Coordinator in the background group just before it launches a Dispatcher |
| `pin --thread T [--group G] [--listing FILE]... [CONFIRM]` | Active lead: `ungroup` if section 5.3 allows it, then `pin`. Former lead, or lead of a closed group: only an `ungroup` from the background group. Without `--group`: a legacy Coordinator, section 4.1 |
| `idle --group G --dispatcher D --epoch N` | `settle`, `openWork` and any host call |
| `archive-worker --group G --task T --thread W --read FILE --listing FILE [--repo R]...` | An `archive` call, or none with a reason |
| `archive-check --thread W --before FILE --after FILE` | Only after an archive call that succeeded in this turn: an `unarchive` call, or none |
| `envelope --environment E --project P` | Reads a raw listing on stdin and prints a listing envelope for `tidy` |
| `tidy --inventory FILE... --threads FILE... [--done PLAN]... [--limit N]` | Summary, work items, groups to confirm, skipped threads and unreadable records |

`--read` takes the saved result of `t3 thread show --json` or `t3_thread_read`. `--listing` takes the saved result of `t3 thread list --json` or `t3_thread_list`. Both forms carry the same fields, so a host without the CLI uses the MCP tools, and a remote thread uses them with its `environmentId`.

`CONFIRM` is `--confirm-group ID --plan PLAN --inventory FILE...`. Section 5.3 defines what it proves. A group ID alone is a usage error.

With `--group`, `place` refuses a thread not yet recorded as that group's Dispatcher or Worker. Only `non-shared-legacy` may omit `--group`. Without it, `place` refuses a recorded Coordinator, and `pin` refuses a recorded Dispatcher or Worker.

Evidence problems exit 0 with no calls and one short note. Wrong usage exits 2.

**Open question 1:** this separate CLI delivers idle and archive decisions. Existing `t3-flow.py` output stays unchanged.

### 3.2 Record reading

`records.py` has its own reader because the existing helpers either lock or hide errors. `groups._project_v2_task` takes the task lock and swallows every exception. `drift._read_flow_readonly` reports a symlink as absent. `drift.compute_task_drift` returns nothing for tasks that are not `local-v2`.

- Read each file in `groups/`, `commands/`, `receipts/` and `t3-flow-v1/` with `ensure_private_dir` and `read_private_json`. The result is `absent`, a record or `unreadable`. Only a missing path is `absent`. A symlink, wrong owner or mode, bad JSON, wrong shape or wrong scope is `unreadable`.
- Validate groups with `validate_group_record` one file at a time. Check flow records for version, task and scope as `store.transaction` does. Load the envelope of each open command with `load_verified_frozen_command`, which checks its digest.
- Extract two pure functions in `communication/groups.py`: `overlay_v2_task(entry, record)` and `task_is_open(projected)`. `_project_v2_task` and `is_open_task` call them and behave exactly as before. The sidebar calls them with its own flow record. This keeps one definition of an open task.
- Index each thread by `(environmentId, threadId)`. In a local record, `local`, an empty value and the group's own `environment` all mean this machine. A task or cleanup intent with any other environment is remote, and every call built for it carries that `environmentId`.
- Index leads, previous leads, the `coordinator` of v1 flow records, active and retired Dispatchers, projected task Workers, `remoteThreadId`, cleanup-intent Workers and flow threads.
- `historicalExcludedWorkers` only identifies a historical Worker. It is not cleanup proof.
- An **orphan flow record** is a v1 record, or a v2 record whose group and task are not in a current group file. Bootstrapping a closed slot again leaves such files behind. An orphan has no cleanup proof, so it always blocks archive of its thread. It does not block a move and is not a role conflict.

### 3.3 Host facts used

Read from the installed host, and checked again in step 1 of section 11:

- Launching from a thread that has no sidebar group creates a new group, puts the **launching** thread in it, and adds the new thread. Launching from a grouped thread adds the new thread to that group. So a Dispatcher launch can also move the Coordinator.
- `t3_thread_read` and `t3 thread show --json` return `archived`, `settled`, `status`, `latestRunId`, `activeRunId` and `pendingRequestCount`. Lists omit archived threads. List rows carry `group`, `pinned`, `settled`, `status`, `latestRunId`, `waitingForInput` and `pendingBackgroundTasks`.
- Settle is refused while a thread runs, waits, has a user message queued or has background work. A later message clears `settled`. Archive has no such check, and archiving an archived thread is an error.
- Reading an archived thread still works. This one was not observed yet and must be confirmed.
- A thread keeps its `worktreePath` after cleanup removes the worktree. Also to be confirmed.
- Every accepted message creates a run record, even while it is queued. Archive cancels queued and preparing runs and detaches the session. Later sends are refused. The message text stays in the transcript.
- `group` with the thread's current group ID succeeds. A different ID needs `ungroup` first.

## 4. Lifecycle

### 4.1 Coordinator

1. Complete `group bootstrap`.
2. If a Dispatcher is needed, run `stage` and execute its call. Then launch, and complete `group bind-dispatcher --deliver`.
3. Save `t3 thread list --project P --json`. Run `pin` with it, then `place` for the Dispatcher.

`stage` avoids the host's launch grouping (section 3.3). A loose Coordinator enters the background group for a moment, so the new Dispatcher joins that group directly and no other group is created. If the Coordinator is already in a group, the host refuses the call and nothing changes. The new thread then joins that group, and `place` moves it out while the Coordinator stays.

The background group ID is the whole proof that a Coordinator was staged. An interruption at any point is repaired by step 3 on re-entry, or by tidy after a takeover or a close. No second launch is needed. In any other group, the Coordinator is pinned and stays, and it tells the user once that tidy can move it out.

Limits, all without effect on the core flow:

- If `stage` fails for another reason, the host may create a group that only tidy can clear after confirmation.
- If the listing is unavailable, `pin` returns only the pin, and the next entry finishes the step.
- If the turn stops after `stage`, the group is closed and another Coordinator bootstraps the same slot, no record names the first Coordinator. Tidy lists every unrecorded thread in the background group by title and makes no call for it. The user can drag it out, or that Coordinator repairs itself on its next bootstrap.

**Legacy Coordinators.** A `non-shared-legacy` Coordinator launches Workers itself, so the host would group it with its first Worker. It uses the same order: `stage`, launch, the existing v1 bind or ledger record, `place` for the Worker with `--launched-by`, then `pin` without `--group` for itself. It also runs that `pin` each time it enters legacy mode, which repairs an interrupted launch. A Coordinator that was already in a user's group stays there and is pinned.

A v1 flow record stores its `coordinator` thread ID, so tidy recognizes that Coordinator and can take it out of the background group. A legacy launch recorded only in the ledger has no such record. If that Coordinator stops after `stage` and never returns, tidy lists it by title, as in the third limit above.

Bootstrap never runs `tidy`. Never create a Coordinator wrapper.

### 4.2 Worker placement

| Transport | Durable step before `place` |
| --- | --- |
| `local-v2` | Successful `t3-flow.py bind` |
| `local-direct-legacy` | Successful `group task-state` |
| `remote-legacy` | Successful `group remote-state`; pass its environment ID |
| `non-shared-legacy` | Existing v1 bind or ledger record; omit `--group` |

Before its first launch in a turn, a Dispatcher also runs `place` for itself, so its Workers join the background group directly. This covers a Dispatcher that was started by an older version.

`place` reads the listing and returns:

| Thread's group | Calls |
| --- | --- |
| Background | None |
| None | `group` |
| Another group that section 5.3 lets it leave | `ungroup`, `group` |
| Another group otherwise | None, with a note |
| Unknown, because no listing is available | `group`, which the host refuses if the thread is in another group |

Never launch again because placement failed.

### 4.3 Dispatcher idle check

Run `idle` as the last step of every Dispatcher turn. It returns `settle: true` only for the recorded Dispatcher and epoch of an **active** group when none of these exists:

1. A command in `OPEN_COMMAND_STATUSES`.
2. An open decision.
3. A task for which `task_is_open` is true, using the reader in section 3.2.
4. On a task in any transport: `awaitingRemoteRecheck`, or a `pendingContinuationCheck` in one of the states that `drift.py` treats as live. These can remain beside a closed status.
5. A `cleanupIntent` that is not settled. `completed` counts as closed, so this check is separate.
6. A current-epoch `dispatcher.refresh` that is still `pending`, even if its delivery was acknowledged.
7. An unreadable group file, flow record, open command envelope or receipt of this group, or an unsafe `receipts/` or `t3-flow-v1/` directory.
8. A blocking result from `compute_group_drift`, which runs only after check 7 passes.

These drift codes are advisory: `worktree_probe_error`, `stop_breaker_tripped`, `stop_breaker_tripped_group` and `kenotex_completed_without_report`. New codes block by default. The check passes no Kenotex context, so it makes no Kenotex probe.

Do not use `is_pending_outbox` as the idle rule. It includes old command wakes whose command has already been claimed.

Results for specific cases:

- A Dispatcher waiting for a running Worker stays active inside the background group.
- A delivered PR with no cleanup request does not block settling.
- A stale Dispatcher or epoch returns `settle: false`.
- A closed group returns `settle: false`. A forced close can leave open commands, running Workers and unfinished convergence, and `compute_group_drift` reports nothing for closed groups.

When allowed, the Dispatcher calls `t3_thread_organize({"action":"settle"})` without `threadId`. A later message reactivates it. Rotation must not treat a settled Dispatcher as dead.

### 4.4 Worker cleanup and archive

1. Run `freeze-cleanup` as today. **If the returned `cleanupIntent.settled` is true, go to step 4.** Send nothing, bind nothing and do not settle again.
2. Keep the current send, bind, receipt, `organize_once` and host settle steps.
3. Run `settle-cleanup --confirm-organized`.
4. Archive through section 4.5.
5. Run `group complete` for `task.settle`, whatever step 4 returned.

`freeze-cleanup` already returns the persisted intent on replay, so recovery needs no new state. If the turn stops before step 5, the open command returns on the next wakeup and reaches step 4 without a send. If the Worker is already archived, `archive-worker` returns no call. If its last run is not the cleanup run, the note says so. Nothing on disk or on the host shows who archived it, so recovery never unarchives a thread. A failed archive prints one note.

### 4.5 Archive guard

The Dispatcher and tidy both archive through this procedure, one Worker at a time:

1. In one shell command, save a read of the Worker and a listing of its project, and run `archive-worker` on both.
2. If a call is returned, execute it as the next host call.
3. If that call **succeeded**, save another read and run `archive-check`. When `runCount` or `latestRunId` changed, or a run is active or a request is pending, it returns `unarchive`. Execute it and report that the last message must be sent again.

`archive-worker` can only return `archive`, and `archive-check` can only return `unarchive`. After a refused archive there is no check and no second attempt in that turn. A read that fails or lacks a field gives no call and one note.

`archive-worker` returns the archive call only when all of these hold:

**Host state**

- Environment and thread ID match, `archived` is false and `settled` is true.
- `status` is `idle`, `completed`, `interrupted`, `failed`, `cancelled` or `rolled_back`. `activeRunId` is null and `pendingRequestCount` is 0. A missing field fails.
- `latestRunId` equals the `cleanupRunId` of the named task. No one has given the Worker work since its verified cleanup.
- `worktreePath` equals the intent's `expectedWorktree`. A Worker without its own worktree stays settled.
- The listing row shows the Worker in the background group or in no group, with no pending background tasks and not waiting for input.

**Records of the Worker's own repository**

- Every group file, flow record and open command envelope is readable.
- Every task that uses the Worker has a `cleanupIntent` with `settled` true, a non-empty `cleanupRunId`, and the same task, environment and Worker as the current binding.
- Each of those tasks has status `settled`, `task_is_open` is false, and checks 4 and 5 of section 4.3 find nothing. Pending convergence wins over an old confirmation.
- No open decision belongs to any of those tasks.
- No open command of any kind names the Worker or one of those tasks. The named task's own `cleanupIntent.commandId` is exempt.
- The Worker is not a lead, previous lead or Dispatcher, and no orphan flow record binds it.

**Other repositories**

- Tidy passes the repositories it has already read with `--repo`. A readable open use, open command, open decision or conflicting role found there withholds this Worker. An unreadable one is reported and changes nothing here.

**Ownership boundary.** A Worker belongs to the repository whose task launched it and whose worktree it cleaned. The conditions above prove that from that repository and the host. They do not try to prove that no other record anywhere names the Worker, because Project Group records are per repository and no list of all of them exists. No workflow step hands an existing Worker to another repository: a Dispatcher launches a new Worker for each task. Such a reference needs a hand-written Worker ID in a group command. If that Dispatcher has already sent work, the last run is no longer the cleanup run and the Worker is not archived. If it has only queued a command, and the Worker is then archived, the later send is refused with `thread_not_sendable`, the other Dispatcher reports it, no work is lost, and `unarchive` restores the Worker. The same boundary applies with linked machines and to `remote-legacy` Workers.

**Remaining window.** The host has no conditional archive. A message accepted between the read and the archive call is cancelled by the archive. It cannot be lost silently: it leaves a new run that step 3 finds, and any later send is refused to its sender. If the turn also stops between steps 2 and 3, recovery reports the archived Worker and its newer run and leaves it for the user.

**Needs the user's approval with this plan.** Locked decision 3 requires archive after verified cleanup, and R3.3 protects pending work. This host cannot guarantee both in the two cases above. The plan archives and accepts these recoverable cases. The alternative is to leave cleaned Workers settled in the background group and never archive them automatically.

## 5. Historical tidy

### 5.1 Observations

**Open question 2:** listings go straight to private temporary files and never enter the agent's context.

| Input | Source | Envelope |
| --- | --- | --- |
| Inventory | `t3_project_list` (all pages) and `t3_environment_links` | `{environmentId, projects: [{id, workspaceRoot}], complete, linkedEnvironments: [...]}` |
| Local listing | `t3 thread list --project P --json`, piped to `envelope` | `{environmentId, projectId, complete, threads}` |
| Remote listing | `t3_thread_list` pages with `environmentId`, through the ACP bridge when it is set | Same, with one envelope for all pages |

- `envelope` sets `complete`. A CLI array is complete. MCP pages are complete only when they start at cursor 0, end with a null `nextCursor` and contain `total` distinct threads.
- The planner computes coverage: every inventoried project of every linked environment needs a complete listing. No flag claims it. The summary names each missing project or environment.
- Rows for one `(environmentId, threadId)` that differ in a field the planner uses make that thread conflicted. It gets no call and is reported.
- Repositories come from the inventory's `workspaceRoot` values, deduplicated by Git common directory. A folder outside Git holds no Project Group and is skipped. A missing path is reported. Remove the temporary files after the run.

### 5.2 Classification

**Open question 3** is answered by this table:

| Recorded role | Work item |
| --- | --- |
| Lead of an active group | Pin if needed. Leave a group only under section 5.3. If the user settled the thread, report it only |
| Active Dispatcher | Move to background. Never settle or archive |
| Retired Dispatcher, or Dispatcher of a closed group | Move only |
| Worker with an open or uncleaned task | Move only |
| Worker that passes section 4.5 | Archive item, named by the task whose `cleanupRunId` is the last run |
| Worker that passes section 4.5 except that it is in another sidebar group | Move item under section 5.3, although it is settled. A later plan offers the archive, once a listing shows it in the background group or in no group. If it may not leave, it stays and is reported |
| Worker with confirmed cleanup that fails any other condition of section 4.5 | Move if unsettled on the host, and report the reason |
| Worker with only `status: "settled"` | Move and report |
| Worker known only from `historicalExcludedWorkers` or an orphan flow record | Move if unsettled on the host. Never archive |
| Former lead, or lead of a closed group | `ungroup` if it is in the background group, which only `stage` can cause. Otherwise none |
| Coordinator known only from a v1 flow record | `pin` without `--group` if it is in the background group. Otherwise none; it pins itself when it next runs |
| Thread absent from the listings | None |
| Conflicting roles, or a `relationshipToParent` other than empty or `fork` | None; report recorded threads |
| Unrecorded thread | None. Listed by title if it is in the background group |

A thread recorded as a lead or v1 Coordinator and also as a Dispatcher or Worker has conflicting roles. An active record wins over a retired one of the same kind.

If any record in a repository is unreadable, skip that repository's threads and report it. Other repositories continue with pins and moves.

### 5.3 Leaving a sidebar group

**Open question 4:** the records say which threads belong to the workflow. They do not say who created a sidebar group. A user may have made a group that holds only workflow threads.

One rule covers every departure, in `place` and in `pin`:

| Thread's group | Rule |
| --- | --- |
| None, or background | No limit. A current or former Coordinator leaves the background group |
| Any other group, for a Dispatcher or Worker | May leave when the fresh listing shows another member that stays. A member stays if it is a recorded Coordinator or an unrecorded thread |
| Any other group, for a Coordinator, or with no member that stays | Leaves only if the user confirmed this group in this run, and the check below passes again now |

Right after a launch, the agent passes `--launched-by` with its own thread ID. If the listing shows that launcher in the same group, the launch explains the membership and the launcher counts as the member that stays. Without the flag, for example after an interruption, the normal rule applies.

A group can be confirmed only if coverage is complete and every observed member is a recorded workflow thread. The summary lists such groups by name with their members and says that these threads would leave them. It also names each other group that a Dispatcher or Worker would leave. The user confirms by group. A group with an unrelated member can never be confirmed, and its Coordinator stays pinned there.

The plan stores each such group with its environment and member IDs. A confirmation is valid only for that list. Before each departure that relies on it, the agent saves a fresh inventory and fresh envelopes for everything in it, and passes them with the plan. `place` and `pin` allow the `ungroup` only if:

- the environment matches and computed coverage is complete;
- every current member is on the plan's list for that group;
- every current member still has one recorded workflow role without conflict.

Members that already left do not matter. If any check fails, there is no `ungroup`, and the group needs a new confirmation in a later run. A departure justified by a member that stays needs only the narrower listings of section 5.4.

### 5.4 Execution

1. Run `tidy`. Show counts for pin, move and archive, the groups to confirm, and skipped threads with reasons.
2. After the user agrees, execute the items in order: Coordinators with `pin`, then Dispatchers and Workers with `place`. For each item, save fresh listings of the projects the plan names for it: the thread's own and that of one member that stays. For a group the user confirmed, use the full fresh evidence of section 5.3 instead. If `ungroup` fails, skip the item's remaining calls.
3. Save fresh envelopes and run `tidy` again with `--done` for every earlier plan of this run. It leaves out each item that those plans already contained, whether it worked or failed.
4. A plan contains archive items only when no pins or moves are left; until then it gives their count. Send each through section 4.5, then repeat step 3.
5. Stop when a plan has no items. Report each failure once.

A thread is placed at most once and archived at most once, so every round shrinks the work and the run ends. A failed call cannot hide later threads. A later run starts without `--done` and retries from fresh listings.

`--limit` defaults to 40 threads and never splits a thread's chain.

## 6. Files

| File | Change |
| --- | --- |
| `webpanel/loopback.py` | Shared checks, binding, target and fallback code |
| `model-settings/panel.py` | Shared handler and launcher; retained routes and errors |
| `retry/panel.py`, `scripts/t3-retry.py` | Shared stdin fallback |
| `scripts/t3-autonomous-panel.py` | Optional `--url`; stdin by default |
| `sidebar/*.py`, `scripts/t3-sidebar.py` | New read-only sidebar policy and CLI |
| `references/sidebar.md` | New procedure |
| `communication/groups.py` | Extract two pure functions; behavior and output unchanged |
| `scripts/install-skills.sh`, `tests/test_install.py` | Register and check new resources |
| Five named `SKILL.md` files | Short steps and reference pointers |
| `references/legacy-coordinator.md` | `stage` before launch, placement after durable recording, then `pin` |
| `references/standing-rules.md` | Update the launch shape at line 153 and section 6 |
| `README.md`, `README_CN.md` | Matching preview and sidebar notes |

In the Coordinator ACP fallback list, add `t3_project_list`, `t3_environment_links`, `t3_thread_list`, `t3_thread_group` and `t3_thread_organize`. In the Dispatcher list, add those it lacks.

No other change is expected in `communication/`, group schemas, frontend assets, `autonomous_audit/panel.py` or `scripts/t3-autonomous-state.sh`.

## 7. Tests

Write failing contract tests before implementation.

### Panels

- Run the full Host and Origin matrix over real sockets for both servers.
- Cover static, state and write requests. Refused writes must not reach the app or change settings.
- Include repeated and missing headers, wrong ports, bare `localhost`, uppercase, trailing dot, trailing space, `[::1]`, `null` Origin and wrong tokens.
- Send concurrent requests through both hostnames and confirm that each uses its own Origin.
- Check the exact target from all three launchers, then feed it to the same panel's fallback.
- Cover both legacy hosts and every refused payload type. Assert that no token appears in errors and no process starts.
- Keep localized errors, settings status codes, isolated launch and path-based loading covered.

### Sidebar

Add `tests/test_sidebar.py` and `tests/test_sidebar_tidy.py`. Drive them through `scripts/t3-sidebar.py` on real group, flow and command files written by the existing commands.

**Definition and reading**

- Validate the UUID, icon and color. Assert that the ID appears once in plugin source, excluding tests.
- Hash the Git common directory before and after every command. Run every command while another process holds the group and task locks.
- For group, flow, command and receipt files, cover a symlink, mode 0644, bad JSON and wrong scope. A missing file and a drained group with no `.lock` file still work.
- Compare `is_open_task` before and after the extraction over all task fixtures.

**Idle**

- Use one fixture for each kind of open work, including unfinished cleanup on a `completed` task, an acknowledged but unclaimed refresh, and a remote task with `awaitingRemoteRecheck` or a live continuation check beside a closed status.
- Force-close a group with a running Worker and with unfinished convergence. Both return `settle: false`.
- Prove that a stale command wake and a retained terminal run ID do not block a drained group.

**Archive**

- Refuse on each failed condition of section 4.5, one fixture each: not settled, running, waiting, a missing field, a newer run, a changed Worker or environment after confirmation, pending convergence, another open command of any kind, a tampered envelope, an orphan flow record, another role, an open decision created through `group notify`, a damaged record in its own repository, and a readable open remote binding or cleanup command in a second repository passed with `--repo`.
- Still archive with a linked environment, a damaged record in a second repository, or a project folder outside Git.
- The same thread ID in a different environment does not block.
- Interrupt after confirmation and again after the archive. Resume from `group claim` and assert no send, no second settle and a completed command.
- Between the read and the archive on the in-memory host, start a run, and separately queue a message whose run has not started. `archive-check` returns `unarchive` for both.
- Resume through `group claim` and `freeze-cleanup` after four interruptions: before any archive, after a user archived the Worker following a later run, after a refused archive, and after a successful archive. No case unarchives or sends, only the first and third can archive, and every command completes.
- Refuse when the host `worktreePath` differs from the cleaned worktree. With a hand-written cleanup in a repository that was not passed, show that the later send is refused and that `unarchive` restores the Worker.

**Tidy**

- Cover every A6 case, remote identities, conflicting rows, forks and subagents.
- A manually made group with only one Coordinator, and one with only recorded workflow threads, get no call until confirmed. A missing project or linked environment prevents confirmation.
- A bound Dispatcher alone in a manual group stays there on Coordinator re-entry. A Worker that inherits its Dispatcher's manual group is placed with `--launched-by`, and the Dispatcher stays. When the member that should stay leaves after planning, `place` returns no call.
- If a cleaned Worker is put in a user's group after planning, `archive-worker` returns no call.
- Launch on an in-memory host with the grouping rule of section 3.3. Interrupt after `stage`, after the launch and after `bind-dispatcher`, then re-enter. The Coordinator ends pinned and loose, with one launch. A Coordinator in a user's group stays there. After `stage` and a takeover, tidy takes the former lead out of the background group only, and the new lead ends pinned. After `stage`, a close and a new bootstrap of the slot, tidy lists the first Coordinator and makes no call for it.
- Start a `non-shared-legacy` launch from a loose, unpinned Coordinator, once with a v1 bind and once with only a ledger record. Interrupt after `stage`, after the launch and after the record, then re-enter. The Coordinator ends pinned and loose, the Worker ends in the background group, and there is one launch. If the Coordinator never returns, tidy repairs the v1 case and only lists the other.
- Confirm a group, then add an unrelated thread from another project, and separately a recorded thread that was not on the plan's list. Neither `pin` nor `place` returns `ungroup`. The same holds when one project listing is missing or the environment differs.
- Take a settled Worker with confirmed cleanup, alone in a manual group. Before confirmation there is no item. After confirmation it moves, the next plan archives it, and the plan after that is empty.
- Apply plans to an in-memory host, stop at every call boundary and start again. The final plan is empty.
- Make every call of the first batch fail. Later threads are still processed, each failure appears once and the run ends.

### Retired assertions

Change only assertions that reject `localhost:<port>` or expect `{"url": ...}` from `--t3-preview`. `Host: localhost` without a port must still return 403. `test_groups.py` and `test_flow.py` stay unchanged.

Run every suite listed in the repository `CLAUDE.md` on the final HEAD.

## 8. Acceptance mapping

| Criterion | Design and proof |
| --- | --- |
| Launch criterion 1; A1, A2 | Section 2; socket matrix and three launcher round trips |
| Launch criterion 2; A3 | Section 3; definition and uniqueness tests |
| Launch criterion 2; A4 | Section 4.3; on-disk idle fixtures |
| Launch criterion 2; A5 | Sections 4.4 and 4.5; confirmation and interruption tests |
| Launch criterion 2; A6 | Section 5; tidy and convergence matrix |
| Launch criterion 3; A7 | Section 7; unchanged core tests and full final run |
| R1.1–R1.6 | Sections 2.1–2.3 |
| R2.1–R2.4 | Sections 3, 3.3, 4.1 and 4.2 |
| R3.1–R3.4 | Sections 4.3 to 4.5; no core output change |
| R4.1–R4.5 | Section 5 |
| R5.1 | Separate CLI, exit-0 evidence notes and I-9 |

## 9. Compatibility and rollback

- Baseline group and flow records need no migration, and baseline code can read them after rollback.
- A running Dispatcher that has not loaded the new skill keeps its current behavior.
- New fallback commands accept old `{"url"}` data. An old fallback command cannot read the new target, so producer and skill changes ship together.
- Use separate commits for panels and sidebar behavior. Either can be reverted alone.
- Pins and groups can stay after rollback. An archived Worker needs `unarchive` before it can receive a message.
- Previous user group membership cannot be reconstructed without an earlier observation, so uncertain groups stay unchanged.

## 10. Risks

| Risk | Handling |
| --- | --- |
| A message arrives between the read and the archive call | Follow-up check restores and reports the thread. State this in the plan approval |
| A hand-written command elsewhere names an archived Worker | Its send is refused and reported; `unarchive` restores the Worker. State this in the plan approval |
| Archiving a Worker also archives its side chats | Documented. `unarchive` restores them |
| `localhost` may resolve to `::1`, where another local process could receive the page load | Document it. Binding stays unchanged, and target fallback uses `127.0.0.1` |
| The host's launch grouping or list fields change | `stage` and `place` still end in the right group. Missing evidence means no `ungroup`. Step 1 of section 11 checks the facts in section 3.3 |
| The "Thread groups" setting is off | Group calls fail with one note. Pin, settle and archive still work |
| A lasting receipt conflict may keep a Dispatcher active | Return the reason in `openWork`; do not hide the conflict |

## 11. Implementation order

1. Check every fact in section 3.3, loose-thread `ungroup` and pinning around group changes with disposable threads. If one is false, stop and return to planning.
2. Add failing panel, idle, archive and tidy contract tests.
3. Implement shared panel transport and fallback commands.
4. Move model settings to the shared handler and launcher.
5. Extract the two pure functions, then implement layout, record checks, and the `stage`, `pin`, `place` and `idle` commands. Verify new-launch placement before starting on archive and tidy.
6. Implement the archive commands, tidy planning and convergence tests.
7. Register new resources in the installer.
8. Write `references/sidebar.md`, then update skills, standing rules and both READMEs.
9. Run all required suites. Open each panel in T3's Browser and run one tidy twice.

Steps 3–4 and 5–6 can run in parallel. One owner should handle the installer and documentation.
