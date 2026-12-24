# Design: Autonomous Interactive Audit and Standing Auto-Approve Rules

Paths are relative to `plugins/t3-workflow/` unless they start with `plugins/` or `docs/`.

## 1. Summary

**Authorize at the point of no return, for one typed action.** An agent supplies a *decision dossier* that explains its recommendation. Each option in the dossier contains its complete typed *action*. The engine executes the recommended option's action and accepts no second copy of it on the command line. It first checks that action against its own validated state. One Python authority matches the live rule and publishes an immutable audit receipt at the engine's commit boundary. Agents never hold a reusable approval token.

Rules, Confirm receipts and audit receipts live in new files beside the session data. Historical sessions and Markdown reports are never rewritten.

### Applied product decisions

- **PF-1, narrow.** `general-decision`, `uncertain-risk` and custom categories can never have a rule. `low-risk-tech-confirm` matches only when the existing evaluator computes `low`.
- **PF-2, exclude both.** `destructive-git-or-push` and `production-release` can never have a rule. Outside an active autonomous session they always ask.
- **BR, exclude PR merges.** `pr-auto-merge` can never have a rule. Outside an active autonomous session every merge asks the user, until the host can enforce the target branch at the moment of merging. Its merge call can require an exact head but not a base, so a retargeted PR could reach a branch the user never listed. This replaces PRD R3.5, and A9 is met because no merge can run under a rule. Merges under an active session or user confirmation are unchanged.

## Invariants

- **I-1** Only `standing/authority.py` matches rules. The shell, group and CR engines call it.
- **I-2** A rule stores no answer. The dossier is the only source of the executed action: a standing call accepts no other argument that changes the effect, so what runs is what the recommended option states. A decision raised by a worker must match the dossier too, using facts read only from that worker's own receipt. Any conflict is refused before a receipt, permit or state change.
- **I-3** Eligibility is an exact allow-list in code. Anything not listed is ineligible.
- **I-4** Nothing is authorized until its audit receipt is durable, whether it was just created or found by a retry. A receipt alone authorizes nothing.
- **I-5** Every new authorization re-checks the live rule. Only an already committed permit or CR replay skips this check.
- **I-6** When `ACTIVE=1`, only the session authorizes. Standing authorization requires a positively resolved inactive owner, never merely a missing state file.
- **I-7** A missing, corrupt, unsupported, unsafe or ambiguous input results in the existing manual behavior.
- **I-8** A standing rule never authorizes a PR merge, a physical blocker, or a separate task. No action kind exists for these, for destructive Git or for releases.
- **I-9** `evaluate-risk` with `ACTIVE=0` always returns `ALLOWED=0` and exit 1. With no rules file, its output and file creation are unchanged.
- **I-10** Session JSON stays `schemaVersion: 1`, and `report --stdout` bytes are unchanged.
- **I-11** No CLI command creates or widens a rule.
- **I-12** CR ledger actor text contains no parentheses, because existing readers stop at the first `)`.
- **I-13** Unmodified older group code can claim and reject a standing command but never permit or execute it, with or without a standing permit.
- **I-14** HTML or panel failure never undoes or blocks `disable`.
- **I-15** One operation has at most one audit receipt, even if the applicable rule changes between retries.
- **I-16** Standing CR replay is no weaker than the existing manual replay.
- **I-17** New standing and audit files are never written inside a checkout of the project.

(I-6 and I-16 in `docs/agent-architecture.md` and the group code are separate identifiers. Tests and comments for this feature use the prefix `SR-I-n`.)

## 2. Components

| Component | Owns |
| --- | --- |
| `standing/registry.py` | Eligibility, Chinese labels, permitted action kinds per category |
| `standing/dossier.py` | Strict dossier parsing, action extraction and canonical digests |
| `standing/store.py` | Rules file, revisions, rules lock, audit receipts |
| `standing/context.py` | Owner resolution: repository, group membership and session activity |
| `standing/authority.py` | `match()` (read-only) and `authorize()` |
| `autonomous_audit/` | Session view model, Confirm receipts, offline renderer, panel app, web files |
| `webpanel/loopback.py` | HTTP security shell moved from the retry panel |
| `scripts/t3-standing.py` | `match`, `authorize`, `advance-subject`, `advance-check`, `rules list`, `rules revoke`, `audit list`, `audit show` |
| `scripts/t3-autonomous-panel.py` | Panel launch, serve, `open-external` and snapshot rendering |
| `scripts/t3-standing-lib.sh` | Thin shell integration |
| `plugins/t3-cr-loop/scripts/cr-standing.sh` | CR adapter and replay staging |

If `t3-standing-lib.sh` or Python is unavailable at runtime, the shell engine keeps its manual behavior.

## 3. Storage

`<base>` is `${T3_AUTONOMOUS_STATE_DIR:-$HOME/.config/t3-workflow/autonomous}`.

| Path under `<base>` | Content | Writer |
| --- | --- | --- |
| `standing/rules.json`, `standing/rules.lock` | All global and project rules | Panel; CLI for revocation only |
| `<projectKey>/standing-audit/SA-*.json` | One immutable receipt per operation | `authorize()` |
| `<projectKey>/confirmations/<sid>.json`, `.lock` | Confirm receipts | Panel |
| `<projectKey>/reports/<sid>.html` | Offline archive | Snapshot renderer |

These paths avoid `sessions/` and `groups/`, where every `*.json` is scanned. Directories are `0700` and files `0600`. Opens use `O_NOFOLLOW` and check owner and mode.

```json
{"schemaVersion":1,
 "global":{"cr-4r-known-risk":{"ruleId":"SR-…","revision":1,"createdAt":"…","updatedAt":"…",
   "origin":{"via":"panel","sessionId":"auto-…"}}},
 "projects":{"repo-ab12…":{"product-fork":{"ruleId":"SR-…","revision":2,"createdAt":"…","updatedAt":"…","origin":{"via":"panel","sessionId":"auto-…"}}}}}
```

