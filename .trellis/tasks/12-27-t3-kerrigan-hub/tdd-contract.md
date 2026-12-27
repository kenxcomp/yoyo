# TDD contract: Kerrigan

Frozen with `plugins/t3-workflow/references/kerrigan.md` (commands, options, outcomes, envelope, messages). `design.md` gives the reasons, the order of steps and the invariants. Where the two differ in form, the reference wins. Paths are relative to `plugins/t3-workflow/`.

## 1. Interpretation of the design

- Hub commands take `--epoch G-E`. A former holder is refused by thread and by epoch.
- `route` never takes a read. With an active registry it always returns `evidence_required` with exactly one read of the hub thread. `publish` judges that read.
- `publish` with unchanged content returns `ready` with `repeated: true` and the same call. `exists` is only for other content.
- A refusal of `accept` is the outcome itself.
- The hub shows `text` blocks unchanged. The display proof needs, in one earlier run, the current label, the summary and every option (or every offer of a request), with white space reduced to single spaces.
- The stub prints `{"outcome": "not_implemented"}` with exit 0 for any arguments. Blue replaces it.

## 2. Messages

- Doorbell: first line `T3_KERRIGAN_ITEM_V1 <label> e<epoch>`.
- Reply: first line `T3_KERRIGAN_REPLY_V1 <replyId>`. The last non-empty line is one JSON object with at least `replyId`, `label`, `epoch`, `sourceId`, `quotes` (texts) and `option` (number or null).
- Request: the line `T3_KERRIGAN_REQUEST_V1 <requestId>` is the first line of a send, and the third line of a launch after `/t3-branch-coordinator` and an empty line. The last non-empty line is one JSON object with at least `requestId`, `label`, `epoch`, `targetRef`, `stream`, `groupId` (null for a launch) and `quotes`.
- A receiver accepts the text only when it equals the ordered `message` apart from white space at both ends.
- `hostCall` of a reply and of a send request: `t3_thread_send` with `threadId`, `mode: "queue"`, `clientRequestId`, `message`. A launch: `t3_thread_launch` with `projectId`, `title`, `workspaceStrategy`, `clientRequestId`, `message` and, when the target has a saved HANDOFF model, `modelSelection`. `workspaceStrategy` is that of `t3-cross-repo.py launch`. Without `origin` it is `{"type": "worktree", "baseRef": "<branch>", "startFromOrigin": false}`.

## 3. Points that tests rely on

- New code reads the wall clock only as `time.time()`, called through the module. Tests shift it with a `sitecustomize.py` on `PYTHONPATH`, so the CLI must not be started with `-I`, `-S` or `-E`.
- Every write of `state.json` is `communication.group_store.atomic_write_json` or an `os.replace` on that path. Tests stop or pause a child process at these points, at `fcntl.flock`, and at the writes of group records through a patch in `sitecustomize.py`. No production flag exists for tests.
- State folder: `state.json`, `state.lock`, `state.json.damaged-K`. Tests may compare bytes, damage the file, remove it and list the folder. They never edit a valid state.
- The state lock has a limit of 5 seconds. `route` and `publish` then give `direct` with `busy`. Every other command is exit 2.
- The running run of a thread is `thread.activeRunId` of the saved read.
- Commands of the hub never run Git in the current folder, except `start`, which reads the records of the current folder when it is a repository.

## 4. Test IDs

New behavior, Red on the baseline. IDs are `<module>.<class>.<method>`.

`test_kerrigan.Registering`
- `test_first_start_reentry_and_retirement`
- `test_dead_holders_are_replaced_and_live_ones_kept`
- `test_takeover_needs_the_shown_holder_and_keeps_the_inbox`
- `test_missing_evidence_decides_nothing`
- `test_two_starts_at_once_register_one`
- `test_former_holder_changes_nothing`
- `test_other_roles_cannot_register`
- `test_hub_thread_takes_no_other_role`
- `test_role_writers_race_a_start`
- `test_failed_and_killed_starts_block_nothing`
- `test_scratch_thread_can_register`

`test_kerrigan.Recovering`
- `test_damage_is_reported_and_never_overwritten`
- `test_recovery_starts_a_new_generation`
- `test_interrupted_recovery_stays_damaged`
- `test_killed_write_keeps_the_old_state`

