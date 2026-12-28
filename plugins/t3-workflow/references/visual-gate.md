# Visual fidelity gate before publication

Use this reference for a task that builds a screen from a locked design. An independent Judge compares captures of the real app with the design. Without a fresh PASS or an approved waiver, the task cannot complete, publish, push or merge. `scripts/t3-visual-gate.py` records the evidence and answers whether the gate is open. All other tasks are unaffected.

- The flow record holds the requirement. No workflow state, stage or missing section lifts it.
- The code computes each verdict from the stored reply of the Judge. Nobody enters a verdict.
- A verdict belongs to one contract, one set of captures and one state of the UI files. Another commit with the same UI files keeps it.
- There is no switch that disables the gate and no pixel comparison.

## 1. When a task is gated

A new launch is gated when `uiMockupRef` is not blank, or when `uiConstraints` contains the token `VISUAL_GATE=required`, separated by commas or spaces. Add the token for an approved design that has no mockup reference. Tasks that were launched, queued or initialized before this version stay ungated.

A gated `task.launch` of a Project Group needs `transportMode: "local-v2"`. `group submit` refuses the three other modes with `visual_gate_transport`. It refuses a late activation with the same code when the task was launched with another mode or is unknown.

A local `uiMockupRef` is one absolute path: the approved file, or the folder that holds all approved files. `group submit`, or `prepare` without a group, refuses an absolute path that does not exist, and so also a list or a `#fragment`, with `visual_gate_mockup`. A URL and a relative reference are not checked at launch.

The marker `<git-dir>/t3-visual-gate.json` shows that a worktree belongs to a gated task:

```json
{"v": 1, "owner": "/abs/host-worktree", "branch": "feat/x", "coordinator": "…", "task": "…"}
```

`coordinator` and `task` are empty for a task without a flow record. Never edit or delete the marker. The first command of a gated Worker is `t3-visual-gate.py status`. If it reports `marker_missing`, the Dispatcher has not bound the task yet: repeat it.

The gate ends for a worktree when the task has ended **and** another branch is checked out there. A task has ended when its last accepted event is `task.completed`, when its stage is `completed` or `cleaned-up`, or after `reset`. That release holds until the next `init` or binding: an archive of an earlier state never ends the current task. The old branch stays gated. A detached HEAD is not another branch.

### Late activation

A Coordinator can activate the gate while a stage is held by `decision.required`, `blocked` or `failed`:

1. Submit `task.steer` or `task.resolve` with the payload `{"visualGate": "required"}`.
2. The Dispatcher runs `prepare --resolution FILE --visual-gate`. Without a group, the Coordinator uses the same flag directly.

`prepare` refuses with an error that starts with one of these codes, and activates nothing:

| Code | Meaning |
|---|---|
| `visual_gate_payload_required` | The flag was used, but the command does not have exactly this payload |
| `visual_gate_flag_required` | The command has the payload, but the flag is missing |
| `visual_gate_stage` | The live stage still belongs to the preceding stage, or this is not a resolution |
| `visual_gate_worktree` | A registered worktree cannot be marked, or the state is unreadable. The text names the path |

There is no command that deactivates the gate.

## 2. Commands

Run `python3 -B <plugin>/scripts/t3-visual-gate.py COMMAND` in the task worktree. Each command prints one JSON object on one line with a boolean `ok`.

| Exit | Meaning |
|---|---|
| 0 | `ok: true` |
| 1 | `ok: false`. The command refused, or the gate is closed. The object has `reason`, `message` and `next` |
| 2 | Wrong usage or an unexpected error. stdout is empty, and stderr has one line that starts with `t3-visual-gate:` |

```text
status [--repo]
contract (--plan PATH | --file ABSOLUTE) --design PATH [--design PATH]...
capture --file FILE
judge-start (--batch ID | --drop)
record-run --task TASK_ID --reply FILE
check [--commit SHA] [--phase plan|publish] [--text]
waiver-request --file FILE
waiver-show --coordinator ID --task ID
push --remote NAME --commit SHA --branch BRANCH [--force-with-lease "<ref>:<sha>"]
```

The order is `contract`, `capture`, `judge-start`, the Judge, `record-run`, `check`, `push`. `contract`, `capture`, `judge-start` and `record-run` refuse with `gate_not_required` in an ungated worktree. When the workflow state changed at the same time they refuse with `state_conflict`: repeat the command.

`status` prints `required`, `marker` (the object or null) and the fields of `check`. It is `ok` when the worktree is gated, whatever the evidence says. Otherwise it refuses with `marker_missing`, or with the `reason` of `check`. `push` in an ungated worktree pushes without evidence.

