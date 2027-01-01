import assert from 'node:assert/strict';
import test from 'node:test';

import {CLEANUP_FLAGS, acceptCleanup, isCleanupDirty, renderCleanupCards, resolveCleanup} from './web/cleanup.js';
import {acceptPolicyRevision, policyDraft} from './web/profiles.js';
import {messages} from './web/i18n.js';

/** Only what the cards use. */
class Node {
  constructor(tag) { Object.assign(this, {tag, attributes: {}, children: [], disabled: false, hidden: false}); }
  setAttribute(name, value) { this.attributes[name] = value; }
  append(...nodes) { this.children.push(...nodes); }
  prepend(...nodes) { this.children.unshift(...nodes); }
  *walk() { yield this; for (const child of this.children) yield* child.walk(); }
  get text() { return (this.textContent || '') + this.children.map(child => child.text).join(' '); }
}
globalThis.document = {createElement: tag => new Node(tag), createElementNS: (_space, tag) => new Node(tag)};

const NONE = Object.fromEntries(CLEANUP_FLAGS.map(flag => [flag, false]));
const TREE = {...NONE, worktree: true};
const ALL = Object.fromEntries(CLEANUP_FLAGS.map(flag => [flag, true]));

function profile(global = null, project = null, invalid = []) {
  const source = project || invalid.includes('project') ? 'project' : global || invalid.includes('global') ? 'global' : null;
  return {configured: {global, project}, invalid, source,
    effective: invalid.includes(source) ? null : {global, project}[source] ?? null};
}
const view = (task = profile(), changes = {}) => ({revision: 'r1', projectKey: 'p', status: 'ok',
  profiles: {taskCleanup: task, coordinatorCleanup: profile()}, ...changes});

function render(cleanup, scope, {drafts = {}, language = 'en'} = {}) {
  const calls = [];
  const text = messages(language);
  const section = renderCleanupCards({
    state: {cleanup}, scope, scopes: text.scopes, text, drafts,
    onDraft: (...args) => calls.push(['draft', ...args]),
    onSave: (...args) => calls.push(['save', ...args]),
    onReset: (...args) => calls.push(['reset', ...args])
  });
  const nodes = [...section.walk()];
  return {calls, text, section, nodes, get: id => nodes.find(node => node.id === id)};
}

test('a scope shows its own entry, the inherited one, or nothing', () => {
  const both = view(profile(ALL, TREE));
  assert.deepEqual(resolveCleanup(both, 'taskCleanup', 'global').values, ALL);
  assert.deepEqual(resolveCleanup(both, 'taskCleanup', 'project').values, TREE);
  assert.deepEqual(resolveCleanup(both, 'taskCleanup', 'thread').values, TREE);
  const inherited = resolveCleanup(view(profile(ALL)), 'taskCleanup', 'project');
  assert.deepEqual([inherited.values, inherited.source, inherited.hasEntry], [ALL, 'global', false]);
  assert.deepEqual(resolveCleanup(view(), 'taskCleanup', 'project').values, NONE);
});

test('an invalid winning entry shows no values and can be cleared', () => {
  const broken = view(profile(ALL, null, ['project']));
  const found = resolveCleanup(broken, 'taskCleanup', 'project');
  assert.deepEqual([found.values, found.invalid, found.hasEntry, found.editable], [NONE, true, true, true]);
  const page = render(broken, 'project');
  assert.equal(page.get('cleanup-taskCleanup-reset').hidden, false);
  assert.ok(page.section.text.includes(page.text.cleanupInvalidNote));
});

test('threads, tasks, a plain folder and a damaged file are read-only', () => {
  for (const [cleanup, scope, reason] of [
    [view(), 'thread', 'cleanupReadOnly'], [view(), 'task', 'cleanupReadOnly'],
    [view(profile(ALL), {projectKey: ''}), 'project', 'cleanupNoProject'],
    [view(profile(), {status: 'unavailable', revision: null}), 'global', 'cleanupDamaged']
  ]) {
    const page = render(cleanup, scope);
    const boxes = page.nodes.filter(node => node.type === 'checkbox');
    assert.equal(boxes.length, 8);
    assert.ok(boxes.every(box => box.disabled), scope);
    assert.equal(page.get('cleanup-taskCleanup-save'), undefined);
    assert.equal(page.get('cleanup-taskCleanup-reset').hidden, true);
    assert.ok(page.section.text.includes(page.text[reason]), reason);
  }
  assert.equal(render(view(profile(ALL), {projectKey: ''}), 'global').get('cleanup-taskCleanup-worktree').disabled, false);
});

