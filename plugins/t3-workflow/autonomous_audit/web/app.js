// Everything in the state was recorded by agents and is untrusted. Text reaches the page only through textContent.

const STATUS = {active: '运行中', disabled: '已关闭'};
const PATROL = {active: '巡检中', idle_paused: '空闲暂停'};
const COUNTS = {
  openTasks: '未完成任务', openDecisions: '待决策', openCommands: '未完成命令', pendingDeliveries: '待处理投递',
  openPullRequests: '未合并 PR'
};
const RISK = {low: '低风险', medium: '中风险', high: '高风险'};
const SCOPE = {project: '仅本项目', global: '所有项目'};
const KIND = {
  choice: '方案选择', 'group.command': '项目组命令', 'cr.command': '审查命令', 'workflow.advance': '阶段推进'
};
const INQUIRY = {
  open: '尚无结果', unreadable: '记录无法读取', released: '已释放', in_use: '正在使用', idle_retained: '有意保留',
  not_owned: '不归被询问方所有', fact_answered: '已回答', declined: '已拒绝', timeout: '等待超时', unreachable: '无法送达'
};
const CLEANUP = {
  unset: '尚未清理', deleted: '已删除', 'not-found': '任务已不存在', failed: '删除失败', none: '没有绑定定时任务'
};

/* ---- Pure helpers, covered by tests/test_autonomous_panel_web.mjs ---- */

export function safeLink(value) {
  try {
    const url = new URL(value);
    return ['http:', 'https:'].includes(url.protocol) ? url.href : '';
  } catch { return ''; }
}

export function plain(value) {
  if (value === null || value === undefined) return '';
  return typeof value === 'string' ? value : JSON.stringify(value);
}

export function evidenceText(value) {
  if (value && typeof value === 'object' && !Array.isArray(value)) {
    return Object.entries(value).map(([key, item]) => `${key}: ${plain(item)}`).join('\n');
  }
  return plain(value);
}

export const inquiryText = inquiry => inquiry ? INQUIRY[inquiry.outcome] || plain(inquiry.outcome) : '';

export function formatTime(value) {
  const time = new Date(value);
  return value && !Number.isNaN(time.getTime()) ? time.toLocaleString('zh-CN', {hour12: false}) : plain(value);
}

export const patrolStateText = value => PATROL[value] || plain(value);

export const idleText = counts =>
  Object.entries(COUNTS).map(([name, label]) => `${label} ${plain(counts?.[name])}`).join(' · ');

export const progressText = ({confirmed, total}) => `已确认 ${confirmed} / ${total} 类`;

export function confirmBody(row) {
  return {action: 'confirm', category: row.category, decisions: row.decisions.map(({id, digest}) => ({id, digest}))};
}

/** Reads the chosen scope when the switch is used. The page is not rebuilt when only the choice changes. */
export function createBody(category, chosen, digest) {
  return {action: 'rule.create', category, scope: chosen.get(category) || 'project', digest};
}

/** What replaces or fills the "do not ask again" control of a category. */
export function ruleControl(row, state) {
  if (state.session?.scoped) return {kind: 'note', text: '限定范围的会话不使用长期授权。'};
  if (!row.eligible) return {kind: 'note', text: row.ineligibleReason};
  if (state.rules.error) return {kind: 'note', text: '长期授权暂时不可用，原因见下方“长期授权”。'};
  return row.rule ? {kind: 'on', ...ruleActions(row.category, row.rule.scope, state.rules.items)} : {kind: 'off'};
}

/** Where a rule can move, and what the user should know before revoking it. */
export function ruleActions(category, scope, items) {
  const target = scope === 'project' ? 'global' : 'project';
  const other = items.some(item => item.category === category && item.scope === target);
  let note = '';
  if (other) {
    note = scope === 'project' ? '所有项目范围也有这一类的授权，撤销本条后会改用那一条。'
      : '本项目另有这一类的授权，本条目前对本项目不生效。';
  } else if (scope === 'global') note = '改为仅本项目后，其他项目将不再使用这条授权。';
  return {scope, target: other ? '' : target, note};
}

export function pages({total, offset, limit, items}) {
  return {
    text: total ? `第 ${offset + 1}–${offset + items.length} 条，共 ${total} 条` : '',
    previous: offset > 0 ? Math.max(0, offset - limit) : null,
    next: offset + limit < total ? offset + limit : null
  };
}

export function errorText(status, message) {
  if (status === 403) return '面板链接已失效，请重新打开面板。';
  if (status >= 500) return `本地面板出错，请刷新后核对结果（${message || status}）。`;
  return message || '操作没有完成，请重试。';
}

