import {element} from './elements.js';
import {profileCopy} from './profile-copy.js';

const advisory = id => id === 'HANDOFF' || id === 'COORDINATOR';
const slots = value => !value ? [] : Array.isArray(value) ? value : [value];
const route = item => item.provider + '/' + item.model;
const short = version => version.slice(0, 12);
const format = value => slots(value).map(m => [route(m), m.effort].filter(Boolean).join(' · ')).join(', ') || '—';
const row = (...items) => {
  const line = element('div', 'profile-row');
  line.append(...items);
  return line;
};
const hint = message => element('p', 'hint', message);

function button(label, action, cls = 'outline') {
  const node = element('button', cls, label);
  node.onclick = action;
  return node;
}

function dropdown(label, values, current, action) {
  const field = element('label', '', label);
  const select = element('select');
  for (const [key, name] of Object.entries(values)) select.add(new Option(name, key));
  select.value = current;
  select.onchange = () => {
    const next = select.value;
    select.value = current;
    action(next);
  };
  field.append(select);
  return field;
}

function check(label, checked, action) {
  const field = element('label');
  const control = element('input');
  control.type = 'checkbox';
  control.checked = checked;
  control.onchange = () => {
    control.checked = checked;
    action(!checked);
  };
  field.append(control, label);
  return field;
}

function details(label, open, changed) {
  const box = element('details');
  box.open = !!open;
  let last = box.open;
  box.append(element('summary', '', label));
  if (changed) box.ontoggle = () => {
    if (box.open === last) return;
    last = box.open;
    changed(box.open);
  };
  return box;
}

export function assignments(result, mode) {
  if (result.status !== 'ok') return {};
  const entries = Object.entries(result.roles).filter(([id, role]) => !advisory(id) && role[mode]?.selection);
  return Object.fromEntries(entries.map(([id, role]) => [id, role[mode].selection]));
}

export function candidateLabel(item, selection, text) {
  const selected = !item.reason && slots(selection).some(m => route(m) === route(item));
  const label = [text.globalRank + ' #' + item.rank, route(item), item.effort,
    item.localRank && text.localRank + ' #' + item.localRank, text.reasons[item.reason], selected && text.selected]
    .filter(Boolean).join(' · ');
  return {label, selected, disabled:!!item.reason};
}

function candidate(item, selection, text) {
  const {label, selected, disabled} = candidateLabel(item, selection, text);
  const box = element('div', 'ranking' + (disabled ? ' ineligible' : selected ? ' selected' : ''));
  if (disabled) {
    const control = button(label);
    control.disabled = true;
    box.append(control);
  } else box.append(element(selected ? 'strong' : 'span', '', label));
  const evidence = element('div', 'evidence');
  evidence.append(item.version, text.quality + ' ' + Number(item.quality.toFixed(2)) + '%',
    text.cost + ' ' + (item.cost ?? '—'));
  if (item.selectedQuality != null) {
    evidence.append(text.selectedQuality + ' ' + Number(item.selectedQuality.toFixed(2)) + '%');
  }
  if (item.globalCost !== item.cost || item.globalQuality !== item.quality) {
    evidence.append(text.globalEvidence + ' · ' + item.globalQuality + '% · USD ' + item.globalCost);
  }
  if (item.provisional) evidence.append(text.provisional + ' ' + item.defaultEffort);
  for (const {kind, date, url} of item.sources) {
    const link = element('a', '', text.sources[kind] + ' · ' + date);
    link.href = url;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    evidence.append(link);
  }
  box.append(evidence);
  return box;
}

function rankingList(box, result, active, mode, labels, current, text, copy) {
  let shown = 0;
  for (const [role, entry] of Object.entries(result.roles)) {
    const {ranking, selection} = entry[mode];
    if (!ranking.length) continue;
    shown++;
    const card = element('div', 'choice');
    card.append(element('strong', '', labels[role]));
    if (advisory(role)) card.append(hint(text.advice));
    const before = role === 'COORDINATOR' ? '—' : format(current(role));
    card.append(hint(text.change + ' · ' + before + ' → ' + (selection ? format(selection) : text.unchanged)));
    if (active && active.version !== result.version && active.problem === result.problem) {
      card.append(hint(text.compare + ' · ' + format(active.roles[role]?.[mode].selection)));
    }
    if (!selection) card.append(element('p', 'notice', text.noChoice));
    const evidence = details(text.why, true);
    evidence.append(hint([entry.criteria, entry.harness, entry.minAccepted + '/' + entry.runs].join(' · ')));
    for (const item of ranking) evidence.append(candidate(item, selection, text));
    card.append(evidence);
    if (selection && !advisory(role)) card.append(button(text.copyRole, () => copy({[role]:selection})));
    box.append(card);
  }
  if (!shown) box.append(hint(text.noChoice));
}