test('each control is a labelled native element with a unique ID', () => {
  for (const language of ['en', 'zh-CN']) {
    const page = render(view(profile(ALL)), 'global', {language});
    const ids = page.nodes.map(node => node.id).filter(Boolean);
    assert.equal(new Set(ids).size, ids.length);
    for (const box of page.nodes.filter(node => node.tag === 'input')) {
      const label = page.nodes.find(node => node.tag === 'label' && node.children.includes(box));
      assert.ok(label.text.trim());
      assert.ok(page.get(box.attributes['aria-describedby']));
    }
    for (const button of page.nodes.filter(node => node.tag === 'button')) {
      assert.equal(button.type, 'button');
      assert.match(button.attributes['aria-label'], language === 'en' ? /Global/ : /全局默认/);
    }
  }
});

test('a draft keeps the revision of its first change', () => {
  const page = render(view(profile(NONE)), 'global');
  const box = page.get('cleanup-taskCleanup-worktree');
  assert.equal(page.get('cleanup-taskCleanup-save').disabled, true);
  box.checked = true;
  box.onchange();
  assert.deepEqual(page.calls, [['draft', 'taskCleanup', {values: TREE, revision: 'r1'}, box.id]]);
  const drafts = {taskCleanup: page.calls[0][2]};
  const later = render(view(profile(NONE), {revision: 'r2'}), 'global', {drafts});
  assert.equal(later.get(box.id).checked, true);
  assert.ok(later.section.text.includes(later.text.unsaved));
  later.get('cleanup-taskCleanup-save').onclick();
  assert.deepEqual(later.calls, [['save', 'taskCleanup', TREE, 'r1', later.text.cleanupProfiles.taskCleanup[0]]]);
});

test('an empty choice can be saved where nothing is stored, and a reset names its card', () => {
  const page = render(view(profile(null, TREE)), 'project');
  page.get('cleanup-coordinatorCleanup-save').onclick();
  page.get('cleanup-taskCleanup-reset').onclick();
  assert.deepEqual(page.calls, [
    ['save', 'coordinatorCleanup', NONE, 'r1', page.text.cleanupProfiles.coordinatorCleanup[0]],
    ['reset', 'taskCleanup', 'r1', page.text.cleanupProfiles.taskCleanup[0]]]);
  assert.equal(page.get('cleanup-coordinatorCleanup-reset').hidden, true);
});

test('C17: a previously rendered cleanup card binds reset to its render-time revision', () => {
  const shared = view(profile(ALL));
  const calls = [];
  const text = messages('en');
  const section = renderCleanupCards({
    state: {cleanup: shared}, scope: 'global', scopes: text.scopes, text, drafts: {},
    onDraft: (...args) => calls.push(['draft', ...args]),
    onSave: (...args) => calls.push(['save', ...args]),
    onReset: (...args) => calls.push(['reset', ...args])
  });
  const reset = [...section.walk()].find(node => node.id === 'cleanup-taskCleanup-reset');
  // Simulate a later snapshot mutating state.cleanup.revision before reset is clicked.
  shared.revision = 'r2';
  reset.onclick();
  assert.deepEqual(calls, [['reset', 'taskCleanup', 'r1', text.cleanupProfiles.taskCleanup[0]]]);
});

test('an own save moves only the drafts of the same revision', () => {
  const state = {cleanup: view()};
  const drafts = {taskCleanup: {values: TREE, revision: 'r1'}, coordinatorCleanup: {values: ALL, revision: 'r0'}};
  assert.equal(isCleanupDirty(state, drafts, 'global'), true);
  acceptCleanup(state, drafts, view(profile(TREE), {revision: 'r2'}));
  assert.equal(drafts.taskCleanup.revision, 'r2');
  assert.equal(drafts.coordinatorCleanup.revision, 'r0');
  assert.equal(isCleanupDirty(state, {taskCleanup: drafts.taskCleanup}, 'global'), false);
  assert.equal(isCleanupDirty({}, drafts, 'global'), false);
});

test('C17: an own cleanup save advances a matching strategy draft revision without masking foreign writes', () => {
  const before = {revision: 'r1', metrics: false, layers: {global: {tier: '', shadow: null}}};
  const after = {revision: 'r2', metrics: false, layers: {global: {tier: '', shadow: null}}};
  const matching = {policy: {...policyDraft(before, 'global', null), tier: 'standard'}};
  acceptPolicyRevision(before, after, matching);
  assert.equal(matching.policy.revision, 'r2');
  assert.equal(matching.policy.tier, 'standard');

  const stale = {policy: {...policyDraft({...before, revision: 'r0'}, 'global', null), tier: 'standard'}};
  acceptPolicyRevision(before, after, stale);
  assert.equal(stale.policy.revision, 'r0');
});
