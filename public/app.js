// ===================================================================
// A Team dashboard - polls the server and renders 4 views:
//   Board (tickets + live log), Team (agents), Usage (tokens), Settings
// ===================================================================
const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

let S = null;                                    // latest /api/state
let view = location.hash.slice(1) || 'board';
let floorId = +localStorage.getItem('floor') || 0;
let lastLogId = 0, logFloor = null, clockSkew = 0;

// ---------- helpers ----------
const fmtN = n => { n = +n || 0; return n >= 1e6 ? (n / 1e6).toFixed(n >= 1e7 ? 0 : 1) + 'M' : n >= 1e3 ? (n / 1e3).toFixed(n >= 1e4 ? 0 : 1) + 'k' : String(Math.round(n)); };
const fmt$ = n => '$' + (+n || 0).toFixed(+n >= 100 ? 0 : 2);
const fmtDur = ms => { const s = Math.round(ms / 1000); return s < 60 ? s + 's' : Math.floor(s / 60) + 'm ' + String(s % 60).padStart(2, '0') + 's'; };
const fmtTime = ts => new Date(ts * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
const COLORS = ['#7c6cf6', '#4f8cff', '#22c55e', '#f5a524', '#ef4c8a', '#14b8a6', '#f97316', '#a855f7'];
const colorFor = s => { let h = 0; for (const c of String(s)) h = (h * 31 + c.charCodeAt(0)) >>> 0; return COLORS[h % COLORS.length]; };
const initials = s => String(s).split(/\s+/).map(w => w[0]).join('').slice(0, 2).toUpperCase();
const avatar = (name, cls = '', live = '') =>
  `<div class="avatar ${cls}" style="background:${colorFor(name)}">${esc(initials(name))}${live ? `<span class="live ${live}"></span>` : ''}</div>`;

/** Replace innerHTML only if it changed and the user isn't typing inside it. */
function setHTML(el, html) {
  if (!el || el._html === html) return;
  const a = document.activeElement;
  if (a && el.contains(a) && /INPUT|SELECT|TEXTAREA/.test(a.tagName)) return;
  el.innerHTML = html; el._html = html;
}

function toast(msg, err) {
  const t = document.createElement('div');
  t.className = 'toast' + (err ? ' err' : ''); t.textContent = msg;
  $('#toasts').appendChild(t); setTimeout(() => t.remove(), 4000);
}

async function api(path, body) {
  const r = await fetch(path, body === undefined ? {} : { method: 'POST', body: JSON.stringify(body) });
  const j = await r.json();
  if (!r.ok) { toast(j.error || 'Something went wrong', true); throw new Error(j.error); }
  return j;
}

// ---------- theme ----------
function applyTheme(t) {
  localStorage.setItem('theme', t);
  const dark = t === 'dark' || (t === 'system' && matchMedia('(prefers-color-scheme: dark)').matches);
  document.documentElement.dataset.theme = dark ? 'dark' : 'light';
  $$('.seg button[data-t]').forEach(b => b.classList.toggle('on', b.dataset.t === t));
}
$$('.seg button[data-t]').forEach(b => b.onclick = () => applyTheme(b.dataset.t));
matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => applyTheme(localStorage.getItem('theme') || 'system'));
applyTheme(localStorage.getItem('theme') || 'system');

// ---------- navigation ----------
function go(v) {
  view = v; location.hash = v;
  $$('.view').forEach(s => s.classList.toggle('active', s.id === 'view-' + v));
  $$('.nav-item').forEach(b => b.classList.toggle('active', b.dataset.view === v));
  render();
  if (v === 'usage') loadUsage();
  if (v === 'settings') loadRepos();
}
$$('.nav-item').forEach(b => b.onclick = () => go(b.dataset.view));
window.addEventListener('hashchange', () => { const v = location.hash.slice(1); if (v && v !== view) go(v); });
$('#add-floor-side').onclick = () => { go('settings'); setTimeout(() => $('#add-floor').scrollIntoView({ behavior: 'smooth' }), 50); };

function pickFloor(id) {
  floorId = id; localStorage.setItem('floor', id);
  lastLogId = 0; logFloor = null;
  if (view !== 'board') go('board'); else refresh();
}