/* ---- Page ---- */

let state = null;
let busy = false;
let toastTimer;
const newScope = new Map();     // category -> scope chosen before the rule exists
const manualCopy = new Set();   // decisions whose prompt is shown because the clipboard is not available

const $ = id => document.getElementById(id);

function el(tag, attributes = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) {
    if (name === 'onclick' || name === 'onchange') node[name] = value;
    else if (value !== false && value !== null) node.setAttribute(name, value === true ? '' : value);
  }
  node.append(...children.flat().filter(child => child !== null && child !== ''));
  return node;
}
const text = (value, cls = 'text') => el('div', {class: cls}, plain(value) || '—');
const badge = (label, cls = '') => el('span', {class: `badge ${cls}`}, label);
const button = (key, label, onclick, attributes = {}) =>
  el('button', {type: 'button', 'data-key': key, onclick, ...attributes}, label);
const empty = label => el('p', {class: 'empty'}, label);
const details = (key, label, ...children) => el('details', {'data-key': key}, el('summary', {}, label), ...children);

function facts(...pairs) {
  return el('dl', {class: 'facts'}, pairs.filter(([, value]) => value).map(([name, value]) =>
    el('div', {}, el('dt', {}, name), el('dd', {}, value instanceof Node ? value : text(value)))));
}

function place(item) {
  const href = safeLink(item.threadLink);
  const thread = item.threadLink || item.threadId;
  const rest = [item.branch, item.stage].filter(Boolean).join(' · ');
  const label = href ? el('a', {href, target: '_blank', rel: 'noopener noreferrer'}, thread) : thread;
  return thread || rest ? el('div', {class: 'text'}, label || '', thread && rest ? ' · ' : '', rest) : '';
}

function announce(message) {
  $('live').textContent = '';
  // A repeated message is announced again only when the text changes.
  requestAnimationFrame(() => { $('live').textContent = message; });
  clearTimeout(toastTimer);
  $('toast').textContent = message;
  $('toast').hidden = false;
  toastTimer = setTimeout(() => { $('toast').hidden = true; }, 5000);
}

async function request(body) {
  const headers = {'X-Panel-Token': location.hash.slice(1)};
  if (body) headers['Content-Type'] = 'application/json';
  let response;
  try {
    response = await fetch(body ? '/api/action' : '/api/state',
      body ? {method: 'POST', headers, body: JSON.stringify(body)} : {headers});
  } catch { throw new Error('无法连接本地面板。它空闲一段时间后会自动退出，请重新打开面板。'); }
  const data = await response.json().catch(() => ({}));
  if (response.ok) return data;
  throw Object.assign(new Error(errorText(response.status, data.error)), {state: data.state});
}

/** Run one request at a time. done(data) updates the state and returns the message to announce. */
async function run(body, done) {
  if (busy) return;
  busy = true;
  $('app').setAttribute('aria-busy', 'true');
  document.body.classList.add('busy');
  $('alert').textContent = '';
  let message = '';
  try {
    const data = await request(body);
    message = done(data);
  } catch (error) {
    if (error.state) state = error.state;
    if (state) $('alert').textContent = error.message;
    else $('failedText').textContent = error.message;
  }
  busy = false;
  $('app').removeAttribute('aria-busy');
  document.body.classList.remove('busy');
  render();
  if (message) announce(message);
}

const act = (body, message) => run(body, data => {
  state = data.state;
  return typeof message === 'function' ? message(data) : message;
});
const load = message => run(null, data => {
  state = data;
  return message;
});
const page = offset => run({action: 'audits.page', offset, limit: state.audits.limit}, data => {
  state.audits = data.audits;
  return pages(data.audits).text;
});

const createRule = row => {
  const body = createBody(row.category, newScope, state.rules.digest);
  return act(body, `以后遇到“${row.label}”不再询问（${SCOPE[body.scope]}）。`);
};
const moveRule = (row, from, to) => act(
  {action: 'rule.move', category: row.category, from, to, digest: state.rules.digest},
  `“${row.label}”的授权范围已改为${SCOPE[to]}。`);
const revokeRule = (row, scope) => act(
  {action: 'rule.revoke', category: row.category, scope, digest: state.rules.digest},
  data => data.effective ? `已撤销。“${row.label}”现在改用所有项目范围的授权。` : `已撤销“${row.label}”的授权，以后会再次询问。`);

