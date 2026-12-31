# Execution policy v1

The coordinator owns scope and authorizations. The task host owns evidence. The
evaluator proposes a plan from observed risk. It cannot grant authority, alter a
running task, change a model, or approve a merge. Apply this at intake for new work.
Resolve PLUGIN_ROOT from the real coordinator skill path and use the same project,
coordinator and immutable task ID as the model panel.

~~~bash
POLICY="$PLUGIN_ROOT/scripts/t3-policy.py"
scope=(--repo "$PWD" --coordinator "$COORDINATOR_THREAD_ID" --task "$MODEL_TASK_ID")
python3 -B "$POLICY" preferences "${scope[@]}"
~~~

The effective layer order is global → project → coordinator → task. A specific
user direction for this launch wins. An unset tier keeps the established small
direct or three-stage path. Auto evaluates that same path in shadow only.
A shadow toggle alone changes no gates. No extra Judge or routine round of
model calls is needed. Skip evaluation on unconfigured legacy tasks.

### Ordinary full TDD

For a new bound TDD launch the coordinator normally includes top-level
`"routine":true` with a valid `risk` object and CR tier standard or ui-light
when the change is reversible, its impact understood and no strict requirement
applies. This explicit request is independent of shadow recommendations.
`full-design` and `full-tdd` still require Deep but alone need no extra review.
An explicit `user-required-review` signal or any other Deep or Critical reason
precludes routine. Omit the flag on missing
evidence, strict requests or significant unresolved choices. The original
review path then applies. A routine Trellis task needs three complete,
independent designs and a locked judge decision to close without Phase 3.
Code review retains the initial independent council. Escalate material new
risks before proceeding. Never equate an omitted review with a clean report.

## Assess before seeing results

