# Standing Auto-Approve Rules and Audit Panel: Machine Contract v1

A standing rule lets the user approve one decision category in advance, for one project or for all projects.
It applies only while no autonomous session is active. A rule stores no answer. Each decision is described by a
*dossier*, and the engine runs exactly the typed action of the dossier's recommended option.

- A match is not permission. Act only after a command in section 4 authorizes.
- A `choice` receipt and a standing `task.resolve` never satisfy a merge, CR, stage or plan gate.
- Agents never create, widen or operate rules. Only the user does, in the panel.
- An agent that holds a session enabled with `--scope` uses that session and never calls a standing command.

`<base>` is `${T3_AUTONOMOUS_STATE_DIR:-$HOME/.config/t3-workflow/autonomous}`. `<projectKey>` is the `PROJECT_KEY`
printed by `t3-autonomous-state.sh path`.

### At a decision gate

1. While a session is active (`ACTIVE=1`), follow `/t3-autonomous-mode`. Standing rules do not apply.
2. Otherwise write a dossier with every real option and pick the option you would recommend to the user.
3. Submit it once through the engine that owns the gate:
   - the four CR commands: `t3-cr-state.sh <command> --standing-decision FILE FP`
   - a grouped decision, plan approval or stage advance: `t3-flow.py group submit --decision FILE`
   - an ungrouped plan approval or stage advance: `advance-subject`, then `record-standing-decision`, then `advance-check`
   - any other local choice, including a CR outcome that runs no command: `record-standing-decision`
4. On success, do exactly the recommended action and pass on the note. On any refusal, ask the user as before. Do not
   reword the dossier or change its category to obtain a match.

---

## 1. Categories

| Category | Chinese label | Kinds a rule can authorize |
| --- | --- | --- |
| `cr-4r-known-risk` | 接受已知风险 | `cr.command` `accept-risk`; `choice` |
| `cr-4d-scope-adjudication` | 审查范围裁定 | `cr.command` `adjudicate-scope`; `choice` |
| `rule-file-edit-4h` | 规则文件改动 | `cr.command` `ack-rules`; `choice` |
| `p1-dispute-or-downgrade` | P1 争议或降级 | `cr.command` `downgrade-p1`; `choice` |
| `stage-advance-1-to-2` | 进入实现阶段 | `group.command` `stage.advance` (stage 2); `workflow.advance` `stage-1-to-2` |
| `stage-advance-2-to-3` | 进入审查交付阶段 | `group.command` `stage.advance` (stage 3); `workflow.advance` `stage-2-to-3` |
| `planning-only-approval` | 批准方案 | `group.command` `plan.approve`; `workflow.advance` `plan-approval` |
| `ui-design-signoff` | 界面设计确认 | `group.command` `task.resolve`; `choice` |
| `ux-interaction-5a` | 交互体验取舍 | same |
| `business-flow-change` | 业务流程变化 | same |
| `plan-replan-required` | 重新规划 | same |
| `step-back-cross-contract` | 跨模块约定调整 | same |
| `cr-circuit-breaker-4c` | 审查循环上限 | same |
| `product-fork` | 产品方案选择 | same |
| `p0-defect` | 严重缺陷处理 | same |
| `pr-merge-blocked-or-unlisted-target` | 合并受阻处理 | same |
| `low-risk-tech-confirm` | 低风险技术确认 | same, only when the evaluator computes `low` |
| `general-decision` | 一般决策 | none |
| `uncertain-risk` | 风险不明 | none |
| `destructive-git-or-push` | 破坏性 Git 操作 | none |
| `production-release` | 正式发布 | none |
| `pr-auto-merge` | 自动合并 PR | none |
| `external-blocker-requires-human` | 需要本人处理 | none |

Matching uses the exact string. Any other string, including a non-canonical spelling, has no rule and shows its raw key.

## 2. Dossier

Schema: [standing-dossier.schema.json](standing-dossier.schema.json). UTF-8 JSON, at most 262144 bytes. Unknown or
duplicate keys are refused at every level.

