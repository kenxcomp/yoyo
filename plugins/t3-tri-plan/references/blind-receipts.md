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

The [raw v3 metadata schema](blind-eval-v3.schema.json) and [raw v2 schema](blind-eval-v2.schema.json) reference shared legacy field definitions in [blind-eval.schema.json](blind-eval.schema.json). The compact judge prompt already contains the wire contract. Do not append the schema.

- **v3 split payload (default for new `blind-role.pl` judge batches)**: Section 1 is a small strict RFC 8259 JSON object (`schema_version` = integer `3`, excluding `initial_design_markdown`, `synthesis_body_markdown`, and `receipt`), followed by **one** standalone delimiter line `<<<TRI_PLAN_INITIAL_DESIGN_MARKDOWN>>>`, followed by Section 2 containing raw unescaped Markdown for `initial_design_markdown`. Splitting the 40–60 KB design Markdown out of JSON prevents quote-escaping failures while keeping RFC 8259 unique-key strictness intact. Missing, whitespace-padded, duplicated, or malformed standalone delimiter lines fail closed (do not place the delimiter alone on its own line inside the design Markdown; inline backtick mentions remain allowed).
- **v2 single JSON (retained & supported via `--judge-protocol v2`)**: See the [post-decision example](../scripts/fixtures/blind-v2.json). Raw v2 requires integer `schema_version` equal to `2` with `initial_design_markdown` inside JSON; neither `receipt` nor `synthesis_body_markdown` is a judge field. Once a v2 attempt is recorded in a run, subsequent `--decisions` projections automatically inherit `v2` unless overridden, and `--judge-protocol` is also accepted on `--forks` and `--verify` reruns.
- **Shared v2/v3 validator invariants**: Every candidate slot must have at least one fact check; `CONFIRMED` and `REFUTED` claims must cite a concrete file path and line number via either (1) legacy colon `path:line`, (2) a file path (extension-bearing, directory-qualified extensionless such as `src/Makefile:L12`, or recognized/backtick-quoted extensionless filename such as `Makefile#L12` / `Dockerfile line 12`) with an explicit line marker (`:L`, `#L`, `L`, `line`, `lines`, or `-L<N>` range), or (3) a directory-qualified extension-bearing path `dir/File.ext <line-or-range>` (excluding URLs); unmarked bare `File.ext <N>`, unmarked extensionless space citations (`Makefile 12`), bare line numbers, non-file words (`version L12`, `ERROR line 12`), URLs (`https://example.com#L12`), and dotted version phrases (e.g. `Node.js 22`, `Node.js 22 (LTS)`, `Node.js 22.x`) are rejected, while trailing sentence punctuation (e.g. `src/server.ts line 42.`) is accepted; `cherry_picks` require verbatim excerpts from the cited same-slot `CONFIRMED` claim or evidence; `product_forks[].trade_offs` accepts a non-empty string or a non-empty array of non-empty strings (v1 remains string-only; v2/v3 render arrays with `\n` in the report while checking both individual elements and cross-item explicit attribution without false-positiving across unrelated options, and preserve the original JSON value untouched in the receipt).

## Product decisions across attempts

Keep the approved array outside the checkout through the lock, including all previously answered forks. Use the exact option text or its one-based label (`Option 1`, `Option 2`, …) in `chosen_option`. Preserve the user's words in `user_answer`. Recheck them against the original authorization when resuming. Never infer an answer from the judge's reply.

After a new claim, the projector reads the same run's immutable earlier receipts, skipping failed and invalid replies. It checks the supplied IDs, prior answers and selected options. The new judge gets only the decisions and `decision_context` with each question and selected text. This lets it interpret a reply such as “Option 1” without seeing the earlier evaluation. If evidence is missing or conflicting, stop and reconcile. Never retry an unknown dispatch.

## Evidence and recovery

1. Preserve raw UTF-8 bytes including escapes, whitespace and line endings for `record-result` or `reconcile-and-record-result`. These compare `raw_input_sha256` on retries. Validation at ingest uses `--allow-forks`. A pending fork remains in its immutable attempt result. Read only the questions via `--forks`. Unresolved results cannot lock. For completed judgments use `--verify`. In both modes repeat the original `--decisions` argument exactly if present. A mismatch blocks handoff.
2. The canonical envelope includes the validated judgment fields, `initial_design_markdown`, generated `synthesis_body_markdown`, and `receipt`:
   - **v3**: `receipt` contains `raw_payload` (exact original two-segment UTF-8 text, recover by UTF-8 encoding without adding a newline) and `sha256` (digest of exact original raw bytes).
   - **v2**: `receipt` contains `raw_json` (exact original UTF-8 JSON text) and `sha256` (digest of original bytes).
   Avoid reading the envelope back into model context. Retain these records as task evidence under the existing Trellis access and archive policy. Keep secrets out of task materials. Remove external temporary files after the corresponding handoff is durable.
3. The slot SHA binds the entire canonical file. Active `commit-phase2a` consumes that exact file. Never supply the raw reply as `--input` for an active run. The validator rechecks the original receipt against the committed manifest, recomputes the entire canonical object, and requires byte equality. For offline audit use `validate-blind-eval.pl --input LOCKED --candidates-manifest MANIFEST` without `--allow-forks`, and compare its digest to the locked state. Never write canonical output over a recorded file.
4. Before reveal verify anonymity, product decisions and design quality. Automatic checks detect explicit attribution and bylines. Technical references to the products under review are allowed. The checks cannot prove anonymity of arbitrary prose. The parent must run `--verify` against the approved answers before locking. The state engine alone cannot establish user approval. If a completed result fails verification, stop before lock. Reconcile the source evidence, then abort and re-plan an irreconcilable run without rewriting any result or revealing attribution.

## Existing tasks and rollback

Keep the original role contract for prepared batches and retries. Both the [v2 prompt](blind-judge-v2-prompt.md) (`blind-role.pl --judge-protocol v2`) and the [unversioned v1 prompt](blind-judge-prompt.md) + [legacy schema](blind-eval.schema.json) remain valid, and their canonicalization and locked hashes are unchanged. On rollback route **new** batches via `--judge-protocol v2` (or legacy v1 inline headers). Keep this validator installed until all v1/v2/v3 runs finish. Never convert, backfill or regenerate locked artifacts. Do not mix protocols within one batch unless resuming across an upgrade boundary where each attempt carries its own verified receipt version.