async function copyPrompt(key, decision) {
  try {
    await navigator.clipboard.writeText(decision.correctionPrompt);
    announce('已复制纠正提示词，请粘贴到对话中并补充你的意见。');
  } catch {
    manualCopy.add(key);
    render();
    const box = document.querySelector(`textarea[data-key="${CSS.escape('prompt:' + key)}"]`);
    box?.focus();
    box?.select();
    announce('浏览器不允许访问剪贴板。提示词已选中，请按 ⌘C 或 Ctrl+C 复制。');
  }
}

function decisionCard(row, decision) {
  const key = `${row.category}:${decision.id}`;
  let manual = null;
  if (manualCopy.has(key)) {
    manual = el('textarea', {readonly: true, rows: 9, 'data-key': `prompt:${key}`,
      'aria-label': `${decision.id} 的纠正提示词`});
    manual.value = decision.correctionPrompt;
  }
  return el('article', {class: 'decision'},
    el('div', {class: 'badges'}, badge(decision.id),
      badge(RISK[decision.riskLevel] || '风险未知', RISK[decision.riskLevel] ? `risk-${decision.riskLevel}` : '')),
    el('h3', {class: 'text'}, decision.summary || '—'),
    facts(['采用方案', decision.recommendedChoice], ['理由', decision.rationale],
      ['询问结果', inquiryText(decision.peerInquiry)], ['时间', formatTime(decision.decidedAt)], ['位置', place(decision)]),
    details(`detail:${key}`, '当时的全部选项与依据',
      decision.availableOptions.length
        ? el('ul', {class: 'options'}, decision.availableOptions.map(option => el('li', {}, text(option)))) : '',
      text(evidenceText(decision.evidence), 'text quote')),
    el('div', {}, button(`copy:${key}`, '不同意？复制纠正提示词', () => copyPrompt(key, decision),
      {class: 'ghost', 'aria-label': `复制 ${decision.id} 的纠正提示词`})),
    manual);
}

function ruleArea(row) {
  const control = ruleControl(row, state);
  if (control.kind === 'note') return el('p', {class: 'hint'}, control.text);
  const on = control.kind === 'on';
  const toggle = button(`rule:${row.category}`, '', () => on ? revokeRule(row, control.scope) : createRule(row),
    {role: 'switch', class: 'switch', 'aria-checked': String(on), 'aria-label': `不再询问：${row.label}`});
  toggle.append(el('span', {class: 'track', 'aria-hidden': 'true'}), '不再询问',
    el('span', {class: 'hint', 'aria-hidden': 'true'}, on ? '已开启' : '未开启'));
  let range;
  if (on) {
    range = [badge(SCOPE[control.scope]), moveButton(row, control, 'move')];
  } else {
    // Choosing a scope writes nothing; only the switch does.
    const select = el('select', {
      'data-key': `scope:${row.category}`, 'aria-label': `${row.label}的授权范围`,
      onchange: event => newScope.set(row.category, event.target.value)
    }, Object.entries(SCOPE).map(([value, label]) => el('option', {value}, label)));
    select.value = newScope.get(row.category) || 'project';
    range = [select];
  }
  return el('div', {class: 'rule'}, el('div', {class: 'badges'}, toggle, range),
    on && control.note ? el('span', {class: 'hint'}, control.note) : null);
}

function moveButton(row, {scope, target}, prefix) {
  return target ? button(`${prefix}:${row.category}:${scope}`, `改为${SCOPE[target]}`,
    () => moveRule(row, scope, target), {class: 'ghost', 'aria-label': `${row.label}：授权范围改为${SCOPE[target]}`}) : null;
}

function categoryCard(row, index) {
  const title = `category-${index}`;
  const confirm = row.confirmed ? badge('✓ 已确认', 'ok')
    : button(`confirm:${row.category}`, '确认已阅', () => act(confirmBody(row), `已确认“${row.label}”。`),
      {class: 'primary', 'aria-label': `确认已阅：${row.label}`});
  return el('section', {class: 'card', 'aria-labelledby': title},
    el('div', {class: 'category-head'},
      el('div', {class: 'card-head'},
        el('h2', {id: title, tabindex: '-1', 'data-key': `title:${row.category}`, class: 'text'}, row.label),
        el('span', {class: 'hint'}, `${row.decisions.length} 项决策`,
          row.label === row.category ? '' : ` · ${row.category}`))),
    row.decisions.map(decision => decisionCard(row, decision)),
    el('div', {class: 'category-foot'},
      ruleArea(row),
      el('div', {class: 'category-confirm'}, confirm)));
}

