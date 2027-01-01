# TDD contract: cleanup targets and persistent preferences

Frozen for Red and Blue. `prd.md` gives the requirements and `design.md` the behavior, the reason table and the acceptance rows. This file
fixes the interface that the design describes in prose: commands, JSON shapes, codes and exit codes. Where only the form differs, this file
wins. Where the behavior differs, stop and report. Paths are relative to `plugins/t3-workflow/` unless they start with `.trellis/`.

`BASELINE` is `2351358c7888108bd58e5f1683ef235571d1f3c5`.

## 1. Conventions

- `target` is `worktree`, `localBranch` or `remoteBranch`, always in this order. `workflow` is `taskCleanup` or `coordinatorCleanup`.
- `digest` is `communication.contracts.digest`. All times are `YYYY-MM-DDTHH:MM:SS.mmmZ`.
- `scripts/t3-cleanup-targets.py` prints exactly one JSON line and exits 0 for every decided answer, also a refusal. Wrong usage exits 2. An
  unexpected failure exits 1 with an empty stdout and one line on stderr that names only the error type.
- `scripts/t3-policy.py` keeps its form: JSON with exit 0, or a text on stderr with exit 1 (exit 2 for wrong arguments) and an empty stdout.
- Objects have exactly the listed keys unless this file says "at least". Tests compare codes, states, records, Git facts and the texts named
  here. They never compare a `detail`.
- Both cleanup CLIs capture the caller's environment before `isolate_environment()` and use it for network Git as the design says.
- **Test hooks.** The scripts find `git`, `gh`, `t3`, `ps`, `lsof` through `PATH`, do not run with `-I`, and keep `PYTHONPATH`. Tests may put
  wrappers on `PATH` and a `sitecustomize.py` on `PYTHONPATH`. Durable records are written with `os.replace` onto their final name. Waits and
  ages use `time.sleep`, `time.monotonic` and `datetime.now`/`time.time` when they are needed. `retirement.evidence.now` stays the clock of saved
  evidence. Tests may end a process with `os._exit` or SIGKILL at any of these points.
- A hosted `origin` in tests is `ssh://git@github.com/sample/repo.git` with a `GIT_SSH_COMMAND` script that runs the requested
  `git-upload-pack` or `git-receive-pack` on the local bare repository. An `origin` that is a local path is no hosted repository and has no PRs.

## 2. Preferences

### Stored profile

`strategy.json`: `global_layer.<workflow>` and `project[<projectKey>].<workflow>`, each
`{"worktree": bool, "localBranch": bool, "remoteBranch": bool, "dontAskAgain": bool}`. The project key is `communication.state.project_key`.

### View

```json
{"revision": "<sha256>", "projectKey": "<sha256 or empty>", "status": "ok", "diagnostic": null,
 "profiles": {"taskCleanup": {"configured": {"global": {…} or null, "project": {…} or null}, "invalid": [],
              "effective": {…} or null, "source": "global", "status": "configured", "diagnostic": null},
              "coordinatorCleanup": {…}}}
```

- A profile has `status` `configured`, `not_configured` or `invalid`. `source` is the scope of the winning entry, also for an invalid one, and
  null without an entry. `effective` is null unless `configured`. `diagnostic` is `profile_invalid` for `invalid`, else null.
- `configured` holds valid values only. `invalid` lists the scopes, `global` before `project`, whose stored entry is invalid.
- A damaged document gives top-level `status: "unavailable"`, `diagnostic: "strategy_damaged"`, `revision: null`, and each profile
  `{"configured": {"global": null, "project": null}, "invalid": [], "effective": null, "source": null, "status": "unavailable",
  "diagnostic": "strategy_damaged"}`.
- The revision depends on the whole document and the project key.

### `t3-policy.py cleanup`

```
cleanup read  [--repo R] [--profile WORKFLOW]
cleanup set   --scope global|project --profile WORKFLOW --value JSON --revision REV [--repo R]
cleanup clear --scope global|project --profile WORKFLOW --revision REV [--repo R]
cleanup reset --profile WORKFLOW --revision REV [--repo R]
```

