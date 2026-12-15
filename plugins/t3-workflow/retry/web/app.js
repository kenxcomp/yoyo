const $ = s => document.querySelector(s);
const ROLES = ['HOST', 'GENERAL', 'BLUE', 'RED', 'RED_LOGIC', 'ARBITER', 'UI', 'UI_A', 'UI_B', 'DESIGNERS', 'JUDGE', 'PLAN_REVIEWER', 'CR_REVIEWER'];
const PROBLEMS = [
  ['implementation', '实现 / Implementation'],
  ['debugging', '调试 / Debugging'],
  ['design', '设计 / Design'],
  ['ui', '界面 / UI'],
  ['review', '审查 / Review'],
  ['concurrency', '并发 / Concurrency'],
  ['testing', '测试 / Testing'],
  ['routine', '日常 / Routine'],
];
const REASONS = [
  ['buggy_code', '代码有 Bug'],
  ['wrong_approach', '思路跑偏'],
  ['poor_quality', '质量不理想'],
  ['poor_ui_taste', 'UI 审美不佳'],
  ['hallucination', '幻觉 / 编造'],
  ['incomplete', '实现不完整'],
  ['slow_or_stuck', '卡住 / 过慢'],
  ['exploratory_ab', '主动多模对比'],
  ['other', '其他'],
];

let state = null;
const picked = new Map();
const diffCache = new Map();
const busySessions = new Set();
let toastTimer;

function badge(text, extra = '') {
  const el = document.createElement('span');
  el.className = extra ? `badge ${extra}` : 'badge';
  el.textContent = text;
  return el;
}

function toast(msg, error = false) {
  clearTimeout(toastTimer);
  const el = $('#toast');
  el.textContent = msg;
  el.classList.toggle('error', error);
  el.hidden = false;
  toastTimer = setTimeout(() => { el.hidden = true; }, 4000);
}

async function api(body) {
  const headers = {'X-Panel-Token': location.hash.slice(1)};
  const opts = {headers};
  if (body) {
    opts.method = 'POST';
    headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  const res = await fetch(body ? '/api/action' : '/api/state', opts);
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || 'Request failed');
  return data;
}

function modelKey(m) { return `${m.provider}/${m.model}`; }

function populateStaticSelects() {
  const roleSel = $('#roleSelect');
  roleSel.replaceChildren(...ROLES.map(r => new Option(r, r)));
  $('#problemSelect').replaceChildren(...PROBLEMS.map(([v, l]) => new Option(l, v)));
  $('#reasonSelect').replaceChildren(...REASONS.map(([v, l]) => new Option(l, v)));
}

function renderAnchors() {
  const sel = $('#anchorSelect');
  const prev = sel.value;
  sel.replaceChildren(new Option('最近稳定轮次 (latest_stable)', 'latest_stable'));
  for (const run of state.runs || []) {
    const model = run.executedModel || run.model || '';
    const status = run.status || 'unknown';
    const done = status === 'completed';
    const label = `#${run.ordinal ?? '?'} · ${run.providerInstanceId || ''}/${model} [${status}] (${run.runId})`;
    const opt = new Option(label, 'run:' + run.runId);
    opt.disabled = !done;
    sel.add(opt);
  }
  sel.add(new Option('手动输入 Checkpoint ID…', 'checkpoint'));
  if (prev && [...sel.options].some(o => o.value === prev && !o.disabled)) sel.value = prev;
  $('#customCpWrap').hidden = sel.value !== 'checkpoint';
}

function selectedSourcePoint() {
  const val = $('#anchorSelect').value;
  if (val === 'checkpoint') {
    const id = $('#customCp').value.trim();
    if (!id) throw new Error('请输入 Checkpoint ID');
    return {type: 'checkpoint', checkpointId: id};
  }
  if (val.startsWith('run:')) return {type: 'run', runId: val.slice(4)};
  return {type: 'latest_stable'};
}

