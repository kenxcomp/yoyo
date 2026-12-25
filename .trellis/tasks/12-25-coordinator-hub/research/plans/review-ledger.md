# Design Review Ledger (t3-tri-plan)

- **PRD Lineage**: `f6ab1d8bb874469b1f2b659388dc980ef88b3c10a713b74dfb772d48cb22f561`
- **Effective PRD**: `f6ab1d8bb874469b1f2b659388dc980ef88b3c10a713b74dfb772d48cb22f561`
- **Dirty Since Step-Back**: `1` / `3`
- **Step-Backs Done**: `1` / `1`
- **Clean Streak**: `0`

## Rounds

- **Round 1** (`full` / `initial-full`): verdict=`dirty`, design=`adaa73c9a2bab5a1351d03c348bdd9edfed8dd8b224f4c7d17e085fa2897ee2b`, prd=`f6ab1d8bb874469b1f2b659388dc980ef88b3c10a713b74dfb772d48cb22f561`
- **Round 2** (`incremental` / `incremental`): verdict=`dirty`, design=`948a53ffa701e6cb79ae0d3ab7748058d64b49e2582ac18963c5db0c1b6aaf83`, prd=`f6ab1d8bb874469b1f2b659388dc980ef88b3c10a713b74dfb772d48cb22f561`
- **Round 3** (`incremental` / `incremental`): verdict=`dirty`, design=`2a96d322562e03b1c31d2daf9bc7c9da560e9b4db4b574f7b8806cb41fd56a62`, prd=`f6ab1d8bb874469b1f2b659388dc980ef88b3c10a713b74dfb772d48cb22f561`
- **Round 4** (`step-back` / `step-back`): verdict=`dirty`, design=`09ea00993fee1c6a5389df21bd2dbd7917076abcab76899e2a0061ae46f591de`, prd=`f6ab1d8bb874469b1f2b659388dc980ef88b3c10a713b74dfb772d48cb22f561`
- **Round 5** (`incremental` / `incremental`): verdict=`dirty`, design=`5669b3eed2cbb356ca96110a7fd1e604af7b37515f3aca53872bfc05d229fceb`, prd=`f6ab1d8bb874469b1f2b659388dc980ef88b3c10a713b74dfb772d48cb22f561`

## Classes

### D1 [BLOCKER] **[RECURRING]** — Pending exclusions can hide a live question without evidence tied to that question
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The disposition preserves an actionable receipt after settlement. It misses receipts the classifier calls stale or consumed without exact disposition evidence. It also preserves the answer command in section 5 while section 6 excludes all task problems after settlement except convergence.
- **Rounds Seen**: 1, 2, 4, 5
- **Pattern**: Section 5 excludes any explicit Worker pause whose originRequest appears in flow history. While normal Dispatcher resume (delivery.py:215-225) replaces command.request with a new UUID after archiving the previous request, human-direct continuation (reconcile.py:807-821, continuation.py:722,747-752) archives the superseded run into flow.history under the SAME current request ID while keeping command.request unchanged. When a human-direct continuation raises a new live decision.required (reconcile.py:364-370), the new decision carries originKind='worker-pause' and originRequest=cur_req, while cur_req is now present in flow.history. Applying the designed rule therefore silently hides every live decision raised by a human-direct continuation, violating PRD R3.1 and I-3. | The exclusion table uses task-level, command-level, or separately read flow evidence as proof about the exact decision. Some of those facts only establish cleanup or preparation. Others can refer to a different pause. | The rule treats a request ID as the identity of one pause. A request can hold several pauses. When a human-direct continuation is reconciled, the superseded run is appended to flow history under the CURRENT request, the request does not change, and the new decision is opened with originRequest equal to that same request. The rule 'originRequest is in flow history' is therefore true for the newest, unanswered question, and the Hub hides it. This breaks PRD R3.1 and design invariant I-3.
- **Disposition Note**: A gate with a receipt ID stays visible on a settled task until exact rejection or exact application of that receipt is recorded. The lifecycle classifier is no longer used for this rule. The answer command of such a gate keeps its health rules. The same rule on the real records of this machine gives the same three visible questions as before.
- **Codified**: `I-3` | guard=`tests/test_coordinator_hub_rules.py: a real reconciliation confirmation through predecessor advancement and the two-step cleanup until its rejection is recorded, with a queued and a held answer`