- `read` prints the view. `--profile` limits `profiles` to that key. A damaged document is still an answer with exit 0.
- A write prints the new view plus `affected`, the list of scopes: the given one, and for `reset` `["global", "project"]`, or `["global"]` outside of
  a repository. Clearing a missing entry succeeds.
- `--repo` defaults to the current folder. Outside of a repository only the global scope works. Another scope, a wrong value, a stale revision
  or a damaged document fails, and the file keeps its bytes. The stale text is `strategy changed, reload before saving`.

### Panel

- `GET /api/state` has the additional key `cleanup` with the view. Its `projectKey` is `Settings.git_project_key`, which is empty outside of Git.
- `POST /api/state` with `action: "policy"` returns its old keys plus `cleanup`, from the saved snapshot.
- `POST /api/state` with `{"action": "cleanup", "profile": WORKFLOW, "scope": "global"|"project", "value": {…} or null, "cleanupRevision": REV}`
  stores the value, or clears the entry for null. It returns `{"cleanup": view, "policy": policy projection}`. A stale revision gives HTTP 409, and any
  other refusal HTTP 400, both in the existing bilingual error form.
- `/cleanup.js` is served like the other assets. The module exports `renderCleanupCards`. Blue owns its arguments and unit tests.
- The native UI bridge keeps its response shapes.

## 3. Choice document

One form for all entries, in a file for `--choice` and `--targets`:

```json
{"version": 1, "workflow": "taskCleanup", "targets": {"worktree": true, "localBranch": true, "remoteBranch": false},
 "source": "saved", "profile": {"scope": "global", "digest": "<digest of the four-boolean object>"}, "selection": null}
```

`source` is `saved` with `profile` and `selection: null`, or `user` with `profile: null` and `selection: {"id", "digest"}`.

`payload.cleanupTargets` of `task.settle` is this object plus `identity`:

```json
{"worktreePath": "…", "taskBranch": "feat/x" or null, "expectedHeadSha": "<full SHA>", "targetRef": "refs/heads/main",
 "ignored": {"copies": ["<relative path>"], "unknown": ["<relative path>"]}}
```

`identity` is null exactly when all three targets are false.

**Refusal codes of a choice** (in `reason`, or in the text of a refused `group submit`): `choice_invalid` (shape, version, wrong workflow),
`profile_changed` (a saved choice does not equal the valid effective profile with `dontAskAgain: true`), `source_refused` (`user` with a request that is
not `user-confirmed`), `selection_unknown` (no such sealed record, or another digest), `selection_mismatch` (flags differ from the record),
`selection_subject` (record of another subject), `selection_consumed`, `identity_invalid` (shape or null rule), `identity_mismatch` (task, Worker,
worktree, `targetRef`, live branch or live `HEAD`), `task_not_local` (linked or cross-repository), `retirement_owned` (with `archiveBy: "lead"`).

## 4. `t3-cleanup-targets.py`

Run it from a checkout of the repository. The private store is `<git common dir>/t3-cleanup-targets-v1/` with `prompts/<promptId>.json`,
`selections/<selectionId>.json`, `operations/<operationId>.json` and lock files. Folders have mode 0700 and files 0600.

### `prompt`

```
prompt --workflow WORKFLOW --thread T (--group G --task ID [--task ID]... | --retirement | --worktree PATH)
```

`--group` and `--worktree` need `taskCleanup`, and `--retirement` needs `coordinatorCleanup`. Subjects are `task:<G>/<ID>`, `retirement:<T>` and
`worktree:<real path>`.

- With a valid effective profile with `dontAskAgain: true`: `{"status": "saved", "choice": {choice document}, "preference": {profile view}}`. No record
  is written.
- Otherwise `{"status": "prompt", "promptId": "cleanup-prompt-<12 hex>", "subjects": […], "labels": {"en": [4], "zh": [4]}, "text": {"en": "…",
  "zh": "…"}, "prefill": {"worktree", "localBranch", "remoteBranch", "remember"}, "destination": {"scope", "revision"}, "preference": {profile
  view}, "expiresAt": "…"}`. The labels are the options 1 to 4. `text` is the complete numbered prompt with the prompt ID, the prefill and the
  destination. `prefill` is all false without valid saved values. `destination.scope` is `project` when the project has an entry for this workflow, valid or
  not, and otherwise `global`. A damaged document gives `destination: null`, and nothing can be remembered.
