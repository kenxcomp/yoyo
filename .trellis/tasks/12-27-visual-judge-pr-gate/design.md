# Pre-PR Visual Fidelity Judge Hard Gate: Design

Paths are relative to `plugins/t3-workflow/` unless they start with `plugins/`, `docs/` or `.trellis/`. The committed plan must keep the PRD's Locked Decisions, Non-Goals and Remaining Assumptions verbatim.

## 1. Approach

One Python evaluator decides the state of the visual gate. Every enforcement point calls it. The requirement and any waiver approval live in the flow record, which a grouped Worker never writes. The visual evidence lives in an optional `visualGate` section of `t3-workflow-state.json`. A PASS stays valid while the UI-relevant files, plan contract, design files and captures are unchanged.

| Fact | Owner | Writer |
|---|---|---|
| Requirement stamp and waiver approval | Flow record `visualGate` | Dispatcher, or the Coordinator for an ungrouped task |
| Accepted verdict for one PR and commit | The existing publication entries of the flow record | Dispatcher, or the Coordinator for an ungrouped task |
| Marker of a gated worktree | `<git-dir>/t3-visual-gate.json` | `prepare` for an existing checkout and for late activation, `bind` for a new worktree. For a standalone task, `init`. |
| Contract, captures, Judge runs, waiver request | State section `visualGate` | Named operations of `t3-workflow-state.sh update-visual-gate` |
| Images, Judge replies and copies of designs | Files outside every checkout, bound by SHA-256 | Worker |
| Large-window rules | Committed plan or bound contract file | Stage 1, or the Worker under strict defaults |

The marker is `{v, owner, branch, coordinator, task}`. `owner` is the root of the task's host worktree. For a flow task it is only an index: the stamp in the named record decides. For a task without a flow record, `coordinator` and `task` are empty and the marker is the requirement. A child worktree gets a copy of the same bytes. The existence of a marker only decides whether the resolver of section 2.2 runs. Every changed behavior depends on the result of the resolver, never on the file alone. There is no 16th role, no pixel comparison and no change to a frozen schema.

## Invariants

- **I-1** The requirement of a flow task has one source, the stamp in its flow record. No `init`, `patch`, `reset`, stage label or missing section lifts it. The state section is evidence only and never creates or removes a requirement.
- **I-2** A task without a stamp or marker stays ungated, also when it was launched, queued or initialized before the upgrade. The requirement never passes to another task or branch.
- **I-3** Only `visualgate.gate.evaluate` decides freshness. Perl checks shape, revision, identity and monotonic rules only.
- **I-4** The evaluator is read-only, takes no lock and starts no command that takes a workflow, task, group or session lock.
- **I-5** Code computes each verdict from the stored reply. A PASS needs every cell and dimension and no blocking finding.
- **I-6** A verdict is bound to inputs that were frozen before its Judge was dispatched: delegate, HEAD, UI fingerprint, contract digest and capture digest.
- **I-7** A waiver covers only its named findings on the same inputs. It needs a user-confirmed resolution of the exact pause, or an allowed autonomous audit entry with the same request. A standing permit is never enough.
- **I-8** For a required gate, an error, missing tool or unreadable input blocks.
- **I-9** Ungated tasks keep the same output, card text, payload digests and state keys. Their hook path opens no additional file and starts no additional process. The marker check is one `lstat`. A task with a requested but uncommitted late activation is not an ungated task in this sense.
- **I-10** The Dispatcher never uses the Worker's text or receipt as visual evidence.
- **I-11** The gate asks for a pause only in a stage from which `recover()` can resume without `check_transition()`.

## 2. Requirement

### 2.1 Activation at launch

A new launch is gated when `uiMockupRef` is non-blank, or `uiConstraints` contains the exact comma- or space-separated token `VISUAL_GATE=required`. The Coordinator adds the token for an approved handoff that has no mockup reference. `scope_hash` already binds both fields.

- `group submit` of a `task.launch` writes `visualGateVersion: 1` and `sourceRepository` into its new command entry of the group file, next to `status`. The second value is the `owner/name` of `origin` at that time, or its URL if it has another form. A late activation command (section 2.4) gets both fields too. The frozen command and its schema stay unchanged. The version says only that the command was submitted after the upgrade.
- `delivery.start` stamps `record["visualGate"] = {"v": 1, "source": "mockup" | "explicit"}`. For a grouped launch it does so only if the command entry has the version field. A launch that was queued before the upgrade therefore stays ungated.
- For a launch into an existing checkout, `prepare` writes the marker there before the stamp commits. `expectedRoot` names that checkout. `bind` writes the same bytes again, and writes the marker of a new worktree. For an unstamped record it only removes the marker of another task.
- `init` does not touch tasks with a `coordinatorThreadId`. Without one, and with a mockup or token in its input, the task is standalone and it writes the marker for the current branch. A state that was initialized before the upgrade has no marker and stays ungated.

Only a worktree that the host creates for the launch has no marker until `bind`. It then contains nothing but the baseline commit. The gated card makes `t3-visual-gate.py status` the first command of the Worker. It refuses to start the task until the marker exists, and the Worker repeats it. No receipt, readiness check or handoff can succeed before `bind`.

A gated `task.launch` needs a transport with a flow record. `group submit` refuses it for `local-direct-legacy`, `remote-legacy` and `non-shared-legacy`, and names `local-v2` and the two activating fields. Commands that were frozen before the upgrade are not affected. A silent exemption would break Locked Decision 5, and a launch without a source of evidence could never merge.

### 2.2 Resolver

| Marker | Record | Result |
|---|---|---|
| None | - | `not_required` |
| Without a flow task | - | Evaluate |
| Flow task | Stamped, bound to `owner` | Evaluate |
| Flow task | Unstamped | `not_required`. Only an uncommitted late activation gives this. |
| Flow task | Missing, unreadable or bound to another worktree | `invalid` |
| Damaged or a symlink | - | `invalid` |

