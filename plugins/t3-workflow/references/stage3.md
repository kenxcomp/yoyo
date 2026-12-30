Stage 3 only. Locate t3-workflow from the installed coordinator's real SKILL.md. For each model batch export
T3_MODEL_WORKFLOW to the absolute STATE_FILE from scripts/t3-workflow-state.sh path. Read the locked plan and delivery.md here.
If the handoff names a standing audit ID, first run that plugin's
`python3 -B <plugin-root>/scripts/t3-standing.py advance-check --audit-id <SA-ID>` in the task worktree, before any
state patch or other change. Require this worktree and transition stage-2-to-3 in the reply. On failure stop and request a new decision.
Recheck HEAD, authorization and clean tree, then patch stage3-cr-pr. Run /t3-cr-loop with EXPLICIT_BASE=baseRef
and supplied CR_LOOP_TIER, passing locked decisions and Non-Goals from the locked plan via --scope-brief. Preserve panel batch routing and delegate_task only. Use registered build roots
and repo runner. HOST handles small fixes. Route P0/P1 core or step-back fixes via serial BLUE per
/t3-tdd-adversarial with dispatch registration, terminal state and scope checks. Focused tests between
rounds per test-scope.md. Recheck the PR base before expensive verification if publishing. Then unlock final-gate via scripts/t3-test-gate.py once on convergence for task-scoped full tests and any required archive or Release build (diagnose any unexpected failure). A pass of a build is no test evidence. After any rebase follow tdd-recovery-and-edge-cases.md E1–E2
for SHA remapping, replay and renewed review. Escalate unresolved 4c/4r before proceeding. Use English for all reviewer briefs, scope briefs, ledger notes, escalations, PR bodies, and receipts; only the coordinator communicates with the user.
