# Design Review Ledger (t3-tri-plan)

- **PRD Lineage**: `ae490aa892c29f2be2ece37d4627485c68a6328b305cd46bb5006c6c8ac9ba89`
- **Effective PRD**: `ae490aa892c29f2be2ece37d4627485c68a6328b305cd46bb5006c6c8ac9ba89`
- **Dirty Since Step-Back**: `1` / `3`
- **Step-Backs Done**: `1` / `1`
- **Clean Streak**: `0`

## Rounds

- **Round 1** (`full` / `initial-full`): verdict=`dirty`, design=`0314756a60c0a13f3a4a899eb74d1249277749681158653a9545ac3e7c66ff67`, prd=`ae490aa892c29f2be2ece37d4627485c68a6328b305cd46bb5006c6c8ac9ba89`
- **Round 2** (`incremental` / `incremental`): verdict=`dirty`, design=`8d90f34fceda824bfd548776f59a279bc82032e8b80e0740f2c4a6ab9912179e`, prd=`ae490aa892c29f2be2ece37d4627485c68a6328b305cd46bb5006c6c8ac9ba89`
- **Round 3** (`incremental` / `incremental`): verdict=`dirty`, design=`6a0b238fde846b82770ac49b54341295231836f5f02e78d4e774571f650eac92`, prd=`ae490aa892c29f2be2ece37d4627485c68a6328b305cd46bb5006c6c8ac9ba89`
- **Round 4** (`step-back` / `step-back`): verdict=`dirty`, design=`cceb414e25c30c7ebeaee0b9053cd7e17f60786d50a181868ac039bc1288e973`, prd=`ae490aa892c29f2be2ece37d4627485c68a6328b305cd46bb5006c6c8ac9ba89`
- **Round 5** (`incremental` / `incremental`): verdict=`dirty`, design=`c869b8ed7a9ae5507ea98f4467d3f1e00b4a0905b066763f5d999f9552a2977e`, prd=`ae490aa892c29f2be2ece37d4627485c68a6328b305cd46bb5006c6c8ac9ba89`

## Classes

### D1 [BLOCKER] **[RECURRING]** — Windows crash recovery lacks a defined terminal-state proof when a runner dies and its named Job Object disappears
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — [slot2] The pre-attachment rows resolve the prior omission. The cross-session row introduced in round 2 can still report group_ended when a job is inaccessible from the observer's session. Runner and leader absence does not establish that descendants have exited while another handle keeps the job open. | [slot3] The pre-attachment rows were added, but other reachable combinations have no result. For a same-session missing job, the table covers only an ended runner with an ended leader and a living runner with an ended leader. It omits a leader that is still terminating and a runner whose state is unknown. The timeout order at design.md:78 produces the first case: it returns while the leader is alive, closes the job and leaves recovery to a later observer. The is_pending value is therefore undecided, and it determines whether recovery waits or returns RETAINED. Separately, a non-empty verified job whose leader has exited before any witness was recorded falls into the UNKNOWN row, so a managed timeout sends no signal.
- **Rounds Seen**: 1, 2, 4
- **Pattern**: The design persists a session-local job name and describes how to prove an open job is empty. It leaves unspecified how an independent observer proves closure after the last handle and the job object have disappeared.
- **Disposition Note**: Step-back simplification: replaced the enumerated table with an 8-row total Windows observe() function with explicit fail-closed default, removed the unsafe wall-clock cross-session reboot row, made open job ownership depend solely on recorded random name + verified TokenUser owner + caller/ancestor exclusion (fixing leaderless open-job ownership), and added the same-session terminating-leader/unknown-runner pending row.
- **Codified**: `I-104` | guard=`test_pre_attachment_claim_and_vanished_job_recovery`

