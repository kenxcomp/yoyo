# Cleanup targets

A finished task leaves its own worktree, its local branch and its branch on `origin` behind. The cleanup keeps them unless the user
has selected them. `scripts/t3-cleanup-targets.py` asks for the selection, plans, and deletes only what every check allows. This file
is the one description of its commands and answers. The skills and the other references link here.

The three targets are always handled in this order: `worktree`, `localBranch`, `remoteBranch`. The rules for child worktrees, temporary
branches, simulators, build outputs and peer resources stay as they are, and this script never touches those.

| Entry | Preference | Authority for the deletion |
| --- | --- | --- |
| `/t3-task-cleanup` that the user starts directly (standalone) | `taskCleanup` | The invocation and the selection |
| `task.settle` of a Project Group | `taskCleanup` | The confirmed settlement and the selection |
| `$t3-coordinator-cleanup` | `coordinatorCleanup` | The complete Dry-Run and its code. A saved preference never replaces them |

A task on a linked machine or in another repository keeps all of its targets.

## 1. When the user is asked

`prompt` answers `saved` when the effective preference is valid and has `dontAskAgain: true`. Nobody is asked then, and exactly the three
saved flags count. Every other state needs an answer of the user: no preference, one without `dontAskAgain`, an invalid one, or damaged
settings. No answer means that nothing is deleted.

**Where a preference is saved.** In `~/.config/t3-workflow/strategy.json`, once for all projects (`global`) and optionally for one project.
A project entry replaces the global one as a whole, also when the project entry is invalid. Each of the two workflows has its own entry.
A remembered answer goes to the project when the project already has an entry for this workflow, and to `global` otherwise. The question
names this destination. The user can change both in the model settings panel, or with:

```bash
python3 -B "$POLICY" cleanup read --repo "$REPO_ROOT"
python3 -B "$POLICY" cleanup set --scope global --profile taskCleanup --revision "$REVISION" \
  --value '{"worktree": true, "localBranch": true, "remoteBranch": false, "dontAskAgain": true}'
python3 -B "$POLICY" cleanup clear --scope project --profile taskCleanup --revision "$REVISION" --repo "$REPO_ROOT"
python3 -B "$POLICY" cleanup reset --profile taskCleanup --revision "$REVISION" --repo "$REPO_ROOT"
```

`POLICY` is `scripts/t3-policy.py`. `read` prints the `revision` that a write needs. `clear` removes one entry, and `reset` removes the global
entry and the one of this project. A stale revision changes nothing: read again.

A preference is compared when a request is admitted (`group submit`, `prepare`, `confirm`). Later runs use the frozen choice, so a later
change of the preference affects only new requests.

## 2. Ask

Run every command from a checkout of the repository. `T3CT="$PLUGIN_ROOT/scripts/t3-cleanup-targets.py"`. Each command prints one JSON line and
exits 0 for every decided answer, also a refusal. Exit 2 is wrong usage. Exit 1 means that nothing was decided.

```bash
python3 -B "$T3CT" prompt --workflow taskCleanup --thread "$T" --group "$GROUP_ID" --task "$TASK_ID"   # repeat --task for tasks settled together
python3 -B "$T3CT" prompt --workflow taskCleanup --thread "$T" --worktree "$WORKTREE"
python3 -B "$T3CT" prompt --workflow coordinatorCleanup --thread "$T" --retirement
python3 -B "$T3CT" choose --prompt "$PROMPT_ID" --thread "$T" --answer "$ANSWER_JSON"
```

- `saved`: write `choice` to a private file and go on without a question. Tell the user which targets the preference selects.
- `prompt`: ask in one of the two ways below, in the thread that ran `prompt`. A new `prompt` replaces the unanswered one. It is valid for
  24 hours and for one answer.
- `refused`, `subject_unknown`: the group, the task or the worktree does not exist here.

**Native choice.** When the host has a multi-select question, ask it with the prompt ID in the question and the four `labels` of one language as
options, unchanged and in order. Mention the destination of option 4. Save the tool result as:

```json
{"channel": "native", "promptId": "…", "threadId": "…", "question": "…", "options": ["…", "…", "…", "…"], "selected": ["…"], "answered": true}
```

Nothing selected is an answer too. A dismissed question is `answered: false`.

