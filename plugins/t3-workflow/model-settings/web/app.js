'use strict';

const $ = selector => document.querySelector(selector);
const stages = [
  ['coord', '统筹与交接', [
    ['HOST', '任务主持', '统筹派发的任务卡'],
    ['HANDOFF', '外部交接', '仅用于新建主线程']
  ]],
  ['visual', '界面设计', [
    ['UI_A', '设计师 A', '第一份界面方案'],
    ['UI_B', '设计师 B', '第二份界面方案']
  ]],
  ['plan', '规划与评审', [
    ['DESIGNERS', '独立设计', '三位设计师分别提案，需选 3 个不同模型', 3],
    ['JUDGE', '盲审裁判', '匿名评选设计方案'],
    ['PLAN_REVIEWER', '常规评审', '增量轮与确认轮'],
    ['PLAN_COUNCIL', '方案联合评审', '首轮与重新审视，1–8 个不同模型', 8]
  ]],
  ['tdd', '对抗开发', [
    ['BLUE', '实现方 · Blue', '编写业务代码'],
    ['RED', '测试方 · Red', '独立编写测试'],
    ['RED_LOGIC', '复杂逻辑测试', '并发、类型等复杂场景'],
    ['ARBITER', '仲裁者', '处理实现与测试的分歧']
  ]],
  ['review', '代码审查', [
    ['CR_REVIEWER', '常规审查', '增量轮与最终确认'],
    ['CR_COUNCIL', '代码联合审查', '首轮与重新审视，1–8 个不同模型', 8]
  ]]
];
const roles = stages.flatMap(stage => stage[2]);
const scopes = {global:'全局默认', project:'当前项目', thread:'统筹线程', task:'本次任务'};
const descriptions = {
  global:'适用于所有项目，更具体的范围可以覆盖这里的设置。',
  project:'仅应用于这个项目及其工作树。',
  thread:'仅应用于此统筹线程派发的任务。',
  task:'仅应用于这一项任务及其重试。'
};
const short = {global:'所有项目', project:'本项目与工作树', thread:'此统筹线程', task:'这一项任务'};
const paths = {
  coord:'M5 8h14v12H5z M9 8V4h6v4 M2 12h20 M10 12v3h4v-3',
  visual:'M3 4h18v16H3z M3 9h18 M10 9v11',
  plan:'M4 3h12v5H4z M8 16h12v5H8z M6 8v5q0 5 2 5 M17 5h3',
  tdd:'M8 6l-6 6 6 6 M16 6l6 6-6 6 M14 3l-4 18',
  review:'M16 16l5 5 M18 10.5a7.5 7.5 0 1 1-15 0 7.5 7.5 0 1 1 15 0 M7 11l2 2 4-5',
  restore:'M4 5v6h6 M4 11a8 8 0 1 1 1 6',
  trash:'M3 6h18 M6 6l1 15h10l1-15 M9 6V3h6v3 M10 10v7 M14 10v7',
  reload:'M20 4v6h-6 M4 20v-6h6 M20 10a8.2 8.2 0 0 0-15-3 M4 14a8.2 8.2 0 0 0 15 3',
  plus:'M12 5v14 M5 12h14',
  minus:'M5 12h14',
  alert:'M12 3l10 18H2z M12 10v5 M12 18v.5'
};
function element(tag, cls = '', text = '') {
  const e = document.createElement(tag);
  e.className = cls;
  e.textContent = text;
  return e;
}
function icon(name) {
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  svg.setAttribute('class', 'ico');
  const path = document.createElementNS(svg.namespaceURI, 'path');
  path.setAttribute('d', paths[name]);
  svg.append(path);
  return svg;
}
const pad = n => String(n).padStart(2, '0');
let state, scope, draft, busy = false, preview = '', timer;
function equal(a,b) {
  if (Array.isArray(a)) return Array.isArray(b) && a.length === b.length && a.every((v,i) => equal(v,b[i]));
  return a === b || (match(a,b) && a.effort === b.effort);
}
const changed = id => !equal(draft[id], state.layers[scope]?.[id]);
const dirty = () => state && roles.some(([id]) => changed(id));
const match = (a,b) => a && b && a.provider === b.provider && a.model === b.model;
const selected = model => ({provider:model.provider, model:model.model, effort:model.defaultEffort || ''});
const keys = Object.keys(scopes);
function hue(text) {
  let h = 0;
  for (const c of text || '') h = (h * 31 + c.charCodeAt(0)) % 360;
  return h;
}

