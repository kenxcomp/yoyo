# TDD contract: compact host responses of T3 Code 0.1.18

`design.md` gives the invariants I-1 to I-9, the rules and the case list of each acceptance criterion. `implement.md` gives the file ownership and the mandatory guards. `research/host-schema.md` gives the host fields. This file fixes the forms that both roles rely on: file forms, output keys, codes, phrases and test IDs. Where it differs from the design in form, this file wins. Where it differs in behavior, stop and report. Paths are relative to `plugins/t3-workflow/` unless they start with `plugins/`, `docs/` or `.trellis/`.

The baseline is the commit that adds this file. It has the production code of `13202b41`.

## 1. Commands and stored forms

No command, option, exit code or schema version is added, renamed or removed. The entry points are the existing scripts `t3-cross-repo.py`, `t3-kerrigan.py`, `t3-peer-inquiry.py`, `t3-flow.py`, `t3-sidebar.py`, the retirement script and the native bridge. Existing codes and phrases stay, unless a table below names a new one.

### Project listings (`--projects`, `--linked-projects`)

- The file is the JSON array of today: `{"requestedCursor": C, "page": {"projects": [...], "nextCursor": N}}` for each page.
- An entry `{"read": ANSWER}` can be added to the array at any place. `ANSWER` is the unchanged answer of `t3_project_read`, which is the bare full project row. Several reads of one project are allowed. One usable read closes the lookup for it.
- A read is not usable, and changes nothing, when its `repositoryIdentity` is null or has no `locator` with a nonblank `remoteUrl`. The row of the listing stays.
- Refused with a nonzero exit code, an empty stdout and the option name in stderr: a read of a project that no page has, with the phrase `is not in the listing`; a read that differs from its row in ID, title, workspace root, archive state or canonical key, with the phrase `two different rows for project ID`; an entry that is no project row, with the phrase `invalid project row`.
- The project rows that the native bridge gets have no `read` entries. Its input does not change.

### `evidence_required` for a name

`resolve`, `discover`, `handoff` and each other command that selects by `--name` answer, while a candidate is open:

```json
{"outcome": "evidence_required",
 "calls": [{"tool": "t3_project_read", "args": {"projectId": "P"}}],
 "missing": [{"projectId": "P", "reason": "full_identity"}]}
```

- A linked project has `environmentId` in `args`. A local one has no such key. `calls[i]` belongs to `missing[i]`. Tests rely on no order between projects.
- The answer has no `candidates`, also when another project already matches.
- Selection by `--project` or `--path` never gives this answer.
- Kerrigan `request` adds its usual `label`, stores no end of the request and sends no milestone. The same command with the same quotes and the completed listing continues it.

### Sidebar envelope

Version 1 with the keys of today. New and optional:

- `refusedThreads`: a sorted list of the distinct text `threadId` values that an unusable input names. The key is there only when the list is not empty. `threads` is `[]` and `complete` is false then, and stderr says that the listing is not usable, as today.
- `archived` in each row of `threads`: `true` when the raw row shows an archive, otherwise null.
- A compact row is stored with the canonical values: `settled` from `settledAt`, `pinned` and `waitingForInput` as booleans, `pendingBackgroundTasks` as a list, `projectId` of its page, and `latestRunId` null.

### Codes and notes of the sidebar

| Where | Code | Meaning |
| --- | --- | --- |
| `skipped[].reasons` of `tidy` | `latest_run_unproven` | New. The listing cannot prove the cleanup run. It is the last reason |
| `reasons` of `place` and `pin` | `already_archived` | New there. `calls` is `[]` |
| `reasons` of `archive-worker` | `already_archived` | As today |
| `reasons` of `place`, `pin`, `archive-worker`, `skipped` of `tidy` | `listing_conflict` | Now also for a thread that a refused file names |

The note of `already_archived` is `The thread is already archived.`