- A refusal is `{"status": "refused", "reason": …}` with `subject_unknown` (no such group or task, or another worktree).

### `choose`

```
choose --prompt PROMPT_ID --thread T --answer FILE
```

FILE is one of:

```json
{"channel": "native", "promptId": "…", "threadId": "…", "question": "…", "options": ["…", 4], "selected": ["…"], "answered": true}
{"channel": "numbered", "pages": [message pages of t3_thread_read, newest first]}
```

- Success: `{"status": "sealed", "promptId", "selectionId", "targets", "remember", "choice": {choice document, source user}, "save": null or {"scope",
  "profile", "value", "revision"}}`. `save` is present when `remember` is true and a destination exists. The session then runs `t3-policy.py cleanup set`
  itself, so a failed save leaves the sealed choice valid. `value` has `dontAskAgain: true`.
- Refusal: `{"status": "refused", "promptId", "reason"}`. A refused answer seals nothing and leaves a live prompt live.
- Native: `question` contains the prompt ID, `options` equals one of the two label lists, `selected` is a subset without repetition, and it can be
  empty. `answered: false` is no answer.
- Numbered: the **prompt turn** is the last run whose assistant messages contain one of the two prompt texts as consecutive lines. Outside of these lines the
  turn has no `?` or `？` and no line that begins with a number and `.`, `)` or `、`. The reply is the first `user_message` after the turn. No other
  assistant run lies between them, and no other user message follows the reply. Its text is `0`, or numbers from 1 to 4 without repetition, separated by
  spaces, commas, `，` or `、`.

| Reason | Condition |
|---|---|
| `prompt_unknown`, `prompt_superseded`, `prompt_expired`, `prompt_answered`, `thread_mismatch` | State of the prompt record, or another thread |
| `options_mismatch` | Native: other options, or a question without the prompt ID |
| `answer_missing` | No reply yet, or `answered: false` |
| `answer_unclear` | Text or selection outside of the accepted form |
| `answer_cut`, `answer_not_human`, `answer_queued` | Truncated reply, not written by a person in the app, or queued and possibly edited |
| `answer_used` | This message has already sealed another record |
| `prompt_not_shown`, `prompt_not_alone` | No complete prompt turn, or it asks something else too |
| `answer_not_next` | Another assistant run or user message lies between prompt and reply, or a user message follows the reply |
| `answer_unreadable` | Broken pages or an unknown file form |

If several conditions hold, a test accepts any of them.

### Evidence directory

The form is that of `retirement/evidence.py`: `collection.json`, one `<request id>.json` per result, and `raw/<request id>.json` where the caller saves a
host result unchanged. A page chain is a JSON list of pages in the order of reading. Only `observe` and `collect` write the normalized files. Requests have
the keys `id, kind, environmentId, subject, tool, args, argv, for`. Kinds that this change adds:

| Kind | Subject | Producer |
|---|---|---|
| `target_origin` | `origin` | `git ls-remote --symref` by `observe` or `collect`. `tool` and `argv` are null |
| `target_pr_head`, `target_pr_base` | the branch | `argv`: `gh pr list --repo HOST/OWNER/NAME --head BRANCH --state all`, or `--base BRANCH --state open`, with `--limit 101 --json url,state,baseRefName,headRefName,headRefOid,isCrossRepository`. `tool` is null |
| `target_pr_pages` | `owner/name` | `tool: "pull_request_list"`, `args: {"state": "all", "limit": 100}`. Needed only for a branch without both usable `gh` results |
| `target_pr` | the PR URL | `tool: "pull_request_read"`, one for each listed row that has the branch as head or base |