`Evaluate` reads the state of `owner`. A state file that is missing, damaged or belongs to another task or branch than the marker gives `invalid`, and a missing section gives `missing`. A new lock-free `store.peek` distinguishes a record, a proven absence and an error. Callers that already hold the record pass it in and need no marker.

Shell and hook checks make one `lstat` for the marker. Without it the result is `not_required` and no evaluator starts. A historical mockup, a damaged historical state or a missing sibling plugin therefore changes nothing for an ungated task.

### 2.3 Release

The gate follows the task, not a stage label. Release is decided for the worktree and the publication that are being evaluated.

- **Owner worktree.** The gate does not apply while `owner` has another branch than the marker's checked out and the task has ended. There is one definition of "ended" for all tasks: the record's last accepted event is `task.completed`, or the live state is `completed` or `cleaned-up`, or `reset` archived it. An abandoned task therefore ends with the existing cleanup or `reset`. A push that names the marker's branch as source or destination stays gated also then. A detached HEAD does not count as another branch.
- **Child worktree.** The checkout of `owner` has no influence. The marker ends with the child worktree, because it lies in the private Git directory of that worktree.
- **Removal.** `group settle`, the `bind` of another task in the same worktree, or the next standalone `init` on another branch after the task has ended removes or replaces the marker, after their own existing checks. This ends the local lookup, because a new ungated task there must not pay for it (I-9). The stamp stays. A later push of the old branch passes the hook, but no receipt and no merge accepts it without its own verdict.

The evaluator applies this rule, so the final gate and the hook share it. On the task branch the gate still applies after `completed`, `cleaned-up`, `reset` and `init --force`. If the owner's state already belongs to another task, a leftover child is `invalid` and names removal of that child as the next step.

### 2.4 Late activation

A Coordinator can activate the gate only while a stage is held by `decision.required`, `blocked` or `failed`. Activation at a normal handoff is refused, because the readiness check would block the same transition.

1. A grouped Coordinator submits `task.steer` or `task.resolve` with the frozen payload `{"visualGate": "required"}`. Submission changes no requirement, so a rejected or superseded command leaves nothing behind.
2. The Dispatcher runs `prepare --resolution ... --visual-gate`. It requires that exact payload. An ungrouped Coordinator uses the same flag directly.
3. `prepare` completes its recovery check and requires a live stage that belongs to the running stage, not to the preceding one.
4. It writes the marker of the host first. Then it takes the state lock of the host, reads the registered delegates and replay worktrees and releases the lock. An upsert that runs at the same time has either committed, so it is in this list, or starts later and sees the marker of the host. `prepare` marks every listed worktree that still exists. Active delegates cannot occur, because `recover()` already refuses them. If the state is unreadable or a worktree cannot be marked, it refuses the activation and names that worktree. Then it sets the stamp with source `late` in the record that it already holds. The commit of that transaction is the only activation. Markers from an interrupted attempt point to an unstamped record, resolve to `not_required` and change no result. The next `prepare` of that task without `--visual-gate` removes them.
5. The resolution card names `references/visual-gate.md`. The Worker completes the missing steps before its next completion.

`prepare` never writes the Worker's state. If the task is running, the Dispatcher first asks the Worker to pause. There is no deactivation command.

### 2.5 Local rules

- `init` and `patch` refuse the `visualGate` key. `init --force` and `reset` work as today. They discard evidence, never the requirement.
- For a gated task, `patch` from `stage1-planning` to `stage2-implementing` runs the evaluator in the `plan` phase. A Standard or small-direct task may start in `stage2-implementing`, but it cannot record captures before its contract.
- `upsert-delegate` and `upsert-replay` copy an existing marker of the host into the child worktree before they commit the registration. They do not ask the resolver, because a copied marker has no effect without a stamp. The child therefore stays gated when the parent's state is lost.
- "Gated" here and in section 8 means that the marker exists and the resolver does not return `not_required`.

## 3. State section

```text
visualGate: {
  v, gateId, revision,
  contract: null | {planRef, digest, platform, fixedSize, prototypeViewport,
                    viewports[], states[], themes[], nonUiPaths[], designs[{path, sha256}]},
  captures: null | {digest, headSha, fingerprint,
                    items[{cell, path, sha256, width, height, scale, settledBy, chromeComplete}]},
  pendingRun: null | {nonce, clientRequestId, role, headSha, fingerprint, contractDigest, captureDigest},
  runs: [{nonce, taskId, clientRequestId, role, headSha, fingerprint, contractDigest, captureDigest,
          replyPath, replySha256, verdict, findings[]}],
  failedCaptureDigests: [],
  waiverRequest: null | {id, path, sha256, runTaskId}
}
```

- `contract` creates the section for a gated task. The key is absent for ungated tasks and is never added by default. `schemaVersion` stays 1.
- `update-visual-gate --op OP --gate-id ID --expected-revision N` is the only writer. `gateId` is a new UUID for each created section, so a revision from before an `init --force` never matches. Another ID or revision returns `STATE_CONFLICT`.
- `OP` is `set-contract`, `set-captures`, `start-run`, `finish-run`, `drop-run` or `set-waiver-request`. Each accepts only its own object and never a whole section. Section 5.2 defines what the writer checks under its lock.
- Perl enforces the closed shape, additive matrix cells, shrink-only `nonUiPaths` and unchanged stored runs.
- `runs` keeps the newest 20 entries of any verdict, and always the run of an open or approved waiver. `failedCaptureDigests` is a separate list without a limit for the current fingerprint and is cleared when the fingerprint changes. Each entry costs a Judge run, so it stays small, and a new correct capture is always accepted.
- The section stays inside `state.fingerprint`, so evidence cannot change after a stage receipt without detection.