An environment that holds a refused ID appears in `coverage.missing` as `{"environmentId": E, "projectId": null}`, and `coverage.complete` is false.

### Lead rotation

- `accept` refuses with the existing codes. A foreign `sourceThreadId`, a visibility other than `local` and a full-form item without `sourceThreadId` all refuse. Tests accept any code of `thread_foreign`, `evidence_missing` and `evidence_invalid`, except where an existing test pins one.
- `status`: when the listing has two different rows or an invalid row for the live lead, the entry of the step `pin` has the code `evidence_missing`, `command` null and no `hostCalls`.

### Retirement and inquiry

The codes are those of today. A row that shows an archive against an unarchived read gives `evidence_invalid`. A row that disagrees with its read in `settled` or `status` gives `evidence_invalid`. Two different rows for one thread from two project listings end an inquiry `answer` with the error `two different rows for one thread`.

## 2. Points that tests rely on

- `HOME`, `T3_AUTONOMOUS_STATE_DIR` and `T3_KERRIGAN_STATE_DIR` are temporary. No test touches the active skills or a real T3 host.
- Samples are literal. `tests/host_compat_support.py` holds one full and one compact sample of a project row, a listing row, a page, a thread object, a reduced thread object and each message kind. A converter from full to compact may exist beside them, and one test compares it with the literal samples. It follows the tables of `research/host-schema.md` and never calls production code.
- Tests go through the scripts, or through the public entry points that the existing suites of the same area use. They import nothing from `communication/host_response.py` and do not name its functions.
- Every new test class of Red inherits, directly or not, from `ObservationFixture`, `SidebarFixture`, `GroupFixture` or `BridgeCase`, so the isolation guard classifies it without a new entry. No module of Red keeps a copy of `os.environ` at import time.
- Existing supports are reused by inheritance. Red does not edit them.
- Each file has at most 500 lines.

## 3. Test IDs

An ID is `<module>.<class>.<method>`. `new` means that it fails on the baseline for its asserted behavior and passes on the result. `kept` means that it passes on both. A test that is listed as `new` but passes on the baseline is reported as `kept`. It is never bent until it fails. Cases inside one ID use `subTest`.

### `test_host_compat_projects`

| ID | Kind | Proves |
| --- | --- | --- |
| `ProjectListings.test_compact_pages_select_like_full_pages` | new | AC1. `resolve` and `discover` by ID, path and title, with one and two pages, local and linked |
| `ProjectListings.test_archived_and_deleted_projects_are_left_out` | new | AC1. A compact row with a time in `archivedAt` or `deletedAt` is no candidate |
| `ProjectListings.test_malformed_rows_are_refused` | kept | AC1. Wrong types, a missing cursor, two different rows for one ID |
| `ProjectNames.test_a_canonical_key_gives_its_repository_names` | new | AC1. Full path, last part, exact key, letter case, a nested path, a literal `.git` in the key |
| `ProjectNames.test_a_url_name_asks_for_the_project_and_then_matches` | new | I-8. Local and linked, for the forms with `:`, `/`, `.` and `~`; first `evidence_required`, then `ambiguous` as with full listings |
| `ProjectNames.test_a_matching_title_waits_for_every_open_candidate` | new | I-8. The title of one project is the URL of another, through `resolve` and `discover`, local and linked |
| `ProjectNames.test_an_escaped_name_asks_beside_a_matching_title` | new | I-8. A name such as `%72epo` |
| `ProjectNames.test_a_key_without_a_hosted_form_asks` | new | I-8. A reduced key that is no host with a path |
| `ProjectNames.test_a_read_without_an_identity_changes_nothing` | new | I-8. Null identity, no locator, a blank URL; a later usable read closes it |
| `ProjectNames.test_a_contradicting_read_is_refused` | new | Unknown project, other title, root, archive state or key |
| `ProjectNames.test_an_unknown_plain_name_ends_at_once` | new | `not_registered` |
| `ProjectNames.test_full_listings_never_ask` | kept | URL, title and plain name with full rows |
| `KerriganProjects.test_a_hub_starts_from_a_compact_listing` | new | AC1. Also for a hub in an archived project, as with a full listing |
| `KerriganProjects.test_a_request_stays_open_until_its_project_is_known` | new | I-8. `evidence_required`, again after a read with a null identity, then the choice, with the same label and quotes |
| `KerriganProjects.test_an_unknown_name_still_ends_the_request` | kept | Full rows |
| `InquiryProjects.test_discovery_accepts_compact_projects` | new | AC1. The answer equals the one for full rows |
| `BridgeProjects.test_registration_accepts_compact_projects` | new | AC1. Through the existing registration path of the native bridge |

