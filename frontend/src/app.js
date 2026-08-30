'use strict';

// Operator console. Dependency-free on purpose: no npm tree to audit, and the
// whole thing is served as three static files.
//
// The admin bearer token is held in sessionStorage only - it is never written
// to localStorage, never put in a URL, and never logged.

const $ = (sel) => document.querySelector(sel);
const TOKEN_KEY = 'gh-dynamic-runners.admin-token';

function token() {
  try { return sessionStorage.getItem(TOKEN_KEY) || ''; } catch { return ''; }
}
function setToken(value) {
  try { value ? sessionStorage.setItem(TOKEN_KEY, value) : sessionStorage.removeItem(TOKEN_KEY); } catch { /* private mode */ }
}

async function api(path, options = {}) {
  const headers = Object.assign({}, options.headers);
  if (options.body) headers['Content-Type'] = 'application/json';
  const t = token();
  if (t) headers['Authorization'] = `Bearer ${t}`;
  const response = await fetch(path, Object.assign({}, options, { headers }));
  const text = await response.text();
  let body = null;
  try { body = text ? JSON.parse(text) : null; } catch { body = { raw: text }; }
  if (!response.ok) {
    const err = new Error((body && (body.error || body.detail)) || `HTTP ${response.status}`);
    err.status = response.status;
    err.body = body;
    throw err;
  }
  return body;
}