```json
{
  "schemaVersion": 1,
  "category": "product-fork",
  "threadId": "thread-1",
  "threadLink": "",
  "summary": "Choose the export format.",
  "availableOptions": [
    {"label": "CSV", "action": {"kind": "choice", "outcome": "Export CSV files."}},
    {"label": "JSON", "action": {"kind": "choice", "outcome": "Export JSON files."}}
  ],
  "recommendedChoice": "CSV",
  "rationale": "Existing consumers read CSV.",
  "evidence": {"consumer": "import.py:12"},
  "effects": [],
  "facts": {"affectsBusinessFlow": false}
}
```

- `effects` is required. Its vocabulary is `human-credential`, `separate-task`, `pr-merge`, `destructive` and
  `production-release`. Any listed value makes the dossier ineligible.
- `facts` is optional and flat. It accepts only `riskConfidence`, `affectsBusinessFlow`, `affectsUxInteraction`,
  `touchesRulesOrAuth`, `crossesPublicContract`, `isP0`, `isP1`, `isRuleEdit4h`, `isP1Downgrade`,
  `isCircuitBreaker4c`, `p0Count`, `p1Count`, `riskAcceptable`, `rulesPending`, `riskFp`, `stopReason`,
  `stageReady`, `implementationAuthorized`, `calibrationStatus` and `riskLevel`. A flag that restates an effect
  (`isDestructive`, `isProductionRelease`) is refused, and so are a nested `preconditions` object and PR fields.
- Every option carries a valid action. Only the recommended option's kind is checked against section 1.

### Actions

Each action is a closed object.

| Kind | Fields besides `kind` |
| --- | --- |
| `choice` | `outcome` |
| `group.command` | `command` (a complete group command with `authSource: "standing-rule"`), `payload` (object or `null`) |
| `cr.command` `accept-risk` | `command`, `fingerprint`, `classes` (`"all"` or a list), `reason`, optional `scopeBoundary` |
| `cr.command` `downgrade-p1` | `command`, `fingerprint`, `classes` (`"all"` or a list), `reason` |
| `cr.command` `adjudicate-scope` | `command`, `fingerprint`, `classes` (a list), `decision`, `reason`, `evidence`, `scopeBoundary` (required for `out-of-scope`) |
| `cr.command` `ack-rules` | `command`, `fingerprint`, optional `note` |
| `workflow.advance` | `transition` (`plan-approval`, `stage-1-to-2` or `stage-2-to-3`), `worktree`, `targetRef`, `headSha`, `subjectDigest` |

```json
{"kind": "cr.command", "command": "accept-risk", "fingerprint": "0123456789abcdef", "classes": ["C1"], "reason": "Rare retry only."}
```

```json
{"kind": "workflow.advance", "transition": "stage-1-to-2", "worktree": "/repo-wt", "targetRef": "refs/heads/main", "headSha": "0123456789012345678901234567890123456789", "subjectDigest": "0123456789abcdef0123456789abcdef0123456789abcdef0123456789abcdef"}
```

## 3. Files

Directories are `0700` and files `0600`. An owned project or `reports/` directory with a wider mode is tightened. A symlink, a
foreign owner or a location inside a checkout of the project is refused before anything is created.

| Path under `<base>` | Schema |
| --- | --- |
| `standing/rules.json`, `standing/rules.lock` | [standing-rules.schema.json](standing-rules.schema.json) |
| `<projectKey>/standing-audit/SA-<32 hex>.json` | [standing-audit.schema.json](standing-audit.schema.json) |
| `<projectKey>/confirmations/<sessionId>.json`, `.lock` | [autonomous-confirmation.schema.json](autonomous-confirmation.schema.json) |
| `<projectKey>/reports/<sessionId>.html` | none |

```json
{"schemaVersion": 1,
 "global": {"product-fork": {"ruleId": "SR-0123456789abcdef", "revision": 1,
   "createdAt": "2026-01-02T03:04:05Z", "updatedAt": "2026-01-02T03:04:05Z",
   "origin": {"via": "panel", "sessionId": "auto-example-0001"}}},
 "projects": {}}
```

- A project rule wins over a global rule for the same category.
- A move between scopes keeps the rule ID and raises its revision by one. A rule created after a revocation has a new ID.
- An entry for a category without permitted kinds never matches. Written by hand, it makes the whole file invalid, so
  no rule applies and the panel shows the error until the entry is removed.
