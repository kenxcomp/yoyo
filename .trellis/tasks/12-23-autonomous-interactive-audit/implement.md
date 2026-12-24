# Implementation Plan: Autonomous Interactive Audit and Standing Auto-Approve Rules

Read `prd.md` first, then `design.md`. The design is the contract. If the code contradicts it, stop and report; do not adapt silently. All paths are relative to the repository root.

## Decisions that override the PRD text

- **BR Option 2.** Standing rules never authorize a PR merge. This replaces R3.5, and A9 means that every standing merge is refused.
- **Review status.** The design review was closed by user decision after round 8. The round 8 fixes (D2, D4, D20, D21, D23, D24) had no independent review, so write and run their guard tests before the code that depends on them.
- **PF-1 and PF-2.** Catch-all, uncertain, custom, destructive and release categories can never have a rule.

## Ground rules

- bash 3.2, Perl core, Python 3 standard library and browser-native JavaScript only.
- Before editing a file over 500 lines, put new logic in `standing/`, `autonomous_audit/`, `webpanel/` or `cr-standing.sh` and keep the edit to a call.
- Tests set `T3_AUTONOMOUS_STATE_DIR` to a temporary directory outside the checkout. They never touch `~/.config/t3-workflow/`.
- Baseline fixtures and version-skew tests run unmodified code extracted from `cede359d4ebe88acd250165ff18cd40cc242668e` with `git show` or `git archive` into a temporary directory.
- Concurrency tests use real processes and barriers, never sleeps.
- One commit per step, except where a step asks for a separate one. Panel, archive and enforcement stay in separate commits so each can be reverted alone.

## Steps

### Step 1. Freeze the contract
- [ ] Add versioned schemas for the dossier, rules file, audit receipt and confirmation file in `plugins/t3-workflow/references/`.
- [ ] Record action kinds, registry, output keys, command forms and exit codes in `references/autonomous-mode-protocol.md`, marked as not yet active.
- **Check:** schema files parse; each example in the protocol validates.

### Step 2. Characterize existing behavior (K1 to K7)
- [ ] Add baseline fixtures and golden files for `ACTIVE=0` output and exit codes, historical session and archive JSON, `report --stdout` bytes including the final newline, permits, CR origin flags, `t3-cr-loop` without its sibling, and repeated `disable`.
- **Check:** all pass on unmodified production code.

### Step 3. Build `plugins/t3-workflow/standing/`
- [ ] `registry.py`, `dossier.py`, `store.py`, `context.py`, `authority.py` and `scripts/t3-standing.py`.
- [ ] The no-follow destination helper and the sync to the filesystem root, shared by every new writer.
- [ ] CLI offers `match`, `authorize`, `advance-subject`, `advance-check`, `rules list`, `rules revoke`, `audit list` and `audit show` only.
- [ ] Workflow subject from `communication/state.py`, reusing `plan_guard`, `fingerprint` and `snapshot`, read before any lock (D2).
- [ ] One audit projection for the CLI and the panel. A grouped receipt is `authorized` only with a matching committed `standingPermit` (D23).
- **Check:** `test_standing_store.py`, `test_standing_authority.py` and `test_standing_workflow_subject.py`. No existing engine imports the package yet.

### Step 4. Wire the shell engine
- [ ] `project_enable` as a lock on the project directory itself, held by `enable` until the session file is published.
- [ ] `STANDING_MATCH` keys in `evaluate-risk`, `record-standing-decision` and the stateless evaluator operation, through `scripts/t3-standing-lib.sh`.
- [ ] Handle project directories that released code created with mode `0755` (D22 below).
- **Check:** `test-t3-autonomous-state.sh`, plus the enable races in `test_standing_concurrency.py`.

### Step 5. Wire Project Groups
- [ ] Worker facts: `t3-flow.py result --incident`, both receipt writers, `load_decision_facts` and the worker instructions in `cards.py`. Event and notification schemas stay unchanged.
- [ ] Lock rank, the multi-group lock helper and the strict task-binding reader.
- [ ] The exclusive task lock around the receipt scan, and one guard that releases it and the rules lock only after the group record commits (D6).
- [ ] `group submit --decision`, permit, `standingPermit` with `ruleScope`, and `permit_is_current`.
- [ ] Committed-permit recovery without the slot lock or the standing store. A new standing permit opens the slot lock through the location helper before any write (D21).
- [ ] `group permit` returns audit ID, scope and category on first commit and on recovery (D24).
- **Check:** `test_standing_groups.py`, `test_standing_concurrency.py`, `test_groups.py`, `test_flow.py` and `test_reconcile.py`.

