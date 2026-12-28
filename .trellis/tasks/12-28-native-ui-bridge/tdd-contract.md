# TDD contract: Native UI Bridge, Layer 1

Frozen with `plugins/t3-workflow/references/native-ui-bridge.md` (commands, routes, shapes, codes, texts). `design.md` gives the reasons, the order of steps and the complete case lists (acceptance table). `implement.md` gives the mandatory guards. Where the design and the reference differ in form, the reference wins. Where they differ in behavior, stop and report. Paths are relative to `plugins/t3-workflow/` unless they start with `plugins/`, `docs/` or `.trellis/`.

`BASELINE` is `6a94feb6af9d763e5803222cacce1aae8d15da8d`. Golden comparisons run the plugin of that commit from `git archive` in a temporary folder.

## 1. Interpretation of the design

- The capability result of the API is part of `GET /v1/health` and `POST /v1/consumer`. The design names no route of its own for it.
- The path prefix `/v1` and the body field `version` carry the contract version.
- A `POST` with the instance ID of an ended service is always `operation_expired`, also when the old journal still has the operation. `GET /v1/operations/{id}` finds it. This follows from the design: IDs of ended instances can only be refused.
- An ID that was refused with `busy`, `state_changed` or `lease_revoked` is finished. The client uses a new one.
- A second lease of the same consumer replaces the first. Two windows have two consumer IDs.
- `adopt.confirm` carries out every guarded adoption step through `kind`. Each kind has its own preparation and confirmation.
- `snapshot.rename` needs a new owner function in `retry/store.py`, because the store has none today. It changes only `label`.
- `session.close` is the explicit resolution without an adoption. It uses `cleanup=False`.
- The explicit mark of an ordinary chat-only publication is the prefix `chat-only:` of its source ID. It needs no change of a schema.
- `settle.prepare` accepts only the local proofs of `gitfacts.merge_proof` with an empty PR list (`ancestor`, `exact_content`). A recorded PR URL is no proof.
- The source digest covers every `.py` file below the plugin root except `tests/` and files named `test_*.py`, by relative path and content.
- The stub `scripts/t3-native-bridge.py` prints `{"outcome": "not_implemented"}` with exit 0 for any arguments. Blue replaces it.

## 2. Points that tests rely on

- Tests start the service only through `scripts/t3-native-bridge.py start` and end it in a cleanup. `HOME`, `T3CODE_HOME`, `T3_KERRIGAN_STATE_DIR` and `T3_AUTONOMOUS_STATE_DIR` are temporary folders. No test reads or changes the real T3 home.
- The service inherits the environment and does not run with `-I`. A test may put a `sitecustomize.py` on `PYTHONPATH`, and a wrapper for `git`, `ps` or `t3` on `PATH`.
- **Clock.** Every lifetime (lease, hello, confirmation, facts, idle, drain budget) is computed with `time.monotonic()` when it is needed. A `sitecustomize.py` may add an offset that it reads from a file. No service code uses a timer that would miss such a jump for longer than one second. Record timestamps use `time.time()`.
- **Barriers.** Tests may wrap `os.replace`, `fcntl.flock`, `os.open` and `subprocess.Popen`/`run` in the service process, may stop at a named file, and may end the process with `os._exit` or SIGKILL. File names are those of the reference and of the existing owners.
- **Owner locks** held by a helper process: `~/.config/t3-workflow/retry/<project>/<thread>.lock`, `<git common dir>/t3-retry-adopt-<digest>.lock`, `~/.config/t3-workflow/model-settings.lock`, `~/.config/t3-workflow/strategy.lock`, the lock of `repo_groups_lock`, the lock of `rules_lock` and the receipt lock of a session. Tests get the paths from the owners.
- Tests compare codes, states, records, Git facts and the exact instruction texts. They never compare `message` or `reason.text`.
- Journal files are JSON objects with at least `operationId`, `instanceId`, `module`, `action`, `state`, `resources` and, for an adoption, `keepOthers`. `resources` has `snapshotId`, `sessionId` and `backupId` where they apply. They are the IDs that the owner then uses.
- The commit message of a snapshot of the bridge contains the operation ID.
- Fixtures for a consumer: write `userdata/server-runtime.json` with the `pid` of a live child process and a `startedAt` after its start, and `userdata/desktop-settings.json` with `customFrontend`. Then use the control socket and HTTP as the reference says.
- `git` objects, refs, index, worktree registrations and file inventories before and after a read are equal, including modes and modification times of records.
- Owner functions keep their behavior for callers that pass no new argument. `retry/test_retry.py` and `retry/test_panel.py` stay unchanged.
- `retry.store.RetryStore.cleanup_session_worktrees(session_id)` keeps its signature for existing callers. The corrected order is tested through it and through `scripts/t3-retry.py cleanup-worktrees`.
- No test needs a network, a model, the real T3 server or a browser.