### D2 [BLOCKER] — Stuck resolution commands suppress pending decisions without surfacing an abnormal Coordinator
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Section 5 ('Already answered' and 'Plan already approved') hides a decision whenever a task.resolve, plan.approve, or reconcile.confirm command has any known status other than 'rejected' (queued, claimed, permit_committed, held, dispatched, reconcile_required, completed) and promises at line 143 that 'An answered question whose command is stuck appears as an abnormal Coordinator.' However, communication/drift.py never inspects group['commands'], and communication/transport.py:47-49 stops reporting command.wake once a command leaves 'queued' or its outbox entry is acked. Section 6 lines 201-205 only flag commands that are 'held', 'reconcile_required', or 'queued' WITHOUT a bound Dispatcher. Consequently, if a resolution command gets stuck in 'queued' with a bound Dispatcher (e.g. command.wake acked before Dispatcher died), 'claimed', 'permit_committed', or 'dispatched', the decision disappears from Lens 1 and Lens 2 stays calmly 'Running' forever. Additionally, Section 5 line 133 ('a later plan.approve') does not specify how to handle missing or invalid createdAt on the decision or command.
- **Disposition Note**: Any open command older than 15 minutes marks the Coordinator, with or without a Dispatcher. A held or reconcile_required answer no longer hides its question. New evidence from real records: 14 held or reconcile_required commands all belong to settled tasks, so commands that ended with their task are ignored; 2 of about 640 finished commands needed more than 15 minutes.

### D3 [BLOCKER] **[RECURRING]** — Health scope uses the open-task predicate and drops live work
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The independent fact sources fix the former optional-source veto. The Running predicate still omits live outbox and post-delivery publication facts that the new table can already prove.
- **Rounds Seen**: 1, 2, 3, 4
- **Pattern**: Section 4 line 108 passes compute_group_drift a shallow group copy holding 'only tasks that are open or have leftovers()', and Section 6 line 169 restricts Abnormal to 'the group or one of its open tasks'. In the existing codebase, sidebar/records.py:160 computes Use.is_open via communication/groups.py:287-295 (task_is_open), which returns False when status is 'completed' because CLOSED_TASK_STATUSES includes 'completed' (communication/group_store.py:412). Before cleanup is requested, a completed-but-unsettled task also has leftovers() == [] (sidebar/records.py:164-176). By contrast, communication/drift.py:140 defines is_closed_task as ONLY cleanupIntent.settled or status in ('settled', 'closed'), deliberately keeping 'completed' tasks in scope because post-completion PR publications, human-direct continuations, receipt conflicts, unacked wakes, and Stop-breaker trips occur on completed-but-unsettled tasks. Dropping them from the shallow copy hides all of those live drift conditions behind an Idle row. | The proposed filter equates delivery completion with lack of actionable health, and the row rules treat tasks, leftovers, and open commands as the full inventory of current work.
- **Disposition Note**: One set of live conditions now drives both visibility and health. Age decides only between running and abnormal.
- **Codified**: `I-12` | guard=`tests/test_coordinator_hub_rules.py: young dispatcher.init, young notification and new PR of a delivered task before and after 15 minutes and after they end`

### D4 [BLOCKER] **[RECURRING]** — Reused readers can cross the Hub's repository boundary
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — Removing drift eliminates its unvalidated rereads. The new direct worktree path inherits a separate ownership gap. An ordinary branch switch can leave the stored state and flow in agreement while HEAD belongs to another branch. The acceptance test also requires a same-repository, wrong-task state file to remain unopened even though the proposed task check reads that file.
- **Rounds Seen**: 1, 2, 3, 4
- **Pattern**: The design treats a lock-free reader and a clean child environment as sufficient for read isolation. The selected readers continue after some directory safety failures, reopen files by path, and probe worktrees before establishing repository and task ownership.
- **Disposition Note**: One Git call proves top level, common directory, own Git directory and branch before the state file is opened; the task binding is checked after reading. The audit separates sources rejected before the open from a state file rejected after it.
- **Codified**: `I-6` | guard=`tests/test_coordinator_hub.py: opened-path audit with a switched, a detached and a foreign-task worktree and a Git directory outside worktrees/`