- **One file for both scopes.** Moving a rule between scopes is one atomic replace.
- **Rule IDs are random.** Recreating a revoked rule produces a new ID.
- **Precedence.** A project rule wins outright over a global rule for the same category.
- **Revocation** removes the rule. If a global rule then becomes effective, the panel says so before and after the action.
- **Scope conflict.** If the destination scope already has that category, the switch is refused and the existing rule is shown. The user must change or revoke it first.
- **Optimistic writes.** Each request carries a digest of the whole file. A stale digest returns 409 and changes nothing.
- **Corrupt or unsupported files** are never reset automatically.

**Location.** `<base>` can be overridden, and a directory below it could be a symlink. One helper therefore opens every new destination, lock files included. It resolves `<base>`, then opens or creates each component below it relative to the open parent directory, without following symlinks. It refuses a symlink at any level, and any resolved path inside a checkout listed by `git worktree list`, before creating anything. All new writers use it: rules, receipts, confirmations, HTML and their locks. So does a standing group permit, which can be the first to create `groups/` and the session slot lock (5.5). A refusal never has a fallback for standing code. `enable` does not depend on this location at all (5.3). Existing session JSON and Markdown behavior is unchanged. The panel shows a clear error, and a refused HTML file still leaves `disable` successful.

**Durability.** Receipts are written, synced and linked create-only. Creation and reuse then share one barrier before returning success: sync every directory from the receipt directory up to the filesystem root. There is no earlier stopping point, because neither a retry nor current permissions can prove what an interrupted process left unsynced. Any failed open or sync refuses. Rule writes, including revocations, use the same barrier. Extend the pattern of `publish_immutable_json` rather than changing that shared helper.

## 4. Actions and eligibility

### 4.1 Action kinds

A receipt authorizes exactly one action kind. This is what enforces the safety floor, so it does not depend on the agent choosing the right category.

| Kind | Effect it authorizes | What the engine checks it against |
| --- | --- | --- |
| `group.command` | One frozen group command: `stage.advance`, `plan.approve` or `task.resolve` | Group state and, where one exists, the stored decision |
| `cr.command` | One CR command with all its arguments | The CR engine's validated pending state |
| `workflow.advance` | One ungrouped plan approval or stage advance of one task, at one exact plan or commit | The live workflow state of the named worktree (5.4) |
| `choice` | Choosing one option of a local decision. **No external or gated effect** | Nothing; declared by the agent |

- A `choice` receipt never satisfies another gate, and neither does a standing `task.resolve`. If the chosen option involves a merge, a CR state change, a stage advance or a plan approval, that step needs its own authorization of its own kind.
- There is no kind for merging a PR, creating separate tasks, destructive Git, production release or supplying credentials. Those always go to the user, whatever category or wording the dossier uses. The skills state this next to the command.
- `choice` relies on the agent's own description of its options, as autonomous mode does today under the trust boundary in ADR 001. Its receipts are marked `actionSource: "agent-declared"`. The other three are `engine-checked`.

### 4.2 Registry

| Category | Treatment | Permitted kinds |
| --- | --- | --- |
| `cr-4r-known-risk` | Eligible | `cr.command` (`accept-risk`), `choice` |
| `cr-4d-scope-adjudication` | Eligible | `cr.command` (`adjudicate-scope`), `choice` |
| `rule-file-edit-4h` | Eligible | `cr.command` (`ack-rules`), `choice` |
| `p1-dispute-or-downgrade` | Eligible | `cr.command` (`downgrade-p1`), `choice` |
| `stage-advance-1-to-2`, `stage-advance-2-to-3` | Eligible | `group.command` (`stage.advance`, matching stage), `workflow.advance` |
| `planning-only-approval` | Eligible | `group.command` (`plan.approve`), `workflow.advance` |
| `ui-design-signoff`, `ux-interaction-5a`, `business-flow-change`, `plan-replan-required`, `step-back-cross-contract`, `cr-circuit-breaker-4c`, `product-fork`, `p0-defect`, `pr-merge-blocked-or-unlisted-target` | Eligible | `group.command` (`task.resolve`), `choice` |
| `low-risk-tech-confirm` | Eligible only when the evaluator computes `low` | `group.command` (`task.resolve`), `choice` |
| `general-decision`, `uncertain-risk`, custom strings | Never (PF-1) | None |
| `destructive-git-or-push`, `production-release` | Never (PF-2) | None |
| `pr-auto-merge` | Never (BR) | None |
| `external-blocker-requires-human`, separate-task creation | Never (safety floor) | None |

- For the four CR categories, `choice` covers recommended outcomes that do not run the command: fix all, keep the P1, restore the rule files, or stop. Accepting, downgrading, excluding or approving always requires the CR command.
- `pr-merge-blocked-or-unlisted-target` covers waiting, fixing or leaving the PR open. It can never authorize a merge.
- `cr-circuit-breaker-4c` keeps its existing executable exits and cycle limits. An exit that accepts risk or downgrades a P1 runs that CR command under its own category.
- Matching uses the exact canonical string. A non-canonical spelling is refused, not repaired. A missing category is manual and does not inherit `general-decision`.
- `pr.merge`, `task.launch`, `task.steer`, `task.settle`, `dispatcher.refresh` and `reconcile.confirm` cannot use a standing rule.
- Ineligible categories still render in the panel with Confirm and the correction prompt. They show a short explanation instead of a rule control.

## 5. Authorization

### 5.1 Dossier and receipt

The dossier contains `category`, `threadId`, `threadLink`, `summary`, `availableOptions`, `recommendedChoice`, `rationale`, `evidence`, `effects` and optional `facts`.

