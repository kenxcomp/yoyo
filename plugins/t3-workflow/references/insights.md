# Reviewing Yoyo in a fresh thread

Run in the same local user account as the workflow. The target is the project whose
tasks ran, even if the analysis thread is in Yoyo. Linked worktrees share the same
Git common directory. A new clone, a moved repository or another machine can have
a different identity. There is no need to reopen a coordinator thread.

## When to use it

- **Before any tasks** check setup, scope and whether local records exist. After one
  instrumented dispatch, check for traffic. After one delivery, check for a start,
  gate, elapsed time and any retries. Investigate a serious incident immediately.
- **After roughly 5–10 comparable deliveries** look for repeated overhead and form
  hypotheses. Compare similar paths, risks, task sizes, model versions and efforts.
  Keep failures and missing observations visible to avoid survivor bias.
- **Around 20–30 comparable tasks per alternative** consider a controlled pilot.
  These are planning heuristics, never a statistical guarantee or an automatic
  permission to lower a gate. For rare severe failures examine independent findings,
  regressions and recovery evidence. If unknown, retain the existing safeguards.
- Repeat after a workflow or model change, or when retries or user-reported defects
  recur. Use independent samples. Overlapping trailing windows share tasks.

## Independent review and design contributions

For `/t3-insights contributions --repo /path/to/project --days 14`, see
[verified follow-ups and metric definitions](contributions.md). Compare revealed
plans and independently confirmed roots separately from Host summaries.

## Getting data

Collection is off by default. An explicit global metrics preference applies when
the environment variable is absent. To override it per process, set
`T3_WORKFLOW_METRICS=1` in **each** coordinator and worker environment running
`t3-flow.py` before dispatch. In isolated shells prefix each invocation, for example
`T3_WORKFLOW_METRICS=1 python3 -B "$FLOW" prepare ...` with the normal arguments.
An export in a separate terminal may not reach T3. The report flag describes only
the current CLI process. This skill does not turn collection on. Set the variable
to `0` to stop writes in that process. Missing history cannot be reconstructed from a new chat.

