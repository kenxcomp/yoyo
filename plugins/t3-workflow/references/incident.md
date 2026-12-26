# Pausing a task

Use `result --request ... --thread ... --incident FILE`. The file contains only the following fields.
For decision.required include summary, options (2–8 strings), recommendation, and optional decisionKind
("plan-approval" when pausing Stage 1 for plan approval, or "product-decision" for product/clarification pauses). For blocked include
summary with recovery conditions. For failed include summary and boolean retryable. Write all incident
fields (`summary`, `options`, `recommendation`) in English (the coordinator translates for the user).
Include user-visible impact and trade-offs first, then the technical location and evidence in the summary. Do not include secrets.
With decision.required also include `decisionCategory`, `decisionEffects` and `optionActions` when the category is listed in
[standing-rules.md](standing-rules.md), section 1. `decisionEffects` is `[]`, or every effect any option has. `optionActions` has one
entry per option in order: `approve-plan` for the option that approves the plan, otherwise `other`. Describe the
decision as it is. Never pick a category because it might have a rule. Without these fields only the user can resolve the pause.
When an exclusive local resource that somebody else holds blocks the task, use `decision.required` and make the first option exactly
`resume-after-verified-release <kind> <canonical id>`, for example `resume-after-verified-release tcp-port 3000`. When a read-only fact
from another active coordinator is missing, make it exactly `resume-after-peer-fact` and put the question in the summary. The other options are real
alternatives, such as another port or stopping. Set no `decisionCategory`. Continue only after the resolution, and check the resource again
before you use it. Never contact another coordinator yourself. Formats are in [peer-inquiry.md](peer-inquiry.md), sections 2 and 4.
If startup failed before state initialization, use the current command's v, task, request, stage plus actual
HEAD and evidenceRef "incident" and the fields above, validate with `validate event FILE`. Report through
the selected result channel once. In orchestrated mode (`t3-branch-coordinator` / `t3-branch-dispatcher`),
NEVER prompt the user directly via interactive tools — route every approval or clarification through
`decision.required` (in English) and resume only after coordinator resolution (`decision.resolved`);
direct interactive tools apply only to standalone human sessions. Do not treat a submitted terminal
incident as approval or start work unprompted.