// ---------- polling ----------
async function refresh() {
  try { S = await api('/api/state?floor=' + floorId); }
  catch { return; }
  clockSkew = Date.now() / 1000 - S.now;
  if (!S.floors.find(f => f.id === floorId) && S.floors.length) { floorId = S.floors[0].id; localStorage.setItem('floor', floorId); }
  render();
}

function render() {
  if (!S) return;
  renderSidebar(); renderTopbar();
  if (view === 'board') renderBoard();
  if (view === 'team') renderTeam();
  if (view === 'settings') renderSettings();
}

// ---------- sidebar + topbar ----------
function renderSidebar() {
  const busyFloors = new Set(S.agents.filter(a => a.busy).map(a => a.floor_id));
  setHTML($('#floor-list'), S.floors.map(f => `
    <button class="floor-item ${f.id === floorId ? 'active' : ''}" data-floor="${f.id}">
      <span class="floor-dot ${f.state === 'error' ? 'err' : busyFloors.has(f.id) || f.state === 'cloning' ? 'busy' : ''}"></span>
      <span class="name">${esc(f.name)}</span>
      ${f.github ? '<span class="badge" title="Connected to GitHub">⎇</span>' : ''}
      ${f.open_tickets ? `<span class="badge">${f.open_tickets}</span>` : ''}
    </button>`).join('') || '<div class="empty">No floors yet</div>');
  $$('#floor-list [data-floor]').forEach(b => b.onclick = () => pickFloor(+b.dataset.floor));

  const c = S.claude || {}, g = S.github || {};
  setHTML($('#acct-claude'), `<span class="status-dot ${c.loggedIn ? '' : 'off'}"></span><span class="lbl">Claude</span><span class="val">${c.loggedIn ? esc(c.subscriptionType || c.email || 'signed in') : 'Sign in'}</span>`);
  setHTML($('#acct-github'), `<span class="status-dot ${g.user ? '' : 'off'}"></span><span class="lbl">GitHub</span><span class="val">${g.user ? '@' + esc(g.user) + ((g.accounts || []).length > 1 ? ` +${g.accounts.length - 1}` : '') : 'Connect'}</span>`);

  const working = S.agents.filter(a => a.busy).length;
  $('#nav-working').hidden = !working; $('#nav-working').textContent = working + ' working';
  const waiting = S.tickets.filter(t => t.status === 'awaiting_deploy').length;
  $('#nav-deploy').hidden = !waiting; $('#nav-deploy').textContent = waiting + ' to deploy';
}
$('#acct-claude').onclick = $('#acct-github').onclick = () => go('settings');

function planMeters(plan, big) {
  const w = plan?.unifiedWindows; if (!w) return '';
  const label = { five_hour: '5-hour', seven_day: '7-day', seven_day_opus: '7-day Opus', seven_day_sonnet: '7-day Sonnet' };
  return Object.entries(w).map(([k, v]) => {
    const pct = Math.round((v.utilization || 0) * 100);
    const reset = v.resetsAt ? new Date(v.resetsAt * 1000).toLocaleString([], { weekday: 'short', hour: '2-digit', minute: '2-digit' }) : '';
    return big
      ? `<div class="plan-meter"><div class="row"><b>${label[k] || k} window</b><span>${pct}% used</span></div>
           <div class="bar ${pct > 80 ? 'hot' : ''}"><i style="width:${pct}%"></i></div>
           <div class="faint small" style="margin-top:5px">Resets ${reset}</div></div>`
      : `<div class="meter" title="Resets ${reset}"><div class="row"><span>${label[k] || k}</span><span>${pct}%</span></div>
           <div class="bar ${pct > 80 ? 'hot' : ''}"><i style="width:${pct}%"></i></div></div>`;
  }).join('');
}

function renderTopbar() {
  const f = S.floors.find(x => x.id === floorId);
  const titles = { board: f ? f.name : 'Board', team: 'Team', usage: 'Usage', settings: 'Settings' };
  $('#page-title').textContent = titles[view];
  let sub = '';
  if (view === 'board' && f) {
    sub = `<span>⎇ ${esc(f.main_branch)}</span>` +
      (f.github ? `<a href="https://github.com/${esc(f.github)}" target="_blank">github.com/${esc(f.github)}</a>` : '<span class="pill">local only</span>') +
      `<span>${S.agents.filter(a => a.floor_id === f.id).length} agents</span>`;
  } else if (view === 'team') sub = 'Who is on each floor and what they are doing right now';
  else if (view === 'usage') sub = 'Tokens, cost and plan limits across the whole team';
  else if (view === 'settings') sub = 'Accounts, floors and appearance';
  setHTML($('#page-sub'), sub);
  setHTML($('#top-meters'), planMeters(S.plan, false));
}