### `test_host_compat_messages`

| ID | Kind | Proves |
| --- | --- | --- |
| `HumanQuotes.test_compact_messages_carry_reply_request_and_dismiss` | new | AC2 |
| `HumanQuotes.test_bad_provenance_never_counts_as_human` | kept | AC2, I-5. On a compact item: inherited, foreign source, a sender, no author, wrong types, `textTruncated: true`, `nextTextOffset` with a number and with null |
| `RetirementConfirmation.test_a_compact_confirmation_is_accepted` | new | AC2 |
| `RetirementConfirmation.test_bad_provenance_never_confirms` | kept | AC2, the same variants |
| `InquiryMessages.test_a_compact_inquiry_is_answered_and_collected` | new | AC2 |
| `InquiryMessages.test_bad_provenance_is_no_inquiry_and_no_answer` | kept | AC2 |
| `LeadAcceptance.test_a_compact_launch_message_is_accepted` | new | AC2, D7 |
| `LeadAcceptance.test_a_launch_message_without_local_source_is_refused` | new | D7. Foreign source, inherited visibility, a full-form item without `sourceThreadId`, a cut text |
| `WorkerBinding.test_a_compact_launch_message_binds_the_worker` | new | AC2 |
| `WorkerBinding.test_a_foreign_launch_message_does_not_bind` | new | Foreign source, inherited visibility, another sender |
| `WorkerBinding.test_reduced_older_pages_bind_the_worker` | new | AC7. A complete newest header, then `threadId`, `title` and `link` |
| `WorkerBinding.test_contradicting_pages_do_not_bind` | kept | AC7, I-4. A repeated foreign project or worktree, another thread, a missing cursor, a reduced newest header |
| `WorkerBinding.test_cut_messages_that_can_hide_a_marker_block` | kept | AC2. A complete marker line before a cut stays allowed |

### `test_host_compat_sidebar`

| ID | Kind | Proves |
| --- | --- | --- |
| `Envelopes.test_compact_pages_make_a_complete_envelope` | new | AC3. One and two pages; settled, unsettled, pinned, waiting, busy, grouped and archived rows |
| `Envelopes.test_a_second_pass_changes_nothing` | new | I-3, I-7. Through JSON, with rows of both forms and with an older envelope without `archived` |
| `Envelopes.test_contradictory_rows_void_the_file` | new | AC8, I-3. `settled: false` or `archived: false` with a time. `settled: true` with a null time is accepted |
| `Envelopes.test_an_unusable_file_names_its_threads` | new | I-9. `refusedThreads` |
| `Envelopes.test_a_row_of_another_project_completes_nothing` | kept | I-2. An explicit foreign or null `projectId` |
| `Decisions.test_place_and_pin_match_full_rows` | new | AC3. Every state of the first ID. Compared with the answer for the full form |
| `Decisions.test_archive_worker_accepts_a_compact_listing` | new | AC3. With the fresh read, also on a linked environment |
| `Decisions.test_archive_worker_still_needs_its_fresh_read` | kept | AC9. A reduced header, another run, a message that arrives during the archive |
| `Decisions.test_a_listed_archive_gets_no_call` | new | D5. `place`, `pin`, `archive-worker`; absent from `tidy`; no member of its group |
| `TidyPlans.test_a_compact_plan_never_exceeds_the_full_plan` | new | I-6, D4. The five cases of AC3, with the cleanup run and with a newer run. `latest_run_unproven` |
| `TidyPlans.test_a_settled_worker_in_a_manual_group_stays` | new | I-6. Compact evidence gives no `ungroup` and no archive call; the confirmed full plan does |
| `RefusedEvidence.test_a_refused_file_blocks_every_decision` | new | I-9, D6. CLI array, pages and saved envelope; alone and beside a usable file, in both orders |
| `RefusedEvidence.test_a_refused_thread_voids_a_confirmation` | new | I-9, D6 |

