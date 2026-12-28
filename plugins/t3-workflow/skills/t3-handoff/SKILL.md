---
name: t3-handoff
description: Hand off finalized UI designs (HTML/Markdown/images) or product/technical specs from an external local agent (Claude Desktop Code/Cowork, Claude Code CLI, Codex, etc.) into T3 Code's $t3-branch-coordinator workflow. Packages artifacts outside the business git repo (~/.t3/scratch/handoffs/), routes smartly to an existing active branch coordinator or starts a new top-level T3 thread via `t3` CLI (stdin `-`, never `--wait`), and marks `UI_SIGN_OFF=completed` so T3 skips redundant dual-model UI mockups.
---

# T3 Design & Plan Handoff (`t3-handoff`)

Use this skill when the user has finalized a UI visual design (HTML mockup, spec Markdown, screenshots) or product/feature plan inside an external agent (such as **Claude Desktop Code / Cowork**, **Claude Code**, or **Codex**) and wants to hand it off to **T3 Code** (`$t3-branch-coordinator`) for governed 3-stage task-card implementation — without copying huge HTML blocks manually or re-running T3 Code's dual-model UI mockup step.

> **Helper Script**: resolve `PLUGIN_ROOT` via `../../` from this `SKILL.md`'s real path (`HANDOFF_SH="$PLUGIN_ROOT/scripts/t3-handoff.sh"`). Always invoke `bash "$HANDOFF_SH"` instead of hand-crafting `t3 thread` shell escapes.

## Core Invariants

