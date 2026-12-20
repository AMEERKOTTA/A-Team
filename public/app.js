// ===================================================================
// A Team dashboard - polls the server and renders the views:
//   Overview (default), Board (tickets + live log), Timeline, R&D, Team (agents), Usage (tokens), Settings
// ===================================================================
const $ = s => document.querySelector(s);
const $$ = s => [...document.querySelectorAll(s)];
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

let S = null;                                    // latest /api/state
let view = location.hash.slice(1) || 'overview';
let floorId = +localStorage.getItem('floor') || 0;
let lastLogId = 0, logFloor = null, clockSkew = 0;

// ---------- helpers ----------
const fmtN = n => { n = +n || 0; return n >= 1e6 ? (n / 1e6).toFixed(n >= 1e7 ? 0 : 1) + 'M' : n >= 1e3 ? (n / 1e3).toFixed(n >= 1e4 ? 0 : 1) + 'k' : String(Math.round(n)); };
const fmt$ = n => '$' + (+n || 0).toFixed(+n >= 100 ? 0 : 2);
const fmtDur = ms => { const s = Math.round(ms / 1000); return s < 60 ? s + 's' : Math.floor(s / 60) + 'm ' + String(s % 60).padStart(2, '0') + 's'; };
const fmtAgo = ts => { const s = Math.max(0, Date.now() / 1000 - clockSkew - ts); return s < 60 ? 'just now' : s < 3600 ? Math.floor(s / 60) + 'm ago' : s < 86400 ? Math.floor(s / 3600) + 'h ago' : Math.floor(s / 86400) + 'd ago'; };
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

// ticket text without the attachment paths the agents get, plus "📎 file names"
const ATTACH_MARK = '\n\nATTACHMENTS (read these files with the Read tool):\n';
function escT(s) {
  const [text, files] = String(s || '').split(ATTACH_MARK);
  return esc(text) + (files ? ` <span class="faint">📎 ${esc(files.split('\n').map(l => l.split(/[\\/]/).pop()).join(', '))}</span>` : '');
}
// files picked in an <input type=file> -> [{name, data: base64 data URL}]
const readFiles = input => Promise.all([...input.files].map(f => new Promise((ok, bad) => {
  const r = new FileReader(); r.onload = () => ok({ name: f.name, data: r.result }); r.onerror = bad; r.readAsDataURL(f);
})));
function attachPicker(input, label) {
  // only touch the label's text node: setting label.textContent would delete the <input> inside it
  input.onchange = () => { label.firstChild.nodeValue = input.files.length ? `📎 ${input.files.length}` : '📎'; label.title = [...input.files].map(f => f.name).join('\n') || 'Attach files'; };
}
function clearPicker(input) { input.value = ''; input.onchange(); }
// paste a screenshot (or any copied file) into a text box -> add it to that box's file picker
function pasteFiles(box, input) {
  box.addEventListener('paste', e => {
    const pasted = [...(e.clipboardData?.files || [])];
    if (!pasted.length) return;
    e.preventDefault();
    const dt = new DataTransfer();
    [...input.files, ...pasted].forEach(f => dt.items.add(f));
    input.files = dt.files; input.onchange();
  });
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
  if (v === 'drops') v = 'overview';             // Daily Drop now lives on the Overview
  if (!$('#view-' + v)) v = 'overview';          // e.g. an old #docs bookmark
  view = v; location.hash = v; document.body.dataset.view = v;
  $$('.view').forEach(s => s.classList.toggle('active', s.id === 'view-' + v));
  $$('.nav-item').forEach(b => b.classList.toggle('active', b.dataset.view === v));
  render();
  if (v === 'usage') loadUsage();
  if (v === 'overview') loadDaily();
  if (v === 'settings') loadRepos();
}
$$('.nav-item').forEach(b => b.onclick = () => go(b.dataset.view));
window.addEventListener('hashchange', () => { const v = location.hash.slice(1); if (v && v !== view) go(v); });
$('#add-floor-side').onclick = () => { go('settings'); setTimeout(() => $('#add-floor').scrollIntoView({ behavior: 'smooth' }), 50); };

function pickFloor(id) {
  floorId = id; localStorage.setItem('floor', id);
  lastLogId = 0; logFloor = null;
  if (!['overview', 'board', 'timeline', 'connectors'].includes(view)) go('overview'); else refresh();
}

// ---------- polling ----------
let loadedVersion = null, reloading = false;
$('#self-update').onclick = async e => {
  const b = e.currentTarget; b.disabled = true; b.textContent = 'Checking…';
  try { const r = await api('/api/system/update', {}); toast(r.message); }
  finally { b.disabled = false; b.textContent = '⟳ Update Office'; }
};
async function refresh() {
  try { S = await api('/api/state?floor=' + floorId); }
  catch { return; }
  clockSkew = Date.now() / 1000 - S.now;
  // A Team updated itself (a deploy to its own repo): reload to show the new version
  if (S.app_version && loadedVersion && S.app_version !== loadedVersion && !reloading) {
    reloading = true; toast('✨ Office was updated. Reloading…'); setTimeout(() => location.reload(), 1500);
  }
  loadedVersion = loadedVersion || S.app_version;
  $('#app-version').textContent = (S.app_version || '').slice(0, 7) || 'unknown';
  if (!S.floors.find(f => f.id === floorId) && S.floors.length) { floorId = S.floors[0].id; localStorage.setItem('floor', floorId); }
  render();
}

function render() {
  if (!S) return;
  renderSidebar(); renderTopbar();
  if (view === 'board') renderBoard();
  if (view === 'timeline') { renderTimeline(); renderLater(); }
  if (view === 'team') renderTeam();
  if (view === 'ask') renderAsk();
  if (view === 'settings') renderSettings();
  if (view === 'connectors') renderConnectors();
  if (view === 'overview') renderOverview();
}

// ---------- sidebar + topbar ----------
function renderSidebar() {
  const busyFloors = new Set(S.agents.filter(a => a.busy).map(a => a.floor_id));
  setHTML($('#floor-list'), S.floors.map(f => `
    <button class="floor-item ${f.id === floorId ? 'active' : ''}" data-floor="${f.id}">
      <span class="ws-tile" style="background:${colorFor(f.name)}">${esc(f.name[0].toUpperCase())}
        <span class="floor-dot ${f.state === 'error' ? 'err' : busyFloors.has(f.id) || f.state === 'cloning' ? 'busy' : ''}"></span></span>
      <span class="name">${esc(f.name)}</span>
      ${f.github ? '<span class="badge" title="Connected to GitHub">⎇</span>' : ''}
      ${f.open_tickets ? `<span class="badge">${f.open_tickets}</span>` : ''}
    </button>`).join('') || '<div class="empty">No workspaces yet</div>');
  $$('#floor-list [data-floor]').forEach(b => b.onclick = () => pickFloor(+b.dataset.floor));

  const c = S.claude || {}, g = S.github || {};
  const ca = S.claude_accounts || [], caOn = ca.filter(a => a.loggedIn);
  setHTML($('#acct-claude'), `<span class="status-dot ${caOn.length ? '' : 'off'}"></span><span class="lbl">Claude</span><span class="val">${
    caOn.length ? caOn.map(a => esc(a.plan || a.label)).join(' + ') : 'Sign in'}</span>`);
  setHTML($('#acct-github'), `<span class="status-dot ${g.user ? '' : 'off'}"></span><span class="lbl">GitHub</span><span class="val">${g.user ? '@' + esc(g.user) + ((g.accounts || []).length > 1 ? ` +${g.accounts.length - 1}` : '') : 'Connect'}</span>`);

  const working = S.agents.filter(a => a.busy).length;
  $('#nav-working').hidden = !working; $('#nav-working').textContent = working + ' working';
  const asking = S.tickets.filter(t => t.kind === 'ask' && t.status !== 'answered').length;
  $('#nav-ask').hidden = !asking; $('#nav-ask').textContent = asking + ' thinking';
  const waiting = S.tickets.filter(t => ['awaiting_deploy', 'awaiting_hand_deploy'].includes(t.status)).length;
  $('#nav-deploy').hidden = !waiting; $('#nav-deploy').textContent = waiting + ' to deploy';
}
$('#acct-claude').onclick = $('#acct-github').onclick = () => go('settings');

function planMeters(plan, big, acct) {
  const w = plan?.unifiedWindows; if (!w) return '';
  const who = acct ? esc(acct.label) + (acct.plan ? ' · ' + esc(acct.plan) : '') : '';
  const label = { five_hour: '5-hour', seven_day: '7-day', seven_day_opus: '7-day Opus', seven_day_sonnet: '7-day Sonnet' };
  const seen = plan.seen ? 'updated ' + fmtAgo(plan.seen) : '';
  return Object.entries(w).map(([k, v]) => {
    const stale = v.resetsAt && v.resetsAt * 1000 <= Date.now();
    const pct = stale ? 0 : Math.round((v.utilization || 0) * 100);
    const reset = v.resetsAt ? new Date(v.resetsAt * 1000).toLocaleString([], { weekday: 'short', hour: '2-digit', minute: '2-digit' }) : '';
    const hot = !stale && pct > 80 ? 'hot' : '';
    const when = `${stale ? 'Reset' : 'Resets'} ${reset}${seen ? ' · ' + seen : ''}`;
    return big
      ? `<div class="plan-meter ${stale ? 'stale' : ''}"><div class="row"><b>${label[k] || k} window</b><span>${stale ? 'reset, no new data' : pct + '% used'}</span></div>
           <div class="bar ${hot}"><i style="width:${pct}%"></i></div>
           <div class="faint small" style="margin-top:5px">${when}</div></div>`
      : `<div class="meter ${stale ? 'stale' : ''}" title="${who ? who + ' · ' : ''}${label[k] || k} window · ${when}"><div class="row"><span class="lbl">${label[k] || k} window</span><b class="pct ${hot}">${stale ? '—' : pct + '%'}</b></div>
           <div class="bar ${hot}"><i style="width:${pct}%"></i></div><div class="reset">${stale ? 'Reset, no new data' : 'Resets ' + reset}</div></div>`;
  }).join('');
}

// Topbar plan meters: account header, grid/list toggle, meter tiles
let meterLayout = localStorage.getItem('meterLayout') || 'grid';
function topMeters(plan, acct) {
  const body = planMeters(plan, false, acct); if (!body) return '';
  const who = acct ? `<span class="who" title="${esc(acct.label)}">${esc(acct.label)}</span>${acct.plan ? `<span class="pill">${esc(acct.plan)}</span>` : ''}` : '<span class="who">Plan limits</span>';
  const btn = (k, icon, t) => `<button data-layout="${k}" class="${meterLayout === k ? 'on' : ''}" title="${t}">${icon}</button>`;
  return `<div class="meters-head">${who}<div class="seg mini">${btn('grid', '▦', 'Grid view')}${btn('list', '☰', 'List view')}</div></div>
    <div class="meters-body ${meterLayout}">${body}</div>`;
}
$('#top-meters').onclick = e => {
  const b = e.target.closest('[data-layout]'); if (!b) return;
  meterLayout = b.dataset.layout; localStorage.setItem('meterLayout', meterLayout); renderTopbar();
};

function renderTopbar() {
  const f = S.floors.find(x => x.id === floorId);
  const titles = { board: f ? f.name : 'Board', timeline: f ? `Timeline · ${f.name}` : 'Timeline', ask: f ? `R&D · ${f.name}` : 'R&D', team: 'Team', usage: 'Usage', connectors: f ? `Connectors · ${f.name}` : 'Connectors',overview: f ? `Overview · ${f.name}` : 'Overview', settings: 'Settings' };
  $('#page-title').textContent = titles[view];
  $('#page-eyebrow').textContent = f && ['overview', 'board', 'timeline', 'ask', 'connectors'].includes(view) ? 'Workspace' : 'Office';
  let sub = '';
  if (view === 'overview' && isOwnFloor(f)) sub = `News &amp; tips for improving Office itself. "Try it" asks R&amp;D in ${esc(f.name)}`;
  else if (['overview', 'board'].includes(view) && f) {
    sub = `<span>⎇ ${esc(f.main_branch)}</span>` +
      (f.github ? `<a href="https://github.com/${esc(f.github)}" target="_blank">github.com/${esc(f.github)}</a>` : '<span class="pill">local only</span>') +
      `<span>${S.agents.filter(a => a.floor_id === f.id).length} agents</span>`;
  } else if (view === 'timeline') sub = 'What the team shipped, from the tickets marked done, and ideas parked for later';
  else if (view === 'ask') sub = 'Questions are answered read-only: no branches, no PRs';
  else if (view === 'team') sub = 'Who is in each workspace and what they are doing right now';
  else if (view === 'usage') sub = 'Tokens, cost and plan limits across the whole team';
  else if (view === 'connectors') sub = 'Skills and MCP connectors of this workspace. Test them before agents rely on them';
  else if (view === 'settings') sub ='Accounts, workspaces and appearance';
  setHTML($('#page-sub'), sub);
  setHTML($('#top-meters'), topMeters(S.plan,(S.claude_accounts || []).find(a => a.id === S.floor_claude)));
}