For an explicit strategy, Auto or shadow, gather concrete evidence about change
size, impact of failure, uncertainty, recovery and exposure. Keep supporting notes
with the task. Use the closed [risk contract](risk.schema.json) for the assessment.
Do not guess low risk from a small diff. With missing evidence keep the existing
safe route and label the observation incomplete. For Auto and shadow a missing or
invalid assessment appears as assessmentStatus in flow status. The observation of a
grouped launch then holds only a [derived floor](observability.md#frozen-policy-events),
which is never compared. Explicit execution tiers still require valid inputs. Never force a lower explicit tier.

~~~json
{"v":1,"complexity":"medium","impact":"low","uncertainty":"low","exposure":"low","recoverability":"high","signals":[]}
~~~

For example, to evaluate a planned full review with three known slots run

~~~bash
python3 -B "$POLICY" evaluate "${scope[@]}" --actual deep --risk "$RISK" \
  --reviewer slot1 --reviewer slot2 --reviewer slot3
~~~

Name slots `slot1`, `slot2` and so on in council order, and use the same names in the
launch brief, the CR slots and the findings. Use the actual number in frozen order.
Omit all slots if unknown. Standard uses slot1. The [strategy](strategy.schema.json) gives design, implementation, tests,
review, arbitration and recovery requirements. Explain material differences in
terms of user impact. The assessment never relaxes repository or user requirements.

| Choice | Execution and safety floor |
| --- | --- |
| Direct | Bounded low-risk changes with easy recovery, all agreed checks and no independent review requirement. |
| Standard | Authorized local work with a short plan, an independent reviewer and risk-dependent independent tests. See [Standard](standard.md). |
| Deep | Full planning, TDD, initial review council and existing convergence gates. Use full Tri-Plan with Trellis or the approved written plan path without it. |
| Critical | Deep plus strict high-risk review. Data loss or irreversible migrations require recovery evidence. |

A single serious consequence can outweigh frequency. High impact, difficult
recovery, high uncertainty, authorization, entitlements, concurrency, mandatory
full design/TDD and shared cross-device persistence need at least Deep.
Critical impact, data loss and irreversible migration require Critical. When
recovery tests apply write actual results as `recovery:<test and evidence>`
in calibration verifiedTests. Never claim an unrun test. Classify old clients
by reach, consequence, reversibility and value of verification. Document any
agreed exclusion before execution. Do not drop required compatibility tests.

### UI polish

[Tests by risk class](test-scope.md#tests-by-risk-class) defines UI polish and its
tests. Route it by the process it needs. An explicit user choice, the safety floors
above and shadow-only Auto stay in force, and a change with a core domain part takes
the route of that part.

- **Direct** when it is bounded, easy to reverse, authorized and needs no independent review.
- **`single-track`** with a `tddExemptReason` when it needs a plan or a calibration checkpoint.
  An explicit Standard choice keeps its independent reviewer.
- CR tier **`ui-light`** whenever it gets a separate CR loop, also after a direct task.

## Dispatch

For a new bound task use [prepare and bind](communication.md). Add these fields
at the top level of the private launch brief, outside meta.

- `strategy` is the explicit user choice in lowercase when supplied. Otherwise
  omit it to inherit. Add `risk` with the object above and `reviewers` with the
  ordered slots, also when no tier is set. Both stay optional where the tier does not
  require them, but without them the observation has no evidence to compare. Leave out
  what you do not know. These inputs stay with the coordinator. The worker gets
  only the applicable instructions. Keep the brief unchanged for transport retries.
- Direct maps to meta.workflowTier `small-direct`. For the legacy direct card,
  run evaluate with --actual direct before launch, only proceed on a direct
  recommendation for an explicit Direct choice. Add --record for this unbound
  evaluation only if collecting. Auto observations never authorize a direct task.
- Standard uses `single-track`, implementationAuthorized=true, a real
  tddExemptReason explaining why full adversarial TDD is unnecessary, and
  `plan` as 1–12 concrete steps. Required RED verification still applies.
  Do not set reserved launch fields standard or critical. If full TDD, blind
  planning, planning-only approval or a non-shared host is required, choose
  the existing compatible route with the user. Never silently bypass a gate.
- Explicit Deep and Critical use `tdd`. Use --tier high-risk for actual Deep-level risks and every Critical task.
  Only approved routine tasks may distinguish full-process signals as above. CR tier is separate from strategy.

Reassess if new evidence changes scope or invalidates a floor. Hold affected
work, report the evidence, decision it can change and cost of the next step.
Respect existing incident, budget, approval and autonomous-mode boundaries.
No live automatic upgrade, downgrade, arbitration or spending is authorized here.

## Machine-wide cap for coding Workers

At most 3 coding Workers run at the same time on this machine, over all repositories and groups. The value is no execution tier and has
only two layers. Change it only when the user asks. The first command prints the `revision` that the second one needs.

~~~bash
python3 -B "$POLICY" wip --scope global
python3 -B "$POLICY" wip --scope global --set 5 --revision "$REVISION"
python3 -B "$POLICY" wip --scope project --repo "$PWD" --set 1 --revision "$REVISION"
~~~

An unset global value means 3. A project value is an extra ceiling for the repository in which the code changes, and both apply. `0`
removes a ceiling, and `--clear` returns to the default. A lower value never stops a Worker that already runs. A waiting task keeps its
tier, risk and authorization. The cap does not count an undeclared `remote-legacy` launch, a raw `non-shared-legacy` card, a raw host call, an
older plugin version or a run that a person starts directly. Commands, answers and recovery are in [wip-cap.md](wip-cap.md).

## Cleanup preferences

Which targets a cleanup may delete is no execution tier either. `t3-policy.py cleanup read|set|clear|reset` manages one entry for `taskCleanup` and one for `coordinatorCleanup`, global and per project, in the same `strategy.json`. A project entry replaces the global one as a whole. There is no coordinator or task layer. Commands, question and effect: [cleanup targets](cleanup-targets.md#1-when-the-user-is-asked).

## Evaluate changes offline

With [collection enabled](insights.md), every accepted grouped `local-v2` launch stores one
pseudonymous policy observation. An ungrouped start stores one if it has an
assessment and a strategy or shadow. Standard also
records its checklist and reviewer dispositions. For other runs the host uses
[quality events](observability.md#quality-events) to record verified findings,
test reuse, skips, rework and later feedback. Never infer them from elapsed time.

~~~bash
python3 -B "$POLICY" replay --repo "$REPO" --days 30
python3 -B "$PLUGIN_ROOT/scripts/t3-insights.py" quality --repo "$REPO" --days 30
~~~

Replay applies the current rules to recorded assessments. For a private JSONL
fixture use --file instead of --repo, with actual and assessment per row, optional
recommended, ordered reviewers and findings in the quality event format. Compare
actual and previous recommendations separately. Direct would omit every review
slot, Standard retains the first, full routes omit none. Only matched findings
with a known original order contribute to replayed discovery counts. Missing
reports and old observations without order cannot establish zero misses. Derived
observations are counted in `derived_assessments` and `derived_floors` and skipped. Without
any matched reports from omitted slots, the discovery result is null. See
reviewer_coverage for partial or mismatched reports. Multiple
policy events in one task are excluded. Findings from omitted slots identify risks
to investigate, never a measured defect rate under a different policy.
