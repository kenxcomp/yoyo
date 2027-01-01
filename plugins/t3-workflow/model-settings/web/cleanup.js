import {element, icon} from './elements.js';

export const CLEANUP_WORKFLOWS = ['taskCleanup', 'coordinatorCleanup'];
export const CLEANUP_FLAGS = ['worktree', 'localBranch', 'remoteBranch', 'dontAskAgain'];
const NOTHING = Object.fromEntries(CLEANUP_FLAGS.map(flag => [flag, false]));
const same = (a, b) => !!a && !!b && CLEANUP_FLAGS.every(flag => a[flag] === b[flag]);

/** What one card shows in one scope. Threads and tasks have no profile of their own and only show the effective one. */
export function resolveCleanup(cleanup, workflow, scope) {
  const profile = cleanup.profiles[workflow];
  const editable = cleanup.status === 'ok' && (scope === 'global' || scope === 'project' && !!cleanup.projectKey);
  const own = scope === 'global' || scope === 'project';
  const source = scope === 'global'
    ? (profile.configured.global || profile.invalid.includes('global') ? 'global' : null)
    : profile.source;
  const invalid = source !== null && profile.invalid.includes(source);
  const stored = own ? profile.configured[scope] : null;
  return {
    editable, source, invalid, stored,
    hasEntry: own && (!!stored || profile.invalid.includes(scope)),
    values: source && !invalid ? profile.configured[source] : NOTHING
  };
}

export function isCleanupDirty(state, drafts, scope) {
  return !!state?.cleanup && Object.entries(drafts).some(([workflow, draft]) =>
    !same(draft.values, resolveCleanup(state.cleanup, workflow, scope).values));
}

/**
 * Take the projections of an own save. Its revision check has proven that nobody else wrote since `state` was read, so a
 * draft of that revision moves on. A draft of another revision keeps it, and its save reports the conflict.
 */
export function acceptCleanup(state, drafts, cleanup) {
  for (const draft of Object.values(drafts)) {
    if (draft.revision === state.cleanup?.revision) draft.revision = cleanup.revision;
  }
  state.cleanup = cleanup;
}

function badge(found, scope, scopes, text) {
  if (found.invalid) return element('span', 'src src-dirty', text.cleanupInvalid);
  if (!found.source) return element('span', 'src src-base', text.cleanupUnset);
  return found.source === scope
    ? element('span', 'src src-explicit', text.setHere)
    : element('span', 'src src-inherit', text.from(scopes[found.source]));
}

function note(found, cleanup, scope, text) {
  if (cleanup.status !== 'ok') return text.cleanupDamaged;
  if (scope === 'thread' || scope === 'task') return text.cleanupReadOnly;
  if (!found.editable) return text.cleanupNoProject;
  return found.invalid ? text.cleanupInvalidNote : '';
}

function renderCard(workflow, {state, scope, scopes, text, drafts, onDraft, onSave, onReset}) {
  const {cleanup} = state;
  const found = resolveCleanup(cleanup, workflow, scope);
  const draft = drafts[workflow];
  const cardRevision = draft?.revision ?? cleanup.revision;
  const values = draft?.values || found.values;
  const changed = !!draft && !same(draft.values, found.values);
  const [name, detail] = text.cleanupProfiles[workflow];
  const id = 'cleanup-' + workflow;

  const card = element('article', 'cleanup-card' + (found.source === scope ? ' from-explicit' : ''));
  card.id = id;
  card.setAttribute('aria-labelledby', id + '-name');
  const head = element('div', 'role-head');
  const info = element('div', 'info');
  const title = element('h3', '', name);
  title.id = id + '-name';
  info.append(title, element('p', '', detail));
  const meta = element('div', 'role-meta');
  meta.append(badge(found, scope, scopes, text));
  if (changed) meta.append(element('span', 'src src-dirty', text.unsaved));
  const reset = element('button', 'restore');
  reset.type = 'button';
  reset.id = id + '-reset';
  reset.append(icon('restore'), element('span', '', text.cleanupReset));
  reset.hidden = !found.editable || !found.hasEntry;
  reset.title = text.cleanupResetHint(scopes[scope]);
  reset.setAttribute('aria-label', text.cleanupResetLabel(name, scopes[scope]));
  reset.onclick = () => onReset(workflow, cardRevision, name);
  meta.append(reset);
  head.append(info, meta);

  const options = element('div', 'cleanup-options');
  options.setAttribute('role', 'group');
  options.setAttribute('aria-labelledby', id + '-name');
  for (const flag of CLEANUP_FLAGS) {
    const [label, hint] = text.cleanupFlags[flag];
    const option = element('label', 'cleanup-option');
    const input = element('input');
    input.type = 'checkbox';
    input.id = id + '-' + flag;
    input.checked = values[flag];
    input.disabled = !found.editable;
    input.setAttribute('aria-describedby', input.id + '-hint');
    input.onchange = () => onDraft(workflow, {
      values: {...values, [flag]: input.checked},
      revision: cardRevision
    }, input.id);
    const copy = element('span', 'cleanup-copy');
    const more = element('small', '', hint);
    more.id = input.id + '-hint';
    copy.append(element('strong', '', label), more);
    option.append(input, copy);
    options.append(option);
  }
  card.append(head, options);

  const reason = note(found, cleanup, scope, text);
  if (reason) card.append(element('p', 'hint', reason));
  if (found.editable) {
    const actions = element('div', 'cleanup-actions');
    const save = element('button', 'outline', text.cleanupSave(scopes[scope]));
    save.type = 'button';
    save.id = id + '-save';
    save.setAttribute('aria-label', text.cleanupSaveLabel(name, scopes[scope]));
    // Without an entry here, a save of the shown values is a choice of its own.
    save.disabled = !changed && !!found.stored;
    save.onclick = () => onSave(workflow, values, cardRevision, name);
    actions.append(save);
    card.append(actions);
  }
  return card;
}

/** The section with both cards. The caller owns the drafts, `{workflow: {values, revision}}`, and renders again after a change. */
export function renderCleanupCards(options) {
  const {text} = options;
  const section = element('section', 'group cleanup');
  section.setAttribute('aria-labelledby', 'cleanup-title');
  const head = element('div', 'group-head');
  const title = element('h2', '', text.cleanupTitle);
  title.id = 'cleanup-title';
  title.prepend(icon('trash'));
  head.append(title);
  const cards = element('div', 'cleanup-cards');
  cards.append(...CLEANUP_WORKFLOWS.map(workflow => renderCard(workflow, options)));
  section.append(head, element('p', 'hint cleanup-intro', text.cleanupIntro), cards);
  return section;
}