### D5 [SHOULD_FIX] **[RECURRING]** — One malformed nested record can hide healthy data of the same repository
- **Status**: `disposed` | **Disposition**: `moved-to-implement`
- **Resolution stage**: `implementation`
- **Reopened**: `new_evidence` — The existing implementation checks cover the previously named flow and outbox damage. They do not exercise the newly relevant confirmation settlement fields, cleanup status and source, or damaged wake acknowledgments.
- **Rounds Seen**: 1, 2, 3, 4, 5
- **Pattern**: The snapshot assumes the sidebar loader validates all fields the Hub and drift consume. It validates a narrower set. The proposed failure boundary is a child process or a missing health line, so a malformed value can stop the remaining groups in that child. | load_repository validates the containers and a few fields. Other nested values reach the Hub unchecked, and drift indexes some of them directly. An exception for one group ends the single child process, so later groups lose their group and health lines. I-8 already settles the outcome, but the child steps define no boundary per group and the A2 tests cover only a file that the loader rejects.
- **Disposition Note**: Use the existing I-3 and I-8 implementation checks to pin both the preservation of healthy data and the absence of conclusions drawn from damaged evidence.
- **Codified**: `I-8` | guard=`tests/test_coordinator_hub.py: each damaged item before a healthy item of the same group and before a healthy group`

### D6 [SHOULD_FIX] — Chinese text keys omit decision provenance and notification identity checks
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The digest binds identity and visible wording, but an unchanged visible sentence can still refer to a changed receipt, run, expected head, or approval guard. The notification check also omits the embedded notification ID and kind.
- **Disposition Note**: The key now digests the complete decision and notification records. Embedded notification ID and kind are checked.

### D7 [SHOULD_FIX] — Launch-time explanation coverage is capped without a corresponding panel contract
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The preparation command returns only the oldest 20 decisions, and the input accepts at most 50 explanations. The panel can display every pending decision. Existing decisions beyond the preparation limit always receive copy which calls them new, even after a relaunch.
- **Disposition Note**: pending has --offset, the input accepts 200 texts, a coverage policy is stated, and the fallback sentence no longer calls a decision new.

### D8 [SHOULD_FIX] **[RECURRING]** — Grace periods and stale codes do not measure the current condition
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `new_evidence` — The new stage and HEAD discharge table fixes the receipt matching cases in the ledger. It leaves out a live cleanup debt that the existing Stop integration test explicitly requires drift to report.
- **Rounds Seen**: 1, 2, 3, 4, 5
- **Pattern**: The grace rule measures the age of a related record. Several records carry the last observation or update time, or belong to an earlier Dispatcher binding. These values do not measure how long the current condition has held. | The 15-minute delay separates a short gap from a problem only if the code disappears when the condition ends and the timestamp marks its start. Two mapped codes fail this. pending_continuation_check has no liveness check, and its marker is removed only when a group convergence is applied. worktree_pr_published_unreported compares the current HEAD, while its clock is the workflow file's updatedAt. Normal work then shows as abnormal, against PRD R4.2. The design already silences late_receipt_conflict for the same reason.
- **Disposition Note**: A cleanup debt in a Stop marker counts while the same cleanup request is unsettled and has no receipt. The milestone rule is unchanged.
- **Codified**: `I-12` | guard=`tests/test_coordinator_hub_rules.py: Stop marker beside rejected, publication and previous-stage receipts, tripped twice, and after a valid discharge; two stops before a cleanup receipt, then the receipt`

### D9 [SHOULD_FIX] — PR fallback can prefer a superseded publication
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Field precedence alone does not show which PR is current. The flow keeps publication evidence from multiple points in a task, including after the Worker worktree becomes unavailable.
- **Disposition Note**: Contradictory publication records without a reliable order give a neutral text and no link. Notifications are used only for legacy transports and only for pr.published milestones.