**Numbered reply.** Otherwise show `text.en` or `text.zh` unchanged as lines of its own, ask nothing else in that turn, use no other numbered
list, and end the turn. In the next turn read the `messages` view of this thread and save `{"channel": "numbered", "pages": [pages, newest first]}`.
The user answers with numbers such as `1 2`, or with `0` for nothing.

These are the only two ways. An answer that Kerrigan relays, a message of an agent, a confirmed settlement and your own reading of the
conversation are no selection.

`sealed` returns `choice`, the document for `--choice` and `--targets`. When `save` is not null, run `t3-policy.py cleanup set` with its `scope`,
`profile`, `value` and `revision`. If that fails, say so. The choice of this time stays valid. On `refused` nothing was sealed. For
`answer_missing` wait. For every other reason, tell the user what was wrong and run `prompt` again.

A selection belongs to its subject and to the first request that uses it. Under autonomous mode only a saved preference counts.

## 3. Evidence

`plan`, `prepare`, `run` and `resume` read one private folder, for example from `mktemp -d`, that `observe` fills:

```bash
python3 -B "$T3CT" observe --group "$GROUP_ID" --task "$TASK_ID" --evidence "$D"                     # for plan
python3 -B "$T3CT" observe --worktree "$WORKTREE" --thread "$T" --evidence "$D"                      # for prepare
python3 -B "$T3CT" observe --group "$GROUP_ID" --command "$COMMAND_ID" --evidence "$D"               # for run of a settlement
python3 -B "$T3CT" observe --operation "$OPERATION_ID" --evidence "$D"                               # for run --operation and resume
python3 -B "$T3CT" observe --retirement "$T" --action "$ACTION_ID" --evidence "$D"                   # for run of a retirement
```

It runs the local reads itself and prints `{"collection", "written", "missing"}`. For each request in `missing` make exactly the call in `tool` and
`args`, save the raw result as `$D/raw/<id>.json`, and run the same `observe` again until nothing is missing that you can read. Save the pages of
`pull_request_list` as one array in the order of reading. A request without `tool` is one that `observe` runs itself, so only repeat the command.

Evidence is valid for 15 minutes. For `plan` and `prepare`, repeat `observe` on the **same** folder until no missing request remains (three calls per unreadable request give up so `plan`/`prepare` ends with `evidence_unreadable` rows); use a new folder only when the collection has expired. For `run` and `resume`, when an answer is `evidence_needed`, use a **new** folder and repeat the same command — after two collections without a usable result the affected targets are kept with `evidence_unreadable`, so this always ends. Delete the folder at the end of the turn: it contains thread contents.

The standalone lane and a retirement also need a read of the Coordinator thread of every other active Project Group in this repository, because an idle
one is in no listing of active threads. A host without the CLI gets one request for each. A settlement makes the same reads itself and never requests one
from you (section 6).

An idle thread that no record names cannot be found by these reads. Say so when you report that nobody uses the worktree.

## 4. Plan and prepare

```bash
python3 -B "$T3CT" plan --group "$GROUP_ID" --task "$TASK_ID" --choice "$CHOICE_JSON" --evidence "$D"
python3 -B "$T3CT" prepare --worktree "$WORKTREE" --thread "$T" --choice "$CHOICE_JSON" --evidence "$D" [--target-branch "$TARGET_BRANCH"]
```

`plan` changes nothing. `prepare` stores the operation of a standalone cleanup. Both return three `rows`, one per target:

- `disposition`: `delete`, `conditional` or `keep`, with `reason` and `detail`.
- `conditional` means: deleted only if what `detail` names has happened, and kept otherwise. For the worktree and the branch on `origin` the task
  cleanup must have cleared the named files. The local branch goes only after the worktree. The reasons are:
  - `untracked_changes`: untracked files, for example a scratch file, are the only obstacle. They keep all three targets, so each selected
    target is conditional. With another obstacle that the task cleanup does not clear, for example a Git lock, the row is `keep` and names that one.
  - `ignored_files_present`: the worktree holds ignored files with no identical copy in the main checkout. The row on `origin` does not depend on them.
  - `worktree_retained`: only on the local branch, when the worktree is conditional for ignored files.

  So the local branch stays if any file keeps the worktree, also one that its own row does not name. In a retirement untracked files give
  `keep`, because it executes only the rows that the user has confirmed.
