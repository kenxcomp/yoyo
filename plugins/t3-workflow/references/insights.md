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

## Getting data

Set `T3_WORKFLOW_METRICS=1` in **each** coordinator and worker environment running
`t3-flow.py` before dispatch. In isolated shells prefix each invocation, for example
`T3_WORKFLOW_METRICS=1 python3 -B "$FLOW" prepare ...` with the normal arguments.
An export in a separate terminal may not reach T3. The report flag describes only
the current CLI process. This skill does not turn collection on. Unset the variable
to stop future writes. Missing history cannot be reconstructed from a new chat.

The current instrumented path covers protocol handoffs. Legacy cards, ordinary direct
work and uninstrumented agents may leave no records. No task minimum unlocks these.
For actual provider counters use [trusted local usage imports](observability.md#optional-local-collection).
Optionally supply `effort` and `problem` on those JSONL records if independently observed.
Omit unknown labels. A provider's default must not be guessed from today's settings.

The CLI writes JSON to stdout. To analyze on a different account, explicitly save a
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
  are not recorded by the handoff counters. Request relevant evidence if a decision
  depends on them. Compare accepted results per unit of time or cost only when outcomes
  and costs exist. Never infer a best model from a raw token total.