### D10 [SHOULD_FIX] — Root resolution, coverage and loader boundary cases are not defined
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Each input root occupies a worker until its complete scan finishes. Deduplication occurs after enrichment, and usable group facts are emitted only after an eager repository load. The success model does not distinguish all early failures from an empty inventory. | Reusing sidebar/records.py (load_repository) unchanged leaves three boundary gaps in repository.py and scan.py: (1) When common_directory(cwd) fails on a broken linked worktree (sidebar/records.py:233) or permission-denied root (sidebar/records.py:241-244), load_repository returns result.common=None with unreadable=[('.', ...)], and a child killed before emitting a repository line also has no resolved common directory. Child step 2 ('the folder that owns the common directory') and Parent step 4 ('Merge results by resolved common directory') have no fallback for common=None—risking crashes or merging distinct failed roots under None—and for bare repositories (common.name != '.git'), common.parent.name displays the wrong enclosing directory. (2) When the t3-flow-v1 directory itself fails ensure_private_dir (e.g. unsafe mode 0o755), load_repository records ('t3-flow-v1', error) rather than per-task <digest>.json filenames (sidebar/records.py:124-127,263) and returns flows=[]. Checking Section 5 line 141 only by per-task flow filename would falsely suppress settled-task decisions when t3-flow-v1 itself is unreadable. (3) For completed task.launch envelopes (Section 4 line 112), load_repository logs unsafe t3-project-groups-v1/commands directories to unreadable and continues (sidebar/records.py:249-254), and _check_group (sidebar/records.py:77-93) never validates launchCommandId against SAFE_ID_RE. Reading commands/<groupId>-<commandId>.json with read_private_json alone can traverse a symlinked/unsafe commands directory or crafted launchCommandId.
- **Disposition Note**: The first child line reports the common directory, later aliases are stopped, basic facts precede slow work, output is bounded, and a coverage table defines none, ok, partial, failed and unavailable. Display names for bare and failed roots are defined.

### D11 [SHOULD_FIX] — The generic loopback handler does not supply the Hub's full request policy
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Application-level action rejection runs after generic handler parsing, and the handler applies Origin validation only to writes. Catching exceptions in state() cannot enforce either behavior.
- **Disposition Note**: A small HubHandler overrides only _handle: every POST is refused before its body is read, a supplied Origin must match on GET, and errors are fixed texts.

### D12 [SHOULD_FIX] **[RECURRING]** — Server lifetime does not own its scan children or its input channel
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — The larger input cap handles ordinary Han text but still rejects valid supplementary Unicode. The alarm ends the scan child itself without guaranteeing that a Git process it started also exits when the server cannot run cleanup.
- **Rounds Seen**: 1, 2
- **Pattern**: The server's idle deadline advances only after the application returns a result. An active scan does not keep the server alive. Its detached workers also depend on explicit parent cleanup. | Reusing webpanel/loopback.py unchanged without specifying two boundary safeguards creates concrete runtime failures: (1) Scan children run in their own sessions (start_new_session=True, Section 4 line 89), and panel.py calls loopback.serve_until_idle directly (webpanel/loopback.py:139-145). serve_until_idle installs no SIGTERM/SIGINT handler and invokes no app shutdown hook on exit, and ThreadingHTTPServer uses daemon_threads=False. When the server receives SIGTERM (e.g. PanelCLI.stop in tests/test_webpanel.py:187) or exits on idle while a scan is active, session-isolated child process groups and hanging git processes survive as orphans, violating I-7 and lines 119/326. (2) open passes validated input to serve via loopback.launch(..., payload=...) (webpanel/loopback.py:200-202), which calls json.dump(payload, proc.stdin) with default ensure_ascii=True. Every Chinese character in texts or CJK directory name in roots expands from 3 UTF-8 bytes to 6 ASCII bytes (\uXXXX), allowing a valid 300-512 KiB UTF-8 --input FILE accepted by pending/digest/open to exceed serve's 512 KiB limit (exit 2) and raise BrokenPipeError inside loopback.launch on macOS's 64 KiB pipe buffer.
- **Disposition Note**: One 1 MiB limit applies to the read bytes and to the exact form that loopback.launch sends. The child's alarm handler kills its whole process group.
- **Codified**: `I-7` | guard=`tests/test_coordinator_hub.py: SIGTERM and SIGKILL of the server during a hanging fake git leave no process`

### D13 [SHOULD_FIX] — Coordinator links check only half of the target identity
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The target is a pair of environment and thread IDs. The design verifies only the decoded thread and drops environment identity from the private inventory input. A link can have the right thread segment and the wrong environment.
- **Disposition Note**: One canonical parser serves panel and digest. The environment is checked when the group records an environment ID. Partly not taken: most real group records hold only local, and t3_project_list returns no environment ID, so requiring it would remove nearly all links. bootstrap writes thread and link together (groups.py:112-123), so the thread check detects a stale link.