function renderSnapshots() {
  const list = $('#snapshotList');
  const target = $('#targetSnap');
  const prev = target.value;
  target.replaceChildren(new Option('自动打一个新断点（当前工作区 + 所选锚点）', ''));
  list.replaceChildren();
  for (const s of state.snapshots) {
    const anchor = s.sourcePoint?.runId || s.sourcePoint?.checkpointId || s.sourcePoint?.type || 'latest_stable';
    target.add(new Option(`${s.label} · ${s.gitSha.slice(0, 8)} (${anchor})`, s.id));
    const row = document.createElement('div');
    row.className = 'snap-row';
    const left = document.createElement('div');
    const title = document.createElement('strong');
    title.textContent = s.label;
    const meta = document.createElement('div');
    meta.className = 'snap-meta';
    meta.textContent = [
      `SHA ${s.gitSha.slice(0, 8)}`,
      `锚点 ${anchor}`,
      `脏文件 ${s.dirtyCount}`,
      s.origin ? `原模型 ${s.origin.provider}/${s.origin.model}` : '',
      s.evalCandidate ? '评测候选' : '',
      s.note,
    ].filter(Boolean).join(' · ');
    left.append(title, meta);

    const actions = document.createElement('div');
    actions.className = 'inline';
    const useBtn = document.createElement('button');
    useBtn.className = 'ghost';
    useBtn.textContent = '用于重试';
    useBtn.onclick = () => {
      target.value = s.id;
      $('#sessionOriginPrompt').value = '';
      $('#composerCard').scrollIntoView({behavior: 'smooth'});
    };
    const delBtn = document.createElement('button');
    delBtn.className = 'ghost danger';
    delBtn.textContent = '删除';
    delBtn.onclick = async () => {
      try {
        const res = await api({action: 'deleteSnapshot', snapshotId: s.id});
        state = res.state;
        renderAll();
        toast('断点已删除');
      } catch (e) { toast(e.message, true); }
    };
    actions.append(useBtn, delBtn);
    row.append(left, actions);
    list.append(row);
  }
  if (prev && [...target.options].some(o => o.value === prev)) target.value = prev;
  if (!state.snapshots.length) {
    const empty = document.createElement('span');
    empty.className = 'hint';
    empty.textContent = '尚无断点。点击上方「打断点快照」，或直接创建批量重试计划自动抓点。';
    list.append(empty);
  }
}

function renderCombos() {
  const sel = $('#comboSelect');
  sel.replaceChildren(new Option(state.savedCombos.length ? '选择已保存组合…' : '暂无已保存组合', ''));
  for (const c of state.savedCombos) sel.add(new Option(`${c.name} (${c.routes.length})`, c.name));
}

function isModelAvailable(m) {
  return m && m.access !== 'unauthorized' && m.access !== 'temporary';
}

function liveModelMap() {
  const map = new Map();
  for (const m of state?.models || []) map.set(modelKey(m), m);
  return map;
}

function clampEffort(m, effort) {
  if (!m.efforts?.length) return '';
  if (effort && m.efforts.includes(effort)) return effort;
  return m.defaultEffort || m.efforts[0];
}

function reconcilePicked() {
  const live = liveModelMap();
  for (const [key, entry] of [...picked.entries()]) {
    const m = live.get(key);
    if (!m || !isModelAvailable(m)) {
      picked.delete(key);
      continue;
    }
    const effort = clampEffort(m, entry.effort);
    picked.set(key, {provider: m.provider, model: m.model, effort, effortKey: effort ? (m.effortKey || '') : ''});
  }
}

function renderMatrix() {
  reconcilePicked();
  const box = $('#modelMatrix');
  box.replaceChildren();
  const rescued = new Set((state.personal?.transitions || []).map(t => `${t.winner_provider}/${t.winner_model}`));
  for (const m of state.models) {
    const key = modelKey(m);
    const available = isModelAvailable(m);
    const current = picked.get(key);
    const tile = document.createElement('div');
    tile.className = 'model-tile' + (current ? ' picked' : '') + (available ? '' : ' unavailable');

    const top = document.createElement('div');
    top.className = 'model-top';
    const label = document.createElement('label');
    label.className = 'check';
    const cb = document.createElement('input');
    cb.type = 'checkbox';
    cb.disabled = !available;
    cb.checked = !!current;
    cb.onchange = () => {
      if (cb.checked) {
        const effort = clampEffort(m, m.defaultEffort || '');
        picked.set(key, {provider: m.provider, model: m.model, effort, effortKey: effort ? (m.effortKey || '') : ''});
      } else {
        picked.delete(key);
      }
      renderMatrix();
    };
    const name = document.createElement('span');
    name.className = 'model-name';
    name.textContent = `${m.provider} / ${m.label || m.model}`;
    label.append(cb, name);
    top.append(label);
    if (!available) {
      top.append(badge(m.access === 'unauthorized' ? '未授权' : '暂不可用'));
    } else if (rescued.has(key)) {
      const b = document.createElement('span');
      b.className = 'badge ok';
      b.textContent = '常胜救场';
      top.append(b);
    }
    tile.append(top);

    if (m.efforts?.length) {
      const eff = document.createElement('select');
      eff.disabled = !available;
      for (const e of m.efforts) eff.add(new Option(`${m.effortKey || 'effort'}: ${e}`, e));
      eff.value = clampEffort(m, current?.effort);
      eff.onchange = () => {
        picked.set(key, {provider: m.provider, model: m.model, effort: eff.value, effortKey: m.effortKey || ''});
        renderMatrix();
      };
      tile.append(eff);
    }
    box.append(tile);
  }
  $('#selectedCount').textContent = `已选择 ${picked.size} 个重试候选模型`;
  $('#planBtn').disabled = picked.size === 0;
}