// ---------- BOARD ----------
// Later (parked) shows only when something is parked, so the usual five columns stay as wide as ever.
const COLS = [
  { key: 'later', title: 'Later', color: 'var(--faint)', has: ['backlog'], optional: true },
  { key: 'todo', title: 'Todo', color: 'var(--faint)', has: ['todo'] },
  { key: 'progress', title: 'In progress', color: 'var(--amber)', has: ['in_progress'] },
  { key: 'review', title: 'Review', color: 'var(--accent)', has: ['review', 'reviewing'] },
  { key: 'deploy', title: 'Awaiting deploy', color: 'var(--green)', has: ['batched', 'awaiting_deploy', 'deploying', 'awaiting_hand_deploy'] },
  { key: 'done', title: 'Done', color: 'var(--blue)', has: ['done', 'failed', 'delivered', 'blocked'] },
];

// ---------- progress: where a ticket is, how long it has been there, and when it should reach you ----------
const fmtMins = s => { s = Math.max(0, Math.round(s / 60)); return s < 1 ? '<1 min' : s < 60 ? `${s} min` : `${Math.floor(s / 60)} h ${s % 60 ? (s % 60) + ' min' : ''}`.trim(); };
const ESTIMATE_FALLBACK = { dev: 720, review: 180, limit: 1200 };
const PROGRESS_STATUSES = ['todo', 'in_progress', 'review', 'reviewing'];

// { stage, label, elapsed, usual, pct, eta, slow, nearLimit } for a ticket on its way to you, else null
function ticketProgress(t) {
  if (!PROGRESS_STATUSES.includes(t.status) || ['ask', 'manual'].includes(t.kind)) return null;
  const est = S.estimates || ESTIMATE_FALLBACK, now = Date.now() / 1000;
  const elapsed = Math.max(0, now - (t.stage_since || t.updated || now));
  const review = t.kind === 'report' ? 0 : est.review;   // a report goes straight to you
  const agent = S.agents.find(a => a.busy?.ticket === t.id);
  if (t.status === 'todo') {
    const devs = S.agents.filter(a => a.floor_id === t.floor_id && a.role === 'dev' && a.enabled).length || 1;
    const ahead = S.tickets.filter(x => x.status === 'todo' && x.kind !== 'ask' && x.id < t.id).length;
    const busyDevs = S.agents.filter(a => a.floor_id === t.floor_id && a.role === 'dev' && a.busy).length;
    const wait = (busyDevs >= devs ? est.dev / 2 : 0) + Math.floor(ahead / devs) * est.dev;
    return { stage: 'queue', label: t.attempts ? 'Back to dev with notes' : ahead ? `Waiting · ${ahead} ahead` : 'Waiting for a developer',
             elapsed, usual: null, pct: 0, eta: wait + est.dev + review };
  }
  const dev = t.status === 'in_progress', usual = dev ? est.dev : est.review;
  if (t.status === 'review' && !agent)
    return { stage: 'review', label: 'Waiting for a reviewer', elapsed, usual, pct: 0, eta: est.review };
  const left = Math.max(usual - elapsed, 60);
  return { stage: dev ? 'dev' : 'review', label: dev ? (t.kind === 'report' ? 'Making the report' : 'Dev') : 'Review',
           elapsed, usual, pct: Math.min(elapsed / usual, 1), eta: left + (dev ? review : 0),
           slow: elapsed > usual * 1.25, nearLimit: !!agent && elapsed > est.limit * 0.75, limit: est.limit };
}

function progressBlock(t) {
  const p = ticketProgress(t);
  if (!p) return '';
  const steps = (t.kind === 'report' ? [['dev', 'Make']] : [['dev', 'Dev'], ['review', 'Review']]).concat([['you', 'You']]);
  const at = p.stage === 'queue' ? -1 : steps.findIndex(s => s[0] === p.stage);
  const pills = steps.map(([k, name], i) => `<span class="st ${i < at ? 'done' : i === at ? 'now' : ''}">${name}</span>`).join('<span class="st-sep">›</span>');
  const now = p.usual ? `${p.label} · ${fmtMins(p.elapsed)} so far · usually ~${fmtMins(p.usual)}` : `${p.label} · ${fmtMins(p.elapsed)}`;
  return `<div class="prog ${p.slow ? 'slow' : ''}" title="Estimated from this workspace's latest finished tickets">
    <div class="st-row">${pills}</div>
    ${p.usual ? `<div class="bar"><i style="width:${Math.round(p.pct * 100)}%"></i></div>` : ''}
    <div class="small">${esc(now)}</div>
    <div class="eta">Ready for you in ~${fmtMins(p.eta)}${p.slow ? ' · taking longer than usual' : ''}</div>
    ${p.nearLimit ? `<div class="warn small">Stops at ${fmtMins(p.limit)} for one run. Retry would carry on where it stopped.</div>` : ''}
  </div>`;
}

// a failed or blocked ticket: what went wrong and what to do, in plain words (engine.failure_reason)
function whyBlock(t) {
  const w = t.why;
  if (!w) return t.feedback ? `<div class="fb ${t.status === 'blocked' ? 'blocked' : ''}">${esc(t.feedback)}</div>` : '';
  return `<div class="why"><div class="why-t">${t.status === 'blocked' ? '⛔' : '✗'} ${esc(w.title)}</div>
    <div class="small">${esc(w.detail)}</div><div class="small why-do">→ ${esc(w.action)}</div>
    ${w.raw ? `<details><summary class="small">Details</summary><pre class="mono">${esc(w.raw)}</pre></details>` : ''}</div>`;
}

// the strip above the columns: every ticket on its way, with where it is and when it should reach you
function renderRunning() {
  const host = $('#running-strip');
  const items = S.tickets.map(t => [t, ticketProgress(t)]).filter(([t, p]) => p && p.stage !== 'queue')
    .sort((a, b) => a[1].eta - b[1].eta);
  host.hidden = !items.length;
  if (!items.length) return setHTML(host, '');
  setHTML(host, `<span class="rs-h"><span class="status-dot"></span>Running now</span>` + items.map(([t, p]) =>
    `<button class="rs-item ${p.slow ? 'slow' : ''}" data-goto="${t.id}" title="${esc(t.text.slice(0, 140))}">
      <b>T-${t.id}</b> ${esc(p.label)} ${fmtMins(p.elapsed)}${p.usual ? ` / ~${fmtMins(p.usual)}` : ''}
      <span class="faint">· ready in ~${fmtMins(p.eta)}</span></button>`).join(''));
  $$('#running-strip [data-goto]').forEach(b => b.onclick = () => {
    const card = document.querySelector(`.tcard[data-tid="${b.dataset.goto}"]`);
    card?.scrollIntoView({ behavior: 'smooth', block: 'center' });
    card?.classList.add('flash'); setTimeout(() => card?.classList.remove('flash'), 1200);
  });
}

// files a report task delivered: click to open, or open the folder with the file selected
function deliveredFiles(t) {
  const files = JSON.parse(t.files || '[]');
  return files.length ? `<div class="files">${files.map((p, i) => `<div class="file"><a href="#" class="mono" data-openfile="${t.id}:${i}" title="Open">${esc(p)}</a>
    <button class="btn sm" data-openfolder="${t.id}:${i}">📂 Open folder</button></div>`).join('')}</div>` : '';
}

function ticketCard(t) {
  const agent = S.agents.find(a => a.id === t.agent_id);
  const working = agent?.busy?.ticket === t.id;
  const manual = t.kind === 'manual', report = t.kind === 'report';
  let label = manual ? (t.status === 'done' ? 'Done by you' : 'Manual · for you to do, not an agent') : {
    todo: t.attempts ? '↩ back to dev with notes' : report ? 'Waiting for a free agent' : 'Waiting for a free developer',
    in_progress: report ? 'Making the report' : 'Writing code', review: 'Waiting for a reviewer', reviewing: 'Reviewing',
    awaiting_deploy: 'Approved · waiting for you', deploying: 'Deploying…', done: 'Shipped', failed: 'Failed · see activity log',
    awaiting_hand_deploy: 'Merged · run these', delivered: 'Delivered', blocked: 'Blocked',
    backlog: 'Parked · agents won\'t start it yet',
  }[t.status];
  // a release (📦 R-n): its tickets run one after another on one branch and ship together
  const rel = t.batch_id ? (S.batches || []).find(b => b.id === t.batch_id) : null;
  const relTasks = t.batch_id ? S.tickets.filter(x => x.batch_id === t.batch_id && x.kind === 'task' && x.status !== 'backlog') : [];
  const waitFor = t.status === 'todo' && relTasks.find(x => x.id < t.id && x.status !== 'batched');
  const relLabel = t.status === 'batched' ? (rel?.ready ? `Approved · R-${t.batch_id} is ready to release` : `Approved · waiting for the rest of R-${t.batch_id} (${rel?.approved ?? '?'} of ${rel?.total ?? '?'})`)
    : waitFor ? `Waits for T-${waitFor.id} (same release)` : null;
  if (relLabel) label = relLabel;
  const relLast = rel?.ready && t.status === 'batched' && relTasks.length && relTasks[relTasks.length - 1].id === t.id;
  const link = t.pr_url ? `<a href="${esc(t.pr_url)}" target="_blank">PR #${esc(t.pr_url.split('/').pop())}</a>`
    : t.branch ? `<span class="mono faint">${esc(t.branch)}</span>` : '';
  // tests badge says what the run actually covered: passing tests that reach none of the changed code are amber
  const TB = { passed: ['ok', '✓ tests passed'], uncovered: ['warn', '⚠ tests don\'t cover this'], failed: ['bad', '✗ tests failed'] };
  const tests = ['review', 'reviewing', 'batched', 'awaiting_deploy', 'deploying', 'awaiting_hand_deploy'].includes(t.status) && TB[t.tests]
    ? `<span class="pill tests ${TB[t.tests][0]}" title="${esc(t.tests_note || '')}">${TB[t.tests][1]}</span>` : '';
  const manualFloor = S.floors.find(f => f.id === t.floor_id)?.deploy_mode === 'manual';
  const kindPill = manual ? '<span class="pill">✋ manual</span>' : report ? '<span class="pill">📊 report</span>' : '';
  const statusPill = t.status === 'delivered' ? '<span class="pill tests ok">✓ Delivered</span>' : t.status === 'blocked' ? '<span class="pill tests bad">⛔ Blocked</span>' : '';
  return `<div class="tcard ${['failed', 'blocked'].includes(t.status) ? 'failed' : ''} ${working ? 'working' : ''}" data-tid="${t.id}">
    <div class="tid">T-${t.id} ${t.batch_id ? `<span class="pill rel" title="Release R-${t.batch_id}: ships together with its other tickets, in one merge">📦 R-${t.batch_id}</span>` : ''}${kindPill}${statusPill}${t.attempts > 1 ? `<span class="pill warn">attempt ${t.attempts}</span>` : ''}${tests}
      ${['backlog', 'todo', 'failed', 'done', 'delivered', 'blocked'].includes(t.status) ? `<button class="icon-btn x" title="Remove" data-del="${t.id}">×</button>` : ''}</div>
    <div class="text">${escT(t.text)}</div>
    <div class="meta">
      ${t.agent_name && t.status !== 'todo' && !manual ? `<span class="who">${avatar(t.agent_name, 'sm')}${esc(t.agent_name)}</span>` : `<span>${label}</span>`}
      ${t.tokens ? `<span class="usage" title="${fmt$(t.cost)} API-equivalent">${fmtN(t.tokens)} tok</span>` : ''}
    </div>
    ${t.agent_name && t.status !== 'todo' && !manual ? `<div class="faint small" style="margin-top:4px">${label}</div>` : ''}
    ${progressBlock(t)}
    ${working ? `<div class="doing">● ${esc(agent.busy.activity)}</div>` : ''}
    ${!manual && (t.tokens || working || t.session_id) ? `<button class="btn sm ss-btn" data-sessions="${t.id}" title="The agents' Claude Code sessions for this ticket">💬 ${working ? 'Watch live' : 'Sessions'}</button>` : ''}
    ${['failed', 'blocked'].includes(t.status) ? whyBlock(t) : t.feedback && t.status === 'todo' ? `<div class="fb">${esc(t.feedback)}</div>` : ''}
    ${t.status === 'delivered' ? deliveredFiles(t) + (t.result ? `<div class="result small">${esc(t.result)}</div>` : '') : ''}
    ${link ? `<div style="margin-top:6px;font-size:12px">${link}</div>` : ''}
    ${t.tests_note && tests ? `<div class="faint small" style="margin-top:4px">${esc(t.tests_note)}</div>` : ''}
    ${t.status === 'awaiting_deploy' ? `<div class="act"><button class="btn sm" data-preview="${t.id}">👁 Preview</button><button class="btn green sm" data-deploy="${t.id}"
      title="${manualFloor ? 'Merges into main. You deploy it yourself with the steps shown afterwards.' : ''}">${manualFloor ? '🔀 Merge' : '🚀 Deploy'}</button></div>` : ''}
    ${t.status === 'awaiting_hand_deploy' ? handDeploy(t) : ''}
    ${relLast ? `<div class="act"><button class="btn sm" data-preview="${t.id}" title="The whole release's changes">👁 Preview</button><button class="btn green sm" data-release="${t.batch_id}"
      title="${manualFloor ? 'One PR, one merge into main for all of them. Then ONE list of deploy steps.' : 'One PR, one merge, one deploy for all of them.'}">${manualFloor ? '🔀 Merge' : '🚀 Release'} R-${t.batch_id} (${relTasks.length})</button></div>` : ''}
    ${['failed', 'blocked'].includes(t.status) ? `<div class="act"><button class="btn sm" data-retry="${t.id}">↻ Retry</button></div>` : ''}
    ${t.status === 'backlog' ? `<div class="act"><button class="btn sm" data-promote="${t.id}" title="Move to Todo so a developer picks it up">→ Todo</button></div>` : ''}
    ${manual && t.status === 'todo' ? `<div class="act"><button class="btn green sm" data-markdone="${t.id}">✓ Mark done</button></div>` : ''}  </div>`;
}

