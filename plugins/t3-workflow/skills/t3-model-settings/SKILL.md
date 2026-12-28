---
name: t3-model-settings
description: Open local model settings in T3 Code's built-in Browser. Choose providers, models and reasoning effort by role for one task, coordinator thread, project or all projects, and configure UI design mode (dual-model comparison vs external harness prompt + $t3-handoff). Manage recommendations, subscription confirmations, reusable presets, routing and local metrics. 在 T3 内置浏览器打开模型设置、切换 UI 设计方式（双模型对比或外部 Harness 提示词交接）、调整工作流策略、刷新模型推荐或保存模型预设。
---

# T3 Workflow model settings

Use the real directory of this SKILL.md (resolve symlinks) and set `PANEL=<real-skill-dir>/../../model-settings/panel.py`. Requires Python 3.9+ on the local T3 host.

## Prepare the panel

**Embedded view first.** Run `python3 -B <real-skill-dir>/../../scripts/t3-native-bridge.py capability`. Only when it prints `"mode": "embedded"`, pipe `{"version": 1, "threads": [{"threadId": "<current thread ID>", "projectId": null, "checkout": "<absolute checkout path>"}]}` once to the same script with `register-context`. On `registered`, point the user to **Models** in the embedded Yoyo view and open no panel. For every other mode or outcome, if the command is missing or fails, or if the user asks for the panel, do exactly what follows.

1. Use this thread's live `orchestrator_capabilities` result (once per thread). If the host supports search and omits a requested model, merge its live listing by provider and model ID. Use the structured object with `providers`, including exact IDs, option enums and capability flags. Never invent entries. If unavailable, explain that the panel needs T3 Code's model catalogue. For ACP use the coordinator's normal ACP tool transport.
2. **Project Group immutable scope resolution (`I-2`)**: before building `--thread` for a Project Group session, run read-only `python3 -B "$PLUGIN_ROOT/scripts/t3-flow.py" group board --lead "$CURRENT_THREAD_ID" --json` (or `--target "$TARGET_BRANCH" [--stream "$STREAM"] --json`):
   - If the current thread is a background Dispatcher (`activeDispatcherThreadId` or `retiredDispatchers[]`), **refuse all settings writes** and reply with the Main Window link (`leadLink`).
   - If a Project Group is found, pass its immutable **`groupScopeId` (`group-<groupId>`)** as `--thread` (this keeps thread-scope and task-scope preferences stable even after Main Window takeover). Fail closed if group lookup errors on a corrupt group file.
   - Only for ungrouped/legacy sessions use the actual coordinator ID (otherwise current thread ID).
   When editing an existing task, supply `--workflow "$STATE_FILE"` to recover the original scope across worktrees and stages. For an upcoming task reuse its unique request ID or allocate one UUID, retain it for that task only. No branch/title matching. Task scope requires both IDs. For a new task pass both explicitly. For an existing card omit conflicting IDs and use the scope stored on that card. Select the requested scope, defaulting to project. If an old task predates scope tracking, use the original panel task ID when available and preserve only explicit task choices. Supply the catalogue via stdin or a private temporary file outside the checkout. Do not include credentials or unrelated tool output.

3. Preserve exact model versions, supported role lists and the provider default when supplied. Enabled runnable T3 Code providers (`canRunChildTask: true` without explicit denial) are automatically treated as available by default; users can exclude metered/unsubscribed providers or confirm providers with explicit `access: "unknown"` as a local fallback in the panel. Pass explicit `access` only for verified facts (`subscribed`, `unsubscribed`, `unauthorized`, `temporary`). Omit unknown fields.
4. For an explicit refresh, reference configuration, or report, follow [model calibration](../../references/model-calibration.md). For ordinary opens, run `python3 "$PANEL" refresh-status --capabilities "$CAPS_JSON"` first (it returns `{autoCheck, due, status, research}` including `research.webConsent`, `research.needsConsent`, `research.silentAllowed`, `research.notifyOnRefresh`, `research.references[]`, and `research.excludedReferences[]`).
   - **First-time web consent**: before the very first online search (`webConsent == "unasked"`), ask the user for authorization once. If approved, persist `python3 "$PANEL" research set-consent granted` so all future automatic/manual web checks run silently without asking again. If declined, persist `denied` (or stay offline for this run). When `webConsent == "denied"`, never run automatic web checks; ask only if the user explicitly requests a manual refresh.
   - **Auto-refresh trigger & direct cache write**: if `autoCheck` and `due` are both true (and not instructed to stay offline), run the calibration procedure—silently when `webConsent == "granted"`, or after asking once when `unasked`. Once validated and previewed, directly `activate` the fresh evidence into the local recommendation cache (`~/.config/t3-workflow/recommendations/`) without an extra confirmation prompt (writing the cache never overwrites `Custom` or fixed choices; choosing whether to apply recommendations stays entirely with the user; report-only requests still stop at preview). Keep opening the panel if refresh fails.
   - **User-configured references**: honor `research.references[]` as primary benchmark/leaderboard sources and avoid using `research.excludedReferences[]` as primary ranking evidence. Users can manage preferences in the Web UI (**Web research & custom references**) or via `python3 "$PANEL" research ...`.
   - **Post-refresh notification (`notifyOnRefresh`)**: when `research.notifyOnRefresh` is `true` (default) — or whenever the user explicitly requested a manual refresh — notify the user with a concise summary of the latest findings/changes, the newly cached version hash, and every cited public reference (URL + date), explicitly showing results from configured `references[]` and noting any unreachable or missing reference. When `research.notifyOnRefresh` is `false`, skip proactive notification on silent background auto-checks. The panel's **Copy refresh request** button prepares a prompt carrying saved reference preferences for this conversation.

