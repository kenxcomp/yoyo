# T3 Branch Coordinator — Adaptive Design-Tree Requirement Interview (On-Demand Only)

Read this file during **Step 1** when a user brings a vague, medium/large, high-risk, or multi-branch requirement to `$t3-branch-coordinator` (or explicitly asks to drill into / clarify requirements). This protocol is **self-contained** — it does not depend on any external `/grill-me` or `grilling` skill being installed.

---

## 1. Adaptive Trigger & Bypass Matrix

Evaluate clarity and blast radius **after** an initial read-only codebase inspection (never before). **Precedence**: verified `$t3-handoff` payloads take the gap/conflict check first; otherwise **high risk overrides small diff size** — only **clear, low-risk** changes may skip or lighten the interview.

| Incoming Request Type | Interview Mode | What to Do |
| --- | --- | --- |
| **Vague / medium / large / high-risk / multi-branch change** — including small changes with data deletion/migration, compatibility, security, or rollback impact (or user asks to clarify/grill) | **Deep Design-Tree Interview** | Run Sections 2–4 to settle every open product, data-safety, compatibility, rollback, and acceptance decision (skip already-unambiguous facets). |
| **Clear, low-risk single-point bugfix or explicit small change** (unambiguous behavior, scope & zero migration/rollback risk) | **Skip / Lightweight** | Inspect codebase, ask **0–1** genuinely blocking question (if any), and proceed directly to Step 2 confirmation card. |
| **External `$t3-handoff` finalized spec / UI payload** | **Gap- & Conflict-Only Check** | Verify referenced artifact paths and cross-check against live code first. **Never re-ask already-settled decisions**; interview ONLY genuine gaps (e.g., missing acceptance/rollback criteria) or conflicts found in the codebase. |
| **Autonomous Mode (`ACTIVE=1`)** | **Context-Aware** | Interactive requirement intake from the user still runs normally; unattended hourly patrols and background decision gates follow `/t3-autonomous-mode` instead of stalling for human interview replies. |
| **Standing rules (`ACTIVE=0`)** | **Never skip intake** | A rule can decide one listed decision category ([standing-rules.md](standing-rules.md)). It never answers the interview or the confirmation card. |

---

## 2. Fact-Finding First & Design-Tree Mechanics

1. **Investigate Facts Yourself First (Zero Lazy Questions)**:
   - Before asking the user anything, inspect relevant code owners, existing product patterns/design tokens, git history, tests, and docs.
   - **Never ask the user facts verifiable from the repository or environment** (e.g., current file paths, existing data schema, framework version, whether a helper exists). Reserve questions exclusively for unsettled product, UX, scope, compatibility, or trade-off decisions.
2. **Walk the Design Tree by Frontier**:
   - Model open decisions as a **dependency tree**: each settled choice reshapes the tree and unlocks downstream branches.
   - **Dependent decisions → strictly 1 question per turn**: if Question B depends on the answer to Question A, NEVER ask B in the same turn or guess A's answer. Wait for A to settle first.
   - **Strictly independent frontier decisions → 1–2 questions per round (hard cap: 3)**: only bundle multiple questions in one round when they are completely orthogonal and high-impact.
3. **Product-First Framing + Recommended Answer (Mandatory for Every Question)**:
   - Frame every question and option from a **product & user perspective**: real user scenario, UX/behavior difference, data/compatibility risk, and delivery pace. Attach file paths, internal fields, or technical details only as brief supporting context — never substitute code jargon for business impact.
   - **Every question MUST include a concrete recommended answer** and a 1–2 sentence rationale explaining the trade-off.
4. **Cross-Harness Interaction Format**:
   - **When the host provides a structured choice tool** (`ask_question` in Antigravity/T3, `AskUserQuestion` in Claude Code, etc.): prefer it for clear single-choice or multi-choice product decisions, placing the recommended option **first** prefixed with `(Recommended)`. Avoid choice cards for trivial yes/no or inherently open-ended free-text answers.
   - **Exception while Kerrigan is active** (`t3-kerrigan.py publish` returned `ready` for this question): use the numbered Markdown below instead of a choice tool, because an open choice card would block an answer that arrives from Kerrigan.
   - **Fallback / plain-chat hosts** (e.g., Codex or when free-text input is needed): render compact numbered Markdown in the **user's language**:
     ```markdown
     ❓ **Q1 — <Short decision topic>**
     <Explain context and core trade-off from a product/user perspective>
     - A. <Option A (user outcome and trade-off)>
     - B. <Option B (user outcome and trade-off)>

     ➡️ **Recommendation: A** — <1–2 sentence trade-off rationale>
     ```
   - Never reopen settled decisions or ask about routine engineering choices already dictated by repository conventions or accepted criteria.

---

## 3. Coverage Boundaries, UI Gate Handoff & Exit Rules

Use these dimensions as a **mental pruning checklist** (only ask about dimensions that are genuinely ambiguous or consequential for this task — never run it like a rigid bureaucratic questionnaire):

