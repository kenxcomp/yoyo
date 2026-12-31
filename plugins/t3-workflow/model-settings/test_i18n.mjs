import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import test from 'node:test';

import {messages, panelLanguage, preferredLanguage} from './web/i18n.js';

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

import {canChangeConfirmation, manualActions, supportsRole} from './web/profiles.js';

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

import {policyDraft, consume, resetProfile, personalAssignments, loadPersonalState, personalStatus, refreshPrompt, sameChoice, roleRecommendations} from './web/profiles.js';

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

test('research preferences copy and refreshPrompt localize cleanly in both languages', () => {
  const research = {
    references: [
      {label: 'Arena', url: 'https://arena.ai/leaderboard'},
      {label: "Theo's benchmark", url: ''}
    ],
    excludedReferences: ['Terminal-Bench']
  };
  for (const locale of ['en', 'zh-CN']) {
    const text = profileCopy(locale);
    for (const key of ['researchTitle', 'researchHint', 'consentLabel', 'consentGrant',
      'consentRevoke', 'consentDeny', 'notifyOnRefresh', 'preferredRefs', 'excludedRefs']) {
      assert.equal(/\p{Script=Han}/u.test(text[key]), locale === 'zh-CN', `${locale}.${key}`);
    }
    for (const copy of Object.values(text.consents)) {
      assert.equal(/\p{Script=Han}/u.test(copy), locale === 'zh-CN');
    }
    assert.equal(refreshPrompt({references: [], excludedReferences: []}, text), text.command);
    const prompt = refreshPrompt(research, text);
    assert.ok(prompt.includes('https://arena.ai/leaderboard'));
    assert.ok(prompt.includes("Theo's benchmark"));
    assert.ok(prompt.includes('Terminal-Bench'));
  }
});

test('preferredLanguage honors saved manual language toggle and falls back to browser', () => {
  assert.equal(preferredLanguage('zh-CN', ['en-US'], 'en'), 'zh-CN');
  assert.equal(preferredLanguage('en', ['zh-CN'], 'zh'), 'en');
  assert.equal(preferredLanguage(null, ['zh-Hans'], 'en'), 'zh-CN');
  assert.equal(preferredLanguage('fr', ['en-GB'], 'en'), 'en');
  for (const locale of ['en', 'zh-CN']) {
    const text = profileCopy(locale);
    assert.equal(/\p{Script=Han}/u.test(text.accessSummary(1, 3)), locale === 'zh-CN');
    assert.equal(/\p{Script=Han}/u.test(text.confirmAll), locale === 'zh-CN');
    assert.equal(/\p{Script=Han}/u.test(text.revokeAll), locale === 'zh-CN');
    assert.equal(/\p{Script=Han}/u.test(text.scoreLabel), locale === 'zh-CN');
    assert.equal(/\p{Script=Han}/u.test(text.costPerTask), locale === 'zh-CN');
    assert.equal(/\p{Script=Han}/u.test(text.minScore(980, 'Elo')), locale === 'zh-CN');
    assert.equal(/\p{Script=Han}/u.test(text.shortBest), locale === 'zh-CN');
    assert.equal(/\p{Script=Han}/u.test(text.shortValue), locale === 'zh-CN');
    assert.equal(/\p{Script=Han}/u.test(text.inlineHint), locale === 'zh-CN');
    assert.equal(/\p{Script=Han}/u.test(text.demotedNotice), locale === 'zh-CN');
  }
});