export function policyDraft(policy, scope, draft) {
  // A preset save can refresh the panel state without replacing a pending
  // strategy edit. Keep its original revision so concurrent edits conflict.
  return draft || {...policy.layers[scope], metrics:policy.metrics, revision:policy.revision};
}

function strategy(policy, scope, text, request, render) {
  const box = details(text.policies, view.strategy, open => view.strategy = open);
  const effective = policy.effective;
  const yesNo = {'':text.inherit, true:text.on, false:text.off};
  const draft = policyDraft(policy, scope, view.policy);
  const change = field => value => {
    view.policy = {...draft, [field]:value};
    render();
  };
  const save = button(text.policySave, () => request({
    action:'policy', scope, policyRevision:draft.revision,
    tier:draft.tier || null, shadow:draft.shadow ?? null, metrics:scope === 'global' ? draft.metrics : null
  }));
  save.disabled = !view.policy;
  box.append(hint(text.policyTip),
    hint([text.effective, text.tiers[effective.tier] || text.existing, text.shadow + ' · ' + yesNo[effective.shadow]].join(' · ')),
    row(dropdown(text.tier, {'':text.inherit, ...text.tiers}, draft.tier || '', change('tier')),
      dropdown(text.shadow, yesNo, String(draft.shadow ?? ''), next => change('shadow')(next ? next === 'true' : null))),
    row(scope === 'global' ? check(text.metrics, draft.metrics, change('metrics')) :
      hint(text.metrics + ' · ' + yesNo[policy.metrics] + ' · ' + text.global), save));
  return box;
}

export function supportsRole(spec, role) {
  return !!spec && !['unauthorized', 'temporary'].includes(spec.access) &&
    (!spec.roles || spec.roles.includes(role));
}

export function canChangeConfirmation(spec, confirmed) {
  return confirmed || spec.access === 'unknown';
}

function accessPanel(state, text, submit) {
  const box = details(text.access, view.access, open => view.access = open);
  const list = element('div', 'access-list');
  state.models.forEach((spec, index) => {
    const current = state.confirmed[index];
    if (!canChangeConfirmation(spec, current)) return;
    list.append(row(element('span', '', route(spec)), button(current ? text.checked : text.verify, () =>
      submit({action:'confirm', provider:spec.provider, model:spec.model, subscribed:!current}))));
  });
  box.append(hint(text.accessHint), list);
  box.hidden = !list.children.length;
  return box;
}

function refreshControls(state, text, submit) {
  const message = hint(state.refresh.due ? text.check : '');
  message.setAttribute('role', 'status');
  const refresh = button(text.request, async () => {
    try {
      await navigator.clipboard.writeText(text.command);
      message.textContent = text.copied;
    } catch {
      message.textContent = text.command;
    }
  });
  return row(refresh, check(text.auto, state.refresh.autoCheck, enabled => submit({action:'autoCheck', enabled})), message);
}

let view = {};
let personalGen = 0;
export function resetProfile(keepPolicy = false) {
  personalGen += 1;
  view = keepPolicy ? {policy:view.policy, strategy:view.strategy} : {};
}
export function pendingPolicy() {
  return !!view.policy;
}
export function consume(data, action, state, notify) {
  if (action === 'policy') {
    state.policy = data;
    view.policy = null;
    notify(profileCopy(document.documentElement.lang).policySaved);
    return true;
  }
  if (action === 'preview') {
    view.follow = false;
    view.result = data;
    state.recommendation = data.active || data;
    return true;
  }
  if (action === 'personalPreview') {
    state.personal = data.personal ?? null;
    view.personalStatus = 'loaded';
    return true;
  }
  return false;
}