### `test_host_compat_retirement`

| ID | Kind | Proves |
| --- | --- | --- |
| `CompactRetirement.test_a_clean_unit_completes` | new | AC4. Preflight, confirmation, all steps, completion |
| `CompactRetirement.test_a_row_that_contradicts_its_read_blocks` | new | AC4, AC8. `settled` and `status` |
| `CompactRetirement.test_only_a_run_that_was_sent_is_compared` | new | AC4, I-3. Omitted, equal, different and explicit null |
| `CompactRetirement.test_a_listed_archive_contradicts_an_open_read` | new | AC4 |
| `CompactRetirement.test_a_visible_group_is_left_before_the_archive` | new | AC4. Through `ungroup-worker` |
| `CompactRetirement.test_a_hidden_group_never_leads_to_an_ungroup` | new | AC4, D3. Hidden before the plan and during the outstanding step |
| `CompactRetirement.test_an_unanswered_archive_is_recovered` | new | AC4. The outstanding step is checked before another call |

### `test_host_compat_readers`

| ID | Kind | Proves |
| --- | --- | --- |
| `InquiryRelease.test_idle_compact_rows_allow_the_release` | new | AC5 |
| `InquiryRelease.test_compact_work_blocks_the_release` | new | AC5. Running, waiting for input, background tasks, a thread wait: `background_work` |
| `InquiryRelease.test_two_rows_for_one_thread_are_refused` | new | I-2. Two project listings, both orders |
| `LeadFollowup.test_an_unpinned_compact_lead_is_not_still_pinned` | new | AC6 |
| `LeadFollowup.test_a_pinned_compact_lead_is_still_pinned` | new | AC6 |
| `LeadFollowup.test_a_conflicting_row_gives_no_pin_command` | new | I-9. Two different rows and an invalid row, both orders |
| `StateReaders.test_a_reduced_header_proves_no_state` | kept | AC7. Lead turn, patrol check, discovery, `archive-worker`, `archive-check`, inquiry gates |
| `StateReaders.test_contradictory_headers_are_refused` | new | AC8. `settled` and `archived` with their times. `settled: true` with a null time is accepted |
| `StateReaders.test_saved_pages_prove_idle_only_with_a_complete_header` | new | AC7. `group complete --worker-read` with saved pages whose newest header lacks `activeRunId` or `pendingRequestCount` or has a wrong type does not end the lease. In `wip observe` an explicit busy or malformed value of the newest header vetoes `"idle": true`, and an absent one leaves the caller's flag as today |

## 4. Kept behavior

These suites pass before and after without a changed expectation, except the two that `implement.md` lists for `tests/test_cross_repo_unit.py`: `test_cross_repo*`, `test_kerrigan*`, `test_peer_inquiry*`, `test_native_bridge*`, `test_lead_*`, `test_sidebar*`, `test_retirement*`, `test_wip*`, `test_install`, `test_observation_isolation`.

## 5. Run

```bash
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_host_compat_*.py'
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_host_response_unit.py'
```

One ID: `cd plugins/t3-workflow/tests && python3 -B -m unittest test_host_compat_sidebar.Envelopes.test_an_unusable_file_names_its_threads`.
