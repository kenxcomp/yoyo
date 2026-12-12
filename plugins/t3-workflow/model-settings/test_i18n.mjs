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
  assert.equal(new Set(en.roles.map(([, role]) => role)).size, 14);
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