export async function loadPersonalState(state, fetcher, onUpdate) {
  if (view.personalStatus === 'loading') return false;
  const gen = personalGen;
  view.personalStatus = 'loading';
  if (onUpdate) onUpdate();
  try {
    const data = await fetcher();
    if (gen !== personalGen) return false;
    state.personal = data?.personal ?? null;
    view.personalStatus = 'loaded';
  } catch {
    if (gen !== personalGen) return false;
    view.personalStatus = 'error';
  }
  if (onUpdate) onUpdate();
  return view.personalStatus === 'loaded';
}

export function personalStatus() {
  return view.personalStatus || 'idle';
}

async function fetchPersonalPreview() {
  const res = await fetch('/api/state', {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'X-Panel-Token': location.hash.slice(1),
    },
    body: JSON.stringify({action: 'personalPreview'}),
  });
  if (!res.ok) throw new Error('personalPreview failed');
  return res.json();
}

export function personalAssignments(personal) {
  if (!personal || !personal.roles) return {};
  const out = {};
  for (const [role, entry] of Object.entries(personal.roles)) {
    if (!advisory(role) && entry.status === 'ready' && entry.selection) out[role] = entry.selection;
  }
  return out;
}

function personalPanel(state, scope, roles, current, text, submit, copy, render) {
  const data = state.personal?.[scope] || (scope === 'global' ? state.personal?.global : state.personal?.project);
  const status = state.personal ? 'loaded' : (view.personalStatus || 'idle');
  const box = details(text.personalTitle, !!view.personalOpen, open => {
    view.personalOpen = open;
    if (open && !state.personal && (view.personalStatus || 'idle') === 'idle') {
      loadPersonalState(state, fetchPersonalPreview, render);
    }
  });
  if (status === 'loading') {
    box.append(hint(text.personalLoading));
    return box;
  }
  if (status === 'error') {
    box.append(hint(text.personalLoadError), row(button(text.personalRetry, () => loadPersonalState(state, fetchPersonalPreview, render))));
    return box;
  }
  if (status === 'idle') {
    box.append(hint(text.personalHint));
    return box;
  }
  if (!data || !data.totalComparisons) {
    box.append(hint(text.personalEmpty));
    return box;
  }
  const labels = Object.fromEntries(roles.map(([id, name]) => [id, name]));
  box.append(
    hint(text.personalSummary(data.totalComparisons, data.uiComparisons || 0, data.retryComparisons || 0)),
    hint(text.personalHint),
  );
  const readyChoices = personalAssignments(data);
  const activeRoles = Object.values(data.roles || {}).filter(entry => entry.samples > 0);
  for (const entry of activeRoles) {
    const card = element('div', 'choice');
    const badge = entry.status === 'ready'
      ? text.personalReady(entry.samples)
      : text.personalCollecting(entry.samples, entry.minSamples);
    card.append(element('strong', '', `${labels[entry.role] || entry.role} · ${badge}`));
    const before = format(current(entry.role));
    const fallbackNote = entry.selection && entry.selectionEffortSource === 'default_fallback'
      ? ` · ${text.personalDefaultEffort}`
      : '';
    card.append(hint(text.change + ' · ' + before + ' → ' + (entry.selection ? format(entry.selection) : text.unchanged) + fallbackNote));
    for (const item of entry.candidates.slice(0, 4)) {
      const effortLabel = item.effort || text.personalUnknownEffort;
      const line = [route(item), effortLabel, text.personalStats(item.wins, item.participations, item.winRate, item.rescues, item.abandoned)]
        .filter(Boolean).join(' · ');
      card.append(element('div', 'ranking' + (item.supported ? '' : ' ineligible'), line));
    }
    if (entry.selection && !advisory(entry.role)) {
      const soloAllowed = entry.canApplySolo !== false;
      const applyOne = button(text.personalApplyRole, () => submit({action: 'personal', scope, roles: {[entry.role]: entry.selection}}));
      applyOne.disabled = !soloAllowed;
      if (!soloAllowed) applyOne.title = text.personalSwapTogether;
      card.append(row(
        applyOne,
        button(text.copyRole, () => copy({[entry.role]: entry.selection})),
      ));
      if (!soloAllowed) card.append(hint(text.personalSwapTogether));
    }
    box.append(card);
  }
  if (data.transitions?.length) {
    box.append(element('strong', '', text.personalFlows));
    for (const tr of data.transitions.slice(0, 5)) {
      const from = [tr.origin_provider + '/' + tr.origin_model, tr.origin_effort].filter(Boolean).join(' ');
      const to = [tr.winner_provider + '/' + tr.winner_model, tr.winner_effort].filter(Boolean).join(' ');
      box.append(hint(`${tr.role} · ${from} → ${to} ×${tr.count}${tr.top_reason ? ' (' + tr.top_reason + ')' : ''}`));
    }
  }
  const hasReady = !!Object.keys(readyChoices).length;
  const apply = button(text.personalApply, () => submit({
    action: 'personal', scope, roles: readyChoices
  }), 'primary');
  const toDraft = button(text.personalCopy, () => copy(readyChoices));
  apply.disabled = toDraft.disabled = !hasReady;
  box.append(row(apply, toDraft));
  return box;
}

