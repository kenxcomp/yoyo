# Standard task host

Use one bound task thread and one worktree through delivery. The transport stage
remains 1. Follow the supplied bootstrap checks, approved UI constraints, scope,
checklist and authorization. Read the supplied short plan. If a decision would
change the agreed scope or require full TDD or planning, pause via [incident](incident.md).
Never activate a new execution tier, push or merge on the strength of a recommendation.
If the card names the visual gate, a Standard task has no committed plan for it. Write the `json visual-gate` block into a
Markdown file outside the repository, record it with `t3-visual-gate.py contract --file FILE --design PATH`, and keep the
file unchanged. It needs `fixedSize: true` and no `nonUiPaths`. Then follow the [visual gate](visual-gate.md).
Use English for all inter-agent briefs, review dispositions, incidents, and receipts; only the coordinator interacts with the user.

1. Initialize the existing workflow state in stage2-implementing using the supplied
   single-track meta and actual taskThreadId. For non-Trellis set planDocRef to
   `standard:` followed by the supplied standard.planDigest. For Trellis require
   the approved activated plan, committed planCommitSha and taskDir. Check
   stage2 readiness before implementation. Export T3_MODEL_WORKFLOW to the
   absolute STATE_FILE. Keep evidence files private and outside the worktree.
2. The host or separately authorized BLUE owns implementation and relevant unit tests. Consult a specialist
   only for a concrete unresolved question. Commit the change and validate the
   agreed checklist on clean HEAD. When standard.independentTest is true send
   an independent RED the business inputs, expected outputs, retained behavior and integration scope.
   Record the tests and results. A failed or skipped required check blocks delivery.
   Right after you start an exclusive local resource (a port, a lockfile, a simulator), register it from the task worktree with `python3 -B "$PLUGIN_ROOT/scripts/t3-peer-inquiry.py" register --kind KIND --id ID --lifetime task|keep` ([peer inquiry](peer-inquiry.md), section 5). Use `task` when it ends with this task and `keep` with a `--reason` when a person still needs it. If somebody else holds it, pause through [incident](incident.md) and never stop their process.
3. Record calibration via `t3-workflow-state.sh record-calibration --file "$INPUT"`
   with actual status, alignmentSummary, verifiedTests and crFocusNotes. Require
   `check-stage-ready --for stage3` to report READY=1. Remain in stage2-calibrated.
   Obtain one new independent read-only CR_REVIEWER for the complete diff from
   the verified target baseline to this exact HEAD. Provide acceptance criteria,
   applicable repository rules, user constraints and known test limitations.
   Preserve its original response, including every finding and severity.
   Tell it the severity rule for findings about tests alone: P3 for
   [UI polish](test-scope.md#tests-by-risk-class). Elsewhere P2 only if it names a
   core business or data-safety behavior that the tests leave unverified. Damage to
   real data or an external system is judged by that damage.

Classify pre-existing defects separately before recording the review. Never defer a
current P0/P1 by labeling it out of scope. For confirmed unrelated medium/high
bugs, including other locations of the same cause, group by cause and ask the
user explicitly whether to open or link a separate card. Do not create or start it
without confirmation. Waiting on a separate card does not block unrelated delivery.

## Independent batches

Before each dispatch use live capabilities and the same routed workflow. Resolve
CR_SCRIPT to the real installed t3-cr-loop/scripts/t3-cr-state.sh. Use fresh
unique IDs for each role and each new round. For BLUE or RED omit --script
and supply the corresponding role. Keep native provider authorization in force.

~~~bash
python3 -B "$PLUGIN_ROOT/model-settings/panel.py" batch --repo "$PWD" \
  --workflow "$T3_MODEL_WORKFLOW" --id "$BATCH_ID" --roles CR_REVIEWER \
  --script "$CR_SCRIPT" --capabilities "$CAPS_JSON"
~~~

Use the returned target with delegate_task, shared checkout for read-only review,
clientRequestId equal to BATCH_ID. Verify the actual provider, model and options.
Register every delegate via the state engine's upsert-delegate with role,
step=standard, generation, clientRequestId, taskId, childThreadId, link,
hasWorktree, canonicalWorktreePath, branch, headSha, terminalState and disposition.
Increase generation for each new attempt within a role. Only the latest attempt
can supply evidence. Use empty strings for absent paths. Update terminal state from host observations.
The reviewer must be independent of implementation and RED. Never fabricate
an observed selection or treat an absent response as clean.

## Disposition and checkpoint

Create a JSON proof like the following, replacing all illustrative values with
observations. Use full SHAs. For a new target tip verify the original baseRef
resolves to that descendant and integrate it with authorization before rechecking.
The reviewer and optional tester each need a matching single-role batch. Supply
one check per exact completionEvidence item. When RED runs, supply tester with the
same batch, taskId and selection fields as reviewer for that RED dispatch, plus
its own result (passed, failed or skipped) and a nonempty evidence reference.
Completion alone cannot establish a passing test. Keep skipped or failed results visible.

~~~json
{
  "v":1,"base":"<reviewed base SHA>","head":"<verified HEAD>",
  "reviewer":{"batch":"<batch ID>","taskId":"<observed delegate ID>",
    "selection":{"providerInstanceId":"<provider>","model":"<model>","options":{}}},
  "tester":null,
  "findings":[{"finding":"C1","severity":"P3"}],
  "dispositions":[{"v":1,"finding":"C1","severity":"P3","disposition":"defer",
    "resolution":"open","reason":"Copy polish outside agreed scope",
    "evidence":["review#C1"],"head":"<verified HEAD>"}],
  "checks":[{"item":"unit","result":"passed","evidence":"suite#42"}]
}
~~~

Compare the original findings against the file. Assign one stable ID per cause.
Use empty arrays for a clean review. Supply exactly one [disposition](disposition.schema.json)
per finding. Blocking or fix-now stays open until the tree changes and a fresh
review verifies the fix. Carry unresolved IDs forward as blocking or fix-now.
For each cleared ID add a top-level `resolved` entry such as
`{"finding":"C1","evidence":"regression test run 63 passed"}` in the new proof.
Keep IDs stable across rounds. Empty commits cannot clear a required fix.
P0/P1 cannot be deferred. Dismiss only proven false positives or duplicates with
specific evidence. For a duplicate include `duplicateOf` with the original finding ID
from this review at equal or higher severity. Defer only low-value, non-blocking P2/P3 with a documented
reason and residual impact. Prefer a targeted test for disputes. Escalate material
unresolved tradeoffs, avoid consensus rounds on style. Checkpoint validates the
supplied evidence and receipt identity. The host still verifies the actual report
and execution. The ledger stores a digest, so retain the original proof locally.

~~~bash
python3 -B "$PLUGIN_ROOT/scripts/t3-flow.py" checkpoint \
  --request "$REQUEST" --thread "$TASK_THREAD_ID" --file "$PROOF"
~~~

Require ready=true before any publication. For fixes patch stage2-implementing,
commit, repeat tests, calibration and independent review using fresh batches.
Keep the same proof for a transport retry. Repeated failures of the same class
require stepping back after three attempts. Use status to reconcile a lost reply.
Follow [delivery](delivery.md) with Stage 3 SHA and publication checks, using
this checkpoint for the review and the actual checklist for final verification.
Any changed HEAD, base or evidence needs revalidation. Set crState.lastReviewedHead,
reviewedBaseSha, verifiedSha and publication fields, then stage completed. Generate
task.completed with the bound result command. No fresh-context handoff or cleanup.