### `check`

The result has `ok`, `status`, `reason`, `next`, `runId`, `waiverId` and `fingerprint`. Values that do not exist are null. The default is HEAD and `publish`. The phase `plan` ends after the contract. `--text` prints `visual gate <status>: <reason>; next: <next>` instead of the JSON object. The same text appears in every other refusal: as `REASON=` line of `check-stage-ready` and `verify-final-gate`, and in the errors of `t3-flow.py result`, `consume` and `t3-workflow-state.sh patch`.

| `status` | Open | `reason` |
|---|---|---|
| `not_required` | Yes | `no_marker`, `released`, `activation_uncommitted` |
| `pass` | Yes | `fresh_pass`, or `contract_ready` in the phase `plan` |
| `waived` | Yes | `waiver_covers_findings` |
| `missing` | No | `contract_missing`, `run_missing`, `captures_not_judged` |
| `stale` | No | `fingerprint_changed`, `contract_changed`, `design_changed` |
| `failed` | No | `judge_failed` |
| `invalid` | No | `marker_invalid`, `record_missing`, `record_unreadable`, `record_unbound`, `state_missing`, `state_unreadable`, `state_mismatch`, `leftover_child`, `contract_unreadable`, `capture_missing`, `capture_changed`, `reply_missing`, `reply_changed`, `evaluator_error`, `evaluator_unavailable` |

The newest recorded run decides. `captures_not_judged` means that newer captures exist than the run. `leftover_child` means that the host worktree already belongs to another task: remove this child worktree.

## 3. Contract

The contract source contains exactly one fenced block with the info string `json visual-gate`:

````markdown
```json visual-gate
{
  "platform": "desktop",
  "fixedSize": true,
  "prototypeViewport": "1280x800",
  "viewports": ["1280x800", "1800x1100"],
  "states": ["expanded", "collapsed"],
  "themes": ["light", "dark"],
  "nonUiPaths": [],
  "rules": {
    "betweenSizes": "What happens between and beyond the listed sizes",
    "largeWindow": "What the 1800x1100 window shows",
    "maxWidthOrCentering": "Maximum width or centering of the content",
    "alignmentSpacing": "Alignment and spacing at the large size"
  }
}
```
````

- `platform` is `desktop`, `mobile` or `web`. Desktop needs the viewports `1280x800` and `1800x1100`. Mobile and web need at least two different sizes, from compact to large.
- A missing `fixedSize` means `true`. Then all four rules must be non-blank. `nonUiPaths` may be left out. Every other field is required, and other fields are refused.
- A state or theme matches `[A-Za-z0-9][A-Za-z0-9._-]{0,63}`. A cell of the matrix is `<viewport>/<state>/<theme>`, for example `1800x1100/expanded/dark`. Every combination is one cell.
- `nonUiPaths` are literal directory prefixes that end with `/`.

| Task | Source |
|---|---|
| `tdd` or `single-track` with a plan in the repository | `--plan PATH`: `prd.md` or `design.md` of the task folder, or `planDocRef`. The block is read from `planCommitSha` |
| Standard, `small-direct`, a plan outside the repository, or late activation | `--file ABSOLUTE`: a file outside the checkout, bound by its SHA-256 |

A contract file cannot narrow anything: `fixedSize` is true and `nonUiPaths` is empty. Its platform is `desktop`, unless `uiConstraints` contains `VISUAL_PLATFORM=mobile` or `VISUAL_PLATFORM=web`.

`--design` names each design file. Save a local copy of a URL first. When `uiMockupRef` is a local path, each design is that path or is below it.

A later contract may add cells and may shorten `nonUiPaths`, never the opposite. After a change of the committed block, commit the plan, patch `planCommitSha`, and run `contract` again.

| `reason` | Meaning |
|---|---|
| `contract_not_allowed` | This source is not allowed for this task |
| `plan_uncommitted` | The path is not in `planCommitSha` |
| `block_missing`, `block_duplicate`, `block_invalid` | There is not exactly one valid block |
| `rule_missing` | A rule for a fixed-size design is missing or blank |
| `matrix_incomplete` | A required size, or a size, state or theme at all, is missing |
| `scope_narrowed` | The contract is narrower than allowed or than the recorded one |
| `design_invalid` | A design is missing, is no regular file, or is not the approved one |
| `run_pending` | A Judge run is open |

Stage 1 of a gated task records the contract before it hands over. A Standard task records it before `check-stage-ready --for stage2`.

## 4. Captures

