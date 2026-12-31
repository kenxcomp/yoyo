# Design Review Ledger (t3-tri-plan)

- **PRD Lineage**: `6c3112cce0a32f8b1fb2f279ce4ebb26c936561265d1203f50877c151f4ae869`
- **Effective PRD**: `6c3112cce0a32f8b1fb2f279ce4ebb26c936561265d1203f50877c151f4ae869`
- **Dirty Since Step-Back**: `1` / `3`
- **Step-Backs Done**: `1` / `1`
- **Clean Streak**: `0`

## Rounds

- **Round 1** (`full` / `initial-full`): verdict=`dirty`, design=`036e3696bb4d8d1e721d43daf3ad9e8d288ce03d20c92b2f16e22197fb8610d4`, prd=`6c3112cce0a32f8b1fb2f279ce4ebb26c936561265d1203f50877c151f4ae869`
- **Round 2** (`incremental` / `incremental`): verdict=`dirty`, design=`a53ac6bba510ac0d9b8b25b6a3811768007fb0574127b0be0f2e0ed19be79ca5`, prd=`6c3112cce0a32f8b1fb2f279ce4ebb26c936561265d1203f50877c151f4ae869`
- **Round 3** (`incremental` / `incremental`): verdict=`dirty`, design=`44e5fbc6896ea37a49c89a8af44996a841f48b8a4a495cb70152584758996273`, prd=`6c3112cce0a32f8b1fb2f279ce4ebb26c936561265d1203f50877c151f4ae869`
- **Round 4** (`step-back` / `step-back`): verdict=`dirty`, design=`4b34a8f161ea02b2b49ca9a09937433a0febdae647273be71d03fc1f0a662ea6`, prd=`6c3112cce0a32f8b1fb2f279ce4ebb26c936561265d1203f50877c151f4ae869`
- **Round 5** (`incremental` / `incremental`): verdict=`dirty`, design=`7fce1c478a767e3d122c5658ba1328902b7645652861a84e2824155cdfbcf5b5`, prd=`6c3112cce0a32f8b1fb2f279ce4ebb26c936561265d1203f50877c151f4ae869`

## Classes

### D1 [BLOCKER] **[RECURRING]** — Required external evidence has no producer, input contract, sufficiency rule or exemption
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — Rejecting truncated pages fixes one sufficiency check. The new evidence is that the existing collection loop obtains only evidence for requests returned by collect, while the design defines the additional request and resume protocol only after an executor action exists. A keep row produced by missing evidence creates no action that could request the missing reads. || The Round 3 revision added the missing truncated: false check for D1, but in the same sentence added a requirement that every pull_request_list page names the repository of the bound destination. Existing repository readers and host fixtures prove that pull_request_list pages do not include a repository field. || The previous disposition correctly closed the case of truncated: true with a null cursor. It extended the rejection to all pages, which contradicts the existing complete-chain reader and the existing retirement fixture. Without gh, a repository whose list needs more than one page can never supply usable PR evidence. After two collections all three targets are retained with evidence_unreadable, although the caller collected everything that was requested.
- **Rounds Seen**: 1, 2, 3, 4
- **Pattern**: The design mandates fresh headRepository verification, a complete relevant PR branch search that cannot be replaced by a recorded URL, and live origin symbolic-HEAD/task-tip/target-tip observations before every deletion and inside retirement preflight/confirm, but omits how those observations are collected in all three entry points. In retirement, evidence collection skips branch search whenever a recorded PR URL exists, omits headRepository/headRepositoryOwner from PR_FIELDS, fails to verify gh pagination completeness, stops requesting PRs for a Worker once Phase A removes its worktree, and runs preflight/confirm/next offline under isolate_environment(). Outside retirement, scripts/t3-cleanup-targets.py is a Python CLI that cannot invoke host MCP pull_request_* tools and has no defined PR-observation input contract. || The design makes positive evidence mandatory and maps every gap to retention or to an empty selection, but it does not say which observations are sufficient or who collects them. Three mandatory facts are affected. (1) Exclusive use: listing rows have no path, and in the standalone lane the invoking thread and its agent process are themselves active in the target worktree. (2) Pull request state: the executor needs fresh PR evidence, but outside retirement nobody is assigned to collect it. (3) Explicit choice: human message evidence is defined only for the numbered fallback. An answer in the native multi-select dialog is no user message, and the current retirement contract rejects dialog answers as proof. Followed literally, the standalone worktree and native picker paths always delete nothing. An implementer would otherwise have to invent an exemption in a destructive check.
- **Disposition Note**: Page rule of autonomous/pr_evidence.py without invented fields, and one observation contract for planning and execution.
- **Codified**: `I-9` | guard=`tests/test_cleanup_targets_evidence.py: host page chains in the real shape, and a no-gh run of scope, collect, preflight and confirm`

