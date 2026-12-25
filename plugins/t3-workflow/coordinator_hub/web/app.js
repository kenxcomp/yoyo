/*
 * The page of the Coordinator Hub panel. It only reads: one GET request, and links that the user follows.
 *
 * Every record text is untrusted. It reaches the page through textContent or setAttribute only, and each link
 * is checked again here. A test runs this file with a small fake DOM, so it uses only the DOM calls that
 * contract.md of the task lists.
 */
const SVG = 'http://www.w3.org/2000/svg';
const NO_LINK = '请在 T3 侧边栏打开对应的 Coordinator。';
const STALE = '未能更新，显示的是上次读取的内容';
const EMPTY = {
  complete: ['全部已处理，暂无待你答复', '所有运行中的协调器当前都无需人工确认，你可以随时查看整体进度。'],
  partial: ['暂时没有找到待答复的问题，部分项目未能读取。', '可以稍后刷新，或先查看整体进度。'],
};
const NO_ROWS = {complete: '暂时没有进行中的协调器。', partial: '暂时无法确认整体进度，部分项目未能读取。'};
const TOAST_MS = 2200;

const THREAD_LINK = /^t3-thread:\/\/v2\/([^/?#()[\]\s]+)\/([^/?#()[\]\s]+)$/;
const PULL_LINK = /^https:\/\/github\.com\/[A-Za-z0-9][A-Za-z0-9-]*\/(?!\.{1,2}\/)[A-Za-z0-9._-]+\/pull\/[1-9][0-9]*$/;

/* view.py applies the same rule: decoding and encoding again gives the same text. T3 leaves colons unescaped. */
function isCanonical(segment) {
  try {
    const text = decodeURIComponent(segment);
    return text !== '.' && text !== '..' && !/[\x00-\x1f\x7f/\\()[\]]/.test(text)
      && encodeURIComponent(text) === segment.replaceAll(':', '%3A');
  } catch {
    return false;
  }
}

function threadLink(value) {
  const match = typeof value === 'string' ? THREAD_LINK.exec(value) : null;
  return match && isCanonical(match[1]) && isCanonical(match[2]) ? value : '';
}

function pullLink(value) {
  return typeof value === 'string' && PULL_LINK.test(value) ? value : '';
}

export function safeLink(value) {
  return threadLink(value) || pullLink(value);
}

/* Dot-matrix graphics: [cx, cy, r, color, opacity, pulse]. Each state has its own shape, not only its own color. */
const PIPS = {
  abnormal: [
    [7, 2.5, 1.45, '--danger'], [7, 6.2, 1.45, '--danger'], [3, 6.2, 1.2, '--danger', 0.45],
    [11, 6.2, 1.2, '--danger', 0.45], [7, 11.2, 1.5, '--danger', 1, true],
  ],
  decision: [
    [7, 2.5, 1.2, '--accent', 0.48], [2.5, 7, 1.2, '--accent', 0.48], [7, 7, 1.6, '--accent', 1, true],
    [11.5, 7, 1.2, '--accent', 0.48], [7, 11.5, 1.2, '--accent', 0.48],
  ],
  waiting: [
    [7, 2.5, 1.2, '--dot-quiet', 0.48], [2.5, 7, 1.2, '--dot-quiet', 0.48], [7, 7, 1.6, '--text-secondary'],
    [11.5, 7, 1.2, '--dot-quiet', 0.48], [7, 11.5, 1.2, '--dot-quiet', 0.48],
  ],
  running: [
    [3, 10.5, 1.2, '--success', 0.55], [7, 7, 1.3, '--success', 0.82], [11, 3.5, 1.2, '--success', 0.45],
    [3, 3.5, 1.05, '--dot-inactive'], [11, 10.5, 1.05, '--dot-inactive'],
  ],
  quiet: [[4.5, 7, 1.2, '--dot-inactive'], [9.5, 7, 1.2, '--dot-inactive']],
};
const CURRENT_STAGE = {
  abnormal: ['--danger', 1], waiting: ['--text-secondary', 1], running: ['--success', 0.85], unknown: ['--dot-quiet', 1],
};
const ARROW = 'M4.2 9.8L9.8 4.2M5.2 4.2H9.8V8.8';
const CHEVRON = 'M4.5 2.5L8 6L4.5 9.5';
const MOON = 'M12.8 9.9A5.4 5.4 0 0 1 6.1 3.2a5.5 5.5 0 1 0 6.7 6.7Z';
const SUN_RAYS = 'M8 1.8V3.2M8 12.8V14.2M1.8 8H3.2M12.8 8H14.2M3.6 3.6L4.6 4.6M11.4 11.4L12.4 12.4M12.4 3.6L11.4 4.6M4.6 11.4L3.6 12.4';

/* Functions that only create elements. */
function elementsOf(document) {
  function fill(node, attributes, children) {
    for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, String(value));
    node.append(...children);
    return node;
  }

  function html(tag, className, text, attributes = {}) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return fill(node, attributes, []);
  }

  function box(tag, className, children, attributes = {}) {
    return fill(html(tag, className), attributes, children);
  }

  function svg(tag, attributes, children = []) {
    return fill(document.createElementNS(SVG, tag), attributes, children);
  }

  function dot(cx, cy, r, color, opacity = 1, pulse = false) {
    return svg('circle', {cx, cy, r, fill: `var(${color})`, opacity, ...(pulse ? {class: 'pip-pulse'} : {})});
  }

  function line(d, width = 1.4) {
    return svg('path', {
      d, stroke: 'currentColor', 'stroke-width': width, 'stroke-linecap': 'round', 'stroke-linejoin': 'round',
    });
  }

  function lineIcon(d, size, viewBox, width) {
    return svg('svg', {width: size, height: size, viewBox, fill: 'none', 'aria-hidden': 'true'}, [line(d, width)]);
  }

  function pip(kind) {
    return svg('svg', {width: 14, height: 14, viewBox: '0 0 14 14', fill: 'none', 'aria-hidden': 'true'},
      (PIPS[kind] || PIPS.quiet).map((values) => dot(...values)));
  }

  /* Three clusters of 2x2 dots with two dots between them. */
  function stageTrack(stage, state) {
    const isIdle = state === 'idle';
    const dots = [];
    [3, 28, 53].forEach((x, index) => {
      let [color, opacity] = ['--dot-inactive', 1];
      if (!isIdle && index + 1 < stage) color = '--dot-quiet';
      if (!isIdle && index + 1 === stage) [color, opacity] = CURRENT_STAGE[state] || CURRENT_STAGE.unknown;
      for (const y of [3, 7.5]) dots.push(dot(x, y, 1.35, color, opacity), dot(x + 4.5, y, 1.35, color, opacity));
    });
    [15, 40].forEach((x, index) => {
      const isPassed = !isIdle && index + 1 < stage;
      const look = isPassed ? ['--dot-quiet', 0.7] : ['--dot-bridge', 0.75];
      dots.push(dot(x, 5.25, 0.95, ...look), dot(x + 5, 5.25, 0.95, ...look));
    });
    return svg('svg', {
      class: 'stage-track', width: 62, height: 11, viewBox: '0 0 62 11', fill: 'none', role: 'img',
      'aria-label': `进度：第 ${stage} / 3 阶段`,
    }, dots);
  }

  function themeIcon(isDark) {
    return isDark
      ? [svg('circle', {cx: 8, cy: 8, r: 3, stroke: 'currentColor', 'stroke-width': 1.4}), line(SUN_RAYS, 1.35)]
      : [line(MOON)];
  }

  function separator() {
    return html('span', 'meta-sep', '·', {'aria-hidden': 'true'});
  }

  function withRules(nodes) {
    return nodes.flatMap((node, index) => (index ? [html('hr', 'dot-rule'), node] : [node]));
  }

  return {html, box, pip, stageTrack, themeIcon, lineIcon, separator, withRules};
}

