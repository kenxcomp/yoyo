# Local observations and offline replay

## Trial results

The pinned baseline is `fbc2247822f9ed5b7a8811a76959c7daa67a369c`. The comparison counts observed UTF-8 bytes in a synthetic run. It does **not** establish provider usage, billing, latency or model quality. The current T3 tool contracts do not guarantee per-run token fields. No provider, paid call, private host store or real PR is used.

| Scenario | Historical bytes | Message trial | Output trial |
| --- | ---: | ---: | ---: |
| A small direct | 12,016 | 18,525 | 20,215 |
| B local / no Trellis | 98,843 | 61,945 | 67,103 |
| B mock PR | 100,018 | 62,222 | 67,380 |
| B signed UI / mock PR | 100,392 | 62,661 | 67,819 |
| C local / Trellis + TDD | 255,579 | 190,243 | 195,401 |
| C mock PR | 256,754 | 190,520 | 195,678 |
| C signed UI / mock PR | 257,128 | 190,959 | 196,117 |
| D planning pause and approval | 99,595 | 66,540 | 73,388 |
| E1 interrupted and recovered | 100,912 | 62,855 | 69,769 |
| E2 concurrent small direct | 12,019 | 18,536 | 20,226 |

A and E2 measure the **cost of opting into the trial**. Keep the existing direct route. Loading the entire communication procedure outweighs the shorter startup message. The sampled traffic for three-stage cases is lower in both channels. Prefer message unless the host can support and resume structured output. A three-stage output run without retries or pauses adds six copies of the schema, three inside script returns and three in host calls.

The largest measured categories in the C-local baseline are role prompts (109,452 bytes across both directions), reads (56,971) and schemas (30,209). Reduce duplication in shared CR prompts, trim fresh-context reads and send only the required role contract. In the message trial one B2+B3 pair goes from 6,072–6,132 to 846–858 bytes. The optional pinned tokenizer estimates 1,862–1,874 → 235–246 tokens for those two bodies together (86.8–87.5% less). That pair measures just two outgoing bodies. The trial moves instructions into context reads, so use the table above to compare all sampled traffic.

## Reproduce

Run from a full source checkout containing all three plugins and the historical commit. The baseline verifier uses `git show` for the original templates, role prompts, schemas and CR scripts. CR work uses a fresh disposable local Git repository with no remote. Verification compares the frozen [snapshot](../benchmarks/baseline.json) including a digest of every detailed task summary. The collector itself requires only the Workflow plugin and Python's standard library.

```bash
cd plugins/t3-workflow
python3 -B benchmarks/replay.py verify-baseline
python3 -B benchmarks/replay.py compare
python3 -B benchmarks/replay.py compare --channel output
python3 -B benchmarks/replay.py report
python3 -B benchmarks/replay.py report --channel baseline
python3 -B -m unittest discover -s observability
python3 -B -m unittest discover -s benchmarks
# Optional. Requires locally cached tiktoken and o200k_base.
uv --offline run --no-project --with 'tiktoken==0.14.0' python -B benchmarks/estimate.py
```

[Fixtures](../benchmarks/fixtures.py) freeze a synthetic task, model settings (`demo/high`), fixed SHA values, launch inputs, simulated state and checks. Both arms assume cold reads, identical capabilities, mock replies and successful acceptance gates. The replay exercises text generation. Gate outcomes and timing are simulated, so a matching gate cannot demonstrate equivalent behavior. Each role dispatch has a distinct synthetic run ID. E2 runs inside E1's interval, so the reported parallel wall time is the span of both intervals.

- Historical B1 excludes the irrelevant execution branch and, on local-only runs, the PR procedure. The coordinator reads the original template for each selected stage once. Both arms include a compact HOST receipt and selection readback on handoffs. The trial counts the complete communication reference once per cold task, writing the launch brief, launch readback and subsequent selection files. The generated B1 includes HOST routing. Context includes stage instructions. Delivery and incident reads are separate.
- Count the script return to the sender, outgoing body, recipient input, generated receipt and recipient return separately. The trial also counts bind and consume replies, event files, incident fields, final evidence rendering and the normalized PR observation file when applicable. E1 models a lost response, a confirmed retry with a second prepare return, a stale result and recovery. The returned output schema is part of `script`. The copy submitted to the host is counted in `schema`. The coordinator skill entry, generic tool envelopes, hidden provider context, source/plan/test contents and uncaptured command argument text are outside this sample. `max_return_bytes` covers tools, scripts and receipts.
- Both CR arms exercise the real initial, incremental and confirmation prompt builders and a seeded P2 finding. One sample slot per mode supplies normalized prompt and ledger sizes, multiplied by 3, 1 and 1 reviewers respectively. Both count writing raw replies. The trial counts short card generation and reviewer context expansion. UI scenarios set the signed design and ui-light tier in handoffs but reuse the same CR sample. No remote publication or tier-specific stopping policy is exercised.
- C adds three designers, one judge, a three-person design review and the two TDD briefs. The independent planning fixture uses the same anonymous candidates and an initial judgment with no prior product decisions in each arm. Its [frozen synthesis](../benchmarks/synthesis.md) is included in the legacy reply, verified against the v2 renderer and read by each design reviewer. Designer, reviewer and TDD replies are simulated. The self-contained v2 judging instructions replace the legacy judge schema read. Both arms count full design-review schemas and writing raw planning replies.