### D2 [BLOCKER] **[RECURRING]** — Retirement state machine for target actions is not defined for retries, archived Workers and retained results
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The revision settled what a retained receipt does, but it put a host capability failure into the void group. The probe runs only directly before the removal, so preflight cannot disclose the failure. On a host without a complete lsof answer, the user confirms the plan, the Worker is cleaned and archived, and the retirement then halts with confirmation_void. No confirmed fact has changed. Each further Worker with a selected worktree can cause another halt and another Dry-Run with a new code. This also contradicts design.md:236, which says that hosts that cannot establish exclusive use retain the worktree.
- **Rounds Seen**: 1, 2, 3, 4
- **Pattern**: Three coupled mismatches between the design and the existing retirement execution engine make Phase A target actions unimplementable as written: (1) design.md keys journal bindings by issued action identity, but retirement/execute.py:471 hashes self.data['revision'] into action['id'], so attempt 2 on retry gets a different action ID and cannot reconcile attempt 1's physical attempt; (2) retirement/plan.py:94-96 emits zero steps when lane is NONE or view.row is None, while retirement/facts.py:341-345 leaves view.row as None for every archived Worker (both already-archived Workers and newly archived Workers immediately after archive-worker completes), causing plans.steps() and still_open() to drop remaining target actions right after archiving; (3) design.md never settles whether an authorized target that is retained at execution time due to conditions outside _compare() (e.g. remote_unreachable, worktree_locked, worktree_in_use, removal_incomplete) marks the step reached-as-retained (cascading worktree_retained to localBranch and letting Phase B/C/D finish) or halts/voids the retirement confirmation. || The design defines how a planned retention stays retained and how a proven deletion is projected into the baseline. It does not say what happens when a confirmed removal is executed and the durable receipt says retained, for example remote_unreachable, worktree_locked or removal_incomplete. The current protocol consumes an outstanding step only when the facts show its target state. Any other result ends in a stored halt or one repetition. Whether a retained receipt consumes the action, whether the dependent local branch action is still issued, and whether phases B to D continue are open decisions that change what the user has confirmed and sees.
- **Disposition Note**: A failed observation never voids. Process probe failures map to evidence_unreadable.
- **Codified**: `I-10` | guard=`tests/test_retirement_targets.py: lsof missing, timed out or incomplete leads to retention and the next step`

### D3 [BLOCKER] **[RECURRING]** — Picker answers have no defined provenance, binding or admission check
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — One live picker and one use per reply prevent reuse across two picker records. They do not establish which question a later number answers or whether the submitted flags match that answer. The baseline message guard verifies author and queue provenance, and the submission digest protects caller-supplied flags only after admission.
- **Rounds Seen**: 1, 2, 3, 4
- **Pattern**: The design requires direct human message evidence for numbered fallback, states that a claimed user-confirmed string does not supply a new target choice, and requires group submit to validate cleanupTargets provenance and authorization on admission. However, t3-flow.py group submit takes no message-evidence input, communication/ is forbidden from importing retirement (where human_failure lives), host multi-select picker answers (PRD Decision 3 / R7) return inside the active assistant run rather than as standalone web/mobile user_message records, Kerrigan replies arrive via senderThreadId != None after kerrigan accept --reply, and PRD R8 permits autonomous-policy/standing-rule task.settle to carry a saved dontAskAgain: true profile while forbidding explicit user selections. || The design requires direct human evidence, but leaves its authoritative source, binding, and reuse rules unspecified. An old human reply such as 1 does not prove a selection for the current picker. In grouped settlement, the caller supplies the payload and lead ID. Freezing the envelope protects it after admission but does not authenticate the initial selection. Retirement passes normalized choices without defining how admission distinguishes a picker answer from an agent-supplied choice. This leaves R7-R9 and I-2 without an enforceable admission contract.
- **Disposition Note**: The reply must directly follow the prompt turn, and admitted flags equal the sealed flags.
- **Codified**: `I-2` | guard=`tests/test_cleanup_targets_choice.py: intervening numbered question, and a payload with other flags than the record`

