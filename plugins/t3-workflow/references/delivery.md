# Delivery from the task worktree

Never push the target branch or launch new top-level threads. Reuse registered caches and the repo runner.
For Stage 3, require LAST_REVIEWED_HEAD == VERIFIED_SHA == HEAD. Use the CR Step 8 results for this clean SHA.
Check the TDD red tree and replay on change. Recalibrate on HEAD change or missing full evidence and require
check-stage-ready --for stage3. Compare actual inputs, not just HEAD. A /t3-retry adoption can leave unstaged changes without moving HEAD. Resolve pending adoption before reuse. Re-audit role paths and the changed scope, then commit and review any actual code change. Read-only or verified zero-diff comparisons need no rerun. Small direct requires the full agreed checks
at VERIFIED_SHA, without CR. Keep the exact results and evidence paths for each checklist item.

Only if publishAuthorized, fetch origin and require the target to exist, otherwise set publish-held and report
blocked. Require target tip ancestor of HEAD and for Stage 3 the reviewed base to match the live PR merge base.
If stale, rebase with authorization, repeat the Stage 3 remapping/review gates or direct checks. Recheck
clean tree, coverage and exact HEAD immediately before publication. Push only the verified task ref via
`git push -u origin "${VERIFIED_SHA}:refs/heads/<task-branch>"`. A task with the visual gate publishes with
`t3-visual-gate.py push` instead ([visual gate](visual-gate.md), section 6). Never rewrite remote history implicitly.
Use pull_request_list/read first, including recovery after a lost response. Verify repo, base and head.
For grouped tasks (`_routing.groupId` set — Stage 3, Standard, and Small Direct), check the live group `prPrefix` via read-only `python3 -B "$PLUGIN_ROOT/scripts/t3-flow.py" group board --group "$GROUP_ID" --json` immediately before creating or updating a PR and apply that live prefix (if empty `""`, omit any prefix; live group `prPrefix` supersedes launch-card snapshots).
If absent, use pull_request_create only from an exclusive checkout with local/upstream/remote refs equal
to VERIFIED_SHA, otherwise gh pr create with explicit base and head. Hold on conflicts. Read back exact
base, head and URL. Follow host PR linking rules. Local-only skips all remote writes.

Recheck clean tree and SHA. Patch crState (verifiedSha, publishStatus published/local-only, prUrl or empty,
and Stage 3 reviewedBaseSha and lastReviewedHead), then completed. For grouped `local-v2` tasks, immediately
publish the PR milestone receipt (`t3-flow.py result --request <req> --thread <tid> --pr-published [--human-direct --op-key <k>] --deliver`)
or final `task.completed` receipt (`--deliver`), and echo the verbatim `[t3-report:...]` token from `T3_FLOW_DELIVERY_JSON=` in your final reply. Keep full evidence available locally, never auto-clean.