// A refused waiver was never adopted, so its card has no confirmation and no correction prompt.
function refusedCard(rows) {
  return el('section', {class: 'card', 'aria-labelledby': 'refusedTitle'},
    el('div', {class: 'card-head'}, el('h2', {id: 'refusedTitle'}, '已拒绝的视觉豁免'),
      el('span', {class: 'hint'}, `${rows.length} 项请求，均未采纳`)),
    rows.map(row => el('article', {class: 'decision'},
      el('div', {class: 'badges'}, badge(row.id), badge('未采纳', 'risk-medium')),
      el('h3', {class: 'text'}, row.summary || '—'),
      facts(['请求', row.waiverId], ['拒绝原因', row.reason],
        ['下一步', row.next === 'worker-fix' ? '修复界面' : '等待你决定'], ['时间', formatTime(row.refusedAt)], ['位置', place(row)]),
      details(`refused:${row.id}`, '当时的全部选项与依据',
        el('ul', {class: 'options'}, row.availableOptions.map(option => el('li', {}, text(option)))),
        text(evidenceText(row.evidence), 'text quote')))));
}

function pendingCard(item) {
  return el('article', {class: 'decision'},
    el('div', {class: 'badges'}, badge(plain(item.id) || 'PD'),
      item.status === 'resolved' ? badge('已处理', 'ok') : badge('等待处理', 'risk-medium')),
    el('h3', {class: 'text'}, plain(item.blockingPoint) || '—'),
    facts(['原因', item.riskReason], ['影响', item.impactAnalysis], ['可选方案', (item.options || []).join(' / ')],
      ['推荐方案', item.recommendedOption], ['最近确认', formatTime(item.lastSeenAt)], ['位置', place(item)],
      ['依据', evidenceText(item.evidence)], ['处理依据', plain(item.resolutionEvidence)],
      ['处理时间', formatTime(item.resolvedAt)]));
}

function ruleCard(item) {
  const actions = ruleActions(item.category, item.scope, state.rules.items);
  return el('article', {class: 'decision'},
    el('div', {class: 'badges'}, el('h3', {}, item.label), badge(SCOPE[item.scope]),
      item.hidden ? badge('被本项目授权覆盖', 'risk-medium') : null),
    el('span', {class: 'hint'}, `更新于 ${formatTime(item.updatedAt)} · ${item.ruleId} · 第 ${item.revision} 版`),
    actions.note ? el('span', {class: 'hint'}, actions.note) : null,
    el('div', {class: 'badges'}, moveButton(item, actions, 'manage'),
      button(`revoke:${item.category}:${item.scope}`, '撤销', () => revokeRule(item, item.scope),
        {class: 'ghost danger', 'aria-label': `撤销授权：${item.label}（${SCOPE[item.scope]}）`})));
}

function auditCard(item) {
  return el('article', {class: 'decision'},
    el('div', {class: 'badges'}, badge(item.statusLabel, item.status === 'authorized' ? 'ok' : 'risk-medium'),
      badge(item.categoryLabel), badge(KIND[item.kind] || item.kind), badge(SCOPE[item.ruleScope] || item.ruleScope)),
    el('h3', {class: 'text'}, item.summary),
    facts(['采用方案', item.recommendedChoice], ['理由', item.rationale], ['风险', RISK[item.riskLevel]],
      ['时间', formatTime(item.at)]),
    details(`audit:${item.auditId}`, '操作、选项与依据',
      facts(['记录编号', item.auditId], ['授权编号', `${item.ruleId}（第 ${item.ruleRevision} 版）`],
        ['操作来源', item.actionSource === 'engine-checked' ? '已由引擎核对' : '由 Agent 说明，未经引擎核对']),
      el('ul', {class: 'options'}, item.availableOptions.map(option => el('li', {}, text(option.label)))),
      text(JSON.stringify(item.action, null, 2), 'text quote'), text(evidenceText(item.evidence), 'text quote')));
}

function patrolCard(item) {
  return el('article', {class: 'decision'},
    el('h3', {}, `第 ${plain(item.seq)} 次巡检 · ${formatTime(item.at)}`),
    el('p', {class: 'hint'}, `检查 ${plain(item.threadsChecked)} 个线程 · 找回 ${plain(item.forgottenReportsRecovered)} 份漏报`
      + ` · 代为决策 ${plain(item.autoDecisionsMade)} 项 · 新增待处理 ${plain(item.pendingAdded)} 项`),
    text(item.summary));
}