function notify(message, error = false, retry = false) {
  clearTimeout(timer);
  const status = $('#status');
  status.hidden = false;
  status.classList.toggle('error', error);
  status.setAttribute('aria-live', error ? 'assertive' : 'polite');
  status.replaceChildren(element('span', '', message));
  if (retry) {
    const again = element('button', 'toast-btn', '重新读取');
    again.onclick = () => { status.hidden = true; if (discard()) request(); };
    status.append(again);
  }
  if (error) {
    const close = element('button', 'toast-btn', '关闭');
    close.onclick = () => status.hidden = true;
    status.append(close);
  } else timer = setTimeout(() => status.hidden = true, 4200);
}

function lock(on) {
  busy = on;
  $('#editor').inert = on;
  $('#commit').inert = on;
  $('#reload').disabled = on;
  document.body.classList.toggle('busy', on);
}

async function request(body) {
  if (busy) return;
  lock(true);
  $('#status').hidden = true;
  let conflict = false;
  try {
    const options = {headers:{'X-Panel-Token':location.hash.slice(1)}};
    if (body) {
      options.method = 'POST';
      options.headers['Content-Type'] = 'application/json';
      options.body = JSON.stringify({...body, revision:state.revision});
    }
    const response = await fetch('/api/state', options);
    conflict = response.status === 409;
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || '请重新读取配置后再试。');
    state = data;
    $('#loading').hidden = true;
    $('#editor').hidden = false;
    $('#commit').hidden = false;
    $('#catalog').textContent = state.models.length + ' 个可用模型';
    if (!body || body.action === 'save') {
      selectScope(scope || state.scope || 'global');
      if (body) notify('已保存到「' + scopes[scope] + '」。从下一批新派发的 Agent 开始生效。');
    } else {
      if (body.action === 'delete' && preview === body.name) {
        selectScope(scope);
      } else {
        renderScopes();
        renderPresets();
        updateSummary();
      }
      notify(body.action === 'delete' ? '已删除预设，现有配置保持不变。' : '预设「' + body.name + '」已保存到本机。');
    }
  } catch (error) {
    if (!state) $('#loading').textContent = '无法读取配置。请重新加载，或在 T3 中重新打开模型设置。';
    const offline = error instanceof TypeError;
    notify(offline ? '无法连接本机服务，请在 T3 中重新打开模型设置。' : error.message, true, conflict);
  } finally {
    lock(false);
  }
}

function resolve(id) {
  let value, source, kind = 'none';
  for (const key of keys) {
    const base = state.base[key]?.[id];
    const layer = (key === scope ? draft : state.layers[key])?.[id];
    if (base) {
      value = base;
      const origin = state.base.nativeRoles?.includes(id) ? '插件默认' : '内置默认';
      [source, kind] = key === 'global' ? [origin, 'base'] : ['仓库配置', 'repo'];
    }
    if (layer) {
      value = layer;
      [source, kind] = key === scope ? ['本层指定', 'explicit'] : ['继承 · ' + scopes[key], 'inherit'];
    }
    if (key === scope) break;
  }
  return {value, source, kind};
}

function available(key) {
  if (key === 'task') return !!(state.project && state.thread && state.task);
  return key === 'global' || !!state[key];
}

function renderScopes() {
  keys.forEach((key, i) => {
    const option = $('#scopes').children[i];
    const count = Object.keys(state.layers[key] || {}).length;
    option.setAttribute('aria-pressed', String(key === scope));
    option.disabled = !available(key);
    const required = key === 'task' ? '统筹线程和任务标识' : scopes[key];
    option.title = option.disabled ? '打开面板时需指定' + required : descriptions[key];
    option.querySelector('.count').textContent = option.disabled ? '未指定' : count ? count + ' 项' : '—';
  });
  const chain = $('#chain');
  chain.replaceChildren();
  const steps = [['base', '默认配置'], ...keys.map(key => [key, scopes[key]]), ['call', '派发时指定']];
  if (Object.keys(state.base.project).length) steps.splice(2, 0, ['repo', '仓库配置']);
  const at = steps.findIndex(([key]) => key === scope);
  steps.forEach(([key, label], i) => {
    const item = element('li', i === at ? 'now' : i > at && key !== 'call' ? 'after' : '', label);
    if (i === at) item.setAttribute('aria-current', 'step');
    if (keys.includes(key) && !available(key)) item.classList.add('off');
    chain.append(item);
  });
}