The existing kinds `thread` and `active_children` serve the exclusive-use check: one `active_children` page of all projects, then one `thread` read for
each listed row, and a `thread` read of the Worker or invoking thread. For local threads `argv` is `t3 thread show ID --json` as today. The shape of a
`pull_request_read` result is `mcpPr` of `tests/fixtures/retirement-host.json`. A fork is proven by `isCrossRepository: true` or by a `headRepository`
text that differs from the own `owner/name`.

A request that was asked for in two `observe` or `collect` calls on one directory and is still unusable in a third is **exhausted**: it is no longer
listed as missing, and planning turns the affected rows into `keep` with `evidence_unreadable`.

### `observe`

```
observe (--group G --task ID | --group G --command C | --worktree PATH --thread T [--target-branch B] | --retirement T --action ID | --operation ID)
        --evidence DIR
```

Runs the local reads, takes over the files of `raw/`, and prints `{"collection": {…}, "written": [ids], "missing": [requests]}` like `collect`. A request
that depends on another one appears after that one is usable. It never writes the store. `--group G --task ID` and `--worktree` collect for planning, and
the other forms for execution.

### Planned rows

`plan`, `prepare` and the retirement use rows with at least:

```json
{"target": "worktree", "path": "/abs", "expectedSha": "…", "observedSha": "…", "disposition": "delete", "reason": null, "detail": "…",
 "inventory": {"copies": [], "unknown": []}}
{"target": "localBranch", "ref": "refs/heads/feat/x", "expectedSha": "…", "observedSha": "…", "disposition": "keep", "reason": "not_selected", "detail": "…"}
```

`disposition` is `delete`, `conditional` or `keep`. `reason` is null for `delete`, `ignored_files_present` for a conditional worktree, `worktree_retained`
for the conditional local branch, and a code of the reason table for `keep`. In `plan` and `prepare`, `untracked_changes` is a second reason of `conditional`: when it is
the only finding against a selected target, alone or with unknown ignored files, each target that it retains is `conditional`. In a retirement such a row is `keep`. A conditional worktree does not change the remote row. A `null` SHA means that it
was not observed. A detached worktree has `ref: null` rows with `not_selected`. Conditions of steps that lie in the future (cleanup, settlement, archive) are no
planning result.

### `plan`

```
plan --group G --task ID --choice FILE --evidence DIR
```

Read-only. `{"status": "planned", "rows": [3], "cleanupTargets": {payload field} or null, "evidenceNeeded": []}`, or `{"status": "evidence_needed", "rows": [],
"cleanupTargets": null, "evidenceNeeded": [requests]}`, or `{"status": "refused", "reason": code}`. A linked or cross-repository task has `cleanupTargets: null`
and three rows `keep`, `linked_machine`.

### `prepare`

```
prepare --worktree PATH --thread T --choice FILE --evidence DIR [--target-branch B]
```

For the standalone lane, before the internal cleanup. Answers `evidence_needed` and `refused` have the form of `plan` without `cleanupTargets`. Success is
`{"status": "prepared", "operationId": "…", "rows": [3], "mainRoot": "…", "argv": ["python3", "-B", "<absolute script>", "run", "--operation", ID,
"--evidence", "{evidence}"], "evidenceNeeded": [the host reads for execution]}`. The operation and the consumption of a selection record are durable then, and nothing
else has changed. The target branch comes from the workflow state, and `--target-branch` is only for a worktree without one. Without either, all rows are `keep`
with `ownership_unproven`. A worktree of an unsettled group task or of a Worker of an active retirement, or an unreadable record of either, gives three `keep` rows with
`owned_by_workflow`. A new `prepare` for the worktree replaces an operation that has attempted nothing. After an attempt it is refused with `operation_open`
and the key `operationId`.

The `thread` reads of the standalone lane include the lead of every active group of the repository, in `observe --worktree`, `prepare` and, while the worktree is there,
execution. Without a usable answer all targets are retained with `evidence_unreadable`. A deleted lead or one without a worktree path protects nothing, and one inside
the worktree gives `protected_checkout`. If the invoking thread is such a lead, this holds without a further read.

```
audited --operation ID
```