For live validation, pair at least three tasks per class on identical models, efforts, roles and gates. Include failed attempts and report median, range, cache policy and uncovered runs. Keep unallocated coordination in role `shared`. Never extrapolate fees or reasoning from prompt length.

## Optional local collection

Collection defaults to off. The global workflow metrics setting applies when the environment variable is absent. Set `T3_WORKFLOW_METRICS=1` before dispatch to opt in for a script process or `T3_WORKFLOW_METRICS=0` to disable it. Unreadable preferences default to off. The dispatch CLI records only events it can observe locally. A prepared command or generated result measures local text, with no proof of provider delivery. Missing records cannot be recovered by asking the model to repeat the content. Metrics never grant authorization or determine readiness.

Use the exact project key, coordinator thread ID and task ID from `taskMeta.modelConfig._routing`. Run these commands from the installed Workflow plugin root.

```bash
metrics_scope=(--project "$PROJECT_KEY" --coordinator "$COORDINATOR_THREAD_ID" --task "$TASK_ID")
python3 -B -m observability report "${metrics_scope[@]}"
T3_WORKFLOW_METRICS=1 python3 -B -m observability import "${metrics_scope[@]}" < "$USAGE_JSONL"
python3 -B -m observability clear "${metrics_scope[@]}"
```

Import only trusted per-run exports normalized to one JSON object per line, without payloads. For example, the following synthetic provider snapshot already includes cache reads and reasoning.

```json
{"event_id":"snapshot-2","stage":2,"role":"host","run":"R1","batch":"B1","attempt":1,"kind":"usage","direction":"in","model":"demo","provider":"mock","source":"actual","mode":"cumulative","cache_in_input":"yes","reasoning_in_output":"yes","counters":{"input":100,"cache_read":20,"output":30,"reasoning":8,"total":130}}
```

For [cross-thread insights](insights.md), usage rows may also include normalized `effort`
(none, minimal, low, medium, high, xhigh, max) and `problem` (routine, design, implementation,
debugging, concurrency, testing, review). Only supply an effort that the provider actually used.
Omit unsupported or unknown labels. These labels describe usage and never configure a model.
Keep both labels consistent across snapshots of one run. Unlabelled historical runs remain
in their own groups. Older readers may classify labelled rows as malformed.

Import accepts only usage events with unique JSON keys. Use stable event IDs for re-imports and unique IDs for distinct snapshots. A changed attempt or role for the same run and usage event is a conflict. `delta` is for non-overlapping increments. `cumulative` needs one snapshot containing all maxima for that run. Mixed modes, conflicting batches or models within a run and incomparable snapshots are flagged. Missing counters are unknown (`null` or empty groups). Native totals are never reconstructed from cache, reasoning or partial counts. For `estimate`, supply a versioned tokenizer identifier. Estimates and actual usage stay separate. Coverage includes only observed run IDs, including imports. A missing start or gate leaves elapsed time unknown.

