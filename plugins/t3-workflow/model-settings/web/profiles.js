import {element} from './elements.js';
import {profileCopy} from './profile-copy.js';

const advisory = id => id === 'HANDOFF' || id === 'COORDINATOR';
const isGroupRole = id => id === 'DESIGNERS' || id === 'PLAN_COUNCIL' || id === 'CR_COUNCIL';
const slots = value => !value ? [] : Array.isArray(value) ? value : [value];
const route = item => item.provider + '/' + item.model;
const slotSig = item => item ? `${item.provider}/${item.model}@${item.effort || ''}` : '';
const short = version => version.slice(0, 12);
const format = value => slots(value).map(m => [route(m), m.effort].filter(Boolean).join(' · ')).join(', ') || '—';

export function sameChoice(a, b) {
  if (!a && !b) return true;
  if (!a || !b) return false;
  if (Array.isArray(a) || Array.isArray(b)) {
    const la = slots(a).map(slotSig).sort();
    const lb = slots(b).map(slotSig).sort();
    return la.length === lb.length && la.every((v, i) => v === lb[i]);
  }
  return slotSig(a) === slotSig(b);
}

export function activeRecommendation(state) {
  return view.result || state?.recommendation || null;
}

function summarizePick(entry, mode, selection) {
  if (!selection) return null;
  const ranking = entry?.[mode]?.ranking || [];
  const chosen = slots(selection);
  const first = ranking.find(r => !r.reason && chosen.some(c => route(c) === route(r))) || ranking[0];
  let metric = '';
  if (first) {
    const fmtNum = v => Number(Number(v).toFixed(2));
    const shownQuality = first.selectedQuality ?? first.quality;
    if (first.metricKind === 'leaderboard') {
      const parts = [`${fmtNum(shownQuality)} ${first.unit || 'Elo'}`];
      if (first.cost != null) parts.push(`$${fmtNum(first.cost)}`);
      metric = parts.join(' · ');
    } else if (shownQuality != null) {
      const parts = [`${fmtNum(shownQuality)}%`];
      if (first.cost != null) parts.push(`$${fmtNum(first.cost)}`);
      metric = parts.join(' · ');
    }
  }
  const shortLabel = chosen.map(m => [m.model, m.effort].filter(Boolean).join(' · ')).join(' + ');
  const fullLabel = format(selection);
  return {selection, shortLabel, fullLabel, metric};
}

export function roleRecommendations(result, role) {
  if (!result || result.status !== 'ok' || !result.roles?.[role]) return null;
  const entry = result.roles[role];
  const bestMap = assignments(result, 'best');
  const valueMap = assignments(result, 'value');
  const bestSel = bestMap[role] ?? entry.best?.selection ?? null;
  const valueSel = valueMap[role] ?? entry.value?.selection ?? null;
  const best = summarizePick(entry, 'best', bestSel);
  const value = summarizePick(entry, 'value', valueSel);
  if (!best && !value) return null;
  return {best, value};
}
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
  const picks = Object.fromEntries(entries.map(([id, role]) => [id, role[mode].selection]));
  if (picks.UI_A && picks.UI_B && route(picks.UI_A) === route(picks.UI_B)) {
    // Best locally usable alternative (localRank), matching the backend's assigned().
    const alt = (result.roles.UI_B?.[mode]?.ranking || [])
      .filter(item => !item.reason && item.localRank && route(item) !== route(picks.UI_A))
      .sort((a, b) => a.localRank - b.localRank)[0];
    if (alt) {
      picks.UI_B = {model: alt.model, provider: alt.provider, effortKey: alt.effortKey, effort: alt.effort};
    } else {
      delete picks.UI_B;
    }
  }
  return picks;
}

export function candidateLabel(item, selection, text) {
  const selected = !item.reason && slots(selection).some(m => route(m) === route(item));
  const label = [text.globalRank + ' #' + item.rank, route(item), item.effort,
    item.localRank && text.localRank + ' #' + item.localRank, text.reasons[item.reason], selected && text.selected]
    .filter(Boolean).join(' · ');
  return {label, selected, disabled:!!item.reason};
}

function collectSources(result) {
  const seen = new Map();
  for (const entry of Object.values(result?.roles || {})) {
    for (const mode of ['best', 'value']) {
      for (const item of entry?.[mode]?.ranking || []) {
        for (const src of item.sources || []) {
          if (src.kind === 'benchmark' || src.kind === 'community') {
            if (!seen.has(src.url)) seen.set(src.url, src);
          }
        }
      }
    }
  }
  return [...seen.values()];
}