function selectScope(key) {
  scope = key;
  draft = {...state.layers[key]};
  preview = '';
  renderScopes();
  $('#eyebrow').textContent = '正在编辑 · L' + (keys.indexOf(key) + 1);
  $('#scopeName').textContent = scopes[key];
  $('#context').textContent = descriptions[key];
  $('#contextPath').textContent = key === 'global' ? '适用于本机全部项目' : state[key];
  renderPresets();
  renderGroups();
}

function renderPresets() {
  const presets = $('#presets');
  const names = Object.keys(state.presets);
  presets.replaceChildren(new Option(names.length ? '选择预设…' : '暂无预设', ''));
  for (const name of names) presets.add(new Option(name, name));
  presets.value = preview;
  $('#delete').disabled = !preview;
}

function updateSummary() {
  const count = roles.filter(([id]) => changed(id)).length;
  const invalid = document.querySelectorAll('#groups .invalid').length;
  $('#summary').textContent = scopes[scope] + (count ? ' · ' + count + ' 个角色待保存' : ' · 已同步');
  $('#notice').textContent = invalid
    ? invalid + ' 处指定的模型不可用或重复，请调整标红项。'
    : count ? '保存后从下一批新派发的 Agent 开始生效。' : '没有未保存的更改。';
  $('#commit').classList.toggle('has-changes', !!count);
  $('#commit').classList.toggle('has-error', !!invalid);
  $('#save').disabled = !!invalid || !count;
  const unavailable = !!invalid || !!$('#groups .warning');
  $('#create').disabled = unavailable;
  $('#create').title = unavailable ? '预设包含全部角色，请先修复不可用或重复的模型。' : '';
  $('#reset').disabled = !count && !preview;
  $('#preview').hidden = !preview;
  $('#preview').textContent = '正在预览预设「' + preview + '」。保存会把预设中的角色固定到「' + scopes[scope] + '」，撤销可恢复原配置。';
  for (const [stage,, members] of stages) {
    const n = members.filter(([id]) => changed(id)).length;
    const explicit = members.filter(([role]) => draft[role]).length;
    $('#' + stage + ' .group-count').textContent =
      members.length + ' 个角色' + (explicit ? ' · ' + explicit + ' 项本层指定' : '');
    const badge = document.querySelector('nav [data-stage="' + stage + '"] .pending');
    badge.textContent = n ? String(n) : '';
    badge.hidden = !n;
    badge.title = n + ' 个角色待保存';
  }
}

function field(label, control, cls) {
  const box = element('label', 'field ' + cls);
  const tag = element('span', 'field-label', label);
  box.append(tag, control);
  return {box, tag};
}