### D4 [BLOCKER] — Missing pre-cleanup expected-SHA freeze contract for task.settle/standalone and missing active-group/retirement guard in standalone mode
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Invariant I-6 requires fixing the expected full task tip SHA before internal cleanup, but neither ordinary task.settle nor standalone specifies how that pre-cleanup SHA is durably frozen and verified against the live worktree before internal cleanup starts. Additionally, standalone task cleanup has no executor-enforced check rejecting deletion when repository records show the worktree is owned by an active/unsettled Project Group task or an active Coordinator retirement ledger, allowing a standalone invocation to destroy a grouped worktree and its private t3-workflow-state.json before settle-cleanup and archive-worker.
- **Disposition Note**: payload.cleanupTargets.identity validated live at submit; prepare before Step 1; owned_by_workflow guard.

### D5 [SHOULD_FIX] — Veto scope of the safety conditions is incomplete, and the order of the merge checks rejects merged branches
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: design.md:47 places a commits_after_merge rejection BEFORE calling the shared merge_proof logic. When a branch had an earlier merged PR #1 (head C1) and then a follow-up commit C2 that was itself genuinely merged (either via a second merged PR #2 at C2 on the same branch, or via an ancestor merge into the verified target ref), checking C1 < C2 before checking ancestor and newer merged PRs falsely rejects the merged branch as commits_after_merge. Separately, design.md:11,49,53 does not explicitly confirm that a verified-absent origin/<branch> (local-only or GitHub auto-deleted branch) is not a divergence for local removals, nor classify which reason codes in the table are shared vetoes vs worktree-only vs local-only vs remote-only. || Locked Decision 5 says that in every mode neither the worktree nor the local or remote branch may be deleted if the worktree has uncommitted or untracked changes, or if the branch is checked out in another active worktree. I-4 attaches cleanliness only to worktree removal ('Worktree removal also requires exclusive use and complete cleanliness evidence'). I-5 then keeps the remote eligible after 'a local-only refusal' and names only origin divergence as an example of a shared failure. The remote step lists only ref, destination and lease checks. An implementer following this text deletes the remote branch in cases where the locked rule forbids it. R16 makes the remote decision independent of the local result. It does not waive the shared safety conditions of Decision 5.
- **Disposition Note**: Veto column for every reason code and the fixed merge evaluation order.

### D6 [SHOULD_FIX] — Model-settings panel wire contract contradicts itself on action=policy vs shared-file cleanup revision refresh and lacks verified-Git projectKey plumbing
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: design.md:21 binds cleanup.revision to [projectKey, full strategy.json], while policy/preferences.py:103 binds policy.revision to [keys, full strategy.json]. Because both revisions hash the full document with different scope keys, any action='policy' save invalidates state.cleanup.revision in the browser, yet design.md:25 simultaneously demands refreshing both projections from the same stored snapshot after either save AND keeping existing panel response shapes at their current boundaries. In the real code, Settings.change(action='policy') returns the bare save_preferences() dict (asserted directly by test_profiles.py and assigned to state.policy by profiles.js:424), and profiles.set_preferences(self.keys, request) receives only self.keys—where Settings.__init__ hashes a plain directory path when outside a Git repo—so it cannot distinguish a verified Git project key.
- **Disposition Note**: Additive wire contract with git_project_key.