// ---------- BOARD ----------
const COLS = [
  { key: 'todo', title: 'Todo', color: 'var(--faint)', has: ['todo'] },
  { key: 'progress', title: 'In progress', color: 'var(--amber)', has: ['in_progress'] },
  { key: 'review', title: 'Review', color: 'var(--accent)', has: ['review', 'reviewing'] },
  { key: 'deploy', title: 'Awaiting deploy', color: 'var(--green)', has: ['awaiting_deploy', 'deploying'] },
  { key: 'done', title: 'Done', color: 'var(--blue)', has: ['done', 'failed'] },
];

function ticketCard(t) {
  const agent = S.agents.find(a => a.id === t.agent_id);
  const working = agent?.busy?.ticket === t.id;
  const label = {
    todo: t.attempts ? '↩ back to dev with notes' : 'Waiting for a free developer',
    in_progress: 'Writing code', review: 'Waiting for a reviewer', reviewing: 'Reviewing',
    awaiting_deploy: 'Approved · waiting for you', deploying: 'Deploying…', done: 'Shipped', failed: 'Failed · see activity log',
  }[t.status];
  const link = t.pr_url ? `<a href="${esc(t.pr_url)}" target="_blank">PR #${esc(t.pr_url.split('/').pop())}</a>`
    : t.branch ? `<span class="mono faint">${esc(t.branch)}</span>` : '';
  return `<div class="tcard ${t.status === 'failed' ? 'failed' : ''} ${working ? 'working' : ''}">
    <div class="tid">T-${t.id} ${t.attempts > 1 ? `<span class="pill warn">attempt ${t.attempts}</span>` : ''}
      ${['todo', 'failed', 'done'].includes(t.status) ? `<button class="icon-btn x" title="Remove" data-del="${t.id}">×</button>` : ''}</div>
    <div class="text">${esc(t.text)}</div>
    <div class="meta">
      ${t.agent_name && t.status !== 'todo' ? `<span class="who">${avatar(t.agent_name, 'sm')}${esc(t.agent_name)}</span>` : `<span>${label}</span>`}
      ${t.tokens ? `<span class="usage" title="${fmt$(t.cost)} API-equivalent">${fmtN(t.tokens)} tok</span>` : ''}
    </div>
    ${t.agent_name && t.status !== 'todo' ? `<div class="faint small" style="margin-top:4px">${label}</div>` : ''}
    ${working ? `<div class="doing">● ${esc(agent.busy.activity)}</div>` : ''}
    ${t.feedback && ['todo', 'failed'].includes(t.status) ? `<div class="fb">${esc(t.feedback)}</div>` : ''}
    ${link ? `<div style="margin-top:6px;font-size:12px">${link}</div>` : ''}
    ${t.status === 'awaiting_deploy' ? `<div class="act"><button class="btn green sm" data-deploy="${t.id}">🚀 Deploy</button></div>` : ''}
    ${t.status === 'failed' ? `<div class="act"><button class="btn sm" data-retry="${t.id}">↻ Retry</button></div>` : ''}
  </div>`;
}