// A merged ticket on a hand-deployed workspace: the commands to run, in order, and "Mark shipped".
// A "Merge all" batch shows its one combined list on the first card only.
function handDeploy(t) {
  const p = t.deploy_plan || { steps: [], dirs: [], warnings: [], batch: [t.id] };
  const batch = (p.batch || [t.id]).filter(id => S.tickets.some(x => x.id === id && x.status === 'awaiting_hand_deploy'));
  const lead = Math.min(...(batch.length ? batch : [t.id]));
  if (lead !== t.id) return `<div class="hand small faint">Merged · deploy steps are on T-${lead} (shipped together)</div>`;
  const dirs = (p.dirs || []).map(d => `<span class="pill">${esc(d)}</span>`).join('');
  return `<div class="hand">
    ${batch.length > 1 ? `<div class="small" style="margin-bottom:4px">Run once for ${batch.map(id => 'T-' + id).join(', ')}</div>` : ''}
    ${dirs ? `<div class="dirs">${dirs}<span class="faint small">${p.files || 0} file${p.files === 1 ? '' : 's'}</span></div>` : ''}
    ${(p.warnings || []).map(w => `<div class="hwarn">⚠ ${esc(w)}</div>`).join('')}
    ${p.steps?.length ? `<ol class="steps">${p.steps.map((s, i) => `<li><span class="sname">${esc(s.name)}</span>
        <div class="cmdline"><code>${esc(s.cmd)}</code><button class="icon-btn" title="Copy" data-copy="${t.id}:${i}">⧉</button></div></li>`).join('')}</ol>`
      : '<div class="faint small">No deploy steps set for this workspace (Settings → Deploy).</div>'}
    ${t.feedback && t.feedback.startsWith("Didn't ship") ? `<div class="fb">${esc(t.feedback)}</div>` : ''}
    <div class="act"><button class="btn green sm" data-shipped="${t.id}">✓ Mark shipped</button>
      <button class="btn sm" data-notshipped="${t.id}">✗ Didn't ship</button>
      <button class="btn sm" data-recheck="${t.id}" title="Check your working clone again">↻</button></div>
  </div>`;
}

// ---------- daily drop: news & tips for improving A Team itself ----------
// Only shown on A Team's own workspace; "Try it" always asks R&D there, wherever you click it.
let daily = null, dailyDay = '';
function loadDaily() { return api('/api/daily').then(d => { daily = d; render(); }).catch(() => {}); }
async function tryDrop(tip) {
  const fid = daily?.floor_id; if (!fid) return;
  const r = await api('/api/tickets', { floor_id: fid, text: `[Daily Drop: ${tip.title}] ${tip.try}`, kind: 'ask' });
  toast(`R&D ticket created in ${daily.floor_name}. An agent is looking into it.`);
  if (fid !== floorId) { floorId = fid; localStorage.setItem('floor', fid); lastLogId = 0; logFloor = null; }
  await refresh(); openThread(r.id); loadDaily();
}
function renderDaily(f) {
  const today = new Date().toDateString();
  if (dailyDay !== today) { dailyDay = today; loadDaily(); }
  const el = $('#daily');
  el.hidden = !daily || !f || f.id !== daily.floor_id;
  if (el.hidden) return;
  setHTML(el, `<div class="grow"><div class="eyebrow">Daily Drop · ${esc(daily.date)}</div>
    <b>${esc(daily.title)}</b> <span class="muted small">${esc(daily.summary)}</span></div>
    <button class="btn sm" onclick="go('overview')">All tips</button>
    <button class="btn sm primary" id="daily-try">Try it →</button>`);
  $('#daily-try').onclick = () => tryDrop(daily);
}

// ---------- overview (default page) ----------
// A Team's own workspace: the Daily Drop tips. Any other workspace: a short overview of the project.
const isOwnFloor = f => !!(f && daily && f.id === daily.floor_id);
function renderOverview() {
  const f = S.floors.find(x => x.id === floorId);
  if (!f) { setHTML($('#drops-stats'), ''); setHTML($('#drops'), '<div class="empty">No workspaces yet. Add one in Settings.</div>'); return; }
  if (!daily) { setHTML($('#drops-stats'), ''); setHTML($('#drops'), '<div class="empty">Loading…</div>'); return; }
  if (isOwnFloor(f)) renderDrops(); else renderProject(f);
}

// Project overview: where the work stands, who is on it and what shipped lately
function renderProject(f) {
  const tasks = S.tickets.filter(t => t.kind !== 'ask');
  const count = (...st) => tasks.filter(t => st.includes(t.status)).length;
  const done = tasks.filter(t => t.status === 'done').sort((a, b) => (b.shipped_at || b.updated) - (a.shipped_at || a.updated));
  const agents = S.agents.filter(a => a.floor_id === f.id);
  setHTML($('#drops-stats'), [
    ['Shipped', done.length, `${count('failed')} failed`],
    ['In flight', count('todo', 'in_progress', 'review', 'reviewing'), `${count('awaiting_deploy', 'deploying', 'awaiting_hand_deploy')} awaiting deploy`],
    ['Agents', agents.length, `${agents.filter(a => a.busy).length} working now`],
    ['Later', count('backlog'), 'ideas parked'],
  ].map(([k, v, s]) => `<div class="card stat"><div class="k">${k}</div><div class="v">${v}</div><div class="s">${s}</div></div>`).join(''));
  setHTML($('#drops'), `<div class="two">
    <div class="card card-pad"><h3>Project</h3>
      <div class="muted small" style="line-height:1.9">
        <div>${f.github ? `⎇ <a href="https://github.com/${esc(f.github)}" target="_blank">github.com/${esc(f.github)}</a>` : '<span class="pill">local only, no PRs</span>'}</div>
        <div>Main branch: <span class="mono">${esc(f.main_branch)}</span></div>
        <div class="mono faint">${esc(f.path)}</div>
        <div>Team: ${agents.map(a => esc(a.name)).join(', ') || 'no agents yet'}</div>
      </div>
      <div style="display:flex;gap:8px;margin-top:12px"><button class="btn sm primary" onclick="go('board')">Open Board</button>
        <button class="btn sm" onclick="go('timeline')">Timeline</button></div></div>
    <div class="card card-pad"><h3>Recently shipped</h3>
      ${done.slice(0, 5).map(t => `<div class="tl-item"><span class="tl-dot"></span><div class="grow"><span class="faint">T-${t.id}</span> ${escT(t.text)}
        <div class="faint small">${fmtAgo(t.shipped_at || t.updated)}</div></div></div>`).join('') || '<div class="empty">Nothing shipped yet</div>'}</div>
  </div>`);
}

// Daily Drop tips: today's drop and every tip, with what has already been asked about
function renderDrops() {
  const own = daily.floor_id;
  const asked = daily.tips.filter(t => t.asked.length).length;
  setHTML($('#drops-stats'), [
    ['Tips', daily.tips.length, 'news & tips for Office'],
    ['Tried', asked, `${daily.tips.length - asked} still to try`],
    ['Today', esc(daily.title), esc(daily.date)],
  ].map(([k, v, s]) => `<div class="card stat"><div class="k">${k}</div><div class="v">${v}</div><div class="s">${s}</div></div>`).join(''));
  setHTML($('#drops'), (own ? '' : `<div class="banner warn">Add Office's own repo as a workspace to try these tips.<button class="btn sm" onclick="go('settings')">Open Settings</button></div>`) +
    daily.tips.map((t, i) => `<div class="card daily ${t.today ? '' : 'tip'}">
      <div class="grow"><div class="eyebrow">${t.today ? 'Today · ' + esc(daily.date) : 'Tip'}</div>
        <b>${esc(t.title)}</b> <span class="muted small">${esc(t.summary)}</span>
        <div class="faint small" style="margin-top:4px">${esc(t.try)}</div></div>
      ${t.asked.length ? `<button class="btn sm" data-drop-open="${t.asked[0].id}">✓ Asked · T-${t.asked[0].id}</button>` : ''}
      <button class="btn sm ${t.asked.length ? '' : 'primary'}" data-drop-try="${i}" ${own ? '' : 'disabled'}>${t.asked.length ? 'Ask again' : 'Try it →'}</button>
    </div>`).join(''));
  $$('[data-drop-try]').forEach(b => b.onclick = () => tryDrop(daily.tips[+b.dataset.dropTry]));
  $$('[data-drop-open]').forEach(b => b.onclick = async () => {
    if (floorId !== own) { floorId = own; localStorage.setItem('floor', own); lastLogId = 0; logFloor = null; await refresh(); }
    openThread(+b.dataset.dropOpen);
  });
}

// live activity floating window; counts unseen lines while closed
let logUnread = 0, logSeeded = false;
function toggleLog(open = $('#logcard').hidden) {
  $('#logcard').hidden = !open; $('#log-btn').classList.toggle('on', open);
  localStorage.setItem('logOpen', open ? '1' : '');
  if (open) { logUnread = 0; $('#log-unread').textContent = ''; $('#log').scrollTop = $('#log').scrollHeight; }
}
$('#log-btn').onclick = () => toggleLog();
$('#log-close').onclick = () => toggleLog(false);
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && !$('#logcard').hidden) toggleLog(false);
  if (e.key === 'l' && !/INPUT|SELECT|TEXTAREA/.test(document.activeElement?.tagName) && !e.ctrlKey && !e.metaKey && !e.altKey) toggleLog();
});
toggleLog(!!localStorage.getItem('logOpen'));