### Step 6. Wire the CR engine
- [ ] First, as its own commit: the `diagnose` reader for the standing acknowledgement. It stays when CR enforcement is reverted (D20).
- [ ] Then `cr-standing.sh`, the standing form of the four commands, `standing_replays` and clearing of the legacy slot fingerprint only. Write every other legacy key, including `risk_last_accepted_round`, as today (D4).
- [ ] The live-round and recovery check before every standing replay (D4).
- **Check:** `test-t3-cr-state.sh`, `test-t3-cr-context.sh` and `test-cr-contributions.py`, with and without the workflow sibling.

### Step 7. View model and offline archive
- [ ] `autonomous_audit/` view model, correction prompt and renderer.
- [ ] Render after `disable` commits, with fd 9 closed.
- **Check:** `test_autonomous_audit.py`, including an injected render failure and a paused renderer.

### Step 8. Interactive panel
- [ ] Move the HTTP shell to `webpanel/loopback.py`. Run the retry suite before adding the new app.
- [ ] Panel app, web files, Confirm, correction prompt, rule controls and rules manager. This is the first place where a user can create a rule.
- **Check:** `test_autonomous_panel.py`, the Node test for the web code, and the retry suite.

### Step 9. Packaging and documentation
- [ ] Installer lists in both plugins, skills, protocol references, ADR 001, `CLAUDE.md` commands, and both READMEs together.
- [ ] Handoff steps: the coordinator runs `advance-check` immediately before the handoff, and the worker runs it before its first change (D2). The Dispatcher puts audit ID, scope and category in its milestone summary, and the coordinator prints the note (D24).
- [ ] Release notes state that an older release counts standing acknowledgements as pending again (D20).
- [ ] Compare the list in design section 7 with every file under `plugins/` that mentions `ACTIVE=1` or `t3-autonomous-state`.
- [ ] Skills state that a match is not permission, that `choice` and `task.resolve` cover no gated step, that agents never operate rule controls, and that a scoped session never uses standing commands.
- **Check:** `test_install.py`; install, `--check` and `--uninstall` against a temporary `--target`; removal of each new resource makes the installer refuse.

### Step 10. Final verification
- [ ] Run every suite in `CLAUDE.md` and all new suites on the final HEAD.
- [ ] In T3's Browser, check keyboard access, clipboard fallback, both themes, and empty, error and conflict states. Use sample data in any screenshot.

Steps 5 and 6 may run in parallel after step 4. Everything else is sequential.

## Acceptance mapping

Red writes business tests through real entry points from `prd.md` and this contract, without seeing Blue's code. Blue writes the implementation and unit tests.

| ID | Red business test | Blue unit test |
| --- | --- | --- |
| A1 | Start the real server; wrong or duplicate Host and Origin, or a wrong token, return 403 and change no file | Request guards in `webpanel/loopback.py` |
| A2 | Confirm through HTTP, restart the server, read the same state and count | View model grouping and counts |
| A3 | Add a decision after Confirm; the category needs review again; a stale Confirm returns 409 | Decision digests |
| A4 | Prompt for hostile text keeps every field and its delimiters | Prompt builder escaping |
| A5 | Create, switch, revoke and conflict through HTTP; two processes write at once without a lost update | Store digest checks and precedence |
| A6 | Two repositories, linked worktrees and a non-ASCII path with project and global rules | Project key and owner resolution |
| A7 | `record-standing-decision` repeated and interrupted gives one receipt and the same note. A committed group permit retried after its output is lost returns the same audit ID, scope and category | Operation identity and reuse, note data in `standingPermit` |
| A8 | Every ineligible category and effect, a missing or revoked rule, a corrupt store and an unwritable audit directory refuse through all three engines | Registry table, dossier parser |
| A9 | A hand-written merge rule and a PR that passes every check: both paths refuse. Existing session and user merges keep every single-failure block | `pr.merge` refusal at submit and permit |
| A10 | Revoke before and after permit with real processes; recover a committed permit after a crash and an epoch change | Permit storage and `permit_is_current` |
| A11 | Four CR commands with valid, mismatched, revoked, missing and corrupt input; replay after revocation | Action digest and replay store |
| A12 | `disable` writes both reports; the HTML has no script or external reference; a forced failure still disables | Renderer escaping and CSP |
| A13 | Empty session in the panel and the archive | Empty view model |
| A14 | Baseline archives load; `report --stdout` is byte-identical | Fixture loader |
| A15 | All suites; a missing resource makes the installer refuse | Installer lists |