function renderBoard() {
  const f = S.floors.find(x => x.id === floorId);
  let banners = '';
  if (!S.claude?.loggedIn) banners += `<div class="banner bad">⏸ Agents are paused: no Claude account is signed in.<button class="btn sm" onclick="claudeLogin()">Sign in to Claude</button></div>`;
  if (f?.state === 'cloning') banners += `<div class="banner warn">⏳ ${esc(f.state_msg || 'Cloning…')}</div>`;
  if (f?.state === 'error') banners += `<div class="banner bad">⚠ ${esc(f.state_msg)}</div>`;
  if (f && !S.agents.some(a => a.floor_id === f.id && a.enabled && a.role === 'dev'))
    banners += `<div class="banner warn">No active developer on this floor. Tickets will wait.<button class="btn sm" onclick="go('team')">Hire one</button></div>`;
  setHTML($('#board-banners'), banners);
  $('#composer').placeholder = f ? `What should the team build on ${f.name}?` : 'Add a floor first';

  setHTML($('#board'), COLS.map(c => {
    const ts = S.tickets.filter(t => c.has.includes(t.status));
    return `<div class="col"><div class="col-head"><span class="dot" style="background:${c.color}"></span>${c.title}<span class="n">${ts.length}</span></div>
      ${ts.map(ticketCard).join('') || '<div class="empty">Nothing here</div>'}</div>`;
  }).join(''));
  $$('[data-deploy]').forEach(b => b.onclick = async () => { b.disabled = true; b.textContent = 'Deploying…'; await api(`/api/tickets/${b.dataset.deploy}/deploy`, {}); });
  $$('[data-retry]').forEach(b => b.onclick = () => api(`/api/tickets/${b.dataset.retry}/retry`, {}).then(refresh));
  $$('[data-del]').forEach(b => b.onclick = () => confirm('Remove this ticket from the board?') && api(`/api/tickets/${b.dataset.del}/delete`, {}).then(refresh));

  // live log (append only new lines)
  const log = $('#log');
  if (logFloor !== floorId) { log.innerHTML = ''; lastLogId = 0; logFloor = floorId; }
  const fresh = S.logs.filter(l => l.id > lastLogId);
  if (fresh.length) {
    const stick = log.scrollTop + log.clientHeight >= log.scrollHeight - 30;
    log.insertAdjacentHTML('beforeend', fresh.map(l =>
      `<div class="l-${l.kind}"><span class="ts">${fmtTime(l.ts)}</span> ${l.ticket_id ? 'T-' + l.ticket_id + ' ' : ''}${esc(l.text)}</div>`).join(''));
    lastLogId = fresh.at(-1).id;
    if (stick) log.scrollTop = log.scrollHeight;
  }
  if (!log.children.length) log.innerHTML = '<div class="faint">No activity yet. Send the team a task.</div>';
  $('#log-floor').textContent = f?.name || '';
}

async function send() {
  const box = $('#composer'), text = box.value.trim();
  if (!text || !floorId) return;
  await api('/api/tickets', { floor_id: floorId, text });
  box.value = ''; box.style.height = ''; toast('Ticket created. The team is on it.');
  refresh();
}
$('#send').onclick = send;
$('#composer').addEventListener('keydown', e => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) send(); });
$('#composer').addEventListener('input', e => { e.target.style.height = ''; e.target.style.height = e.target.scrollHeight + 'px'; });