1. **Goal & User Scenario**: who triggers it, what concrete problem it solves, and the primary happy path.
2. **Behavior Branches & Edge States**: key empty, loading, error, conflict, permission, or concurrency behaviors that visibly affect users.
3. **Non-Goals & PR Scope Budget**: what is explicitly **out of scope** now; if the request spans 3+ orthogonal subsystems or exceeds single-PR scope (`> ~12` prod files / `> ~600–800` prod lines), propose stacked splits before locking scope.
4. **Compatibility, Data Safety & Migration**: impact on existing users, stored data, older clients/versions, external contracts, and rollback expectations.
5. **Acceptance Criteria**: concrete new, retained, and intentionally changed outcomes plus required test/runtime verification evidence. [Tests by risk class](test-scope.md#tests-by-risk-class) says which evidence UI polish and core domains need. For a UI removal or redesign, ask what must survive if the code does not answer it.
6. **UI Gate Handoff Boundary (No Text-Only Visual Bikeshedding)**:
   - Text interviews settle **product flow, information hierarchy, interaction rules, states, and constraints**.
   - **Do NOT endlessly debate visual layout, spacing, or styling in text.** If genuine visual/layout choices remain unresolved, record them explicitly as **"Open UI comparison items"** and hand them off cleanly to **Step 2a UI Design Gate** (`coordinator-templates.md` Section A — either `dual-model` mockups or `external-handoff` copyable prompt + `$t3-handoff` return per `/t3-model-settings` `uiDesign`) — unless bypassed by verified `$t3-handoff` `UI_SIGN_OFF=completed`.

### Convergence & Fast-Exit Rules
- **Natural Convergence**: stop immediately once no blocking product/design question remains and acceptance criteria are clear. Do not exhaust low-value hypothetical branches.
- **User Fast-Exit (Always Honored)**: at any round, if the user replies with a fast-exit shortcut (e.g., "go with recommendations", "use defaults and dispatch", or the equivalent in the user's language), stop interviewing immediately, adopt your stated recommendations for the remaining open items, and surface them transparently under **Remaining Assumptions** in the alignment summary.

---

## 4. Requirement Alignment Summary & Downstream Propagation

Before presenting the Step 2 confirmation card (or directly above it for compact tasks), output a concise **Requirement Alignment Summary** in the **user's language** for user sanity-check:

```markdown
### Requirement Alignment Summary (render in the user's language)
- **Goal & User Scenario**: <core user problem and target outcome>
- **Locked Decisions**:
  1. <Decision 1>
  2. <Decision 2>
- **Non-Goals**: <explicitly excluded boundaries>
- **Remaining Assumptions**: <defaults adopted for unexpanded items; write "None" if none>
- **Acceptance Criteria & Evidence**: <new / retained / intentionally changed outcomes + required test/runtime evidence>
- **UI Handoff**: <No UI change / Reuse verified handoff artifacts / Hand off to Step 2a `dual-model` mockups or `external-handoff` prompt per `uiDesign` config (list open visual/comparison points)>
```

### Zero-Schema-Break Downstream Handoff (English-Only Inter-Agent Propagation Surviving `freshContext: true`)
Translate/normalize the confirmed summary into crisp **English** before propagating it into existing dispatch contracts (without modifying `group-command.schema.json`), and persist it into the committed locked Plan in English so boundaries survive `freshContext: true` and HOST model changes across stages:
1. **`task.launch` Launch Brief (`BRIEF.goal`) & Legacy/Small-Direct Card (`B1 ## Task Goal`)**: embed the concise English **Goal & Scenario / Locked Decisions / Non-Goals / Remaining Assumptions** verbatim, plus this explicit English downstream lock line:
   > `Locked decisions are already aligned with the user: Stage 1 (/t3-tri-plan or written plan) MUST NOT re-ask these locked product decisions (escalate via decision.required in English ONLY if codebase/architecture facts conflict or a new blocking trade-off emerges), and MUST persist the Locked Decisions, Non-Goals, and Remaining Assumptions verbatim in English inside the committed locked plan (prd.md / design.md or planDocRef); Stage 3 (/t3-cr-loop) reads them from the locked plan and passes them via --scope-brief so review boundaries survive freshContext: true.`
2. **Stage 3 Durable Read-Back**: because `t3-workflow-state.json` and `t3-flow.py context` do not project `BRIEF.goal`, Stage 3 (`references/stage3.md` and `coordinator-templates.md` Section B3) ALWAYS reads locked decisions and Non-Goals from the committed locked Plan (`prd.md` / `design.md` or `planDocRef`) and passes them via `--scope-brief` when initializing/preparing `/t3-cr-loop`.
3. **Acceptance Evidence (`meta.completionEvidence`)**: translate the agreed **Acceptance Criteria & Evidence** into concrete, verifiable English checklist items (covering new, retained, and intentionally changed behavior). For UI polish name the real-app evidence. For a UI removal or redesign add an item for the obsolete UI tests.
4. **UI Gate Output**: if Step 2a runs after the interview (or `$t3-handoff` supplies verified artifacts), forward the approved mockup paths and English constraints via `uiMockupRef` / `uiConstraints` alongside the locked summary. A local `uiMockupRef` is one absolute file, or the folder that holds all approved files. Never pass a list or a `#fragment`.