### D2 [BLOCKER] **[RECURRING]** — Unspecified Windows security policy, trust anchors, and directory-creation contract for preferences, single-path group_store wrappers, and bare-mkdir callers
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — [slot2] The disposition defines how preferences initialize a missing .config. It leaves autonomous permit and lead rotation pointing at a possibly missing .config or T3_AUTONOMOUS_STATE_DIR. Neither call necessarily opens preferences first. | [slot3] The design preserves each POSIX call site's permission checks and also replaces these mkdir calls with ensure_private_dir, which rejects any final directory with group or other mode bits. Applied to the autonomous base directory, it refuses a base that the released shell script creates with mode 755 under umask 022. Applied only to the lock parent, it can leave the project directory open, which the existing code deliberately prevents. The anchors are also undefined when T3_AUTONOMOUS_STATE_DIR or the .config directory does not exist, because first-use creation is specified only for preferences.
- **Rounds Seen**: 1, 2, 4
- **Pattern**: Mandating an anchor-to-leaf handle-pinned walk and strict TokenUser-owner protected-DACL verification without defining the Windows policy for shared configuration paths or how single-path public wrappers resolve their anchor
- **Disposition Note**: Step-back split: removed unlisted Phase 1b autonomous callers (communication/group_commands.py:388-390 and communication/lead_rotate.py:315-317) from Phase 1a so directory hardening stays strictly within the nine adopted modules and preserved POSIX ancestor behavior.
- **Codified**: `I-102` | guard=`test_preferences_fresh_home_anchor_creation_and_unsafe_anchor_rejection`

### D3 [BLOCKER] **[RECURRING]** — Unresolved Windows job-handle handoff, signal delivery status, and pgid-only fallback gaps across process_identity.py, stale_run.py, and test_gate.py
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — [slot1] Round 3 replaced boolean delivery with a 3-state status ('delivered' | 'unavailable' | 'not_attempted'), fixing the inconclusive-ownership polling regression, but design.md:100 and :113 still instruct stale_run._signal to call a new process_identity.signal_group_with_delivery entrypoint instead of process_identity.signal_group. Four existing test fixtures in suites mandated to RUN on both Windows and POSIX CI (design.md:140-141) patch process_identity.signal_group directly to intercept stale_run._signal, and design.md neither preserves routing through signal_group nor updates those four patches. Following design.md literally causes TimeLimits.test_signal_times_of_a_group_that_never_ends, Recovery.recover, and EndOfRun to bypass their mocks and fail, while Recovery.abort's assertFalse(sent.called) silently stops guarding real signal delivery. | [slot2] The three delivery statuses handle unavailable delivery and inconclusive ownership. The design still treats a verified job and a shared console as sufficient to address CTRL_BREAK_EVENT, without requiring proof that the original console group is still the target. The same-handle guarantee applies directly to TerminateJobObject.
- **Rounds Seen**: 1, 2, 3, 4
- **Pattern**: Binding Windows group identity to a random Job Object name in groupStart while leaving process_identity.signal_group, stale_run._signal, _observe_without_list, and end_timed_out_run on integer-pgid and Observation-only contracts
- **Disposition Note**: Step-back simplification: deleted parallel signal_group_with_delivery and kept process_identity.signal_group(..., on_delivery=None) -> Observation as the sole module-level signaling seam (preserving all 4 existing test patches transparently), and restricted Windows CTRL_BREAK_EVENT to freshly verified live leader + positive shared-console group proof.
- **Codified**: `I-103` | guard=`test_unmanaged_windows_timeout_unavailable_ctrl_break_skips_graceful_wait`

### D4 [SHOULD_FIX] **[RECURRING]** — Contradictory Windows launch handle-lifetime and teardown ordering across invocation_error.py, test_gate.py, and t3-test-gate.py
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `unresolved` — [slot2] The has_ended guard removes the unbounded leader wait. The incomplete timeout path still reaches launch.close only after two reader joins, adding up to four seconds before the kill-on-close backstop when the tree holds both output pipes. The new pre-join cleanup applies only to normal exit.
- **Rounds Seen**: 1, 2, 3, 4
- **Pattern**: Requiring launch/process/job handles to stay open through timeout settlement and signal-forwarding disablement while also requiring normal-exit tree termination before reader join, which conflicts with the call order of _tee, end_timed_out_run, and run_managed_with_tee
- **Disposition Note**: Step-back simplification: unified pre-join launch.cleanup_after_exit() (terminating remaining job processes and closing the job handle before t_out/t_err joins) for BOTH normal exit and incomplete timeout while keeping TimeoutEnd.group_ended untouched for settle_timed_out_run and subsequent recover_marked_timeout.
- **Codified**: `I-104` | guard=`test_timeout_incomplete_marker_and_post_close_recovery`