### D14 [SHOULD_FIX] **[RECURRING]** — The private-output invariant contradicts verbatim original text
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The recorded examples cover a path with ASCII Users as its first component and paths with Chinese characters later. They omit absolute paths such as /项目/资料/report.md, which the previous snapshot's unqualified first-component rule covered.
- **Rounds Seen**: 1, 2, 3, 4, 5
- **Pattern**: A blanket path and token prohibition conflicts with verbatim original text in the API. The digest has no specified token handling and cannot enforce the guarantee using only its current URL and path token substitutions. | The original question, options and recommendation are free text from other agents and often hold paths and commands. The API must return them unchanged for the disclosure, so I-11 as written cannot be true, and a test written from it would contradict I-5.
- **Disposition Note**: The first folder of an absolute path can use any script. Only directly after a Chinese character it must be ASCII, because a word list with slashes has the same form. The design states this remaining limit.
- **Codified**: `I-11` | guard=`tests/test_coordinator_hub.py: table test of the hidden and kept examples in section 10 through the digest, the API and the check of supplied texts`

### D15 [SHOULD_FIX] — The mockup port leaves a conflict with the locked dot-matrix restriction
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The design instructs the implementer to keep the approved empty and error states and port the mockup. The mockup contains decorative dot-matrix graphics outside the three uses expressly allowed by the locked PRD.
- **Disposition Note**: The three decorative dotted graphics become plain line icons, because the locked rule has priority over the mockup. The plan-approval request will name this visible difference.

### D16 [SHOULD_FIX] — Queued Direct and Standard tasks misclassified as three-stage tracks due to launch payload schema mismatch
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Section 6 lines 211-212 show stages 1 to 3 (or an empty 3-stage track for queued/prepared tasks) when a local-v2 task is 'not direct, and without standard in its flow or launch record.' While a bound flow record does store record['direct'] (delivery.py:107) and record['standard'] (policy/dispatch.py:85), a queued task has no flow record yet—only its frozen task.launch envelope. In policy/dispatch.py:28, the key 'standard' is explicitly forbidden in launch payloads (require('standard' not in launch and 'critical' not in launch, 'reserved launch field')), and 'direct' is not a launch key either. Queued direct tasks carry payload['meta']['workflowTier'] == 'small-direct' (or payload.get('strategy') == 'direct'), and queued Standard tasks carry payload.get('strategy') == 'standard' (or omit strategy on a single-track launch, inheriting preferences until flow prepare runs). Checking 'not direct' and 'standard not in launch' therefore misclassifies queued Direct and Standard tasks as three-stage tasks and renders an empty 3-stage track instead of status text only.
- **Disposition Note**: Only a bound flow record can give a track. A queued task shows status text only, so launch fields are not interpreted.

### D17 [SHOULD_FIX] — An unreadable flow record makes a task look like it has not started
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: For local-v2 tasks, running, prepared and completed exist only in the flow overlay. The group entry keeps status queued from launch until it is settled. If the flow file is damaged, load_repository supplies an empty flow, which looks the same as a task that has no flow yet. The design handles this case only for the settled-decision rule (line 141). The row rules then state something false instead of showing that the progress is unknown.
- **Disposition Note**: flowUnreadable is a separate fact with its own text, no track, no folding, and no claim about the stage.

### D18 [SHOULD_FIX] — Several rows have no defined title, branch, PR or status source
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The view model requires a title, branch and PR for every Coordinator and a title for every decision. All of them come from a representative task that is defined only as the task that causes the row state. Several row states have no causing task, so view.py would have to invent the rule. The approved mockup shows an idle row with task title, branch and PR.
- **Disposition Note**: One ordered rule of seven steps defines the representative task, including the case without a task.

### D19 [SHOULD_FIX] — An acknowledged refresh can stay Running indefinitely before it is claimed
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 2
- **Pattern**: The Running rule recognizes an unclaimed refresh as work. The delayed rules cover unacknowledged delivery and open commands. A refresh can have neither after delivery is acknowledged, although its claim is still pending.
- **Disposition Note**: An unclaimed refresh of the current epoch has its own delayed problem with the createdAt of the outbox item, independent of delivery acknowledgment.