let boardLayout = localStorage.getItem('boardLayout') || 'grid';
$('#board-layout').onclick = e => {
  const b = e.target.closest('[data-board]'); if (!b) return;
  boardLayout = b.dataset.board; localStorage.setItem('boardLayout', boardLayout); renderBoard();
};

function renderBoard() {
  const f = S.floors.find(x => x.id === floorId);
  let banners = '';
  const fc = (S.claude_accounts || []).find(a => a.id === S.floor_claude);
  if (fc && !fc.loggedIn) banners += `<div class="banner bad">⏸ Agents in this workspace are paused: Claude account "${esc(fc.label)}" is not signed in.<button class="btn sm" onclick="go('settings')">Open Settings</button></div>`;
  if (f?.state === 'cloning') banners += `<div class="banner warn">⏳ ${esc(f.state_msg || 'Cloning…')}</div>`;
  if (f?.state === 'error') banners += `<div class="banner bad">⚠ ${esc(f.state_msg)}</div>`;
  if (f && !S.agents.some(a => a.floor_id === f.id && a.enabled && a.role === 'dev'))
    banners += `<div class="banner warn">No active developer in this workspace. Tickets will wait.<button class="btn sm" onclick="go('team')">Hire one</button></div>`;
  setHTML($('#board-banners'), banners);
  renderDaily(f);
  $('#composer').placeholder = !f ? 'Add a workspace first'
    : mode === 'ask' ? `Ask a question about ${f.name}. An agent answers, nothing gets changed`
    : mode === 'later' ? `An idea for ${f.name} to consider later. Agents won't start it yet`
    : mode === 'plan' ? `A big request for ${f.name}. A dev splits it into 3-7 tickets`
    : mode === 'report' ? (f.report_cfg ? `A report from ${f.name}'s data, e.g. November GMV by channel. Saved to ${JSON.parse(f.report_cfg).output_dir}`
      : `${f.name} has no report settings yet. Add them in Settings`)
    : `What should the team build on ${f.name}?`;
  $('#pop-floor').textContent = f?.name || '';

  // finished tickets only stay on the board for the day they finished (history lives in Timeline)
  const today = dayStart();
  const groups = COLS.map(c => ({ ...c, ts: S.tickets.filter(t => t.kind !== 'ask' && c.has.includes(t.status)
    && !(['done', 'failed', 'delivered'].includes(t.status) && t.updated < today)) }))
    .filter(g => !g.optional || g.ts.length);
  const total = groups.reduce((n, g) => n + g.ts.length, 0);
  // several approved tickets: ship them all with one click (deployed one after another)
  const ready = S.tickets.filter(t => t.kind !== 'ask' && t.status === 'awaiting_deploy').map(t => t.id);
  const handFloor = S.floors.find(f => f.id === floorId)?.deploy_mode === 'manual';   // Office merges, you deploy
  const deployAll = g => g.key === 'deploy' && ready.length > 1
    ? `<button class="btn green sm" id="deploy-all" style="margin-left:8px">${handFloor ? '🔀 Merge all' : '🚀 Deploy all'} (${ready.length})</button>` : '';
  $('#board-total').textContent = `${total} ticket${total === 1 ? '' : 's'} on the board today`;
  $$('#board-layout [data-board]').forEach(b => b.classList.toggle('on', b.dataset.board === boardLayout));
  $('#board').className = 'board ' + boardLayout;
  $('#board').style.setProperty('--cols', groups.length);
  renderRunning();
  // grid: kanban columns; list: one stacked list grouped by status
  setHTML($('#board'), boardLayout === 'list'
    ? (groups.filter(g => g.ts.length).map(g => `<div class="lgroup" style="--c:${g.color}"><div class="col-head"><span class="dot" style="background:${g.color}"></span>${g.title}<span class="n">${g.ts.length}</span>${deployAll(g)}</div>
        <div class="lbody">${g.ts.map(ticketCard).join('')}</div></div>`).join('') || '<div class="empty">Nothing on the board yet. Add a ticket with the button below.</div>')
    : groups.map(g => `<div class="col" style="--c:${g.color}"><div class="col-head"><span class="dot" style="background:${g.color}"></span>${g.title}<span class="n">${g.ts.length}</span>${deployAll(g)}</div>
        <div class="col-body">${g.ts.map(ticketCard).join('') || '<div class="empty">Nothing here</div>'}</div></div>`).join(''));
  $$('[data-deploy]').forEach(b => b.onclick = async () => { b.disabled = true; b.textContent = handFloor ? 'Merging…' : 'Deploying…'; await api(`/api/tickets/${b.dataset.deploy}/deploy`, {}); });
  $$('[data-release]').forEach(b => b.onclick = async () => {
    const n = S.tickets.filter(x => x.batch_id === +b.dataset.release && x.status === 'batched').length;
    if (!confirm(handFloor ? `Merge release R-${b.dataset.release} (${n} tickets) into main as ONE PR? You then get one list of deploy steps.`
      : `Release R-${b.dataset.release}: ${n} tickets in one PR, one merge, one deploy?`)) return;
    b.disabled = true; b.textContent = handFloor ? 'Merging…' : 'Releasing…';
    try { await api(`/api/batches/${b.dataset.release}/release`, {}); } catch (e) { b.disabled = false; }
  });
  const da = $('#deploy-all');
  if (da) da.onclick = async () => {
    if (!confirm(handFloor
      ? `Merge all ${ready.length} approved tickets into main? You then get ONE list of deploy steps for all of them.`
      : `Deploy all ${ready.length} approved tickets? They ship one after another.`)) return;
    da.disabled = true; da.textContent = handFloor ? 'Merging…' : 'Deploying…';
    await api('/api/tickets/deploy_all', { ids: ready }); toast(`${handFloor ? 'Merging' : 'Deploying'} ${ready.length} tickets`);
  };
  // hand deploy
  $$('[data-copy]').forEach(b => b.onclick = () => {
    const [id, i] = b.dataset.copy.split(':').map(Number);
    const cmd = S.tickets.find(t => t.id === id)?.deploy_plan?.steps?.[i]?.cmd || '';
    navigator.clipboard.writeText(cmd).then(() => toast('Copied'), () => toast('Copy failed'));
  });
  $$('[data-shipped]').forEach(b => b.onclick = () => confirm('Did you run the steps and is it live? This marks it shipped.')
    && api(`/api/tickets/${b.dataset.shipped}/shipped`, {}).then(r => { toast(`Shipped ${(r.ids || []).map(i => 'T-' + i).join(', ')}`); refresh(); }));
  $$('[data-notshipped]').forEach(b => b.onclick = () => {
    const note = prompt("What happened? (e.g. deploy.sh rolled back)");
    if (note !== null) api(`/api/tickets/${b.dataset.notshipped}/not_shipped`, { note }).then(refresh);
  });
  $$('[data-recheck]').forEach(b => b.onclick = () => { b.disabled = true; api(`/api/tickets/${b.dataset.recheck}/recheck`, {}).then(() => { toast('Checked your clone'); refresh(); }); });
  $$('[data-preview]').forEach(b => b.onclick = () => openPreview(+b.dataset.preview));
  $$('[data-sessions]').forEach(b => b.onclick = () => openSessions(+b.dataset.sessions));
  $$('#board [data-promote]').forEach(b => b.onclick = () => api(`/api/tickets/${b.dataset.promote}/promote`, {}).then(() => { toast('Moved to Todo'); refresh(); }));
  $$('[data-retry]').forEach(b => b.onclick = () => api(`/api/tickets/${b.dataset.retry}/retry`, {}).then(refresh));
  $$('[data-markdone]').forEach(b => b.onclick = () => api(`/api/tickets/${b.dataset.markdone}/mark_done`, {}).then(refresh));
  const openFile = (ref, folder) => { const [id, index] = ref.split(':').map(Number); api(`/api/tickets/${id}/open`, { index, folder }); };
  $$('[data-openfile]').forEach(a => a.onclick = e => { e.preventDefault(); openFile(a.dataset.openfile, false); });
  $$('[data-openfolder]').forEach(b => b.onclick = () => openFile(b.dataset.openfolder, true));
  $$('[data-del]').forEach(b => b.onclick = () => confirm('Remove this ticket from the board?') && api(`/api/tickets/${b.dataset.del}/delete`, {}).then(refresh));

  // live log (append only new lines)
  const log = $('#log');
  if (logFloor !== floorId) { log.innerHTML = ''; lastLogId = 0; logFloor = floorId; logSeeded = false; }
  const fresh = S.logs.filter(l => l.id > lastLogId);
  if (fresh.length) {
    const stick = log.scrollTop + log.clientHeight >= log.scrollHeight - 30;
    log.insertAdjacentHTML('beforeend', fresh.map(l =>
      `<div class="l-${l.kind}"><span class="ts">${fmtTime(l.ts)}</span> ${l.ticket_id ? 'T-' + l.ticket_id + ' ' : ''}${esc(l.text)}</div>`).join(''));
    lastLogId = fresh.at(-1).id;
    if (stick) log.scrollTop = log.scrollHeight;
    if ($('#logcard').hidden && logSeeded) { logUnread += fresh.length; $('#log-unread').textContent = logUnread > 99 ? '99+' : logUnread; }
  }
  logSeeded = true;
  if (!log.children.length) log.innerHTML = '<div class="faint">No activity yet. Send the team a task.</div>';
  $('#log-floor').textContent = f?.name || '';
}

// ---------- preview: check what a ticket would ship before pressing Deploy ----------
async function openPreview(id) {
  const t = S.tickets.find(x => x.id === id);
  const p = $('#preview');
  p.hidden = false;
  setHTML($('#pv-title'), `T-${id} · ${esc(t?.text.slice(0, 80) || '')}`);
  setHTML($('#pv-body'), '<div class="faint">Loading changes…</div>');
  $('#pv-deploy').disabled = false; $('#pv-deploy').textContent = '🚀 Deploy';
  $('#pv-deploy').onclick = async () => {
    $('#pv-deploy').disabled = true; $('#pv-deploy').textContent = 'Deploying…';
    await api(`/api/tickets/${id}/deploy`, {}); p.hidden = true; refresh();
  };
  const c = await api(`/api/tickets/${id}/changes`).catch(() => null);
  if (!c || p.hidden) return;
  const diff = c.diff.split('\n').map(l => {
    const k = l.startsWith('+++') || l.startsWith('---') || l.startsWith('diff ') ? 'f'
      : l[0] === '+' ? 'a' : l[0] === '-' ? 'd' : l.startsWith('@@') ? 'h' : '';
    return `<div class="${k}">${esc(l) || ' '}</div>`;
  }).join('');
  setHTML($('#pv-body'), `
    ${c.notes.map(n => `<div class="pv-note">${esc(n.text)}</div>`).join('')}
    <div class="tl-date" style="margin-top:12px">${c.files.length} file${c.files.length === 1 ? '' : 's'} changed</div>
    ${c.files.map(f => `<div class="pv-file"><span class="mono">${esc(f.path)}</span><span class="pv-a">+${esc(f.add)}</span><span class="pv-d">−${esc(f.del)}</span></div>`).join('')}
    ${shotsHTML(id, c)}
    <pre class="pv-diff mono">${diff || '<div class="faint">No differences from the main branch.</div>'}</pre>
    ${t?.pr_url ? `<a href="${esc(t.pr_url)}" target="_blank">Open the PR on GitHub ↗</a>` : ''}`);
}
// before / after pictures: pages are screenshotted by the server, images are shown as they are
function shotsHTML(id, c) {
  if (!c.visuals?.length) return '';
  const side = (v, s) => {
    if (!v[s]) return `<div class="pv-none">${s === 'before' ? 'New in this change' : 'Removed by this change'}</div>`;
    if (v.kind === 'page' && !c.can_shoot) return '<div class="pv-none">Install Edge or Chrome to see screenshots</div>';
    const src = `/api/tickets/${id}/${v.kind === 'page' ? 'shot' : 'file'}/${s}/${v.path.split('/').map(encodeURIComponent).join('/')}`;
    return `<a href="${src}" target="_blank"><img src="${src}" alt="${s}" loading="lazy"
      onerror="this.parentNode.outerHTML='<div class=pv-none>Couldn\\'t render this</div>'"></a>`;
  };
  return `<div class="tl-date" style="margin-top:12px">Before → After</div>
    ${c.visuals.map(v => `<div class="pv-shot"><div class="mono small faint">${esc(v.path)}</div>
      <div class="pv-pair"><figure>${side(v, 'before')}<figcaption>Before</figcaption></figure>
      <figure>${side(v, 'after')}<figcaption>After</figcaption></figure></div></div>`).join('')}`;
}
$('#pv-close').onclick =() => $('#preview').hidden = true;
$('#preview').onclick = e => { if (e.target.id === 'preview') e.target.hidden = true; };
document.addEventListener('keydown', e => { if (e.key === 'Escape') $('#preview').hidden = true; });