## 3. Test IDs

New behavior, Red on the contract commit. IDs are `<module>.<class>.<method>`. One method covers its row of the design with subtests. A guard of `implement.md` is named in brackets.

`test_native_bridge_transport.Headers` (AC1)
- `test_only_loopback_and_exact_host_and_origin`
- `test_credentials_are_checked_before_routes_and_owners`
- `test_ambiguous_framing_and_repeated_headers`
- `test_preflight_answers_only_approved_requests`
- `test_body_rules_and_limits`
- `test_slow_and_parallel_clients_are_bounded`

`test_native_bridge_transport.Credentials` (AC2)
- `test_bearer_without_a_live_lease_reaches_nothing`
- `test_lease_issue_renew_revoke_and_expiry`
- `test_lease_needs_the_configured_frontend_and_instance`
- `test_no_secret_in_output_arguments_environment_errors_or_files`
- `test_discovery_modes_owners_symlinks_and_git_checkouts`
- `test_interrupted_publication_is_recovered`

`test_native_bridge_lifecycle.Starting` (AC3)
- `test_parallel_starts_give_one_service`
- `test_crash_and_reused_pid_do_not_block_a_start`
- `test_unresponsive_owner_is_busy_and_stays_alive`
- `test_other_source_is_replaced`
- `test_long_home_uses_the_short_socket` (D9)
- `test_unsafe_runtime_directory_is_refused` (D9)

`test_native_bridge_lifecycle.Stopping` (AC3)
- `test_stop_signals_and_idle_end_leave_nothing`
- `test_live_lease_keeps_the_service`
- `test_stop_during_a_start`
- `test_apply_survives_stop_signal_and_replacement` (D11)
- `test_plan_survives_stop`
- `test_stop_while_a_write_waits_for_each_owner_lock` (D10)

`test_native_bridge_lifecycle.Contexts` (AC3)
- `test_registered_repository_survives_a_restart` (D3)
- `test_registration_input_and_limits`
- `test_moved_repository_is_missing`
- `test_facts_are_validated_and_expire`

`test_native_bridge_snapshots.Reading` (AC4)
- `test_reads_change_no_file_ref_index_or_object`
- `test_unused_modules_are_missing_or_empty`
- `test_one_damaged_component_leaves_the_others`

`test_native_bridge_snapshots.Hub` (AC4)
- `test_items_queue_and_interaction`
- `test_requests_and_continuations`
- `test_handled_today_and_retired_hub`

`test_native_bridge_snapshots.Groups` (AC4)
- `test_tasks_states_and_unknown_facts`
- `test_focus_and_hub_link_across_pages`

`test_native_bridge_snapshots.Audit` (AC4)
- `test_session_fields_match_the_panel`
- `test_two_live_sessions_rotation_and_scopes` (D15)
- `test_scoped_sessions_and_a_similar_repository_key` (D15)

`test_native_bridge_snapshots.Retry` (AC4)
- `test_store_projection_and_files`
- `test_blind_session_hides_every_identity`

`test_native_bridge_snapshots.Models` (AC4)
- `test_layers_effective_values_and_group_scope`
- `test_followed_profile_without_a_catalog`

`test_native_bridge_writes.Equality` (AC5)
- `test_audit_writes_match_the_panel`
- `test_retry_writes_match_the_panel`
- `test_model_and_policy_writes_match_the_panel`
- `test_planned_session_has_no_problem_or_reason` (D16)

`test_native_bridge_writes.Repeating` (AC5)
- `test_same_id_other_payload_and_restart` (D2)
- `test_lost_reply_and_crash_have_one_effect`
- `test_crash_leftovers_are_listed_and_kept`
- `test_outdated_state_is_refused`

`test_native_bridge_writes.Locks` (AC5)
- `test_revoked_lease_stops_a_waiting_write` (D1)
- `test_revocation_after_the_start_does_not_interrupt` (D1)
- `test_each_held_owner_lock_gives_busy` (D10)