- `inventory` of the worktree lists the ignored files. `copies` have an identical file in the main checkout and are deleted with the worktree.
  `unknown` ones keep it. A copy that no row has shown is never deleted.
- `keep` is the result of now, and no promise. The task cleanup does not remove such an obstacle. But if somebody removes it before the `run` of a
  standalone cleanup or a settlement, and the final checks pass, a selected target is deleted all the same, a worktree together with the copies of its row.

Always show the user the three rows and every path of the inventory before the deletion, also with a saved preference and also for a `keep` row.

`plan` returns `cleanupTargets: null` when the command cannot carry targets, for example while a paused bisect or rebase has detached the
worktree. The rows name the reason. Leave the field out of the payload then: the settlement goes on, and all targets stay.

`--target-branch` is only for a worktree without a workflow state. `prepare` refuses with `operation_open` when an earlier operation of this worktree
has already started. Finish that one with `resume`.

## 5. Audited, run and resume

```bash
python3 -B "$T3CT" audited --operation "$OPERATION_ID"                                               # standalone, once before run
python3 -B "$T3CT" run --group "$GROUP_ID" --command "$COMMAND_ID" --evidence "$D"
python3 -B "$T3CT" run --operation "$OPERATION_ID" --evidence "$D"
python3 -B "$T3CT" run --retirement "$T" --action "$ACTION_ID" --evidence "$D"
python3 -B "$T3CT" resume --operation "$OPERATION_ID" --evidence "$D"
```

For a retirement, the action `reclaim-targets` holds this command in `argv`. Replace its `{evidence}` with the folder.

Start `run` and `resume` outside of the worktree that may be deleted. The main checkout is the usual place. `audited` works inside of it too.

**Audited.** `prepare` runs before the internal cleanup of a standalone operation, so the operation alone does not prove that this cleanup has ended. Run
`audited` after the complete internal cleanup and its final audit, and before `run`. Every operation that has a target selected requires it, also one for
a worktree with a workflow state: the stage `cleaned-up` can come from an earlier cleanup. The stage, the gates and the resources are checked in addition.
It answers `{"status": "audited", "operationId": …}`, and a repetition changes nothing. It answers `refused` with `operation_unknown` when there is no such open standalone operation, with `subject_unknown` when the prepared
worktree is not there any more, and `busy` while a `run` works on the operation. A new `prepare` starts without this record.

| Answer | Do |
| --- | --- |
| `finished` | Report `rows` and `report`. A repetition returns the same rows and changes nothing |
| `evidence_needed` | Collect into a new folder (section 3) and run the same command again. `rows` shows what is done already |
| `busy` | `operation_running` or `overlapping_operation`: another process works on these targets. `liveness_unknown`: it is not proven that an earlier one has ended. Nothing was changed. Try again later |
| `no_targets` | The settlement has no selection, or a retirement owns it. Nothing to do |
| `refused` | Report `reason`. `inside_target`: start it from the main checkout. `audit_not_recorded`: finish the internal cleanup and its audit, run `audited`, and then repeat the command. `operation_unknown`: there is no such operation, or a new `prepare` has replaced it |

Each row has `status` `deleted`, `skipped`, `retained` or `pending`, with `reason` and `detail`. `attribution: "unknown"` means that the target is gone, but it is
not proven that this operation removed it.

**Open operation.** Each result is stored in `<git common dir>/t3-cleanup-targets-v1/` before the next target starts. After an interruption, `resume` finishes an
open settlement or standalone operation from the main checkout. It needs neither the worktree nor a new selection, decides finished targets never again
and never changes the record of the group. A retirement is continued with `next` instead.

`run` and `resume` of a standalone operation both answer `audit_not_recorded` and change nothing while `audited` has not run and the worktree is there
without a workflow state or with the stage `cleaned-up`. With another stage or an unreadable state they keep every target with `cleanup_unfinished` or
`evidence_unreadable`, and the operation is over. An operation with nothing selected needs no audit. Never run `audited` only to get past this answer.

Never edit or delete a file of that folder.

## 6. What is kept, and why

Every check that does not succeed keeps the target. An unknown, unreadable or missing fact counts as a failed check. A worktree is never removed with `--force`,
and a branch is deleted only at the exact expected commit.