// ---------- phone notifications (ntfy) ----------
// Anyone who knows a topic's name can read it, so the suggested one is long and random.
function ntfySuggestion() {
  let s = localStorage.getItem('ntfySuggest');
  if (!s) {
    const a = new Uint8Array(8); crypto.getRandomValues(a);
    s = 'ateam-' + [...a].map(b => 'abcdefghijkmnpqrstuvwxyz23456789'[b % 32]).join('');
    localStorage.setItem('ntfySuggest', s);
  }
  return s;
}
function renderNtfy() {
  const n = S.ntfy || { topic: '', server: 'https://ntfy.sh', events: [], all_events: {} };
  const topic = n.topic || ntfySuggestion();
  setHTML($('#ntfy-card'), `
    <div style="display:flex;gap:14px;align-items:flex-start">
      <div class="ico" style="width:42px;height:42px;border-radius:11px;display:grid;place-items:center;font-size:20px;background:#317f6f;color:#fff">📱</div>
      <div style="flex:1;min-width:0">
        <h3>ntfy ${n.topic ? '<span class="pill ok">on</span>' : '<span class="pill">off</span>'}</h3>
        <ol class="muted small" style="margin:6px 0 10px;padding-left:18px;line-height:1.7">
          <li>Install <b>ntfy</b> on your phone (App Store / Play Store).</li>
          <li>Tap <b>+</b> and subscribe to the topic <b class="mono">${esc(topic)}</b>${n.server !== 'https://ntfy.sh' ? ` on <span class="mono">${esc(n.server)}</span>` : ''}.</li>
          <li>Press <b>Save</b>, then <b>Send test</b>.</li></ol>
        <div class="faint small" style="margin-bottom:8px">Anyone who knows the topic name can read these messages, so keep it long and random. The ticket text is sent through ${esc(n.server.replace(/^https?:\/\//, ''))}.</div>
        <div style="display:flex;gap:8px;flex-wrap:wrap;align-items:center">
          <input class="input mono" id="ntfy-topic" value="${esc(topic)}" style="flex:1;min-width:220px" placeholder="topic name">
          <input class="input mono" id="ntfy-server" value="${esc(n.server)}" style="width:200px" title="Leave as https://ntfy.sh unless you run your own ntfy server">
        </div>
        <div style="display:flex;gap:6px 14px;flex-wrap:wrap;margin:10px 0" id="ntfy-events">
          ${Object.entries(n.all_events || {}).map(([k, label]) => `<label class="small"><input type="checkbox" value="${k}" ${n.events.includes(k) || !n.topic ? 'checked' : ''}> ${esc(label)}</label>`).join('')}
        </div>
        <div style="display:flex;gap:8px">
          <button class="btn primary sm" id="ntfy-save">Save</button>
          <button class="btn sm" id="ntfy-test" ${n.topic ? '' : 'disabled title="Save a topic first"'}>Send test</button>
          ${n.topic ? '<button class="btn sm danger" id="ntfy-off">Turn off</button>' : ''}
        </div>
      </div>
    </div>`);
  const save = topic => api('/api/ntfy', { topic, server: $('#ntfy-server').value,
    events: [...$$('#ntfy-events input:checked')].map(i => i.value) });
  $('#ntfy-save').onclick = () => save($('#ntfy-topic').value.trim()).then(() => { toast('Saved. Press Send test.'); refresh(); });
  $('#ntfy-test').onclick = () => api('/api/ntfy/test', {}).then(() => toast('Sent. Check your phone.'));
  if ($('#ntfy-off')) $('#ntfy-off').onclick = () => save('').then(() => { toast('Phone notifications are off'); refresh(); });
}

// ---------- sessions: the agents' Claude Code conversations behind a ticket ----------
// Agents run Claude Code headless (claude -p), so there's no window. This reads each session's saved
// transcript: the prompt, what Claude said, every tool it used and what came back. Live ones refresh.
const SS = { tid: null, sid: null, timer: null, list: [] };
async function openSessions(tid) {
  Object.assign(SS, { tid, sid: null, list: [] });
  const t = S.tickets.find(x => x.id === tid);
  $('#sess').hidden = false;
  setHTML($('#ss-title'), `💬 T-${tid} · ${esc((t?.text || '').slice(0, 70))}`);
  setHTML($('#ss-tabs'), ''); setHTML($('#ss-body'), '<div class="faint">Loading sessions…</div>');
  await loadSessionList();
  clearInterval(SS.timer);
  SS.timer = setInterval(() => { if (!$('#sess').hidden) loadSessionList(); }, 3000);
}
async function loadSessionList() {
  const r = await api(`/api/tickets/${SS.tid}/sessions`).catch(() => null);
  if (!r) return;
  SS.list = r.sessions;
  if (!SS.list.length) {
    setHTML($('#ss-tabs'), '');
    setHTML($('#ss-body'), '<div class="faint">No session yet. It appears here a few seconds after an agent starts.</div>');
    $('#ss-open').hidden = true; $('#ss-foot').textContent = ''; return;
  }
  if (!SS.sid || !SS.list.some(s => s.session_id === SS.sid)) SS.sid = SS.list.at(-1).session_id;   // newest
  const ROLE = { dev: '🛠 Dev', reviewer: '🔍 Review', ask: '💬 R&D' };
  setHTML($('#ss-tabs'), SS.list.map(s => `<button class="ss-tab ${s.session_id === SS.sid ? 'on' : ''}" data-sid="${s.session_id}">
    ${ROLE[s.role] || esc(s.role || 'Agent')}${s.agent ? ' · ' + esc(s.agent) : ''} <span class="faint">${s.started ? fmtTime(s.started) : ''}</span>
    ${s.live ? '<span class="pill ok">● live</span>' : s.ok === 0 ? '<span class="pill bad">stopped</span>' : ''}</button>`).join(''));
  $$('#ss-tabs [data-sid]').forEach(b => b.onclick = () => { SS.sid = b.dataset.sid; loadSessionList(); });
  await loadSession();
}
async function loadSession() {
  const sid = SS.sid, r = await api(`/api/tickets/${SS.tid}/sessions/${sid}`).catch(() => null);
  if (!r || sid !== SS.sid || $('#sess').hidden) return;
  const acct = (S.claude_accounts || []).find(a => a.id === (r.account || 'main'));
  $('#ss-foot').textContent = `Claude account: ${acct?.label || r.account || 'Main'}${acct?.email ? ' (' + acct.email + ')' : ''} · session ${sid.slice(0, 8)}`;
  $('#ss-open').hidden = false;
  $('#ss-open').disabled = r.live;
  $('#ss-open').title = r.live ? 'An agent is still working in it. Open it once the agent is done.' : 'Opens a terminal running claude --resume, as the account the agent used';
  $('#ss-open').onclick = () => api(`/api/tickets/${SS.tid}/sessions/${sid}/open`, {}).then(() => toast('Opened in a terminal'));
  if (!r.found) return setHTML($('#ss-body'), `<div class="faint">This session's transcript isn't on this computer any more.</div>`);
  const body = $('#ss-body'), stick = body.scrollTop + body.clientHeight >= body.scrollHeight - 40;
  const opened = new Set([...body.querySelectorAll('details')].map((d, i) => d.open ? i : -1));   // survive the refresh
  setHTML(body, r.items.map(i => {
    if (i.kind === 'prompt') return `<details class="ss-prompt"><summary>📋 Task given to the agent</summary><pre>${esc(i.text)}</pre></details>`;
    if (i.kind === 'text') return `<div class="ss-text">${esc(i.text)}</div>`;
    if (i.kind === 'tool') return `<details class="ss-tool"><summary><span class="mono">${esc(i.name)}</span> ${esc(i.text)}</summary><pre>${esc(i.input)}</pre></details>`;
    return `<details class="ss-result ${i.error ? 'err' : ''}"><summary>${i.error ? '✗ error' : '↳ result'}</summary><pre>${esc(i.text)}</pre></details>`;
  }).join('') + (r.live ? '<div class="doing">● working…</div>' : ''));
  body.querySelectorAll('details').forEach((d, i) => { if (opened.has(i)) d.open = true; });
  if (stick) body.scrollTop = body.scrollHeight;
}
$('#ss-close').onclick = () => { $('#sess').hidden = true; clearInterval(SS.timer); };
$('#sess').onclick = e => { if (e.target.id === 'sess') { e.target.hidden = true; clearInterval(SS.timer); } };
document.addEventListener('keydown', e => { if (e.key === 'Escape') { $('#sess').hidden = true; clearInterval(SS.timer); } });

// ---------- timeline + later (below the board) ----------
const dayStart = (d = new Date()) => new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime() / 1000;
function renderTimeline() {
  const tasks = S.tickets.filter(t => t.kind !== 'ask');
  const shippedAt = t => t.shipped_at || t.updated;
  const done = tasks.filter(t => t.status === 'done').sort((a, b) => shippedAt(b) - shippedAt(a));
  const now = new Date(), today = dayStart(now);
  const periods = [
    ['Today', today],
    ['This week', today - ((now.getDay() + 6) % 7) * 86400],          // since Monday
    ['This month', new Date(now.getFullYear(), now.getMonth(), 1).getTime() / 1000],
  ];
  setHTML($('#snapshot'), periods.map(([k, since]) => {
    const shipped = done.filter(t => shippedAt(t) >= since).length, added = tasks.filter(t => t.created >= since).length;
    return `<div class="card stat"><div class="k">${k}</div><div class="v">${shipped}</div><div class="s">shipped · ${added} task${added === 1 ? '' : 's'} added</div></div>`;
  }).join('') + `<div class="card stat"><div class="k">In flight</div><div class="v">${tasks.filter(t => !['done', 'failed', 'backlog'].includes(t.status)).length}</div>
    <div class="s">${tasks.filter(t => t.status === 'backlog').length} parked for later</div></div>`);

  const groups = {};
  for (const t of done.filter(t => shippedAt(t) >= today - 30 * 86400)) {
    const d = dayStart(new Date(shippedAt(t) * 1000));
    const label = d === today ? 'Today' : d === today - 86400 ? 'Yesterday'
      : new Date(d * 1000).toLocaleDateString([], { weekday: 'short', day: 'numeric', month: 'short' });
    (groups[label] = groups[label] || []).push(t);
  }
  setHTML($('#timeline'), Object.entries(groups).map(([label, ts]) => `<div class="tl-day"><div class="tl-date">${esc(label)}</div>
    ${ts.map(t => `<div class="tl-item"><span class="tl-dot"></span><div class="grow"><span class="faint">T-${t.id}</span> ${escT(t.text)}
      <div class="faint small">${new Date(shippedAt(t) * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}${t.agent_name ? ' · ' + esc(t.agent_name) : ''}
        ${t.pr_url ? ` · <a href="${esc(t.pr_url)}" target="_blank">PR #${esc(t.pr_url.split('/').pop())}</a>` : ''}</div></div></div>`).join('')}</div>`).join('')
    || '<div class="empty">Nothing shipped in the last 30 days yet</div>');
}

function renderLater() {
  const later = S.tickets.filter(t => t.status === 'backlog');
  setHTML($('#later-list'), later.map(t => `<div class="later-item"><div class="grow"><span class="faint">T-${t.id}</span> ${escT(t.text)}</div>
    <button class="btn sm" data-promote="${t.id}" title="Move to Todo so a developer picks it up">→ Todo</button>
    <button class="icon-btn x" title="Remove" data-del="${t.id}">×</button></div>`).join('') || '<div class="empty">No ideas parked yet</div>');
  $$('#later-list [data-promote]').forEach(b => b.onclick = () => api(`/api/tickets/${b.dataset.promote}/promote`, {}).then(() => { toast('Moved to Todo'); refresh(); }));
  $$('#later-list [data-del]').forEach(b => b.onclick = () => confirm('Remove this idea?') && api(`/api/tickets/${b.dataset.del}/delete`, {}).then(refresh));
}

async function addLater() {
  const box = $('#later-box'), text = box.value.trim();
  if (!text || !floorId) return;
  await api('/api/tickets', { floor_id: floorId, text, kind: 'task', later: true });
  box.value = ''; toast('Saved for later'); refresh();
}
$('#later-add').onclick = addLater;
$('#later-box').addEventListener('keydown', e => { if (e.key === 'Enter') addLater(); });

// ---------- floating composer ----------
function togglePop(open = $('#composer-pop').hidden) {
  $('#composer-pop').hidden = !open; $('#fab').classList.toggle('on', open);
  if (open) $('#composer').focus();
}
$('#fab').onclick = () => togglePop();
$('#pop-close').onclick = () => togglePop(false);
document.addEventListener('keydown', e => {
  if (e.key === 'Escape' && !$('#composer-pop').hidden) togglePop(false);
  if (e.key === 'n' && !/INPUT|SELECT|TEXTAREA/.test(document.activeElement?.tagName) && !e.ctrlKey && !e.metaKey && !e.altKey) { e.preventDefault(); togglePop(true); }
});

async function send() {
  const box = $('#composer'), text = box.value.trim();
  if ((!text && !$('#composer-files').files.length) || !floorId) return;
  const attachments = await readFiles($('#composer-files'));
  const together = ['task', 'plan'].includes(mode) && $('#rel-together').checked;
  const r = await api('/api/tickets', { floor_id: floorId, text, attachments, kind: ['ask', 'plan', 'report'].includes(mode) ? mode : 'task', later: mode === 'later', batch: together });
  box.value = ''; clearPicker($('#composer-files'));
  togglePop(false);
  if (mode === 'ask') { toast('Question sent. An agent is reading the workspace.'); openThread(r.id); return; }
  toast(mode === 'later' ? 'Saved for later' : mode === 'plan' ? 'Plan requested. A dev will split it into tickets.'
    : mode === 'report' ? 'Report requested. The file will be saved to the report folder.' : together ? 'Added to the release. It ships with the others in one merge.' : 'Ticket created. The team is on it.');
  const target = mode === 'later' ? 'timeline' : 'board';
  if (view !== target) go(target); else refresh();
}
$('#send').onclick = send;
attachPicker($('#composer-files'), $('#composer-attach'));
attachPicker($('#ask-files'), $('#ask-attach'));
pasteFiles($('#composer'), $('#composer-files'));
pasteFiles($('#ask-box'), $('#ask-files'));
$('#composer').addEventListener('keydown', e => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) send(); });