- **Options.** Each entry is `{label, action}`. Labels are unique, and `recommendedChoice` equals one of them.
- **Actions are complete.** An action is a closed object holding every argument that changes the effect, including free text that later steps rely on. The engine extracts the recommended option's action and runs exactly that. If the option's kind is not the one the engine performs, for example a recommendation to fix passed to `accept-risk`, it refuses.
- **No second source.** A standing call that also passes one of these arguments directly is refused. There is therefore nothing to compare field by field, and a new command argument cannot be forgotten in a comparison.
- **Effects.** `effects` is required and must be the empty list. Its closed vocabulary is `human-credential`, `separate-task`, `pr-merge`, `destructive` and `production-release`. Any listed effect makes the dossier ineligible.
- **Facts.** `facts` is a closed schema of the evaluator's risk fields. It rejects every flag that restates an effect, at any level, so the two cannot contradict each other. The parser builds the evaluator payload and sets those flags to `false` itself.
- Unknown keys are rejected everywhere, including any rule or audit ID.

**Operation identity** depends only on what is being done, never on the rule:

| Path | Identity |
| --- | --- |
| Grouped | group ID, target ref, command ID, frozen command digest |
| CR | project key, branch, review nonce, round, HEAD, base and the digest of the complete normalized action |
| Ungrouped `choice`, `workflow.advance` | project key, `threadId`, `dedupeKey` |

`auditId = "SA-" + sha256(path, identity)[:32]`

The receipt records the audit ID, time, category, kind, action, action source, all options, choice, rationale, evidence and evaluator risk level where one was computed. It also records the rule ID, scope and revision as provenance.

Under the exclusive rules lock, `authorize()`:

1. matches the live rule;
2. looks for an existing receipt with the same audit ID;
3. if one exists, requires the same category, action and option labels, and the same rule ID and revision. It then returns `DEDUPLICATED=1` and keeps the original rationale. Any difference refuses, so a replaced, moved or edited rule never produces a second receipt for the same operation;
4. otherwise publishes the receipt;
5. passes the durability barrier and returns success.

After a refusal in step 3 the decision goes to the user. An ungrouped caller with a genuinely new decision uses a new `dedupeKey`, and a group submits a new command.

A stable one-line note is returned on every success:

`已按项目长期授权采用推荐方案（<分类名>，记录 SA-…）`

Global rules use `全局` instead of `项目`.

### 5.2 Owner resolution

`standing/context.py` decides whether any session could own the decision. It does not use the selector-free discovery in `t3-autonomous-state.sh`, because that picks one slot and treats unknown selectors as inactive.

- **Repository.** The project key comes from the Git common directory. Outside Git it uses the existing `cwd` key. Standing commands accept neither `--session` nor `--scope`; scoped contexts stay manual.
- **Grouped context.** This applies if `--group` is given or the worktree state names a group. The group must resolve to exactly one active record with a target ref. The relevant slot is that group's canonical session file.
- **Standalone context.** This applies otherwise. Every file in `sessions/` and `groups/` is relevant, so any enabled session in the repository keeps standalone decisions manual.
- An enabled, unreadable, symlinked or corrupt relevant file refuses. So does a failed directory read, an unresolved target ref, or a closed or missing group.

**Group membership.** For `workflow.advance`, the ungrouped command also refuses if any active group has the action's target ref, has the caller as its coordinator (`leadThreadId`), its Dispatcher or a task's bound thread or worktree, or has the action's worktree bound to a task. The check and the receipt form one critical section:

1. take `repo_groups`, which blocks group creation and closure;
2. take the exclusive lock of every active group, in slot-name order;
3. re-read those groups and their task bindings, and refuse on any read failure;
4. publish the receipt, then release the locks.

Every grouped binding is written under its group lock, shared or exclusive, so none can appear between check and receipt. `authoritative_task_binding` hides read errors, so this check needs a strict variant. A new helper takes the group locks as one rank step. This cannot deadlock, because other code holds at most one group lock and never requests `repo_groups` while holding it.

In a grouped context the ungrouped command accepts only `choice` for the four CR categories; everything else uses the group path.

### 5.3 Locks and linearization

`project_enable → autonomous_session → repo_groups → group → task → standing_rules → leaf receipts`

- `project_enable` is an exclusive `flock` on the project directory itself: the canonical Git common directory, or outside Git the canonical working directory that forms the `cwd` key. It is opened read-only, so nothing is created and the lock does not depend on `<base>`, permissions to write or a lock file that could be replaced. Perl and Python can both lock a directory this way.
- `enable` takes `project_enable` before its slot lock, for standalone and grouped sessions alike, and holds it until the session file is published. It is the only operation that makes a session active. If it cannot take the lock, it fails with an error and changes nothing. There is no path that enables a project session without it. A `--scope` session belongs to no project and does not take it (risk 4).
- Ungrouped and CR authorization take `project_enable`, resolve the owner, and then take the rules lock. Ungrouped `workflow.advance` also takes `repo_groups` and the active group locks between the two (5.2). They need no slot lock: a concurrent `disable` can only make the result more conservative.
- Group permits keep using the group's session slot lock, which `enable` also takes. They do not need `project_enable`.
- A standing `task.resolve` or `plan.approve` takes the exclusive task lock of its task inside the group transaction, at submit and at permit, before it reads any receipt. Every normal, revised and human-direct result is published while the worker holds the same lock shared, so no receipt of that task can appear until the lock is released. Reading receipts opens no second task lock; the reader receives the flow record already held.
- The task lock and the rules lock are released only after the group record has committed. One guard, entered inside the session lock and outside the group transaction, holds both. It leaves the flow record unchanged, so nothing is written to it.
- `standing_rules` is taken last, only for a new standing authorization. Session-authorized and user-confirmed commands never take it.
- Git, group checks and owner paths are resolved before the rules lock. No subprocess, browser or network call runs while it is held.
- Add `confirm_receipts` as a leaf lock. The CR branch lock is outside this order and always first; workflow code never takes it.
- Lock waits are limited to five seconds. A timeout means manual behavior.

**When an authorization takes effect.** For grouped commands the rules lock is held until the group record has committed, so revocation and permit have one order, as `disable` and permit do today. For ungrouped and CR decisions the order point is receipt publication. A revocation or `enable` that completes earlier refuses the decision. One that completes later does not cancel an operation already authorized; the same process commits it immediately, with no network call in between. If that process dies first, the retry is a new authorization and re-checks both.