## Open in the current thread

Prefer T3 Code's Browser for a local interactive request. The agent owns the browser tools. The launcher starts one loopback service and returns private launch data. Keep this data in memory, out of chat, logs, commits and command arguments. Remove temporary catalogue files after launch. The service exits after 30 idle minutes.

1. For a link-only request or a remote host, use `open --no-browser` and skip browser automation. Explain that the link is local to the host. Only share the private link directly with the requester when requested. For an explicit system-browser request use plain `open`.
2. Otherwise check `preview_status` first. A missing tab is normal. If Browser access or `preview_open` is unavailable, use plain `open` locally. Do not change T3 settings. If available, capture the following command's stdout as a JSON object. For an existing task replace the two ID flags with `--workflow "$STATE_FILE"` as above. Use the same scope and catalogue flags in all modes.

```bash
python3 "$PANEL" open --t3-preview --repo "$REPO_ROOT" --thread "$COORDINATOR_THREAD_ID" \
  --task "$MODEL_TASK_ID" --scope project --capabilities "$CAPS_JSON"
```

3. Pass that object unchanged to `preview_open` in this thread. It requests a visible new tab without replacing the user's page. It holds an `environment-port` target whose `path` carries the access token. Keep the target complete, do not print it, and do not embed an iframe. The panel accepts `localhost` and `127.0.0.1` on its own port only.
4. On the returned tab, use `preview_wait_for` with selector `#editor:not([hidden]) #HOST0` and a 10-second timeout to confirm the settings loaded. Leave the working tab open for the user. Do not read or change their choices just to verify the panel.
5. If the preview cannot open or load, follow the host's browser retry policy. Check the returned tab before retrying to avoid duplicates. Close only a failed tab you created and still control. To fall back locally, pipe the **original launch JSON** via stdin to `python3 "$PANEL" open-external`. This reuses the same service. Never run a second `open` for fallback. Report the fallback or any failure. A launcher or configuration error needs to be reported directly.

## After opening

The user commits changes in the UI (15 configurable roles including `DISPATCHER`; `COORDINATOR` and `HANDOFF` remain advisory for recommendations). Do not start work, change the running thread model or rewrite native plugin files merely for opening the panel. Under PF1, task-scope `DISPATCHER` overrides take effect **only** on the next explicit background model re-selection (idle `t3_thread_configure` + `dispatcher.refresh`) or Dispatcher restart. On subsequent dispatch in this conversation use the same IDs (`groupScopeId` for grouped sessions) with `batch` as described in the coordinator/dispatcher skills. Use the task ID only for the chosen task, including its retries. For direct planning, review or handoff pass `T3_MODEL_THREAD` and `T3_MODEL_TASK` with the command. For other tasks use new IDs. Saves affect the next new batch, including later stages of existing tasks. Running agents, same-batch retries and explicit user pins keep their assignments.

Best Performance and Best Value preview a problem type and evidence version. Both optimize effort for value within each model. A grey candidate includes a reason. Apply replaces only roles with usable recommendations in the selected scope. Coordinator and handoff recommendations are advisory. The current batch keeps its receipt. Before a transport retry rerun batch with the original ID and fresh capabilities. A recommended route must still match its model version, subscription and authorizations. If it fails validation, pause without substituting another model. Following newly activated versions is opt-in and limited to applied roles. Otherwise choices stay fixed. Use Copy to Custom to edit before saving or creating a preset. Scope undo restores the previous fixed choices. Clearing a layer removes its undo history. Evidence rollback uses the separate calibration procedure.

Strategy saves (including **UI design mode** under Stage `02 UI design`: `dual-model` vs `external-handoff` + optional `uiDesignPrompt` extra instructions) are stored in `~/.config/t3-workflow/strategy.json` across the same four scopes (`global → project → thread → task`), independent of model saves. Users can toggle UI design mode directly in the Web UI or via CLI:
```bash
python3 -B "$PANEL" ui-design show --repo "$REPO_ROOT" [--thread "$GROUP_SCOPE_ID" --task "$MODEL_TASK_ID"]
python3 -B "$PANEL" ui-design set --scope project --repo "$REPO_ROOT" --mode external-handoff [--prompt "..."]
```
Auto enables shadow suggestions only. Set global local metrics under Global. Explicit environment overrides still apply.

The panel reads the catalogue captured at launch. Reopen with refreshed capabilities after a provider change. Native planning/review setup and provider approval still apply. The UI's reset arrow restores inheritance for a single role; saving an empty scope removes its selections.