Commit first. Store the images outside every checkout, by default below `~/.t3/scratch/visual-gate/`. Capture the window without its shadow, after all animations and loading have ended. The input file:

```json
{"captures": [{"cell": "1280x800/expanded/light", "path": "/abs/a.png",
               "settledBy": "Waited until the list stopped loading", "chromeComplete": true}]}
```

There is one PNG or JPEG for each cell. All have the viewport size of their cell at one common whole scale from 1 to 3.

| `reason` | Meaning |
|---|---|
| `contract_missing`, `run_pending` | Record the contract first, or finish the open run |
| `tree_dirty`, `head_changed` | Commit, then capture again |
| `cell_missing`, `cell_unknown` | The list does not match the matrix |
| `image_invalid` | No regular PNG or JPEG, a symlink, or a relative path |
| `image_duplicate` | Two cells use the same file or the same content |
| `image_in_checkout` | The image is in a worktree, a Git directory or another checkout |
| `image_size` | The size or the scale does not match |
| `not_settled` | `settledBy` is blank or `chromeComplete` is not true |
| `captures_already_failed` | The Judge already failed exactly these images for this contract. Fix the screen first. After a change of the contract or of a design file, the same images can be judged again |

## 5. Judge

1. Create a batch with `panel.py batch --roles UI_A`. The alternative is `CR_REVIEWER`.
2. Run `judge-start --batch ID`. It freezes the inputs and prints `nonce`, `clientRequestId`, `role`, `headSha`, `fingerprint`, `contractDigest`, `captureDigest` and `prompt`. The batch ID is the `clientRequestId`. The same call again prints the same run.
3. Send `prompt` unchanged as the task of a fresh `delegate_task` without a worktree, with that `clientRequestId` and the target of the batch. Add no opinion.
4. Register the delegate with `t3-workflow-state.sh upsert-delegate`: the role of the batch, step `visual-judge`, `hasWorktree: false`, and `headSha`. When it has finished, set `terminalState` to `completed`.
5. Save its complete final reply to a file and run `record-run --task TASK_ID --reply FILE`. The result has `verdict` (`PASS` or `FAIL`), `runId`, `findings` and `idempotent`. A recorded FAIL is `ok: true`.

The reply is one JSON object as in [visual-judge.schema.json](visual-judge.schema.json), alone or in one fenced block. It has every cell of the matrix exactly once. The verdict is `PASS` only if every dimension of every cell passes and no finding is `blocking`. Each failed dimension needs a `blocking` finding for that cell and dimension.

| `reason` | Command | Meaning |
|---|---|---|
| `captures_missing`, `captures_stale` | `judge-start` | Capture the present UI files first |
| `captures_already_failed` | `judge-start` | As in section 4 |
| `batch_invalid` | `judge-start` | No receipt with exactly one role `UI_A` or `CR_REVIEWER` |
| `run_pending` | `judge-start` | Another run is open. Finish or drop it |
| `delegate_active` | `judge-start --drop`, `record-run` | The delegate is not finished |
| `run_missing` | `judge-start --drop`, `record-run` | No run is open |
| `delegate_mismatch` | `record-run` | The delegate is not registered, or has another request, role, step or HEAD, a worktree, or did not complete |
| `head_changed` | `record-run` | HEAD moved. Drop the run and capture again |
| `reply_foreign` | `record-run` | The nonce or the capture digest belongs to another run |
| `reply_invalid` | `record-run` | The reply does not follow the schema, misses a cell or contradicts itself. This is no FAIL |

After `reply_invalid`, drop the run and retry once with the other role. If both cannot read images, pause with `decision.required`.

## 6. Publication

Publish a gated task with `push`. It needs a clean HEAD at that commit, checks the phase `publish`, and then pushes `<sha>:refs/heads/<branch>`. A lease needs an explicit SHA. The result has `pushed` and the fields of `check`. Further reasons are `tree_dirty`, `head_mismatch`, `branch_invalid`, `lease_invalid` and `push_failed`.

The optional Bash hook stops a direct `git push` from or into a gated worktree. Its message contains `visual gate` and one of these codes:

| Code | Meaning |
|---|---|
| `push_visual_gate` | The gate is closed for a pushed commit. The text of `check` follows |
| `push_source_unresolved` | A refspec contains a variable or does not resolve. The message prints the `push` command for HEAD |
| `push_destination_unresolved` | The repository of the push cannot be determined. Use a literal command |
| `push_bulk` | `--all`, `--branches`, `--mirror`, `--tags`, a refspec or mirror configured for the selected remote (for any remote if the command names none), or `push.default=matching`. Name one `<sha>:refs/heads/<branch>` |

