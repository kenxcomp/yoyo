# PRD: Local Read-Only Coordinator Hub Panel & Native Digest (/t3-coordinator-hub)

Target branch: `main`. Baseline: `0979722708968e657e1c51ea92bbaac5cedc6edd`. Tier: high-risk, full TDD. Status: planning only.

"Locked Decisions", "Non-Goals" and "Remaining Assumptions" are copied verbatim from the user-confirmed launch command, with one substitution: this repository is public, so the author's private absolute path to the approved mockup is replaced by the committed copy named in "Approved design source". These sections are the authority. Everything after them elaborates and must not contradict them. Reviews and later stages must read scope boundaries from here.

## Goal & User Scenario
Implement Phase B (`/t3-coordinator-hub`): a strictly read-only cross-repository local desktop Coordinator Hub HTML panel (built on `plugins/t3-workflow/webpanel/loopback.py` + `environment-port`) paired with a concise native Markdown chat digest for iOS/cross-device readability, faithfully implementing the user-approved Kenotex-style Round 2 Option A visual design.

Users running `$t3-branch-coordinator` across multiple local repositories want a single serene desktop overview to immediately answer two focused questions one screen at a time: (1) what decisions are waiting for my answer right now ('待你答复'), and (2) what is the overall progress across all Coordinators ('整体进度'), while keeping cross-device iOS consumption crisp via a native Markdown digest printed in chat.

## Locked Decisions
1. Visual Design & Kenotex Craft (Approved Round 2 Option A): Faithfully implement the approved HTML mockup at `.trellis/tasks/12-25-coordinator-hub/research/approved-coordinator-hub-ui.html`. Follow Kenotex's Chapter Three (light: `#f4f3ee` bg, `#e9e6db` secondary, `#1c1c1e` ink, `#c8db6e` bright lime highlight paired with dark ink `#1c1c1e`, `#c2603f` terracotta danger, `#8d79c9` lavender) and Chapter Three Dark (dark: `#1e1c18` bg, `#292621` secondary, `#ece7d8` ivory ink, `#c8db6e` bright lime paired with `#1e1c18`, `#d9745a` terracotta danger, `#a795d6` lavender). Minimalist and borderless (no nested cards, no heavy borders, no badge rows); Liquid Glass (`backdrop-filter: blur`) for human actions (top segmented switcher, refresh, top light/dark theme toggle, action buttons, expanded detail drawer); dot-matrix graphics ONLY for Agent status pips (5-dot cross), 3-stage Agent progress tracks, and horizontal dotted dividers — NEVER use dot-matrix fonts for text or numbers. All primary UI copy is plain Simplified Chinese with zero engineering jargon.
2. One Screen, One Focus (Two-Lens Switcher): Default active lens is '待你答复' (peer-weighted pending decision list sorted by wait duration, showing repo + task title, waiting duration, plain-language question, 1-line recommendation, '打开 Coordinator' bright-lime Liquid Glass button, and '复制链接' text button; plus calm empty state when 0 decisions wait). Second lens is '整体进度' (strict 3-element borderless rows with dot-matrix status pip + plain repo/task title, concise status + 3-stage dot-matrix track, and disclosure chevron revealing branch, PR link, Dispatcher state, and actions inside a frosted Liquid Glass sheet; highlight only drifted/abnormal items with warm terracotta, keep healthy rows quiet, and fold idle Coordinators behind a 1-line disclosure like `N 个空闲协调器 ›`). Remove the mockup-only footer state-preview switcher from the shipped app.
3. Strictly Read-Only Loopback Architecture & Strict CSP: Reuse `plugins/t3-workflow/webpanel/loopback.py` (`127.0.0.1`-only bind, `127.0.0.1:<port>` + `localhost:<port>` Host/Origin validation, `#token` + `X-Panel-Token`, `--t3-preview` emitting `environment-port` target JSON, `open-external` fallback). Split frontend into separate static files (`index.html`, `style.css`, `app.js`) satisfying `default-src 'self'` CSP with zero inline `<script>`/`<style>`, zero inline event handlers, and strict `textContent`-only DOM rendering (zero `innerHTML`, strict link protocol allowlist). Support live `GET /api/state` reload (`刷新` button) without ever mutating any repository or group state.
4. Cross-Repository Read-Only Discovery & Native iOS Markdown Digest: Accept local project/workspace roots from `t3_project_list` (passed via private stdin/file JSON to the launcher, plus optional fallback scanning of current repo if omitted), scan each repo's `.git/t3-project-groups-v1/` strictly read-only (reusing `communication/group_store.py` / `groups.py` / `drift.py` read-only logic where appropriate, never taking write locks or modifying files), tolerate unreadable/corrupt individual group files gracefully with a calm partial-warning notice, and provide a CLI mode / output for a concise Simplified Chinese native Markdown digest (pending decisions + overall progress with native `t3-thread://` links) so the invoking agent prints it directly in chat for crisp iOS reading.
5. `t3-thread://` Deep-Link Verification & Fallback: Verify during implementation whether clicking `t3-thread://` links inside T3 Code's Browser panel navigates directly; keep one-click '复制链接' (with clipboard toast + manual copy fallback) as a seamless guaranteed fallback.
6. Skill Registration & Docs: Add `plugins/t3-workflow/skills/t3-coordinator-hub/SKILL.md`, `plugins/t3-workflow/scripts/t3-coordinator-hub.py`, register `t3-coordinator-hub` in `plugins/t3-workflow/scripts/install-skills.sh`, `README.md`, `README_CN.md`, and `test_install.py`, and add a concise pointer from `t3-branch-coordinator/SKILL.md`.