Records durably that the internal cleanup and its final audit have ended, inside or outside of the worktree. The answer is `{"status": "audited", "operationId": ID}`, also for a
repetition. It is `refused` with `operation_unknown` (no such open standalone operation), `operation_damaged`, `retirement_operation` or `subject_unknown` (the bound worktree or its
registration is gone), and `busy` like `run` while a run has the claim. A new `prepare` starts without the record.

### `run` and `resume`

```
run --group G --command C --evidence DIR          settlement
run --operation ID --evidence DIR                 standalone
run --retirement T --action ID --evidence DIR     retirement
resume --operation ID --evidence DIR              open settlement or standalone operation
```

| Answer | Meaning |
|---|---|
| `{"status": "finished", "operationId", "rows": [3], "report": ["one text per row"]}` | Each row is terminal. The same command again returns the same rows and changes nothing |
| `{"status": "evidence_needed", "operationId", "rows": [3], "evidenceNeeded": [requests]}` | No terminal row was written in this run for the affected targets |
| `{"status": "busy", "operationId", "reason"}` | `operation_running`, `overlapping_operation`, or `liveness_unknown` |
| `{"status": "no_targets", "operationId": null, "rows": []}` | The settle command has no `cleanupTargets`, or it is owned by a retirement |
| `{"status": "refused", "operationId": null or ID, "reason"}` | `inside_target` (started inside the target worktree), `operation_unknown`, `operation_damaged`, `command_unknown`, `action_not_outstanding`, `retirement_operation` (`resume` of a retirement), `audit_not_recorded` (`run` or `resume` of a standalone operation without `audited`, with a selection, while its worktree is there without a workflow state or with the stage `cleaned-up`, which an earlier cleanup can have left. Any other stage gives `cleanup_unfinished` rows) |

Execution rows have at least `target`, `path` or `ref`, `expectedSha`, `observedSha`, `status`, `reason`, `detail`, `attribution`. `status` is `pending`, `deleted`,
`skipped` or `retained`. `attribution` is `executor` for `deleted`, `unknown` for a target that disappeared after an attempt without a recorded success, and otherwise
null. `reason` is null only for `pending` and `deleted`. `operationId` is `ct-<32 hex>` and stable for the same settlement envelope, confirmation and Worker, or
prepared invocation.

- A settlement needs a settled cleanup intent of exactly this command, else the rows are `cleanup_unfinished`. A fresh thread read must show the archive, and
  `sidebar.archive.worker_failures` may return only `already_archived` and `thread_not_listed`, else `archive_unproven`.
- An empty choice finishes at once with three `retained`, `not_selected` rows and needs no evidence.
- **Counting.** A run counts the collection ID of its directory when a needed host fact is missing or unusable there. The same ID counts once. A run without
  `collection.json` counts nothing. The second counted collection without usable evidence gives `retained`, `evidence_unreadable`.
- `worktree_in_use` names each process as `<pid> <program>` in `detail`.
- The remote row says in `detail` after a deletion that `git fetch --prune` removes a stale tracking ref. A target tip that is not readable locally names `git
  fetch`.
- Order of the durable records for one target: `attempting` is on disk before the Git mutation starts, and the terminal row before the next target
  starts. The journal has at least `operationId`, `state` (`open` or `finished`), `entry` (`settlement`, `standalone`, `retirement`) and `targets`, a list of rows with
  at least `target`, `status`, where an attempted row has `status: "attempting"`. Answers show such a row as `pending`.
- Exact Git mutations are those of the design. Tests may match `worktree remove`, `update-ref --no-deref -d` and `push … --force-with-lease=` in a `git` wrapper.

## 5. Retirement

- `scope`, `collect`, `preflight` and `confirm` accept `--targets FILE` (a choice document for `coordinatorCleanup`). `next`, `status` and `check-inputs` do not.
- Without the option every answer, digest, ledger field and text is that of `BASELINE`.
- With a refused choice, `scope` has `status: "refused"` and `collect` returns its empty answer, `preflight` has `verdict: "refused"`, and `confirm` is not confirmed. The
  code is in `reasons`.
- `scope --targets` lists the requests of section 4 with `for: ["preflight", "confirm"]`. `collect` produces them. They include a `thread` read of the lead of every other active
  group, as in the standalone lane, and so does the evidence of the step. Without a usable answer the targets are kept with `evidence_unreadable`.