### 5.4 Ungrouped decisions

`evaluate-risk` stays a refusal when `ACTIVE=0`. If `standing/rules.json` exists, the call has no `--session`, and a rule matches, it appends `STANDING_MATCH=1`, the rule scope and `STANDING_NEXT=<command>`. These keys mean only that a rule exists. `ALLOWED=0`, `DECISION=manual-required` and exit 1 are unchanged, so existing callers that test the exit code or `ALLOWED` still stop.

`record-standing-decision` is the only ungrouped command that authorizes. It takes the dossier, `threadId` and `dedupeKey`, and:

1. parses the dossier and extracts the recommended action;
2. resolves the owner under `project_enable`;
3. runs the existing evaluator over `facts` through a new stateless Perl operation and records the risk level. For `low-risk-tech-confirm` it must be `low`;
4. for `workflow.advance`, compares the action with the live subject described below;
5. calls `authorize()`;
6. prints `ACTIVE=0`, `ALLOWED=1`, `DECISION=standing-allow`, `RISK_LEVEL`, `STANDING_AUDIT_ID` and `STANDING_NOTE`, and exits 0.

The agent acts only after exit 0 and includes the note in its reply. `record-decision --session` keeps failing when `ACTIVE=0`.

**What a workflow approval covers.** A `workflow.advance` action names the transition, the task worktree, the target ref, the HEAD and a subject digest. `t3-standing.py advance-subject` prints this action from the live state. It reuses `communication/state.py`:

- *Plan approval* requires the stage `stage1-planning` and uses `plan_guard`, which covers the workflow state and the content of every plan file. A missing plan, or a plan document that cannot be read inside the worktree, refuses.
- *Stage 1 to 2 and 2 to 3* require the matching source stage and `check-stage-ready` for the next one, and use the state `fingerprint`.

The transition must fit the category, the worktree must belong to this project, and its recorded target branch must equal the target ref. The subject is read before any lock is taken, because it runs Git. Its digest is part of the action, so the receipt binds it, and a retry with a changed subject is refused by step 3 of `authorize()`.

A receipt alone does not start the next stage. `t3-standing.py advance-check --audit-id SA-…` reads the subject again and compares it with the receipt. The coordinator runs it immediately before the handoff, and the receiving worker runs it again before its first change. Any difference stops and needs a new decision. Existing `prepare` and `consume` checks still apply. A worktree without readable workflow state stays manual.

A merge is refused in every form: the category `pr-auto-merge`, the effect `pr-merge` and any action that is not in 4.1. The agent asks the user, as today.

### 5.5 Grouped commands

**Decision provenance.** Only the worker that pauses can say what it is asking. `t3-flow.py result --incident` accepts three more fields for `decision.required`:

- `decisionCategory`: a registry key;
- `decisionEffects`: an empty list, or values from the effects vocabulary;
- `optionActions`: one entry per option, in the same order, each `approve-plan` or `other`.

It validates them and stores them beside the event in the worker's receipt, under the top-level key `standingFacts`. They are not copied into the event, the notification or the group decision, and the event digest does not change. Both receipt writers, normal and human-direct, treat a repeated event as a replay by that digest alone. They must now also compare `standingFacts`, including present against absent. A difference is refused as the existing payload conflict, so a corrected category never silently keeps the first one. Those schemas stay unchanged, so older code can still consume, resume and display the pause. It also means neither `reconcile` nor a Dispatcher using `group notify` can write or relabel them.

`load_decision_facts(decision)` is the only reader. It requires all of the following, and otherwise the decision can only be resolved by the user:

- the decision has `originKind: "worker-pause"` and an `originReceiptId` that `matches_flow_receipt` accepts as the task's current receipt;
- that receipt is a valid `decision.required` receipt for the same group and task, and has not been rejected;
- its options and recommendation equal the stored decision's;
- the pause kind comes from the task's flow record, where the engine computed it from the worker's event and stage. The stored decision's own `pauseKind` must be equal. A missing or different value refuses;
- `standingFacts` is present and complete;
- no other receipt disagrees. The reader examines every normal, revised and human-direct receipt of this task whose event digest is the same. If any has different or missing facts, or any of the task's receipts cannot be read, it refuses.

The last check covers separate receipts for the same pause, for example a normal result and a human-direct one, or two human-direct operation keys. It runs at submit and again at permit, under the exclusive task lock that is held until the group record commits (5.3). A contradiction published first therefore refuses the command. One that arrives during the check waits until the commit and cannot affect a decision already authorized. It does not matter which path published or consumed the receipts. Consumption and conflict handling of receipts stay unchanged, and a contradiction only removes the standing option.

The *selected option* is the one whose text equals the recommendation. If none or several match, or the lists differ in length, there is none. All existing decisions lack these facts and therefore stay manual.

**Submit**

- `group submit --decision FILE` is the only standing form and takes neither `--file` nor `--payload`. The recommended option's action contains the complete command and payload, with `authSource: "standing-rule"`. The engine extracts both into the frozen envelope and adds the dossier as a third key, `decision`. Other commands omit that key, so existing digests do not change.
- Reject session and `AD-` audit fields on these commands.
- **Decision-backed commands** (`task.resolve`, `plan.approve`) share one check, `stored_decision_matches`. `decisionId` is required and all of these must hold:
  - the stored decision is open, and `load_decision_facts` returns a category, an empty effects list and a selected option;
  - that category equals the dossier's, and the registry permits this command for that category. So `plan.approve` runs only for `planning-only-approval`;
  - its option texts equal the dossier's labels in order, and the selected option is `recommendedChoice`;
  - for `plan.approve`, that pause kind is plan approval and the selected option's action in the receipt is `approve-plan`. For `task.resolve`, the pause kind is a product decision, that action is `other`, and the command's choice is the selected option.
