# Pausing a task

Use `result --request ... --thread ... --incident FILE`. The file contains only the following fields.
For decision.required include summary, options (2–8 strings) and recommendation. For blocked include
summary with recovery conditions. For failed include summary and boolean retryable. Include user-visible
impact and trade-offs first, then the technical location and evidence in the summary. Do not include secrets.
If startup failed before state initialization, use the current command's v, task, request, stage plus actual
HEAD and evidenceRef "incident" and the fields above, validate with `validate event FILE`. Report through
the selected result channel once. In-turn questions use existing interactive tools. Do not treat a submitted
terminal incident as approval or start work unprompted.