### D5 [BLOCKER] **[RECURRING]** — Blind spot in store.is_absent and test_gate path checks: stat.S_ISDIR(lstat()) and Path.is_symlink() silently follow Windows NTFS directory junctions
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `new_evidence` — The new check can reject a junction in the candidate scan, yet pass 2 can still load the same state as a direct host. The Git directory was already resolved, so a leaf check cannot recover evidence of a junction traversed earlier. The dispatch-marker branch also reads the marker's parent state path separately from the checked scan.
- **Rounds Seen**: 1, 4, 5
- **Pattern**: Relying on POSIX-oriented lstat/is_symlink predicates outside the new checked-open helpers, which treat Windows NTFS directory junctions (FILE_ATTRIBUTE_REPARSE_POINT / IO_REPARSE_TAG_MOUNT_POINT) as ordinary directories
- **Disposition Note**: Unified all Windows workflow-state reads in policy/test_gate.py:discover_context (candidate scan :2408-2416, direct-host raw gitDir :2274-2285,2433-2442, and dispatch-marker parentStateFile :2350-2351,2462-2465) through one gitCommonDir-anchored pinned workflow-state reader validating every relative component before resolving reparse points.
- **Codified**: `I-102` | guard=`test_junction_rejection_across_store_markers_and_discovery`

### D6 [SHOULD_FIX] **[RECURRING]** — Missing Windows hStdInput handle-inheritance contract for STARTUPINFOEX PROC_THREAD_ATTRIBUTE_HANDLE_LIST
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Mandating CreateProcessW with STARTUPINFOEX and an explicit standard-handle inheritance list without defining how hStdInput is constructed when parent stdin is absent, invalid, or non-inheritable
- **Disposition Note**: Codified verified STARTUPINFOEX hStdInput duplication, headless NUL fallback, handle deduplication, and parent cleanup under I-103.
- **Codified**: `I-103` | guard=`test_windows_startupinfoex_hstdinput_duplication_and_nul_fallback`

### D7 [SHOULD_FIX] **[RECURRING]** — Delete sharing alone does not guarantee os.replace (MoveFileExW) succeeds over an open lock-free reader on Windows
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: The plan relies on delete sharing to let lock-free readers coexist with replacement. CPython's Windows os.replace uses MoveFileExW, which can reject replacement while a destination reader remains open despite delete sharing.
- **Disposition Note**: Codified verified checked-reader immediate handle close and bounded os.replace retry/exhaustion under I-101.
- **Codified**: `I-101` | guard=`test_windows_checked_reader_and_atomic_replace_retry_exhaustion`

### D8 [SHOULD_FIX] **[RECURRING]** — Case-distinct command IDs collide on default NTFS
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `revision_induced` — [slot2] The revision now checks exact legacy IDs before canonical publication. Following its payload comparison literally can reuse an exact-ID legacy envelope with different command metadata or a different standing decision, even though the authoritative entry records the digest of the incoming full envelope. Verified reload would then refuse the entry.
- **Rounds Seen**: 1, 2, 3, 4
- **Pattern**: Project groups use case-sensitive command IDs as dictionary keys and embed those same IDs verbatim in immutable filenames. Default NTFS resolves names that differ only by case to the same file.
- **Disposition Note**: Step-back simplification: deleted the revision-induced '@'-hashed Windows command filename namespace and legacy fallback completely; kept the single existing {group_id}-{command_id}.json filename on every platform with existing full-envelope digest conflict refusal at group_store.py:263-265 before group mutation.
- **Codified**: `I-4` | guard=`test_windows_case_distinct_command_id_fails_closed`

### D9 [SHOULD_FIX] **[RECURRING]** — Git path output is decoded with the Windows locale encoding before every store and gate lookup
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Rounds Seen**: 1
- **Pattern**: Subprocess calls use text=True without an encoding, so UTF-8 paths printed by Git are decoded with the ANSI code page on the supported Python versions.
- **Disposition Note**: Codified verified explicit UTF-8 Git path and helper subprocess decoding under I-101.
- **Codified**: `I-101` | guard=`test_windows_non_ascii_worktree_utf8_git_decoding`

### D10 [SHOULD_FIX] **[RECURRING]** — The design omits the exact native Windows test list and exclusions that the PRD requires
- **Status**: `disposed` | **Disposition**: `adopted`
- **Resolution stage**: `design`
- **Reopened**: `new_evidence` — The prescribed isolate_home() replacement always sets T3_WORKFLOW_METRICS. With the default value of 0, the test cannot observe the saved opt-in. With a value of 1, its initial opt-out assertion fails. The extracted suite also seeds strategy files using ordinary mkdir and write_text, which do not establish the protected DACL required by the design.
- **Rounds Seen**: 1, 2, 3, 4, 5
- **Pattern**: Concrete test selections and adaptations were condensed into 'portable' categories, leaving required coverage to the implementer's judgment.
- **Disposition Note**: Updated test_preferences_native fixture specification to preserve required Windows environment variables and redirect HOME/XDG_CONFIG_HOME/USERPROFILE (asserting Path.home() == tmp_home) while leaving T3_WORKFLOW_METRICS unset for file-backed metrics opt-in assertions (:298-351) and seeding valid strategy fixtures via platform_compat protected creation.
- **Codified**: `I-101` | guard=`test_windows_ci_target_manifest_completeness`