export function renderProfiles({state, scope, roles, current, request, discard, copy}) {
  const container = document.getElementById('profiles');
  const text = profileCopy(document.documentElement.lang);
  const render = () => renderProfiles({state, scope, roles, current, request, discard, copy});
  const submit = body => { if (discard()) request(body); };
  const panel = element('section');
  const saved = state.profiles[scope];
  const mode = view.mode || 'custom';
  const result = view.result || state.recommendation;
  const active = state.recommendation;
  const versions = Object.values(state.versions[scope] || {});
  const badges = saved?.mode ? [text.modes[saved.mode], saved.follow ? text.following : text.frozen,
    text.problems[saved.problem], ...new Set(versions.map(short))] : [text.modes.custom];
  panel.append(row(element('h2', '', text.title), hint(text.current + ' · ' + badges.join(' · '))));
  if (state.blocked[scope]) panel.append(element('p', 'notice', text.warning + ' · ' + state.blocked[scope].join(', ')));
  const modes = Object.entries(text.modes).map(([key, label]) => {
    const option = button(label, () => { view.mode = key; view.follow = false; render(); });
    option.setAttribute('aria-pressed', String(key === mode));
    return option;
  });
  panel.append(row(...modes), hint(text[mode]));
  panel.append(hint([text.status[result.status], result.asOf, result.version && short(result.version)].filter(Boolean).join(' · ')));
  if (mode !== 'custom') {
    const labels = Object.fromEntries(roles.map(([id, name]) => [id, name]));
    labels.COORDINATOR = text.coordinator;
    const choices = assignments(result, mode);
    const canApply = !!Object.keys(choices).length;
    if (result.versions.length) {
      const options = Object.fromEntries(result.versions.map(v => [v, short(v) + (active.version === v ? ' · ' + text.active : '')]));
      const problems = Object.fromEntries(result.problems.map(key => [key, text.problems[key]]));
      panel.append(row(dropdown(text.problem, problems, result.problem,
        problem => request({action:'preview', version:result.version, problem})),
      dropdown(text.version, options, result.version,
        version => request({action:'preview', version, problem:result.problem}))));
    }
    rankingList(panel, result, result.active || active, mode, labels, current, text, copy);
    const follow = !!view.follow && active.version === result.version;
    const apply = button(text.apply, () => submit({action:'profile', mode, scope, follow,
      comparison:result.comparison, version:result.version, problem:result.problem}), 'primary');
    const custom = button(text.copy, () => copy(choices));
    apply.disabled = custom.disabled = !canApply;
    panel.append(hint(text.scopeHint));
    if (canApply && active.version === result.version) {
      panel.append(row(check(text.follow, follow, next => { view.follow = next; render(); })));
    }
    panel.append(row(apply, custom));
  }
  const actions = row();
  if (saved?.mode) {
    const pin = button(text.pin, () => submit({action:'save', scope, roles:state.layers[scope]}));
    pin.disabled = !!state.blocked[scope];
    actions.append(pin);
  }
  if (state.rollback.includes(scope)) actions.append(button(text.undo, () => submit({action:'rollback', scope})));
  if (actions.childNodes.length) panel.append(actions);
  panel.append(refreshControls(state, text, submit));
  container.replaceChildren(panel, personalPanel(state, scope, roles, current, text, submit, copy, render), accessPanel(state, text, submit));
  if (state.policy) container.append(strategy(state.policy, scope, text, request, render));
}