// ---------- Markdown (small, safe: everything is escaped first) ----------
function inlineMd(s) {
  return esc(s)
    .replace(/`([^`]+)`/g, '<code>$1</code>')
    .replace(/\*\*(.+?)\*\*/g, '<b>$1</b>')
    .replace(/(^|[^*])\*(?!\s)(.+?)\*(?!\*)/g, '$1<i>$2</i>')
    .replace(/\[([^\]]+)\]\((https?:\/\/[^)\s]+)\)/g, '<a href="$2" target="_blank" rel="noopener">$1</a>');
}
function md(src) {
  const lines = String(src || '').replace(/\r/g, '').split('\n');
  let out = '', i = 0;
  while (i < lines.length) {
    const l = lines[i];
    if (/^```/.test(l)) {                                   // code block
      const code = []; i++;
      while (i < lines.length && !/^```/.test(lines[i])) code.push(lines[i++]);
      i++; out += `<pre><code>${esc(code.join('\n'))}</code></pre>`; continue;
    }
    let m;
    if ((m = l.match(/^(#{1,6})\s+(.*)/))) { out += `<h${Math.min(m[1].length, 4)}>${inlineMd(m[2])}</h${Math.min(m[1].length, 4)}>`; i++; continue; }
    if (/^\s*([-*_])\1{2,}\s*$/.test(l)) { out += '<hr>'; i++; continue; }
    if (/^\s*\|.*\|\s*$/.test(l) && /^\s*\|?\s*:?-{2,}/.test(lines[i + 1] || '')) {   // table
      const row = r => r.trim().replace(/^\||\|$/g, '').split('|').map(c => c.trim());
      const head = row(l); i += 2; let body = '';
      while (i < lines.length && /^\s*\|.*\|\s*$/.test(lines[i])) body += '<tr>' + row(lines[i++]).map(c => `<td>${inlineMd(c)}</td>`).join('') + '</tr>';
      out += `<table><tr>${head.map(c => `<th>${inlineMd(c)}</th>`).join('')}</tr>${body}</table>`; continue;
    }
    if (/^\s*>/.test(l)) {
      const q = []; while (i < lines.length && /^\s*>/.test(lines[i])) q.push(lines[i++].replace(/^\s*>\s?/, ''));
      out += `<blockquote>${md(q.join('\n'))}</blockquote>`; continue;
    }
    if (/^\s*([-*+]|\d+[.)])\s+/.test(l)) {                // list
      const ordered = /^\s*\d/.test(l), items = [];
      while (i < lines.length && (/^\s*([-*+]|\d+[.)])\s+/.test(lines[i]) || (/^\s{2,}\S/.test(lines[i]) && items.length))) {
        const it = lines[i++];
        if (/^\s*([-*+]|\d+[.)])\s+/.test(it)) items.push(it.replace(/^\s*([-*+]|\d+[.)])\s+/, ''));
        else items[items.length - 1] += ' ' + it.trim();
      }
      out += `<${ordered ? 'ol' : 'ul'}>${items.map(x => `<li>${inlineMd(x)}</li>`).join('')}</${ordered ? 'ol' : 'ul'}>`; continue;
    }
    if (!l.trim()) { i++; continue; }
    const p = [];
    while (i < lines.length && lines[i].trim() && !/^(#{1,6}\s|```|\s*([-*+]|\d+[.)])\s|\s*>|\s*\|)/.test(lines[i])) p.push(lines[i++]);
    if (!p.length) p.push(lines[i++]);
    out += `<p>${p.map(inlineMd).join('<br>')}</p>`;
  }
  return out;
}

// ---------- ASK ----------
let mode = 'task', thread = +localStorage.getItem('thread') || null;
const pickedTasks = {};                       // message id -> Set of chosen task indexes

// "Plan": one big request -> a dev splits it into 3-7 tickets
$('#mode-seg [data-mode="ask"]').insertAdjacentHTML('beforebegin', '<button data-mode="plan" title="Split one big request into 3-7 tickets">🧭 Plan</button>'
  + '<button data-mode="report" title="Read the project\'s data and save a file (e.g. .xlsx) to the report folder. No branch, no PR">📊 Report</button>');
$$('#mode-seg button').forEach(b => b.onclick = () => {
  mode = b.dataset.mode;
  $$('#mode-seg button').forEach(x => x.classList.toggle('on', x === b));
  $('#rel-wrap').hidden = !['task', 'plan'].includes(mode);
  $('#send').textContent = mode === 'ask' ? 'Ask the team →' : mode === 'later' ? 'Save for later →' : mode === 'plan' ? 'Plan it →' : mode === 'report' ? 'Make the report →' : 'Send to team →';
  renderBoard();
});

function openThread(id) { thread = id; localStorage.setItem('thread', id || ''); go('ask'); }

function renderAsk() {
  const asks = S.tickets.filter(t => t.kind === 'ask').sort((a, b) => b.updated - a.updated);
  if (thread && !asks.find(t => t.id === thread)) thread = null;
  setHTML($('#thread-list'), asks.map(t => {
    const n = S.messages.filter(m => m.ticket_id === t.id && m.who === 'you').length;
    const thinking = t.status !== 'answered';
    return `<div class="thread ${t.id === thread ? 'active' : ''}" data-thread="${t.id}">
      <div class="q">${escT(t.text)}</div>
      <div class="m">${thinking ? '<span class="pill warn">thinking…</span>' : '<span class="pill ok">answered</span>'}
        ${n > 1 ? `<span>${n} questions</span>` : ''}<span style="margin-left:auto">${new Date(t.updated * 1000).toLocaleDateString([], { day: 'numeric', month: 'short' })}</span></div></div>`;
  }).join('') || '<div class="empty" style="margin:8px">No questions yet</div>');
  $$('[data-thread]').forEach(el => el.onclick = () => openThread(+el.dataset.thread));

  const f = S.floors.find(x => x.id === floorId);
  const t = asks.find(x => x.id === thread);
  const box = $('#ask-box'), btn = $('#ask-send');

  if (!t) {
    setHTML($('#convo-head'), `<span class="t">New question</span><span class="faint small">read-only · nothing in ${esc(f?.name || 'the workspace')} gets changed</span>`);
    const ex = ['How do we improve this project? Give me the top 5 ideas.', 'Explain how this codebase is structured, for a beginner.',
      'What are the biggest risks or bugs you can see?', 'What would it take to add a mobile-friendly view?'];
    setHTML($('#msgs'), `<div class="welcome"><div class="logo" style="margin:0 auto;width:44px;height:44px;font-size:22px">?</div>
      <h2>Ask the team anything</h2>
      <div>An agent reads <b>${esc(f?.name || 'this workspace')}</b> (and the web if needed) and answers. No code changes, no PR.
        If it suggests work, you can turn it into tasks with one click.</div>
      <div class="examples">${ex.map(e => `<button data-ex="${esc(e)}">${esc(e)}</button>`).join('')}</div></div>`);
    $$('[data-ex]').forEach(b => b.onclick = () => { box.value = b.dataset.ex; box.focus(); });
    box.disabled = btn.disabled = false; box.placeholder = 'Ask anything about this workspace…'; btn.textContent = 'Ask →';
    return;
  }

  const agent = S.agents.find(a => a.id === t.agent_id);
  const thinking = t.status !== 'answered';
  setHTML($('#convo-head'), `<span class="t">${escT(t.text)}</span>
    ${thinking ? '<span class="pill warn">thinking…</span>' : '<span class="pill ok">answered</span>'}
    <button class="icon-btn" title="Delete conversation" data-delthread="${t.id}">🗑</button>`);
  const del = $('[data-delthread]');
  if (del) del.onclick = () => confirm('Delete this conversation?') && api(`/api/tickets/${t.id}/delete`, {}).then(() => { thread = null; refresh(); });

  const msgs = S.messages.filter(m => m.ticket_id === t.id);
  let html = msgs.map(m => {
    if (m.who === 'you') return `<div class="msg you">${avatar('You')}<div class="bubble">${escT(m.text)}</div></div>`;
    const picked = pickedTasks[m.id] || new Set();
    const open = m.tasks.filter(x => !x.ticket).length;
    const tasks = m.tasks.length ? `<div class="tasks-box"><div class="hd">✨ Suggested tasks: tick the ones you want</div>
      ${m.tasks.map((x, i) => `<label>${x.ticket ? '<input type="checkbox" checked disabled>' : `<input type="checkbox" data-pick="${m.id}:${i}" ${picked.has(i) ? 'checked' : ''}>`}
        <span>${inlineMd(x.text)}</span>${x.ticket ? `<span class="made">→ T-${x.ticket}</span>` : ''}</label>`).join('')}
      ${open ? `<button class="btn primary sm" data-make="${m.id}" ${picked.size ? '' : 'disabled'}>Create ${picked.size || ''} task${picked.size === 1 ? '' : 's'} for the developers</button>` : ''}</div>` : '';
    return `<div class="msg agent">${avatar(m.agent_name || 'Agent')}<div style="min-width:0"><div class="who">${esc(m.agent_name || 'Agent')}</div>
      <div class="bubble md">${md(m.tasks.length ? m.text.replace(/^#+\s*Suggested tasks\s*$[\s\S]*?(?=^#+\s|(?![\s\S]))/im, '') : m.text)}${tasks}</div></div></div>`;
  }).join('');
  if (thinking) html += `<div class="msg agent">${avatar(agent?.name || 'Agent', '', 'on')}<div><div class="who">${esc(agent?.name || 'Waiting for a free agent')}</div>
    <div class="bubble"><span class="typing"><i></i><i></i><i></i></span> <span class="muted small">${esc(agent?.busy?.ticket === t.id ? agent.busy.activity : 'Queued…')}</span></div></div></div>`;

  const el = $('#msgs'), atBottom = el.scrollTop + el.clientHeight >= el.scrollHeight - 40, changed = el._html !== html;
  setHTML(el, html);
  if (changed && (atBottom || el._thread !== t.id)) el.scrollTop = el.scrollHeight;
  el._thread = t.id;

  $$('[data-pick]').forEach(c => c.onchange = () => {
    const [mid, i] = c.dataset.pick.split(':').map(Number);
    const s = pickedTasks[mid] = pickedTasks[mid] || new Set();
    c.checked ? s.add(i) : s.delete(i); c.blur(); el._html = null; renderAsk();
  });
  $$('[data-make]').forEach(b => b.onclick = async () => {
    const mid = +b.dataset.make, idx = [...(pickedTasks[mid] || [])];
    b.disabled = true;
    const r = await api(`/api/messages/${mid}/create_tasks`, { indexes: idx });
    delete pickedTasks[mid];
    toast(`${r.created.length} task${r.created.length === 1 ? '' : 's'} added to the board`); refresh();
  });

  box.disabled = btn.disabled = thinking;
  box.placeholder = thinking ? 'Waiting for the answer…' : 'Ask a follow-up… (it remembers this conversation)';
  btn.textContent = 'Reply →';
}