// ---------- TEAM ----------
function renderTeam() {
  const A = S.agents, working = A.filter(a => a.busy), paused = A.filter(a => !a.enabled);
  setHTML($('#team-stats'), [
    ['Agents', A.length, `${A.filter(a => a.role === 'dev').length} devs · ${A.filter(a => a.role === 'reviewer').length} reviewers`],
    ['Working now', working.length, working.map(a => a.name).join(', ') || 'everyone is idle'],
    ['Idle', A.length - working.length - paused.length, 'ready for tickets'],
    ['Paused', paused.length, 'won\'t pick up work'],
  ].map(([k, v, s]) => `<div class="card stat"><div class="k">${k}</div><div class="v">${v}</div><div class="s">${esc(s)}</div></div>`).join(''));

  const now = Date.now() / 1000 - clockSkew;
  setHTML($('#team-floors'), S.floors.map(f => {
    const fa = A.filter(a => a.floor_id === f.id);
    return `<div class="section-title"><h2>${esc(f.name)}</h2><span class="muted small">${fa.length} agent${fa.length === 1 ? '' : 's'}</span></div>
      <div class="agents">${fa.map(a => {
        const live = a.busy ? 'on' : a.enabled ? 'idle' : '';
        const doing = a.busy
          ? `<b>T-${a.busy.ticket}</b> · ${esc(a.busy.activity)}<div class="faint small">for ${fmtDur((now - a.busy.since) * 1000)}</div>`
          : a.enabled ? '<span class="muted">Idle · waiting for a ticket</span>' : '<span class="faint">Paused</span>';
        return `<div class="card agent ${a.enabled ? '' : 'paused'}">
          <div class="top">${avatar(a.name, '', live)}
            <div style="flex:1"><div class="nm">${esc(a.name)}</div>
              <span class="pill ${a.role}">${a.role === 'dev' ? '👷 Developer' : '🔍 Reviewer'}</span></div></div>
          <div class="doing ${a.busy ? 'on' : ''}">${doing}</div>
          <div class="nums"><div><b>${a.tickets_worked}</b><span>tickets</span></div>
            <div><b>${fmtN(a.tokens)}</b><span>tokens</span></div><div><b>${fmt$(a.cost)}</b><span>API equiv.</span></div></div>
          <div class="foot">
            <select class="input" data-model="${a.id}" title="Model">
              ${[['', 'Default model'], ['haiku', 'Haiku'], ['sonnet', 'Sonnet'], ['opus', 'Opus']].map(([v, l]) => `<option value="${v}" ${(a.model || '') === v ? 'selected' : ''}>${l}</option>`).join('')}
            </select>
            <button class="btn sm" data-toggle="${a.id}">${a.enabled ? '⏸ Pause' : '▶ Resume'}</button>
            <button class="btn sm danger" data-remove="${a.id}" title="Remove agent">✕</button>
          </div></div>`;
      }).join('') || '<div class="empty">No agents on this floor</div>'}</div>`;
  }).join(''));

  $$('[data-toggle]').forEach(b => b.onclick = () => api(`/api/agents/${b.dataset.toggle}/toggle`, {}).then(refresh));
  $$('[data-remove]').forEach(b => b.onclick = () => confirm('Remove this agent from the team?') && api(`/api/agents/${b.dataset.remove}/remove`, {}).then(refresh));
  $$('[data-model]').forEach(s => s.onchange = () => api(`/api/agents/${s.dataset.model}/model`, { model: s.value }).then(() => { s.blur(); toast('Model updated'); refresh(); }));

  const sel = $('#hire-floor');
  const opts = S.floors.map(f => `<option value="${f.id}" ${f.id === floorId ? 'selected' : ''}>${esc(f.name)}</option>`).join('');
  if (sel._opts !== opts && document.activeElement !== sel) { sel.innerHTML = opts; sel._opts = opts; }
}

$('#hire-form').onsubmit = async e => {
  e.preventDefault();
  const d = Object.fromEntries(new FormData(e.target));
  await api('/api/agents', d);
  toast(`${d.name} joined the team`); e.target.name.value = ''; refresh();
};