## 4. Plan contract

The contract source contains exactly one fenced block with the info string `json visual-gate`:

```json
{
  "platform": "desktop",
  "fixedSize": true,
  "prototypeViewport": "1280x800",
  "viewports": ["1280x800", "1800x1100"],
  "states": ["expanded", "collapsed"],
  "themes": ["light", "dark"],
  "nonUiPaths": [],
  "rules": {
    "betweenSizes": "...",
    "largeWindow": "...",
    "maxWidthOrCentering": "...",
    "alignmentSpacing": "..."
  }
}
```

- A missing `fixedSize` means `true`. All four rules must then be non-blank.
- For a committed plan (`prd.md`, `design.md` or an in-repository `planDocRef`) the code reads the block with `git show <planCommitSha>:<path>`. It must have the same digest at the evaluated commit. A later edit needs a new plan commit, contract and Judge run.
- The `contract` command also records at least one design file and its digest. A URL needs a saved local copy. When `uiMockupRef` names a local path, each design is that path or is below it.
- The code checks presence and structure. The plan review checks quality.

| Task | Contract source | Who approves its scope |
|---|---|---|
| `tdd` and `single-track` with an in-repository plan | Block in the committed plan | Plan review and the Stage 1 handoff. The recorded contract is part of the frozen stage guard. |
| `standard`, `small-direct`, an external plan, or late activation | Block in an absolute file outside the checkout, bound by SHA-256 in the section | Strict defaults below |

A contract file cannot narrow anything without an approval. It must have `fixedSize: true` and an empty `nonUiPaths`. Its platform is `desktop` unless the scope-bound `uiConstraints` contains `VISUAL_PLATFORM=mobile` or `VISUAL_PLATFORM=web`. `taskMeta.planCommitSha` and `taskMeta.planDocRef` stay unchanged, so the frozen Standard inputs and the `standard:<digest>` marker remain valid. A Standard task records the contract before `check-stage-ready --for stage2`.

The matrix is the product of viewports, states and themes. Desktop needs `1280x800` and `1800x1100`. Mobile and web need at least two distinct sizes, ordered from compact to large. Cells can be added, but an added cell makes earlier evidence stale.

## 5. Capture and Judge

### 5.1 Captures

The Worker stores images below a private task folder outside all checkouts, by default in `~/.t3/scratch/visual-gate/`. The `capture` command checks:

- a clean tree and the same HEAD before and after hashing
- one regular PNG or JPEG per cell, without a symlink, a repeated file or a repeated digest
- a canonical path outside every linked worktree, Git directory and other checkout
- width and height at the same whole display scale, from 1 to 3
- a non-blank `settledBy` statement and `chromeComplete: true`

`references/visual-gate.md` explains how to capture without a window shadow. Every evaluation hashes the files again.

### 5.2 Independent Judge

1. The default batch is `panel.py batch --roles UI_A`. The task override is `CR_REVIEWER`, which needs one role and its native review script.
2. `judge-start` runs `start-run`. It freezes the batch as client request ID, the role, HEAD, fingerprint, contract digest and capture digest in `pendingRun` before anything is dispatched, together with a new random `nonce`. It prints the fixed prompt with the nonce and capture digest, with designs, contract, cells and image paths, and without an opinion of the implementer. A repeated call with the same inputs returns the same run.
3. The Worker starts a fresh, read-only `delegate_task` with that client request ID. It registers the delegate with the actual role, step `visual-judge`, no worktree and the frozen HEAD.
4. While `pendingRun` is set, `contract` and `capture` are refused. `judge-start --drop` clears it when the delegate is terminal or was never started. A reply for a dropped run is refused.
5. The reply follows `references/visual-judge.schema.json`. It repeats the nonce and the capture digest, so a reply from another run cannot be recorded for this one. Each cell needs an `observed` description and seven dimension verdicts: proportion and balance, spacing and alignment, navigation completeness, clipping and overlap, theme readability, settled state, and complete chrome. Each finding has an ID, cell, dimension, kind, scope, severity and evidence.
6. `record-run` reads the batch receipt and the completed delegate, copies the raw terminal reply of that task to the evidence folder and computes the verdict from these bytes. `finish-run` then checks under the state lock that `gateId`, revision and HEAD are unchanged, that `pendingRun` equals the inputs of the run including the nonce in the reply, and that the registered delegate has the same client request ID, task ID and HEAD, no worktree and `terminalState` `completed`. It is idempotent by delegate task ID.
7. Every evaluation hashes the stored reply and computes the verdict again. A stored verdict without its reply is `invalid`.

A reply without usable observations is `invalid` and does not count as a FAIL. The Worker may retry once with the other role. If both cannot read images, it pauses with `decision.required`. After a valid FAIL, the same capture digest is refused.

## 6. Fingerprint and freshness

Every tracked file is UI-relevant unless one of these rules excludes it:

- `.trellis/`, `.github/` and root README, CHANGELOG, LICENSE, `AGENTS.md` and `CLAUDE.md` files
- top-level `test/`, `tests/` and `*Tests/`, any `__tests__/`, and `*.test.*`, `*.spec.*`, `test_*.py` or `*_test.go`
- literal directory prefixes in the reviewed `nonUiPaths`

Runtime input wins over every exclusion except `.trellis/` and `.github/`. Style sheets, HTML, storyboards, asset catalogs, images, fonts, string tables and structured data (`.json`, `.yaml`, `.yml`, `.toml`, `.xml`, `.plist`) always count, also below a test folder or a `nonUiPaths` prefix. The list can only shrink after the first contract. A tracked design file counts through its own digest.