### D20 [SHOULD_FIX] **[RECURRING]** — The blocked or failed flow event is a permanent problem because it has no scope and no end
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The settlement scope addresses the historical failure in the prior round. The newly added command exception can hide a current failure while the previous answer remains dispatched.
- **Rounds Seen**: 4, 5
- **Pattern**: The row 'A flow event of blocked or failed' is an immediate problem with no task scope and no end event. The ended-with-its-task predicate covers only decisions and commands, and the unsettled-task scope at design.md:271 covers only receipts, worktrees, conflicts and markers. A flow event is a stored last result, not a live condition. Settling a task changes the group entry and leaves the event in the flow record. The recorded failure therefore outlives both the cleanup and the user's answer, which violates PRD R4.2.
- **Disposition Note**: Only an answer to the exact current failure suppresses it. The command that authorized the failing request never does, and an unclear link shows the failure.
- **Codified**: `I-12` | guard=`tests/test_coordinator_hub_rules.py: failed task before and after cleanup, blocked task with a queued answer, and a recovery that fails again while its command is dispatched`

### D21 [SHOULD_FIX] **[RECURRING]** — The drift source guard replaces the required unknown-condition behavior
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — The runtime fallback now exists, but the revision does not give it precedence over the predicates that accept those same unknown values.
- **Rounds Seen**: 4, 5
- **Pattern**: A build-time inventory check covers known codes. The revised design removes the prescribed runtime outcome and acceptance case for an unknown condition.
- **Disposition Note**: Unknown values are sorted out before any table rule sees the item, so permissive predicates cannot turn them into a problem.
- **Codified**: `I-12` | guard=`tests/test_coordinator_hub_rules.py: unknown status, kind, refresh and outbox state, event, stage and check state, each with an old timestamp, alone and beside a known problem`

## Implementation checks

- [ ] D5 [SHOULD_FIX] {"entrypoint":"python3 -B plugins/t3-workflow/scripts/t3-coordinator-hub.py digest --input FILE","expected":"Exit code 0. The healthy group's decision and progress row appear with their normal state, and the output has exactly one partial notice for the repository.","invariant":"I-8: damage in one record adds a calm notice and never hides healthy data.","scenario":"One repository has two active groups. The first by file name has a pending lead outbox item without outboxId, and in a second run a notifications value that is a list. The second group is healthy and has a pending decision."}
- [ ] D5 [SHOULD_FIX] {"entrypoint":"python3 -B plugins/t3-workflow/scripts/t3-coordinator-hub.py digest --input FILE and authenticated GET /api/state","expected":"Both outputs retain the healthy questions and the old outbox problem, show one partial notice for the affected repository, and show neither a false convergence exclusion nor a false conflict.","invariant":"I-3 and I-8 require damaged evidence to prove neither a decision exclusion nor a definite problem, and healthy facts remain visible.","scenario":"Replace each named nested field in turn after creating valid records with the real writers. Include an independent old outbox item and valid questions in the same and next groups."}
- [ ] D5 [SHOULD_FIX] {"entrypoint":"python3 -B plugins/t3-workflow/scripts/t3-coordinator-hub.py digest --input FILE and authenticated GET /api/state","expected":"Both outputs preserve the healthy questions and independent outbox problem with one partial notice. The damaged convergence does not hide a question, and damaged receipt or acknowledgment evidence does not establish a definitive wake state.","invariant":"I-3 and I-8 require that damaged evidence cannot prove a decision exclusion or definite problem and that unrelated facts remain visible.","scenario":"Create real records, then corrupt one confirmation settlement binding, one cleanup receipt status or source, or one wake acknowledgment tuple field at a time. Include an independent old outbox problem and healthy questions in the same and next groups."}
- [ ] D8 [SHOULD_FIX] {"entrypoint":"python3 -B plugins/t3-workflow/scripts/t3-coordinator-hub.py digest --input FILE","expected":"The Coordinator is abnormal with the Stop marker sentence, and compute_group_drift reports stop_breaker_tripped for the same records. After a new non-rejected receipt for that stage and HEAD is published, the marker problem is gone in both.","invariant":"I-12: the stop_breaker_tripped row agrees with drift.py except for the listed differences, and a rejected receipt never proves that a milestone was reported.","scenario":"A local-v2 Worker is at stage2-calibrated. Its only receipt at the current HEAD is in rejectedReceipts, and its Stop marker holds milestone:stage2-calibrated:<HEAD> with a recordedAt more than 15 minutes old."}