function progressSummary(coordinators) {
  const count = (...states) => coordinators.filter((item) => states.includes(item.state)).length;
  return [[count('abnormal'), '项需关注'], [count('waiting', 'running'), '项进行中'], [count('unknown'), '项暂时无法确认']]
    .filter(([number]) => number)
    .map(([number, text]) => `${number} ${text}`)
    .join(' · ');
}

function clockTime(value) {
  const time = new Date(value);
  return [time.getHours(), time.getMinutes()].map((part) => String(part).padStart(2, '0')).join(':');
}

export function start({document, location, fetch, clipboard, matchMedia}) {
  const $ = (id) => document.getElementById(id);
  const {html, box, pip, stageTrack, themeIcon, lineIcon, separator, withRules} = elementsOf(document);
  const darkSystem = matchMedia ? matchMedia('(prefers-color-scheme: dark)') : null;

  /* What the user chose. It outlives each refresh. */
  let lens = 'decisions';
  let openSheet = null;
  let isIdleOpen = false;
  let theme = null;
  const openOriginals = new Set();
  const failedCopies = new Set();

  let data = null; // the last good response
  let hasFailed = false;
  let generation = 0;
  let active = null; // the promise of the running request
  let toastTimer;

  /* The controls and texts of the last rendering by stable key, so that focus and late results find them again. */
  let controls = new Map();
  let fallbacks = new Map();

  function control(key, node, isReachable = () => true) {
    controls.set(key, {node, isReachable});
    return node;
  }

  function showToast(text) {
    $('toast').textContent = text;
    $('toast').classList.add('is-visible');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => $('toast').classList.remove('is-visible'), TOAST_MS);
  }

  async function copy(key, link) {
    let isCopied = true;
    try {
      // Without a clipboard this fails too, and the link appears as text.
      await clipboard.writeText(link);
      failedCopies.delete(key);
    } catch {
      isCopied = false;
      failedCopies.add(key);
    }
    const fallback = fallbacks.get(key);
    if (fallback) fallback.hidden = isCopied;
    showToast(isCopied ? '已复制链接' : '未能复制，请手动选择链接');
  }

  /* The two link controls, or the sentence that names the other way. `more` follows them in the same row. */
  function linkActions(key, value, rowClass, buttonClass, isReachable, more = []) {
    const link = threadLink(value);
    if (!link) return [box('div', rowClass, [html('span', 'link-missing', NO_LINK), ...more])];
    const open = control(`${key}:open`, box('a', buttonClass, [
      html('span', '', '打开 Coordinator'), lineIcon(ARROW, 13, '0 0 14 14', 1.5),
    ], {href: link}), isReachable);
    const copyButton = control(`${key}:copy`, html('button', 'text-action', '复制链接', {type: 'button'}), isReachable);
    copyButton.addEventListener('click', () => copy(key, link));
    const fallback = html('p', 'copy-fallback', link);
    fallback.hidden = !failedCopies.has(key);
    fallbacks.set(key, fallback);
    return [box('div', rowClass, [open, copyButton, ...more]), fallback];
  }

  function originalText(key, original) {
    const toggle = control(`${key}:original`, html('button', 'text-action original-toggle', '查看原文', {type: 'button'}));
    const text = box('div', 'original-text', [html('p', '', original.question)]);
    if (original.options.length) text.append(box('ul', '', original.options.map((option) => html('li', '', option))));
    if (original.recommendation) text.append(html('p', '', original.recommendation));
    const update = () => {
      toggle.setAttribute('aria-expanded', String(openOriginals.has(key)));
      text.hidden = !openOriginals.has(key);
    };
    toggle.addEventListener('click', () => {
      if (!openOriginals.delete(key)) openOriginals.add(key);
      update();
    });
    update();
    return [toggle, text];
  }

  function decision(item) {
    const key = `decision:${item.key}`;
    const [toggle, text] = item.original ? originalText(key, item.original) : [];
    return box('article', 'decision-item', [
      box('div', 'decision-meta', [
        pip('decision'),
        box('span', 'decision-title-group', [html('span', 'decision-repo', item.repo), separator(), html('span', '', item.title)]),
        html('span', 'decision-wait', item.waitedText),
      ]),
      html('h3', 'decision-question', item.question),
      html('p', 'decision-rec', item.recommendation),
      ...linkActions(key, item.link, 'decision-actions', 'glass-btn-primary', undefined, toggle ? [toggle] : []),
      ...(text ? [text] : []),
    ], {'data-key': item.key});
  }

  function field(label, value, className = 'detail-field') {
    return box('div', className, [html('span', 'detail-label', label), value]);
  }

  function listField(label, texts) {
    return texts.length
      ? [field(label, box('ul', 'detail-list', texts.map((text) => html('li', '', text))), 'detail-field detail-wide')]
      : [];
  }

  function pullRequest(key, pr, isReachable) {
    const url = pullLink(pr.url);
    if (!url) return html('div', 'detail-value', pr.text, {title: pr.text});
    return box('div', 'detail-value', [control(`${key}:pr`, html('a', 'detail-pr detail-mono', pr.text, {
      href: url, target: '_blank', rel: 'noopener noreferrer',
    }), isReachable)]);
  }

  function detailSheet(key, item, isReachable) {
    const branch = item.branch || '暂无记录';
    const branchClass = item.branch ? 'detail-value detail-mono' : 'detail-value';
    const buttonClass = ['abnormal', 'waiting'].includes(item.state) ? 'glass-btn-primary' : 'glass-btn-secondary';
    return box('div', 'detail-sheet', [
      box('div', 'detail-grid', [
        field('当前分支', html('div', branchClass, branch, {title: branch})),
        field('合并请求', pullRequest(key, item.pr, isReachable)),
        field('后台调度', html('div', 'detail-value', item.dispatcher, {title: item.dispatcher})),
        ...listField('需要关注', item.problems),
        ...listField('其他未完成的任务', item.others),
      ]),
      box('div', 'detail-actions-wrap', [
        html('hr', 'dot-rule'), ...linkActions(key, item.link, 'detail-actions', buttonClass, isReachable),
      ]),
    ], {id: `detail-${item.id}`});
  }

  const sheets = new Map(); // id -> {row, sheet} of the last rendering

  function updateSheets() {
    for (const [id, {row, sheet}] of sheets) {
      row.setAttribute('aria-expanded', String(id === openSheet));
      sheet.hidden = id !== openSheet;
    }
  }

  function coordinator(item) {
    const key = `coordinator:${item.id}`;
    const isListed = () => item.state !== 'idle' || isIdleOpen;
    const row = control(key, box('button', 'coord-row', [
      box('span', 'coord-identity', [
        pip(item.state),
        box('span', 'coord-name-wrap', [
          html('span', 'coord-repo', item.repo), separator(), html('span', 'coord-task', item.title, {title: item.title}),
        ]),
      ]),
      box('span', 'coord-progress', [
        html('span', 'coord-status', item.statusText, {title: item.statusText}),
        ...(item.track ? [stageTrack(item.track, item.state)] : []),
      ]),
      box('span', 'coord-chevron', [lineIcon(CHEVRON, 13, '0 0 12 12')], {'aria-hidden': 'true'}),
    ], {type: 'button', 'aria-controls': `detail-${item.id}`}), isListed);
    const sheet = detailSheet(key, item, () => isListed() && openSheet === item.id);
    sheets.set(item.id, {row, sheet});
    row.addEventListener('click', () => {
      openSheet = openSheet === item.id ? null : item.id;
      updateSheets();
    });
    return box('div', 'coord-group', [row, sheet], {'data-id': item.id, 'data-state': item.state});
  }

  function updateIdleFold() {
    $('idleToggle').setAttribute('aria-expanded', String(isIdleOpen));
    $('idleCoordList').hidden = !isIdleOpen;
  }

  function renderData() {
    controls = new Map();
    fallbacks = new Map();
    sheets.clear();
    const {decisions, coordinators} = data;
    const listed = coordinators.filter((item) => item.state !== 'idle');
    const idle = coordinators.filter((item) => item.state === 'idle');

    $('decisionList').replaceChildren(...withRules(decisions.map(decision)));
    $('decisionsHeading').textContent = `${decisions.length} 项等待你的决定`;
    $('countDecisions').textContent = String(decisions.length);
    $('countDecisions').classList.toggle('is-zero', !decisions.length);

    $('activeCoordList').replaceChildren(...(listed.length
      ? withRules(listed.map(coordinator)) : [html('p', 'list-empty', NO_ROWS[data.partial ? 'partial' : 'complete'])]));
    $('idleCoordList').replaceChildren(...withRules(idle.map(coordinator)));
    $('idleToggleLabel').textContent = `${idle.length} 个空闲协调器`;
    $('idleWrap').hidden = !idle.length;
    $('countProgress').textContent = String(coordinators.length);
    $('progressNote').textContent = progressSummary(coordinators);
    updateSheets();
    updateIdleFold();

    [$('emptyTitle').textContent, $('emptyDesc').textContent] = data.partial ? EMPTY.partial : EMPTY.complete;
    $('partialNotice').textContent = data.notices.join('；');
    $('partialNotice').hidden = !data.notices.length;
    $('syncText').textContent = `只读视图 · ${clockTime(data.generatedAt)} 已同步`;
  }

  /* Show the one view that fits the lens and the result of the last request. */
  function updateView() {
    $('lensSwitcher').setAttribute('data-active', lens);
    for (const name of ['decisions', 'progress']) $(`tab-${name}`).setAttribute('aria-selected', String(name === lens));
    const isEmpty = data !== null && !data.decisions.length;
    $('loadingState').hidden = data !== null || hasFailed;
    $('errorState').hidden = data !== null || !hasFailed;
    $('emptyState').hidden = !isEmpty || lens !== 'decisions';
    $('lens-decisions').hidden = data === null || isEmpty || lens !== 'decisions';
    $('lens-progress').hidden = data === null || lens !== 'progress';
  }

  /* Fixed controls that can disappear, with the element that hides them. */
  const PASSING = [['retryBtn', 'errorState'], ['emptyToProgress', 'emptyState'], ['idleToggle', 'idleWrap']];

  /* Run a rendering and put the focus back on the same control, or on the active tab if it is gone. */
  function keepFocus(render) {
    const focused = document.activeElement;
    const key = [...controls].find(([, item]) => item.node === focused)?.[0];
    const passing = PASSING.find(([id]) => $(id) === focused);
    render();
    if (key !== undefined) {
      const next = controls.get(key);
      if (next && next.isReachable()) next.node.focus({preventScroll: true});
      else $(`tab-${lens}`).focus();
    } else if (passing && $(passing[1]).hidden) {
      $(`tab-${lens}`).focus();
    }
  }

  function selectLens(name) {
    lens = name;
    updateView();
  }

  async function load() {
    const response = await fetch('/api/state', {
      headers: {'X-Panel-Token': location.hash.replace(/^#/, '')}, cache: 'no-store',
    });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const state = await response.json();
    if (state.status !== 'ready') throw new Error('unavailable');
    return state;
  }

  async function request() {
    generation += 1;
    const mine = generation;
    let state = null;
    try {
      state = await load();
    } catch {
      // Every failure has the same meaning for the reader: nothing newer to show.
    }
    // A response of an older request never replaces a newer one.
    if (mine !== generation) return;
    hasFailed = state === null;
    if (state) {
      data = state;
      keepFocus(() => {
        renderData();
        updateView();
      });
    } else {
      if (data) $('syncText').textContent = STALE;
      updateView();
    }
  }

  /* `disabled` would take the focus away. */
  function setBusy(isBusy) {
    for (const id of ['refreshBtn', 'retryBtn']) $(id).setAttribute('aria-disabled', String(isBusy));
  }

  function refresh() {
    if (active) return active;
    setBusy(true);
    active = request().finally(() => {
      active = null;
      setBusy(false);
    });
    return active;
  }

  async function refreshByHand() {
    if (active) return;
    await refresh();
    showToast(hasFailed ? '未能读取最新状态' : '已同步最新状态');
  }

  function isDark() {
    return theme ? theme === 'dark' : Boolean(darkSystem && darkSystem.matches);
  }

  function updateThemeIcon() {
    $('themeIcon').replaceChildren(...themeIcon(isDark()));
  }

  for (const name of ['decisions', 'progress']) {
    $(`tab-${name}`).addEventListener('click', () => selectLens(name));
    $(`tab-${name}`).addEventListener('keydown', (event) => {
      if (event.key !== 'ArrowRight' && event.key !== 'ArrowLeft') return;
      event.preventDefault();
      selectLens(lens === 'decisions' ? 'progress' : 'decisions');
      $(`tab-${lens}`).focus();
    });
  }
  $('idleToggle').addEventListener('click', () => {
    isIdleOpen = !isIdleOpen;
    if (!isIdleOpen && data.coordinators.some((item) => item.id === openSheet && item.state === 'idle')) openSheet = null;
    updateSheets();
    updateIdleFold();
  });
  $('refreshBtn').addEventListener('click', refreshByHand);
  $('retryBtn').addEventListener('click', refreshByHand);
  $('emptyToProgress').addEventListener('click', () => {
    selectLens('progress');
    $('tab-progress').focus();
  });
  $('themeToggle').addEventListener('click', () => {
    theme = isDark() ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', theme);
    updateThemeIcon();
  });
  if (darkSystem && darkSystem.addEventListener) darkSystem.addEventListener('change', updateThemeIcon);

  updateThemeIcon();
  updateView();
  return {refresh, ready: refresh()};
}

if (globalThis.document) {
  const {document, location, fetch, navigator, matchMedia} = globalThis;
  start({document, location, fetch, clipboard: navigator.clipboard, matchMedia});
}