function coordinatorBar(result, text) {
  const recs = roleRecommendations(result, 'COORDINATOR');
  if (!recs) return null;
  const line = element('div', 'coord-bar');
  line.append(element('strong', '', text.coordinator + ' · ' + text.advice));
  const pills = element('div', 'profile-row');
  if (recs.best) {
    pills.append(element('span', 'coord-pill', `${text.modes.best}: ${recs.best.fullLabel}${recs.best.metric ? ' (' + recs.best.metric + ')' : ''}`));
  }
  if (recs.value) {
    pills.append(element('span', 'coord-pill', `${text.modes.value}: ${recs.value.fullLabel}${recs.value.metric ? ' (' + recs.value.metric + ')' : ''}`));
  }
  line.append(pills);
  return line;
}

export function policyDraft(policy, scope, draft) {
  // A preset save can refresh the panel state without replacing a pending
  // strategy edit. Keep its original revision so concurrent edits conflict.
  return draft || {...policy.layers[scope], metrics:policy.metrics, revision:policy.revision};
}

/**
 * Advance a pending strategy draft after an own cleanup save on the same strategy
 * document. Only a draft holding `previous.revision` moves on; any other revision
 * stays untouched so real concurrent edits still conflict.
 */
export function acceptPolicyRevision(previous, next, target = view) {
  if (target?.policy && next?.revision && target.policy.revision === previous?.revision) {
    target.policy = {...target.policy, revision: next.revision};
  }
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
    hint([
      text.effective,
      text.tiers[effective.tier] || text.existing,
      text.shadow + ' · ' + yesNo[effective.shadow],
      text.uiMode + ' · ' + (text.uiModes[effective.uiDesign] || effective.uiDesign)
    ].join(' · ')),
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
  return confirmed || spec.access === 'unknown' || spec.accessSource === 't3-provider';
}

// Pending unknown models and stored confirmations are independent: a provider can need both
// "confirm" (a new unknown model) and "revoke" (an older confirmation) at the same time.
export function manualActions(group) {
  return {confirm: group.hasManual && group.manualPending > 0, revoke: group.manualSaved > 0};
}

function accessPanel(state, text, submit) {
  const excludedSet = new Set(state.excludedProviders || []);
  const groups = new Map();
  state.models.forEach((spec, index) => {
    const current = state.confirmed[index];
    const saved = !!state.savedConfirmed?.[index];
    if (!canChangeConfirmation(spec, current || saved)) return;
    if (!groups.has(spec.provider)) {
      groups.set(spec.provider, {
        provider: spec.provider,
        label: spec.providerLabel || spec.provider,
        hasAuto: false,
        hasManual: false,
        manualPending: 0,
        manualSaved: 0,
        models: [],
        confirmed: 0,
      });
    }
    const entry = groups.get(spec.provider);
    if (spec.accessSource === 't3-provider') {
      entry.hasAuto = true;
      // A stored manual approval outlives auto-detection; keep it revocable.
      if (saved) entry.manualSaved++;
    } else {
      entry.hasManual = true;
      if (spec.access === 'unknown' && !current) entry.manualPending++;
      if (current || saved) entry.manualSaved++;
    }
    entry.models.push(spec.label || spec.model);
    if (current) entry.confirmed++;
  });
  const totalProviders = groups.size;
  let availableProviders = 0;
  for (const g of groups.values()) {
    if (g.confirmed > 0) availableProviders++;
  }
  const box = details(text.accessSummary(availableProviders, totalProviders), accessOpen, open => { accessOpen = open; });
  const list = element('div', 'access-list');
  for (const g of groups.values()) {
    const isExcluded = excludedSet.has(g.provider);
    const manual = manualActions(g);
    const info = element('div', 'access-provider-info');
    const title = g.label !== g.provider ? `${g.label} (${g.provider})` : g.provider;
    const tags = [text.providerModels(g.models.length)];
    if (g.hasAuto) tags.push(isExcluded ? text.providerExcluded : text.providerAuto);
    if (g.hasManual) tags.push(text.providerManual);
    info.append(
      element('strong', '', `${title} · ${tags.join(' · ')}`),
      element('span', 'hint', g.models.join(' · '))
    );
    const controls = element('div', 'profile-row');
    if (g.hasAuto) {
      controls.append(button(isExcluded ? text.restoreProvider : text.excludeProvider, () =>
        submit({action:'confirm', provider:g.provider, all:true, confirmMode:'exclude', subscribed:isExcluded}),
        isExcluded ? 'primary' : 'outline'));
    }
    if (manual.confirm) {
      controls.append(button(text.confirmAll, () =>
        submit({action:'confirm', provider:g.provider, all:true, confirmMode:'manual', subscribed:true}), 'primary'));
    }
    if (manual.revoke) {
      controls.append(button(text.revokeAll, () =>
        submit({action:'confirm', provider:g.provider, all:true, confirmMode:'manual', subscribed:false}), 'outline'));
    }
    const item = row(info, controls);
    item.classList.add('access-provider-row');
    list.append(item);
  }
  box.append(hint(text.accessHint), list);
  box.hidden = !totalProviders;
  return box;
}