- `pr.merge` is refused with `authSource: "standing-rule"`, at submit and again at permit.
- Pauses in any other category still accept ordinary user approval.
- Store the entry as `authSource: "autonomous-policy"` with `authBasis: "standing-rule"`.

**Permit**

1. Read the group record. If this standing command already has a committed permit, enter the group transaction only, verify it again and return it, including after epoch transfer. Neither the session slot lock nor the standing store is opened, so this works even if `<base>` is now unsafe.
2. Otherwise open the session slot lock through the location helper of section 3, which refuses before it creates a directory or lock file. The lock path is unchanged, so `enable` still excludes the permit. Enter the group transaction. Verify the frozen command digest and reject an explicit `--session`. Session-authorized commands keep today's code.
3. Require the command to be claimed in the current epoch.
4. Reject it if a session is active or unreadable. For a decision-backed command, take the exclusive task lock through the release guard (5.3). Re-run the submit checks on the frozen envelope and reject on any failure.
5. For `low-risk-tech-confirm`, require `low` from the evaluator result that was computed for this frozen digest before the locks were taken.
6. Take the rules lock through the same guard. Match the rule.
7. Publish the audit receipt, then commit the permit.

**Transparency note.** `group permit` returns `auditId`, `ruleScope` and `category`, both on the first commit and when it returns a committed permit. The category comes from the frozen dossier and the scope from `standingPermit`, so the standing store is not needed. The Dispatcher, which does not talk to the user, puts the three values in the English summary of its next `milestone` notification. The coordinator prints the one-line note from 5.1. The notification schema does not change.

Rejection before permit makes zero host calls, as today. A command rejected because a session is active must be resubmitted under that session.

**Permit storage.** A standing permit is stored as one object, `standingPermit: {committedAt, epoch, auditId, ruleId, ruleScope, ruleRevision}`. `permitCommittedAt` and `permitEpoch` stay empty. One helper, `permit_is_current(cmd, epoch)`, reads either form. `authorize_command` and claim transfer use it. `verify_merge_gate` keeps reading only the existing permit fields, so it can never pass on a standing permit. Older code can still claim or reject such a command, which is administrative. It sees an autonomous command without a permit, so it refuses to permit, execute or complete it, even after claiming it.

**Merge gate.** `verify_merge_gate` and its observation contract are unchanged.

### 5.6 CR commands

Each of the four commands gains one standing form: `<command> --standing-decision FILE FP`, plus the existing `--base` and project-config flags. The recommended option's action supplies everything else: decision, classes or all, reason, evidence, scope boundary and note. Passing any of these as arguments, or `--autonomous-session` or `--user-confirmed`, is refused. The reason and evidence matter because later reviewers read the accepted instances, triggers and impact from them.

1. Parse the dossier. Require its recommended action to be this command with this fingerprint. Then check for a matching standing replay.
2. Complete every existing eligibility check and class split under the branch lock.
3. Require the action to fit the pending state. Apply the existing text normalization to the action's fields and write the ledger only from them. The category is fixed by the command.
4. Stage the ledger and state files, except for the audit ID, so that nothing slow remains after authorization.
5. Call `authorize` through the sibling plugin with isolated Python and fd 9 closed. It resolves the owner and publishes the receipt, which binds the complete action, round, HEAD and base.
6. Insert the actor `standing rule SR-… audit SA-…` and commit through `commit_tx`.
7. Print `STANDING_AUDIT_ID` and `STANDING_NOTE`.

The scope whitelist uses the same actor. A standing must-fix ruling writes the marker `standing-must-fix`; the existing marker is unchanged for manual and session calls.

**Replay**

- All four commands use one replay store for standing calls: a single encoded state key, `standing_replays`. It holds every standing ruling committed for the latest finished round, indexed by action digest, plus the shared guards: round, HEAD, base, `SKIP_P3`, HEAD movement count and working-tree fingerprint. Each entry is committed in the same transaction as its ruling.
- The existing single-slot replay branches of `accept-risk` and `downgrade-p1` serve only manual and session calls and are unchanged. Each standing ruling clears the slot's stored fingerprint (`risk_last_accepted_fp` or `p1_appeal_last_fp`) in its transaction. Both current and older code skip replay when it is empty, so a manual or session call can never match a standing ruling, whatever token it passes. Those calls never read `standing_replays`, and the audit ID is stored only there. An earlier manual or session ruling then loses its replay, as it already does today after any later ruling.
- An entry replays only if its action digest and all guards still match. A later ruling never evicts an earlier one. Replay returns `IDEMPOTENT_REPLAY=1`, the original decision and audit ID, and `NEXT_ACTION=diagnose`. It stores no output lines; `diagnose` already reports the current pending state and exits.
- A request with no entry continues to normal processing, which refuses a superseded fingerprint. This matters after `must-fix`, which leaves the fingerprint open so that another class can still be adjudicated.
- `finish` and `reset` clear `standing_replays`. Other CR transitions within the round keep it. State keys use underscores only, because the existing reader accepts no hyphens.
- Before any replay, all four standing forms run the check that `accept-risk` and `downgrade-p1` run today: an active review round or a closed review that needs recovery refuses. A ruling from the previous round therefore cannot return success while a newer round is open.
- Only the fingerprint is cleared. A standing ruling writes every other legacy key as today, in particular `risk_last_accepted_round`, which `ack-rules` reads to schedule the confirmation round after an accepted risk.
- Replay never calls the authority, so it works after revocation.

**Grouped workers.** The CR commands and CR `choice` outcomes run in the worker, so the worker tries its standing rule first, before it raises `decision.required`. A refusal continues with today's escalation. On success the worker reports the audit ID in its next English result, and the coordinator prints the Chinese note. Once a CR gate has been escalated, only the user resolves it.

**Ledger reader.** `diagnose` counts a rule-file edit as pending until it finds an acknowledgement in a fixed human-only format. The standing line is `rule-file edits approved by standing rule SR-… audit SA-… (fingerprint FP)`, and `diagnose` accepts it as well. The human format is unchanged.