async function askSend() {
  const box = $('#ask-box'), text = box.value.trim();
  if ((!text && !$('#ask-files').files.length) || !floorId) return;
  const attachments = await readFiles($('#ask-files'));
  if (thread) await api(`/api/tickets/${thread}/reply`, { text, attachments });
  else { const r = await api('/api/tickets', { floor_id: floorId, text, attachments, kind: 'ask' }); thread = r.id; localStorage.setItem('thread', r.id); }
  box.value = ''; box.style.height = ''; clearPicker($('#ask-files'));
  refresh();
}
$('#ask-send').onclick = askSend;
$('#ask-box').addEventListener('keydown', e => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); askSend(); } });
$('#ask-box').addEventListener('input', e => { e.target.style.height = ''; e.target.style.height = e.target.scrollHeight + 'px'; });
$('#new-q').onclick = () => { thread = null; localStorage.setItem('thread', ''); renderAsk(); $('#ask-box').focus(); };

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
            <div style="flex:1"><div class="nm">${esc(a.name)} <button class="btn sm ghost" data-rename="${a.id}" title="Rename agent">✎</button></div>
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
      }).join('') || '<div class="empty">No agents in this workspace</div>'}</div>`;
  }).join(''));

  $$('[data-toggle]').forEach(b => b.onclick = () => api(`/api/agents/${b.dataset.toggle}/toggle`, {}).then(refresh));
  $$('[data-remove]').forEach(b => b.onclick = () => confirm('Remove this agent from the team?') && api(`/api/agents/${b.dataset.remove}/remove`, {}).then(refresh));
  $$('[data-rename]').forEach(b => b.onclick = () => {
    const a = A.find(x => x.id === +b.dataset.rename);
    const name = prompt('New name for this agent:', a.name)?.trim();
    if (name && name !== a.name) api(`/api/agents/${a.id}/rename`, { name }).then(() => { toast('Agent renamed'); refresh(); });
  });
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

  setHTML($('#plan-meters'), (U.accounts || []).map(a => `
    <div style="margin-bottom:14px"><div style="display:flex;gap:8px;align-items:center;margin-bottom:8px">
      <b>${esc(a.label)}</b>${a.plan ? `<span class="pill">${esc(a.plan)}</span>` : ''}${a.loggedIn ? '' : '<span class="pill bad">not signed in</span>'}
      <span class="faint small" style="margin-left:auto">${esc(a.email || '')}</span></div>
      ${planMeters(a.limits, true) || '<div class="empty">Shows up after this account\'s first agent run</div>'}</div>`).join('')
    || '<div class="empty">No Claude accounts</div>');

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
  setHTML($('#by-floor'), tbl(U.by_floor, [['Workspace', r => `<b>${esc(r.name)}</b>`], ['Shipped', r => r.shipped, 'num'],
    ['Runs', r => r.runs, 'num'], ['Tokens', r => fmtN(r.tokens), 'num'], ['Cost', r => fmt$(r.cost), 'num']]));
  setHTML($('#by-account'), tbl(U.by_account || [], [['Account', r => `<b>${esc(r.label)}</b>`],
    ['Runs', r => r.runs, 'num'], ['Tokens', r => fmtN(r.tokens), 'num'], ['Cost', r => fmt$(r.cost), 'num']]));
  setHTML($('#by-model'), tbl(U.by_model, [['Model', r => `<span class="mono">${esc(r.model)}</span>`],
    ['Runs', r => r.runs, 'num'], ['Tokens', r => fmtN(r.tokens), 'num'], ['Cost', r => fmt$(r.cost), 'num']]));
  const split = (xs, k) => xs.map(x => `${esc(x[k])} ${fmt$(x.cost)}`).join(' · ');
  setHTML($('#by-week'), tbl(U.weeks || [], [['Week of', r => `<b>${esc(r.week)}</b>`],
    ['Added', r => r.added, 'num'], ['Shipped', r => r.shipped, 'num'], ['Failed', r => r.failed, 'num'],
    ['Review rounds', r => r.review_rounds, 'num'], ['Runs', r => r.runs, 'num'], ['Tokens', r => fmtN(r.tokens), 'num'],
    ['Cost', r => fmt$(r.cost), 'num'], ['By model', r => `<span class="small">${split(r.by_model, 'model')}</span>`],
    ['By agent', r => `<span class="small">${split(r.by_agent, 'agent')}</span>`]]));
}

// ---------- SETTINGS ----------
function renderSettings() {
  const c = S.claude || {}, g = S.github || {};
  const CA = S.claude_accounts || [];
  setHTML($('#accounts'), `
    <div class="card card-pad">
      <div style="display:flex;gap:14px;align-items:center;margin-bottom:10px">
        <div class="ico" style="width:42px;height:42px;border-radius:11px;display:grid;place-items:center;font-weight:800;font-size:18px;background:#d97757;color:#fff">✳</div>
        <div style="flex:1"><h3>Claude accounts</h3><div class="muted small">Each workspace's agents run as one of these (e.g. Pro for small things, Max for big projects).</div></div>
        <button class="btn primary sm" onclick="claudeAdd()">+ Add account</button></div>
      ${CA.map(a => {
        const lim = a.limits?.unifiedWindows || {}, w5 = lim.five_hour, w7 = lim.seven_day;
        const uses = S.floors.filter(f => (f.claude_account || CA.find(x => x.default)?.id) === a.id).map(f => esc(f.name)).join(', ');
        return `<div class="gh-acct">
          <div class="avatar" style="background:${a.loggedIn ? '#d97757' : 'var(--faint)'}">${esc(initials(a.label))}</div>
          <div class="grow"><b>${esc(a.label)}</b> ${a.plan ? `<span class="pill">${esc(a.plan)}</span>` : ''} ${a.default ? '<span class="pill ok">default</span>' : ''}
            ${a.loggedIn ? '' : '<span class="pill bad">not signed in</span>'}
            ${a.duplicate_of ? `<span class="pill bad">same login as ${esc(a.duplicate_of.label)}</span>` : ''}
            <div class="faint small">${a.loggedIn ? esc(a.email || 'signed in') : 'Press Sign in to connect this account'} · ${uses ? 'used by ' + uses : 'no workspaces'}
              ${w5 ? ` · 5h ${Math.round(w5.utilization * 100)}%` : ''}${w7 ? ` · 7d ${Math.round(w7.utilization * 100)}%` : ''}</div>
            ${a.duplicate_of ? `<div class="small" style="color:var(--red);margin-top:3px">This is the same Claude login as ${esc(a.duplicate_of.label)}, so it adds no extra usage.
              ${a.default ? `Make ${esc(a.duplicate_of.label)} the default, then remove this one.` : 'Remove this one.'}</div>` : ''}</div>
          ${a.default || a.duplicate_of ? '' : `<button class="btn sm" data-cadefault="${a.id}">Make default</button>`}
          ${a.loggedIn ? `<button class="btn sm" data-caout="${a.id}">Sign out</button>` : `<button class="btn primary sm" data-cain="${a.id}">Sign in</button>`}
          ${a.builtin ? '' : `<button class="btn sm danger" data-carm="${a.id}">Remove</button>`}
        </div>`;
      }).join('')}
    </div>
    <div class="card card-pad">
      <div style="display:flex;gap:14px;align-items:center;margin-bottom:10px">
        <div class="ico" style="width:42px;height:42px;border-radius:11px;display:grid;place-items:center;font-weight:800;font-size:18px;background:var(--text);color:var(--bg)">⎇</div>
        <div style="flex:1"><h3>GitHub accounts</h3><div class="muted small">Each workspace can use a different account (e.g. personal vs company).</div></div>
        <button class="btn primary sm" onclick="githubLogin()">+ Add account</button></div>
      ${(g.accounts || []).map(a => `<div class="gh-acct">
          <img src="https://github.com/${esc(a.login)}.png?size=60" alt="">
          <div class="grow"><b>@${esc(a.login)}</b> ${a.active ? '<span class="pill ok">default</span>' : ''} ${a.ok ? '' : '<span class="pill bad">needs sign-in</span>'}
            <div class="faint small">${S.floors.filter(f => f.gh_account === a.login).map(f => esc(f.name)).join(', ') || 'no workspaces yet'}</div></div>
          ${a.active ? '' : `<button class="btn sm" data-ghswitch="${esc(a.login)}">Make default</button>`}
          <button class="btn sm danger" data-ghout="${esc(a.login)}" title="Sign this account out of this computer">Remove</button>
        </div>`).join('') || '<div class="empty">No GitHub account connected yet</div>'}
    </div>`);
  renderNtfy();
  $$('[data-cadefault]').forEach(b => b.onclick = () => api(`/api/claude/${b.dataset.cadefault}/default`, {}).then(() => { toast('Default Claude account changed'); refresh(); }));
  $$('[data-cain]').forEach(b => b.onclick = () => api(`/api/claude/${b.dataset.cain}/login`, {}).then(() => toast('Login window opened. Sign in to THIS account in your browser.')));
  $$('[data-caout]').forEach(b => b.onclick = () => confirm('Sign this Claude account out? Workspaces using it pause until you sign in again.') &&
    api(`/api/claude/${b.dataset.caout}/logout`, {}).then(refresh));
  $$('[data-carm]').forEach(b => b.onclick = () => confirm('Remove this Claude account from Office? Its saved login is deleted from this computer.') &&
    api(`/api/claude/${b.dataset.carm}/remove`, {}).then(() => { toast('Account removed'); refresh(); }));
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
        <select class="input" data-flclaude="${f.id}" title="Claude account this workspace's agents run as" style="width:auto;padding:2px 8px;font-size:12px">
          <option value="" ${!f.claude_account ? 'selected' : ''}>✳ default (${esc(CA.find(a => a.default)?.label || 'Main')})</option>
          ${CA.filter(a => !a.duplicate_of || a.id === f.claude_account).map(a => `<option value="${esc(a.id)}" ${a.id === f.claude_account ? 'selected' : ''}>✳ ${esc(a.label)}${a.plan ? ' · ' + esc(a.plan) : ''}${a.duplicate_of ? ' · same login as ' + esc(a.duplicate_of.label) : ''}</option>`).join('')}
        </select>
        ${f.github ? `<select class="input" data-flacct="${f.id}" title="GitHub account this workspace pushes and opens PRs as" style="width:auto;padding:2px 8px;font-size:12px">
          ${(g.accounts || []).map(a => `<option value="${esc(a.login)}" ${a.login === f.gh_account ? 'selected' : ''}>as @${esc(a.login)}</option>`).join('')}
          ${f.gh_account && !(g.accounts || []).some(a => a.login === f.gh_account) ? `<option selected>as @${esc(f.gh_account)} (signed out)</option>` : ''}
        </select>` : ''}
        ${f.state !== 'ready' ? `<span class="pill ${f.state === 'error' ? 'bad' : 'warn'}">${esc(f.state)}</span>` : ''}</div>
      <div class="mono faint" style="margin-top:4px">${esc(f.path)}</div>
      <div class="deploy" style="align-items:center">
        <select class="input" data-dmode="${f.id}" title="What happens after Office merges" style="width:auto">
          ${[['manual', '✋ Hand deploy: Office merges, I deploy'], ['command', '▶ Run a command after merge'], ['none', '✓ Merge is the deploy']]
            .map(([v, l]) => `<option value="${v}" ${f.deploy_mode === v ? 'selected' : ''}>${l}</option>`).join('')}
        </select>
        ${f.deploy_mode === 'command' ? `<input class="input" id="dc-${f.id}" placeholder="Deploy command after merge, e.g. npm run deploy" value="${esc(f.deploy_cmd || '')}">
        <button class="btn sm" data-savedc="${f.id}">Save</button>` : ''}</div>
      ${f.deploy_mode === 'manual' ? `<details class="report-cfg" style="margin-top:8px"><summary class="small">🚢 Hand deploy steps ${f.deploy_steps ? '<span class="pill ok">set</span>' : '<span class="pill">not set</span>'}</summary>
        <div class="faint small" style="margin:6px 0">Your working clone (the pull step uses it, and the card warns if it has uncommitted changes or local commits):</div>
        <input class="input mono" id="wp-${f.id}" placeholder="e.g. C:\\Users\\you\\dev\\${esc(f.name)}" value="${esc(f.work_path || '')}">
        <div class="faint small" style="margin:6px 0">Steps, JSON: [{"name", "cmd", "when"}]. <code>when</code> = a path prefix (e.g. "sql/"): the step only shows if the change touched it. You can use {work_path} {repo} {branch} {sha}.</div>
        <textarea class="input mono" id="ds-${f.id}" rows="8" spellcheck="false">${esc(f.deploy_steps || '')}</textarea>
        <div class="faint small" style="margin:6px 0">Agents may not change (comma-separated; a ticket that names one may). Empty = nothing reserved:</div>
        <input class="input mono" id="rs-${f.id}" value="${esc((f.reserved_list || []).join(', '))}">
        <button class="btn sm" data-saveds="${f.id}" style="margin-top:6px">Save deploy settings</button></details>` : ''}
      <details class="report-cfg" style="margin-top:8px"><summary class="small">📊 Report settings ${f.report_cfg ? '<span class="pill ok">on</span>' : '<span class="pill">off</span>'}</summary>
        <div class="faint small" style="margin:6px 0">JSON: output_dir, work_dir, extra_dirs, allowed_tools, preflight {tcp, message}, context_prompt. Kept in Office, not in the repo. Empty = no report tasks.</div>
        <textarea class="input mono" id="rc-${f.id}" rows="10" spellcheck="false">${esc(f.report_cfg || '')}</textarea>
        <button class="btn sm" data-saverc="${f.id}" style="margin-top:6px">Save report settings</button></details>
    </div>
    <div><button class="btn sm danger" data-rmfloor="${f.id}">Remove</button></div></div>`).join('') || '<div class="empty">No workspaces</div>');
  $$('[data-flclaude]').forEach(s => s.onchange = () => api(`/api/floors/${s.dataset.flclaude}/settings`, { claude_account: s.value })
    .then(() => { s.blur(); toast('Workspace agents will use this Claude account'); refresh(); }));
  $$('[data-flacct]').forEach(s => s.onchange = () => api(`/api/floors/${s.dataset.flacct}/settings`, { gh_account: s.value })
    .then(() => { s.blur(); toast('Workspace will now use @' + s.value); refresh(); }));
  $$('[data-savedc]').forEach(b => b.onclick = () => api(`/api/floors/${b.dataset.savedc}/settings`, { deploy_cmd: $('#dc-' + b.dataset.savedc).value }).then(() => toast('Saved')));
  $$('[data-dmode]').forEach(s => s.onchange = () => api(`/api/floors/${s.dataset.dmode}/settings`, { deploy_mode: s.value })
    .then(() => { s.blur(); toast('Deploy mode saved'); refresh(); }));
  $$('[data-saveds]').forEach(b => b.onclick = () => {
    const id = b.dataset.saveds;
    api(`/api/floors/${id}/settings`, { work_path: $('#wp-' + id).value, deploy_steps: $('#ds-' + id).value, reserved: $('#rs-' + id).value })
      .then(() => { toast('Deploy settings saved'); refresh(); });
  });
  $$('[data-saverc]').forEach(b => b.onclick = () => api(`/api/floors/${b.dataset.saverc}/settings`, { report_cfg: $('#rc-' + b.dataset.saverc).value }).then(() => { toast('Report settings saved'); refresh(); }));
  $$('[data-rmfloor]').forEach(b => b.onclick = () => confirm('Remove this workspace, its agents and tickets from Office? (The repo folder on disk is kept.)') && api(`/api/floors/${b.dataset.rmfloor}/remove`, {}).then(refresh));
}