- `digest` below means the SHA-256 of the exact bytes of `rules.json`, or `absent` when the file does not exist.
- `auditId` is `"SA-"` plus the first 32 hex digits of the SHA-256 of the canonical JSON
  `{"identity": …, "path": …}` (sorted keys, no spaces, UTF-8). `path` is `group`, `cr` or `ungrouped`. A repeated operation reuses its receipt.
  A receipt whose category, action, option labels, rule ID or rule revision differs from the request is refused.

## 4. Commands

Exit codes: `0` success, `1` refused, so ask the user, `2` wrong usage. Refusal reasons are for people and may change.

### `t3-autonomous-state.sh`

| Command | Behavior |
| --- | --- |
| `evaluate-risk …` | Unchanged. When it reports `ACTIVE=0`, a rule matches and `--session` was not given, it appends `STANDING_MATCH=1`, `STANDING_RULE_SCOPE=project\|global` and `STANDING_NEXT=<command>`. For the four CR categories that is the CR command, and `STANDING_NEXT_CHOICE=<command>` names the route for a recommended `choice`. `ALLOWED=0` and exit 1 stay. |
| `record-standing-decision (--file F \| --json J) --dedupe-key KEY [--group G --target-ref R]` | Authorizes an ungrouped `choice` or `workflow.advance`. In a grouped context it accepts only `choice` for the four CR categories. `--session` and `--scope` are wrong usage. |
| `panel [--session ID \| --rules-only] [--group ID] [--target-ref REF] [--coordinator ID] [--scope KEY] --t3-preview` | Starts the panel and prints one line `{"target": {"kind": "environment-port", "port": PORT, "protocol": "http", "path": "/#TOKEN"}, "open": true, "reuseExistingTab": false}`. |
| `disable …` | Also writes the offline page and appends `HTML_REPORT_FILE=<path>`, or `HTML_REPORT_STATUS=failed`. Its exit code is unchanged. |

`record-standing-decision` prints, on success:

```text
ACTIVE=0
ALLOWED=1
DECISION=standing-allow
RISK_LEVEL=low|medium|high
STANDING_AUDIT_ID=SA-…
STANDING_RULE_SCOPE=project|global
DEDUPLICATED=0|1
STANDING_NOTE=已按项目长期授权采用推荐方案（产品方案选择，记录 SA-…）
```

A refusal prints `ALLOWED=0`, `DECISION=manual-required` and `REASON=…`, and exits 1. A global rule writes `全局`
instead of `项目` in the note. Include the note in the reply. The identity is the project key, the dossier's
`threadId` and `KEY`, so a new decision needs a new key.

### `t3-standing.py`

Prints one JSON object. Every command accepts `--repo DIR` (default: current directory).

| Command | Success output |
| --- | --- |
| `match --category C` | `{"matched": true, "category", "ruleId", "ruleScope", "ruleRevision"}`; without a rule `{"matched": false, "reason"}` and exit 1. Never writes. |
| `authorize` | Private to the engines. Agents never call it. |
| `advance-subject --transition T --worktree DIR` | The complete `workflow.advance` action for the live state |
| `advance-check --audit-id SA-…` | `{"ok": true, "auditId", "transition", "worktree"}`; `{"ok": false, "reason"}` and exit 1 when anything changed |
| `rules list` | `{"projectKey", "digest", "rules": [{"category", "label", "scope", "ruleId", "revision", "createdAt", "updatedAt", "hidden"}]}`. `hidden` marks a global rule replaced by a project rule. |
| `rules revoke --scope project\|global --category C --digest D` | `{"ok": true, "digest", "effective"}`. `effective` is `"global"` when a global rule now applies, otherwise `null`. A stale digest exits 1 and changes nothing. |
| `audit list [--limit N] [--offset N]` | `{"total", "receipts": [projection]}`, newest first |
| `audit show --audit-id SA-…` | One projection |

