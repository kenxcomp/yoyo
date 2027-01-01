import {acceptPolicyRevision, activeRecommendation, consume, pendingPolicy, renderProfiles, resetProfile, roleRecommendations, sameChoice, supportsRole} from './profiles.js';
import {profileCopy} from './profile-copy.js';
import {acceptCleanup, isCleanupDirty, renderCleanupCards} from './cleanup.js';
import {element, field, hue, icon} from './elements.js';
import {localizeDocument, preferredLanguage} from './i18n.js';
import {renderUiDesignCard, resolveUiDesign} from './ui-mode.js';

const $ = selector => document.querySelector(selector);
let text, stages, scopes, keys, roles;
let retryAvailable = false;

const pad = n => String(n).padStart(2, '0');
let state, scope, draft, busy = false, preview = '', timer, uiPromptDraft = null, cleanupDrafts = {};
function uiPromptDirty() {
  if (!state?.policy || uiPromptDraft === null) return false;
  const saved = resolveUiDesign(state.policy, scope, scopes, text).prompt;
  return uiPromptDraft.trim() !== saved.trim();
}
const sideDrafts = () => pendingPolicy() || uiPromptDirty() || isCleanupDirty(state, cleanupDrafts, scope);
function equal(a,b) {
  if (Array.isArray(a)) return Array.isArray(b) && a.length === b.length && a.every((v,i) => equal(v,b[i]));
  return a === b || (match(a,b) && a.effort === b.effort);
}
const changed = id => !equal(draft[id], state.layers[scope]?.[id]);
const dirty = () => state && roles.some(([id]) => changed(id));
const match = (a,b) => a && b && a.provider === b.provider && a.model === b.model;
const selected = model => ({provider:model.provider, model:model.model, effort:model.defaultEffort || ''});

