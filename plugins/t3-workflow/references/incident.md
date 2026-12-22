# Pausing a task

Use `result --request ... --thread ... --incident FILE`. The file contains only the following fields.
For decision.required include summary, options (2–8 strings), recommendation, and optional decisionKind
("plan-approval" when pausing Stage 1 for plan approval, or "product-decision" for product/clarification pauses). For blocked include
summary with recovery conditions. For failed include summary and boolean retryable. Write all incident
fields (`summary`, `options`, `recommendation`) in English (the coordinator translates for the user).
Include user-visible impact and trade-offs first, then the technical location and evidence in the summary. Do not include secrets.
If startup failed before state initialization, use the current command's v, task, request, stage plus actual
HEAD and evidenceRef "incident" and the fields above, validate with `validate event FILE`. Report through
the selected result channel once. In orchestrated mode (`t3-branch-coordinator` / `t3-branch-dispatcher`),
NEVER prompt the user directly via interactive tools — route every approval or clarification through
`decision.required` (in English) and resume only after coordinator resolution (`decision.resolved`);
direct interactive tools apply only to standalone human sessions. Do not treat a submitted terminal
incident as approval or start work unprompted.