export function refreshPrompt(research, text) {
  const refs = (research?.references || []).map(r => r.url ? `${r.label} (${r.url})` : r.label);
  const excluded = research?.excludedReferences || [];
  return refs.length || excluded.length ? text.commandWithPrefs(text.command, refs, excluded) : text.command;
}

function refreshControls(state, text, submit) {
  const message = hint(state.refresh.due ? text.check : '');
  message.setAttribute('role', 'status');
  const command = refreshPrompt(state.research, text);
  const refresh = button(text.request, async () => {
    try {
      await navigator.clipboard.writeText(command);
      message.textContent = text.copied;
    } catch {
      message.textContent = command;
    }
  });
  return row(refresh, check(text.auto, state.refresh.autoCheck, enabled => submit({action:'autoCheck', enabled})), message);
}

function textInput(placeholder, value = '') {
  const input = document.createElement('input');
  input.type = 'text';
  input.placeholder = placeholder;
  input.value = value;
  return input;
}

function researchPanel(state, text, submit) {
  const research = state.research || {webConsent:'unasked', webConsentAt:'', notifyOnRefresh:true, references:[], excludedReferences:[]};
  const box = details(text.researchTitle, researchOpen, open => { researchOpen = open; });
  box.append(hint(text.researchHint));
  const statusLine = [text.consentLabel + ' · ' + (text.consents[research.webConsent] || research.webConsent),
    research.webConsentAt].filter(Boolean).join(' · ');
  const consentBtns = [];
  if (research.webConsent !== 'granted') {
    consentBtns.push(button(text.consentGrant, () => submit({action:'research', webConsent:'granted'}), 'primary'));
  }
  if (research.webConsent !== 'unasked') {
    consentBtns.push(button(text.consentRevoke, () => submit({action:'research', webConsent:'unasked'})));
  }
  if (research.webConsent !== 'denied') {
    consentBtns.push(button(text.consentDeny, () => submit({action:'research', webConsent:'denied'})));
  }
  box.append(row(element('strong', '', statusLine), ...consentBtns));
  box.append(row(check(text.notifyOnRefresh, research.notifyOnRefresh !== false,
    enabled => submit({action:'research', notifyOnRefresh:enabled}))));

  box.append(element('strong', '', text.preferredRefs));
  if (research.references.length) {
    const list = element('div', 'research-list');
    for (const ref of research.references) {
      const info = element('div', 'research-info');
      info.append(element('strong', '', ref.label));
      if (ref.url) {
        const link = element('a', '', ref.url);
        link.href = ref.url;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        info.append(link);
      }
      if (ref.note) info.append(element('span', 'hint', ref.note));
      const itemRow = row(info, button(text.remove, () => submit({action:'research', removeRef:ref.url || ref.label})));
      itemRow.classList.add('research-item');
      list.append(itemRow);
    }
    box.append(list);
  } else {
    box.append(hint(text.preferredRefsEmpty));
  }
  const labelIn = textInput(text.refLabelPlaceholder);
  const urlIn = textInput(text.refUrlPlaceholder);
  const noteIn = textInput(text.refNotePlaceholder);
  const addRefBtn = button(text.addRef, () => {
    const label = labelIn.value.trim();
    const url = urlIn.value.trim();
    const note = noteIn.value.trim();
    if (!label && !url) return;
    submit({action:'research', addRef:{label, url, note}});
  });
  addRefBtn.disabled = true;
  const syncAddRef = () => { addRefBtn.disabled = !labelIn.value.trim() && !urlIn.value.trim(); };
  labelIn.oninput = urlIn.oninput = syncAddRef;
  const refForm = row(labelIn, urlIn, noteIn, addRefBtn);
  refForm.classList.add('research-form');
  box.append(refForm);

  box.append(element('strong', '', text.excludedRefs));
  if (research.excludedReferences.length) {
    const chips = element('div', 'research-chips');
    for (const name of research.excludedReferences) {
      const chip = element('span', 'research-chip');
      chip.append(element('span', '', name),
        button(text.remove, () => submit({action:'research', removeExcluded:name})));
      chips.append(chip);
    }
    box.append(chips);
  } else {
    box.append(hint(text.excludedRefsEmpty));
  }
  const exIn = textInput(text.excludedPlaceholder);
  const exBtn = button(text.addExcluded, () => {
    const name = exIn.value.trim();
    if (!name) return;
    submit({action:'research', addExcluded:name});
  });
  exBtn.disabled = true;
  exIn.oninput = () => { exBtn.disabled = !exIn.value.trim(); };
  const exForm = row(exIn, exBtn);
  exForm.classList.add('research-form');
  box.append(exForm);
  return box;
}