function renderSlot(meta, values, index, box) {
  const [id, label,, max] = meta;
  const slot = values[index];
  const row = element('div', 'slot');
  const name = label + (max ? ' 成员 ' + (index + 1) : '');
  const model = element('select', 'model');
  model.setAttribute('aria-label', name + '模型');
  model.id = id + index;
  const effort = element('select', 'effort');
  effort.setAttribute('aria-label', name + '推理强度');
  effort.id = model.id + '-effort';
  const groups = new Map();
  state.models.forEach((candidate, i) => {
    if (!groups.has(candidate.provider)) {
      const group = document.createElement('optgroup');
      group.label = candidate.provider;
      groups.set(candidate.provider, group);
      model.append(group);
    }
    const option = new Option(candidate.label || candidate.model, i);
    option.disabled = values.some((other, j) => index !== j && match(other, candidate));
    groups.get(candidate.provider).append(option);
  });
  const current = state.models.findIndex(candidate => match(candidate, slot));
  const spec = state.models[current];
  const duplicate = values.some((other, j) => index !== j && match(other, slot));
  if (!spec) {
    const fallback = new Option(slot?.model || '请选择模型', -1);
    fallback.disabled = true;
    model.add(fallback);
  }
  model.value = String(current);
  const choices = spec?.efforts || [];
  for (const choice of choices) effort.add(new Option(choice, choice));
  const invalidEffort = choices.length ? !choices.includes(slot?.effort) : !!slot?.effort;
  if (!choices.length) effort.add(new Option('默认', ''));
  if (invalidEffort) effort.add(new Option((slot?.effort || '请选择') + ' ⚠', slot?.effort || ''));
  effort.value = slot?.effort || '';
  effort.disabled = !spec || (!choices.length && !invalidEffort);
  const issue = !spec ? '模型不可用' : duplicate ? '模型重复' : invalidEffort ? '强度不可用' : '';
  const modelField = field(slot?.provider || '未配置', model, 'model-field');
  modelField.tag.classList.add('provider');
  modelField.box.style.setProperty('--hue', hue(slot?.provider));
  const effortField = field('推理强度', effort, 'effort-field');
  if (max) {
    const head = element('div', 'slot-head');
    head.append(element('span', 'slot-index', pad(index + 1)));
    if (max === 8) {
      const remove = element('button', 'icon-btn small danger');
      remove.append(icon('minus'));
      remove.setAttribute('aria-label', '移除' + name);
      remove.title = values.length <= 1 ? '至少保留 1 个模型' : '移除此成员';
      remove.disabled = values.length <= 1;
      remove.onclick = () => change(meta, values.filter((_, j) => j !== index), id + Math.max(0, index - 1));
      head.append(remove);
    }
    row.append(head);
  }
  row.append(modelField.box, effortField.box);
  if (issue) {
    row.classList.add(draft[id] ? 'invalid' : 'warning');
    model.setAttribute('aria-invalid', 'true');
    const note = element('p', 'issue', issue + (draft[id] ? '，请重新选择' : '，来自上层配置'));
    note.id = model.id + '-issue';
    note.prepend(icon('alert'));
    model.setAttribute('aria-describedby', note.id);
    row.append(note);
  }
  model.onchange = () => {
    if (!state.models[model.value]) return;
    values[index] = selected(state.models[model.value]);
    change(meta, values, model.id);
  };
  effort.onchange = () => {
    values[index] = {...slot, effort:effort.value};
    change(meta, values, effort.id);
  };
  box.append(row);
}

function change(meta, values, focus) {
  const [id,,,max] = meta;
  if (values) draft[id] = max ? values : values[0];
  else delete draft[id];
  document.getElementById(id).replaceWith(renderRole(meta));
  updateSummary();
  document.getElementById(focus)?.focus({preventScroll:true});
}

function renderRole(meta) {
  const [id, label, detail, max] = meta;
  const {value, source, kind} = resolve(id);
  const values = max ? [...(value || Array(max === 3 ? 3 : 1).fill(null))] : [value];
  const card = element('article', 'role ' + (max ? 'multi' : 'single') + ' from-' + kind);
  card.id = id;
  card.setAttribute('aria-labelledby', id + '-name');
  card.classList.toggle('changed', changed(id));
  const head = element('div', 'role-head');
  const info = element('div', 'info');
  const title = element('h3', '', label);
  title.id = id + '-name';
  info.append(title, element('p', '', detail));
  const meta2 = element('div', 'role-meta');
  const badge = element('span', 'src src-' + kind, source || '未设置');
  meta2.append(badge);
  if (changed(id)) meta2.append(element('span', 'src src-dirty', '未保存'));
  const restore = element('button', 'restore');
  restore.append(icon('restore'), element('span', '', '恢复继承'));
  restore.hidden = !draft[id];
  restore.title = '移除本层指定，恢复使用上层配置';
  restore.setAttribute('aria-label', label + '恢复继承');
  restore.onclick = () => change(meta, null, id + '0');
  meta2.append(restore);
  head.append(info, meta2);
  const box = element('div', 'slots');
  values.forEach((_, index) => renderSlot(meta, values, index, box));
  if (max === 8 && values.length < max) {
    const next = state.models.find(m => !values.some(item => match(m, item)));
    const add = element('button', 'add');
    add.append(icon('plus'), element('span', '', next ? '添加模型' : '没有可添加的模型'));
    add.disabled = !next;
    add.setAttribute('aria-label', label + '添加模型（' + values.length + '/8）');
    add.onclick = () => change(meta, [...values, selected(next)], id + values.length);
    box.append(add);
  }
  if (max === 8) head.querySelector('.info p').textContent += ' · 当前 ' + values.length + '/8';
  card.append(head, box);
  return card;
}