### D7 [SHOULD_FIX] — Ordinary task.settle recovery lacks a positive already-archived verification predicate
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: design.md:79 states that an ordinary Dispatcher runs reclamation after verified archive, that archive refusal, reversal, or unverifiable recovery retains the targets, and that a recovered settled intent resumes archive verification and journal reconciliation. However, in sidebar/archive.py, once a Worker was archived before a Dispatcher crash (e.g. crash between worktree deletion and branch deletion, before group complete), re-running archive-worker returns calls=[] with reasons=['already_archived', 'thread_not_listed'] and archive-check refuses with incomplete_evidence because before['archived'] is not False. Without defining a recovered-archive predicate for ordinary task.settle, recovery misclassifies an already-archived Worker as archive refusal/unverifiable recovery and spuriously retains the remaining targets.
- **Disposition Note**: Exact archive proof for the turn of the archive and for a recovery.

### D8 [BLOCKER] — Ref deletion compares the SHA without fixing the mutation destination
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The executor checks the target identity and then hands Git a name it resolves again. The local delete can dereference a task ref that became symbolic after the check. If its referent has the expected SHA, the comparison can succeed against a protected branch. The remote delete names origin again, so a configuration change can redirect the lease to a different repository with the same ref and SHA. This violates R12, R14, and R17.
- **Disposition Note**: --no-deref, one literal URL for probe, push and readback, routing digest compared before the push.

### D9 [BLOCKER] — An issued retirement action can outlive the facts that authorized it
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The plan binds supporting facts, but the executor is told to verify the outstanding action and current safety. Those checks can both pass after a material fact changes. For example, origin's default branch can change after next issues a deletion while the task branch remains non-default and its SHA still matches. Detecting the change on the following next call cannot prevent the deletion. R10 requires changed facts to void the confirmation before the mutation.
- **Disposition Note**: Bound facts are listed and compared before each mutation; confirmed_facts_changed voids the confirmation.

### D10 [SHOULD_FIX] **[RECURRING]** — Recovery does not define when observed absence can advance retirement
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — The disposition defines how to import a terminal row from an earlier operation, but leaves out a durable attempt stranded by result_unknown. The existing retirement engine stores that halt and returns it on subsequent next calls. The new resume command excludes retirement operations, so the terminal row required by a fresh preflight has no producer.
- **Rounds Seen**: 1, 2, 3, 4, 5
- **Pattern**: A durable attempting record can exist before Git starts. If the process stops at that point and another actor removes the worktree, recovery sees the same absence as after an unacknowledged successful removal. The design records observed absence in both cases but does not define whether that receipt may consume the outstanding action and project the missing-worktree transition. Misclassifying it could authorize the remaining branch deletions or unnecessarily invalidate a recoverable operation under R18 and R22.
- **Disposition Note**: A fresh preflight accepts the sealed attempt of a halted retirement as already_absent with unknown attribution, after identity, complete absence and ended processes are proven. Remaining branches need the new confirmation.
- **Codified**: `I-7` | guard=`tests/test_retirement_targets.py: both runs end before the terminal row, result_unknown, new preflight and confirm reclaim the remaining branches; without an attempt they stay`

### D11 [SHOULD_FIX] **[RECURRING]** — Target disclosures leave the legacy retention rows in conflict
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — The revision removes the old contradictory unconditional rows, but leaves the final join between frozen plan dispositions and execution results undefined.
- **Rounds Seen**: 1, 2
- **Pattern**: The design adds explicit target rows without specifying how those rows replace the unconditional Worker worktree and branch entries in stays. A target-aware Dry-Run could say the same worktree will be deleted and will stay. The final summary can carry the same contradiction because it reuses stored stays. This conflicts with R21 and the PRD's retained-items behavior.
- **Disposition Note**: The final rows start from the frozen plan rows and are replaced by terminal journal rows, rendered once.
- **Codified**: `I-10` | guard=`tests/test_retirement_targets.py: one row per target in the Dry-Run and in the summary gate for empty and mixed choices`

