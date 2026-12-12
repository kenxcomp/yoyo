---
name: t3-model-settings
description: Open the independent local T3 Workflow model settings web panel. Choose providers, models and reasoning effort by role for one task, coordinator thread, project or all projects. Manage reusable presets. 用于打开模型设置、调整工作流模型或保存模型预设。
---

# T3 Workflow model settings

Use the real directory of this SKILL.md (resolve symlinks) and set `PANEL=<real-skill-dir>/../../model-settings/panel.py`. Requires Python 3.9+ on the local T3 host.

1. Use this thread's live `orchestrator_capabilities` result (once per thread). If the host supports search and omits a requested model, merge its live listing by provider and model ID. Use the structured object with `providers`, including exact IDs, option enums and capability flags. Never invent entries. If unavailable, explain that the panel needs T3 Code's model catalogue. For ACP use the coordinator's normal ACP tool transport.
2. Use the user's project root and actual coordinator ID (otherwise current thread ID). When editing an existing task, supply `--workflow "$STATE_FILE"` to recover the original scope across worktrees and stages. For an upcoming task reuse its unique request ID or allocate one UUID, retain it for that task only. No branch/title matching. Task scope requires both IDs. For a new task pass both explicitly. For an existing card omit conflicting IDs and use the scope stored on that card. Select the requested scope, defaulting to project. If an old task predates scope tracking, use the original panel task ID when available and preserve only explicit task choices. Supply the catalogue via stdin or a private temporary file outside the checkout. Do not include credentials or unrelated tool output.
3. Open locally, supplying the actual IDs. Remove the temporary file afterwards. The launcher returns immediately and the loopback service exits after 30 idle minutes. On a remote host or if asked for a link only use `--no-browser`. Never publish the private link externally.

```bash
python3 "$PANEL" open --repo "$REPO_ROOT" --thread "$COORDINATOR_THREAD_ID" \
  --task "$MODEL_TASK_ID" --scope project --capabilities "$CAPS_JSON"
```

4. Confirm the panel is available. The user commits changes in the UI. Do not start work, change the running thread model or rewrite native plugin files merely for opening the panel. On subsequent dispatch in this conversation use the same IDs with `batch` as described in the coordinator skill. Use the task ID only for the chosen task, including its retries. For direct planning, review or handoff pass `T3_MODEL_THREAD` and `T3_MODEL_TASK` with the command. For other tasks use new IDs. Saves affect the next new batch, including later stages of existing tasks. Running agents, same-batch retries and explicit user pins keep their assignments.

The panel reads the catalogue captured at launch. Reopen with refreshed capabilities after a provider change. Native planning/review setup and provider approval still apply. The UI's reset arrow restores inheritance for a single role; saving an empty scope removes its selections.