The fingerprint is SHA-256 over the sorted `git ls-tree -r -z --full-tree` records of included files, with mode, type, object and path, plus the policy digest. Submodules count as UI-relevant.

A verdict is fresh when the fingerprint, contract digest and design digests match. Ancestry is not checked separately. An amend or rebase with equal content can reuse the PASS. A target branch that changed UI files makes it stale.

## 7. Evaluator

`evaluate(worktree, commit, phase, record=None)` returns `status`, `reason`, `next`, `runId`, `waiverId` and `fingerprint`. `phase` is `plan` or `publish`.

1. Resolve the requirement and the release rule of section 2.
2. Check the contract, committed block and design files. The `plan` phase ends here.
3. Return `missing` without a recorded run.
4. Return `stale` for a changed fingerprint, contract, design or matrix.
5. Return `invalid` for a missing or changed capture or stored reply. Compute the verdict from the reply.
6. Return `pass` for a valid PASS.
7. For a FAIL, return `waived` if the approval covers every open blocking finding. Otherwise return `failed`.

Every refusal contains the status, the reason and the next command in English. `scripts/t3-visual-gate.py` provides `check`, `contract`, `capture`, `judge-start`, `record-run`, `waiver-request`, `waiver-show`, `push` and `status`.

## 8. Enforcement

| Point | Change |
|---|---|
| `check-stage-ready` | The script calls the CLI only when the marker exists, and changes nothing for `not_required`. It uses `plan` for Stage 2 and `publish` for Stage 3, and adds `REASON=` lines. |
| `verify_success` | Calls the evaluator directly for a stamped record or a marker. This covers small-direct tasks and Dispatcher consumption. |
| `result --pr-published` | Evaluates before the receipt is written. `_check_pub_gate1_local` repeats the check. Replays keep their read-only path. |
| `verify-final-gate` | With a marker it calls the sibling CLI with descriptor 9 closed. A missing CLI, an error or any result other than `pass`, `waived` or `not_required` gives `FINAL_GATE_OK=0`. Without a marker nothing changes. |
| `verify-merge` | Requires the accepted verdict for the observed PR and `expectedHeadSha` (section 8.2) and adds one hold reason. The already-merged branch stays unchanged. |
| Publication without a CR final gate | `t3-visual-gate.py push` evaluates the exact SHA and then runs the push itself. All gated publications use it (section 8.4). |
| Push hook | `policy/push_guard.py` (section 8.3). |

The CLI can run while its caller holds the task and state locks. It must read files directly and must not call `store.read` or a locking state command.

### 8.1 Stage 3 loop

`recover()` treats a Stage 3 task whose live stage is `stage2-calibrated` as not yet started. It then needs the old Stage 2 guard, which a CR commit has changed. A gated Stage 3 task must therefore never return to that stage. `record-calibration` keeps `stage3-cr-pr` when the resolver says that the task is gated and the current stage is `stage3-cr-pr`. A marker without a committed stamp keeps today's stage change. `check-stage-ready --for stage3` already accepts that stage. All its other checks stay the same, and ungated tasks keep today's stage change.

1. The Worker enters `stage3-cr-pr` first, as today.
2. After a CR commit it refreshes `record-calibration` for the new HEAD.
3. If the gate is stale, it captures and judges. If it is fresh, it reuses the PASS. It fixes a FAIL, or requests a waiver and pauses.
4. It requires `check-stage-ready --for stage3`, and runs `verify-final-gate` before the final tests and again directly before the push.

`patch` to `stage3-cr-pr` has no visual check, because it publishes nothing. The Stage 3 dispatch, the readiness check and all publication points are checked. `recover()` keeps its behavior, but its table of allowed live stages becomes one shared constant. `waiver-request` accepts only a live stage from that table for the running stage and tier, and never `stage2-calibrated` in Stage 3. Otherwise it refuses and names the patch to `stage3-cr-pr`, or to `stage2-implementing` for a small-direct task, as the next command. This also covers a task that was already patched to `completed`.

### 8.2 Merge evidence

The Dispatcher evaluates the live worktree when it accepts a completion or a publication. It stores the result in the entry that this transaction already writes: `completedPublication` for a completion, `settledPublications[]` for a publication-only receipt. Both hold `prUrl` and `head`. A new `visual` field holds `{status, runTaskId | waiverId, fingerprint}`.

`verify-merge` uses only this accepted verdict, with or without a worktree:

1. Under the group lock it determines the candidates from the group files and the frozen commands, without reading a flow record. It uses the existing `find_groups` for all groups of the repository with the same target, because a merge command can be submitted in a sibling stream. A task is a candidate only if its launch entry has `visualGateVersion` and its launch payload activates the gate, or if a `task.steer` or `task.resolve` with `{"visualGate": "required"}` exists for it. When a closed group slot is opened again, `groups.py` already carries historical worker identities into the new record. In the same step it carries `historicalVisualGates[]` with `{groupId, groupScopeId, taskId, branch, sourceRepository}` for each earlier candidate, including those that the old record had carried itself. These entries are candidates too and point to the surviving flow records. The list is written only if it is not empty. Without any candidate, today's behavior and observation stay.
2. A candidate is an owner of the PR if one of these holds:
   - its flow record has an accepted entry for the observed PR URL
   - no task, gated or not, has such an entry, the source repository of the PR equals the frozen `sourceRepository`, and the source branch equals the `branch` of the frozen launch
   - it is the command's `taskId`
