# Tri-Plan and CR contributions

Use the checkout where the work ran, on the same local account. Enable global
metrics in model settings or set `T3_WORKFLOW_METRICS=1` in the worker processes
before starting. Set it to `0` to opt out. No Auto or shadow switch is required.
Install the three plugins as siblings from the same checkout for both native
collectors. A missing collector never blocks a review or a plan. A single
authorized run is enough to check capture. A single verdict cannot rank models.
Retries of CR transitions and Standard checkpoints require both original and
current collection consent in the same scope. Turning metrics on later cannot
recover opted-out results. An interrupted collector followed by a retry, scope
change, opt-out or plan replacement can lose historical attempts or leave
an invalidation missing. Check native records before relying on those cases.

```bash
python3 -B "$PLUGIN_ROOT/scripts/t3-insights.py" contributions --repo "$REPO" --days 14
```

Here PLUGIN_ROOT is the real `plugins/t3-workflow` directory. Use `--format markdown`
for a readable summary with JSON details. Each project includes its linked
worktrees. The window starts at the first observed receipt per round. Widen it
to include old reviews with recent feedback. Add `--min-followup-days 7`
to focus on CR rounds closed at least a week ago. Older rounds with no end
receipt remain visible as incomplete, using the first observation for age.
Follow-up uses the original closure time, even if a receipt arrives days later.
Older seals without that time have unknown duration and are excluded by a
positive follow-up filter (`scan.unknown_followup`). This controls the
opportunity for feedback, without implying feedback actually arrived. Only recorded rounds are observable.
There is no backfill from conversations. Keep the same frozen `T3_MODEL_WORKFLOW`
path throughout a bound workflow. Leave it unset for standalone use.

Model, version and provider IDs are SHA-256 prefixes. Repeat `--identify MODEL_ID`
with exact known IDs to print a local lookup table. This option cannot be combined
with `--export`. Keep even pseudonymous reports private. The reader never fetches
a model list or substitutes today's settings. The `verified` field distinguishes
an execution confirmed against a receipt by the operator from a requested target.
Missing effort is an empty string. Version and unknown rates use null.

## Check one run

1. Before collecting, record the existing project totals. Use the ordinary
   workflow on a real, authorized task. Keep synthetic tests in a temporary HOME.
2. Check that no candidate assignment is visible while judging. After canonical
   Phase 2b, compare the single valid round, three entries, winner and pick counts
   to the locked evaluation and reveal. Retry of identical input adds no win.
3. For a completed CR compare slot attempts, results and each merged class to
   the native round. A missing or partial receipt cannot establish sole discovery.
   For Standard compare the verified checkpoint. Compare `bound` and `standalone`
   separately. A missing result is not a zero-finding review.
4. Inspect `scan`, both coverage objects and omitted group counts before analysis.
   Conflicting or malformed cases are excluded. Unpublished temporary files
   appear in `scan.interrupted` and never invalidate unrelated completed rounds.
   Inspect interrupted writes before cleanup or drawing conclusions. Up to ten case
   folder prefixes appear in `scan.excluded_case_refs`. Keep the original
   task ledger to investigate. The owner directory is the SHA-256 of
   `native-contributions-v1` and the case folder is the SHA-256 of the local
   case key. Existing project retention covers these folders. Workflow `quality`
   reports have a different task denominator. Never add them to these counts.

## Interpret the report

- `plans.models` counts participations with valid verdicts, primary wins,
  win rate, rounds with local picks and number of picks. `matchups` separates
  judge and candidate combinations. A replaced verdict stays historical.
  Current adoption requires a matching completed reveal in the checkout
  passed to `--repo`. The native lookup checks active `.trellis/tasks/<task>`
  directories and returns only matches for already recorded cases, runs and
  scopes. Historical wins include linked worktrees. An archived, unavailable
  or replaced task without an invalidation receipt contributes to
  `plans.coverage.unknown_current` and cannot contribute to delivered counts.
  Only confirmed follow-ups describe whether its primary design was retained,
  implemented, delivered or discarded. No adoption is inferred from a win.
  Failed and cancelled designs cannot be assigned to models before reveal.
  `judge_in_roster` checks exact model IDs only. Review family overlap manually.
- CR reviewers independently review the full initial scope. Never divide by
  provider specialty, reveal peer findings early, incentivize finding volume
  or penalize agreement. Keep incremental and confirmation boundaries intact.
  One confirmed root counts once for the team and once for each reporting
  route. Completion, zero findings, peer misses and shared hits use independent
  slots even when the model is identical. The model receives one hit per root.
  Known rechecks do not create hits. Revisions supersede earlier levels.
  Scope decisions remain in the original ledger. `peer_misses` describe
  differences within a round. `known_misses` require later evidence of a
  team omission. Silence is unknown. Neither measure gives actual recall.
- The false positive denominator contains confirmed and explicitly false
  claims only. Evidence types, independent checks and delivery actions are
  separate. A static proof can be sufficient. A decision alone proves no action.
  Shared actions count once per root and action at team level.
- Compare equivalent risk, problem, purpose, versions, effort, opportunity and
  follow-up time. Use matched samples and inspect [sample guidance](insights.md).
  Incomplete follow-up, selective routing, reviewer overlap, missing identities
  and judge preferences can bias results. Group limits are 40 per view.
  Investigate omissions with all slots present before considering a pilot.
  These data cannot change dispatch, gates, subscriptions or Auto.
