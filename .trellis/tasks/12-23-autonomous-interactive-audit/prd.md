# PRD: Autonomous Interactive HTML Audit & Standing Auto-Approve Rules

Target branch: `main`. Baseline: `cede359d4ebe88acd250165ff18cd40cc242668e`. Tier: high-risk, full TDD. Status: planning only.

The four sections from "Goal & User Scenario" through "Remaining Assumptions" are copied verbatim from the user-confirmed launch command. They are the authority. Everything after them elaborates and must not contradict them. Reviews and later stages must read scope boundaries from here.

## Goal & User Scenario
When the user disables $t3-autonomous-mode, instead of only generating a static Markdown document, launch an interactive local HTML review panel in T3 Code's built-in Browser (reusing the loopback HTTP panel pattern of /t3-model-settings and /t3-retry) and also write an offline static HTML snapshot. The page groups all autonomous auto-decisions by decision category, lets the user perform zero-penalty secondary Confirm acknowledgements per category, copy a structured correction prompt for any disputed decision, and click 'Don't ask again' per category to persist standing auto-approve rules locally so future workflows follow the recommended option directly without asking the user, regardless of whether autonomous mode is enabled or disabled.

## Locked Decisions
1. Scope & Safety Floor for 'Don't ask again': Default to per-project (repo) persistence with an in-panel toggle to promote/switch to global scope; every rule is inspectable and revocable at any time in the panel or via CLI. Persisted standing rules MUST NEVER bypass objective technical gates (e.g., pr-auto-merge still requires open, non-draft, conflict-free, whitelisted target branch, exact expectedHeadSha, clean GitHub Codex Review, 0 unresolved/blocking comments, and green required CI), physical human blockers (credentials/2FA), or the rule against auto-creating separate tasks for out-of-scope defects.
2. Interactive Delivery & Persistence: Reuse the proven loopback HTTP server pattern (127.0.0.1:<port>/#<token>, X-Panel-Token + Origin/Host CSRF checks, 30-min idle exit, --t3-preview JSON for preview_open, open-external fallback) so Confirm acknowledgements and 'Don't ask again' toggles persist atomically under ~/.config/t3-workflow/autonomous/ (outside the business git repo). Also write a self-contained offline static HTML archive in reports/<SESSION_ID>.html while preserving backward compatibility for historical sessions and CLI report --stdout.
3. Per-Category Confirm UX (Zero Penalty): Group autoDecisions by existing decision category with clear Chinese business group names (e.g., pr-auto-merge, cr-4r-known-risk, cr-4d-scope-adjudication, stage-advance-1-to-2, stage-advance-2-to-3, rule-file-edit-4h, ui-design-signoff, low-risk-tech-confirm, etc.). Each category provides a Confirm button that records review acknowledgement with zero penalty and no workflow blocking, with a top progress bar ('Confirmed X / N categories'). Each decision item includes a lightweight 'Copy correction prompt' button containing AD-xxx, category, rationale, and evidence so the user can easily ask an agent to follow up if they disagree.
4. Non-Autonomous Standing Rule Execution & Transparency: When ACTIVE=0 (non-autonomous mode) and a decision gate matches a persisted standing rule (project or global scope), the agent executes the recommended option directly without interrupting the user, appends a concise 1-line transparent note in the reply, and writes an auditable entry into a local standing-decision audit log. Wire runtime verification cleanly into t3-autonomous-state.sh, t3-flow.py / group-command.schema.json (or standing-rule auth path), and t3-cr-state.sh (adjudicate-scope / accept-risk / downgrade-p1 / ack-rules) so standing rules are enforced in code rather than prompt text alone, failing closed when no rule matches or objective technical gates fail.
5. Visual Design System: Directly reuse the existing /t3-model-settings and /t3-retry local panel visual tokens, typography, layout rhythm, and component conventions; Step 2a dual-model UI mockups are explicitly skipped.

## Non-Goals
- Do NOT allow any standing rule to bypass objective technical gates (CI/Codex/conflicts/whitelist on PR merge), physical blockers (login/2FA/secrets), or manual approval for creating separate tasks for out-of-scope bugs.
- Do NOT add remote cloud sync; persist strictly on the local host under ~/.config/t3-workflow/.
- Do NOT break existing t3-autonomous-state.sh historical session JSON archives, existing group permit serialization (I-6/I-16), or CLI report --stdout.

## Remaining Assumptions
- All state, Confirm receipts, standing rules, standing-decision audit logs, and offline HTML archives live outside the business git repo under ${T3_AUTONOMOUS_STATE_DIR:-~/.config/t3-workflow/autonomous/}.
- When a session has 0 autoDecisions, the panel still renders cleanly with an empty state, Checklist B (if any), patrol/cleanup receipt, and the Standing Rules Management section so users can review/revoke rules anytime.

## Background (observed in the current code)

- `plugins/t3-workflow/scripts/t3-autonomous-state.sh` (bash 3.2 + embedded Perl) owns sessions under `${T3_AUTONOMOUS_STATE_DIR:-$HOME/.config/t3-workflow/autonomous}/<projectKey>/`. `disable` writes `archive/<sid>.json`, then the session file, then `reports/<sid>.md`. Session state is `schemaVersion: 1` with a closed schema (`references/autonomous-state.schema.json`).
- `evaluate-risk` returns `ACTIVE=0`, `DECISION=manual-required`, exit 1 whenever no session is active. `record-decision` refuses in that case. No path authorizes a decision outside an active session.
- Decision `category` is an open string. The engine knows a fixed low-risk and high-risk list and accepts any other value with an explicit or `medium` risk tag.
- The `pr-auto-merge` whitelist (`allowMergeTargets`) lives only on the session, so it does not exist when `ACTIVE=0`.
- `communication/group_commands.py` admits `authSource: "autonomous-policy"` commands only after `permit`, which holds the session lock and then the group lock so that `disable` and permit are serialized (I-6). `verify_merge_gate` re-checks the live PR before every merge (I-16). `authorize_command` in `group_store.py` is the shared execution gate.
- `t3-cr-state.sh` accepts `--autonomous-session` in `ack-rules`, `downgrade-p1`, `accept-risk` and `adjudicate-scope` as a syntactically valid token. It does not look the session up. Standing rules need a real lookup, not another unchecked token.
- `t3-cr-loop` is a separately installable plugin. It already reaches the sibling `t3-workflow` plugin by relative path and tolerates its absence for metrics.
- Two loopback panels exist: `model-settings/panel.py` and `retry/panel.py`. The two follow the same pattern (random port, URL-fragment token, Host and Origin checks, CSP, idle exit, `--t3-preview` JSON, `open-external`).

## Functional requirements

### R1. Audit panel
- R1.1 Launch for an active, disabled or archived session, and with no session at all to manage rules only.
- R1.2 Bind to `127.0.0.1` on a random port with the token only in the URL fragment. Enforce Host on every request, token on every API request, and Origin on every write. Limit body size, send a restrictive CSP and `no-store`, and exit after 30 idle minutes.
- R1.3 Group `autoDecisions` by category under Chinese business names. Unknown or custom categories still render, showing the raw key. Show risk, options considered, adopted choice, rationale, evidence and thread link for each decision.
- R1.4 Confirm acknowledges a category. It never changes a decision, blocks a workflow or carries a warning for leaving it undone. Progress shows confirmed over total categories. If decisions are added to a category after it was confirmed, it must not be shown as covering the new ones.
- R1.5 Copy correction prompt yields text with the decision ID, category, choice, rationale, evidence and session identity, with untrusted text clearly delimited.
- R1.6 "Don't ask again" creates a project rule by default, can be switched to global, and can be revoked. The rules manager lists all rules that affect this project.
- R1.7 Show Checklist B, patrol and schedule-cleanup receipts, including the failed-cleanup warning. Provide loading, empty, error, retry and conflict states, keyboard access and light and dark themes.
- R1.8 All recorded text is untrusted data. It must never execute or break layout in either the live or the offline page.

### R2. Offline archive
- R2.1 `disable` writes a self-contained `reports/<SESSION_ID>.html` next to the existing Markdown report. It opens from `file://` with no network and no server, and shows no controls that cannot work offline.
- R2.2 Existing output keys, the Markdown report, `report --stdout` bytes and historical session JSON stay compatible. A failure to write HTML or start the panel must never undo or block disabling the session.

### R3. Standing rules
- R3.1 Persist project and global rules atomically outside the repository, with owner-only permissions, an optimistic revision check, and a defined precedence when both scopes match or conflict.
- R3.2 Creating or widening a rule requires an explicit user action in the panel. The CLI offers inspection and revocation and must not offer agents a way to grant themselves a rule. Same-account processes are not a cryptographic boundary, as ADR 001 already states.
- R3.3 A rule authorizes only the option the agent already recommends. It never records a fixed answer.
- R3.4 Categories have a code-owned eligibility registry. Physical blockers and creating separate tasks for out-of-scope defects are never eligible, in any encoding. The design must state how every other category is treated, including the open-ended catch-alls and destructive or release categories, and must raise a product fork if it wants to narrow what the user can opt into beyond the locked floor.
- R3.5 `pr-auto-merge` needs an explicit non-empty target whitelist when `ACTIVE=0`. An absent whitelist fails closed.

### R4. Runtime enforcement when `ACTIVE=0`
- R4.1 A single authority decides whether a rule matches. The shell engine, `t3-flow.py` groups and `t3-cr-state.sh` consume that authority and do not reimplement matching.
- R4.2 No matching rule, a corrupt, unreadable or unsupported store, an ambiguous identity, or a missing `t3-workflow` sibling results in the existing manual behavior.
- R4.3 Every use writes an audit entry before or atomically with the authorization, recording rule, scope, revision, category, all available options, choice, rationale and evidence. A retry does not duplicate it. If the audit cannot be written, the decision is not authorized.
- R4.4 For grouped commands, revocation and execution permit are serialized the way `disable` and permit are today. A revoked rule authorizes nothing new. `pr.merge` still passes `verify_merge_gate` on every attempt.
- R4.5 `ack-rules`, `downgrade-p1`, `accept-risk` and `adjudicate-scope` verify the authorization against the exact pending fingerprint and record its origin in the ledger. Their existing eligibility checks remain. Idempotent replay keeps working after a rule is revoked.
- R4.6 When `ACTIVE=1`, existing session authorization is unchanged. The design must state how a standing rule and an active session interact.
- R4.7 The engine emits a stable one-line note that the agent includes in its reply.

### R5. Packaging and documentation
- R5.1 Update installer resource lists, contracts, schemas, both skill entry points and the protocol references that describe decision gates, plus the English and Chinese READMEs together. Record the authorization change in the ADR.
- R5.2 The `t3-autonomous-mode` skill opens the panel on disable and on request, with a link to the archive when a browser is unavailable. It still never pastes the full report.

## Constraints

- bash 3.2 and Perl core modules, Python 3 standard library, and browser-native JavaScript. No new dependencies.
- Keep the global lock order. State where any new lock sits in it.
- New production files should stay under about 500 lines. `t3-autonomous-state.sh` and `t3-cr-state.sh` are already far beyond that, so prefer small new modules with thin integration points.
- Agent-to-agent text and artifacts are in English. Panel text for users is Chinese.
- Do not place private paths, URLs or tokens in published assets or logs.

## Existing behavior that must be retained

| ID | Behavior | Coverage |
| --- | --- | --- |
| K1 | With no rules, `ACTIVE=0` output, exit codes and manual gates are unchanged | `test-t3-autonomous-state.sh`, `test-t3-cr-state.sh` |
| K2 | Historical session and archive JSON load and report without migration | `test-t3-autonomous-state.sh` plus a fixture from the baseline format |
| K3 | `report --stdout` Markdown is byte-identical for the same session | new golden comparison |
| K4 | `autonomous-policy` permit serialization and recovery (I-6), live merge gate (I-16) | `test_groups.py` |
| K5 | `--user-confirmed` and `--autonomous-session` behavior in CR commands | `test-t3-cr-state.sh` |
| K6 | `t3-cr-loop` works without `t3-workflow` installed | `test-t3-cr-state.sh`, `test_install.py` |
| K7 | `disable` is idempotent and requires schedule cleanup status | `test-t3-autonomous-state.sh` |

## Acceptance criteria

| ID | Observable outcome |
| --- | --- |
| A1 | Opening the panel for a session returns a loopback URL through `--t3-preview` JSON. Requests with a wrong Host, token or Origin get 403 and change nothing |
| A2 | Decisions appear once each under the correct category. Confirm persists across reload and a new server, and the progress count matches |
| A3 | A decision added after Confirm makes that category show as needing review again |
| A4 | The correction prompt contains the decision ID, category, rationale and evidence, including for text with markup, backticks and newlines |
| A5 | "Don't ask again" creates a project rule. Switching to global and revoking both persist. A stale revision is rejected with a refreshable conflict and no lost update |
| A6 | A project rule in one repository has no effect in another. A global rule applies to both |
| A7 | With `ACTIVE=0` and a matching rule, the decision is allowed, exactly one audit entry exists after retries, and the one-line note is emitted |
| A8 | With `ACTIVE=0` and no rule, a revoked rule, a corrupt store, or an ineligible category, the decision is refused and nothing is executed |
| A9 | For `pr.merge` under a rule, each single failure (closed, draft, conflict, base not whitelisted, head changed, Codex not clean, unresolved threads, blocking comments, CI not green) blocks the merge |
| A10 | Revoking a rule before permit rejects the command. A permit already committed recovers in the same way as today |
| A11 | Each of the four CR commands accepts a verified standing authorization and refuses a forged, mismatched, revoked or missing one. The ledger names the origin |
| A12 | `disable` writes both reports. The HTML has no external references, renders without a server, and does not execute injected markup. A forced HTML failure still leaves the session disabled |
| A13 | A session with no decisions renders an empty state with Checklist B, receipts and rules management |
| A14 | Old session JSON and `report --stdout` pass K2 and K3 |
| A15 | All suites listed in `CLAUDE.md` and the new Python and JavaScript tests pass on the final HEAD. The installer refuses to install when any new resource is missing |

## Open technical questions for the design

1. Which component is the single matching authority, and how do Perl, Python and the separate CR plugin call it?
2. Where does the authorization become irreversible for ungrouped decisions, grouped commands and CR commands, and what happens on a crash at each boundary?
3. What identity ties a CR command to an audited authorization so that it cannot be reused for a different fingerprint or class set?
4. How do Confirm receipts bind to the decisions the user actually saw?
5. How much of the existing panel server and styles is shared, and is extraction worth its risk to the two shipped panels?