let view = {};
let personalGen = 0;
let researchOpen = false;
let accessOpen = false;
export function resetProfile(keepPolicy = false) {
  personalGen += 1;
  view = keepPolicy ? {policy:view.policy, strategy:view.strategy} : {};
}
export function pendingPolicy() {
  return !!view.policy;
}
export function consume(data, action, state, notify, customNotice) {
  if (action === 'policy') {
    state.policy = data;
    view.policy = null;
    notify(customNotice || profileCopy(document.documentElement.lang).policySaved);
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

export function renderProfiles({state, scope, roles, current, request, discard, copy, selectChoice}) {
  const container = document.getElementById('profiles');
  const text = profileCopy(document.documentElement.lang);
  const render = () => renderProfiles({state, scope, roles, current, request, discard, copy, selectChoice});
  const submit = body => { if (discard()) request(body); };
  const panel = element('section');
  const saved = state.profiles[scope];
  const isDemoted = !!state.demotedScopes?.includes(scope);
  const displaySaved = isDemoted ? null : saved;
  const mode = view.mode || (displaySaved?.mode || 'custom');
  const result = view.result || state.recommendation;
  const active = state.recommendation;
  const versions = Object.values(state.versions[scope] || {});
  const badges = displaySaved?.mode ? [text.modes[displaySaved.mode], displaySaved.follow ? text.following : text.frozen,
    text.problems[displaySaved.problem], ...new Set(versions.map(short))] : [text.modes.custom];
  panel.append(row(element('h2', '', text.title), hint(text.current + ' · ' + badges.join(' · '))));
  if (isDemoted) panel.append(hint(text.demotedNotice));
  if (state.blocked[scope]) panel.append(element('p', 'notice', text.warning + ' · ' + state.blocked[scope].join(', ')));

  const modes = Object.entries(text.modes).map(([key, label]) => {
    const option = button(label, () => {
      view.mode = key;
      view.follow = false;
      if (key !== 'custom' && selectChoice) {
        const picks = assignments(result, key);
        if (Object.keys(picks).length) {
          selectChoice(picks);
          return;
        }
      }
      render();
    });
    option.setAttribute('aria-pressed', String(key === mode));
    return option;
  });
  panel.append(row(...modes), hint(text[mode]));

  const statusLine = row(
    hint([text.status[result.status], result.asOf, result.version && short(result.version)].filter(Boolean).join(' · '))
  );
  const refs = collectSources(result);
  if (refs.length) {
    const links = element('div', 'evidence');
    for (const {kind, date, url} of refs) {
      const host = url.replace(/^https?:\/\//, '').split('/')[0];
      const a = element('a', '', `${host} · ${text.sources[kind]} · ${date}`);
      a.href = url;
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
      links.append(a);
    }
    statusLine.append(links);
  }
  panel.append(statusLine);

  if (result.versions?.length) {
    const options = Object.fromEntries(result.versions.map(v => [v, short(v) + (active.version === v ? ' · ' + text.active : '')]));
    const problems = Object.fromEntries(result.problems.map(key => [key, text.problems[key]]));
    panel.append(row(
      dropdown(text.problem, problems, result.problem,
        problem => request({action:'preview', version:result.version, problem})),
      dropdown(text.version, options, result.version,
        version => request({action:'preview', version, problem:result.problem}))
    ));
  }

  const coord = coordinatorBar(result, text);
  if (coord) panel.append(coord);

  if (mode !== 'custom') {
    const choices = assignments(result, mode);
    const canApply = !!Object.keys(choices).length;
    const follow = !!view.follow && active.version === result.version;
    const apply = button(text.apply, () => submit({action:'profile', mode, scope, follow,
      comparison:result.comparison, version:result.version, problem:result.problem}), 'primary');
    apply.disabled = !canApply;
    if (!canApply) panel.append(element('p', 'notice', text.noChoice));
    else panel.append(hint(text.inlineHint));
    if (canApply && active.version === result.version) {
      panel.append(row(check(text.follow, follow, next => { view.follow = next; render(); })));
    }
    panel.append(row(apply));
  } else if (result.status === 'ok') {
    panel.append(hint(text.inlineHint));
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
  container.replaceChildren(panel, researchPanel(state, text, submit), personalPanel(state, scope, roles, current, text, submit, copy, render), accessPanel(state, text, submit));
  if (state.policy) container.append(strategy(state.policy, scope, text, request, render));
}