### D11 [SHOULD_FIX] **[RECURRING]** — Native timeout acceptance must verify job-wide exit beyond the leader wait
- **Status**: `disposed` | **Disposition**: `moved-to-implement`
- **Resolution stage**: `implementation`
- **Rounds Seen**: 1
- **Pattern**: The design requires job-bound group facts, but its tests do not explicitly exercise the timeout path where the leader has exited and a descendant remains. The existing timeout path still makes a final group-absence query with only a numeric PGID.
- **Disposition Note**: Run the native timeout integration with an in-memory CAS and live native process inspection. Assert the live-descendant and empty-job outcomes separately.

### D12 [SHOULD_FIX] **[RECURRING]** — Executable-name normalization needs explicit adoption and verification across policy/test_gate.py classifiers, tampering checks, and invocation_error.detect_runner
- **Status**: `disposed` | **Disposition**: `moved-to-implement`
- **Resolution stage**: `implementation`
- **Rounds Seen**: 1
- **Pattern**: Adopting cross-platform executable-name normalization in heavy_build.py and invocation_error.py while leaving Path(...).name comparisons in policy/test_gate.py's command classifier and state-tampering detectors unverified
- **Disposition Note**: When adding a cross-platform executable-basename helper, check both os.path.basename(...) and Path(...).name sites across all adopted classifier modules. Add native direct-argv cases for Python and Xcode spellings through the existing decisions, alongside regression cases for the current POSIX spellings.

### D13 [SHOULD_FIX] **[RECURRING]** — Omitted POSIX test-seam preservation, test_policy.py fcntl patch update, and CI coverage for direct adopters' regression suites
- **Status**: `disposed` | **Disposition**: `moved-to-implement`
- **Resolution stage**: `implementation`
- **Reopened**: `revision_induced` — [slot2] The disposition inventories old OS-module patches. It does not cover the observation-only signal_group patches displaced by the newly specified signal_group_with_delivery dispatch. The exact assertions and the replacement contract are already settled. | [slot3] The D13 seam check covers patches of fcntl, os, time and signal. Later revisions routed stale_run._signal through signal_group_with_delivery, so patches of process_identity.signal_group no longer intercept the signal path. Tests that count or script signals then fail, and a test asserting that no signal was sent passes without checking anything. The affected classes are mandatory on both Windows and POSIX.
- **Rounds Seen**: 1, 4
- **Pattern**: Removing fcntl and delegating lock/replace/sleep primitives without specifying dynamic module-attribute calls, required test-seam updates, and inclusion of direct store/preferences regression tests in CI
- **Disposition Note**: Make the implementation checklist run the named cases on both backends and assert that their signal test doubles are called. Extend the seam check to every project function whose production caller changes, and keep a positive control beside each assertion that no signal was sent.

## Implementation checks