A projection contains `auditId`, `at`, `category`, `categoryLabel`, `path`, `kind`, `action`, `actionSource`
(`agent-declared` or `engine-checked`), `summary`, `availableOptions`, `recommendedChoice`, `rationale`, `evidence`,
`riskLevel`, `ruleId`, `ruleScope`, `ruleRevision`, `status` and `statusLabel`. `status` is `authorized` (`已授权`) or
`unconfirmed` (`已记录，授权未确认`). A grouped receipt is `authorized` only when its command has a committed
`standingPermit` with the same audit ID.

Run `advance-check` immediately before a handoff, and again in the receiving worker before its first change, including
plan activation, commits and state patches: the check needs the state that was approved. The worker also requires its own
worktree and the expected transition in the reply. An authorization that was interrupted before it finished has no
`SA-….confirmed` mark beside its receipt, so the check refuses it. Run `record-standing-decision` again; it re-checks the
rule and the session owner.

### `t3-flow.py`

- `result … --incident FILE`: with `decision.required`, the file may contain `decisionCategory` (a category of
  section 1), `decisionEffects` (a list from the effects vocabulary) and `optionActions` (one `approve-plan` or
  `other` per option). All three appear together or not at all. They are stored only in the worker's receipt, under
  the top-level key `standingFacts: {"decisionCategory", "decisionEffects", "optionActions"}`. Publishing the same
  event again with other facts, or without them, is a payload conflict.
- `group submit --decision FILE [--lead L] [--deliver|--no-send]`: the only standing form. It excludes `--file` and
  `--payload`. A standing command carries `authSource: "standing-rule"`, no `autonomousSessionId` and no
  `decisionAuditId`. `task.resolve` and `plan.approve` require `decisionId`. The stored entry has
  `authSource: "autonomous-policy"` and `authBasis: "standing-rule"`. `--file` with `authSource: "standing-rule"` is refused.
- `group permit …`: takes no `--session` for a standing command. Success returns `permitted: true`, `idempotent`,
  `status: "permit_committed"`, `commandId`, `permitEpoch`, `auditId`, `ruleScope` and `category`. The entry gains
  `standingPermit: {"committedAt", "epoch", "auditId", "ruleId", "ruleScope", "ruleRevision"}`, and
  `permitCommittedAt` stays `null`. An active session, a missing rule or a failed check returns `permitted: false` with
  `status: "rejected"`. An unsafe state location or a busy lock is an error that leaves the command claimed.

The Dispatcher puts the audit ID, scope and category in the summary of its next milestone. The coordinator prints the note.

### `t3-cr-state.sh`

```text
<accept-risk|downgrade-p1|adjudicate-scope|ack-rules> --standing-decision FILE FP [--base B] [--ignore-project-config|--use-project-config]
```

Every other argument is refused, and the flag comes before the fingerprint. The usual output is followed by
`STANDING_AUDIT_ID=…` and `STANDING_NOTE=…`. The ledger names the actor `standing rule SR-… audit SA-…`. For
`ack-rules` the line reads `rule-file edits approved by standing rule SR-… audit SA-… (fingerprint FP)`.

A repeated ruling of the latest finished round prints `IDEMPOTENT_REPLAY=1`,
`STANDING_DECISION=<accept-risk|downgrade-p1|ack-rules|out-of-scope|downgrade-to-risk|must-fix>`,
`STANDING_AUDIT_ID=…`, `STANDING_NOTE=…` and `NEXT_ACTION=diagnose`.

## 5. Locks

`project_enable → autonomous_session → repo_groups → group → task → standing_rules → leaf receipts`

| Lock | `flock` target | Holder |
| --- | --- | --- |
| `project_enable` | the canonical Git common directory itself, or the canonical working directory outside Git | `enable`, ungrouped and CR authorization |
| `autonomous_session` | the session slot `.lock` file | `enable`, `disable`, `group permit` |
| `task` | the flow record's existing lock file | exclusive during a standing `task.resolve` or `plan.approve`, at submit and permit, until the group record commits |
| `standing_rules` | `standing/rules.lock` | every rule write and every new authorization |

New lock waits end after five seconds and refuse. A test can pause any operation at a known point by holding a later
lock of this order from another process.

## 6. Panel

