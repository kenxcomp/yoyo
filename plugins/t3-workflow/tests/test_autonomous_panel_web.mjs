import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';

import {
  confirmBody, createBody, errorText, evidenceText, formatTime, idleText, pages, patrolStateText, progressText, ruleActions,
  ruleControl, safeLink
} from '../autonomous_audit/web/app.js';

const read = name => readFileSync(new URL(`../autonomous_audit/web/${name}`, import.meta.url), 'utf8');
const state = (changes = {}) => ({session: {scoped: false}, rules: {error: null, items: []}, ...changes});
const row = (changes = {}) => ({category: 'product-fork', eligible: true, ineligibleReason: '', rule: null, ...changes});

test('only http and https become links', () => {
  assert.equal(safeLink('https://example.invalid/a'), 'https://example.invalid/a');
  assert.equal(safeLink('http://example.invalid'), 'http://example.invalid/');
  for (const value of ['javascript:alert(1)', ' JaVaScRiPt:alert(1)', 'java\nscript:alert(1)', 'data:text/html,x',
    't3://thread/1', 'file:///etc/passwd', '//example.invalid', 'thread-1', '', null, undefined]) {
    assert.equal(safeLink(value), '', String(value));
  }
});

test('untrusted text can only reach the page as text', () => {
  const source = read('app.js');
  assert.doesNotMatch(source, /innerHTML|outerHTML|insertAdjacentHTML|document\.write|createContextualFragment|DOMParser|\beval\(|new Function/);
  assert.equal(source.match(/el\('a'/g).length, 1, 'links are created in one place');
  assert.match(source, /const href = safeLink\(item\.threadLink\);[^}]+href \? el\('a', \{href, /);
});

test('confirm sends exactly the IDs and digests on the page', () => {
  const decisions = [{id: 'AD-001', digest: 'a', summary: 'x'}, {id: 'AD-002', digest: 'b', correctionPrompt: 'y'}];
  assert.deepEqual(confirmBody({category: 'c', decisions, confirmed: false}),
    {action: 'confirm', category: 'c', decisions: [{id: 'AD-001', digest: 'a'}, {id: 'AD-002', digest: 'b'}]});
  assert.equal(progressText({confirmed: 1, total: 3}), '已确认 1 / 3 类');
});

test('a new rule uses the scope chosen at that moment and defaults to this project', () => {
  const chosen = new Map();
  assert.deepEqual(createBody('product-fork', chosen, 'd'),
    {action: 'rule.create', category: 'product-fork', scope: 'project', digest: 'd'});
  chosen.set('product-fork', 'global');
  assert.equal(createBody('product-fork', chosen, 'd').scope, 'global');
  assert.equal(createBody('p0-defect', chosen, 'd').scope, 'project');
});

test('a rule control appears only where a rule can apply', () => {
  assert.equal(ruleControl(row(), state()).kind, 'off');
  const merge = ruleControl(row({eligible: false, ineligibleReason: '目标分支'}), state());
  assert.deepEqual(merge, {kind: 'note', text: '目标分支'});
  assert.match(ruleControl(row(), state({session: {scoped: true}})).text, /限定范围/);
  assert.match(ruleControl(row(), state({rules: {error: 'x', items: []}})).text, /不可用/);
  const on = ruleControl(row({rule: {scope: 'project'}}), state());
  assert.deepEqual([on.kind, on.scope, on.target], ['on', 'project', 'global']);
});

test('the page says before a revocation that a global rule will apply', () => {
  const both = ['project', 'global'].map(scope => ({category: 'product-fork', scope}));
  const project = ruleActions('product-fork', 'project', both);
  assert.equal(project.target, '', 'a move into an occupied scope is not offered');
  assert.match(project.note, /撤销本条后会改用/);
  assert.match(ruleActions('product-fork', 'global', both).note, /不生效/);
  assert.match(ruleActions('product-fork', 'global', []).note, /其他项目/);
  assert.deepEqual(ruleActions('other', 'project', both), {scope: 'project', target: 'global', note: ''});
});

test('paging covers the first, middle and last page', () => {
  const at = (offset, count) => pages({total: 45, offset, limit: 20, items: Array(count)});
  assert.deepEqual(at(0, 20), {text: '第 1–20 条，共 45 条', previous: null, next: 20});
  assert.deepEqual(at(20, 20), {text: '第 21–40 条，共 45 条', previous: 0, next: 40});
  assert.deepEqual(at(40, 5), {text: '第 41–45 条，共 45 条', previous: 20, next: null});
  assert.deepEqual(pages({total: 0, offset: 0, limit: 20, items: []}), {text: '', previous: null, next: null});
});

test('odd recorded values stay readable', () => {
  assert.equal(evidenceText({file: 'a.py:1', tests: ['x']}), 'file: a.py:1\ntests: ["x"]');
  assert.equal(evidenceText('<b>'), '<b>');
  assert.equal(evidenceText(null), '');
  assert.equal(formatTime('not a time'), 'not a time');
  assert.equal(formatTime(''), '');
  assert.match(formatTime('2026-01-02T03:04:05Z'), /2026/);
});

test('an idle heartbeat shows its five counts, and an unknown patrol state stays readable', () => {
  const counts = {openTasks: 0, openDecisions: 0, openCommands: 0, pendingDeliveries: 0, openPullRequests: 0};
  assert.equal(idleText(counts), '未完成任务 0 · 待决策 0 · 未完成命令 0 · 待处理投递 0 · 未合并 PR 0');
  assert.match(idleText(undefined), /未完成任务/);
  assert.deepEqual(['active', 'idle_paused', '<x>'].map(patrolStateText), ['巡检中', '空闲暂停', '<x>']);
});

test('errors explain what to do', () => {
  assert.match(errorText(403, 'Invalid panel token.'), /重新打开/);
  assert.match(errorText(500, 'disk'), /刷新后核对.*disk/);
  assert.equal(errorText(409, '页面已更新'), '页面已更新');
});

test('the page has every element the script uses, and names its regions', () => {
  const html = read('index.html');
  const ids = new Set([...html.matchAll(/\bid="([^"]+)"/g)].map(match => match[1]));
  const script = read('app.js');
  for (const [, id] of script.matchAll(/(?:\$|fill)\('([^']+)'/g)) assert.ok(ids.has(id), id);
  for (const [, id] of html.matchAll(/aria-labelledby="([^"]+)"/g)) assert.ok(ids.has(id), id);
  assert.match(html, /id="live"[^>]*role="status"/);
  assert.match(html, /id="alert"[^>]*role="alert"/);
  // An anchor link would replace the token in the URL fragment.
  assert.doesNotMatch(html + script, /href="#|\sstyle=|\son\w+="/);
});

test('category confirm control lives in the bottom-right card footer, not the top header', () => {
  const script = read('app.js');
  const css = read('audit.css');
  const cardFn = script.match(/function categoryCard[\s\S]*?\n\}/)?.[0] || '';
  assert.ok(cardFn.includes("class: 'category-foot'"));
  assert.ok(cardFn.includes("class: 'category-confirm'"));
  assert.ok(cardFn.indexOf('row.decisions.map') < cardFn.indexOf("class: 'category-foot'"));
  assert.ok(cardFn.indexOf('ruleArea(row)') < cardFn.indexOf("class: 'category-confirm'"));
  assert.match(css, /\.category-foot\s*\{[^}]*align-items:\s*flex-end;[^}]*justify-content:\s*space-between;/);
  assert.match(css, /\.category-confirm\s*\{[^}]*margin-left:\s*auto;/);
});