function renderSessions() {
  const box = $('#sessionList');
  box.replaceChildren();
  if (!state.sessions.length) {
    const empty = document.createElement('span');
    empty.className = 'hint';
    empty.textContent = '暂无重试会话。先在上方勾选多个模型并创建批量重试计划。';
    box.append(empty);
    return;
  }
  for (const s of state.sessions) {
    const card = document.createElement('div');
    card.className = 'session-card';
    const head = document.createElement('div');
    head.className = 'form-row align-center space-between';
    const info = document.createElement('div');
    info.className = 'inline';
    const sid = document.createElement('strong');
    sid.textContent = s.id;
    info.append(sid, badge(s.status), badge(s.mode), badge(`${s.role} / ${s.problem}`), badge(s.reason));

    const terminal = s.candidates.every(c => ['completed', 'failed', 'cancelled'].includes(c.status));
    const inFlight = busySessions.has(s.id);
    const hasRetainedWorktrees = s.candidates.some(c => !!c.worktreePath);
    const headBtns = document.createElement('div');
    headBtns.className = 'inline';

    if (s.mode === 'worktree' && hasRetainedWorktrees) {
      const diffBtn = document.createElement('button');
      diffBtn.className = 'ghost';
      diffBtn.textContent = '刷新 Diff';
      diffBtn.disabled = inFlight;
      diffBtn.onclick = async () => {
        try {
          const res = await api({action: 'diffs', sessionId: s.id});
          diffCache.set(s.id, res.diffs);
          renderSessions();
          toast('Diff 已刷新');
        } catch (e) { toast(e.message, true); }
      };
      headBtns.append(diffBtn);
    }
    if (!s.outcome) {
      const rejectBtn = document.createElement('button');
      rejectBtn.className = 'ghost danger';
      rejectBtn.textContent = '全部不满意';
      rejectBtn.disabled = inFlight || !terminal;
      rejectBtn.onclick = () => resolveSession(s.id, 'all_rejected', '', false, true);
      const hasRunning = s.candidates.some(c => c.status === 'running');
      const cancelBtn = document.createElement('button');
      cancelBtn.className = 'ghost danger';
      cancelBtn.textContent = hasRunning ? '取消会话（保留运行中工作树）' : '取消会话';
      cancelBtn.disabled = inFlight;
      cancelBtn.onclick = () => resolveSession(s.id, 'cancelled', '', false, !hasRunning);
      headBtns.append(rejectBtn, cancelBtn);
    } else if (hasRetainedWorktrees) {
      const cleanBtn = document.createElement('button');
      cleanBtn.className = 'ghost danger';
      cleanBtn.textContent = '清理保留工作树';
      cleanBtn.disabled = inFlight;
      cleanBtn.onclick = () => cleanupSessionWorktrees(s.id);
      headBtns.append(cleanBtn);
    }
    if (!s.blind || !!s.outcome) {
      const evalBtn = document.createElement('button');
      evalBtn.className = 'ghost';
      evalBtn.textContent = '导出评测题 JSON';
      evalBtn.disabled = inFlight;
      evalBtn.onclick = async () => {
        try {
          const res = await api({action: 'exportEval', sessionId: s.id});
          $('#evalJson').textContent = JSON.stringify(res.evalCase, null, 2);
          $('#evalDialog').showModal();
        } catch (e) { toast(e.message, true); }
      };
      headBtns.append(evalBtn);
    }
    head.append(info, headBtns);
    card.append(head);

    const grid = document.createElement('div');
    grid.className = 'cand-grid';
    const diffs = diffCache.get(s.id) || {};
    const reveal = !s.blind || !!s.outcome;
    for (const c of s.candidates) {
      const cc = document.createElement('div');
      cc.className = 'cand-card' + (s.winnerId === c.id ? ' winner' : '');
      const title = document.createElement('strong');
      title.textContent = reveal ? `${c.alias} · ${c.provider}/${c.model}${c.effort ? ' (' + c.effort + ')' : ''}` : `${c.alias}（盲测隐藏）`;
      const meta = document.createElement('div');
      meta.className = 'hint';
      const d = diffs[c.id];
      meta.textContent = [
        `状态 ${c.status}`,
        c.elapsedMs != null ? `${(c.elapsedMs / 1000).toFixed(1)}s` : '',
        d?.error ? `Diff 错误: ${d.error}` : (d ? `改动 ${d.changedCount} 文件` : (c.worktreePath ? '独立 Worktree 已就绪' : '')),
        c.resultRef ? `快照 ${c.resultRef}` : '',
        s.winnerId === c.id ? '★ 已采纳胜出' : '',
      ].filter(Boolean).join(' · ');
      cc.append(title, meta);
      if (d?.stat) {
        const pre = document.createElement('pre');
        pre.textContent = d.stat;
        cc.append(pre);
      }
      if (d && (d.files?.length || d.patch)) {
        const det = document.createElement('details');
        det.className = 'diff-details';
        const sum = document.createElement('summary');
        sum.textContent = `查看文件列表与完整补丁 (${d.files?.length ?? d.changedCount ?? 0} 文件)`;
        det.append(sum);
        if (d.files?.length) {
          const fl = document.createElement('pre');
          fl.className = 'diff-files';
          fl.textContent = d.files.map(f => `${f.status}\t${f.path}`).join('\n');
          det.append(fl);
        }
        if (d.patch) {
          const patchPre = document.createElement('pre');
          patchPre.className = 'diff-patch';
          patchPre.textContent = d.patch;
          det.append(patchPre);
        }
        cc.append(det);
      }
      if (c.summary) {
        const p = document.createElement('div');
        p.className = 'hint';
        p.textContent = c.summary;
        cc.append(p);
      }
      if (!s.outcome) {
        const acts = document.createElement('div');
        acts.className = 'inline';
        const ready = terminal && c.status === 'completed' && !inFlight;
        const adoptBtn = document.createElement('button');
        adoptBtn.className = 'primary';
        adoptBtn.textContent = c.worktreePath ? '采纳并合回代码' : '选为胜出';
        adoptBtn.disabled = !ready;
        adoptBtn.onclick = () => resolveSession(s.id, 'selected', c.id, !!c.worktreePath, true);
        const mergeBtn = document.createElement('button');
        mergeBtn.className = 'ghost';
        mergeBtn.textContent = c.worktreePath ? '融合采纳（保留兄弟工作树）' : '融合采纳';
        mergeBtn.disabled = !ready;
        mergeBtn.onclick = () => resolveSession(s.id, 'merged', c.id, !!c.worktreePath, false);
        acts.append(adoptBtn, mergeBtn);
        cc.append(acts);
      }
      grid.append(cc);
    }
    card.append(grid);
    box.append(card);
  }
}

