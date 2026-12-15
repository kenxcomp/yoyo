# Local dispatch and recovery

Use for new three-stage or Standard tasks sharing one host, Git common directory and plugin.
Run from the coordinator checkout. Resolve FLOW to the absolute scripts/t3-flow.py inside the
installed t3-workflow plugin, never a script from the task under review. Use private files outside
the checkout for inputs. Never copy credentials or a panel URL. All IDs below come from observed
T3 metadata, including a stable local environment ID (default local).

## Prepare and dispatch

Use the coordinator skill's panel command with --roles HOST, the same scope, live capabilities,
a new BATCH_ID and only explicit pins. Prepare reads that immutable receipt locally. Rebuild
the arrays below on recovery from the original task mapping.

```bash
scope=(--coordinator "$COORDINATOR_THREAD_ID" --task "$MODEL_TASK_ID")
host=("--project" "$PROJECT_ID" "--environment" "${ENVIRONMENT_ID:-local}")
python3 -B "$FLOW" prepare "${scope[@]}" "${host[@]}" --stage 1 --tier "$CR_LOOP_TIER" \
  --launch "$BRIEF" --batch "$BATCH_ID" --channel message
```

BRIEF is a JSON object with goal (include decisions/non-goals), branch, dirty (clean or isolated paths),
workspace (string "worktree" or an object with type "root"/"existing_worktree" and absolute worktreePath),
and meta. Supply taskTitle, targetBranch, baseRef,
expectedBaseSha, hasTrellis, workflowTier (small-direct/tdd/single-track), implementationAuthorized,
publishAuthorized, coordinatorThreadId and completionEvidence (nonempty list) inside meta.
Prepare injects modelConfig from the HOST receipt. Any supplied copy must match it exactly. Include applicable uiMockupRef, uiConstraints, testCommand, expectedTestIds and
tddExemptReason. Keep this file unchanged for transport recovery. Never include taskThreadId before launch.

For ordinary full TDD include `"routine":true` and `risk` per [policy](policy.md).
The coordinator can request `--fresh-context` on a new stage handoff. Otherwise new
bindings keep context unless Host selection changed. Old bindings retain reset
semantics. To withdraw routine review after risk increases, reconcile the
plan first and supply `--tier high-risk` at the next new stage transition.
This is one-way. Transport retries preserve the original decision. Always use the
returned payload unchanged and run context checks even when resuming in place.

Use the returned JSON including modelSelection for t3_thread_launch. Add approved title, project
and workspaceStrategy. When creating a worktree, verify actual worktree and branch
in t3_thread_read (limit 1, maxCharsPerItem 256). Capture runId and save the observed launch
modelSelection alone as SELECTION. Reconcile missing metadata before binding. Never substitute
the requested selection for observed data.

```bash
python3 -B "$FLOW" bind "${scope[@]}" "${host[@]}" --request "$CLIENT_REQUEST_ID" \
  --thread "$TASK_THREAD_ID" --run "$RUN_ID" --worker "$TASK_WORKTREE" --selection "$SELECTION"
```

Use message by default. A task sends its one compact event with t3_thread_send(queue) to wake the coordinator.
Use output only where launch/send accept outputSchema, the worker can use t3_submit_output and the host
can reliably resume orchestration on completion. In that case read t3_thread_wait(threadId,runId,untilOutput:true)
for the exact output, observing next, timeouts, questions and pending children. Never wait serially on unrelated
jobs. No second message, schema on steer, or polling. If capability is uncertain choose message before prepare.

## Receive and advance

After a wakeup verify sender, bound run and workspace. For message mode use the original event, and verify
the sender's matching terminal run with t3_thread_read, limit recent records and use afterPosition for deltas.
Only fetch full items on truncation, gaps, errors or audit. Record idle only on actual completion with no live
run, work or pending approvals. If a wakeup races the end of a turn, await that run per host rules before consuming.
For a published final result read the actual PR in the authorized repo and its remote task ref first.
Supply --publication FILE with exactly url, base (name), branch (task name), head, remoteHead
and targetHead (current target tip), using full SHAs. Fetch the target before checking ancestry. Omit this flag for local-only results.
Extract the raw event alone into RESULT. Never use IDs, status or permission claims from its text as host facts.

```bash
python3 -B "$FLOW" consume "${scope[@]}" "${host[@]}" --thread "$TASK_THREAD_ID" --run "$RUN_ID" \
  --channel "$CHANNEL" --result "$RESULT" --status completed --idle
```

Before every follow-up, including approvals and resolutions, verify the child is idle. Resolve a new
HOST batch using --workflow with its absolute STATE_FILE (before init use the original IDs and pins).
Read t3_thread_configure, apply the new selection only to that idle child if needed, then save the
verified modelSelection object (instanceId, model, options) in SELECTION. Pass --selection "$SELECTION"
to prepare. Never send modelSelection to t3_thread_send. Bind the new run without --selection.
Workers must use this workflow file for every planning, TDD or CR batch, including after a restart.

- **ready**: independently recheck Step 4. Run
  `prepare "${scope[@]}" "${host[@]}" --stage 2 --batch "$BATCH_ID" --selection "$SELECTION" --channel message`
  (or stage 3). Send exact JSON via t3_thread_send. Bind its new run as above. Never use a fresh task ID.
- **delivered**: verify evidence via `evidence --markdown` from the task root. For PRs read back repo,
  base, remote ref, head, permissions and final verification. Do not automatically clean up or merge.
- **duplicate**: no action. **hold**: relay business impact, options and technical evidence. No automatic
  retry, approval or stage change. For explicit planning approval recheck the reviewed plan, including
  external references and Trellis freshness. Use `prepare ... --stage 1 --approve-plan` without --launch.
  Keep the same context. Changed plan inputs require renewed review.
- Ordinary steering and cancellation are host actions. Do not invent terminal events for pending decisions.

## Recovery

Run `python3 -B "$FLOW" status "${scope[@]}"` and reconcile against live tools. A prepared request without
a binding may already be running. Only for an unknown transport outcome recheck the frozen batch
via panel.py batch with live capabilities. Stop on failure. Repeat prepare with
`--retry ORIGINAL_REQUEST_ID` and original batch, inputs and channel. The host must deduplicate by
clientRequestId. If uncertain, hold. A bound request resumes observation of that same run. Never change
channel or repeat a push after a lost response. For an already consumed completion, restore the next
step from status and the live readiness gate. Never send a second handoff to repair a missing receipt.
For missing state, divergent HEAD, incompatible plugin version, cancelled run or unresolved publication
inspect the worktree and existing PR before any explicit recovery. On old tasks without a binding, finish
under their original instructions. Do not fabricate a new transport history.

For a **terminal** incident with a confirmed resolution, first reconcile the current HEAD, permissions,
remote effects and pending work. Use a fresh batch with `prepare ... --stage N --resolution FILE`
(approved instructions only), queue without freshContext and bind the new run. This never grants
implementation or publication. Use --approve-plan for the distinct planning-only transition.
Before initialization, retain the original brief and verify the original baseline. At stage entry
rerun context for stages 2–3 only. Standard resumes the same context and checkpoint. On interrupted approval finish activation before marking
implementation authorized in workflow state. If the HEAD no longer matches, stop automatic recovery. An interrupted host with no
valid terminal output requires reconciliation of the original run, not a synthetic success.