`scripts/t3-autonomous-panel.py serve [--repo DIR] [--session ID | --rules-only] [--group ID] [--target-ref REF]
[--coordinator ID] [--scope KEY] [--idle SECONDS]` runs in the foreground and prints `http://127.0.0.1:PORT/#TOKEN`.
`open` takes the same options, starts `serve` in the background and is what `t3-autonomous-state.sh panel` calls.
`open-external` reads the launch JSON on stdin, with a `target` or the older `url`, and opens that panel in the system
browser. `--url URL` is an alternative to stdin.
`snapshot --session ID [--repo DIR] [--group ID] [--target-ref REF] [--coordinator ID] [--scope KEY] [--output FILE]`
writes the offline page and prints `HTML_REPORT_FILE=<path>`.

Every request needs exactly one `Host`, either `127.0.0.1:PORT` or `localhost:PORT`. API requests need `X-Panel-Token`. Writes also need exactly one
`Origin` equal to `http://` plus the `Host` of the same request, and `Content-Type: application/json`. A failed check returns 403 and changes nothing.

`GET /api/state` returns:

```text
{"schemaVersion": 1, "mode": "session"|"rules-only", "projectKey",
 "session": null | {"sessionId", "status": "active"|"disabled", "enabledAt", "disabledAt", "scoped",
                    "scopeLabel", "targetBranch", "groupId", "targetRef", "patrolState"},
 "progress": {"confirmed", "total"},
 "categories": [{"category", "label", "eligible", "ineligibleReason", "confirmed", "rule": null|{"ruleId", "scope", "revision"},
                 "decisions": [{"id", "digest", "decidedAt", "threadId", "threadLink", "branch", "stage", "riskLevel",
                                "summary", "availableOptions", "recommendedChoice", "rationale", "evidence",
                                "correctionPrompt"}]}],
 "pendingDecisions": [...], "patrols": [...], "schedule": {...},
 "rules": {"digest", "error": null|text, "items": [the rows of `rules list`]},
 "audits": {"total", "offset", "limit", "items": [projection], "error": null|text}}
```

`POST /api/action` accepts:

| Body | Success |
| --- | --- |
| `{"action": "confirm", "category", "decisions": [{"id", "digest"}]}` | `{"state"}` |
| `{"action": "rule.create", "category", "scope": "project"\|"global", "digest"}` (`scope` defaults to `project`) | `{"state"}` |
| `{"action": "rule.move", "category", "from", "to", "digest"}` | `{"state"}` |
| `{"action": "rule.revoke", "category", "scope", "digest"}` | `{"state", "effective": "global"\|null}` |
| `{"action": "audits.page", "offset", "limit"}` | `{"audits"}` |

- 409 with `{"error", "state"}`: a stale rules digest, a rule that already exists in the destination scope, or a
  Confirm that does not list exactly the category's current decisions and digests.
- 400: an unknown action or field, an ineligible category, or `rule.create` for a category that is not in the displayed
  session, in a scoped session or without a session.
- `patrolState` is `active` or `idle_paused`, also for a closed session. A record without it gives `active`.
- `idleHeartbeats` is there only when the session has at least one: `[{"operationId", "at", "scheduledTaskId", "counts"}]`
  as recorded, one for each time that a check found the group idle. It does not say that the host paused the schedule.
- `audits.error` counts damaged receipts, which are left out of `items`.
- `correctionPrompt` contains the session, decision ID, category, choice, rationale and evidence as JSON strings inside
  a block labelled as untrusted.

The offline page has no script, `style` attribute, button, link target or external reference. Its policy is
`default-src 'none'; style-src 'sha256-…'; base-uri 'none'; form-action 'none'`.

## 7. Compatibility

- Installations must not mix versions. An older `enable` does not take `project_enable`.
- Older group code can claim and reject a standing command, but never permits or runs it. Before going back to an older
  release, complete or reject every open standing command. `group board` lists them.
- An older release counts a standing `ack-rules` acknowledgement as pending again in `PENDING_HUMAN_ROUNDS`. Only that
  count is wrong. No gate reopens.
- To stop all standing approvals at once, revoke the rules or move `standing/rules.json` aside.