test('roleRecommendations returns #1 best and value picks with distinct UI_A/UI_B pairs and selectedQuality', () => {
  const a = {provider: 'codex', model: 'gpt-6.3-astra', effort: 'high', effortKey: 'reasoningEffort', metricKind: 'leaderboard', unit: 'Elo', quality: 1219, selectedQuality: 1219, cost: 1.47, reason: ''};
  const b = {provider: 'claudeAgent', model: 'claude-opus-5-5', effort: 'high', effortKey: 'effort', metricKind: 'leaderboard', unit: 'Elo', quality: 1052, selectedQuality: 1052, cost: 1.97, reason: ''};
  const c = {provider: 'codex', model: 'gpt-6.2-sol', effort: 'medium', effortKey: 'reasoningEffort', metricKind: 'leaderboard', unit: 'Elo', quality: 1100, selectedQuality: 974, cost: 0.62, reason: ''};
  assert.equal(sameChoice(a, {...a}), true);
  assert.equal(sameChoice(a, {...a, effort: 'medium'}), false);
  assert.equal(sameChoice([a, b, c], [c, a, b]), true);

  const result = {
    status: 'ok',
    roles: {
      HOST: {
        best: {selection: a, ranking: [a, b, c]},
        value: {selection: c, ranking: [c, a, b]},
      },
      UI_A: {
        best: {selection: a, ranking: [a, b]},
        value: {selection: c, ranking: [c, b]},
      },
      UI_B: {
        best: {selection: a, ranking: [{...a, localRank: 1}, {...b, localRank: 2}]},
        value: {selection: c, ranking: [{...c, localRank: 1}, {...b, localRank: 2}]},
      },
    }
  };
  const hostRec = roleRecommendations(result, 'HOST');
  assert.equal(hostRec.best.shortLabel, 'gpt-6.3-astra · high');
  assert.equal(hostRec.best.metric, '1219 Elo · $1.47');
  assert.equal(hostRec.value.shortLabel, 'gpt-6.2-sol · medium');
  assert.equal(hostRec.value.metric, '974 Elo · $0.62');

  const uiARec = roleRecommendations(result, 'UI_A');
  const uiBRec = roleRecommendations(result, 'UI_B');
  assert.equal(uiARec.best.selection.model, 'gpt-6.3-astra');
  assert.equal(uiBRec.best.selection.model, 'claude-opus-5-5');
});

test('manual provider controls offer confirm and revoke independently', () => {
  assert.deepEqual(manualActions({hasManual:true, manualPending:1, manualSaved:2}), {confirm:true, revoke:true});
  assert.deepEqual(manualActions({hasManual:true, manualPending:0, manualSaved:1}), {confirm:false, revoke:true});
  assert.deepEqual(manualActions({hasManual:true, manualPending:2, manualSaved:0}), {confirm:true, revoke:false});
  assert.deepEqual(manualActions({hasManual:false, manualPending:0, manualSaved:0}), {confirm:false, revoke:false});
  assert.deepEqual(manualActions({hasManual:false, manualPending:0, manualSaved:1}), {confirm:false, revoke:true});
});

test('UI_B fallback picks the best locally usable alternative', () => {
  const pick = (model, rank, localRank, reason) => ({provider:'p', model, effortKey:'effort', effort:'high', rank, localRank, reason});
  const shared = pick('shared', 1, 1);
  const ui = sel => ({best:{selection:sel, ranking:[shared, pick('globalSecond', 2, 3), pick('blocked', 3, null, 'unsubscribed'), pick('localSecond', 4, 2)]}});
  const result = {status:'ok', roles:{UI_A:ui(shared), UI_B:ui(shared)}};
  assert.equal(assignments(result, 'best').UI_B.model, 'localSecond');
});

import {resolveUiDesign} from './web/ui-mode.js';