const esc = (v) => String(v ?? '').replace(/[&<>"']/g, (c) =>
  ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

const STATE_PILL = {
  provisioning: 'pill-warn', starting: 'pill-warn', running: 'pill-run',
  completed: 'pill-ok', failed: 'pill-err', idle: 'pill-unknown',
  stale: 'pill-warn', cleanup: 'pill-unknown',
};
const pill = (state) => `<span class="pill ${STATE_PILL[state] || 'pill-unknown'}">${esc(state)}</span>`;

function when(value) {
  if (!value) return '—';
  const d = new Date(value);
  return isNaN(d) ? esc(value) : d.toLocaleString();
}
function duration(seconds) {
  if (seconds == null) return '—';
  const s = Number(seconds);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  return m < 60 ? `${m}m ${s % 60}s` : `${Math.floor(m / 60)}h ${m % 60}m`;
}

function table(columns, rows, rowAttrs) {
  if (!rows.length) return '<p class="muted">Nothing to show yet.</p>';
  const head = columns.map((c) => `<th>${esc(c.label)}</th>`).join('');
  const body = rows.map((row) => {
    const attrs = rowAttrs ? rowAttrs(row) : '';
    const cells = columns.map((c) => `<td>${c.render ? c.render(row) : esc(row[c.key])}</td>`).join('');
    return `<tr ${attrs}>${cells}</tr>`;
  }).join('');
  return `<div class="table-wrap"><table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`;
}

// --- views ----------------------------------------------------------------

const views = {};

views.dashboard = async () => {
  const [data, status] = await Promise.all([api('/api/dashboard'), api('/api/status')]);
  const cards = [
    ['Provisioning', data.queued], ['Running', data.running],
    ['Completed', data.completed], ['Failed', data.failed],
    ['Active runners', data.runners.filter((r) => r.status === 'running').length],
    ['Containers', data.runners.length],
  ];
  const dependency = (name, ok, detail) =>
    `<dt>${esc(name)}</dt><dd><span class="pill ${ok ? 'pill-ok' : 'pill-err'}">${ok ? 'ok' : 'unavailable'}</span> ${esc(detail || '')}</dd>`;

  return `
    <div class="cards">
      ${cards.map(([k, n]) => `<div class="card"><div class="n">${esc(n ?? 0)}</div><div class="k">${esc(k)}</div></div>`).join('')}
    </div>
    <h2>Platform</h2>
    <dl class="kv">
      ${dependency('GitHub App', status.github_app.connected, status.github_app.error)}
      ${dependency('Database', status.database.connected, `schema v${status.database.schema_version ?? '—'}`)}
      ${dependency('Docker', status.docker.available, '')}
      ${dependency('Runner config', status.config.loaded, status.config.error)}
      ${dependency('Admin API', status.admin_api.enabled, status.admin_api.enabled ? '' : 'ADMIN_API_TOKEN unset')}
      <dt>Dynamic label</dt><dd>${esc(status.config.dynamic_label || '—')}</dd>
      <dt>Group routing label prefix</dt><dd>${esc(status.config.group_prefix || '—')}</dd>
      <dt>Default group</dt><dd>${esc(status.config.default_group)}</dd>
    </dl>
    <h2>Live containers</h2>
    ${table([
      { label: 'Runner', key: 'name' },
      { label: 'Status', key: 'status', render: (r) => pill(r.status) },
      { label: 'Group', key: 'group' },
      { label: 'Profile', key: 'profile' },
      { label: 'Execution', key: 'execution_id', render: (r) => `<span class="mono">${esc((r.execution_id || '').slice(0, 12))}</span>` },
    ], data.runners)}`;
};

views.runners = async () => {
  const data = await api('/api/runners');
  if (!data.available) return '<p class="muted">Docker is unavailable, so live runners cannot be listed.</p>';
  return `<h2>Runner containers</h2>${table([
    { label: 'Runner', key: 'name' },
    { label: 'Status', key: 'status', render: (r) => pill(r.status) },
    { label: 'Group', key: 'group' },
    { label: 'Profile', key: 'profile' },
    { label: 'Created', key: 'created_at', render: (r) => r.created_at ? when(Number(r.created_at) * 1000) : '—' },
    { label: 'Execution', key: 'execution_id', render: (r) => `<span class="mono">${esc((r.execution_id || '').slice(0, 12))}</span>` },
  ], data.runners)}`;
};

views.executions = async () => {
  const data = await api('/api/executions?limit=100');
  return `<h2>Executions <span class="muted">(newest first, click a row for detail)</span></h2>${table([
    { label: 'Execution', key: 'execution_id', render: (r) => `<span class="mono">${esc(r.execution_id.slice(0, 12))}</span>` },
    { label: 'State', key: 'state', render: (r) => pill(r.state) },
    { label: 'Repository', key: 'repository' },
    { label: 'Workflow', key: 'workflow_name' },
    { label: 'Job', key: 'job_name' },
    { label: 'Group', key: 'runner_group' },
    { label: 'Profile', key: 'profile' },
    { label: 'Created', key: 'created_at', render: (r) => when(r.created_at) },
    { label: 'Duration', key: 'duration_seconds', render: (r) => duration(r.duration_seconds) },
  ], data.executions, (r) => `class="clickable" data-execution="${esc(r.execution_id)}"`)}`;
};

views.config = async () => {
  const cfg = await api('/api/config');
  const creds = table([
    { label: 'Credential', key: 'name' },
    { label: 'Mounted at', key: 'target' },
    { label: 'Mode', key: 'mode' },
    { label: 'Present on host', key: 'available', render: (c) => `<span class="pill ${c.available ? 'pill-ok' : 'pill-unknown'}">${c.available ? 'yes' : 'no'}</span>` },
  ], cfg.credentials);

  return `
    <h2>Capacity</h2>
    <form id="capacity-form">
      <label for="cap-scope">Scope <span class="muted">(a group name, or "global")</span></label>
      <input id="cap-scope" name="scope" placeholder="winfo-rg" required>
      <div class="row">
        <div><label for="cap-min">Min runners</label><input id="cap-min" name="min_runners" type="number" min="0" max="100" value="0"></div>
        <div><label for="cap-max">Max runners</label><input id="cap-max" name="max_runners" type="number" min="0" max="100" value="3" required></div>
      </div>
      <p><button class="primary" type="submit">Save capacity</button></p>
      <p id="capacity-msg" class="msg"></p>
    </form>
    <h2>Current overrides</h2>
    <pre>${esc(JSON.stringify(cfg.capacity_overrides, null, 2))}</pre>
    <h2>Routing <span class="muted">(GitHub hides the requested runner group at queue time, so this label is the documented platform contract — see docs/adr/0002-runner-group-routing.md)</span></h2>
    <dl class="kv">
      <dt>Dynamic label</dt><dd>${esc(cfg.dynamic_label)}</dd>
      <dt>Group routing label prefix</dt><dd>${esc(cfg.label_prefixes.group)}</dd>
      <dt>Default group</dt><dd>${esc(cfg.default_group || "(GitHub's default group)")}</dd>
      <dt>Total ceiling</dt><dd>${esc(cfg.max_runners_total)}</dd>
      <dt>Default profile</dt><dd>${esc(cfg.defaults.profile)}</dd>
      <dt>Default max</dt><dd>${esc(cfg.defaults.max_runners)}</dd>
    </dl>
    <h2>Profiles</h2>
    ${table([
      { label: 'Profile', key: 'name' }, { label: 'Image', key: 'image' },
      { label: 'Required creds', key: 'required_credentials', render: (p) => esc(p.required_credentials.join(', ') || '—') },
      { label: 'Optional creds', key: 'optional_credentials', render: (p) => esc(p.optional_credentials.join(', ') || '—') },
      { label: 'CPU', key: 'cpu_limit' }, { label: 'Memory', key: 'memory_limit' },
    ], cfg.profiles)}
    <h2>Configured groups <span class="muted">(unlisted groups work too, on defaults)</span></h2>
    ${table([
      { label: 'Group', key: 'name' }, { label: 'Profile', key: 'profile' },
      { label: 'Min', key: 'min_runners' }, { label: 'Max', key: 'max_runners' },
    ], cfg.groups)}
    <h2>Credentials <span class="muted">(names and mount points only — never contents)</span></h2>
    ${creds}`;
};

views.cleanup = async () => {
  const data = await api('/api/schedules');
  return `
    <h2>Idle cleanup schedule</h2>
    <form id="schedule-form">
      <label for="sch-name">Schedule name</label>
      <input id="sch-name" name="name" value="idle-runners" required>
      <div class="row">
        <div><label for="sch-idle">Idle threshold (seconds)</label><input id="sch-idle" name="idle_threshold_secs" type="number" min="60" max="86400" value="1800"></div>
        <div><label for="sch-interval">Run every (seconds)</label><input id="sch-interval" name="interval_secs" type="number" min="60" max="86400" value="900"></div>
      </div>
      <label for="sch-enabled"><input id="sch-enabled" name="enabled" type="checkbox" checked style="width:auto"> Enabled</label>
      <p class="row">
        <button class="primary" type="submit">Save schedule</button>
        <button id="run-now" class="ghost" type="button">Run cleanup now</button>
      </p>
      <p id="schedule-msg" class="msg"></p>
    </form>
    <h2>Schedules</h2>
    ${table([
      { label: 'Name', key: 'name' },
      { label: 'Enabled', key: 'enabled', render: (s) => `<span class="pill ${s.enabled ? 'pill-ok' : 'pill-unknown'}">${s.enabled ? 'yes' : 'no'}</span>` },
      { label: 'Idle threshold', key: 'idle_threshold_secs', render: (s) => duration(s.idle_threshold_secs) },
      { label: 'Interval', key: 'interval_secs', render: (s) => duration(s.interval_secs) },
      { label: 'Last run', key: 'last_run_at', render: (s) => when(s.last_run_at) },
      { label: 'Next run', key: 'next_run_at', render: (s) => when(s.next_run_at) },
      { label: 'Last result', key: 'last_result' },
    ], data.schedules)}
    <h2>Recent cleanup runs</h2>
    ${table([
      { label: 'Schedule', key: 'schedule_name' },
      { label: 'Started', key: 'started_at', render: (r) => when(r.started_at) },
      { label: 'Removed', key: 'removed_count' },
      { label: 'Failure', key: 'failure', render: (r) => esc(r.failure || '—') },
    ], data.runs)}`;
};

views.audit = async () => {
  const data = await api('/api/audit?limit=100');
  return `<h2>Audit trail</h2>${table([
    { label: 'When', key: 'created_at', render: (e) => when(e.created_at) },
    { label: 'Actor', key: 'actor' }, { label: 'Action', key: 'action' },
    { label: 'Target', key: 'target' }, { label: 'Result', key: 'result' },
    { label: 'Correlation', key: 'correlation_id', render: (e) => `<span class="mono">${esc((e.correlation_id || '').slice(0, 12))}</span>` },
  ], data.events)}`;
};

// --- execution detail drawer ---------------------------------------------

async function openExecution(id) {
  const drawer = $('#drawer');
  drawer.hidden = false;
  $('#drawer-title').textContent = `Execution ${id.slice(0, 12)}`;
  $('#drawer-body').innerHTML = '<p class="muted">Loading&hellip;</p>';
  try {
    const [record, logs] = await Promise.all([
      api(`/api/executions/${encodeURIComponent(id)}`),
      api(`/api/executions/${encodeURIComponent(id)}/logs`),
    ]);
    const fields = [
      ['Execution ID', record.execution_id], ['State', record.state],
      ['Repository', record.repository], ['Workflow', record.workflow_name],
      ['Job', record.job_name], ['GitHub job ID', record.github_job_id],
      ['GitHub run ID', record.github_run_id], ['Runner', record.runner_name],
      ['Group', record.runner_group], ['Profile', record.profile],
      ['Image', record.image], ['Labels', (record.labels || []).join(', ')],
      ['Container', record.container_id], ['Created', when(record.created_at)],
      ['Started', when(record.started_at)], ['Job started', when(record.job_started_at)],
      ['Completed', when(record.completed_at)], ['Duration', duration(record.duration_seconds)],
      ['Failure', record.failure_reason || '—'], ['Log path', record.log_path || '—'],
    ];
    const logSections = Object.entries(logs.logs)
      .map(([name, content]) => `<h2>${esc(name)} log</h2><pre>${esc(content || '(empty)')}</pre>`)
      .join('');
    $('#drawer-body').innerHTML =
      `<dl class="kv">${fields.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v ?? '—')}</dd>`).join('')}</dl>${logSections}`;
  } catch (err) {
    $('#drawer-body').innerHTML = `<p class="msg err">${esc(err.message)}</p>`;
  }
}

// --- shell ---------------------------------------------------------------

const PAGE_TITLE = {
  dashboard: 'Dashboard', runners: 'Runners', executions: 'Executions',
  config: 'Configuration', cleanup: 'Cleanup', audit: 'Audit',
};

let current = 'dashboard';

function updateAuthButton() {
  const btn = $('#token-btn');
  btn.textContent = token() ? 'Sign out' : 'Sign in';
}

async function render(view) {
  current = view;
  document.querySelectorAll('#tabs button').forEach((b) =>
    b.classList.toggle('active', b.dataset.view === view));
  $('#page-title').textContent = PAGE_TITLE[view] || view;
  $('#main').innerHTML = '<p class="muted">Loading&hellip;</p>';
  try {
    $('#main').innerHTML = await views[view]();
  } catch (err) {
    $('#main').innerHTML = `<p class="msg err">Could not load ${esc(view)}: ${esc(err.message)}</p>`;
  }
}

async function refreshHealth() {
  const el = $('#health');
  try {
    const body = await api('/healthz');
    el.textContent = body.status;
    el.className = `pill ${body.status === 'ok' ? 'pill-ok' : 'pill-warn'}`;
    $('#version').textContent = `version ${body.version} · ${String(body.git_sha).slice(0, 12)}`;
  } catch (err) {
    // /healthz returns 503 with a body when degraded; show that, not "error".
    const status = (err.body && err.body.status) || 'unreachable';
    el.textContent = status;
    el.className = 'pill pill-err';
  }
}

async function submitJson(form, path, method, msgEl, transform) {
  const data = Object.fromEntries(new FormData(form).entries());
  if (form.querySelector('[name=enabled]')) data.enabled = form.querySelector('[name=enabled]').checked;
  const payload = transform ? transform(data) : data;
  msgEl.className = 'msg';
  msgEl.textContent = 'Saving…';
  try {
    await api(path, { method, body: JSON.stringify(payload) });
    msgEl.className = 'msg ok';
    msgEl.textContent = 'Saved.';
    setTimeout(() => render(current), 600);
  } catch (err) {
    msgEl.className = 'msg err';
    msgEl.textContent = err.status === 401
      ? 'Unauthorized — set a valid admin token.'
      : err.status === 503 ? 'Admin API is disabled (ADMIN_API_TOKEN unset on the controller).'
      : err.message;
  }
}

function openLogin() {
  $('#login-msg').textContent = '';
  $('#login-msg').className = 'msg';
  $('#login-token').value = token();
  $('#login-modal').hidden = false;
  $('#login-token').focus();
}
function closeLogin() { $('#login-modal').hidden = true; }

document.addEventListener('click', (event) => {
  const tab = event.target.closest('#tabs button');
  if (tab) return render(tab.dataset.view);

  const row = event.target.closest('tr[data-execution]');
  if (row) return openExecution(row.dataset.execution);

  if (event.target.id === 'drawer-close') { $('#drawer').hidden = true; return; }
  if (event.target.id === 'login-cancel' || event.target.id === 'login-modal') { closeLogin(); return; }

  if (event.target.id === 'refresh-btn') { refreshHealth(); render(current); return; }

  if (event.target.id === 'token-btn') {
    if (token()) { setToken(''); updateAuthButton(); refreshHealth(); }
    else openLogin();
    return;
  }

  if (event.target.id === 'run-now') {
    const msg = $('#schedule-msg');
    const idle = Number($('#sch-idle').value) || 1800;
    submitJson(document.createElement('form'), '/api/cleanup/run', 'POST', msg,
      () => ({ idle_threshold_secs: idle }));
  }
});

document.addEventListener('submit', (event) => {
  event.preventDefault();
  if (event.target.id === 'login-form') {
    setToken($('#login-token').value.trim());
    updateAuthButton();
    closeLogin();
    refreshHealth();
    return;
  }
  if (event.target.id === 'capacity-form') {
    submitJson(event.target, '/api/capacity', 'PUT', $('#capacity-msg'), (d) => ({
      scope: d.scope, min_runners: Number(d.min_runners), max_runners: Number(d.max_runners),
    }));
  }
  if (event.target.id === 'schedule-form') {
    submitJson(event.target, '/api/schedules', 'PUT', $('#schedule-msg'), (d) => ({
      name: d.name, enabled: d.enabled,
      idle_threshold_secs: Number(d.idle_threshold_secs),
      interval_secs: Number(d.interval_secs),
    }));
  }
});

document.addEventListener('keydown', (e) => {
  if (e.key !== 'Escape') return;
  $('#drawer').hidden = true;
  closeLogin();
});

updateAuthButton();
refreshHealth();
render('dashboard');
setInterval(refreshHealth, 15000);
setInterval(() => { if (current === 'dashboard' || current === 'runners') render(current); }, 15000);
