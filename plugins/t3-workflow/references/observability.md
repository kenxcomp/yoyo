# Local observations and offline replay

## Trial results

The pinned baseline is `fbc2247822f9ed5b7a8811a76959c7daa67a369c`. The comparison counts observed UTF-8 bytes in a synthetic run. It does **not** establish provider usage, billing, latency or model quality. The current T3 tool contracts do not guarantee per-run token fields. No provider, paid call, private host store or real PR is used.

| Scenario | Historical bytes | Message trial | Output trial |
| --- | ---: | ---: | ---: |
| A small direct | 12,016 | 18,421 | 20,111 |
| B local / no Trellis | 98,843 | 61,841 | 66,999 |
| B mock PR | 100,018 | 62,118 | 67,276 |
| B signed UI / mock PR | 100,392 | 62,557 | 67,715 |
| C local / Trellis + TDD | 255,579 | 190,139 | 195,297 |
| C mock PR | 256,754 | 190,416 | 195,574 |
| C signed UI / mock PR | 257,128 | 190,855 | 196,013 |
| D planning pause and approval | 99,595 | 66,436 | 73,284 |
| E1 interrupted and recovered | 100,912 | 62,751 | 69,665 |
| E2 concurrent small direct | 12,019 | 18,432 | 20,122 |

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

Set `T3_WORKFLOW_METRICS=1` in the workflow script environment before dispatch. Unset it to stop collection. The dispatch CLI records only events it can observe locally. A prepared command or generated result measures local text, with no proof of provider delivery. Missing records cannot be recovered by asking the model to repeat the content. Metrics never grant authorization or determine readiness.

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

Records under `~/.t3-workflow-observations/` persist until explicitly cleared. Project, coordinator, task, event, model, provider, run, batch and tokenizer identifiers are hashed. Files contain allowlisted labels, time and counts only. Neither prompt bodies nor paths, configuration, links or credentials are stored. Private directories and files use modes 0700 and 0600. Writers atomically publish one event and never wait for report or cleanup locks. A busy lock, unsafe directory or measurement error can lower coverage. Reports expose interrupted writes, malformed files, replayed event identities and conflicting counts. A conflict preserves the first observation. Clear only after writers for that task have finished.