**Existing behavior at risk:** K1 to K7 in `prd.md`, the retry panel (step 8), group claim and recovery (step 5), and CR replay (step 6).

**Smallest useful scope while working:** the suite named in each step. Run everything only at steps 5, 8 and 10.

## Reviewed implementation checks

Copied verbatim from the review ledger. Do not edit these rows.

- [ ] D21 [SHOULD_FIX] {"entrypoint":"python3 -B plugins/t3-workflow/scripts/t3-flow.py group permit --group G --command C --dispatcher D --epoch E","expected":"Permit refuses in both cases. Neither checkout gains a session directory, slot lock or audit artifact, and the command gains no committed permit.","invariant":"A standing permit checks containment before creating even its session slot lock.","scenario":"Submit and claim an eligible standing command. Run permit with the configured state root inside the checkout, then with a valid external root whose project directory is a symlink into a linked worktree. Start with no slot lock at either destination."}
- [ ] D22 [SHOULD_FIX] {"entrypoint":"bash plugins/t3-workflow/scripts/t3-autonomous-state.sh record-standing-decision, run without a prior upgraded enable","expected":"The first call exits 0 with ALLOWED=1 and exactly one receipt, and <projectKey> is 0700 afterwards. The symlink case refuses and publishes no receipt.","invariant":"A matching standing rule authorizes on an installation whose project directory was created by released autonomous-mode code, while symlinked or foreign-owned directories still refuse.","scenario":"Under umask 022, run baseline enable and disable to create <projectKey> as 0755, create an eligible project rule through the store API, then call record-standing-decision with a valid choice dossier. Repeat with <projectKey> replaced by a symlink."}

## Codified invariants and guard tests

Each guard must exist and fail when its rule is removed.

- [ ] D2 `I-2`: `test_standing_workflow_subject.py: SR-I-2 changing the plan text, HEAD, task worktree, target or readiness between recommendation, authorization, handoff and the worker's first change makes every later step refuse, through the real record-standing-decision and advance-check`
- [ ] D5 `I-2`: `test_standing_groups.py: SR-I-2 plan approval stored as uncertain-risk is refused at submit and permit for a planning-only-approval dossier; each stored decision field mutated in turn is refused`
- [ ] D6 `I-2`: `test_standing_concurrency.py: SR-I-2 a permit or submit paused after its receipt scan races result --incident --human-direct with contradictory facts under another operation key; publication first gives refusal with no audit or permit, permit first keeps the publication waiting until the group record commits`
- [ ] D14 `I-3`: `test_standing_authority.py: SR-I-3 a table of every category and action kind pair is allowed or refused exactly as in the registry, and unlisted or non-canonical categories refuse`
- [ ] D16 `I-3`: `test-t3-cr-state.sh: SR-I-3 a standing choice to fix findings succeeds, and its receipt never satisfies accept-risk, downgrade-p1, adjudicate-scope or ack-rules`
- [ ] D12 `I-4`: `test_standing_store.py: SR-I-4 interrupt after link, make a parent read-only, and fail each sync up to the root on retry; no authorization or acknowledged revocation`
- [ ] D17 `I-5`: `test_standing_concurrency.py: SR-I-5 revocation and permit are ordered both ways, no subprocess starts under the rules lock, and a committed permit recovers while that lock is held elsewhere`
- [ ] D1 `I-6`: `test_standing_concurrency.py: SR-I-6 with a refused state root repaired while enable is paused before publication, enable and ungrouped or CR authorization stay serialized; an enable that completes first prevents any standing receipt`
- [ ] D9 `I-6`: `test_standing_concurrency.py: SR-I-6 an active group's coordinator and its Dispatcher, each without a task binding and with another target, are refused; binding races as before`
- [ ] D7 `I-8`: `test-t3-autonomous-state.sh and test_standing_groups.py: SR-I-8 with a hand-written pr-auto-merge rule and a PR that passes every check, both paths refuse without receipt, permit or host arguments`
- [ ] D15 `I-8`: `test_standing_authority.py: SR-I-8 every effect in the vocabulary, and every evaluator flag that restates an effect at any nesting level, is refused before a receipt`
- [ ] D19 `I-8`: `test_standing_groups.py: SR-I-8 group submit with authSource standing-rule refuses pr.merge for a local, a foreign and a fork PR, at submit and at permit`
- [ ] D3 `I-9`: `test-t3-autonomous-state.sh: SR-I-9 with a matching rule and ACTIVE=0, evaluate-risk still returns ALLOWED=0 and exit 1, and an explicit --session prints no match keys`
- [ ] D20 `I-12`: `test-t3-cr-state.sh: SR-I-12 with only the reader commit present, diagnose does not count a standing acknowledgement as pending and the ledger line still names the standing rule`
- [ ] D8 `I-13`: `test_standing_groups.py: SR-I-13 a new worker pause interrupted after its flow commit is resumed by unmodified baseline code into an ordinary manual decision`
- [ ] D13 `I-15`: `test_standing_authority.py: SR-I-15 a rule replaced, moved or revised between publication and retry never yields a second receipt for the same operation`
- [ ] D4 `I-16`: `test-t3-cr-state.sh: SR-I-16 a standing ruling retried while a newer round is active on the same HEAD is refused with no new receipt; standing accept-risk then ack-rules over the round cap sets risk_confirm_head and next returns confirmation-full`
- [ ] D21 `I-17`: `test_standing_groups.py: SR-I-17 the real group permit with the state root inside a checkout or a project directory symlinked into a linked worktree refuses and creates no directory, lock, receipt or permit, while a committed permit still recovers`