Deletions and dry runs are not checked. The hook cannot see aliases and scripts. The receipts, `verify-final-gate` and `verify-merge` stay closed in every case.

In Stage 3, enter `stage3-cr-pr` first. After a CR commit, refresh `record-calibration`, which keeps that stage for a gated task. If the gate is stale, capture and judge again. Run `verify-final-gate` before the final tests and directly before the push.

### Merge

`group verify-merge` accepts a gated PR only if a completion or publication receipt of its task was accepted for exactly this PR and commit. The accepted entry in the flow record has `visual: {"status", "runTaskId" | "waiverId", "fingerprint"}`. The observation has two more fields: `headRepository` (`owner/name`) and `headBranch`. The hold has the reason and `visualGateNext`.

| `reasons` | Meaning |
|---|---|
| `visual_gate_evidence_unavailable` | No accepted receipt for this PR and commit. Deliver the publication receipt |
| `visual_gate_task_mismatch` | The PR belongs to another gated task, or to several |
| `visual_gate_record_unreadable` | The flow record of the owning task is missing or damaged |
| `pr_source_missing` | `headRepository` or `headBranch` is missing in the observation |

## 7. Waivers

After a FAIL, fix the screen. Only when a fix is impossible, request a waiver:

```json
{"after": [{"finding": "F1", "path": "/abs/after.png"}],
 "cause": {"type": "os-framework-limit", "summary": "…", "framework": "SwiftUI", "version": "17.2",
           "source": "https://…"}}
```

- `after` has one image of the attempted fix for each blocking finding of the newest run. It differs from the recorded capture.
- The other causes are `{"type": "performance-regression", "summary", "metric", "unit", "direction", "command", "conditions", "accepted", "faithful"}` and `{"type": "other", "summary"}`. `direction` is `lower-is-better` or `higher-is-better`. `accepted` is the measured value of the version with the finding, and `faithful` that of the version that follows the design.

`waiver-request` prints `waiverId` (`vw-` and 32 hex digits), `token` (`approve-visual-waiver <waiverId>`), `path`, `request` and `options`. Pause with `decision.required` and exactly these options, the token first. Set no `decisionCategory`.

| `reason` | Meaning |
|---|---|
| `stage_not_recoverable` | The task could not be resumed from this stage. `next` names the `patch` command to run first |
| `waiver_not_needed` | The newest run is no current FAIL |
| `finding_missing`, `finding_unknown` | `after` does not name exactly the blocking findings |
| `image_invalid`, `image_unchanged` | As in section 4, or the image equals the capture |
| `cause_invalid` | A field of the cause is missing or wrong |
| `field_not_accepted` | The input has another field, for example `applicability` |

### Approval

`waiver-show` prints `request`, `token`, `options` and `visualWaiver` for the Main Window. The resolution text must be exactly the token. `prepare --resolution` stores the approval as `visualGate.waivers[] {id, pauseReceipt, authority}` in the flow record. It covers only this run.

| Task | How |
|---|---|
| Group, user | `task.resolve` with `user-confirmed`, for the open decision of this pause, which offers the token |
| Group, autonomous mode | The same with the `AD-` entry of the session |
| No group, user | `prepare --resolution FILE --visual-approval user-confirmed --pause-event FILE`. The file is the received pause event |
| No group, autonomous mode | `prepare --resolution FILE --visual-approval AD-… --visual-session ID` |

`task.steer` and standing rules never approve a waiver. A refused `prepare` changes nothing, and its error starts with `visual_waiver_unauthorized`, `visual_waiver_text` (the text contains a token but more than it) or `visual_waiver_mismatch` (the live request has another ID). A task without a flow record cannot get a waiver.

### Autonomous mode

`evaluate-risk` and `record-decision` take the category `visual-fidelity-waiver` and the object `visualWaiver`:

```json
{"request": {}, "sourceCopy": {"path": "/abs/source.html", "sha256": "…"},
 "applicability": [{"finding": "F1", "passage": "quoted text", "restrictedBehavior": "…",
                    "versionStatement": "quoted text", "explanation": "…", "assessment": "confirmed"}]}
```

The Main Window opens the source itself, saves it as `sourceCopy`, and writes one entry for each finding. `passage` and `versionStatement` are exact quotes from the copy, and `versionStatement` contains the version of the request. Use `unsupported` when the passage describes another behavior, and `ambiguous` when it does not name the restriction directly. Leave out both fields for a performance regression.