// ---------- USAGE ----------
async function loadUsage() {
  if (view !== 'usage') return;
  const U = await api('/api/usage');
  const T = U.totals;
  const shipped = (U.status.find(s => s.status === 'done') || {}).n || 0;
  setHTML($('#usage-stats'), [
    ['Total tokens', fmtN(T.tokens), `${fmtN(T.output)} written by Claude`],
    ['API-equivalent cost', fmt$(T.cost), 'what it would cost on the API. Your plan covers it'],
    ['Agent runs', T.runs, `on ${T.tickets} tickets`],
    ['Tickets shipped', shipped, 'deployed after your approval'],
    ['Avg run time', fmtDur(T.avg_ms), 'per Claude session'],
  ].map(([k, v, s]) => `<div class="card stat"><div class="k">${k}</div><div class="v">${v}</div><div class="s">${esc(s)}</div></div>`).join(''));

  setHTML($('#plan-meters'), planMeters(U.plan, true) || '<div class="empty">Shows up after the first agent run</div>');

  const parts = [['Cache read', T.cache_read, '#4f8cff'], ['Cache write', T.cache_write, '#7c6cf6'], ['Input', T.input, '#f5a524'], ['Output', T.output, '#22c55e']];
  const tot = parts.reduce((s, p) => s + p[1], 0) || 1;
  setHTML($('#token-mix'), `<div class="stack">${parts.map(([, v, c]) => `<i style="width:${v / tot * 100}%;background:${c}"></i>`).join('')}</div>
    <div class="legend">${parts.map(([l, v, c]) => `<span><i style="background:${c}"></i>${l} <b>${fmtN(v)}</b></span>`).join('')}</div>`);

  // 14-day bar chart (SVG)
  const days = [];
  for (let i = 13; i >= 0; i--) {
    const d = new Date(Date.now() - i * 864e5), key = d.toLocaleDateString('en-CA');
    days.push({ key, label: d.toLocaleDateString([], { day: 'numeric', month: 'short' }), ...(U.days.find(x => x.day === key) || { tokens: 0, runs: 0, cost: 0 }) });
  }
  const W = 900, H = 220, pad = 34, max = Math.max(...days.map(d => d.tokens), 1), bw = (W - pad) / days.length;
  const ticks = [0, .5, 1].map(f => `<line class="grid-line" x1="${pad}" x2="${W}" y1="${H - 24 - f * (H - 40)}" y2="${H - 24 - f * (H - 40)}"/>
    <text x="${pad - 6}" y="${H - 20 - f * (H - 40)}" text-anchor="end">${fmtN(max * f)}</text>`).join('');
  const bars = days.map((d, i) => {
    const h = d.tokens / max * (H - 40), x = pad + i * bw + bw * .18;
    return `<rect class="b" x="${x}" y="${H - 24 - h}" width="${bw * .64}" height="${Math.max(h, d.tokens ? 2 : 0)}" rx="4"><title>${d.label}: ${fmtN(d.tokens)} tokens · ${d.runs} runs · ${fmt$(d.cost)}</title></rect>
      ${i % 2 === 0 ? `<text x="${x + bw * .32}" y="${H - 6}" text-anchor="middle">${d.label}</text>` : ''}`;
  }).join('');
  setHTML($('#day-chart'), `<svg class="chart" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">
    <defs><linearGradient id="barGrad" x1="0" y1="0" x2="0" y2="1"><stop offset="0" stop-color="var(--accent-2)"/><stop offset="1" stop-color="var(--accent)"/></linearGradient></defs>
    ${ticks}${bars}</svg>`);

  const tbl = (rows, cols) => rows.length ? `<table class="t"><tr>${cols.map(c => `<th class="${c[2] || ''}">${c[0]}</th>`).join('')}</tr>
    ${rows.map(r => `<tr>${cols.map(c => `<td class="${c[2] || ''}">${c[1](r)}</td>`).join('')}</tr>`).join('')}</table>` : '<div class="empty">No runs yet</div>';
  const maxA = Math.max(...U.by_agent.map(r => r.tokens), 1);
  setHTML($('#by-agent'), tbl(U.by_agent, [
    ['Agent', r => `<div style="display:flex;gap:8px;align-items:center">${avatar(r.name, 'sm')}<div><b>${esc(r.name)}</b> <span class="faint small">${esc(r.floor)}</span>
        <div class="inbar" style="width:160px"><i style="width:${r.tokens / maxA * 100}%"></i></div></div></div>`],
    ['Runs', r => r.runs, 'num'], ['Tokens', r => fmtN(r.tokens), 'num'], ['Cost', r => fmt$(r.cost), 'num'], ['Avg', r => fmtDur(r.avg_ms), 'num']]));
  setHTML($('#by-floor'), tbl(U.by_floor, [['Floor', r => `<b>${esc(r.name)}</b>`], ['Shipped', r => r.shipped, 'num'],
    ['Runs', r => r.runs, 'num'], ['Tokens', r => fmtN(r.tokens), 'num'], ['Cost', r => fmt$(r.cost), 'num']]));
  setHTML($('#by-model'), tbl(U.by_model, [['Model', r => `<span class="mono">${esc(r.model)}</span>`],
    ['Runs', r => r.runs, 'num'], ['Tokens', r => fmtN(r.tokens), 'num'], ['Cost', r => fmt$(r.cost), 'num']]));
}