3. The observation gets the fields `headRepository` and `headBranch`. If no task has an accepted entry for this PR URL and one of these fields is missing, the merge holds with `pr_source_missing`. A PR from another repository, for example a fork with an equal branch name, has no owner and follows the ordinary checks. Remotes that are configured or removed later have no influence.
4. If the flow record of a candidate that matches by source or `taskId` cannot be read, or is missing although its launch was dispatched, the merge holds with `visual_gate_record_unreadable`. An unreadable record of a candidate that does not match has no effect on this PR.
5. An owner without a stamp in its record is not gated. If a stamped owner is another task than the command's `taskId`, or if two stamped owners match, the merge holds with `visual_gate_task_mismatch`.
6. For a stamped owner, an entry with the same PR URL, `head == expectedHeadSha` and status `pass` or `waived` is required. Otherwise the merge holds with `visual_gate_evidence_unavailable` and names the missing receipt as the next step.

Repository names are compared without regard to case. A gated task publishes to its frozen repository, which `references/delivery.md` already prescribes. A shared commit is never evidence of ownership.

The verdict is final for one immutable commit and one PR. Files that change after acceptance do not reopen it, because cleanup may remove them. A new commit needs a new accepted receipt, which the existing publication and continuation receipts provide.

### 8.3 Push guard

The hook is an early stop for literal commands. The receipts, `verify-final-gate` and `verify-merge` stay the binding gates. `cmd_hook` expands the command once and passes the expansion and one discovery cache to both policies. The guard starts no discovery of its own.

- **Scope.** The guard acts only on a segment whose program is `git` and whose subcommand is `push`. A command that only contains the word gets no extra work.
- **Target.** `expand_commands` fills an optional trace with the publication target of each `git push`. Its returned tuples do not change, so the test policy discovers the same directories and gives the same result as today. The trace has one directory, with all global `-C` options before the subcommand applied in order: after `cd X` without `&&` it is `X` if that literal directory exists, otherwise the previous one. It also carries a literal `GIT_DIR` through `env`, `export` and shell wrappers.
- **Git directory.** Without a selector it is the one that the shared discovery already found for the target directory. If the test policy did not visit that directory, for example after a second `-C`, the guard walks up to the first `.git` entry with `lstat` only. A `.git` directory is the Git directory. `--git-dir` or `GIT_DIR` with a directory is itself the Git directory and needs only the `lstat`. `--work-tree` does not change the repository.
- **Unresolved target.** The target is unresolved if it contains a variable, substitution or glob, if a selector or the walk ends at a `.git` file whose content the hook has not read already, or if the text lies below the existing expansion limit of six nested levels and contains `push`. The guard then checks the marker of the hook's working directory. It blocks with `push_destination_unresolved` in a gated worktree and asks for a literal command. Elsewhere the command is allowed as today. The guard therefore opens no file of an ungated worktree, scans no worktrees and needs no exception to I-9.
- **Malformed input.** A hook input that cannot be parsed has no command to classify and is allowed as today.
- **Marker.** One `lstat` in the discovered Git directory decides. If shared discovery names a governing parent state, the marker beside that state counts too, which covers an unregistered child. Without a marker the guard ends. Everything below runs only for a gated worktree.
- **Sources.** Explicit literal refspecs are resolved to commits in the pushing repository, and each one is evaluated. A refspec with a shell variable cannot be resolved in the hook. In a gated worktree it is refused as `push_source_unresolved`, never as a directory error, and the message prints the `push` command of section 8.4 for the current HEAD and branch. Source and destination names also go to the release rule of section 2.3. Without a refspec the source is HEAD. Deletions, `--dry-run` and `-n` are ignored.
- **Bulk pushes.** `--all`, `--branches`, `--mirror`, `--tags`, a configured `remote.*.push` or `remote.*.mirror`, and `push.default=matching` are refused. The message asks for an explicit `<sha>:refs/heads/<branch>`, which `references/delivery.md` already requires.
- **Errors.** Unresolved sources, evaluator errors and a damaged marker or state block.

### 8.4 The push command

Several skills push with shell variables, which the hook cannot resolve, and small-direct tasks and release shortcuts push before any receipt. Gated tasks therefore publish with one command that receives the expanded values:

`t3-visual-gate.py push --remote "$REMOTE" --commit "$SHA" --branch "$BRANCH" [--force-with-lease "<ref>:<sha>"]`

It requires a clean HEAD at that SHA, evaluates the `publish` phase and only then runs the exact-SHA push. It accepts a lease only with an explicit expected SHA and never a bare force. A refusal happens before the push and thus before the PR. Receipt and merge checks remain behind it. The conditional card text of gated tasks and short pointers in `references/delivery.md`, `references/coordinator-templates.md`, `references/tdd-recovery-and-edge-cases.md`, `t3-tdd-adversarial`, `t3-cr-loop-pr` and its `pr-fallback-and-recovery.md` name it in place of the raw push. A raw push with literal values and a fresh verdict still passes the hook. Ungated tasks keep their present commands.

## 9. Waivers

### 9.1 Request

`waiver-request` builds one canonical JSON request and stores it in the evidence folder. It copies finding IDs, cells, kinds and scopes from the latest FAIL, so the Worker cannot reclassify them. The `before` image of each finding is the recorded capture of its cell. The Worker adds an `after` image of the attempted fix and the technical cause. Both images are bound by SHA-256 and must differ. The request ID is `vw-` plus the digest of the request with its run, fingerprint, contract and captures.

The Worker pauses with `decision.required`. The first option is exactly `approve-visual-waiver vw-<digest>`. The other options are to fix the issue or ask a person. The incident sets no `decisionCategory`, so standing rules have no Worker facts to use. `waiver-show --coordinator ID --task ID` is a read-only command that finds the bound worktree through the flow record and prints the canonical request and the decision input for the Main Window.

### 9.2 Approval

`prepare --resolution` writes the approval to the flow record only if the text equals the token and the live request gives the same ID.

