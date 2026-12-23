import {element, icon} from './elements.js';

const SCOPE_ORDER = ['global', 'project', 'thread', 'task'];
export const MAX_UI_PROMPT_LEN = 1000;

export function resolveUiDesign(policy, scope, scopes, text) {
  let mode = 'dual-model';
  let modeSource = text.base;
  let modeKind = 'base';
  let modeExplicit = false;
  let prompt = '';
  let promptSource = '';
  let promptKind = 'none';
  let promptExplicit = false;

  for (const key of SCOPE_ORDER) {
    const layer = policy?.layers?.[key];
    if (layer && Object.hasOwn(layer, 'uiDesign')) {
      mode = layer.uiDesign;
      modeExplicit = key === scope;
      [modeSource, modeKind] = key === scope ? [text.setHere, 'explicit'] : [text.from(scopes[key]), 'inherit'];
    }
    if (layer && Object.hasOwn(layer, 'uiDesignPrompt')) {
      prompt = layer.uiDesignPrompt;
      promptExplicit = key === scope;
      [promptSource, promptKind] = key === scope ? [text.setHere, 'explicit'] : [text.from(scopes[key]), 'inherit'];
    }
    if (key === scope) break;
  }

  return {mode, modeSource, modeKind, modeExplicit, prompt, promptSource, promptKind, promptExplicit};
}

export function renderUiDesignCard({
  state, scope, scopes, text, draftPrompt, onPromptInput,
  onSaveMode, onResetMode, onSavePrompt, onResetPrompt
}) {
  const resolved = resolveUiDesign(state.policy, scope, scopes, text);
  const card = element('article', 'ui-mode-card from-' + resolved.modeKind);
  card.id = 'ui-design-mode';
  card.setAttribute('aria-labelledby', 'ui-design-mode-title');

  const head = element('div', 'role-head');
  const info = element('div', 'info');
  const title = element('h3', '', text.uiModeTitle);
  title.id = 'ui-design-mode-title';
  info.append(title, element('p', '', text.uiModeDesc));

  const meta = element('div', 'role-meta');
  meta.append(element('span', 'src src-' + resolved.modeKind, resolved.modeSource));
  const resetBtn = element('button', 'restore');
  resetBtn.type = 'button';
  resetBtn.append(icon('restore'), element('span', '', text.reset));
  resetBtn.hidden = !resolved.modeExplicit;
  resetBtn.title = text.resetHint;
  resetBtn.setAttribute('aria-label', text.resetLabel(text.uiModeTitle));
  resetBtn.onclick = () => onResetMode();
  meta.append(resetBtn);
  head.append(info, meta);

  const options = element('div', 'ui-mode-options');
  options.setAttribute('role', 'radiogroup');
  options.setAttribute('aria-labelledby', 'ui-design-mode-title');

  const items = [
    ['dual-model', text.uiModeDualTitle, text.uiModeDualTag, text.uiModeDualDesc],
    ['external-handoff', text.uiModeExtTitle, text.uiModeExtTag, text.uiModeExtDesc]
  ];
  for (const [value, label, tag, desc] of items) {
    const active = resolved.mode === value;
    const opt = element('button', 'ui-mode-option' + (active ? ' active' : ''));
    opt.type = 'button';
    opt.dataset.uiMode = value;
    opt.setAttribute('role', 'radio');
    opt.setAttribute('aria-checked', String(active));
    const top = element('div', 'ui-mode-option-head');
    top.append(
      element('span', 'ui-mode-radio', ''),
      element('strong', '', label),
      element('span', 'ui-mode-tag', tag)
    );
    opt.append(top, element('span', 'ui-mode-option-desc', desc));
    opt.onclick = () => {
      if (resolved.mode === value && resolved.modeExplicit) return;
      onSaveMode(value, label);
    };
    options.append(opt);
  }

  card.append(head, options);

  if (resolved.mode === 'external-handoff') {
    card.append(element('p', 'ui-mode-callout', text.uiModeExtActiveNote));

    const promptBox = element('div', 'ui-prompt-box');
    const promptHead = element('div', 'ui-prompt-head');
    const promptLabel = element('label', '', text.uiPromptLabel);
    promptLabel.htmlFor = 'uiDesignPrompt';
    const currentText = draftPrompt ?? resolved.prompt;
    const promptMeta = element('div', 'role-meta');
    if (resolved.promptSource) {
      promptMeta.append(element('span', 'src src-' + resolved.promptKind, resolved.promptSource));
    }
    const counter = element('span', 'ui-prompt-count', text.uiPromptCounter(currentText.length, MAX_UI_PROMPT_LEN));
    promptMeta.append(counter);
    promptHead.append(promptLabel, promptMeta);

    const textarea = document.createElement('textarea');
    textarea.id = 'uiDesignPrompt';
    textarea.rows = 3;
    textarea.maxLength = MAX_UI_PROMPT_LEN;
    textarea.placeholder = text.uiPromptPlaceholder;
    textarea.value = currentText;

    const actions = element('div', 'ui-prompt-actions');
    const saveBtn = element('button', 'outline', text.uiPromptSave);
    saveBtn.type = 'button';
    const syncButtons = () => {
      const val = textarea.value;
      counter.textContent = text.uiPromptCounter(val.length, MAX_UI_PROMPT_LEN);
      saveBtn.disabled = val.trim() === resolved.prompt.trim();
    };
    textarea.oninput = () => {
      onPromptInput(textarea.value);
      syncButtons();
    };
    saveBtn.onclick = () => onSavePrompt(textarea.value);
    syncButtons();
    actions.append(saveBtn);

    if (resolved.promptExplicit) {
      const resetPrompt = element('button', 'restore');
      resetPrompt.type = 'button';
      resetPrompt.append(icon('restore'), element('span', '', text.uiPromptReset));
      resetPrompt.title = text.resetHint;
      resetPrompt.onclick = () => onResetPrompt();
      actions.append(resetPrompt);
    }

    promptBox.append(promptHead, textarea, actions);
    card.append(promptBox);
  }

  return {card, resolved};
}