function idleCard(item) {
  return el('article', {class: 'decision'},
    el('h3', {}, `发现空闲 · ${formatTime(item.at)}`),
    el('p', {class: 'hint'}, idleText(item.counts)),
    facts(['定时任务', item.scheduledTaskId]));
}

function cleanup(schedule) {
  const status = schedule.cleanupStatus || 'unset';
  const warning = status === 'failed' ? el('div', {class: 'notice warn'}, '定时巡检任务删除失败，请在 T3 Code 中手动删除：',
    el('bdi', {}, schedule.scheduledTaskId || '（无任务 ID）')) : null;
  return [warning, facts(['定时任务', schedule.scheduledTaskId], ['清理结果', CLEANUP[status] || status],
    ['清理时间', formatTime(schedule.cleanupAt)], ['备注', schedule.cleanupNote])].filter(Boolean);
}

function fill(id, items, emptyText) {
  $(id).replaceChildren(...(items.length ? items : [empty(emptyText)]));
}

function renderSession() {
  const {session, progress} = state;
  $('progressText').textContent = progress.total ? progressText(progress) : '没有需要审阅的决策';
  $('progress').max = progress.total || 1;
  $('progress').value = progress.confirmed;
  const waiting = state.pendingDecisions.filter(item => item.status !== 'resolved').length;
  $('overview').replaceChildren(facts(['会话', session.sessionId], ['范围', session.scopeLabel],
    ['巡检状态', patrolStateText(session.patrolState)],
    ['目标分支', session.targetBranch], ['开启时间', formatTime(session.enabledAt)],
    ['关闭时间', formatTime(session.disabledAt)], ['待你处理', waiting ? `${waiting} 项，见下方` : '']));
  $('categories').replaceChildren(...(state.categories.length ? state.categories.map(categoryCard)
    : [el('section', {class: 'card'}, empty('这次会话没有替你做任何决策。'))]),
  ...(state.refusedWaivers ? [refusedCard(state.refusedWaivers)] : []));
  fill('pending', state.pendingDecisions.map(pendingCard), '没有等待你处理的事项。');
  $('patrols').replaceChildren(...cleanup(state.schedule), ...[...(state.idleHeartbeats || [])].reverse().map(idleCard),
    ...(state.patrols.length ? [...state.patrols].reverse().map(patrolCard) : [empty('还没有巡检记录。')]));
}

function renderRules() {
  const {rules, audits} = state;
  if (rules.error) $('rules').replaceChildren(el('div', {class: 'notice warn'}, rules.error));
  else fill('rules', rules.items.map(ruleCard), '还没有长期授权。可以在自主会话的决策类别中开启“不再询问”。');
  fill('audits', audits.items.map(auditCard), audits.error ? '' : '还没有使用记录。');
  if (audits.error) $('audits').prepend(el('div', {class: 'notice warn'}, audits.error));
  const {text: summary, previous, next} = pages(audits);
  $('pager').hidden = previous === null && next === null;
  $('pager').replaceChildren(
    button('page:previous', '上一页', () => page(previous), {class: 'ghost', disabled: previous === null}),
    el('span', {class: 'hint'}, summary),
    button('page:next', '下一页', () => page(next), {class: 'ghost', disabled: next === null}));
}

/** Rebuild the page, keeping open details and the keyboard position. */
function render() {
  $('loading').hidden = true;
  $('failed').hidden = Boolean(state);
  $('app').hidden = !state;
  if (!state) return;
  const focused = document.activeElement?.dataset?.key;
  const home = document.activeElement?.closest('section')?.querySelector('h2')?.id;
  const open = new Set([...document.querySelectorAll('details[open]')].map(node => node.dataset.key));

  const inSession = state.mode === 'session';
  $('title').textContent = inSession ? '自主决策审阅' : '长期授权管理';
  $('status').hidden = !inSession;
  $('status').textContent = inSession ? STATUS[state.session.status] : '';
  for (const node of document.querySelectorAll('.session-only')) node.hidden = !inSession;
  if (inSession) renderSession();
  renderRules();

  for (const node of document.querySelectorAll('details')) node.open = open.has(node.dataset.key);
  if (!focused) return;
  const same = document.querySelector(`[data-key="${CSS.escape(focused)}"]:not(:disabled)`);
  if (same) same.focus({preventScroll: true});
  // The control may be gone, for example after Confirm or on the last page. Continue from its card heading.
  else $(home)?.focus();
}

if (typeof document !== 'undefined') {
  $('reload').onclick = () => load(state ? '已刷新。' : '');
  $('retry').onclick = () => load('');
  load('');
}
