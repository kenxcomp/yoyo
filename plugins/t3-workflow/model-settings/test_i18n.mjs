import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';

import {messages, panelLanguage} from './web/i18n.js';

test('use the first supported preference across regions and scripts', () => {
  assert.equal(panelLanguage(['fr', 'zh-Hant-TW', 'en']), 'zh-CN');
  assert.equal(panelLanguage(['en-GB', 'zh-CN']), 'en');
  assert.equal(panelLanguage(['ZH-hk', 'en-US']), 'zh-CN');
  assert.equal(panelLanguage(['de', 'ja']), 'en');
  assert.equal(panelLanguage([], 'zh'), 'zh-CN');
  assert.equal(panelLanguage(undefined, 'zh-Hans'), 'zh-CN');
  assert.equal(panelLanguage([]), 'en');
});

test('changing languages preserves scope precedence, role IDs and group sizes', () => {
  function structure(locale) {
    const {scopes, stages} = messages(locale);
    return {
      scopes: Object.keys(scopes),
      roles: stages.flatMap(([stage,, roles]) => roles.map(([role,,, limit]) => [stage, role, limit]))
    };
  }
  const en = structure('en');
  assert.deepEqual(en, structure('zh-CN'));
  assert.deepEqual(en.scopes, ['global', 'project', 'thread', 'task']);
  assert.equal(new Set(en.roles.map(([, role]) => role)).size, 15);
  assert.equal(en.roles.find(([, role]) => role === 'DESIGNERS')[2], 3);
});

test('localize static labels, counts and prompts while keeping user input intact', () => {
  const html = readFileSync(new URL('./web/index.html', import.meta.url), 'utf8');
  const en = messages('en');
  const zh = messages('zh-CN');
  for (const [, key] of html.matchAll(/data-(?:text|icon-label)="([^"]+)"/g)) {
    assert.ok(en[key] && zh[key], key);
    assert.doesNotMatch(en[key], /\p{Script=Han}/u, key);
    assert.match(zh[key], /\p{Script=Han}/u, key);
  }
  assert.equal(en.pending(1), '1 role changed');
  assert.equal(en.pending(2), '2 roles changed');
  assert.equal(zh.pending(2), '2 个角色待保存');
  for (const ui of [en, zh]) {
    const name = 'Release 发布 <1>';
    assert.ok(ui.preview(name, ui.scopes.task).includes(name));
    assert.ok(ui.deletePrompt(name).includes(name));
  }
});

import {assignments, candidateLabel} from './web/profiles.js';
import {profileCopy} from './web/profile-copy.js';

