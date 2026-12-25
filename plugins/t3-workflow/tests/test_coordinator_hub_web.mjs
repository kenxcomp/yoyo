import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import test from 'node:test';

const web = new URL('../coordinator_hub/web/', import.meta.url);
const source = await readFile(new URL('app.js', web), 'utf8');
const {safeLink, start} = await import(
  'data:text/javascript;base64,' + Buffer.from(source).toString('base64')
);

const link = 't3-thread://v2/sample/lead';
const pr = 'https://github.com/example/copper/pull/42';
const hostile = '<img src=x onerror=alert(1)> @someone';
const ids = ('lensSwitcher tab-decisions tab-progress countDecisions countProgress refreshBtn themeToggle ' +
  'themeIcon lens-decisions lens-progress decisionList activeCoordList idleWrap idleToggle idleToggleLabel ' +
  'idleCoordList emptyState errorState retryBtn emptyToProgress syncText toast loadingState partialNotice ' +
  'emptyTitle emptyDesc decisionsHeading progressNote').split(' ');

function fixture(fetch, clipboard) {
  class Element {
    #attributes = new Map();
    #text = '';
    #listeners = new Map();
    children = [];
    hidden = false;
    className = '';
    constructor(tag) { this.tag = tag; }
    get textContent() { return this.#text + this.children.map(el => el.textContent).join(''); }
    set textContent(value) { this.#text = String(value); this.children = []; }
    append(...items) {
      for (const item of items) {
        if (typeof item === 'string') {
          const text = new Element('#text');
          text.textContent = item;
          this.children.push(text);
        } else {
          this.children.push(item);
        }
      }
    }
    replaceChildren(...items) { this.textContent = ''; this.append(...items); }
    setAttribute(key, value) {
      this.#attributes.set(key, String(value));
      // An SVG element takes its class only through the attribute.
      if (key === 'class') this.className = String(value);
    }
    getAttribute(key) { return this.#attributes.get(key) ?? null; }
    removeAttribute(key) { this.#attributes.delete(key); }
    addEventListener(event, callback) {
      const listeners = this.#listeners.get(event) ?? [];
      listeners.push(callback);
      this.#listeners.set(event, listeners);
    }
    focus() { document.activeElement = this; }
    emit(event, key) {
      const results = (this.#listeners.get(event) ?? []).map(fn => fn({key, preventDefault() {}}));
      return Promise.all(results);
    }
    classList = {
      contains: name => this.className.split(/\s+/).includes(name),
      add: (...names) => { this.className = [...new Set([...this.className.split(/\s+/), ...names])].join(' ').trim(); },
      remove: (...names) => {
        this.className = this.className.split(/\s+/).filter(name => !names.includes(name)).join(' ');
      },
      toggle: (name, force = !this.classList.contains(name)) => {
        if (force) this.classList.add(name);
        else this.classList.remove(name);
        return force;
      },
    };
  }
  const nodes = Object.fromEntries(ids.map(id => [id, new Element('fixture')]));
  const document = {
    getElementById: id => nodes[id] ?? null,
    createElement: tag => new Element(tag),
    createElementNS: (_ns, tag) => new Element(tag),
    documentElement: new Element('html'),
    activeElement: null,
  };
  const app = start({document, fetch, clipboard, location: {hash: '#fixture-token'}});
  return {app, nodes, document};
}

function all(element) {
  return [element, ...element.children.flatMap(all)];
}

function findClass(element, name) {
  const match = all(element).find(el => el.classList.contains(name));
  assert.ok(match, `Expected a rendered .${name}`);
  return match;
}

function state() {
  const coordinator = {
    id: 'active', repo: hostile, title: hostile, state: 'running', statusText: hostile,
    track: 2, branch: hostile, pr: {text: hostile, url: pr}, dispatcher: hostile,
    others: [hostile], problems: [hostile], link,
  };
  return {
    schemaVersion: 1, generatedAt: '2026-01-01T00:00:00Z', status: 'ready', partial: true, notices: [hostile],
    decisions: [{
      key: 'decision', repo: hostile, title: hostile, question: hostile, recommendation: hostile,
      explained: true, original: {question: hostile, options: [hostile], recommendation: hostile},
      waitedText: hostile, link,
    }],
    coordinators: [coordinator, {...coordinator, id: 'unknown', state: 'unknown'},
      {...coordinator, id: 'idle', state: 'idle', track: null}],
  };
}

const response = body => ({ok: true, status: 200, json: async () => body});
const tick = () => new Promise(resolve => setImmediate(resolve));

test('served assets use external code and the contracted controls', async () => {
  const html = await readFile(new URL('index.html', web), 'utf8');
  for (const id of ids) assert.match(html, new RegExp(`\\bid=["']${id}["']`));
  assert.doesNotMatch(html, /<style\b|\s(?:style|on\w+)\s*=/i);
  for (const [, attrs, body] of html.matchAll(/<script\b([^>]*)>([\s\S]*?)<\/script>/gi)) {
    assert.match(attrs, /\bsrc\s*=/i);
    assert.equal(body.trim(), '');
  }
  assert.doesNotMatch(source, /\b(?:innerHTML|outerHTML|insertAdjacentHTML)\b/);
  assert.doesNotMatch(html, /id=["']preview(?:Strip|Switcher)["']/i);
});

test('unsafe links are refused', () => {
  for (const value of [null, 'javascript:alert(1)', 'https://github.com.evil.invalid/o/r/pull/7',
    pr + '?token=fake', pr + '#anchor', 'https://name@github.com/example/copper/pull/42',
    'https://github.com:443/example/copper/pull/42', link + '/extra', link + '?debug=1',
    't3-thread://v2/sample/%6Cead', 't3-thread://v2/../lead', 't3-thread://v2/sample/%00']) {
    assert.equal(safeLink(value), '', String(value));
  }
});

test('canonical Coordinator and GitHub PR links are kept', () => {
  // T3 writes the ID of a launched thread into the link as it is.
  for (const value of [link, 't3-thread://v2/sample/mcp:launch:lead', 't3-thread://v2/sample/mcp%3Alaunch%3Alead',
    't3-thread://v2/sample/thread:delegated:command%3Amcp%253Ahub']) {
    assert.equal(safeLink(value), value);
  }
  assert.equal(safeLink(pr), pr);
});

test('hostile text stays text and disclosures expose originals and details', async () => {
  const payload = state();
  payload.decisions.push({...payload.decisions[0], key: 'unsafe', link: 'javascript:alert(1)'});
  let request;
  const {app, nodes} = fixture(async (...args) => { request = args; return response(payload); });
  await app.ready;
  assert.deepEqual(request, ['/api/state', {headers: {'X-Panel-Token': 'fixture-token'}, cache: 'no-store'}]);
  const item = findClass(nodes.decisionList, 'decision-item');
  assert.equal(item.getAttribute('data-key'), 'decision');
  assert.equal(findClass(item, 'decision-question').textContent, hostile);
  const original = findClass(item, 'original-text');
  assert.equal(original.hidden, true);
  await findClass(item, 'original-toggle').emit('click');
  assert.equal(findClass(item, 'original-toggle').getAttribute('aria-expanded'), 'true');
  assert.equal(original.hidden, false);
  assert.ok(original.textContent.includes(hostile));
  assert.deepEqual(all(nodes.decisionList).filter(el => el.tag === 'a').map(el => el.getAttribute('href')), [link]);
  assert.ok(nodes.partialNotice.textContent.includes(hostile));
  await nodes['tab-progress'].emit('click');
  const group = findClass(nodes.activeCoordList, 'coord-group');
  const row = findClass(group, 'coord-row');
  assert.equal(findClass(group, 'stage-track').getAttribute('aria-label'), '进度：第 2 / 3 阶段');
  await row.emit('click');
  assert.equal(findClass(group, 'detail-sheet').hidden, false);
  assert.equal(findClass(group, 'detail-pr').getAttribute('href'), pr);
  assert.ok(all(nodes.activeCoordList).some(el => el.getAttribute('data-state') === 'unknown'));
  assert.ok(!all(nodes.idleCoordList).some(el => el.getAttribute('data-state') === 'unknown'));
});

test('copy waits for success and a failed copy reveals the link', async () => {
  let accept;
  let value;
  const clipboard = {writeText(text) {
    value = text;
    return new Promise(resolve => { accept = resolve; });
  }};
  const {app, nodes} = fixture(async () => response(state()), clipboard);
  await app.ready;
  const button = findClass(nodes.decisionList, 'text-action');
  assert.equal(button.textContent, '复制链接');
  const copy = button.emit('click');
  assert.equal(value, link);
  assert.notEqual(nodes.toast.textContent, '已复制链接');
  accept();
  await copy;
  await tick();
  assert.equal(nodes.toast.textContent, '已复制链接');

  for (const unavailable of [undefined, {writeText: async () => { throw Error('clipboard'); }}]) {
    const fallback = fixture(async () => response(state()), unavailable);
    await fallback.app.ready;
    await findClass(fallback.nodes.decisionList, 'text-action').emit('click');
    await tick();
    assert.equal(findClass(fallback.nodes.decisionList, 'copy-fallback').textContent, link);
    assert.notEqual(fallback.nodes.toast.textContent, '已复制链接');
  }
});

test('loading, first failure, and partial empty state use distinct surfaces', async () => {
  const finish = [];
  const {app, nodes} = fixture(() => new Promise(resolve => finish.push(resolve)));
  assert.equal(finish.length, 1, 'mount starts a request before presenting empty data');
  assert.equal(nodes.loadingState.hidden, false);
  finish.shift()(response({...state(), status: 'unavailable', decisions: [], coordinators: []}));
  await app.ready;
  assert.equal(nodes.loadingState.hidden, true);
  assert.equal(nodes.errorState.hidden, false);
  const retry = nodes.retryBtn.emit('click');
  assert.equal(finish.length, 1, 'retry must request current state');
  finish.shift()(response({...state(), decisions: [], coordinators: []}));
  await retry;
  await tick();
  assert.equal(nodes.errorState.hidden, true);
  assert.equal(nodes.emptyState.hidden, false);
  assert.match(nodes.emptyState.textContent + nodes.emptyTitle.textContent + nodes.emptyDesc.textContent,
    /暂时没有找到待答复的问题，部分项目未能读取。/);
  assert.equal(nodes.partialNotice.hidden, false);
  assert.equal(nodes.activeCoordList.textContent, '暂时无法确认整体进度，部分项目未能读取。');
});

test('refresh coalesces requests and preserves lens, expansion and focus', async () => {
  const finish = [];
  const {app, nodes, document} = fixture(() => new Promise(resolve => finish.push(resolve)));
  assert.equal(finish.length, 1, 'first request starts on mounting');
  finish.shift()(response(state()));
  await app.ready;
  await nodes['tab-decisions'].emit('keydown', 'ArrowRight');
  assert.equal(document.activeElement, nodes['tab-progress']);
  const getRow = () => findClass(nodes.activeCoordList, 'coord-row');
  await getRow().emit('click');
  await nodes.idleToggle.emit('click');
  getRow().focus();
  const first = app.refresh();
  const same = app.refresh();
  assert.equal(first, same);
  assert.equal(finish.length, 1);
  assert.equal(nodes.refreshBtn.getAttribute('aria-disabled'), 'true');
  finish.shift()(response(state()));
  await first;
  assert.equal(nodes['lens-progress'].hidden, false);
  assert.equal(getRow().getAttribute('aria-expanded'), 'true');
  assert.equal(nodes.idleToggle.getAttribute('aria-expanded'), 'true');
  assert.equal(document.activeElement, getRow());
  const offline = app.refresh();
  finish.shift()({ok: false, status: 503, json: async () => ({})});
  await offline;
  assert.equal(nodes.syncText.textContent, '未能更新，显示的是上次读取的内容');
  assert.equal(getRow().getAttribute('aria-expanded'), 'true');
  const removed = app.refresh();
  finish.shift()(response({...state(), coordinators: []}));
  await removed;
  assert.equal(document.activeElement, nodes['tab-progress']);
});