// ---------- CONNECTORS ----------
// "Test connectors" results: floor id -> 'running' | {connectors: [{name, target, ok, status}]}
const connTests = {};
// Only the workspace picked in the sidebar is shown (T-132), with its skills and connectors.
function renderConnectors() {
  const CA = S.claude_accounts || [];
  const f = S.floors.find(x => x.id === floorId);
  if (!f) return setHTML($('#conn-floors'), '<div class="empty">Pick a workspace in the sidebar</div>');
  const acct = CA.find(a => a.id === f.claude_account) || CA.find(a => a.default);
  const extras = S.extras || [];
  setHTML($('#conn-floors'), `<div class="floor-row"><div style="flex:1">
      <div style="display:flex;gap:8px;align-items:center"><b>${esc(f.name)}</b>
        <span class="pill">✳ ${esc(acct?.label || 'Main')}</span></div>
      <div style="margin-top:8px"><button class="btn sm" data-testconn="${f.id}" ${connTests[f.id] === 'running' ? 'disabled' : ''}>
        ${connTests[f.id] === 'running' ? 'Testing connectors…' : '🔌 Test connectors'}</button>
        ${connRows(connTests[f.id])}</div>
    </div></div>
    ${extrasSection('connector', 'Connectors', extras.filter(x => x.kind === 'connector'))}
    ${extrasSection('skill', 'Skills', extras.filter(x => x.kind === 'skill'))}`);
  $$('[data-testconn]').forEach(b => b.onclick = () => {
    const id = b.dataset.testconn;
    connTests[id] = 'running'; refresh();
    api(`/api/floors/${id}/connectors/test`, {})
      .then(r => { connTests[id] = r; }, () => { delete connTests[id]; })
      .finally(refresh);
  });
  $$('[data-addextra]').forEach(b => b.onclick = () => {
    const kind = b.dataset.addextra, inp = $('#extra-new-' + kind);
    api(`/api/floors/${f.id}/extras`, { kind, name: inp.value })
      .then(() => { inp.value = ''; inp.blur(); toast(`Added to ${f.name}`); refresh(); });
  });
  $$('[data-xtoggle]').forEach(c => c.onchange = () => { c.blur(); api(`/api/extras/${c.dataset.xtoggle}/update`, { enabled: c.checked }).then(refresh); });
  $$('[data-xsave]').forEach(b => b.onclick = () => api(`/api/extras/${b.dataset.xsave}/update`, { overrides_json: $('#xo-' + b.dataset.xsave).value })
    .then(() => { toast('Saved'); refresh(); }));
  $$('[data-xrm]').forEach(b => b.onclick = () => confirm(`Remove this from ${f.name}?`) && api(`/api/extras/${b.dataset.xrm}/remove`, {}).then(refresh));
}
function extrasSection(kind, title, rows) {
  return `<div class="floor-row"><div style="flex:1">
    <b>${title}</b>
    ${rows.map(x => `<div style="margin-top:8px">
      <div style="display:flex;gap:8px;align-items:center">
        <label><input type="checkbox" data-xtoggle="${x.id}" ${x.enabled ? 'checked' : ''}> <b>${esc(x.name)}</b></label>
        <button class="btn sm danger" data-xrm="${x.id}">Remove</button></div>
      <details style="margin-top:4px"><summary class="faint small">Settings (JSON)</summary>
        <textarea class="input mono" id="xo-${x.id}" rows="4" spellcheck="false">${esc(x.overrides_json || '')}</textarea>
        <button class="btn sm" data-xsave="${x.id}" style="margin-top:6px">Save</button></details>
    </div>`).join('') || `<div class="faint small" style="margin-top:6px">No ${title.toLowerCase()} in this workspace yet.</div>`}
    <div style="display:flex;gap:8px;margin-top:10px">
      <input class="input" id="extra-new-${kind}" placeholder="${kind === 'skill' ? 'Skill name, e.g. pdf' : 'Connector name, e.g. slack'}">
      <button class="btn sm" data-addextra="${kind}">Add</button></div>
  </div></div>`;
}
function connRows(t) {
  if (!t || t === 'running') return '';
  if (!t.connectors.length) return '<div class="faint small" style="margin-top:6px">No connectors found for this workspace\'s Claude account.</div>';
  return `<div class="small" style="margin-top:6px">${t.connectors.map(c => `
    <div title="${esc(c.target)}"><span class="pill ${c.ok ? 'ok' : 'bad'}">${c.ok ? '✓' : '✗'}</span> <b>${esc(c.name)}</b>
      <span class="faint">${esc(c.status)}</span></div>`).join('')}</div>`;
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
      ${have.has(r.nameWithOwner) ? '<span class="pill ok">added</span>' : `<button class="btn sm" data-addrepo="${esc(r.nameWithOwner)}">+ Add workspace</button>`}</div>`).join('')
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
  toast('Workspace added'); $('#local-path').value = ''; await refresh(); pickFloor(r.id);
};
$$('#add-tabs button').forEach(b => b.onclick = () => {
  $$('#add-tabs button').forEach(x => x.classList.toggle('on', x === b));
  $('#tab-gh').hidden = b.dataset.tab !== 'gh'; $('#tab-local').hidden = b.dataset.tab !== 'local';
});

// ---------- accounts ----------
window.claudeLogin = async () => { await api('/api/claude/login', {}); toast('A login window opened. Finish signing in in your browser.'); };
window.claudeAdd = async () => {
  const label = prompt('Name for this Claude account (e.g. "Max" or "Work"):\n\nNext, a login window opens. In your browser, sign in to claude.ai as THAT account (use a private window, or sign out of claude.ai first).');
  if (!label) return;
  await api('/api/claude/accounts', { label });
  toast('Login window opened for ' + label); refresh();
};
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
// "📦 Release together": new tasks join the workspace's open release (one merge + one deploy at the end)
$('#rel-together').checked = localStorage.getItem('relTogether') === '1';
$('#rel-together').onchange = e => localStorage.setItem('relTogether', e.target.checked ? '1' : '');

// ---------- Office's name of the day: shown under "Office", the same all day, a new one at midnight ----------
const DAILY_NAMES = ['The Workshop', 'The Studio', 'HQ', 'CubeFarm', 'The Floor', 'The Bench', 'The Lab', 'The Garage',
  'Mission Control', 'The Hive', 'The Forge', 'The Loft', 'The Den', 'Base Camp', 'The Engine Room', 'The Foundry',
  'The Dock', 'The Yard', 'The Bridge', 'The Annex', 'The Greenhouse', 'The Observatory', 'The Mill', 'The Atelier',
  'The Harbour', 'The Kiln', 'The Lighthouse', 'The Tower', 'The Arcade', 'The Depot', 'The Shed'];
function dailyName(d = new Date()) {
  const day = Math.floor((Date.UTC(d.getFullYear(), d.getMonth(), d.getDate())) / 864e5);   // local calendar day
  return DAILY_NAMES[((day % DAILY_NAMES.length) + DAILY_NAMES.length) % DAILY_NAMES.length];
}
function showDailyName() {
  const el = document.getElementById('daily-name');
  if (el && el.textContent !== 'today: ' + dailyName()) el.textContent = 'today: ' + dailyName();
}
showDailyName();
setInterval(showDailyName, 60 * 1000);
