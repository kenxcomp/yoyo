# Blind dispatch and receipt compatibility

## Inputs and ownership

For new blind runs follow [§3–4](plan-protocol.md). The parent projects a fresh claim in one read-only task lock. The child gets the exact marker, a compact JSON header with repo-relative paths and digests, then its role prompt. A designer gets only the PRD pin. A judge also gets the anonymous candidate directory, sorted slot/digest pairs and any approved anonymous product answers. Each child reads the permitted original evidence. The parent alone retains the model batch receipt and dispatch history.

The host still receives target, role, title, client request ID and isolation as separate fields. A generated native task may still cost a copy into the tool. Count it when measuring usage. ACP uses the original task file. Never treat successful projection as authorization to dispatch a second time.

| Material | Owner |
| --- | --- |
| Live code checks, claims, status, evidence IDs, 12 scores and reasons per candidate | Independent judge |
| Winner, exclusions, acceptance or rejection of ideas, quotes and compatibility | Independent judge |
| Product questions, options and trade-offs | Independent judge |
| Approved product answers | User or existing authorized decision policy, echoed verbatim by judge |
| Full implementation-ready design with invariants and acceptance mapping | Independent judge |
| Anonymous report headings, tables, ordering, empty-list markers, Markdown escaping | Validator |
| Mapping and reveal appendix | Existing state engine after lock |

The [raw v2 schema](blind-eval-v2.schema.json) references unchanged legacy field definitions. The compact judge prompt already contains the wire contract. Do not append the schema. See the [post-decision example](../scripts/fixtures/blind-v2.json). Raw v2 requires integer `schema_version` equal to 2. Neither `receipt` nor `synthesis_body_markdown` is a judge field. The validator requires a fact check for each slot, file and line references for confirmed and refuted claims, and verbatim excerpts from the cited claim or evidence for accepted ideas.

## Product decisions across attempts

Keep the approved array outside the checkout through the lock, including all previously answered forks. Use the exact option text or its one-based label (`Option 1`, `Option 2`, …) in `chosen_option`. Preserve the user's words in `user_answer`. Recheck them against the original authorization when resuming. Never infer an answer from the judge's reply.

After a new claim, the projector reads the same run's immutable earlier receipts, skipping failed and invalid replies. It checks the supplied IDs, prior answers and selected options. The new judge gets only the decisions and `decision_context` with each question and selected text. This lets it interpret a reply such as “Option 1” without seeing the earlier evaluation. If evidence is missing or conflicting, stop and reconcile. Never retry an unknown dispatch.

## Evidence and recovery

1. Preserve raw UTF-8 bytes including escapes, whitespace and line endings for `record-result` or `reconcile-and-record-result`. These compare `raw_input_sha256` on retries. Validation at ingest uses `--allow-forks`. A pending fork remains in its immutable attempt result. Read only the questions via `--forks`. Unresolved results cannot lock. For completed judgments use `--verify`. In both modes repeat the original `--decisions` argument exactly if present. A mismatch blocks handoff.
2. The canonical v2 object includes the original fields, generated `synthesis_body_markdown`, and `receipt` containing `raw_json` (original text, recover by UTF-8 encoding without adding a newline) and `sha256` (digest of original bytes). This increases disk storage. Avoid reading the envelope back into model context. Retain these records as task evidence under the existing Trellis access and archive policy. Keep secrets out of task materials. Remove external temporary files after the corresponding handoff is durable.
3. The slot SHA binds the entire canonical file. Active `commit-phase2a` consumes that exact file. Never supply the raw reply as `--input` for an active run. The validator rechecks the original receipt against the committed manifest, recomputes the entire canonical object, and requires byte equality. For offline audit use `validate-blind-eval.pl --input LOCKED --candidates-manifest MANIFEST` without `--allow-forks`, and compare its digest to the locked state. Never write canonical output over a recorded file.
4. Before reveal verify anonymity, product decisions and design quality. Automatic checks detect explicit attribution and bylines. Technical references to the products under review are allowed. The checks cannot prove anonymity of arbitrary prose. The parent must run `--verify` against the approved answers before locking. The state engine alone cannot establish user approval. If a completed result fails verification, stop before lock. Reconcile the source evidence, then abort and re-plan an irreconcilable run without rewriting any result or revealing attribution.

## Existing tasks and rollback

Keep the original role contract for prepared batches and retries. The [unversioned prompt](blind-judge-prompt.md) and [legacy schema](blind-eval.schema.json) remain valid with judge-authored synthesis. Their canonicalization and locked hashes are unchanged. On rollback route **new** batches through that contract and the original pinned inline header. Keep this validator installed until all v2 runs finish. Never convert, backfill or regenerate locked artifacts. Do not mix protocols within one batch.