1. **Zero Business-Repo Pollution**: finalized scratch artifacts (HTML/MD/images) MUST live outside the target Git working tree under `~/.t3/scratch/handoffs/<YYYYMMDD-HHMMSS>-<slug>/` (`--copy-artifact` copies them there automatically and writes `MANIFEST.json`). NEVER drop handoff files inside the project repo.
2. **Never Block (`--wait` Forbidden)**: NEVER pass `--wait` to `t3 thread start` or `t3 thread send` — return immediately with the created/target `THREAD_ID` and `THREAD_LINK`.
3. **Always Stdin (`-`) & English Agent Handoff**: always deliver payloads via stdin (`-`) via `t3-handoff.sh` so long Markdown, UTF-8 text, and quotes never break shell escaping. Author the handoff payload (`--title`, `--summary`/`--summary-file`, `--decisions`, `--non-goals`) in **English** so agent-to-agent alignment into `$t3-branch-coordinator` stays consistent (keep exact product copy or verbatim user quotes if needed; report the Step 3 receipt back to the human user in the user's language).
4. **Prevent Dual Coordinators**: when `--target-branch` (and optional `--stream`) is specified (and neither `--thread-id` nor `--new-thread` is given), `t3-handoff.sh` canonicalizes `(targetRef, stream)` via `t3-flow.py group canonicalize` (matching `group bootstrap` — omitted `--stream` targets ONLY the default unnamed slot, while `--stream <SLUG>` requires `--target-branch` and targets that exact named slot) and resolves active bound groups plus unbound pending windows carrying the trailing canonical marker `[stream:<refDigest12>#<stream>]`:
   - **1 matching active coordinator** → sends into that existing thread (`t3 thread send <threadId> --json -`, queued cleanly if busy).
   - **>1 matching active coordinators** (e.g. multiple unbound pending windows for the same slot) → fails closed and lists candidates; ask the user or pass `--thread-id <ID>` / `--new-thread`.
   - **0 matching coordinators** (or `--new-thread`) → starts a new top-level thread (`t3 thread start ... --json -`) whose first line invokes `$t3-branch-coordinator`.
5. **External UI Sign-Off (`UI_SIGN_OFF=completed`)**: set `--ui-sign-off completed` **ONLY** when the user has explicitly approved the visual design in this session. `$t3-branch-coordinator` will inspect the referenced artifact files and **skip Step 2a dual-model UI mockups**, passing the approved file, or the folder that holds all approved files, into the task card.

## Execution Steps

### Step 1 — Verify Inputs & T3 Reachability
Confirm with the user (or extract from current conversation context):
- Target project directory (`<PROJECT_PATH>`, e.g. `/Users/kennethx/Repo/kenxcomp/kenotex`)
- Target branch (`<TARGET_BRANCH>`, optional — e.g. `release/1.6.0` or new branch name)
- Finalized artifact file path(s) (HTML / Markdown / PNG) & whether visual design is already approved (`--ui-sign-off completed` vs `pending` vs `none`)
- Concise summary of confirmed product/interaction decisions and Non-goals

Probe host `t3` CLI + T3 server reachability (optional quick check):
```bash
bash "$HANDOFF_SH" probe --project "<PROJECT_PATH>" [--target-branch "<TARGET_BRANCH>"]
```
- If unreachable: report the exact error and guide the user to start `/Applications/T3 Code (Beta).app` (or check `t3 service status` / `t3 up`).
- If running inside a sandboxed VM without host `t3` CLI access (e.g. Claude Desktop Cowork VM): save the finalized artifacts to the user's shared/mounted folder, run with `--dry-run` (or print the exact one-line `bash "$HANDOFF_SH" dispatch ...` command) so the user can run it in one click on the Mac host or switch to Claude Desktop's **Code** tab.

### Step 2 — Package & Dispatch in One Command
Write the concise handoff brief to a temp file (or pass `--summary`), copy finalized artifacts into `~/.t3/scratch/handoffs/` via `--copy-artifact` (or reference already-durable outside-repo paths via `--artifact`), and dispatch:

```bash
bash "$HANDOFF_SH" dispatch \
  --project "<PROJECT_PATH>" \
  --target-branch "<TARGET_BRANCH>" \
  --title "<Concise English task title>" \
  --source "Claude App" \
  --ui-sign-off completed \
  --slug "<short-slug>" \
  --copy-artifact "/abs/path/to/final-design.html" \
  --copy-artifact "/abs/path/to/design-spec.md" \
  --summary-file "/tmp/handoff-summary.md" \
  --decisions "<Confirmed core product & interaction decisions in English>" \
  --non-goals "<Explicit non-goals in English>" \
  --open-app
```

Useful optional flags:
- `--stream <SLUG>`: target a specific logical stream on `--target-branch` (requires `--target-branch`; e.g. `--target-branch main --stream v1.6.1`). Omitting `--stream` targets the default unnamed slot on `--target-branch`.
- `--thread-id <ID>`: force sending to a specific existing T3 thread.
- `--new-thread`: force starting a fresh top-level `$t3-branch-coordinator` thread even if another active thread matches `--target-branch`.
- `--provider <id> --model <slug> [--option k=v]`: override the new thread’s model for this invocation. Otherwise the script resolves the `HANDOFF` role saved via `/t3-model-settings` (Python 3), falling back to `antigravity/gemini-4-neon` with `thought_level=high` if unset. Pass the project **directory** for project settings, plus `T3_MODEL_THREAD` / `T3_MODEL_TASK` in the environment when targeting a specific saved scope. A standalone `--option` overrides only its matching saved option. Existing threads keep their model.
- `--worktree <baseRef> --branch <name>`: optionally bind the new thread directly to a git worktree.
- `--dry-run`: preview routing decision, exact `t3` command, and rendered payload without sending.

### Step 3 — Return Receipt to User
Report the structured receipt returned by `t3-handoff.sh` to the user in the **user's language**:
- **Routing mode**: `start` (new coordinator thread) or `send` (delivered to existing active coordinator thread)
- **T3 thread**: `THREAD_ID` and clickable `THREAD_LINK` (if present)
- **Handoff bundle location**: `HANDOFF_DIR` and artifact count (zero business-repo pollution)
- **UI sign-off flag**: `UI_SIGN_OFF` (when `completed`, note that the T3 coordinator will skip Step 2a dual-model UI mockups and proceed directly after verifying the finalized artifacts)