| Task | Required authority |
|---|---|
| Grouped, human | Operation `task.resolve`, `authSource` `user-confirmed`, no `authBasis`. The decision that it resolves must be open, must have an `originReceiptId` that matches the active pause receipt, and must list the exact token in its stored `options`. |
| Grouped, autonomous | The same decision checks, plus the command's session and `AD-` entry with the same choice and an identical request |
| Ungrouped, human | `--visual-approval user-confirmed --pause-event FILE`. The file must reproduce the consumed receipt digest of the record, and its options must contain the exact token. |
| Ungrouped, autonomous | `--visual-approval AD-... --visual-session ID`, with the same checks as grouped |

The ungrouped human path has the authority of the existing ungrouped `--approve-plan`: only the Coordinator runs `prepare`, and it states the user's answer. The pause event adds proof that this pause offered this option. No local record can prove more in that mode, as PRD B13 accepts. The approval stores the request ID, the pause receipt and the authority.

Audit entries are read through `autonomous_audit.sessions`, which also handles archived sessions. `task.steer` and a standing permit can never approve a waiver. A standalone task without a flow record must fix the finding or bind to a Coordinator.

### 9.3 Autonomous mode

The category `visual-fidelity-waiver` always has risk `high`. Approval needs all of the following:

- every finding has scope `localized` and kind `spacing`, `readability` or `rendering`
- cause `os-framework-limit` has the framework, its version, an `https` source and a saved copy of that source, bound by SHA-256. The Main Window saves the copy itself. It also records an `applicability` entry for each finding before it asks for the approval: the quoted passage, the restricted behavior, the statement in the source that covers the used version, how the passage explains the finding, and `assessment` with `confirmed`, `unsupported` or `ambiguous`. The evaluator requires `confirmed` for every named finding and requires both quotes in the text of the copy. A missing entry, any other value or a missing quote gives `NEXT=queue-pending`, or
- cause `performance-regression` has a metric, unit, direction (`lower-is-better` or `higher-is-better`), command, conditions, and positive numbers for the accepted and the faithful version. The evaluator computes the regression of the faithful version. It must be at least 25 percent, the one constant that defines "severe".
- both images exist and match their digests

Layout drift, missing elements, clipping, broken alignment, global findings and every failed check are refused. The output contains `NEXT=worker-fix` or `NEXT=queue-pending`. The Worker cannot supply `applicability`: `waiver-request` refuses the field, and only `evaluate-risk` and `record-decision` accept it. The skill tells the Main Window to use `unsupported` when the passage describes another behavior and `ambiguous` when it does not name the restriction directly. The code cannot check the meaning of a passage. It guarantees that nothing is adopted without an explicit confirmation for each finding, and stores the entries and the copy for the audit.

The same rule runs before every other category check when a recursive scan finds a `visualWaiver` object, the approval token or a `vw-` ID. An unmarked request cannot pass `prepare`, because only the exact token is accepted.

An allowed waiver becomes a normal `autoDecisions` entry. A refused one goes to a new optional list `refusedWaivers[]` with an `RW-` ID, because every reader presents `autoDecisions` as adopted. It stores the request, all options, image paths, reason and next step. For both, the engine sets the deduplication key to the `vw-` ID and ignores a caller key. A repeated refusal prints the same ID and `ALLOWED=0` and exits with an error. A repeated approval returns the stored `AD-` ID only if the request, source digest and `applicability` are identical, and is refused otherwise. The list is absent until its first entry, so existing sessions keep their output. `evaluate-risk` remains a preview.

`queue-pending` accepts an optional flat `evidence` object. An entry for a waiver uses the `vw-` ID as its key. The Markdown report, archive and panel show refused waivers in their own section, and evidence and image paths for both lists.

### 9.4 Standing rules

Add a `_never` entry to `standing/registry.py`. `select_action` is the single barrier, because every standing path calls it with the full dossier. It scans all strings of the dossier recursively and refuses the approval token or a `vw-` ID under any category. `evaluate-facts` receives only facts and category, so it refuses only the category. Do not add the category to `standing-audit.schema.json`, because that list contains only eligible categories.

## 10. Failure cases

| Case | Result |
|---|---|
| Commit during capture | HEAD check refuses the record |
| Judge finishes after a new commit | `finish-run` refuses the changed HEAD. The Worker drops the run and captures again. |
| Crash after `judge-start` or dispatch | The active delegate blocks completion. `judge-start` returns the same run, and recording can be repeated. |
| Two state writers, or a write after `init --force` | `STATE_CONFLICT`, then a bounded reread and retry |
| Evidence file or stored reply changed or removed | `invalid`, with recapture as the next command |
| State lost, truncated or reset | The marker keeps the gate closed until `init` and a new Judge run |
| HEAD moved during a waiver pause | Existing recovery refuses the resolution |
| Crash during late activation | Without the committed stamp the markers resolve to `not_required`, also in `record-calibration`, and the task stays ungated. After the commit all exist. |
| Crash between launch and `bind` | Every receipt and handoff needs `bind`, which adds the marker |
| Worker stops after a Stage 3 recalibration | The stage is still `stage3-cr-pr`, so `prepare --resolution` works |
| Crash after approval | The transport retry does not add a second approval |
| Worktree removed before the Dispatcher accepted a receipt | `verify-merge` holds |

## 11. Files

| New file | Purpose | Estimate |
|---|---|---:|
| `visualgate/__init__.py` | Package marker | 1 |
| `visualgate/contract.py` | Plan block, matrix, section data | 190 |
| `visualgate/fingerprint.py` | File selection and digest | 110 |
| `visualgate/captures.py` | Image headers, paths, scale | 140 |
| `visualgate/judge.py` | Prompt, reply validation and verdict | 180 |
| `visualgate/waiver.py` | Request, authority, coverage | 170 |
| `visualgate/gate.py` | Marker, resolver, release rule and evaluator | 200 |
| `policy/push_guard.py` | Push classification | 170 |
| `scripts/t3-visual-gate.py` | CLI, including `push` and `waiver-show` | 170 |