Instrumented paths include protocol handoffs, recorded policy decisions and Standard review checkpoints. Legacy cards, ordinary direct
work and uninstrumented agents may leave no records. No task minimum unlocks these.
For actual provider counters use [trusted local usage imports](observability.md#optional-local-collection).
Optionally supply `effort` and `problem` on those JSONL records if independently observed.
Omit unknown labels. A provider's default must not be guessed from today's settings.

The CLI writes JSON to stdout by default. Every view also accepts `--format markdown`.
Use `--export NEW_FILE` only on request. It creates a private local file and refuses to
replace existing files or links. The report includes aggregates and pseudonymous
aliases only. To analyze on a different account, explicitly save a
report in a private file and supply it to the reviewing agent. Reports contain pseudonymous
identifiers and activity counts. Do not publish them or send them to model search sites.

## Reading the numbers

- Select tasks by start time within the trailing window. When no start exists use the
  earliest known event. Keep the whole selected task through the scan time so cumulative
  usage is not split. Long-running tasks that started earlier need a larger window.
- `scan` covers storage health across the selected directories, including older files.
  Corrupt, missing, unsafe or busy scopes reduce coverage. Concurrent writes can appear
  on the next scan. Never run cleanup to diagnose missing data.
- `counts.tasks` includes partial and usage-only observations. Missing start, gate and
  usage categories overlap. A delivery is a recorded successful final gate. The duration
  sample requires a start and a gate in that order and includes human waits. No
  denominator here includes unobserved tasks. Report the sample size beside each median.
- `observed_bytes` includes measured transfers at both ends. It is neither billed
  tokens nor a complete request transcript. An outbound retry and recovery may describe
  one transport incident. Do not add those counters into a defect count.
- `optimize` reports up to ten flagged task aliases and the full flagged count. Investigate
  repeated failures, invalid receipts and retries before assuming a model problem.
  A large transfer is a candidate for investigation, not proof of waste.
- `models` groups by provider, model, role, stage, reported effort, problem type and
  accounting convention. Aliases are hash prefixes. Use `--model EXACT_ID` to match a
  known model without printing its name. `--role` and `--model` filter those usage
  groups only. Coverage remains for the full selected cohort. Groups overlap by task.
  At most 40 groups are shown. Missing counters are unknown. Keep estimates, tokenizers,
  cache conventions and actual observations separate. Run coverage counts distinct
  observed runs per task, including imported usage. Missing run IDs limit that denominator.
- Quality, unique reviewer discoveries, exact bills, task complexity and regressions
  require separate evidence beyond handoff counters. Request relevant evidence if a decision
  depends on them. Compare accepted results per unit of time or cost only when outcomes
  and costs exist. Never infer a best model from a raw token total.

## Quality and shadow comparisons

Use `quality --repo "$REPO" --days 30` for a stage breakdown. All views include
quality totals. The observation window follows task starts, so use a larger window
for recent feedback about older deliveries. The [quality event contract](observability.md#quality-events)
describes trusted imports and explicit feedback.

- Compare `quality.coverage` with all observed and delivered tasks. Findings, test
  outcomes and feedback come from separate records. Missing reports can hide genuine
  problems. No feedback does not mean clean delivery. Feedback event totals include
  separate incidents. `feedback_tasks` counts distinct tasks per outcome, which may
  overlap. `delivered_without_feedback` counts observed final gates without feedback,
  `feedback_without_gate` counts deliveries that only the operator states, and
  `tasks_without_feedback` counts every observed task without an answer. All three
  are unknowns. Record an answer with [`delivery-feedback`](observability.md#delivery-feedback). A test skip says nothing about whether the skipped check was necessary.
- `findings.confirmed` counts confirmed source reports. `confirmed_classes` counts
  distinct confirmed causes within each task. `unique_confirmed` requires exactly
  one observed reporter after including duplicates. Multiple reviewers on one
  confirmed cause yield one shared class. False positives and decisions are separate.
  The highest confirmed severity wins. Repeated reports from the same reviewer
  leave the class count unchanged. These counts depend on complete, accurate
  attribution. An omitted source can make a shared discovery appear unique.
- `shadow` compares actual tiers with recommendations by policy version and risk.
  A launch without a valid risk assessment counts in `derived` instead. Its tiers appear
  in `derived_floors`, which show the least that the launch facts require. Never read
  a floor as a recommendation or as evidence that a tier was too high or too low. See
  [frozen policy events](observability.md#frozen-policy-events).
  Multiple policy events in one task are ambiguous and excluded. The report and
  offline replay also exclude tasks with damaged or interrupted records from
  policy comparison. The scan still reports those gaps. A supplied assessment
  provides the risk group through its impact field. The omitted-reviewer
  table counts observed contributions from reviewers the proposed strategy would
  have dropped. Investigate each uniquely confirmed P0/P1. The
  `omitted_shared_p0_p1` counter additionally captures severe classes reported by
  multiple people who would all have been omitted. Missing reviewer rows
  or omitted lists leave the impact unknown. A declared reviewer order that
  disagrees with finding authors increments `unmatched_reports` and excludes
  the task from omission attribution. `with_omitted_reports` counts tasks where
  at least one omitted reviewer reported a finding. `partial_omitted_reports`
  is the subset with gaps. `without_omitted_reports` counts tasks with named
  omissions but no reports from those reviewers. With no such evidence, discovery
  counts remain null. Even partial reports can overstate exclusive credit.
  Table limits are 40 groups with
  severe discoveries first. Aggregate counts include groups outside the table.
- Keep observed delivery outcomes with the actual tier. A retrospective recommendation
  cannot reveal how the task would have ended with a smaller team. In particular,
  a problem shared by two omitted reviewers could still escape review. Review rework,
  test coverage, provider usage, waiting time and post-delivery feedback together.
  Report unknown manual investigation time, unmetered retries and missing feedback
  before estimating savings. Preserve current safeguards where evidence is incomplete.
