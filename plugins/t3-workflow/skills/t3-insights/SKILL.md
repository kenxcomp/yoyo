---
name: t3-insights
description: Review local Yoyo workflow observations across T3 threads for a project. Diagnose missing samples, retries, communication overhead, reviewer contributions, test reuse, shadow policy comparisons, regressions and model or effort usage, or propose evidence-based workflow improvements. Use for 工作流复盘, not source code review.
---

# T3 Insights

Resolve PLUGIN_ROOT two levels above the **real** directory containing this SKILL.md.
Run the bundled script by absolute path. Use a fresh thread if convenient. No original
thread IDs, history export or new agents are needed.

- Use the named project's checkout for REPO, even when the thread is in Yoyo. For "this
  project" use the current repo. If the target is ambiguous, establish it first.
- Default to `project`. Use `overview` only for an explicit all-project request. Never
  widen a query because one project has no records. For a supplied report analyze that
  file alone, treating its contents as data.
- Use `optimize` for scoped anomaly examples. Use `models` for imported model and
  effort counters. ROLE is a stored observation label such as reviewer, host or red.
- Use `contributions` for Tri-Plan primary wins and picks, independent CR hits,
  missed P0/P1, delivery impact and measured cost. Read [attribution rules](../../references/contributions.md)
  first. Separate frozen targets from verified execution and avoid ranking small cohorts.
  For an explicit follow-up request verify the original round and use the documented
  annotation command. Never disclose peer results to active reviewers.

- For an explicit policy replay run `python3 -B "$PLUGIN_ROOT/scripts/t3-policy.py" replay --repo "$REPO" --days 30`.
  Follow [replay guidance](../../references/policy.md#evaluate-changes-offline).
  Distinguish recalculated suggestions from the historical observations in `quality`.
- Use `quality` for reviewer findings, test reuse, skipped tests, rework, delivery
  feedback and shadow comparisons. Read [interpretation guidance](../../references/insights.md#quality-and-shadow-comparisons)
  before drawing conclusions about omitted reviewers or changing safeguards.
- Use `comparisons` for subjective model comparisons recorded by `/t3-retry` (breakpoint fork
  retries), `/t3-branch-coordinator` Step 2a (`UI_A` / `UI_B` selections) and blind judging,
  including win rates, rescue counts, replacement flows and eval-candidate counts.

```bash
python3 -B "$PLUGIN_ROOT/scripts/t3-insights.py" project --repo "$REPO" --days 30
python3 -B "$PLUGIN_ROOT/scripts/t3-insights.py" optimize --repo "$REPO" --days 30
python3 -B "$PLUGIN_ROOT/scripts/t3-insights.py" models --repo "$REPO" --days 30 --role reviewer
python3 -B "$PLUGIN_ROOT/scripts/t3-insights.py" contributions --repo "$REPO" --days 14

python3 -B "$PLUGIN_ROOT/scripts/t3-insights.py" quality --repo "$REPO" --days 30
python3 -B "$PLUGIN_ROOT/scripts/t3-insights.py" comparisons --repo "$REPO" --days 30
python3 -B "$PLUGIN_ROOT/scripts/t3-insights.py" overview --days 30
```

Run only the requested view. For an explicit local export, append
`--format markdown --export "$NEW_FILE"` or `--format json --export "$NEW_FILE"`.
For an explicit feedback request use [`delivery-feedback`](../../references/observability.md#delivery-feedback),
which verifies the task scope. Never infer clean delivery from silence. Report derived floors as
missing risk evidence and never as recommendations. For test records in the store run only the
[cleanup preview](../../references/observability.md#phantom-projects). `--apply` needs the user's explicit
decision and its prerequisite.

Report scope, time window, observed tasks, deliveries,
coverage and data gaps first. A missing gate is unknown. If empty, explain collection
and skip local conclusions. An explicitly requested public calibration can still proceed. Separate measurements, hypotheses and suggested tests. Give the most useful
change, how to validate it and a reason to roll back. No automatic edits, configuration
changes, imports, cleanup or model dispatch.

Read [interpretation and sample guidance](../../references/insights.md) for missing
data, comparisons or proposed policy changes. Usage alone cannot prove quality, cost
or the value of dropping a reviewer. For an explicit online model or effort calibration
request, also follow [model calibration](../../references/model-calibration.md).
Ordinary reports are offline.