// ---------- SETTINGS ----------
function renderSettings() {
  const c = S.claude || {}, g = S.github || {};
  setHTML($('#accounts'), `
    <div class="card acct-card"><div class="ico" style="background:#d97757;color:#fff">✳</div>
      <div class="grow"><h3>Claude</h3><div class="muted small">${c.loggedIn
        ? `Signed in${c.email ? ' as <b>' + esc(c.email) + '</b>' : ''}${c.subscriptionType ? ' · ' + esc(c.subscriptionType) : ''}. All agents run as this account.`
        : 'Not signed in. Agents are paused until you sign in.'}</div></div>
      ${c.loggedIn ? '<button class="btn sm" onclick="claudeLogout()">Sign out</button>' : '<button class="btn primary sm" onclick="claudeLogin()">Sign in</button>'}</div>
    <div class="card card-pad">
      <div style="display:flex;gap:14px;align-items:center;margin-bottom:10px">
        <div class="ico" style="width:42px;height:42px;border-radius:11px;display:grid;place-items:center;font-weight:800;font-size:18px;background:var(--text);color:var(--bg)">⎇</div>
        <div style="flex:1"><h3>GitHub accounts</h3><div class="muted small">Each floor can use a different account (e.g. personal vs company).</div></div>
        <button class="btn primary sm" onclick="githubLogin()">+ Add account</button></div>
      ${(g.accounts || []).map(a => `<div class="gh-acct">
          <img src="https://github.com/${esc(a.login)}.png?size=60" alt="">
          <div class="grow"><b>@${esc(a.login)}</b> ${a.active ? '<span class="pill ok">default</span>' : ''} ${a.ok ? '' : '<span class="pill bad">needs sign-in</span>'}
            <div class="faint small">${S.floors.filter(f => f.gh_account === a.login).map(f => esc(f.name)).join(', ') || 'no floors yet'}</div></div>
          ${a.active ? '' : `<button class="btn sm" data-ghswitch="${esc(a.login)}">Make default</button>`}
          <button class="btn sm danger" data-ghout="${esc(a.login)}" title="Sign this account out of this computer">Remove</button>
        </div>`).join('') || '<div class="empty">No GitHub account connected yet</div>'}
    </div>`);
  $$('[data-ghswitch]').forEach(b => b.onclick = () => api('/api/github/switch', { user: b.dataset.ghswitch }).then(() => { toast('Default account changed'); refresh(); }));
  $$('[data-ghout]').forEach(b => b.onclick = () => confirm(`Sign @${b.dataset.ghout} out of GitHub on this computer?`) &&
    api('/api/github/logout', { user: b.dataset.ghout }).then(() => { toast('Account removed'); refresh(); }));

  // account picker for "Add a floor"
  const sel = $('#repo-account');
  const opts = (g.accounts || []).map(a => `<option value="${esc(a.login)}">@${esc(a.login)}</option>`).join('');
  if (sel._opts !== opts) { const keep = sel.value; sel.innerHTML = opts; sel._opts = opts; sel.value = keep || g.user || ''; if (!sel.value) sel.value = g.user || ''; loadRepos(); }
  else if (sel.value && !repoCache[sel.value]) loadRepos();

  setHTML($('#floor-settings'), S.floors.map(f => `
    <div class="floor-row"><div>
      <div style="display:flex;gap:8px;align-items:center"><b>${esc(f.name)}</b>
        ${f.github ? `<span class="pill ok">⎇ ${esc(f.github)}</span>` : '<span class="pill">local only, no PRs</span>'}
        <span class="pill">branch: ${esc(f.main_branch)}</span>
        ${f.github ? `<select class="input" data-flacct="${f.id}" title="GitHub account this floor pushes and opens PRs as" style="width:auto;padding:2px 8px;font-size:12px">
          ${(g.accounts || []).map(a => `<option value="${esc(a.login)}" ${a.login === f.gh_account ? 'selected' : ''}>as @${esc(a.login)}</option>`).join('')}
          ${f.gh_account && !(g.accounts || []).some(a => a.login === f.gh_account) ? `<option selected>as @${esc(f.gh_account)} (signed out)</option>` : ''}
        </select>` : ''}
        ${f.state !== 'ready' ? `<span class="pill ${f.state === 'error' ? 'bad' : 'warn'}">${esc(f.state)}</span>` : ''}</div>
      <div class="mono faint" style="margin-top:4px">${esc(f.path)}</div>
      <div class="deploy"><input class="input" id="dc-${f.id}" placeholder="Optional deploy command after merge, e.g. npm run deploy" value="${esc(f.deploy_cmd || '')}">
        <button class="btn sm" data-savedc="${f.id}">Save</button></div>
    </div>
    <div><button class="btn sm danger" data-rmfloor="${f.id}">Remove</button></div></div>`).join('') || '<div class="empty">No floors</div>');
  $$('[data-flacct]').forEach(s => s.onchange = () => api(`/api/floors/${s.dataset.flacct}/settings`, { gh_account: s.value })
    .then(() => { s.blur(); toast('Floor will now use @' + s.value); refresh(); }));
  $$('[data-savedc]').forEach(b => b.onclick = () => api(`/api/floors/${b.dataset.savedc}/settings`, { deploy_cmd: $('#dc-' + b.dataset.savedc).value }).then(() => toast('Saved')));
  $$('[data-rmfloor]').forEach(b => b.onclick = () => confirm('Remove this floor, its agents and tickets from A Team? (The repo folder on disk is kept.)') && api(`/api/floors/${b.dataset.rmfloor}/remove`, {}).then(refresh));
}