The risk is always `high`. An approval needs `localized` findings of the dimension `spacing` or `theme` and of the kind `spacing`, `readability` or `rendering`, unchanged images, and one of these causes:

- `os-framework-limit` with `confirmed` for every finding
- `performance-regression` of at least 25 percent: `|faithful - accepted| / accepted`, in the bad direction

| Output of a refusal | Meaning |
|---|---|
| `ALLOWED=0`, `RISK_LEVEL=high`, `DECISION=refuse-visual-waiver`, `REASON=…`, exit 1 | No approval |
| `NEXT=worker-fix` | Dimension, kind, scope, images, measurement or cause do not qualify. Resolve the pause with a fix |
| `NEXT=queue-pending` | The source, a quote, an assessment or the category does not qualify. Queue it for the user |

`record-decision` stores a refusal in `refusedWaivers[]` and also prints `REFUSED_ID=RW-…` and `DEDUPLICATED`. The key is always the waiver ID. A refused waiver stays refused in its session. A repeated approval gives the same `AD-` ID only for an identical `visualWaiver`. A changed one is refused with `NEXT=queue-pending`, and nothing is stored. The rule applies to every input that contains a `visualWaiver` object, the token or a waiver ID, whatever its category. An input without a complete `request` stores a refusal only if it contains exactly one waiver ID.

`queue-pending` accepts an optional `evidence` object with text values.

## 8. Records and recovery

The state section `visualGate` is written only by these commands, through `t3-workflow-state.sh update-visual-gate`:

```text
visualGate: {v: 1, gateId, revision,
  contract: null | {planRef, digest, platform, fixedSize, prototypeViewport, viewports, states, themes,
                    nonUiPaths, designs: [{path, sha256}]},
  captures: null | {digest, headSha, fingerprint,
                    items: [{cell, path, sha256, width, height, scale, settledBy, chromeComplete}]},
  pendingRun: null | {nonce, clientRequestId, role, headSha, fingerprint, contractDigest, captureDigest},
  runs: [{nonce, taskId, clientRequestId, role, headSha, fingerprint, contractDigest, captureDigest,
          replyPath, replySha256, verdict, findings}],
  failedCaptureDigests: [], waiverRequest: null | {id, path, sha256, runTaskId}}
```

`planRef` is `<planCommitSha>:<path>`, or the absolute path of a contract file. Replies, requests and copies are in `~/.t3/scratch/visual-gate/<gateId>/`.

```text
update-visual-gate --op OP --gate-id ID --expected-revision N (--file FILE | --json JSON)
```

`OP` is `set-contract`, `set-captures`, `start-run`, `finish-run`, `drop-run` or `set-waiver-request`. The payload is the object of the section with that name: `contract`, `captures`, `pendingRun`, one entry of `runs`, `{"nonce"}`, or `waiverRequest`. The first `set-contract` creates the section with a new UUID and `--expected-revision 0`. Success prints `VISUAL_GATE_ID=` and `VISUAL_GATE_REVISION=`. A refusal is exit 2 and changes nothing. Its text contains `STATE_CONFLICT` for another gate ID or revision. `finish-run` accepts only a run that equals `pendingRun`, whose stored reply repeats its nonce and capture digest, and whose registered delegate completed at that HEAD.

| Failure | Recovery |
|---|---|
| The state was lost or reset | `init`, then `contract`, `capture` and a new Judge run |
| An image or reply was changed or removed | Capture and judge again. If the Judge had failed exactly these images, restore the lost file, or fix the screen and commit first. The state stays as it is |
| The worktree still belongs to an unfinished task of another branch, so `init` refuses | Finish that task on its branch, or run `reset --confirm --force`, then `init` |
| HEAD moved while the Judge was running | `judge-start --drop`, then capture again |
| The merge gate finds no receipt after the worktree was removed | Create the worktree again and deliver the publication receipt |

### Rollback of the plugins

`status --repo` lists every worktree of the repository whose state contains the section: `worktrees: [{path, stateFile, stage, branch, command, diagnostic, storedRoot}]`. Finish or settle the gated tasks first, then run each `command` in its worktree. It is `reset --confirm`, with `--force` for an ended task whose worktree has another branch or a detached HEAD. The archive stays beside the state. Repeat until the list is empty, and only then install the older version of both plugins. For a version without build outputs, see also [build-outputs.md](build-outputs.md), section 7.

`command` is null when a `diagnostic` stops the rollback: `active_work` (a delegate or a merge is open, or the worktree of an unfinished task has another branch), `worktree_moved` (move it back to `storedRoot` with `git worktree move`), or `state_unreadable` (a person decides).