Records under `~/.t3-workflow-observations/` persist until explicitly cleared or pruned. Project, coordinator, task, event, model, provider, run, batch and tokenizer identifiers are hashed. Files contain allowlisted labels, time and counts only. Neither prompt bodies nor paths, configuration, links or credentials are stored. Private directories and files use modes 0700 and 0600. Writers atomically publish one event under a shared lock of the task directory. A busy lock is tried again for up to two seconds in total per process, so an automatic recorder never holds up a workflow command for longer. After it has the lock, every store command checks that the path still names the locked directory and otherwise starts again, because [cleanup](#phantom-projects) can replace it. A busy lock beyond that time, an unsafe directory or a measurement error can lower coverage. Reports expose interrupted writes, malformed files, replayed event identities and conflicting counts. A conflict preserves the first observation. Clear only after writers for that task have finished.

## Quality events

Only record observed evidence. For a trusted local JSONL export, supply one
[quality event](quality-event.schema.json) per line (8 KiB maximum including newline).
The collector validates the closed schema, rejects duplicate JSON keys and hashes
event IDs, reviewer IDs, ordered and omitted reviewer IDs and finding IDs before writing. No
titles, evidence text, locations, messages, links, paths or payload fields are accepted.
Use opaque IDs only. Keep source material private and outside this observation store.

```jsonl
{"v":1,"kind":"policy","event_id":"initial-strategy","policy_version":1,"actual":"deep","recommended":"standard","risk":"medium","omitted_reviewers":["slot2","slot3"]}
{"v":1,"kind":"finding","event_id":"r1:slot3:0","stage":3,"reviewer":"slot3","finding":"C1","severity":"P1","outcome":"confirmed"}
{"v":1,"kind":"finding","event_id":"r1:slot2:0","stage":3,"reviewer":"slot2","finding":"C1","severity":"P1","outcome":"duplicate"}
{"v":1,"kind":"test","event_id":"suite1:reuse","stage":3,"outcome":"reused"}
{"v":1,"kind":"rework","event_id":"r2:fix","outcome":"fix"}
{"v":1,"kind":"feedback","event_id":"incident7:rollback","outcome":"rollback"}
{"v":1,"kind":"comparison","event_id":"retry:s1","source":"retry_fork","role":"HOST","problem":"debugging","reason":"buggy_code","origin":{"provider":"antigravity","model":"gemini-4-neon","effort":"high"},"candidates":[{"provider":"codex","model":"gpt-6.2-sol","effort":"xhigh"},{"provider":"claudeAgent","model":"claude-opus-5-5","effort":"high"}],"winner":{"provider":"codex","model":"gpt-6.2-sol","effort":"xhigh"},"outcome":"selected","attempt_round":1}
```

- A policy event with `assessment_source` and `reviewer_order_source` comes from a grouped launch. See
  [frozen policy events](#frozen-policy-events) for its stricter rules.
- Use the same stable task-scoped event ID for each retry. A changed body with the
  same ID conflicts and preserves the first record. The CLI counts identical retries
  as accepted, reports rejected lines and exits nonzero on any rejection. Valid lines
  persist even in a partially rejected batch. An optional stage is 0–3.
- Record one policy per task. Supply the ordered reviewer list before observing
  results when using the policy evaluator. A hand-imported policy can omit the
  omission list if unknown. The optional `reviewers` array preserves the original
  order for offline [replay](policy.md#evaluate-changes-offline). Only a validated [risk assessment](risk.schema.json)
  in `assessment` supports re-evaluation. If supplied together, `risk` must
  equal `assessment.impact`. Omit unavailable evidence.
- Reuse the same finding ID for a root cause across reviews within a task. Assign
  one outcome per source, distinguishing confirmed issues, corroborating duplicates,
  false positives and decisions. Use stable reviewer IDs matching the policy.
  Keep task IDs, slot meanings and versions consistent when comparing samples.
- Test outcomes distinguish `ran`, `failed`, `reused` and `skipped`. Rework outcomes are
  `fix`, `reopen` and `redesign`. Reserve feedback for explicitly observed post-delivery
  `regression`, `reopen`, `rollback` or `clean` evidence. Feedback never marks a gate passed.

Run from the plugin root. Use an existing workflow state file whose routing matches
the checkout and coordinator, or provide the original coordinator and task IDs.
Direct IDs allow feedback after the original worktree has been retired. Verify the
association first. No chat history, PR or user feedback is automatically searched.

```bash
python3 -B scripts/t3-quality.py import --repo "$REPO" --workflow "$WORKFLOW_STATE" < "$QUALITY_JSONL"
python3 -B scripts/t3-quality.py feedback --repo "$REPO" --coordinator "$COORDINATOR_THREAD_ID" --task "$TASK_ID" --event-id incident7:reopen --outcome reopen
python3 -B scripts/t3-insights.py quality --repo "$REPO" --days 30
```

### Frozen policy events

With collection on, each accepted initial `prepare` of a grouped `local-v2` task stores one
`initial-strategy` policy event, whatever the brief contained and with shadow on or off. It is
written after the flow commit and can never change or fail the launch. A retry or a resumed task
stores nothing new, and a task that was launched before this existed is not filled in later.

| Field | Value | Meaning |
| --- | --- | --- |
| `assessment_source` | `coordinator` | The brief had a valid `risk`. The recommendation, risk and omissions follow from it. |
| | `derived` | It had none. Risk and recommendation are a floor from launch facts, with no `assessment` and no omissions. |
| `reviewer_order_source` | `declared` | The ordered `reviewers` of the brief. |
| | `default` | None were usable, so the order is `[]` for Direct, `slot1` for Standard and `slot1` to `slot3` for Deep and Critical. |

A derived floor is at least the actual tier. It is `standard`, or `deep` for full TDD, Trellis design or a
high-risk CR, or `critical` for a Critical launch. It is **not a recommendation**: reports count it
separately and never compare it. A default order is a naming convention and no evidence that a reviewer
took part. If an operator recorded an `initial-strategy` event first, that record stays and the launch
adds a conflict mark. Import and replay reject a marked event that breaks these rules. An older reader
treats a marked event as malformed, so update all readers together.

### Delivery feedback

The coordinator does not ask for feedback at a merge or settlement, because the real outcome cannot be judged
yet. Run this only when the user later explicitly reports an outcome after real-world use, or annotates a
delivery during a `$t3-insights` review. There is no default outcome, and **no feedback means unknown, never
clean**.

```bash
python3 -B scripts/t3-quality.py delivery-feedback --repo "$REPO" --group "$GROUP_ID" --task "$TASK_ID" --outcome clean
```

Use `--coordinator SCOPE --task ID` for an ungrouped task or `--workflow FILE` alone. Outcomes are `clean`,
`regression`, `reopen` and `rollback`. The command first proves that the task was launched: by a flow record
with a bound Worker, by the group record with a bound Worker, or by an observed `result` or `gate` row. It
does not prove the delivery, which is the operator's statement. `final_gate_observed` in its output says
whether a successful final gate was recorded. Without proof of a launch it writes nothing.

The answer is stored once. Repeating it prints `replayed`. A different outcome under the same event ID prints
`conflict`, exits 1 and keeps the first one. Report a later, separate incident with its own `--event-id`. A
refusal starts with a code: `collection-disabled`, `unverified-scope`, `contradictory-record`,
`task-without-launch` or `storage-unavailable`. Repeat the command when the text says that a record or the
store is busy. The older `feedback` command records a statement for any
scope without this check.

## Local retention

Turning off collection preserves existing history. To preview project-scoped expiry,
run `python3 -B scripts/t3-quality.py prune --repo "$REPO" --keep-days 90`.
Only on explicit cleanup authorization, append `--apply` to clear all observations
(including usage and audit flags) for eligible tasks. The command keeps a task
together until both its newest event and newest file modification are older than
the cutoff. Repeated imports refresh the audit flag modification time while
preserving the original event timestamp. Busy, malformed and interrupted tasks
are skipped. Both task clear and project prune validate scope, record names and
audit flag contents before removal. Clear stops if inspection is required. The scan reports
coverage gaps. Empty hashed directories remain. Exports have independent lifetimes.

## Phantom projects

Before the plugin tests had a private HOME, they wrote into the real store. `cleanup-phantoms` finds these
projects. Without `--apply` it is a **preview** that changes nothing and takes no lock.

```bash
python3 -B scripts/t3-quality.py cleanup-phantoms --repo "$REPO" --protect-repo "$OTHER_REPO"
```

A project is a candidate only if it matches the rows of the invocation-error test in every detail: one
coordinator and one task with the literal IDs of that test, one to eleven stage 2 test events with a failure
and a diagnosed invocation error, valid files only, and nothing newer than 24 hours. The repositories of
`--repo` and `--protect-repo` and every project in the strategy and model settings are protected. Everything
else is kept with a `reason`. This is strong evidence and **not a proof of origin**, so read the candidates first.

`--project DIGEST` examines only the named store directory. It waives the test signature and the protection of
known repositories, which `waived` lists, and keeps all other conditions. Naming a project of
`--protect-repo` is refused.

> **Before `--apply`**, stop every session and every store command of a version without the directory check,
> including `clear`, `prune` and reports. The store cannot detect them, and such a process could remove or
> drop new observations. `--apply` confirms that you have done this. The deletion is final.

With `--apply` each task is locked, compared with the scan, moved to `.cleanup` in the store and deleted there.
A task that is busy or has changed is kept. If a run is interrupted, the preview lists its entry under
`leftovers` and the next `--apply` finishes it. Exit code 1 means that `--apply` left an entry which
another run does not hold, or that the command was refused. A preview with `leftovers` exits 0. `--apply` is refused while a repository or a settings file cannot be read.

## Native receipts

[Contribution metrics](contributions.md) use the same opt-in, project boundary,
private immutable store and explicit retention command. Their v1 owner namespace
is separate from task and Host observations. Never import the same event into
both streams or combine their denominators.