### D12 [SHOULD_FIX] **[RECURRING]** — Blocking on every ignored entry makes local removal unreachable for ordinary task worktrees
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The copy exception makes ordinary worktree removal reachable. It also introduces a removable class of ignored content outside the defined disclosure and comparison contract. The legacy Dry-Run inventory is an abbreviated advisory entry, so preserving it does not fill the new gap.
- **Rounds Seen**: 1, 4
- **Pattern**: Every surviving ignored entry blocks the worktree, and a retained worktree also retains its local branch. The internal cleanup is told to preserve exactly the ignored content that this workflow creates: .trellis artifacts, review ledgers and any directory whose files cannot be attributed one by one. Two of the three targets can therefore never be reached for such tasks, and the design offers no path that would allow them. Retirement is stricter still. An entry that is ignored at Dry-Run time keeps the worktree retained even if the confirmed cleanup removes that entry minutes later. Registered build outputs are such entries. The Coordinator archives itself at the end of the run, so there is no ordinary later retirement that would pick up the leftover.
- **Disposition Note**: Frozen and disclosed inventory of ignored entries for every removable worktree row.
- **Codified**: `I-4` | guard=`tests/test_cleanup_targets_executor.py: new copy after the freeze, and a missing path in the disclosure gate`

### D13 [OPTIONAL] — Reusing the existing Git isolation drops environment-based remote authentication
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `advisory`
- **Rounds Seen**: 1
- **Pattern**: The design reuses the existing Git readers for a component that now needs network access. The existing isolation deletes every GIT_ variable, including GIT_SSH_COMMAND and GIT_ASKPASS. For users who authenticate this way, origin looks unreachable. Because default-branch protection and tip comparison also need origin, the local branch can be retained as well, with a reason that hides the cause.
- **Disposition Note**: Environment rule for network Git calls.

### D14 [BLOCKER] **[RECURRING]** — The standalone process exemption includes unrelated sibling processes
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The Round 2 disposition replaced the overly broad shared-shell ancestor exemption with a provider-process identification rule that assumes the host thread read supplies an OS program name for the provider, which contradicts the actual thread read schema in the repository.
- **Rounds Seen**: 2, 4
- **Pattern**: An ancestor working inside the target can own unrelated descendants. For example, an interactive shell in the worktree can start a background process and then launch the standalone session. The proposed exemption includes the background process through the shared shell. A host record identifying the current thread cannot establish ownership of its sibling process, so the worktree may be removed while that process uses it.
- **Disposition Note**: Exemption limited to the executor, its descendants and its direct ancestors.
- **Codified**: `I-4` | guard=`tests/test_cleanup_targets_executor.py: sibling below a shared shell or runtime gives worktree_in_use`

### D15 [BLOCKER] — The executor does not veto an unfinished Git operation in its own target worktree
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 4
- **Pattern**: A clean index and worktree, merged HEAD, and cleaned workflow manifest do not establish that Git has no operation in progress. A linked worktree paused during a bisect can have a clean detached HEAD at an already merged commit. The design allows worktree-only removal for detached checkouts and mentions in-progress Git state only for branch reservations. There is no shared veto for unfinished Git state in the worktree being reclaimed.
- **Disposition Note**: Shared veto git_operation_active from the private Git directory.

### D16 [SHOULD_FIX] — The advertised recovery of an unresolved settlement needs the worktree that it may have removed
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 4
- **Pattern**: When the executor ends twice without terminal rows, the Dispatcher completes the command and names /t3-task-cleanup in the task's thread as the way to finish. That lane needs the live worktree and a current thread attached to it. The unresolved operation can already have removed exactly that worktree. The recovery route therefore depends on the resource whose removal made recovery necessary. || If the executor removes the worktree and then fails to record the result or finish a branch step on both Dispatcher attempts, the Dispatcher completes the group command. The milestone sends the user to standalone cleanup in the archived task's thread. The specified standalone path starts by reading live worktree identity and later runs status and df in that checkout. The directory and private Git state can already be gone.
- **Disposition Note**: resume by operation ID from the main checkout, also after the command is completed.

## Implementation checks