test('disabled global leader and highest confirmed model keep global and local ranks in both languages', () => {
  const selection = {provider:'included', model:'B'};
  const leader = {provider:'other', model:'A', rank:1, reason:'unsubscribed'};
  const chosen = {...selection, rank:3, localRank:1, reason:''};
  for (const locale of ['en', 'zh-CN']) {
    const text = profileCopy(locale);
    const first = candidateLabel(leader, selection, text);
    assert.equal(first.disabled, true);
    assert.equal(first.selected, false);
    assert.ok(first.label.includes(text.reasons.unsubscribed));
    const third = candidateLabel(chosen, selection, text);
    assert.equal(third.selected, true);
    assert.equal(third.disabled, false);
    assert.match(third.label, /#3.*#1/);
    for (const group of ['modes','tiers','reasons','status','problems']) {
      for (const copy of Object.values(text[group])) {
        assert.equal(/\p{Script=Han}/u.test(copy), locale === 'zh-CN');
      }
    }
  }
});

test('profile copy excludes coordinator, handoff, empty selections and stale evidence', () => {
  const choice = {provider:'included', model:'B'};
  const role = {best:{selection:choice}, value:{selection:null}};
  const result = {status:'ok', roles:{HOST:role, COORDINATOR:role, HANDOFF:role}};
  assert.deepEqual(assignments(result, 'best'), {HOST:choice});
  assert.deepEqual(assignments(result, 'value'), {});
  assert.deepEqual(assignments({...result, status:'expired'}, 'best'), {});
});

import {canChangeConfirmation, supportsRole} from './web/profiles.js';

test('manual confirmation stays revocable and explicit route denials disable Custom', () => {
  const denied = {access:'unauthorized'};
  assert.equal(canChangeConfirmation(denied, true), true);
  assert.equal(canChangeConfirmation(denied, false), false);
  assert.equal(canChangeConfirmation({access:'unknown'}, false), true);
  assert.equal(supportsRole(denied, 'BLUE'), false);
  assert.equal(supportsRole({access:'temporary'}, 'BLUE'), false);
  assert.equal(supportsRole({roles:['RED']}, 'BLUE'), false);
  assert.equal(supportsRole({roles:['RED']}, 'RED'), true);
  assert.equal(supportsRole({}, 'HOST'), true);
});

import {policyDraft, consume, resetProfile, personalAssignments, loadPersonalState, personalStatus} from './web/profiles.js';

test('personalAssignments includes only ready assignable roles', () => {
  const pick = {provider:'codex', model:'gpt-6.2-sol', effort:'xhigh', effortKey:'reasoningEffort'};
  const personal = {
    roles: {
      HOST: {status:'ready', selection:pick},
      UI_A: {status:'collecting', selection:null},
      COORDINATOR: {status:'ready', selection:pick},
    }
  };
  assert.deepEqual(personalAssignments(personal), {HOST: pick});
  assert.deepEqual(personalAssignments(null), {});
  for (const locale of ['en', 'zh-CN']) {
    const text = profileCopy(locale);
    assert.equal(/\p{Script=Han}/u.test(text.personalTitle), locale === 'zh-CN');
    assert.equal(/\p{Script=Han}/u.test(text.personalApply), locale === 'zh-CN');
    assert.equal(/\p{Script=Han}/u.test(text.personalApplyRole), locale === 'zh-CN');
    assert.equal(/\p{Script=Han}/u.test(text.personalSwapTogether), locale === 'zh-CN');
    assert.equal(/\p{Script=Han}/u.test(text.personalLoading), locale === 'zh-CN');
    assert.equal(/\p{Script=Han}/u.test(text.personalLoadError), locale === 'zh-CN');
    assert.equal(/\p{Script=Han}/u.test(text.personalRetry), locale === 'zh-CN');
    assert.equal(/\p{Script=Han}/u.test(text.personalUnknownEffort), locale === 'zh-CN');
    assert.equal(/\p{Script=Han}/u.test(text.personalDefaultEffort), locale === 'zh-CN');
  }
  const lazyState = {personal: null};
  assert.equal(consume({personal: {project: personal}}, 'personalPreview', lazyState), true);
  assert.deepEqual(lazyState.personal, {project: personal});
  resetProfile();
});

test('loadPersonalState terminates on null payload, exits loading on error, and discards stale reset', async () => {
  resetProfile();
  const s1 = {personal: null};
  let updates = 0;
  const ok = await loadPersonalState(s1, async () => ({personal: null}), () => { updates += 1; });
  assert.equal(ok, true);
  assert.equal(s1.personal, null);
  assert.equal(personalStatus(), 'loaded');
  assert.equal(updates, 2);

  resetProfile();
  const s2 = {personal: null};
  const failed = await loadPersonalState(s2, async () => { throw new Error('boom'); }, () => {});
  assert.equal(failed, false);
  assert.equal(personalStatus(), 'error');

  resetProfile();
  let resolveSlow;
  const slow = loadPersonalState({personal: null}, () => new Promise(r => { resolveSlow = r; }), () => {});
  resetProfile();
  resolveSlow({personal: {project: {totalComparisons: 9}}});
  assert.equal(await slow, false);
  assert.equal(personalStatus(), 'idle');
  resetProfile();
});

test('a pending strategy keeps its original revision across an unrelated preset save', () => {
  const policy = {revision:'first', metrics:false, layers:{global:{tier:'deep'}}};
  const edited = {...policyDraft(policy, 'global'), tier:'standard'};
  const latest = {...policy, metrics:true, revision:'second'};
  assert.equal(policyDraft(latest, 'global', edited).revision, 'first');
  assert.equal(policyDraft(latest, 'global').revision, 'second');
});

test('preview updates active version after a concurrent evidence refresh', () => {
  const state = {recommendation:{version:'old'}};
  const result = {version:'old', active:{version:'new'}};
  assert.equal(consume(result, 'preview', state), true);
  assert.equal(state.recommendation.version, 'new');
  resetProfile();
});