- CR team and model costs cover recorded reviewer attempts only, including retries and failures.
  `elapsed_ms` sums measured work. `round_wall_ms` sums observed round intervals
  including waits and is unknown for Standard checkpoints and rounds without
  a valid completed reviewer. Per-case
  and per-severe ratios require complete measurement and a positive denominator.
  Check `cost_gaps` for incomplete results, skipped attempts and Standard
  checkpoint-only coverage. `measured_usage` retains observed subtotals.
  A missing start, a missing slot or a disputed attempt with a single verified
  usage receipt can contribute to the team subtotal only. If multiple attempts
  claim completion for one slot, its findings cannot be attributed or annotated.
  Ambiguous attempts, missing slots and
  incomplete rounds suppress unit costs for every group the evidence could
  match. Unknown dimensions cannot rule out a match. Compare effort only
  when both values are known and both are requested or both verified.
  A retry split across different routes or verified identities suppresses
  per-model totals for that slot without guessing its earlier execution identity.
  The separate `including_rework` totals add verified remediation work only
  when every included round and measurement is complete.
  Untracked work, human time and subscription costs are outside
  this boundary. Never infer a monetary ROI or total delivery cost from it.

## Verified follow-ups

Only on an authorized feedback or measurement request, validate evidence in
the original task. Send one JSON object per line to the local command below.
Check accepted and rejected counts. This is an operator attestation, not a
provider authentication service. Never send source, free text, proposals, test
logs, secrets or evidence bodies. Use a stable opaque reference for `proof`.
Keep the matching evidence and rationale with the original task. Only a hash of
the reference is stored. Do not automatically publish private benchmark cases.
Each annotation validates and publishes under the same case lock. If the
case is busy, retry the unchanged entry after the other writer finishes.
Recheck the latest revision before submitting a different decision.

```bash
python3 -B "$PLUGIN_ROOT/scripts/t3-contribution.py" annotate --repo "$REPO" < "$PRIVATE_JSONL"
```

All records require `case`, `round` (strings), `kind`, `verified: true` and
`proof`. CR records also require exact original `base` and `head` commit IDs.
Use the incremental start when applicable. Get the keys with
`t3-cr-state.sh contribution-id ROUND_DIR` from the original checkout. For
Standard use the SHA-256 of Python `json.dumps([coordinator, task])` and the
reviewer batch. For plans use the [post-reveal lookup](../../t3-tri-plan/references/plan-protocol.md#optional-local-contribution-receipts).
Never infer an earlier ID from today's configuration.

Example of a confirmed omission with placeholder keys and commits, to replace
only after checking the original review and subsequent evidence.

```json
{"kind":"cr_miss","case":"CASE","round":"1","base":"BASE_SHA","head":"HEAD_SHA","finding":"late-42","severity":"P1","source":"feedback","status":"confirmed","revision":1,"existed":true,"in_scope":true,"unreported":true,"verified":true,"proof":"incident-42"}
```

- `cr_miss` requires a completed full roster, a stable root ID, severity P0/P1,
  source `test|review|feedback|rollback`, and contiguous revisions from 1.
  Confirm the issue existed on this baseline, was in scope and was unreported.
  A class reported in this or an earlier round of the same case cannot be
  relabeled a miss. Both annotation and reporting exclude rounds with mixed
  collection scopes from that history. Check `scan.ambiguous_rounds` before
  interpreting omissions. A later discovery can document an earlier omission.
  Use `withdrawn` to retract,
  `new_change` or `out_of_scope` for unrelated regressions, and the original
  class ID for `unfixed` or `accepted_risk`.
- Approved partial rounds permit checks and impacts for intact, reported
  claims. They cannot substantiate team misses.
- `cr_check` requires original `slot`, `finding`, `evidence` and independent
  check `result` of `verified|failed`. `cr_impact` requires `finding`, `evidence`
  and `action` of `fix|test|block|redesign|accept_risk`. Use the original
  merged class ID. Evidence types are `location|static|reproduction|test|fix_verified|unknown`.
- `cr_usage` requires `slot`, positive `attempt`, `provider`, `model`, `effort`
  and the original `run` if captured. Optional fields are `version`, `tokens`,
  `elapsed_ms` and `cost_micros` (actual billed USD millionths only). Supply
  a single complete receipt per attempt. Do not mix estimates with actuals.
- `cr_rework` records one verified total for non-reviewer remediation after a
  completed round and before the next review or delivery. Supply measured
  `tokens`, `elapsed_ms` or `cost_micros` using the same units as `cr_usage`.
  Include unsuccessful fix and test attempts. Exclude reviewer runs and all
  work counted in other intervals. Record zero only when verified. Omit
  unknown dimensions. Never attribute shared remediation to one model.
- `plan_execution` uses `position` 0–2 in revealed slot order or 3 for judge,
  `provider`, `model`, `effort` and optional `version`. Route mismatches are
  rejected. Superseded designs retain historical execution evidence and
  reject new adoption annotations, including replays. `plan_adoption` uses a contiguous `revision` from 1 and the current
  primary design `status` of `retained|discarded|implemented|delivered`.
  Run it from the original checkout before archiving the task. If Tri-Plan
  cannot verify the current reveal, adoption is rejected. If a replacement
  races with annotation, a previously accepted entry may later be ignored.
- `context` for either protocol requires `risk` of `low|medium|high|critical|unknown`
  and `problem` of `routine|design|implementation|debugging|concurrency|testing|review`.
