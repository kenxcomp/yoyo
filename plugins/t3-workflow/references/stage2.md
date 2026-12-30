Stage 2 only. Locate t3-workflow from the installed coordinator's real SKILL.md. For each model batch export
T3_MODEL_WORKFLOW to the absolute worktree-private t3-workflow-state.json from scripts/t3-workflow-state.sh path.
If the handoff names a standing audit ID, first run that plugin's
`python3 -B <plugin-root>/scripts/t3-standing.py advance-check --audit-id <SA-ID>` in the task worktree, before any
state patch or other change. Require this worktree and transition stage-1-to-2 in the reply. On failure stop and request a new decision.
Read the approved plan (Trellis PRD, design, implementation, JSONL and fresh activated gate, or planDocRef).
Recheck authorization, HEAD and clean tree before patching stage2-implementing. Never edit or push target.
Reuse registered outputs and repo test runner (default focused-only via scripts/t3-test-gate.py, see test-scope.md for explicit project acceptance). Archives and Release builds wait for the final gate (test-scope.md, "Heavy builds"). Run /t3-tdd-adversarial through Step 5.2.5,
including contract and per-ID evidence. For an approved single-track exemption implement and verify
directly, still applying Step 5.2.5. Apply the disposition of each entry in the plan's list of obsolete UI tests in the
same change and check each one during calibration (test-scope.md, "Obsolete UI tests"). Stop and report material plan drift. Commit, record-calibration
and check-stage-ready --for stage3. Use English for all delegate briefs, calibration notes, incidents, and receipts; only the coordinator communicates with the user. Return stage.completed and stop. No CR, publishing or cleanup.