const repoCache = {};          // account -> list of repos
let repoLoading = null;
async function loadRepos() {
  const acct = $('#repo-account').value;
  if (!S || !acct) return renderRepos();
  if (!repoCache[acct] && repoLoading !== acct) {
    repoLoading = acct; renderRepos();
    try { repoCache[acct] = await api('/api/github/repos?account=' + encodeURIComponent(acct)); }
    catch { repoCache[acct] = []; }
    repoLoading = null;
  }
  renderRepos();
}
function renderRepos() {
  const el = $('#repo-list'), acct = $('#repo-account').value;
  if (!S) return;
  if (!S.github?.accounts?.length) return setHTML(el, '<div class="empty">Connect a GitHub account first (Accounts above)</div>');
  const repos = repoCache[acct];
  if (!repos) return setHTML(el, `<div class="empty">Loading repos for @${esc(acct)}…</div>`);
  const q = $('#repo-filter').value.toLowerCase(), have = new Set(S.floors.map(f => f.github));
  const list = repos.filter(r => r.nameWithOwner.toLowerCase().includes(q)).slice(0, 60);
  setHTML(el, list.map(r => `<div class="repo"><div class="grow"><b>${esc(r.nameWithOwner)}</b> ${r.isPrivate ? '<span class="pill">private</span>' : ''}
      <div class="desc">${esc(r.description || '')}</div></div>
      ${have.has(r.nameWithOwner) ? '<span class="pill ok">added</span>' : `<button class="btn sm" data-addrepo="${esc(r.nameWithOwner)}">+ Add floor</button>`}</div>`).join('')
    || '<div class="empty">No matching repos. Type owner/repo and press Add.</div>');
  $$('[data-addrepo]').forEach(b => b.onclick = () => addGithubFloor(b.dataset.addrepo));
}
$('#repo-filter').oninput = renderRepos;
$('#repo-account').onchange = loadRepos;
$('#repo-add-typed').onclick = () => addGithubFloor($('#repo-filter').value);
async function addGithubFloor(name) {
  if (!name.trim()) return;
  const r = await api('/api/floors', { github: name, account: $('#repo-account').value });
  toast('Cloning ' + name + '…'); $('#repo-filter').value = '';
  await refresh(); pickFloor(r.id);
}
$('#local-add').onclick = async () => {
  const r = await api('/api/floors', { path: $('#local-path').value });
  toast('Floor added'); $('#local-path').value = ''; await refresh(); pickFloor(r.id);
};
$$('#add-tabs button').forEach(b => b.onclick = () => {
  $$('#add-tabs button').forEach(x => x.classList.toggle('on', x === b));
  $('#tab-gh').hidden = b.dataset.tab !== 'gh'; $('#tab-local').hidden = b.dataset.tab !== 'local';
});

// ---------- accounts ----------
window.claudeLogin = async () => { await api('/api/claude/login', {}); toast('A login window opened. Finish signing in in your browser.'); };
window.claudeLogout = async () => { if (confirm('Sign the Claude CLI out? Agents pause until you sign in again.')) { await api('/api/claude/logout', {}); refresh(); } };
window.githubLogin = async () => {
  if (S?.github?.accounts?.length && !confirm('Adding another GitHub account:\n\n1. A small window opens with a one-time code.\n2. Your browser opens GitHub. Make sure you are signed in there as the NEW account (use a private/incognito window, or sign out of GitHub in the browser first).\n3. Enter the code and approve.\n\nContinue?')) return;
  await api('/api/github/login', {});
  toast('GitHub login window opened. Follow the steps there.');
};
window.go = go;

// ---------- start ----------
go(view);
refresh();
setInterval(refresh, 1500);
setInterval(loadUsage, 5000);