`test_kerrigan.Routing`
- `test_without_a_registry_nothing_is_read_or_written`
- `test_every_direct_reason`
- `test_unfinished_items_reach_the_current_lead`

`test_kerrigan.Publishing`
- `test_every_kind_reaches_the_hub`
- `test_invalid_envelopes_and_foreign_senders_are_refused`
- `test_repeats_updates_and_late_versions`
- `test_parallel_publications_keep_every_item`
- `test_closing_summaries`
- `test_former_lead_changes_nothing`
- `test_replay_after_pruning_sends_nothing`

`test_kerrigan.Filtering`
- `test_enabled_session_passes_only_milestones_and_blockers`
- `test_only_the_session_of_the_group_counts`
- `test_damaged_session_is_direct`

`test_kerrigan.Turning`
- `test_items_repeat_until_they_were_shown`
- `test_refresh_and_reentry_lose_nothing`
- `test_gone_groups_and_closed_decisions_end_items`

`test_kerrigan_replies.Replying`
- `test_reply_reaches_exactly_its_coordinator`
- `test_only_the_users_own_words_count`
- `test_question_must_be_shown_before_the_answer`
- `test_queued_answers`
- `test_strict_items_need_a_fresh_named_answer`
- `test_repeat_and_later_run`
- `test_lead_takeover_and_closed_group`

`test_kerrigan_replies.Accepting`
- `test_valid_reply_is_accepted_once`
- `test_every_refusal_changes_nothing`
- `test_local_answer_and_relayed_answer_race`
- `test_two_replies_in_one_run`
- `test_decision_closing_races_an_acceptance`

`test_kerrigan_replies.Applying`
- `test_interrupted_submit_is_finished_by_the_new_lead`
- `test_answer_with_two_commands`
- `test_completed_and_rejected_commands_are_admitted`
- `test_claim_of_a_closed_group_ends_unconfirmed`

`test_kerrigan_replies.Dismissing`
- `test_every_unfinished_state_can_be_dismissed`

`test_kerrigan_requests.Requesting`
- `test_one_match_gets_one_send`
- `test_many_matches_need_a_choice`
- `test_no_match_launches_after_the_branch_is_confirmed`
- `test_same_repository_and_outside_git`
- `test_names_and_unusable_projects`
- `test_damaged_records_are_never_none`
- `test_occupied_slot_and_changed_groups`
- `test_repository_without_origin`
- `test_old_offers_and_agent_messages_are_refused`
- `test_choice_after_a_refresh_continues_the_request`
- `test_enabled_session_is_reported`

`test_kerrigan_requests.Receiving`
- `test_existing_coordinator_claims_once`
- `test_launched_coordinator_claims_and_bootstraps`
- `test_failed_start_reaches_the_hub`
- `test_one_unfinished_launch_per_slot`
- `test_dismissed_launch_never_takes_the_slot`
- `test_dismissal_races_bootstrap`
- `test_dismissed_launch_after_a_recovery`

`test_kerrigan_requests.Separating`
- `test_peer_protocols_ignore_the_hub`

`test_routing_diagrams.RoutingDiagrams`
- `test_diagrams_show_the_hub_in_both_languages`
- `test_documents_name_the_hub`

Preserved behavior, green before and after:

- `test_kerrigan_requests.Preserved.test_ordinary_bootstrap_needs_no_registry`
- `test_routing_diagrams.RoutingDiagrams.test_diagrams_are_well_formed_with_equal_structure`
- `test_routing_diagrams.RoutingDiagrams.test_diagrams_show_peer_inquiry_in_both_languages`
- All existing suites

Command, from the repository root:

```bash
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_kerrigan*.py'
python3 -B -m unittest discover -s plugins/t3-workflow/tests -p 'test_routing_diagrams.py'
```

## 5. Documents

- Each of the four routing SVGs has a text element with `Kerrigan`, and one with `optional` (English file) or `可选` (Chinese file) in the same element. Both languages have the same sequence of tag names.
- All four READMEs, `docs/agent-architecture.md` and `CLAUDE.md` contain `Kerrigan`. Both plugin READMEs link `references/kerrigan.md`.