**Flag-first form.** The flag must come before the fingerprint. An older plugin then reads the flag as the fingerprint and refuses. The new `ack-rules` parser also refuses a standing flag found later in the arguments, so it can never become note text attributed to a person.

If the workflow sibling is missing, only the standing option fails. Manual and session behavior is unchanged.

### 5.7 Crash boundaries

| Boundary | After a crash |
| --- | --- |
| Receipt linked, directory not synced | Nothing was authorized. The retry must pass the same durability barrier |
| Receipt published, engine not committed | Retry re-checks owner and rule and reuses the receipt. If the rule was revoked or changed, refuse |
| Standing permit committed | Recovers without the standing store |
| `pending.tx` published | Existing recovery completes it |
| Ungrouped, after exit 0 | Check whether the action already happened, then repeat with the same identity. For `workflow.advance`, `advance-check` must also pass |

**Wording.** A receipt never means *executed*. A grouped receipt is published before its permit commits, so it does not prove authorization either. The audit projection used by both the panel and the CLI looks up the group command. It reports `authorized` only if that command has a `standingPermit` with the same audit ID, and otherwise `recorded, authorization not confirmed`, including when the group record is missing or unreadable. Ungrouped and CR receipts are `authorized` once published (5.3).

## 6. Audit panel and offline archive

### 6.1 Launch and loading

- `t3-autonomous-state.sh panel [--session ID | --rules-only] [--group ID] [--target-ref REF] [--coordinator ID] [--scope KEY] --t3-preview` starts the server.
- Without a selector, a read-only pass scans both `sessions/` and `groups/`. It opens the only active session, or the most recent one if none is active. Several active sessions are an error that lists them. `status` and `evaluate-risk` discovery is unchanged.
- It supports active, disabled and archived sessions, plus rules only. The server keeps both the live and archive paths. It uses the live file when its session ID matches, otherwise the archive, so a reload survives `disable`. It never uses grouped `show`, which omits the report body.
- The skill opens the panel after `disable` finishes. `disable` does not start a server.

### 6.2 HTTP shell and appearance

Move the handler, server factory, URL validation, external opening and launch handshake from `retry/panel.py` into `webpanel/loopback.py`. The retry panel imports them. Leave the model-settings panel unchanged because its routes and localized errors differ.

The shell keeps the current controls: random loopback port, fragment token, Host on every request, token on API requests, Origin on writes, body limit, CSP, `no-store` and 30-minute idle exit. The move also:

- takes the static file map as a parameter, because the audit panel serves files from two directories;
- requires exactly one `Host` header, and exactly one `Origin` on writes;
- decodes JSON with the strict `contracts.decode`;
- lets an app return a structured 409 with the current state.

Use `retry/web/style.css` as the base stylesheet and add a small `audit.css`.

### 6.3 Behavior

- **Grouping.** Decisions appear once each under Chinese category names. Unknown categories show their raw key.
- **Confirm.** The browser sends the decision IDs and content digests it rendered. The server recomputes them under the receipt lock and returns 409 on a mismatch. A category is confirmed only when every current decision is in the receipt with the same digest.
- **Progress** shows `已确认 X / N 类`. Unconfirmed categories carry no warning.
- **Correction prompt.** Python builds the text once. It contains the session, decision ID, category, choice, rationale and evidence as JSON strings inside a labelled untrusted block. Selectable text is available if clipboard access fails.
- **Rule creation** is offered for eligible categories in the displayed session and defaults to project scope.
- **PR merges.** Decisions in this category support review, Confirm and the correction prompt. In place of the rule control, the panel explains that the host cannot yet guarantee the target branch.
- **Rules manager** lists all rules affecting the project and marks global rules hidden by a project rule. It supports scope change and revocation without a session.
- **Scoped sessions** support review, Confirm and the correction prompt. They offer no rule creation, because standing rules do not apply in scoped contexts.
- **Other content.** Show Checklist B, patrol and cleanup receipts, including the failed-cleanup warning, and paged standing audit receipts with the authorization status from 5.7.
- **States.** Provide loading, empty, error, retry and conflict states, keyboard access, screen-reader feedback and both themes.
- **Untrusted text** is inserted only through `textContent`. Links render as text unless their scheme is explicitly allowed.

### 6.4 Offline archive

Python renders the page with full escaping, one inline style block, no `style` attributes and no JavaScript. Its CSP is `default-src 'none'; style-src 'sha256-…'; base-uri 'none'; form-action 'none'`. It has no buttons, remote links or external references. Correction prompts appear as selectable text.

After `disable` commits, the shell closes fd 9 to release the session lock, unsets `T3_AUTO_LOCK_HELD`, and then starts the renderer. The renderer limits its own running time. The shell appends `HTML_REPORT_FILE`, or `HTML_REPORT_STATUS=failed`, and preserves the `disable` exit code. A repeated `disable` prints `LAST_SESSION_ID` instead of `SESSION_ID`; the shell reads either and recreates a missing HTML file. It skips rendering when both are empty or `disable` failed.

## 7. Files and consumers to update

- **Shell:** `scripts/t3-autonomous-state.sh` gains the match keys, `record-standing-decision`, `panel`, the `project_enable` lock in `enable`, the post-disable renderer and the stateless evaluator operation.
- **Groups:** `scripts/t3-flow.py`, `communication/{group_store,group_commands,group_cli,contracts,continuation,cards}.py` and the group-command schema. `cards.py` tells workers when to supply the three incident fields. The event and notification schemas do not change. Keep standing logic in `standing/`, because the first two modules already exceed 500 lines.
- **CR:** `t3-cr-state.sh` and `cr-tx.sh`, with logic in `cr-standing.sh`.
- **Schemas:** add versioned schemas for rules, audit receipts, confirmations and dossiers.
- **Installers:** list every new resource in both plugins. Also add the omitted `autonomous-mode-protocol.md` and `autonomous-state.schema.json`.
- **Skills:** `t3-autonomous-mode`, `t3-branch-coordinator`, `t3-branch-dispatcher`, `t3-tdd-adversarial` and the three CR skills.
- **Decision-gate documents:**
  - `references/{autonomous-mode-protocol,communication,coordinator-templates,requirement-interview,incident}.md`
  - `plugins/t3-cr-loop/references/{review-protocol,edge-cases}.md`
  - `plugins/t3-tri-plan/references/plan-protocol.md`