- `preflight` has the additional top-level key `evidenceNeeded`. While it is not empty, `verdict` is `blocked` with the reason `evidence_missing`. `confirm` then returns
  `evidence_missing`.
- `dryRun.targets` lists the `delete` and `conditional` rows: the planned row plus `worker` (the Worker subject) and `text`. A `keep` row is in `dryRun.stays` as
  `{"kind": "cleanup_target", "subject": path or ref, "reason": code, "worker", "target", "text"}`, and the two old `stays` rows for the worktree and branch of a Worker do not
  appear. So each Worker has exactly three target rows. If the ref is unknown, the subject is the Worker.
- Each `text` contains the path or ref, the outcome (`delete`, `conditional` or `keep`), the reason, and the expected SHA where known. Each is one `mustInclude` entry. Each
  path of an inventory is, as an absolute path, contained in a `mustInclude` entry of its own.
- `ledger.plan` gets the additional key `targets` with `choice` and `rows`. The top-level ledger fields stay.
- The step is `{"phase": "A", "step": "reclaim-targets", "subject": <Worker thread ID>}`, directly after `archive-worker` of the Worker, or at its place when the Worker is archived
  already. Its action has `kind: "command"`, `files: {}` and `argv` = `["python3", "-B", "<absolute script>", "run", "--retirement", T, "--action", <the action's own id>,
  "--evidence", "{evidence}"]`. The caller replaces `{evidence}` with a directory that it filled with `observe --retirement T --action ID`.
- After `finished` the caller calls `next --result ok`. An action without a finished operation follows the transition table of the design. A living executor gives `wait` with
  `cleanup_running`. A retained row with `void` gives `halt`, `confirmation_void`, with `{"subject": Worker subject, "field": reason code}` in `changes`.
- The final summary action has `summary.targets` with one row per Worker and target: `worker`, `target`, `path` or `ref`, `status`, `reason`, `attribution`, `text`. Each `text` has the outcome and the
  reason, and is in `mustInclude`.
- A user selection of a retirement can serve every confirmation of the same Coordinator thread. No retirement command writes the store of section 4.
- After an operation that removed only the worktree, or that ended as in the design's section "Targets that are absent before the confirmation", the worktree row is `keep`,
  `already_absent`, with `attribution` `executor` or `unknown`.

## 6. Test IDs

IDs are `<module>.<class>.<method>`. Red owns the names of the classes and methods and reports the final list. One method covers its scenario group with subtests. Every
scenario of `design.md` (rows AC1 to AC6) and of `implement.md` section 4 (D1 to D16) needs a named test. A docstring or comment names the guard (`D7`). Behavior that must
stay the same is reported apart as preserved, and passes before and after.

`tests/test_cleanup_frozen.py` belongs to the Host. It is green before and after.

## 7. File ownership

Host only: this file, `tests/test_cleanup_frozen.py`, `.trellis/`. A gap in this contract is reported and not worked around.

Red: `tests/cleanup_targets_support.py`, `tests/test_cleanup_preferences.py`, `tests/test_cleanup_policy_cli.py`, `tests/test_cleanup_panel.py`,
`tests/test_cleanup_targets_executor.py`, `tests/test_cleanup_targets_mutations.py`, `tests/test_cleanup_targets_recovery.py`, `tests/test_cleanup_targets_evidence.py`,
`tests/test_retirement_targets.py`, `tests/test_retirement_targets_flow.py`, `tests/test_cleanup_targets_choice.py`, `tests/test_cleanup_targets_settlement.py`,
`tests/test_cleanup_targets_standalone.py`, `tests/test_cleanup_targets_documents.py`.

Blue: everything else that `implement.md` names, including `references/cleanup-targets.md`, the one new reference with the commands and answers for agents. The four
skills and the other references link to it and do not repeat it. Existing tests stay unchanged except `model-settings/test_settings.py`, `model-settings/test_i18n.mjs` and
`tests/test_install.py`. If another existing test has to change, stop and report it.