- [ ] D11 [SHOULD_FIX] {"entrypoint":"policy.test_gate.end_timed_out_run followed by policy.test_gate.settle_timed_out_run","expected":"The live descendant prevents confirmed settlement. Once the exact job is empty, the normal timeout record can be committed once and the timeout exit code remains 124.","invariant":"A signaled leader handle is insufficient to establish that the Windows job is empty.","scenario":"Use a native contained job and arrange for the leader to exit during timeout handling while a descendant is still live. Observe this state before the descendant exits, then observe confirmed job emptiness."}
- [ ] D12 [SHOULD_FIX] {"entrypoint":"policy.test_gate.classify_segment, policy.test_gate.decide_segment, policy.test_gate._segment_mutates_state_file, and policy.invocation_error.detect_runner","expected":"classify_segment returns focused for python.exe -m pytest tests/test_a.py and repo-wide for pytest.exe, decide_segment marks xcodebuild.exe archive as heavy xcode/BUILD, _segment_mutates_state_file returns True for python.exe state writes, and detect_runner returns 'pytest' and 'xcodebuild' respectively.","invariant":"Command classification, managed-CLI recognition, and state-tampering detection treat Windows backslash paths and .exe/.cmd/.bat executable names identically to bare POSIX names without altering suite_identity_hash or POSIX naming.","scenario":"Classify and inspect commands such as 'C:\\Python312\\python.exe -m pytest tests/test_a.py', 'C:\\Tools\\pytest.exe', 'C:\\Xcode\\xcodebuild.exe archive -scheme Demo', and 'C:\\Python312\\python.exe -c \"open(\\'t3-workflow-state.json\\', \\'w\\')\"' on both POSIX and Windows."}
- [ ] D12 [SHOULD_FIX] {"entrypoint":"policy.test_gate.decide_segment and policy.invocation_error.detect_runner","expected":"The Python command selects the pytest runner and its expected test tier. The Xcode command reaches heavy-build classification. The original arguments and pattern inputs remain available to their existing consumers.","invariant":"A supported Windows executable spelling preserves gate tier and runner recognition for the same supported command.","scenario":"On Windows, pass direct argv for an absolute python.exe path with spaces followed by -m pytest, and pass an xcodebuild.exe archive argv to the gate's syntactic classifier."}
- [ ] D13 [SHOULD_FIX] {"entrypoint":"python3 -B -m unittest -v test_policy test_cleanup_preferences_unit test_delivery_feedback_refusals test_wip_unit (on POSIX) and the native Windows CI suite command (on windows-latest)","expected":"All POSIX tests pass without AttributeError or 5-second timeout stalls, and the native Windows suite executes with zero ModuleNotFoundError for fcntl and zero skipped mandatory tests.","invariant":"All existing POSIX lock, replace, and timeout test seams across adopted modules and their downstream suites pass without regression, and the native Windows test selection never imports deferred fcntl-bearing modules.","scenario":"Run test_policy.Policy.test_inheritance_rejects_unsafe_paths_even_with_invalid_content, test_cleanup_preferences_unit.Profiles.test_a_failed_replacement_leaves_the_old_file_alone, test_delivery_feedback_refusals.DeliveryFeedbackRefusals.test_a_busy_flow_record_can_be_tried_again (completing well under 5s), and the selected native Windows suites including portable test_run_watchdog_unit cases."}
- [ ] D13 [SHOULD_FIX] {"entrypoint":"policy.stale_run.cancel_run and policy.test_gate.end_timed_out_run through test_stale_run_unit.TimeLimits and the selected test_run_watchdog_unit.Recovery and EndOfRun cases","expected":"Each fixture reaches the production signal seam. Existing escalation timing, sent-signal lists, no-signal refusal, marker order and settlement assertions pass on POSIX, and the selected injected-backend cases pass in the Windows matrix.","invariant":"The delivery-status adapter preserves the existing timing, ownership refusal, marker ordering and settlement assertions in POSIX and injected-backend tests.","scenario":"Drive delivered and inconclusive observations through the active signal-with-delivery seam using the existing fake clocks and stored-run fixtures."}
- [ ] D13 [SHOULD_FIX] {"entrypoint":"python3 -B -m unittest test_stale_run_unit.TimeLimits test_run_watchdog_unit.Recovery test_run_watchdog_unit.EndOfRun, run from plugins/t3-workflow/tests","expected":"All selected tests pass with their original signal order, outcomes and timing. The control shows that the no-signal assertion in the abort tests fails when a signal is attempted.","invariant":"Existing signal stubs still intercept every signal that stale_run sends, and an assertion that no signal was sent can fail.","scenario":"Run the three classes after the delivery change on POSIX, and run the methods selected in the CI table on windows-latest. Add a control that makes an abort of a marked run attempt a signal."}
- [ ] D7 [SHOULD_FIX] {"entrypoint":"communication.store.transaction with communication.store.peek, and communication.group_store.group_transaction with communication.group_store.scan_groups, on windows-latest with NTFS","expected":"Every looped commit succeeds and each read returns one complete old or new record. In the long-held case the commit either succeeds through a POSIX-semantics rename or raises the terminal error with the previous record unchanged, and no temporary file remains.","invariant":"A lock-free peek or group scan never makes a concurrent authoritative write fail or expose partial content, and a reader that outlasts the retry limit leaves the previous record intact.","scenario":"A second process loops over the real checked reader while the first process commits many changed records. In a separate case, a reader opened with the production sharing flags stays open beyond the one-second retry limit during one commit."}