test('resolveUiDesign follows scope precedence and UI design mode copy localizes cleanly', () => {
  for (const locale of ['en', 'zh-CN']) {
    const text = messages(locale);
    const pText = profileCopy(locale);
    for (const key of [
      'uiModeTitle', 'uiModeDesc', 'uiModeDualTitle', 'uiModeDualTag', 'uiModeDualDesc',
      'uiModeExtTitle', 'uiModeExtTag', 'uiModeExtDesc', 'uiModeExtActiveNote',
      'uiPromptLabel', 'uiPromptPlaceholder', 'uiPromptSave', 'uiPromptReset', 'uiFallbackTag'
    ]) {
      assert.equal(/\p{Script=Han}/u.test(text[key]), locale === 'zh-CN', `${locale}.${key}`);
    }
    assert.equal(/\p{Script=Han}/u.test(pText.uiMode), locale === 'zh-CN');
    for (const copy of Object.values(pText.uiModes)) {
      assert.equal(/\p{Script=Han}/u.test(copy), locale === 'zh-CN');
    }
    assert.equal(/\p{Script=Han}/u.test(text.uiModeSaved(text.scopes.project, text.uiModeExtTitle)), locale === 'zh-CN');
    assert.equal(/\p{Script=Han}/u.test(text.uiModeReset(text.scopes.project)), locale === 'zh-CN');
    assert.equal(/\p{Script=Han}/u.test(text.uiPromptSaved(text.scopes.project)), locale === 'zh-CN');
    assert.equal(/\p{Script=Han}/u.test(text.uiPromptResetDone(text.scopes.project)), locale === 'zh-CN');
  }

  const en = messages('en');
  const policy = {
    layers: {
      global: {uiDesign: 'external-handoff', uiDesignPrompt: 'Global HIG note'},
      project: {uiDesignPrompt: ''},
      thread: {uiDesign: 'dual-model'},
      task: {}
    }
  };
  const atGlobal = resolveUiDesign(policy, 'global', en.scopes, en);
  assert.equal(atGlobal.mode, 'external-handoff');
  assert.equal(atGlobal.modeKind, 'explicit');
  assert.equal(atGlobal.modeExplicit, true);
  assert.equal(atGlobal.prompt, 'Global HIG note');
  assert.equal(atGlobal.promptExplicit, true);

  const atProject = resolveUiDesign(policy, 'project', en.scopes, en);
  assert.equal(atProject.mode, 'external-handoff');
  assert.equal(atProject.modeKind, 'inherit');
  assert.equal(atProject.modeExplicit, false);
  assert.equal(atProject.prompt, '');
  assert.equal(atProject.promptKind, 'explicit');
  assert.equal(atProject.promptExplicit, true);

  const atTask = resolveUiDesign(policy, 'task', en.scopes, en);
  assert.equal(atTask.mode, 'dual-model');
  assert.equal(atTask.modeKind, 'inherit');
  assert.equal(atTask.modeSource, en.from(en.scopes.thread));
  assert.equal(atTask.prompt, '');
  assert.equal(atTask.promptKind, 'inherit');

  const empty = resolveUiDesign({layers: {global: {}, project: {}, thread: {}, task: {}}}, 'project', en.scopes, en);
  assert.equal(empty.mode, 'dual-model');
  assert.equal(empty.modeKind, 'base');
  assert.equal(empty.modeExplicit, false);
  assert.equal(empty.prompt, '');
  assert.equal(empty.promptKind, 'none');
});

test('the cleanup cards have complete texts in both languages', () => {
  const flat = value => typeof value === 'function' ? value('N', 'S')
    : value && typeof value === 'object' ? Object.values(value).map(flat).join(' ') : value;
  const [en, zh] = ['en', 'zh-CN'].map(messages);
  const keys = Object.keys(en).filter(key => key.startsWith('cleanup'));
  assert.ok(keys.length > 15);
  assert.deepEqual(keys, Object.keys(zh).filter(key => key.startsWith('cleanup')));
  for (const key of keys) {
    assert.doesNotMatch(flat(en[key]), /\p{Script=Han}/u, key);
    assert.match(flat(zh[key]), /\p{Script=Han}/u, key);
  }
  for (const text of [en, zh]) {
    assert.deepEqual(Object.keys(text.cleanupProfiles), ['taskCleanup', 'coordinatorCleanup']);
    assert.deepEqual(Object.keys(text.cleanupFlags), ['worktree', 'localBranch', 'remoteBranch', 'dontAskAgain']);
  }
});