## Other required guards

The ledger list above shows only the latest guard of each recurring issue. These also apply: earlier guards, and D23 and D24 from the last round.

- [ ] D2 `I-2`: `test-t3-cr-state.sh: SR-I-2 direct effect arguments beside --standing-decision are refused; a retry with another reason or another recommended command never replays; ledger reason, evidence and boundary equal the dossier action`
- [ ] D6 `I-2`: `test_standing_groups.py: SR-I-2 real result --incident through consume plus notify and through reconcile; a notification without a receipt, with another task's receipt or an older one stays manual`
- [ ] D6 `I-2`: `test_standing_groups.py: SR-I-2 the same pause with one fact changed, in both path orders and under two human-direct keys, through consume and reconcile, admits no standing command and grants no permit; a repeated result that changes only standingFacts is refused by both writers`
- [ ] D4 `I-16`: `test-t3-cr-state.sh: SR-I-16 four commands, C1 then C2, revoke, retry C1 replays the original audit ID; a manual retry and a session retry using the audit ID as token are refused by current and baseline code`
- [ ] D8 `I-13`: `test_standing_groups.py: SR-I-13 baseline claim creates no legacy permit; baseline permit, authorize_command and verify_merge_gate refuse; baseline reject succeeds, before and after epoch rotation`
- [ ] D9 `I-6`: `test_standing_concurrency.py: SR-I-6 a thread or worktree binding in an existing group with another target, through flow bind and set_remote_task_state, either follows the receipt or causes refusal`
- [ ] D20 `I-12`: `test-t3-cr-state.sh: SR-I-12 after a standing ack-rules, diagnose no longer counts the fingerprint in PENDING_HUMAN_ROUNDS and the ledger keeps the audit ID`
- [ ] D21 `I-17`: `test_standing_store.py: SR-I-17 a base inside the checkout, behind a symlink, or inside a linked worktree, and an intermediate project, standing, standing-audit or reports symlink, receive no artifact or lock; enable and disable still succeed`
- [ ] D23 `I-4`: `test_standing_groups.py: SR-I-4 a permit interrupted after its receipt, followed by revocation, is shown as not confirmed by panel data and CLI`
- [ ] D24 `I-5`: `test_standing_groups.py: SR-I-5 a committed permit retried after its output is lost and with the standing store unavailable returns the same audit ID, scope and category`

There is no `REVIEW.md` in this repository, so no rule file needs an update.