The total is about 1,340 lines plus an estimated 330 lines of hooks in existing files. It is above the target because push resolution, frozen Judge inputs and waiver authority have separate failure rules. The first cut is a merge of `captures.py` with `judge.py`.

Existing code changes:

- `scripts/t3-workflow-state.sh`, `scripts/t3-flow.py`, `scripts/t3-test-gate.py` and `scripts/t3-autonomous-state.sh`
- `communication/`: `state.py`, `store.py`, `delivery.py`, `cards.py`, `reconcile.py`, `group_commands.py` and `group_receipts.py`
- `policy/test_gate.py` (target trace and shared discovery cache)
- `standing/registry.py`, `standing/dossier.py`, `autonomous_audit/view.py`, `panel.py`, `archive.py` and `web/app.js`
- `plugins/t3-cr-loop/scripts/t3-cr-state.sh`
- `references/workflow-state.schema.json`, `references/autonomous-state.schema.json`, `scripts/install-skills.sh` and `tests/test_install.py`

Do not change `model-settings/`, `kerrigan/`, `buildoutputs/` or the frozen `command`, `event`, `group-command` and `group-notification` schemas.

### Documentation

- Add `references/visual-gate.md` and `references/visual-judge.schema.json`.
- Add short pointers to all skills and references named in Locked Decision 5, including `t3-cr-loop-pr` and the tri-plan protocol.
- Update autonomous protocol section 2B and both patrol prompts, so Checklist B also accepts refused visual waivers.
- Name the `push` command for gated tasks in the files of section 8.4, and document the contract file in `references/standard.md`.
- Put stage instructions in conditional card text. Do not grow the inlined body of `stage2.md` or `stage3.md` for ungated tasks. Those files get no unconditional visual steps.
- Update `docs/agent-architecture.md`, all bilingual READMEs, both routing SVG pairs and the generated business-flow SVGs.

## 12. Compatibility and rollback

- Existing states and records need no migration. Existing versions, receipts and lock order remain.
- Card text depends on the recorded stamp, so a retry of an old dispatch keeps its payload digest.
- Standalone `t3-cr-loop` without a workflow state behaves as before.
- The marker answers whether a gate is required, so a damaged state blocks only a gated task. Ungated tasks with a damaged state behave as before.
- A grouped launch with a mockup on a transport other than `local-v2` is now refused at submission. This is the one visible change for new launches.
- Update both plugins together. An older state script refuses a gated state as an unknown key.
- Rollback has four steps, while the new scripts are still installed:
  1. Stop new gated launches and finish or settle the active gated tasks.
  2. Run `t3-visual-gate.py status --repo`. It lists every worktree of the repository whose live state contains `visualGate`, whatever its stage.
  3. Run the command that this list prints for each worktree. It is the existing `reset --confirm`. For an ended task whose worktree is on another branch or detached, it is `reset --confirm --force`, because the plain form refuses another branch. The command is printed only if no delegate and no merge intent is active. The reset archives the live state next to the original, so the evidence remains. A completed or cleaned-up stage alone is not enough, because the old script rejects the retained key.
  4. Repeat step 2 until the list is empty. Two entries have no reset command and stop the rollback with a diagnostic. For a state whose stored worktree root differs from the present one, the list names both paths. The operator moves the worktree back with `git worktree move` and repeats step 2. If the old path cannot be restored, or the state is unreadable, a person must decide about that worktree first. Then roll back both plugins. Old flow code ignores the extra record fields and the marker.
- There is no environment variable that disables the gate.

## 13. Acceptance mapping and tests

Write each contract test first, record its failure, and keep per-ID Red-to-Green evidence.