| Kept | Reasons | What the user can do |
| --- | --- | --- |
| All three | `merge_unproven`, `pr_open`, `commits_after_merge` | Merge or close the work first |
| All three | `tracked_changes`, `untracked_changes`, `index_visibility_unknown`, `git_operation_active` | Commit or discard the changes, or end the merge, rebase or bisect |
| All three | `cleanup_unfinished`, `resource_open`, `archive_unproven` | Finish the task cleanup, the open resource or the archive |
| All three | `protected_branch`, `default_branch_unproven`, `protected_checkout`, `foreign_repository`, `ownership_unproven`, `owned_by_workflow` | Nothing: the target is protected, or its owner is not proven. The target branch of an active Project Group is protected, and so is a worktree in which an active Coordinator works |
| All three | `branch_checked_out`, `local_tip_moved`, `remote_tip_moved`, `confirmed_facts_changed` | Look at the new commits or the other checkout, then select again |
| All three | `worktree_in_use` | End the named processes or threads, then start again |
| All three | `remote_unreachable`, `remote_destination_ambiguous`, `evidence_unreadable` | Restore the access. `detail` names `git fetch` when a commit is missing locally |
| All three | `linked_machine`, `worker_retained` | Clean up on that machine, or decide about the retained Worker |
| Worktree and local branch | `ignored_files_present`, `worktree_locked`, `removal_incomplete` | Look at the named files, the lock or the rest of the folder |
| Local branch | `worktree_retained` | The branch is still checked out in the kept worktree |
| Remote branch | `pr_base_open`, `remote_rejected` | An open PR uses the branch as its base, or the server refused |
| That target | `not_selected`, `no_origin`, `already_absent` | Nothing. A branch that `origin` does not have is `already_absent` also when another reason keeps the rest |

**Active Coordinators.** All three flows look for a Coordinator of an active group in the worktree or in a folder inside of it, for the plan and again before each
target. An answer of the host that shows one there keeps all targets with `protected_checkout`. The flows differ only without a usable answer: the
standalone lane and a retirement keep all targets with `evidence_unreadable`, while a settlement goes on. **So in a settlement an idle Coordinator that
the host does not show is not protected.** A retirement leaves its own Coordinator out, whose checkout is protected in another way.

**A partial removal.** When Git could not delete the worktree completely, its row is `removal_incomplete` and the local branch stays with
`worktree_retained`. The branch on `origin` can still go. A registration that Git does not list or that is not readable counts as a part that is left.

After a deletion on `origin` the local tracking ref can remain. `git fetch --prune` removes it.

A deleted worktree cannot be restored. A deleted branch can be created again from the reported SHA as long as Git still has the commit.

## 7. The three flows

**Standalone.** `prompt --worktree`, `choose` when asked, `observe` and `prepare` before the internal cleanup, then the internal cleanup with its audit, `audited`,
and `run --operation` as the last command of the session from `mainRoot`. Never record `audited` before the audit is complete, also not after an interruption.
A worktree of an unsettled group task or of a Worker of an active retirement is kept with `owned_by_workflow`, and one in which the Coordinator of an active
group works with `protected_checkout` (section 6). A Coordinator whose thread is deleted or has no worktree protects nothing.

**Settlement.** The Main Window runs `prompt`, `choose`, `observe` and `plan`, shows the rows, and puts the returned `cleanupTargets` unchanged into the payload of
`task.settle`. `group submit` checks it and freezes it. After the settlement and the verified archive, the Dispatcher runs `observe` and
`run --group --command`. It reports the rows with the settlement milestone. If the operation is still open after one repetition, the milestone names the operation ID and
the `resume` command, and the Main Window runs it when the user asks for it.

`group submit` refuses a payload that does not fit and names one of these codes: `choice_invalid`, `profile_changed`, `source_refused`, `selection_unknown`,
`selection_mismatch`, `selection_subject`, `selection_consumed`, `identity_invalid`, `identity_mismatch`, `task_not_local`, `retirement_owned`. Nothing was published then. For
`identity_mismatch` run `observe` and `plan` again. For `profile_changed` and the codes that start with `selection_`, start again with `prompt`.

**Retirement.** One choice file serves `scope`, `collect`, `preflight` and `confirm` (`--targets`). Each Worker gets three rows in the Dry-Run and the step
`reclaim-targets` after its archive. The text of each row is in `mustInclude`. See [coordinator retirement](coordinator-cleanup.md#8-cleanup-targets).