async function resolveSession(sessionId, outcome, winnerId, adopt, cleanup = true) {
  if (busySessions.has(sessionId)) return;
  busySessions.add(sessionId);
  renderSessions();
  try {
    const res = await api({action: 'resolve', sessionId, outcome, winnerId, adopt, cleanup, recordMetrics: true});
    state = res.state;
    toast(res.resolved.metricsRecorded ? '已采纳并记录对比指标' : '已更新会话状态');
  } catch (e) {
    toast(e.message, true);
  } finally {
    busySessions.delete(sessionId);
    renderAll();
  }
}

async function cleanupSessionWorktrees(sessionId) {
  if (busySessions.has(sessionId)) return;
  busySessions.add(sessionId);
  renderSessions();
  try {
    const res = await api({action: 'cleanupWorktrees', sessionId});
    state = res.state;
    toast(`已清理 ${res.cleaned.cleanedWorktrees.length} 个临时工作树（快照已保留）`);
  } catch (e) {
    toast(e.message, true);
  } finally {
    busySessions.delete(sessionId);
    renderAll();
  }
}

function renderAll() {
  $('#loading').hidden = true;
  $('#app').hidden = false;
  $('#meta').textContent = `${state.project} · ${state.models.length} 模型`;
  const total = state.personal?.totalComparisons || 0;
  const badge = $('#personalBadge');
  badge.hidden = !total;
  if (total) badge.textContent = `本地已累计 ${total} 次对比`;
  renderAnchors();
  renderSnapshots();
  renderCombos();
  renderMatrix();
  renderSessions();
}

