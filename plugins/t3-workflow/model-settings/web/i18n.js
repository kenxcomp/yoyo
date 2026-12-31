// Match the first supported browser preference. All Chinese variants share one translation.
export function panelLanguage(languages, fallback) {
  for (const tag of languages?.length ? languages : [fallback]) {
    const code = tag?.toLowerCase().split('-')[0];
    if (code === 'zh') return 'zh-CN';
    if (code === 'en') return 'en';
  }
  return 'en';
}

export function preferredLanguage(saved, languages, fallback) {
  if (saved === 'zh-CN' || saved === 'en') return saved;
  return panelLanguage(languages, fallback);
}

export function messages(language) {
  const pick = (zh, en) => language === 'zh-CN' ? zh : en;
  const plural = (n, word) => n + ' ' + word + (n === 1 ? '' : 's');
  const reviewRounds = pick('首轮与重新审视，1–8 个不同模型', 'First round and reassessments, 1–8 distinct models');
  return {
    stages: [
      ['coord', pick('统筹与交接', 'Coordination'), [
        ['DISPATCHER', pick('后台调度器', 'Background dispatcher'), pick('后台纯净执行与状态机调度', 'Background workflow dispatcher')],
        ['HOST', pick('任务主持', 'Task host'), pick('统筹派发的任务卡', 'Runs assigned tasks')],
        ['HANDOFF', pick('外部交接', 'Handoff'), pick('仅用于新建主线程', 'New threads only')]
      ]],
      ['visual', pick('界面设计', 'UI design'), [
        ['UI_A', pick('设计师 A', 'Designer A'), pick('第一份界面方案', 'First UI proposal')],
        ['UI_B', pick('设计师 B', 'Designer B'), pick('第二份界面方案', 'Second UI proposal')]
      ]],
      ['plan', pick('规划与评审', 'Plan & review'), [
        ['DESIGNERS', pick('独立设计', 'Independent designers'),
          pick('三位设计师分别提案，需选 3 个不同模型', 'Choose 3 distinct models for independent proposals'), 3],
        ['JUDGE', pick('盲审裁判', 'Blind judge'), pick('匿名评选设计方案', 'Evaluates anonymous proposals')],
        ['PLAN_REVIEWER', pick('常规评审', 'Plan reviewer'), pick('增量轮与确认轮', 'Follow-ups and confirmation')],
        ['PLAN_COUNCIL', pick('方案联合评审', 'Plan review council'), reviewRounds, 8]
      ]],
      ['tdd', pick('对抗开发', 'Red/Blue TDD'), [
        ['BLUE', pick('实现方 · Blue', 'Blue · Implementation'), pick('编写业务代码', 'Writes application code')],
        ['RED', pick('测试方 · Red', 'Red · Testing'), pick('独立编写测试', 'Writes tests independently')],
        ['RED_LOGIC', pick('复杂逻辑测试', 'Complex logic tests'), pick('并发、类型等复杂场景', 'Concurrency, types and edge cases')],
        ['ARBITER', pick('仲裁者', 'Arbiter'), pick('处理实现与测试的分歧', 'Resolves disagreements between Blue and Red')]
      ]],
      ['review', pick('代码审查', 'Code review'), [
        ['CR_REVIEWER', pick('常规审查', 'Code reviewer'), pick('增量轮与最终确认', 'Follow-ups and final confirmation')],
        ['CR_COUNCIL', pick('代码联合审查', 'Code review council'), reviewRounds, 8]
      ]]
    ],
    scopes: {
      global: pick('全局默认', 'Global'),
      project: pick('当前项目', 'Project'),
      thread: pick('统筹线程', 'Thread'),
      task: pick('本次任务', 'This task')
    },
    descriptions: {
      global: pick('适用于所有项目，更具体的范围可以覆盖这里的设置。', 'Applies to all projects unless overridden.'),
      project: pick('仅应用于这个项目及其工作树。', 'Applies to this project and its worktrees.'),
      thread: pick('仅应用于此统筹线程派发的任务。', 'Applies to tasks assigned by this coordinator thread.'),
      task: pick('仅应用于这一项任务及其重试。', 'Applies only to this task and its retries.')
    },
    short: {
      global: pick('所有项目', 'All projects'),
      project: pick('本项目与工作树', 'Includes worktrees'),
      thread: pick('此统筹线程', 'Coordinator thread'),
      task: pick('这一项任务', 'One task and its retries')
    },

    title: pick('模型设置', 'Model settings'),
    skip: pick('跳到角色配置', 'Skip to role settings'),
    reload: pick('重新读取配置', 'Reload settings'),
    discard: pick('撤销更改', 'Discard'),
    save: pick('保存更改', 'Save changes'),
    loading: pick('正在读取本机模型配置…', 'Loading local model settings…'),
    scope: pick('生效范围', 'Scope'),
    priorityHint: pick('范围越具体，优先级越高', 'More specific settings take priority.'),
    workflow: pick('工作流阶段', 'Workflow stages'),
    presets: pick('模型预设', 'Model presets'),
    deletePreset: pick('删除所选预设', 'Delete selected preset'),
    saveAs: pick('另存为预设', 'Save as preset'),
    presetHint: pick('选中预设即可预览整套配置，确认后点「保存更改」才会写入当前范围。',
      'Preview a preset. Save changes to apply it to this scope.'),
    priority: pick('生效顺序 · 后者优先', 'Priority · lowest to highest'),
    applies: pick('保存后从', 'Changes apply to the '),
    nextBatch: pick('下一批新派发的 Agent', 'next batch of agents'),
    appliesEnd: pick(' 开始生效。', '.'),
    active: pick('运行中的 Agent 和同一批内的派发保持原配置。', 'Active agents and retries keep the current batch settings.'),
    explicit: pick('派发时明确指定的角色优先于这里的设置。', 'Explicit model choices at launch take priority.'),
    legend: pick('来源图例', 'Settings sources'),
    source: pick('来源', 'Source'),
    setHere: pick('本层指定', 'Set here'),
    inherited: pick('继承上层', 'Inherited'),
    repo: pick('仓库配置', 'Repository'),
    base: pick('默认配置', 'Default'),
    unsaved: pick('未保存', 'Unsaved'),
    presetDetails: pick('将当前显示的全部 15 个角色及其推理强度保存为一套本机预设，包含尚未保存的更改。',
      'Save all 15 roles and their reasoning effort settings as a local preset, including unsaved changes.'),
    presetName: pick('预设名称', 'Preset name'),
    example: pick('例如：日常开发', 'Daily development'),
    cancel: pick('取消', 'Cancel'),
    savePreset: pick('保存预设', 'Save preset'),

    retry: pick('重新读取', 'Reload'),
    close: pick('关闭', 'Close'),
    conflict: pick('设置已在别处更改，请刷新后重试。', 'Settings changed elsewhere. Reload and try again.'),
    tryAgain: pick('请重新读取配置后再试。', 'Reload the settings and try again.'),
    unavailable: pick('无法读取配置。请重新加载，或在 T3 中重新打开模型设置。',
      'Could not load settings. Reload or reopen model settings in T3 Code.'),
    offline: pick('无法连接本机服务，请在 T3 中重新打开模型设置。',
      'Cannot reach the local service. Reopen model settings in T3 Code.'),
    catalog: n => pick(n + ' 个可用模型', plural(n, 'model') + ' available'),
    saved: scope => pick('已保存到「' + scope + '」。从下一批新派发的 Agent 开始生效。',
      'Saved to “' + scope + '”. Changes apply to the next batch of agents.'),
    deleted: pick('已删除预设，现有配置保持不变。', 'Preset deleted. Current settings are unchanged.'),
    presetSaved: name => pick('预设「' + name + '」已保存到本机。', 'Saved “' + name + '” on this device.'),
    plugin: pick('插件默认', 'Plugin default'),
    builtin: pick('内置默认', 'Built-in default'),
    from: scope => pick('继承 · ', 'Inherited · ') + scope,
    requiredIds: pick('统筹线程和任务标识', 'a coordinator thread ID and task ID'),
    requires: item => pick('打开面板时需指定' + item, 'Open the panel with ' + item + ' to enable this scope.'),
    missing: pick('未指定', 'N/A'),
    count: n => pick(n + ' 项', String(n)),
    dispatch: pick('派发时指定', 'Set at dispatch'),
    editing: pick('正在编辑 · L', 'Editing · L'),
    allProjects: pick('适用于本机全部项目', 'All projects on this device'),
    choosePreset: pick('选择预设…', 'Select a preset…'),
    emptyPresets: pick('暂无预设', 'No presets yet'),
    pending: n => pick(n + ' 个角色待保存', plural(n, 'role') + ' changed'),
    synced: pick('已同步', 'Synced'),
    invalid: n => pick(n + ' 处指定的模型不可用或重复，请调整标红项。', 'Check the ' + plural(n, 'highlighted selection') + '.'),
    next: pick('保存后从下一批新派发的 Agent 开始生效。', 'Changes apply to the next batch of agents.'),
    clean: pick('没有未保存的更改。', 'No unsaved changes.'),
    fixPreset: pick('预设包含全部角色，请先修复不可用或重复的模型。', 'Resolve unavailable or duplicate selections before saving all roles.'),
    preview: (name, scope) => pick('正在预览预设「' + name + '」。保存会把预设中的角色固定到「' + scope + '」，撤销可恢复原配置。',
      'Previewing “' + name + '”. Save to set all roles for “' + scope + '” or discard to restore your settings.'),
    roles: n => pick(n + ' 个角色', plural(n, 'role')),
    overrides: n => pick(n + ' 项本层指定', plural(n, 'override')),

    member: pick('成员 ', 'Member '),
    modelLabel: name => pick(name + '模型', name + ' model'),
    effortLabel: name => pick(name + '推理强度', name + ' reasoning effort'),
    chooseModel: pick('请选择模型', 'Select a model'),
    defaultEffort: pick('默认', 'Default'),
    choose: pick('请选择', 'Select'),
    noModel: pick('模型不可用', 'Model unavailable'),
    duplicate: pick('模型重复', 'Duplicate model'),
    noEffort: pick('强度不可用', 'Reasoning effort unavailable'),
    unset: pick('未设置', 'Not set'),
    effort: pick('推理强度', 'Reasoning effort'),
    remove: name => pick('移除', 'Remove ') + name,
    minimum: pick('至少保留 1 个模型', 'Keep at least one model'),
    removeMember: pick('移除此成员', 'Remove this member'),
    reselect: pick('，请重新选择', '. Choose another option.'),
    inheritedIssue: pick('，来自上层配置', ' (inherited)'),
    reset: pick('恢复继承', 'Reset'),
    resetHint: pick('移除本层指定，恢复使用上层配置', 'Remove this override and inherit the previous setting'),
    resetLabel: role => pick(role + '恢复继承', 'Reset ' + role + ' to inherited settings'),
    add: pick('添加模型', 'Add model'),
    noMore: pick('没有可添加的模型', 'No more models available'),
    addLabel: (role, n) => pick(role + '添加模型（' + n + '/8）', 'Add model to ' + role + ' (' + n + '/8)'),
    current: pick(' · 当前 ', ' · '),
    discardPrompt: pick('放弃当前未保存的更改？', 'Discard unsaved changes?'),
    deletePrompt: name => pick('删除预设「' + name + '」并退出预览？未保存的预览调整会丢失，已保存的配置保持不变。',
      'Delete “' + name + '” and exit preview? Unsaved edits will be lost. Saved settings will stay the same.'),
    enterName: pick('请输入预设名称。', 'Enter a preset name.'),
    overwritePrompt: name => pick('覆盖已有预设「' + name + '」？', 'Replace the existing preset “' + name + '”?'),

    uiModeTitle: pick('UI 设计方式', 'UI design mode'),
    uiModeDesc: pick('需求存在待定视觉或交互方案时，统筹采用的出图方式（按范围继承，点击即保存）。',
      'How the coordinator handles unresolved visual or interaction choices (scoped inheritance, saves immediately).'),
    uiModeDualTitle: pick('双模型并行对比', 'Dual-model comparison'),
    uiModeDualTag: pick('默认', 'Default'),
    uiModeDualDesc: pick('在 T3 内并行派发设计师 A 和 B 生成两份 HTML 原型，盲选或融合定稿。',
      'Launch Designer A and B in parallel inside T3 for two HTML mockups, then pick or merge.'),
    uiModeExtTitle: pick('外部 Harness 设计 + $t3-handoff 交接', 'External harness + $t3-handoff'),
    uiModeExtTag: pick('提示词交接', 'Prompt + handoff'),
    uiModeExtDesc: pick('统筹不派发双模型，而是生成完整可复制的 UI 设计提示词（含代码上下文、已拍板决策与回传命令），在外部 Harness 定稿后经 $t3-handoff 交回统筹。',
      'Coordinator skips dual models and outputs a copyable UI design prompt (code context, locked decisions & return command) to design in another harness and return via $t3-handoff.'),
    uiModeExtActiveNote: pick('已启用外部 Harness 模式：遇到待定 UI 时统筹会暂停并输出可复制提示词，等待外部设计定稿后经 $t3-handoff（UI_SIGN_OFF=completed）回传，核验产物后直接跳过双模型进入派卡。下方设计师 A / B 保留作备用或无人值守回退。',
      'External harness mode active: for unresolved UI choices, the coordinator pauses with a copyable design prompt and waits for $t3-handoff (UI_SIGN_OFF=completed), then verifies files and skips dual models. Designer A / B below stay available as fallback.'),
    uiPromptLabel: pick('外部设计附加提示词（可选）', 'Extra instructions for external UI prompt (optional)'),
    uiPromptPlaceholder: pick('例如：优先使用 Claude Desktop / Stitch，遵循项目现有设计令牌与深浅色模式，定稿后直接运行 $t3-handoff 回传…',
      'e.g. Design in Claude Desktop / Stitch following our design tokens and light/dark themes, then return via $t3-handoff…'),
    uiPromptSave: pick('保存提示词补充', 'Save prompt note'),
    uiPromptReset: pick('恢复继承', 'Reset'),
    uiPromptSaved: scope => pick('已保存「' + scope + '」的外部 UI 提示词补充。',
      'Saved external UI prompt note for “' + scope + '”.'),
    uiPromptResetDone: scope => pick('已清除「' + scope + '」的外部 UI 提示词补充，恢复继承。',
      'Reset external UI prompt note for “' + scope + '” to inherited setting.'),
    uiModeSaved: (scope, mode) => pick('已将「' + scope + '」的 UI 设计方式设为「' + mode + '」。',
      'Set UI design mode for “' + scope + '” to “' + mode + '”.'),
    uiModeReset: scope => pick('已清除「' + scope + '」的 UI 设计方式覆盖，恢复继承。',
      'Reset UI design mode for “' + scope + '” to inherited setting.'),
    cleanupTitle: pick('清理时删除的目标', 'Cleanup targets'),
    cleanupIntro: pick('决定任务收尾或统筹退役后，还可以删除哪些目标。未通过合并、占用和文件检查的目标始终保留。',
      'Choose what may also be deleted after a task cleanup or a coordinator retirement. A target that fails the merge, usage or file checks always stays.'),
    cleanupProfiles: {
      taskCleanup: [pick('任务收尾', 'Task cleanup'),
        pick('任务合并并收尾之后。', 'After a merged task is cleaned up.')],
      coordinatorCleanup: [pick('统筹退役', 'Coordinator retirement'),
        pick('退役统筹线程时，用于其全部 Worker。完整的 Dry-Run 和确认码始终需要。',
          'For all Workers of a coordinator that retires. The complete Dry-Run and its code are always required.')]
    },
    cleanupFlags: {
      worktree: [pick('工作树', 'Worktree'),
        pick('删除任务的工作树目录。', 'Delete the worktree folder of the task.')],
      localBranch: [pick('本地分支', 'Local branch'),
        pick('工作树删除后，删除本地任务分支。', 'Delete the local task branch once its worktree is gone.')],
      remoteBranch: [pick('远程分支', 'Remote branch'),
        pick('删除 origin 上的任务分支。', 'Delete the task branch on origin.')],
      dontAskAgain: [pick('不再询问', 'Do not ask again'),
        pick('直接采用以上选择。未勾选时，每次收尾都会先询问，并预填这里的值。',
          'Use the choices above without asking. Otherwise each cleanup asks first and starts from these values.')]
    },
    cleanupUnset: pick('未设置', 'Not set'),
    cleanupInvalid: pick('已存的值无效', 'Invalid entry'),
    cleanupInvalidNote: pick('已存的值无效，因此不会自动删除任何目标，每次都会询问。请重新保存或清除。',
      'The stored entry is invalid, so nothing is selected automatically and each cleanup asks. Save it again or clear it.'),
    cleanupDamaged: pick('策略文件已损坏，无法读取或保存清理偏好。', 'The strategy file is damaged. Cleanup preferences cannot be read or saved.'),
    cleanupReadOnly: pick('清理偏好只能在「全局默认」或「当前项目」中修改，这里显示生效的值。',
      'Change cleanup preferences under Global or Project. This view shows the values in effect.'),
    cleanupNoProject: pick('此目录不是 Git 仓库，只能设置全局的清理偏好。',
      'This folder is no Git repository. Only the global cleanup preferences are available.'),
    cleanupSave: scope => pick('保存到「' + scope + '」', 'Save to “' + scope + '”'),
    cleanupSaveLabel: (name, scope) => pick('将「' + name + '」的清理目标保存到「' + scope + '」',
      'Save the ' + name + ' targets to “' + scope + '”'),
    cleanupReset: pick('清除本层设置', 'Clear'),
    cleanupResetHint: scope => pick('只清除「' + scope + '」中的设置，其他范围保持不变。',
      'Clears the entry of “' + scope + '” only. Other scopes stay as they are.'),
    cleanupResetLabel: (name, scope) => pick('清除「' + name + '」在「' + scope + '」中的清理目标',
      'Clear the ' + name + ' targets of “' + scope + '”'),
    cleanupResetPrompt: (name, scope) => pick('清除「' + name + '」在「' + scope + '」中的清理目标？',
      'Clear the ' + name + ' targets of “' + scope + '”?'),
    cleanupSaved: (name, scope) => pick('「' + name + '」的清理目标已保存到「' + scope + '」，用于之后的收尾。',
      'Saved the ' + name + ' targets to “' + scope + '”. Later cleanups use them.'),
    cleanupResetDone: (name, scope) => pick('已清除「' + name + '」在「' + scope + '」中的清理目标。',
      'Cleared the ' + name + ' targets of “' + scope + '”.'),
    uiFallbackTag: pick('备用（双模型 / 回退用）', 'Fallback (dual-model)'),
    uiPromptCounter: (n, max) => `${n} / ${max}`
  };
}

export function localizeDocument(language) {
  const text = messages(language);
  document.documentElement.lang = language;
  document.title = text.title + ' · T3 Workflow';
  for (const el of document.querySelectorAll('[data-text]')) {
    el.textContent = text[el.dataset.text];
  }
  for (const el of document.querySelectorAll('[data-icon-label]')) {
    el.title = text[el.dataset.iconLabel];
    el.setAttribute('aria-label', el.title);
  }
  document.querySelector('.legend').setAttribute('aria-label', text.legend);
  document.querySelector('#name').placeholder = text.example;
  return text;
}