function notify(message, error = false, retry = false) {
  retryAvailable = retry;
  clearTimeout(timer);
  const status = $('#status');
  status.hidden = false;
  status.classList.toggle('error', error);
  status.setAttribute('aria-live', error ? 'assertive' : 'polite');
  status.replaceChildren(element('span', '', message));
  if (retry) {
    const again = element('button', 'toast-btn', text.retry);
    again.onclick = () => { status.hidden = true; if (discard()) request(); };
    status.append(again);
  }
  if (error) {
    const close = element('button', 'toast-btn', text.close);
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

async function request(body, notice) {
  if (busy) return;
  lock(true);
  $('#status').hidden = true;
  const language = document.documentElement.lang;
  let conflict = false;
  if (!state) $('#loadMessage').textContent = text.loading;
  try {
    const options = {headers:{
      'X-Panel-Token': location.hash.slice(1),
      'Accept-Language': language
    }};
    if (body) {
      options.method = 'POST';
      options.headers['Content-Type'] = 'application/json';
      options.body = JSON.stringify({...body, revision:state.revision});
    }
    const response = await fetch('/api/state', options);
    conflict = response.status === 409;
    const data = await response.json();
    if (!response.ok) {
      const detail = language === document.documentElement.lang && data.error;
      throw new Error(detail || (conflict ? text.conflict : text.tryAgain));
    }
    if (body?.action === 'cleanup') {
      delete cleanupDrafts[body.profile];
      const matched = body.cleanupRevision === state.cleanup?.revision;
      acceptCleanup(state, cleanupDrafts, data.cleanup);
      if (matched) acceptPolicyRevision(state.policy, data.policy);
      state.policy = data.policy;
      renderCleanup();
      notify(notice);
      return profilePanel();
    }
    if (body?.action === 'policy') {
      acceptCleanup(state, cleanupDrafts, data.cleanup);
      renderCleanup();
    }
    if (body && consume(data, body.action, state, notify, notice)) {
      if (body.action === 'policy' && Object.hasOwn(body, 'uiDesignPrompt')) uiPromptDraft = null;
      if (body.action === 'preview' || body.action === 'policy') renderGroups();
      return profilePanel();
    }
    state = data;
    $('#loading').hidden = true;
    $('#editor').hidden = false;
    $('#commit').hidden = false;
    $('#catalog').textContent = text.catalog(state.models.length);
    if (!body || !['delete','preset'].includes(body.action)) {
      selectScope(scope || state.scope || 'global');
      if (body) notify(text.saved(scopes[scope]));
    } else {
      if (body.action === 'delete' && preview === body.name) {
        selectScope(scope);
      } else {
        renderScopes();
        renderPresets();
        renderCleanup();
        updateSummary();
      }
      notify(body.action === 'delete' ? text.deleted : text.presetSaved(body.name));
    }
  } catch (error) {
    if (!state) $('#loadMessage').textContent = text.unavailable;
    const offline = error instanceof TypeError;
    const message = error instanceof SyntaxError ? text.tryAgain : error.message;
    notify(offline ? text.offline : message, true, conflict);
  } finally {
    lock(false);
  }
}

function resolve(id, useDraft = true) {
  let value, source, kind = 'none';
  for (const key of keys) {
    const base = state.base[key]?.[id];
    const layer = (useDraft && key === scope ? draft : state.layers[key])?.[id];
    if (base) {
      value = base;
      const origin = state.base.nativeRoles?.includes(id) ? text.plugin : text.builtin;
      [source, kind] = key === 'global' ? [origin, 'base'] : [text.repo, 'repo'];
    }
    if (layer) {
      value = layer;
      [source, kind] = key === scope ? [text.setHere, 'explicit'] : [text.from(scopes[key]), 'inherit'];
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
    const required = key === 'task' ? text.requiredIds : scopes[key];
    option.title = option.disabled ? text.requires(required) : text.descriptions[key];
    option.querySelector('.count').textContent = option.disabled ? text.missing : count ? text.count(count) : '—';
  });
  const chain = $('#chain');
  chain.replaceChildren();
  const steps = [['base', text.base], ...keys.map(key => [key, scopes[key]]), ['call', text.dispatch]];
  if (Object.keys(state.base.project).length) steps.splice(2, 0, ['repo', text.repo]);
  const at = steps.findIndex(([key]) => key === scope);
  steps.forEach(([key, label], i) => {
    const item = element('li', i === at ? 'now' : i > at && key !== 'call' ? 'after' : '', label);
    if (i === at) item.setAttribute('aria-current', 'step');
    if (keys.includes(key) && !available(key)) item.classList.add('off');
    chain.append(item);
  });
}

function selectScope(key) {
  resetProfile();
  scope = key;
  draft = {...state.layers[key]};
  preview = '';
  uiPromptDraft = null;
  cleanupDrafts = {};
  renderEditor();
}

function renderEditor() {
  renderScopes();
  $('#eyebrow').textContent = text.editing + (keys.indexOf(scope) + 1);
  $('#scopeName').textContent = scopes[scope];
  $('#context').textContent = text.descriptions[scope];
  $('#contextPath').textContent = scope === 'global' ? text.allProjects : state[scope];
  renderPresets();
  renderGroups();
  renderCleanup();
  profilePanel();
}

function renderCleanup(focus) {
  const box = $('#cleanup');
  box.hidden = !state.cleanup;
  if (!state.cleanup) return;
  box.replaceChildren(renderCleanupCards({
    state, scope, scopes, text, drafts: cleanupDrafts,
    onDraft: (workflow, draft, id) => { cleanupDrafts[workflow] = draft; renderCleanup(id); },
    onSave: (profile, value, cleanupRevision, name) =>
      request({action:'cleanup', profile, scope, value, cleanupRevision}, text.cleanupSaved(name, scopes[scope])),
    onReset: (profile, cleanupRevision, name) => {
      if (confirm(text.cleanupResetPrompt(name, scopes[scope]))) {
        request({action:'cleanup', profile, scope, value:null, cleanupRevision},
          text.cleanupResetDone(name, scopes[scope]));
      }
    }
  }));
  document.getElementById(focus)?.focus({preventScroll:true});
}

function profilePanel() {
  renderProfiles({
    state, scope, roles, request, discard,
    current: id => resolve(id, true).value,
    savedCurrent: id => resolve(id, false).value,
    selectChoice(choices) {
      draft = {...draft, ...choices};
      preview = '';
      renderGroups();
      updateSummary();
      profilePanel();
    },
    copy(choices) {
      draft = {...draft, ...choices};
      preview = '';
      resetProfile(true);
      renderEditor();
      $('#groups').scrollIntoView({block:'start'});
    }
  });
}

function renderPresets() {
  const presets = $('#presets');
  const names = Object.keys(state.presets);
  presets.replaceChildren(new Option(names.length ? text.choosePreset : text.emptyPresets, ''));
  for (const name of names) presets.add(new Option(name, name));
  presets.value = preview;
  $('#delete').disabled = !preview;
}

function updateSummary() {
  const count = roles.filter(([id]) => changed(id)).length;
  const invalid = document.querySelectorAll('#groups .invalid').length;
  $('#summary').textContent = scopes[scope] + ' · ' + (count ? text.pending(count) : text.synced);
  $('#notice').textContent = invalid
    ? text.invalid(invalid)
    : count ? text.next : text.clean;
  $('#commit').classList.toggle('has-changes', !!count);
  $('#commit').classList.toggle('has-error', !!invalid);
  $('#save').disabled = !!invalid || !count;
  const unavailable = !!invalid || !!$('#groups .warning');
  $('#create').disabled = unavailable;
  $('#create').title = unavailable ? text.fixPreset : '';
  $('#reset').disabled = !count && !preview;
  $('#preview').hidden = !preview;
  $('#preview').textContent = text.preview(preview, scopes[scope]);
  for (const [stage,, members] of stages) {
    const n = members.filter(([id]) => changed(id)).length;
    const explicit = members.filter(([role]) => draft[role]).length;
    $('#' + stage + ' .group-count').textContent =
      text.roles(members.length) + (explicit ? ' · ' + text.overrides(explicit) : '');
    const badge = document.querySelector('nav [data-stage="' + stage + '"] .pending');
    badge.textContent = n ? String(n) : '';
    badge.hidden = !n;
    badge.title = text.pending(n);
  }
}

function renderSlot(meta, values, index, box) {
  const [id, label,, max] = meta;
  const slot = values[index];
  const row = element('div', 'slot');
  const name = label + (max ? ' ' + text.member + (index + 1) : '');
  const model = element('select', 'model');
  model.setAttribute('aria-label', text.modelLabel(name));
  model.id = id + index;
  const effort = element('select', 'effort');
  effort.setAttribute('aria-label', text.effortLabel(name));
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
    option.disabled = !supportsRole(candidate, id) || values.some((other, j) => index !== j && match(other, candidate));
    groups.get(candidate.provider).append(option);
  });
  const current = state.models.findIndex(candidate => match(candidate, slot));
  const spec = state.models[current];
  const duplicate = values.some((other, j) => index !== j && match(other, slot));
  if (!spec) {
    const fallback = new Option(slot?.model || text.chooseModel, -1);
    fallback.disabled = true;
    model.add(fallback);
  }
  model.value = String(current);
  const choices = spec?.efforts || [];
  for (const choice of choices) effort.add(new Option(choice, choice));
  const invalidEffort = choices.length ? !choices.includes(slot?.effort) : !!slot?.effort;
  if (!choices.length) effort.add(new Option(text.defaultEffort, ''));
  if (invalidEffort) effort.add(new Option((slot?.effort || text.choose) + ' ⚠', slot?.effort || ''));
  effort.value = slot?.effort || '';
  effort.disabled = !spec || (!choices.length && !invalidEffort);
  const issue = !supportsRole(spec, id) ? text.noModel : duplicate ? text.duplicate : invalidEffort ? text.noEffort : '';
  const modelField = field(slot?.provider || text.unset, model, 'model-field');
  modelField.tag.classList.add('provider');
  modelField.box.style.setProperty('--hue', hue(slot?.provider));
  const effortField = field(text.effort, effort, 'effort-field');
  if (max) {
    const head = element('div', 'slot-head');
    head.append(element('span', 'slot-index', text.member + pad(index + 1)));
    if (max === 8) {
      const remove = element('button', 'icon-btn small danger');
      remove.append(icon('minus'));
      remove.setAttribute('aria-label', text.remove(name));
      remove.title = values.length <= 1 ? text.minimum : text.removeMember;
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
    const note = element('p', 'issue', issue + (draft[id] ? text.reselect : text.inheritedIssue));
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
  if (id === 'UI_A' || id === 'UI_B') {
    const siblingId = id === 'UI_A' ? 'UI_B' : 'UI_A';
    const siblingMeta = roles.find(([r]) => r === siblingId);
    if (siblingMeta) document.getElementById(siblingId)?.replaceWith(renderRole(siblingMeta));
  }
  updateSummary();
  profilePanel();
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
  if ((id === 'UI_A' || id === 'UI_B') && state.policy && resolveUiDesign(state.policy, scope, scopes, text).mode === 'external-handoff') {
    meta2.append(element('span', 'src src-base', text.uiFallbackTag));
  }
  const badge = element('span', 'src src-' + kind, source || text.unset);
  meta2.append(badge);
  if (changed(id)) meta2.append(element('span', 'src src-dirty', text.unsaved));
  const restore = element('button', 'restore');
  restore.append(icon('restore'), element('span', '', text.reset));
  restore.hidden = !draft[id];
  restore.title = text.resetHint;
  restore.setAttribute('aria-label', text.resetLabel(label));
  restore.onclick = () => change(meta, null, id + '0');
  meta2.append(restore);
  head.append(info, meta2);
  const box = element('div', 'slots');
  values.forEach((_, index) => renderSlot(meta, values, index, box));
  if (max === 8 && values.length < max) {
    const next = state.models.find(m => supportsRole(m, id) && !values.some(item => match(m, item)));
    const add = element('button', 'add');
    add.append(icon('plus'), element('span', '', next ? text.add : text.noMore));
    add.disabled = !next;
    add.setAttribute('aria-label', text.addLabel(label, values.length));
    add.onclick = () => change(meta, [...values, selected(next)], id + values.length);
    box.append(add);
  }
  if (max === 8) head.querySelector('.info p').textContent += text.current + values.length + '/8';
  card.append(head, box);
  const recs = roleRecommendations(activeRecommendation(state), id);
  if (recs) {
    const pText = profileCopy(document.documentElement.lang);
    const bar = element('div', 'role-recs');
    const otherUi = id === 'UI_A' ? resolve('UI_B').value : id === 'UI_B' ? resolve('UI_A').value : null;
    for (const [modeKey, labelText] of [['best', pText.shortBest], ['value', pText.shortValue]]) {
      const pick = recs[modeKey];
      if (!pick) continue;
      const active = sameChoice(value, pick.selection);
      const clash = !Array.isArray(pick.selection) && otherUi && match(otherUi, pick.selection);
      const btn = element('button', 'rec-pill' + (active ? ' active' : ''));
      btn.type = 'button';
      btn.setAttribute('aria-pressed', String(active));
      btn.disabled = !!clash;
      btn.title = clash ? pText.uiCollision : `${labelText}: ${pick.fullLabel}${pick.metric ? ' (' + pick.metric + ')' : ''}`;
      const top = element('span', 'rec-pill-head');
      top.append(element('span', 'rec-pill-tag', labelText));
      if (pick.metric) top.append(element('span', 'rec-pill-metric', pick.metric));
      btn.append(top, element('span', 'rec-pill-model', pick.shortLabel));
      btn.onclick = () => {
        const nextValues = max ? pick.selection.map(s => ({...s})) : [{...pick.selection}];
        change(meta, nextValues, id + '0');
      };
      bar.append(btn);
    }
    if (bar.childNodes.length) card.append(bar);
  }
  return card;
}

function saveUiPolicy(patch, notice) {
  const losesPrompt = !Object.hasOwn(patch, 'uiDesignPrompt') && uiPromptDirty();
  if ((pendingPolicy() || losesPrompt) && !confirm(text.discardPrompt)) return;
  if (losesPrompt) uiPromptDraft = null;
  request({
    action: 'policy',
    scope,
    policyRevision: state.policy.revision,
    ...patch
  }, notice);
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
    block.append(heading);
    if (id === 'visual' && state.policy) {
      const {card, resolved} = renderUiDesignCard({
        state, scope, scopes, text,
        draftPrompt: uiPromptDraft,
        onPromptInput: val => { uiPromptDraft = val; },
        onSaveMode: (mode, label) => saveUiPolicy({uiDesign: mode}, text.uiModeSaved(scopes[scope], label)),
        onResetMode: () => saveUiPolicy({uiDesign: null}, text.uiModeReset(scopes[scope])),
        onSavePrompt: val => saveUiPolicy({uiDesignPrompt: val}, text.uiPromptSaved(scopes[scope])),
        onResetPrompt: () => saveUiPolicy({uiDesignPrompt: null}, text.uiPromptResetDone(scopes[scope]))
      });
      block.classList.toggle('ui-mode-external', resolved.mode === 'external-handoff');
      block.append(card);
    }
    const list = element('div', 'roles');
    list.append(...members.map(renderRole));
    block.append(list);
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
  return !(dirty() || sideDrafts()) || confirm(text.discardPrompt);
}

function renderNavigation() {
  $('#scopes').replaceChildren();
  $('nav').replaceChildren();
  keys.forEach((key, i) => {
    const button = element('button', 'scope');
    button.value = key;
    button.append(element('span', 'lv', 'L' + (i + 1)), element('strong', '', scopes[key]),
      element('small', '', text.short[key]), element('span', 'count'));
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
}

$('.skip').onclick = () => {
  if (!busy && state) $('nav [data-stage="coord"]').click();
};
$('#delete').replaceChildren(icon('trash'));
$('#reload').replaceChildren(icon('reload'));
$('#reload').onclick = () => { if (discard()) request(); };
$('#reset').onclick = () => { if (!sideDrafts() || discard()) selectScope(scope); };
$('#save').onclick = () => { if (!sideDrafts() || discard()) request({action:'save', scope, roles:draft}); };
$('#presets').onchange = event => {
  if (!discard()) return renderPresets();
  resetProfile();
  preview = event.target.value;
  draft = {...(preview ? state.presets[preview] : state.layers[scope])};
  renderPresets();
  renderGroups();
  profilePanel();
};
$('#delete').onclick = () => {
  if (preview && confirm(text.deletePrompt(preview))) {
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
  if (!name) return notify(text.enterName, true);
  if (Object.hasOwn(state.presets, name) && !confirm(text.overwritePrompt(name))) return;
  request({action:'preset', name, roles:Object.fromEntries(roles.map(([id]) => [id, resolve(id).value]))});
};
window.addEventListener('scroll', markStage, {passive:true});
window.addEventListener('resize', markStage, {passive:true});
window.addEventListener('beforeunload', event => {
  if (dirty() || sideDrafts()) { event.preventDefault(); event.returnValue = true; }
});

const LANG_KEY = 't3-model-settings-lang';

function savedLanguage() {
  try { return localStorage.getItem(LANG_KEY); } catch { return null; }
}

function syncLangSwitch(language) {
  document.querySelectorAll('#langSwitch button[data-lang]').forEach(btn => {
    btn.setAttribute('aria-pressed', String(btn.dataset.lang === language));
  });
}

function localize(override) {
  const language = override === 'zh-CN' || override === 'en'
    ? override
    : preferredLanguage(savedLanguage(), navigator.languages, navigator.language);
  syncLangSwitch(language);
  if (text && language === document.documentElement.lang) return;
  const focused = document.activeElement?.id;
  const status = $('#status');
  if (!status.classList.contains('error')) status.hidden = true;
  text = localizeDocument(language);
  $('#create').prepend(icon('plus'));
  stages = text.stages;
  roles = stages.flatMap(stage => stage[2]);
  scopes = text.scopes;
  keys = Object.keys(scopes);
  renderNavigation();
  if (!state && !busy && status.classList.contains('error')) request();
  if (state && !status.hidden) {
    // Preserve the recovery action for an earlier error without replaying a write.
    notify(retryAvailable ? text.conflict : text.tryAgain, true, retryAvailable);
  }
  if (state) {
    // Re-render labels without selecting the scope again, which would discard the draft.
    $('#catalog').textContent = text.catalog(state.models.length);
    renderEditor();
    if (focused) document.getElementById(focused)?.focus({preventScroll:true});
  }
}

document.querySelectorAll('#langSwitch button[data-lang]').forEach(btn => {
  btn.onclick = () => {
    const lang = btn.dataset.lang;
    try { localStorage.setItem(LANG_KEY, lang); } catch {}
    localize(lang);
  };
});

localize();
window.addEventListener('languagechange', () => localize());
request();