- **Project documents:** ADR 001, `CLAUDE.md` commands, and the English and Chinese READMEs together.

Before finishing the documentation, compare this list with every file under `plugins/` that mentions `ACTIVE=1` or `t3-autonomous-state`.

Consumers must be told that `STANDING_MATCH=1` is not permission and that a `choice` receipt covers no gated step. Dispatchers omit `--session` when permitting standing commands.

The watchdog and metrics observer need no change. Rule and audit IDs must not enter metrics.

## 8. Acceptance mapping

| ID | Design | Verification |
| --- | --- | --- |
| A1 | 6.1, 6.2 | Real HTTP requests with wrong or duplicate Host and Origin, and a wrong token; assert no writes |
| A2 | 6.3 | Decision counts; Confirm across reload and a new server process |
| A3 | 6.3 | Add a decision after Confirm; stale Confirm returns 409 |
| A4 | 6.3 | Prompt with markup, backticks, newlines and bidirectional characters |
| A5 | 3, 6.3 | Create, switch, revoke, stale digest and concurrent writers |
| A6 | 3, 5.2 | Two repositories, linked worktrees and non-ASCII paths |
| A7 | 5.1, 5.4, 5.5 | Repeated calls give one receipt and the same note, including a retry after the rule moved scope, which refuses. For groups, commit a permit, discard its output, make the store unavailable and retry: same audit ID, scope and category |
| A8 | 4, 5 | Every ineligible category, each listed effect, a restated effect flag in `facts`, corrupt or unsafe store, unwritable audit directory, forged receipt |
| A9 | 1, 5.4, 5.5 | With a hand-written `pr-auto-merge` rule in the store and a PR that passes every check, both paths refuse without a receipt, permit or host arguments. Each single PR failure still blocks session-authorized and user-confirmed merges, as in the existing suite |
| A10 | 5.5 | Both revoke and permit orderings; crash between receipt and permit; epoch rotation; committed permit recovery while the rules lock is held elsewhere or the store is unsafe |
| A11 | 5.6 | Four commands with valid, mismatched, revoked, missing and corrupt input; replay after revocation; cross-origin replay refused |
| A12 | 6.4 | No external reference, script or `style` attribute; injected markup inert; forced render failure still disables |
| A13 | 6.3, 6.4 | Empty session in both pages |
| A14 | 3, 6.4 | Baseline archive fixture; raw file comparison of `report --stdout`, including the final newline |
| A15 | 7 | Every `CLAUDE.md` suite, new Python and JavaScript tests, and removal of each new resource |

Also test the following:

- **Single action source.** For each CR and group operation, pass every effect argument alongside the dossier, one at a time. Each call is refused with no receipt, permit or state change. The ledger text equals the action's reason, evidence and boundary. A changed reason is a different operation. A recommended fix cannot run an accepting command.
- **Provenance.** Drive a real worker pause through `result --incident`, then through both `consume` with `group notify` and `group reconcile`. Both allow the standing command. A notification without a receipt, with another task's receipt, with an older one or with a changed `pauseKind` stays manual, and no notification field can change the category.
- **Repeated results.** Publish the same event again with a different category, effect or option action, and with the facts removed, through the normal and the human-direct writer. Each is refused and the first facts remain. Then publish it as a second receipt: normal then human-direct, the reverse, and under two operation keys, consumed by `consume` and by `reconcile`. With different facts no standing command is admitted, and one admitted earlier gets no permit.
- **Result race.** Pause a real permit after its receipt scan, and separately a submit. Publish the same pause with contradictory facts through `result --incident --human-direct` under another operation key. A publication that completes first refuses the command with no audit receipt or permit. A permit or submit that holds the lock first keeps the publication waiting until its group record has committed. Crash the holder: the lock is free and the retry scans again. Recovery of a committed permit succeeds while a worker holds the task lock.
- **Stored decisions.** Change one fact at a time: category, effects, options, selected option, option action and pause kind. An open plan approval stored as `uncertain-risk` cannot be approved by a `planning-only-approval` dossier, at submit or permit.
- **Kinds.** Neither a `choice` receipt nor a standing `task.resolve` satisfies a merge, CR, stage or plan gate. A stored decision with a missing category or any effect stays manual.
- **Owner resolution.** With a rule present, assert refusal for an enabled group session, a corrupt session file, an unresolved target ref, a closed group, `--scope` and `--session`. Also refuse an ungrouped stage advance from the main checkout for an active group's target.
- **Enable race.** Pause authorization after it acquires `project_enable`, and enable a different coordinator slot. Then reverse the order. Repeat for ungrouped and CR calls, with a refused `<base>` that is repaired while `enable` is paused, and outside Git. Whichever takes the lock first completes first, and an `enable` that cannot take it leaves no session.
- **Group race.** Create a group for the target between the scan and the receipt. The receipt either comes first or is refused. A group's coordinator and its Dispatcher, each calling from the main checkout for another target, are refused. Repeat the race by binding the caller's thread, then its worktree, to a task in an existing group with another target, through both a flow bind and `set_remote_task_state`.
- **Durability.** Interrupt publication after the link. Use a base under several missing directories. On retry, force each sync up to the root to fail in turn, including after a parent was made read-only; nothing is authorized. Repeat for a revocation.
- **Preview.** A caller that checks only `ALLOWED` or the exit code still stops when a rule matches.
- **Version skew.** Run unmodified baseline code on queued and on already permitted standing commands, including after epoch rotation. `claim` succeeds without creating or transferring a legacy permit. Interrupt a new worker pause after its flow commit; baseline `resume-convergence` turns it into an ordinary manual decision. `permit`, `authorize_command` and `verify_merge_gate` then refuse, and rejection succeeds. A baseline `ack-rules` refuses the flag-first form.
- **CR replay.** For each command, commit, then retry after a tree edit, a HEAD move and return, a base change, a policy change and a newer round. Rule C1 must-fix, then C2 must-fix and C3 out-of-scope on the same fingerprint. Retry C1 before and after revocation: same audit ID, no new receipt and no extra ledger line, while the guards hold.
- **CR replay across partial rulings.** For all four commands, rule C1 and then C2 separately, revoke the rule and retry C1: original audit ID, unchanged ledger. A manual retry, and a session retry whose token equals the standing audit ID, are not replayed by current or baseline code. A retry with another reason, or with a dossier that recommends something else, never replays.
- **CR live state.** Commit each standing ruling, open a new round on the same HEAD and tree through the real `prepare`, and retry: refused, no new receipt, unchanged ledger. On an incremental round over the round cap with open rule edits, run a standing `accept-risk` and then `ack-rules`, both standing and manual: `risk_confirm_head` equals HEAD and `next` returns `confirmation-full`.
- **Diagnosis.** After a standing `ack-rules`, `diagnose` no longer counts that fingerprint as pending. Repeat with only the reader commit present, as after a supported rollback.
- **Workflow subject.** For plan approval and both stage advances, change the plan text, HEAD, task worktree, target or readiness between recommendation, authorization, handoff and the worker's first change. Every later step refuses, and the old receipt never advances the changed task.
- **Group permit location.** Run the real `group permit` with `<base>` inside the checkout, and with the project directory as a symlink into a linked worktree. It refuses, creates no directory, lock or receipt, and commits no permit. An already committed permit still recovers.
- **Receipt status.** Interrupt a permit after its receipt and revoke the rule. Panel data and CLI both say the authorization is not confirmed. After a committed permit both say `authorized`.
- **Relay.** Check that the Dispatcher and coordinator skills carry the audit ID, scope and category to the note.
- **State root.** Put `<base>` inside the checkout, behind a symlink into it, and inside a linked worktree. Also use a valid base whose project, `standing`, `standing-audit` or `reports` directory is a symlink into a worktree. No new file or lock is written there, and `enable` and `disable` succeed.
- **Reopen counting** resets correctly after a standing `accept-risk` and an out-of-scope ruling.
- **Grouped CR worker.** A matching rule completes the gate without a pause; a revoked one escalates.
- **Lock discipline.** No subprocess starts while `standing_rules` is held.
- **Disable.** While a paused renderer is still running, another process can enable the same slot.
- **No rules file.** Inactive commands start no Python process and create no files.