## Non-Goals
- Strictly read-only in v1: do NOT add mutating controls (no sidebar tidy, no group close, no approval submission, no model-settings edits) inside the Hub panel.
- Do NOT add mobile browser canvas zoom hacks for iOS (iOS uses the native Markdown chat digest and native T3 sidebar).
- Do NOT expose raw shell commands, commit SHAs, receipt IDs, or internal state jargon in the default unexpanded UI.

## Remaining Assumptions
- Clicking '刷新' re-scans the same validated workspace roots read-only on disk to reflect newly created/resolved decisions, stage transitions, PR URLs, and drift without restarting the panel server.
- Both `coordinator-cleanup-skill` and `coordinator-hub` run in parallel branches off `0979722`; keep `install-skills.sh` and `README*` edits minimal and cleanly rebaseable.

## UI constraints (from the launch command)
Faithfully implement Round 2 Option A: Kenotex Chapter Three light (#f4f3ee / #c8db6e + #1c1c1e ink / #c2603f danger) & Chapter Three Dark (#1e1c18 / #ece7d8 / #c8db6e + #1e1c18 ink / #d9745a danger); minimalist borderless whitespace; Liquid Glass controls (segmented switcher '待你答复'/'整体进度', refresh, top theme toggle, action buttons, progressive-disclosure detail sheet); pure SVG/CSS dot-matrix graphics ONLY for Agent status pips, 3-stage tracks, and horizontal dot dividers (ZERO dot-matrix fonts on text or numbers); strict default-src 'self' CSP with split HTML/CSS/JS, zero inline styles/handlers, textContent-only XSS safety, and mockup-only footer state-preview switcher removed.

## Approved design source
`.trellis/tasks/12-25-coordinator-hub/research/approved-coordinator-hub-ui.html`, SHA-256 `374921d59bfd0e33feddf9a10e2cb1a8602b3e4749599fd6bf5e86fb5ff7e48b`. It is part of this PRD and may be read by every planning and implementation role. It equals the approved file except that repository names in the sample data were replaced with invented ones. Its inline CSS, inline SVG strings, `innerHTML`, sample data and `t3://` sample links show appearance only. The locked rules above decide how the shipped files are built.

## Background (observed in the current code and in real records on one machine)

### Panel shell
- `webpanel/loopback.py` already provides the bind, Host/Origin/token checks, CSP, `no-store`, idle exit, `launch` (JSON payload on the child's stdin, no token in arguments) and `open_external_payload`. `server_for` calls `app.state()` once before a server exists. `GET /api/state` returns `app.state()`. `POST /api/action` calls `app.handle_action(body)`.
- The static map holds exact paths, so the page can load only files that the panel registers. CSP has no `style-src` exception: inline `style` attributes are blocked.
- `autonomous_audit/panel.py` + `scripts/t3-autonomous-panel.py` and `retry/panel.py` + `scripts/t3-retry.py` are the existing callers. Web tests run in Node without a browser (`tests/test_autonomous_panel_web.mjs`).

### Group records
- Records live per repository in `<git-common-dir>/t3-project-groups-v1/groups/*.json`. Several workspace roots can share one Git common directory. Workspace roots from `t3_project_list` also include folders outside Git, parent folders, deleted folders and T3's scratch folder. A project can also list `trackedFolders`, each with a path, that are not projects themselves.
- `groups.board` and `scan_groups(strict=True)` fail on the first corrupt file. `scan_groups(strict=False)` skips it without telling anyone. `board` also reads flow records through `communication/store.py` `transaction(write=False)`, which opens a lock file and waits up to 5 seconds, and it may contact the Kenotex local API.
- `sidebar/records.py` `load_repository` already reads groups, flow records and frozen commands without locks, keeps every unreadable file by name, and overlays flow state through `overlay_v2_task`. It is used by sidebar tidy, which must fail closed.
- `drift.compute_group_drift` is read-only and lock-free but runs Git in every open Worker worktree. It reports many internal codes. Some are normal for seconds or minutes between two workflow steps (for example an outbox item that was just queued). `sidebar/records.py` lists a few codes as advisory.
- A group record has `leadThreadId`, `leadLink` (a Markdown link whose target is `t3-thread://v2/<environment>/<thread>` and whose label is the thread title), `targetRef`, `stream`, `status`, `activeDispatcherThreadId`, `tasks`, `decisions`, `notifications`, `commands` and `outbox`. `leadLink` can be empty. All of these are strings written by other agents and are untrusted input for a page and for Markdown.
- A task entry has no title. The title is `taskMeta.taskTitle` in the Worker worktree's `t3-workflow-state.json` or in the frozen launch command. The task ID is a slug. The branch is in the flow record, and the PR URL is in the workflow state, the flow record or a notification.
- One Coordinator (group) can have several open tasks, and one repository can have several active Coordinators.

### Decisions
- A decision record has `options`, `recommendation`, `createdAt`, `taskId`, `originKind`, `pauseKind` and `notificationId`. The question itself is only in `notifications[notificationId].summary`.
- By contract, these agent-to-agent texts are English, long (often 500 to 1500 characters, several paragraphs) and technical. In the observed records about half are English and the rest contain Chinese. They hold branch names, commit SHAs, rule IDs and commands. The Hub process has no model and cannot translate or simplify them. The agent that launches the Hub can.
- **Stale open decisions are common.** In the observed repositories, 27 of the 28 decisions with status `open` belong to a task whose cleanup is already settled. The user answered them long ago, but the record was never closed. A list built from `status == "open"` alone would be almost entirely wrong.

## Functional requirements

### R1. Discovery
- R1.1 The launcher accepts workspace roots as private JSON on stdin or from a file, in a documented shape that an agent can produce from `t3_project_list` without copying unrelated project fields. It also accepts the raw `t3_project_list` result if the design finds this simpler and safe. With no input it scans the current repository.
- R1.2 Input is untrusted. Bound its size and count, accept absolute paths only, and never pass a path to a shell or let it be read as an option.
- R1.3 Linked worktrees and repeated roots of one repository give one entry. A folder outside Git, a missing folder and a repository without groups are normal and cause no warning. A repository or record that exists but cannot be read causes a calm partial notice and never hides the others.
- R1.4 One slow or broken repository must not block the page. The design sets time limits for Git, a total limit for one scan, and the behavior when the limit is reached. It also defines what concurrent `GET /api/state` requests do.
- R1.5 The set of roots is fixed at launch. A refresh reads only those roots again.

### R2. Read-only guarantee
- R2.1 No code path of the Hub creates, changes, renames, deletes or changes the mode of any file in a repository, its Git directory or the user's group state. This includes lock files, `__pycache__`, Git index refresh and directories. It takes no lock that a writer could wait for.
- R2.2 A test proves R2.1 with a before-and-after snapshot of whole repositories, including Git directories, for each CLI mode and for several refreshes.
- R2.3 The server has no useful write endpoint. `POST /api/action` is refused for every body.
- R2.4 A record that changes during a scan never crashes the scan. Records are replaced atomically by their writers, so one read sees one version.

### R3. "待你答复"
- R3.1 It lists the decisions that still need the user, sorted by the longest wait first. The design defines the exact rule from fields on disk, covers the stale records described above, and says for each excluded class why it cannot be a real pending question. When the evidence is unclear, the decision is shown.
- R3.2 The question and the one-line recommendation are plain Simplified Chinese in the default view. The design defines where this text comes from, how it is bound to the exact decision so that a text can never appear on another or changed decision, and what the user sees for a decision that appeared after launch and has no Chinese text yet. The original text is never lost and is never presented as if it were the plain-language question.
- R3.3 Each item opens its Coordinator and offers "复制链接". An item without a usable link still shows the question and explains calmly how to reach the Coordinator.
- R3.4 Zero pending decisions gives the approved calm empty state. If some records could not be read, the empty state must not claim that everything is handled.

### R4. "整体进度"
- R4.1 One row for each active Coordinator, with the approved states: abnormal, waiting for the user, running and idle. The design defines the state rule, the order, the task that represents a Coordinator with several open tasks, and how the other open tasks stay visible without a fourth row element.
- R4.2 Only a condition that a user should act on or know about is abnormal. A normal short gap between two workflow steps is not. The design maps every existing drift code, and an unknown code has a defined result. Every shown condition has a plain Chinese sentence.
- R4.3 The stage track shows the current stage 1 to 3 of a three-stage task. The design defines what other task kinds show.
- R4.4 The detail sheet shows the branch, the PR link if any, the Dispatcher state in plain Chinese and the actions. Only `https` PR links on a host that the design allows, and `t3-thread` links in the exact known form, become links. Everything else is text.
- R4.5 Closed groups are not shown. Idle Coordinators are folded.

### R5. Panel behavior
- R5.1 The page matches the approved mockup in both themes: tokens, spacing, type sizes, controls, pips, tracks, dividers, sheet, toast, error state, focus rings, reduced motion and both narrow layouts. The preview switcher is absent.
- R5.2 The page has loading, partial, empty, error and offline states. A failed refresh keeps the last good data and says so. A response that arrives late never replaces a newer one. The refresh button cannot start overlapping requests.
- R5.3 Refresh keeps the active lens, the open sheet, the idle fold and keyboard focus when the item still exists.
- R5.4 The keyboard and screen reader behavior of the mockup is kept: tabs with arrow keys, `aria-expanded`, a live region for the toast, and labels on icon buttons and tracks.
- R5.5 "复制链接" reports success only after the copy succeeded. If the clipboard is not available, the page shows the link as selectable text.

### R6. Chinese Markdown digest
- R6.1 One CLI mode prints a concise Simplified Chinese digest from the same view model as the panel: pending decisions first, then progress, idle Coordinators as one count, and a partial notice when needed. The invoking agent prints it unchanged.
- R6.2 It uses native `t3-thread://` links. Record text cannot break the Markdown structure, add links, images or HTML, or mention anyone.
- R6.3 It has a documented length limit, says how many items were left out, and never prints a token or a local path.

### R7. Integration
- R7.1 `SKILL.md` is short and describes: list projects, prepare the input, print the digest, open the panel with `preview_open`, and the fallback. It says that the Hub never changes anything.
- R7.2 `install-skills.sh` lists the skill and every new runtime file, and `test_install.py` covers them. Both READMEs, the repository map in `CLAUDE.md` if a new test command is needed, and the Coordinator pointer are updated.
- R7.3 The existing panels, `sidebar`, `groups` and `drift` keep their behavior. A shared reader may be moved or extended only if its present callers keep the same results.

## Retained, new and retired behavior
- New: the Hub panel, the digest, the skill and their tests.
- Retained: all group, flow, drift, sidebar, panel and install behavior. Covered by the existing suites.
- Changed: none.
- Retired: none.

## Constraints
- Python standard library and plain JavaScript without a build step. macOS bash 3.2 for the installer. A production source file stays at or below 500 lines unless a reason is stated.
- Tests and committed files use invented repository names and no private paths.
- Each new Python module can run with `python3 -I -B`, like the existing panel servers.

## Acceptance criteria
From the launch command, to be proven on the final HEAD:
1. Read-only cross-repo Coordinator Hub module & CLI (`scripts/t3-coordinator-hub.py`) scans provided local workspace roots' `.git/t3-project-groups-v1/` safely (never writing/locking for write), gracefully handles unreadable/corrupt groups, serves GET /api/state via `webpanel/loopback.py` (`--t3-preview` environment-port + `open-external` fallback), and emits a concise Chinese native Markdown digest for iOS chat reading.
2. Frontend (`index.html`, `style.css`, `app.js`) faithfully matches approved Round 2 Option A Kenotex Chapter Three light/dark design, enforces strict `default-src 'self'` CSP (zero inline scripts/styles/handlers, textContent-only DOM, safe link handling), removes mockup preview strip, and passes Node web unit tests.
3. New skill `skills/t3-coordinator-hub/SKILL.md` is registered in `install-skills.sh`, `README.md`, `README_CN.md`, and `t3-branch-coordinator/SKILL.md`, with all new Python/JS tests and existing webpanel/groups/install suites passing on final HEAD.

Observable checks that elaborate the above:
- A1 Discovery: several repositories, two roots of one repository, a non-Git folder, a missing folder, a repository without groups, no input, and malformed or oversized input.
- A2 Damage: one corrupt group beside a healthy one, a corrupt flow record, unsafe permissions, a missing worktree and a Git timeout. Each gives the healthy data and one calm notice.
- A3 Read-only: the byte, mode and name snapshot of R2.2 is unchanged, also while a writer updates a group during the scan.
- A4 Pending rule: a real pending decision, a stale one on a settled task, a dispatcher gate, a decision without a task, one with an unknown status, and the sort order.
- A5 Chinese text: matching text is shown, text for another or a changed decision is not, and a new decision after a refresh has the defined fallback.
- A6 Progress: each state, the order, several open tasks, a closed group, every drift code and an unknown one.
- A7 Server: Host, Origin and token checks, the refused POST, and the refresh that shows a changed record without a restart.
- A8 Launch: `--t3-preview` prints one line with the environment-port target, and that line given to `open-external` opens the same service.
- A9 Page: static checks for inline script, style, handlers and `innerHTML`, hostile text and links in every field, refresh order, failed refresh, copy failure, and state kept over a refresh.
- A10 Digest: hostile Markdown, length limit, empty, partial and normal output.
- A11 Visual comparison with the approved mockup in light and dark at desktop and both narrow widths, using sample data.
- A12 The deep-link result of locked decision 5 is recorded with evidence, and the skill text matches it.

## Open technical questions for the design
1. Reuse `sidebar/records.py` as it is, move the shared reader to a neutral place, or read separately. Consider the frozen command checks it runs, its fail-closed purpose and the parallel `coordinator-cleanup-skill` branch, which may also use it.
2. The source and binding of the Chinese text (R3.2), including how the agent learns which decisions need text before the panel opens, and the cost for the agent.
3. The rule for pending decisions (R3.1) and for the abnormal state (R4.2).
4. Time limits and concurrency of a scan (R1.4).