function renderGroups() {
  const groups = $('#groups');
  groups.replaceChildren();
  stages.forEach(([id, title, members], i) => {
    const block = element('section', 'group');
    block.id = id;
    block.setAttribute('aria-labelledby', id + '-title');
    const heading = element('div', 'group-head');
    const index = element('span', 'group-index', pad(i + 1));
    index.setAttribute('aria-hidden', 'true');
    const h2 = element('h2', '', title);
    h2.id = id + '-title';
    h2.prepend(icon(id));
    heading.append(index, h2, element('span', 'group-count'));
    const list = element('div', 'roles');
    list.append(...members.map(renderRole));
    block.append(heading, list);
    groups.append(block);
  });
  updateSummary();
  markStage();
}

function markStage() {
  if (!state) return;
  const last = window.innerHeight + window.scrollY >= document.documentElement.scrollHeight - 2;
  const offset = Math.max(0, $('.bar').getBoundingClientRect().bottom) + 80;
  const focused = document.activeElement?.closest('.group');
  const current = stages.filter(([id]) => last || document.getElementById(id).getBoundingClientRect().top < offset).pop() || stages[0];
  // On tall screens two stage links can share the same final scroll position.
  const active = last && focused && focused.getBoundingClientRect().top >= 0 ? focused.id : current[0];
  for (const link of $('nav').children) {
    if (link.dataset.stage === active) link.setAttribute('aria-current', 'location');
    else link.removeAttribute('aria-current');
  }
}

function discard() {
  return !dirty() || confirm('放弃当前未保存的更改？');
}

keys.forEach((key, i) => {
  const button = element('button', 'scope');
  button.value = key;
  button.append(element('span', 'lv', 'L' + (i + 1)), element('strong', '', scopes[key]),
    element('small', '', short[key]), element('span', 'count'));
  button.onclick = () => { if (key !== scope && discard()) selectScope(key); };
  $('#scopes').append(button);
});
stages.forEach(([id, title, members], i) => {
  const button = element('button', 'stage');
  const pending = element('span', 'pending');
  pending.hidden = true;
  button.append(element('span', 'stage-index', pad(i + 1)), icon(id), element('span', 'stage-name', title),
    element('span', 'stage-count', String(members.length)), pending);
  button.dataset.stage = id;
  button.onclick = () => {
    const target = document.getElementById(id);
    target.scrollIntoView({behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth'});
    target.querySelector('select:not(:disabled)')?.focus({preventScroll:true});
    markStage();
  };
  $('nav').append(button);
});
$('.skip').onclick = () => {
  if (!busy && state) $('nav [data-stage="coord"]').click();
};
$('#delete').replaceChildren(icon('trash'));
$('#reload').replaceChildren(icon('reload'));
$('#create').prepend(icon('plus'));
$('#reload').onclick = () => { if (discard()) request(); };
$('#reset').onclick = () => selectScope(scope);
$('#save').onclick = () => request({action:'save', scope, roles:draft});
$('#presets').onchange = event => {
  if (!discard()) return renderPresets();
  preview = event.target.value;
  draft = {...(preview ? state.presets[preview] : state.layers[scope])};
  renderPresets();
  renderGroups();
};
$('#delete').onclick = () => {
  if (preview && confirm('删除预设「' + preview + '」并退出预览？未保存的预览调整会丢失，已保存的配置保持不变。')) {
    request({action:'delete', name:preview});
  }
};
$('#create').onclick = () => {
  $('#name').value = '';
  $('dialog').returnValue = '';
  $('dialog').showModal();
};
$('dialog').onclose = () => {
  if ($('dialog').returnValue !== 'create') return;
  const name = $('#name').value.trim();
  if (!name) return notify('请输入预设名称。', true);
  if (Object.hasOwn(state.presets, name) && !confirm('覆盖已有预设「' + name + '」？')) return;
  request({action:'preset', name, roles:Object.fromEntries(roles.map(([id]) => [id, resolve(id).value]))});
};
window.addEventListener('scroll', markStage, {passive:true});
window.addEventListener('resize', markStage, {passive:true});
window.addEventListener('beforeunload', event => {
  if (dirty()) { event.preventDefault(); event.returnValue = true; }
});
request();