Concurrency tests use real processes and barriers, not sleeps.

## 9. Implementation sequence

1. Freeze the dossier, action kinds, rule file, output keys and flag forms.
2. Add characterization tests for K1 to K7.
3. Build `standing/` with its CLI and tests. Nothing calls it yet.
4. Wire the shell: `project_enable`, match keys, `record-standing-decision` and the stateless evaluator.
5. Wire groups: decision provenance, lock rank, submit, permit storage and version-skew tests.
6. Wire CR. First teach `diagnose` to read the standing acknowledgement, as a separate commit that writes nothing. Then add `cr-standing.sh`, including replay and ledger-reader tests.
7. Build the view model and offline archive, then attach it to `disable`.
8. Move the loopback shell, pass the existing retry tests, then build the panel. Rule creation becomes available only here.
9. Update installers, skills, references, READMEs and the ADR.
10. Run every suite on the final HEAD, then check keyboard access, clipboard fallback and both themes in T3's Browser.

Steps 5 and 6 can run in parallel after step 4. Tests before step 8 create rules through the store API.

## 10. Rollback

- **Stop immediately:** revoke rules, or move `standing/rules.json` aside. New decisions return to manual.
- **Drain first.** Before reverting enforcement, complete or reject every open standing command with the current version. `group board` lists them.
- **If the code is reverted without draining,** older code never executes those commands. The older Dispatcher can still claim and reject them, and the user can then approve a new command.
- **Revert code:** older code ignores the new directories, the `standingFacts` receipt key and the CR state keys. Session data needs no conversion.
- **Partial rollback:** keep the panel, archive and enforcement in separate commits.
- **Keep the CR ledger reader.** Reverting CR enforcement must leave the reader commit from step 6 in place, so `diagnose` still counts a standing acknowledgement as done and the ledger keeps its true author. If an older release is installed instead, `diagnose` reports those rounds in `PENDING_HUMAN_ROUNDS` again. Only that count is wrong: `rules_ack_fp` is already stored and no gate reopens. The release notes must say so.
- **Data:** keep audit receipts and Confirm files.

## 11. Remaining risks

1. **Ungrouped local choices are described by the agent.** Action kinds limit what a wrong description can cause, but cannot prove intent. The receipt marks these decisions as agent-declared.
2. **`--autonomous-session` is still unverified in CR commands.** K5 requires the current behavior, so an agent could use that path instead. Track session verification as a separate follow-up.
3. **Same-account processes can edit local files.** ADR 001 already states this trust boundary. The skill must forbid agents from operating rule controls.
4. **Scoped sessions are invisible to standing calls.** A session enabled with `--scope` records no repository, so owner resolution cannot find it. No shipped workflow uses this. The skill must say that an agent holding a scoped session uses that session and never calls a standing command.
5. **An enabled session anywhere in the repository keeps standalone decisions manual.** This costs some extra prompts and avoids guessing which session owns a decision.
6. **Mixed versions.** An older `enable` does not take `project_enable`. The installer updates both together; the skills must not mix versions.
7. **Receipts are kept indefinitely.** Retention needs a later decision.
8. **Unverified host behavior:** clipboard access and thread-link schemes. The design uses selectable text and inert links until they are confirmed.
