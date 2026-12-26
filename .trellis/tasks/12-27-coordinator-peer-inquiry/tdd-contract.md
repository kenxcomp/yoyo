# TDD contract: peer inquiry

Frozen with `plugins/t3-workflow/references/peer-inquiry.md` (commands, outcomes, statuses, reasons). `design.md` gives the reasons and the order of steps. Where the two differ in form, the reference wins. Paths are relative to `plugins/t3-workflow/`.

## 1. Interpretation of the design

- `ask` takes the target as `--candidate`, the unchanged row of `discover`. `--decision ID` is also the event ID.
- Host results are passed as `--read`, `--listing` and `--pr`. This replaces `--evidence KIND=FILE` of the design.
- `collect` returns read-only `calls`. Its `resume` holds a complete `task.resolve` command.
- The stub `scripts/t3-peer-inquiry.py` prints `{"outcome": "not_implemented"}` with exit 0 for any arguments. Blue replaces it.

## 2. Messages

All times are UTC, `YYYY-MM-DDTHH:MM:SS.mmmZ`. JSON is one line.

Inquiry text: the first line is `T3_COORDINATOR_INQUIRY_V1 <inquiryId>`. Then follow English rules for the receiver. The last non-empty line is the JSON object:

```json
{"version":1,"inquiryId":"pi-<32 hex>","eventId":"…","kind":"resource-occupancy","hop":1,"maxHops":1,
 "source":{"projectId":"…","groupId":"…","leadThreadId":"…"},
 "target":{"projectId":"…","groupId":"…","leadThreadId":"…"},
 "resource":{"kind":"tcp-port","id":"3000","details":{}},"createdAt":"…","deadline":"…"}
```

For `readonly-fact` the field `resource` is replaced by `question` and `references` (a list, may be empty). Objects are closed at every level.

Reply text: the first line is `T3_COORDINATOR_INQUIRY_REPLY_V1 <inquiryId>`, the second line is the JSON object, and nothing follows:

```json
{"version":1,"inquiryId":"pi-…","terminal":true,"status":"released","reason":null,
 "answeredBy":{"projectId":"…","groupId":"…","leadThreadId":"…"},"evidence":{},"answeredAt":"…"}
```

`collect` finds a reply at a marker that starts a message or a line, followed by a line with the complete JSON object. Text before and after it is allowed. It looks at each assistant message alone, and at consecutive assistant messages joined without a separator.

`inquiryId` is `pi-` plus the first 32 hex digits of `communication.contracts.digest` over `[1, source groupId, eventId, target groupId, target leadThreadId, kind, subject]`, where `subject` is the canonical `{"kind","id","details"}` or `{"question","references"}`. `answer` recomputes it. A different value is `declined` with `invalid_inquiry`.

Order of checks in `answer`: text that is no parseable JSON object with a closed `source`, or a source that is not the eligible lead that the host names as sender: `ignore`. Then `unsupported_version`, `hop_limit` (also for `true` and `"1"`), `invalid_inquiry`, `wrong_target`, `deadline_passed`, `invalid_resource`.

`gates` is a list of four objects `{"gate": 1..4, "name", "passed": true|false|null, "code", "evidence"}`.

## 3. Points that tests rely on

- New code reads the wall clock only as `time.time()`, called through the module, and budgets only as `time.monotonic()`. Tests shift `time.time` in the CLI process with a `sitecustomize.py` on `PYTHONPATH`. The CLI must therefore not be started with `-I`, `-S` or `-E`.
- `git`, `lsof` and `ps` are found through `PATH`. Tests put wrappers there.
- After the `releasing` entry is on disk and **before** the first lock, at least one `git` command runs. Under the locks at least one `lsof` or `ps` command runs before the action. These are the two barriers of the tests.
- For a lockfile `git ls-files` runs after the rename and before the deletion.
- The journal has the layout and the `state` values of the reference, section 8. Tests read only `state` in `received/<inquiryId>.json` and list the directory. They never edit a record, except to damage one.
- The start of a process is compared with the creation of its task by whole seconds.
- The audit panel shows a decision row of an inquiry entry with `peerInquiry: {"outcome": "<reply status or final outcome>" | "open" | "unreadable"}`. Other rows do not have this field.
- Session entries: category `peer-inquiry`, `dedupeKey` `peer-inquiry-<inquiryId>` and `peer-inquiry-<inquiryId>-outcome`, `threadId` is the lead of that side.
- `commandId` of the resume command starts with `peer-resume-`.
- `status` rows have at least `inquiryId`, `state` and `outcome` (null while open).