async function load() {
  try {
    state = await api();
    renderAll();
  } catch (e) {
    $('#loading').textContent = e.message;
    toast(e.message, true);
  }
}

populateStaticSelects();
$('#anchorSelect').onchange = () => { $('#customCpWrap').hidden = $('#anchorSelect').value !== 'checkpoint'; };
$('#reload').onclick = load;
$('#createSnap').onclick = async () => {
  try {
    const res = await api({
      action: 'snapshot',
      label: $('#snapLabel').value,
      note: $('#snapNote').value,
      prompt: $('#snapPrompt').value,
      sourcePoint: selectedSourcePoint(),
      evalCandidate: $('#snapEval').checked,
    });
    state = res.state;
    $('#snapLabel').value = '';
    $('#snapNote').value = '';
    $('#snapPrompt').value = '';
    renderAll();
    toast(`已创建断点 ${res.created.id}`);
  } catch (e) { toast(e.message, true); }
};
$('#comboSelect').onchange = () => {
  const combo = state.savedCombos.find(c => c.name === $('#comboSelect').value);
  if (!combo) return;
  picked.clear();
  const live = liveModelMap();
  const skipped = [];
  for (const r of combo.routes) {
    const key = modelKey(r);
    const m = live.get(key);
    if (!m || !isModelAvailable(m)) {
      skipped.push(key);
      continue;
    }
    const effort = clampEffort(m, r.effort);
    picked.set(key, {provider: m.provider, model: m.model, effort, effortKey: effort ? (m.effortKey || '') : ''});
  }
  renderMatrix();
  if (skipped.length) toast(`已跳过当前不可用模型：${skipped.join(', ')}`, true);
};
$('#saveCombo').onclick = async () => {
  if (!picked.size) return toast('请先勾选至少 1 个模型', true);
  const name = prompt('输入救场组合名称（如：三强救场组）');
  if (!name) return;
  try {
    const res = await api({action: 'saveCombo', name, routes: [...picked.values()]});
    state = res.state;
    renderCombos();
    toast('已保存组合');
  } catch (e) { toast(e.message, true); }
};
$('#deleteCombo').onclick = async () => {
  const name = $('#comboSelect').value;
  if (!name) return;
  try {
    const res = await api({action: 'deleteCombo', name});
    state = res.state;
    renderCombos();
    toast('已删除组合');
  } catch (e) { toast(e.message, true); }
};
$('#targetSnap').onchange = () => { $('#sessionOriginPrompt').value = ''; };
$('#planBtn').onclick = async () => {
  try {
    const snapshotId = $('#targetSnap').value || null;
    const res = await api({
      action: 'planSession',
      snapshotId,
      sourcePoint: snapshotId ? null : selectedSourcePoint(),
      mode: $('#modeSelect').value,
      role: $('#roleSelect').value,
      problem: $('#problemSelect').value,
      reason: $('#reasonSelect').value,
      blind: $('#blindMode').checked,
      evalCandidate: $('#sessionEval').checked,
      originPrompt: $('#sessionOriginPrompt').value,
      prompt: $('#retryPrompt').value,
      candidates: [...picked.values()],
    });
    state = res.state;
    $('#sessionOriginPrompt').value = '';
    $('#retryPrompt').value = '';
    renderAll();
    $('#dispatchBox').hidden = false;
    $('#dispatchCmd').textContent = `/t3-retry 请并发派发刚才创建的批量重试会话 ${res.session.id}（共 ${res.session.candidates.length} 个候选模型）`;
    toast(`已创建会话 ${res.session.id}`);
  } catch (e) { toast(e.message, true); }
};
$('#copyDispatch').onclick = async () => {
  try {
    await navigator.clipboard.writeText($('#dispatchCmd').textContent);
    toast('已复制派发指令，请粘贴到当前 T3 对话');
  } catch { toast('请手动复制框内指令', true); }
};
$('#copyEval').onclick = async () => {
  try {
    await navigator.clipboard.writeText($('#evalJson').textContent);
    toast('已复制评测题 JSON');
  } catch { toast('复制失败', true); }
};
$('#closeEval').onclick = () => $('#evalDialog').close();

load();