`test_native_bridge_writes.Scopes` (AC5)
- `test_group_scope_and_dispatcher_refusal`
- `test_group_creation_and_binding_race` (D14)
- `test_preset_delete_without_a_catalog` (D15)
- `test_partial_save_keeps_the_successful_part`

`test_native_bridge_instructions.Replies` (AC6)
- `test_choice_and_free_answer_are_accepted`
- `test_strict_answers_need_the_second_confirmation` (D12)
- `test_queued_first_revision_and_queued_strict_answer` (D12)
- `test_recovered_generation`
- `test_unshown_item_is_displayed_first`
- `test_stale_chat_only_and_unsafe_text`

`test_native_bridge_instructions.Requests` (AC6)
- `test_new_request_with_and_without_a_project` (D12)
- `test_numbered_branch_and_interrupted_continuation` (D7)
- `test_prompt_shown_only_in_the_embedded_view` (D7)
- `test_missing_and_retired_hub`

`test_native_bridge_instructions.Settling` (AC6)
- `test_settle_message_and_preview_reach_the_receipt`
- `test_unproven_or_unreadable_work_has_no_confirmation`

`test_native_bridge_authority.Boundary` (AC7)
- `test_no_route_commands_claims_or_merges`
- `test_confirmations_are_bound_and_used_once`

`test_native_bridge_authority.Cleanup` (AC7)
- `test_changed_inputs_after_submit_delete_nothing` (D4)
- `test_lead_takeover_after_the_preview`

`test_native_bridge_adoption.Adopting` (AC8)
- `test_two_steps_and_both_keep_choices`
- `test_changed_candidate_checkout_or_index_is_refused`
- `test_parallel_attempts_adopt_once`

`test_native_bridge_adoption.Recovering` (AC8)
- `test_every_row_of_the_table_and_its_offers`
- `test_process_ends_at_each_durable_boundary`
- `test_interrupted_keep_others_never_removes_a_candidate` (D5)
- `test_resume_applies_the_pinned_result` (D18)
- `test_lost_journal_end_is_attributed_to_one_operation` (D18)
- `test_cancelled_or_other_winner_is_never_adopted`

`test_native_bridge_adoption.Cleaning` (AC8)
- `test_saved_result_survives_an_interrupted_cleanup` (D6)
- `test_interrupted_removal_is_retained` (D6)
- `test_bridge_cleanup_keeps_foreign_registrations`

`test_native_bridge_capability.Detecting` (AC9)
- `test_one_case_for_each_reason` (D13)
- `test_versions`
- `test_only_a_live_lease_and_hello_connect` (D13)
- `test_detection_is_fast_and_changes_nothing`

`test_native_bridge_fallback.Installed` (AC10, AC11)
- `test_commands_and_exit_codes`
- `test_installed_copy_serves_from_a_link`

Preserved behavior, green before and after, reported apart:

`test_native_bridge_fallback.Retained` (AC10)
- `test_panels_work_without_the_bridge`
- `test_panel_and_cli_cleanup_output_is_unchanged`

Blue: `test_native_bridge_unit`, `test_native_bridge_contract` (the reference agrees with the operation table and its examples pass the router, AC11) and the new files in `test_install`.

`test_process_ends_at_each_durable_boundary` names each boundary of `implement.md` in a subtest. The race cases of D1, D10, D11 and D14 must pass 20 times in a row.

## 4. Not provable here

The desktop part of AC2 and D8 (a real T3 page and composer) stay open until the coordinator arranges the check. No ID above claims them.

## 5. File ownership

Host only: `references/native-ui-bridge.md` and this file. A gap in them is reported and not worked around.

Red: `tests/native_bridge_support.py`, `tests/test_native_bridge_{transport,lifecycle,snapshots,writes,instructions,authority,adoption,capability,fallback}.py`.

Blue: `nativebridge/{__init__,paths,lifecycle,control,contexts,capability,server,router,operations,hub,project_groups,audit,retry_adapter,model_settings}.py`, `scripts/t3-native-bridge.py`, the owner files of `implement.md` ("Changes in existing owners"), `tests/test_native_bridge_unit.py`, `tests/test_native_bridge_contract.py`, `tests/test_install.py` (new runtime files only), and the documents, skills, installer and metadata of step 10.