## 4. Test IDs

New behavior, Red on the baseline. IDs are `<module>.<class>.<method>`.

`test_peer_inquiry.Discovery`
- `test_no_one_and_several_peers`
- `test_other_streams_and_other_projects`
- `test_excluded_roles_and_inactive_leads`
- `test_own_group_and_unrecorded_holder`
- `test_damaged_records_and_missing_evidence`
- `test_linked_unknown_and_uninspectable_projects`

`test_peer_inquiry.Asking`
- `test_one_send_per_event`
- `test_every_kind_and_a_fact_use_one_contract`
- `test_aliases_have_one_id_or_are_refused`
- `test_changed_target_lead_is_refused`
- `test_wait_limits`
- `test_damaged_session_refuses`

`test_peer_inquiry.Collecting`
- `test_waits_never_pass_the_deadline`
- `test_reply_forms`
- `test_late_foreign_and_unknown_replies_change_nothing`
- `test_lost_run_is_found_by_its_marker`
- `test_unproven_delivery_and_cut_text_end`
- `test_failed_and_silent_runs`

`test_peer_inquiry.Answering`
- `test_only_the_running_inquiry_is_answered`
- `test_ineligible_sources_are_ignored`
- `test_malformed_inquiries_are_declined`
- `test_repeated_inquiry_returns_the_first_answer`
- `test_fact_is_read_at_the_target_ref`
- `test_no_answer_sends`

`test_peer_inquiry.Resuming`
- `test_release_resumes_the_paused_worker`
- `test_fact_reaches_the_worker_with_its_source`
- `test_long_fact_leaves_the_pause_open`
- `test_reserved_texts_need_a_result`
- `test_other_pauses_are_never_resumed`

`test_peer_inquiry.Auditing`
- `test_both_sides_leave_one_entry_with_its_outcome`
- `test_session_ends_before_the_outcome`
- `test_stop_after_the_entry_is_recovered`
- `test_shared_default_session_keeps_both_outcomes`
- `test_work_routes_still_need_the_user`

`test_peer_inquiry.Keeping`
- `test_completed_task_keeps_its_listener`

`test_peer_inquiry_release.Releasing`
- `test_orphaned_listener_is_stopped`
- `test_stale_lockfile_is_removed`
- `test_unregistered_holders_are_never_released`
- `test_kept_open_and_running_work_is_never_released`
- `test_unsafe_holders_are_never_released`
- `test_kinds_without_an_adapter`

`test_peer_inquiry_release.Racing`
- `test_replaced_process_and_file_are_not_touched`
- `test_other_stream_binds_the_worktree`
- `test_test_claim_and_group_command_change_the_answer`
- `test_ordinary_test_in_the_worktree`
- `test_lockfile_staged_before_the_action`
- `test_slow_probes_and_git_do_not_block_a_group_writer`
- `test_two_answers_at_once`

`test_peer_inquiry_release.Recovering`
- `test_stop_while_releasing_is_never_repeated`

`test_routing_diagrams.RoutingDiagrams`
- `test_diagrams_show_peer_inquiry_in_both_languages`
- `test_documents_name_the_feature`

Preserved behavior, green before and after:

- `test_routing_diagrams.RoutingDiagrams.test_diagrams_are_well_formed_with_equal_structure`
- `test_peer_inquiry.Preserved.test_ordinary_choices_and_steers_pass`
- `test_peer_inquiry.Preserved.test_other_tools_ignore_the_journal`
- All existing suites

Command, from the repository root:

```bash
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_peer_inquiry*.py'
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_routing_diagrams.py'
```

## 5. Documents

- Each of the four routing SVGs has a text element with `Peer inquiry` and `1 hop` (English file) or `对等询问` and `1 跳` (Chinese file). Both languages have the same sequence of tag names.
- `README.md`, `plugins/t3-workflow/README.md` and `docs/agent-architecture.md` contain `peer inquiry` (any case), and both Chinese READMEs contain `对等询问`. Both plugin READMEs link `references/peer-inquiry.md`.