| AC | Design | Main tests |
|---|---|---|
| AC1 | 2.1, 2.2, 12 | Golden output for old and ungated tasks. Pre-upgrade mockup launch, and a launch queued before and prepared after the upgrade, through `init`, `show`, stage patch, readiness, handoff and `reset` without a stamp, marker or section. Standalone CR with a historical mockup and no sibling plugin. |
| AC2 | 2 | Mockup, token and late activation. `init` before `bind` and without the metadata, forced `init`, `patch`, `reset`, lost and truncated state, a stage-only `cleaned-up` patch, all against the real final gate and hook. Standalone `cleaned-up` plus `reset` or `init --force` on the same branch, then a stale push. Child push after the parent's state is lost. Raw push after `prepare` and before `bind` in an existing checkout. Late activation with a terminal child and a replay worktree, then a push from each after the parent's state is removed, a refusal with an active child, a child that cannot be marked, and a barrier test that interleaves each upsert with the marker writes. Reused worktree after `task.completed`, after settle and with a deleted old branch: an unrelated push passes, while a push that names the old branch and a push from a leftover child stay gated. The same for an ungrouped task that ended with `failed` and for a task abandoned by a forced group close, each after `reset` and a branch switch. Rejected, superseded and refused late activation, and a relaunch without a mockup, leave no requirement. Gated launch on each of the four transports. |
| AC3 | 4, 8 | Each missing rule, missing `fixedSize`, two blocks, uncommitted block, direct stage patch. One row per contract source, including Standard with and without `planCommitSha`. A contract file with `nonUiPaths` or an unapproved platform. |
| AC4 | 5.1 | Missing sizes and cells, 1x and 2x, duplicate, symlink, checkout path, changed file |
| AC5 | 3, 5.2 | Missing or unknown fields, false PASS, wrong inputs, invalid reply. Writer called directly with a PASS without a frozen run, new captures at the same HEAD, a changed delegate, a schema-valid PASS of another run, an old revision after `init --force`. History overflow with only PASS and with 65 failed capture sets. |
| AC6 | 6 | Add, change, delete, rename, mode change, submodule, unlisted file, amend and rebase, and runtime JSON below a test folder and a `nonUiPaths` prefix |
| AC7 | 8 | One table of all evaluator states against every point of section 8, plus missing CLI. Direct delivery with a stale verdict and no hook stops before the push. `verify-merge` with a removed worktree, a later commit, a publication without a completion, a wrong `taskId`, an unrelated PR with the same commit, a first PR of a gated branch under another `taskId` with a readable and an unreadable owner record, an unreadable record of an unrelated task, a fork PR with an equal branch name that is also a configured remote, a removed publishing remote, an open gated PR whose group was closed by force and whose slot was opened again, a command in a sibling stream without a gated launch, a branch name that a later ungated task reuses, and an unowned PR. |
| AC8 | 8.3 | All R7.4 forms, single and chained relative `-C`, `-C` after `push`, `--git-dir`, `GIT_DIR`, child and terminal child worktree, completed task, each bulk form, configured refspec, dry run, other worktree and repository, `GIT_DIR` inherited through `env`, `export` and a shell wrapper, `cd X; git push` in both directions between a gated and an ungated repository, two absolute `-C` options with different repositories for `git status` (unchanged output and reads) and for a push, each unresolved target from both sides, damaged marker. Each documented push form: literal with a fresh PASS is allowed, with variables it is refused with a command that then passes. File opens and process starts of plain, redirected, nested and malformed ungated pushes do not exceed the baseline. |
| AC9 | 9.3 | Both allowed causes, each refused kind, other category names. Regression just below and above the limit, reversed, zero and non-numeric. Replaced image. Quote or version absent from the saved source. A genuine source with both quotes whose `applicability` is `unsupported`, `ambiguous` or missing for one finding gives `NEXT=queue-pending` and no adopted decision, also after an earlier approval with the same ID. Repeated refusal and approval, a reused caller key, and refusals in report, archive and panel. |
| AC10 | 9.4 | Every registered category with the token and with a bare `vw-` ID in choice, options, summary and evidence, grouped and ungrouped |
| AC11 | 9.2 | One allowed path per authority row. `task.steer`, standing permit, bare human flag, foreign pause event, token missing from the offered options in grouped and ungrouped tasks, wrong or refused audit entry, other fingerprint, extra finding |
| AC12 | 5.2, 11 | Unchanged `model-settings/`, and valid `UI_A` and `CR_REVIEWER` batch receipts |
| AC13 | 11 | SVG structure and rendered text bounds, document names, temporary install with `--check` |
| AC14 | 12, 14 | Every suite in `CLAUDE.md` without weaker assertions. Rollback of a completed, a cleaned-up, a detached and a reused retained worktree whose old branch was deleted, and of a moved worktree, which is diagnosed and can be archived after it was moved back: the printed commands then empty the list in one pass, the previous script can initialize each, and the archives remain. |

Add these integration tests:

- Stage 2 PASS, a test-only CR commit with reuse, a UI commit that all points refuse, then a new PASS that all points accept
- `check-stage-ready` called by `consume` while the exclusive task lock is held, without a `Busy` error
- Late activation stopped after each write, with the command then rejected, superseded or repeated, and a Stage 3 recalibration whose output and state equal the ungated baseline
- A stop directly after a Stage 3 recalibration, then `prepare --resolution`
- Stage 3 UI commit, Judge FAIL, `decision.required`, `prepare --resolution` with the token, recalibration and `task.completed` (guard of I-11)
- Every running stage, tier and live stage: `waiver-request` accepts exactly the cases that `prepare --resolution` can resume, including a small-direct and a Stage 3 task in `completed`

Fixtures supply Judge replies for automated tests. Before release, run one real Judge on a deliberately broken `1800x1100` screen.

## 14. Implementation order

1. Freeze the section, plan block, reply, token, marker and requirement table. Check the benchmark baseline, existing damaged-state tests and existing non-`local-v2` launches first.
2. Implement the pure contract, fingerprint, capture and Judge modules.
3. Add the state section, its update command, the local rules of section 2.5 and golden tests.
4. Add launch stamps, the marker, `store.peek`, the evaluator, the CLI and late activation.
5. Connect readiness, completion, publication, the `push` command and the CR final gate.
6. Add waiver approval, autonomous records and standing refusals.
7. Add the accepted verdict to the publication entries and the merge check.
8. Add the push guard.
9. Run the cross-gate table and integration tests.
10. Update documentation, diagrams and installer lists.
11. Run all suites and the real Judge check, then plan calibration, standard CR and publication to `main`.

Steps 2 and 3 can run in parallel after step 1. Steps 6 and 8 can run in parallel after step 5. Do not release between steps 4 and 8.

## 15. Remaining risks

- **False staleness.** Mixed repositories may need more Judge runs. Reviewed `nonUiPaths` reduce this.
- **Judge quality.** Complete answers do not prove that a model saw each defect.
- **Same-user trust.** The gate stops omissions and stale evidence, but it cannot stop deliberate forgery by the same local user.
- **Remote UI tasks.** Gated grouped tasks run only on `local-v2`. Other transports need their own trusted evidence record first.
- **Severity limit.** The 25 percent limit is a judgment value. It affects only unattended approvals.
- **Hook coverage.** The hook is optional. It cannot see aliases, scripts, or malformed hook input. If the command starts outside a gated worktree, it also misses a push into a gated one through a directory computed at run time, a selector or a second `-C` that leads to a linked worktree, or more than six nested wrappers. The receipt and merge gates remain active.
- **Backup pushes.** A gated branch cannot be pushed before a PASS or waiver. Locked Decision 5 requires this.
