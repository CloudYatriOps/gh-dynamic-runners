'use strict';

// Operator console. Zero external npm dependencies.
// Admin session token is held in sessionStorage only (never in localStorage).

const $ = (sel) => document.querySelector(sel);
const TOKEN_KEY = 'gh-dynamic-runners.auth-token';
const USER_KEY = 'gh-dynamic-runners.auth-user';

function getToken() {
  try { return sessionStorage.getItem(TOKEN_KEY) || ''; } catch { return ''; }
}
function setToken(value, username = '') {
  try {
    if (value) {
      sessionStorage.setItem(TOKEN_KEY, value);
      if (username) sessionStorage.setItem(USER_KEY, username);
    } else {
      sessionStorage.removeItem(TOKEN_KEY);
      sessionStorage.removeItem(USER_KEY);
    }
  } catch { /* private mode */ }
}
function getStoredUser() {
  try { return sessionStorage.getItem(USER_KEY) || 'admin'; } catch { return 'admin'; }
}

async function api(path, options = {}) {
  const headers = Object.assign({}, options.headers);
  if (options.body) headers['Content-Type'] = 'application/json';
  const t = getToken();
  if (t) headers['Authorization'] = `Bearer ${t}`;

  const response = await fetch(path, Object.assign({}, options, { headers }));
  const text = await response.text();
  let body = null;
  try { body = text ? JSON.parse(text) : null; } catch { body = { raw: text }; }

  if (!response.ok) {
    if (response.status === 401 && !path.startsWith('/api/auth/login')) {
      // Session expired or unauthenticated
      setToken('');
      showLoginView('Your session has expired (1-hour limit). Please sign in again.');
    }
    const err = new Error((body && (body.detail || body.message || body.error)) || `HTTP ${response.status}`);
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
  stale: 'pill-warn', cleanup: 'pill-unknown', ok: 'pill-ok', degraded: 'pill-warn',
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
  if (!rows || !rows.length) return '<p class="muted">Nothing to show yet.</p>';
  const head = columns.map((c) => `<th>${esc(c.label)}</th>`).join('');
  const body = rows.map((row) => {
    const attrs = rowAttrs ? rowAttrs(row) : '';
    const cells = columns.map((c) => `<td>${c.render ? c.render(row) : esc(row[c.key])}</td>`).join('');
    return `<tr ${attrs}>${cells}</tr>`;
  }).join('');
  return `<div class="table-wrap"><table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`;
}

// --- Views ----------------------------------------------------------------

const views = {};

views.dashboard = async () => {
  const [data, status] = await Promise.all([api('/api/dashboard'), api('/api/status')]);
  const cards = [
    ['Provisioning', data.queued], ['Running', data.running],
    ['Completed', data.completed], ['Failed', data.failed],
    ['Active runners', (data.runners || []).filter((r) => r.status === 'running').length],
    ['Total Containers', (data.runners || []).length],
  ];

  const dep = (name, ok, detail) =>
    `<dt>${esc(name)}</dt><dd><span class="pill ${ok ? 'pill-ok' : 'pill-err'}">${ok ? 'ok' : 'unavailable'}</span> ${esc(detail || '')}</dd>`;

  return `
    <div class="cards">
      ${cards.map(([k, n]) => `<div class="card"><div class="n">${esc(n ?? 0)}</div><div class="k">${esc(k)}</div></div>`).join('')}
    </div>
    <h2>Platform Health & Dependencies</h2>
    <dl class="kv">
      ${dep('GitHub App Auth', status.github_app && status.github_app.connected, status.github_app && status.github_app.error)}
      ${dep('PostgreSQL Database', status.database && status.database.connected, `schema v${status.database && status.database.schema_version}`)}
      ${dep('Docker Engine', status.docker && status.docker.available, '')}
      ${dep('Runner Model YAML', status.config && status.config.loaded, status.config && status.config.error)}
      <dt>Dynamic opt-in label</dt><dd><span class="pill pill-unknown">${esc(status.config && status.config.dynamic_label)}</span></dd>
      <dt>Group prefix</dt><dd>${esc(status.config && status.config.group_prefix)}</dd>
      <dt>Default runner group</dt><dd>${esc(status.config && status.config.default_group)}</dd>
      <dt>Effective Total Max Runners</dt><dd><strong>${esc(status.config && status.config.max_runners_total)}</strong></dd>
    </dl>
    <h2>Live Containers</h2>
    ${table([
      { label: 'Runner Name', key: 'name' },
      { label: 'Status', key: 'status', render: (r) => pill(r.status) },
      { label: 'Group', key: 'group' },
      { label: 'Profile', key: 'profile' },
      { label: 'Execution ID', key: 'execution_id', render: (r) => `<span class="mono">${esc((r.execution_id || '').slice(0, 12))}</span>` },
      { label: 'Created', key: 'created_at', render: (r) => r.created_at ? when(Number(r.created_at) * 1000) : '—' },
    ], data.runners || [])}`;
};

views.runners = async () => {
  const data = await api('/api/runners');
  if (!data.available) return '<p class="muted">Docker is unavailable, so live runners cannot be listed.</p>';
  return `
    <h2>Runner Containers</h2>
    <p class="muted small">Ephemeral runner instances currently created by the controller on winfodevops01.</p>
    ${table([
      { label: 'Runner', key: 'name' },
      { label: 'Status', key: 'status', render: (r) => pill(r.status) },
      { label: 'Group', key: 'group' },
      { label: 'Profile', key: 'profile' },
      { label: 'Created', key: 'created_at', render: (r) => r.created_at ? when(Number(r.created_at) * 1000) : '—' },
      { label: 'Execution', key: 'execution_id', render: (r) => `<span class="mono">${esc((r.execution_id || '').slice(0, 12))}</span>` },
    ], data.runners || [], (r) => r.execution_id ? `class="clickable" data-execution="${esc(r.execution_id)}"` : '')}`;
};

let execFilterState = 'all';

views.executions = async () => {
  const url = execFilterState === 'all' ? '/api/executions?limit=100' : `/api/executions?limit=100&state=${encodeURIComponent(execFilterState)}`;
  const data = await api(url);
  const states = ['all', 'provisioning', 'running', 'completed', 'failed'];

  const filterButtons = states.map((s) =>
    `<button type="button" class="${s === execFilterState ? 'primary' : 'ghost'} btn-sm filter-state-btn" data-state="${s}">${s.toUpperCase()}</button>`
  ).join(' ');

  return `
    <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:1rem;">
      <h2>Executions History</h2>
      <div class="state-filters">${filterButtons}</div>
    </div>
    <p class="muted small">Click any row to view execution logs, metadata, and container lifecycle details.</p>
    ${table([
      { label: 'Execution ID', key: 'execution_id', render: (r) => `<span class="mono">${esc(r.execution_id.slice(0, 12))}</span>` },
      { label: 'State', key: 'state', render: (r) => pill(r.state) },
      { label: 'Actor', key: 'actor', render: (r) => r.actor ? `<span class="actor-badge">👤 @${esc(r.actor)}</span>` : '<span class="muted">—</span>' },
      { label: 'Repository', key: 'repository' },
      { label: 'Workflow', key: 'workflow_name' },
      { label: 'Job', key: 'job_name' },
      { label: 'Group', key: 'runner_group' },
      { label: 'Created', key: 'created_at', render: (r) => when(r.created_at) },
      { label: 'Duration', key: 'duration_seconds', render: (r) => duration(r.duration_seconds) },
    ], data.executions || [], (r) => `class="clickable" data-execution="${esc(r.execution_id)}"`)}`;
};

views.config = async () => {
  const [cfg, credsData] = await Promise.all([api('/api/config'), api('/api/credentials')]);

  const groupsRows = (cfg.groups || []).map((g) => {
    const override = (cfg.capacity_overrides || {})[g.name];
    const maxVal = override ? override.max_runners : g.max_runners;
    return {
      group: g.name,
      profile: g.profile,
      effective_max: maxVal,
      is_overridden: !!override,
      raw_group: g,
    };
  });

  const groupsTable = table([
    { label: 'Group Name', key: 'group' },
    { label: 'Assigned Profile', key: 'profile' },
    { label: 'Effective Max Runners', key: 'effective_max', render: (r) => `<strong>${esc(r.effective_max)}</strong> ${r.is_overridden ? '<span class="pill pill-warn">Override</span>' : '<span class="pill pill-unknown">YAML</span>'}` },
    { label: 'Actions', key: 'group', render: (r) => `
      <button type="button" class="ghost btn-sm edit-group-cap" data-group="${esc(r.group)}" data-max="${esc(r.effective_max)}">Edit Limit</button>
      ${r.is_overridden ? `<button type="button" class="danger btn-sm delete-group-cap" data-group="${esc(r.group)}">Reset to Default</button>` : ''}
    ` },
  ], groupsRows);

  const credsTable = table([
    { label: 'Credential Name', key: 'name' },
    { label: 'Container Mount Target', key: 'target' },
    { label: 'Mode', key: 'mode', render: (c) => `<span class="pill pill-unknown">${esc(c.mode)}</span>` },
    { label: 'Present on Host', key: 'available', render: (c) => `<span class="pill ${c.available ? 'pill-ok' : 'pill-err'}">${c.available ? 'yes' : 'missing'}</span>` },
    { label: 'Origin', key: 'origin', render: (c) => `<span class="pill ${c.origin === 'database' ? 'pill-run' : 'pill-unknown'}">${esc(c.origin || 'yaml')}</span>` },
    { label: 'Actions', key: 'name', render: (c) => c.origin === 'database' ? `<button type="button" class="danger btn-sm delete-cred-btn" data-name="${esc(c.name)}">Delete</button>` : '<span class="muted small">Managed in YAML</span>' },
  ], credsData.credentials || []);

  return `
    <h2>Capacity & Runner Limits</h2>
    <p class="muted small">Configure global and per-group runner limits. Overrides are enforced directly by the controller during provisioning.</p>
    
    <div class="cards" style="margin-bottom:1.5rem;">
      <div class="card">
        <div class="n">${esc(cfg.effective_max_runners_total)}</div>
        <div class="k">Global Max Runners Ceiling</div>
      </div>
      <div class="card">
        <div class="n">${esc(cfg.defaults.max_runners)}</div>
        <div class="k">Default Group Max</div>
      </div>
    </div>

    <form id="global-capacity-form" class="styled-box">
      <h3>Set Runner Limit Override</h3>
      <div class="form-grid-2">
        <div class="field-group">
          <label for="cap-scope">Scope (Enter "global" or group name e.g. winfo-rg)</label>
          <input id="cap-scope" name="scope" placeholder="global or winfo-rg" required>
        </div>
        <div class="field-group">
          <label for="cap-max">Maximum Concurrent Runners</label>
          <input id="cap-max" name="max_runners" type="number" min="1" max="100" value="5" required>
        </div>
      </div>
      <div class="form-actions">
        <button class="primary" type="submit">Save Runner Limit</button>
        <span id="capacity-msg" class="msg"></span>
      </div>
    </form>

    <h2>Runner Profiles & Tag Catalogs</h2>
    <p class="muted small">Profiles configure runner container images, resource limits, required credential mappings, and allowed runner tags.</p>
    ${table([
      { label: 'Profile Name', key: 'name' },
      { label: 'Container Image', key: 'image' },
      { label: 'CPU Limit', key: 'cpu_limit', render: (p) => `${p.cpu_limit} cores` },
      { label: 'Memory Limit', key: 'memory_limit' },
      { label: 'Required Credentials', key: 'required_credentials', render: (p) => (p.required_credentials && p.required_credentials.length) ? p.required_credentials.join(', ') : 'none' },
    ], cfg.profiles || [])}

    <h2>Runner Groups & Limits</h2>
    ${groupsTable}

    <h2>Runner Credentials & Volume Mounts</h2>
    <p class="muted small">Configure host secrets and credential directories to mount into ephemeral runners. Secret values are never displayed.</p>
    ${credsTable}

    <form id="credential-form" class="styled-box">
      <h3>Add / Update Runner Credential Mount</h3>
      <div class="form-grid-2">
        <div class="field-group">
          <label for="cred-name">Credential Name (e.g. oci, aws, custom-certs)</label>
          <input id="cred-name" name="name" placeholder="custom-auth" required pattern="^[a-zA-Z0-9_-]+$">
        </div>
        <div class="field-group">
          <label for="cred-mode">Mount Mode</label>
          <select id="cred-mode" name="mode">
            <option value="ro">ro (Read-Only - Recommended)</option>
            <option value="rw">rw (Read-Write)</option>
          </select>
        </div>
      </div>
      <div class="form-grid-2">
        <div class="field-group">
          <label for="cred-source">Host Source Path (Absolute path on winfodevops01)</label>
          <input id="cred-source" name="source" placeholder="/home/runner/.custom" required>
        </div>
        <div class="field-group">
          <label for="cred-target">Container Target Path (Absolute path in runner)</label>
          <input id="cred-target" name="target" placeholder="/home/runner/.custom" required>
        </div>
      </div>
      <div class="field-group">
        <label for="cred-env">Environment Variables (JSON object, optional)</label>
        <input id="cred-env" name="env" placeholder='{"CUSTOM_CONFIG": "/home/runner/.custom/config"}'>
      </div>
      <div class="form-actions">
        <button class="primary" type="submit">Save Credential Mount</button>
        <span id="credential-msg" class="msg"></span>
      </div>
    </form>
  `;
};

views.cleanup = async () => {
  const data = await api('/api/schedules');
  return `
    <h2>Idle Runner Cleanup & Schedules</h2>
    <p class="muted small">Reclaims finished and idle runner containers on the Docker host.</p>
    
    <div style="display:flex; gap:1rem; align-items:center; margin-bottom:1.5rem;">
      <button id="run-now" class="primary" type="button">🧹 Run Cleanup Now</button>
      <span id="run-now-msg" class="msg"></span>
    </div>

    <form id="schedule-form" class="styled-box">
      <h3>Configure Cleanup Schedule</h3>
      <div class="field-group">
        <label for="sch-name">Schedule Name</label>
        <input id="sch-name" name="name" value="idle-runners" required>
      </div>
      <div class="form-grid-2">
        <div class="field-group">
          <label for="sch-idle">Idle Threshold (seconds)</label>
          <input id="sch-idle" name="idle_threshold_secs" type="number" min="60" max="86400" value="1800">
        </div>
        <div class="field-group">
          <label for="sch-interval">Run Every (seconds)</label>
          <input id="sch-interval" name="interval_secs" type="number" min="60" max="86400" value="900">
        </div>
      </div>
      <div class="form-actions">
        <button class="primary" type="submit">Save Schedule</button>
        <span id="schedule-msg" class="msg"></span>
      </div>
    </form>

    <h2>Active Cleanup Schedules</h2>
    ${table([
      { label: 'Schedule Name', key: 'name' },
      { label: 'Enabled', key: 'enabled', render: (s) => `<span class="pill ${s.enabled ? 'pill-ok' : 'pill-unknown'}">${s.enabled ? 'active' : 'disabled'}</span>` },
      { label: 'Idle Threshold', key: 'idle_threshold_secs', render: (s) => duration(s.idle_threshold_secs) },
      { label: 'Interval', key: 'interval_secs', render: (s) => duration(s.interval_secs) },
      { label: 'Last Run', key: 'last_run_at', render: (s) => when(s.last_run_at) },
      { label: 'Last Result', key: 'last_result' },
    ], data.schedules || [])}

    <h2>Recent Cleanup Executions</h2>
    ${table([
      { label: 'Schedule', key: 'schedule_name' },
      { label: 'Executed At', key: 'started_at', render: (r) => when(r.started_at) },
      { label: 'Containers Removed', key: 'removed_count' },
      { label: 'Status / Failure', key: 'failure', render: (r) => r.failure ? `<span class="pill pill-err">${esc(r.failure)}</span>` : '<span class="pill pill-ok">clean</span>' },
    ], data.runs || [])}
  `;
};

views.audit = async () => {
  const data = await api('/api/audit?limit=100');
  return `
    <h2>Platform Audit Trail</h2>
    <p class="muted small">Comprehensive security and provisioning audit logs. Every runner provisioning records the responsible GitHub user actor.</p>
    ${table([
      { label: 'Timestamp', key: 'created_at', render: (e) => when(e.created_at) },
      { label: 'Actor', key: 'actor', render: (e) => e.actor && e.actor !== 'controller' && e.actor !== 'admin_api' ? `<span class="actor-badge">👤 @${esc(e.actor)}</span>` : `<span class="pill pill-unknown">${esc(e.actor)}</span>` },
      { label: 'Action', key: 'action' },
      { label: 'Target', key: 'target' },
      { label: 'Result', key: 'result', render: (e) => pill(e.result || 'ok') },
      { label: 'Correlation / Exec ID', key: 'correlation_id', render: (e) => e.correlation_id ? `<span class="mono">${esc(e.correlation_id.slice(0, 12))}</span>` : '—' },
      { label: 'Attribution Details', key: 'detail', render: (e) => {
        const d = e.detail || {};
        if (d.workflow || d.repository) {
          return `<span class="small">${esc(d.repository || '')} · ${esc(d.workflow || '')}</span>`;
        }
        return `<span class="muted small">${esc(JSON.stringify(d).slice(0, 40))}…</span>`;
      } },
    ], data.events || [], (e) => `class="clickable" data-audit-row='${esc(JSON.stringify(e))}'`)}
  `;
};

// --- Execution Detail Drawer ---------------------------------------------

async function openExecution(id) {
  const drawer = $('#drawer');
  drawer.hidden = false;
  $('#drawer-title').textContent = `Execution ${id.slice(0, 12)}`;
  $('#drawer-body').innerHTML = '<div class="loading-state"><div class="spinner"></div><p class="muted">Loading execution details&hellip;</p></div>';

  try {
    const [record, logs] = await Promise.all([
      api(`/api/executions/${encodeURIComponent(id)}`),
      api(`/api/executions/${encodeURIComponent(id)}/logs`),
    ]);

    const fields = [
      ['Execution ID', record.execution_id],
      ['State', record.state],
      ['Triggered By Actor', record.actor ? `@${record.actor}` : 'controller'],
      ['Repository', record.repository],
      ['Workflow', record.workflow_name],
      ['Job Name', record.job_name],
      ['GitHub Job ID', record.github_job_id],
      ['GitHub Run ID', record.github_run_id],
      ['Branch / Commit', `${record.head_branch || '—'} @ ${(record.head_sha || '').slice(0, 8) || '—'}`],
      ['Runner Name', record.runner_name],
      ['Runner Group', record.runner_group],
      ['Profile', record.profile],
      ['Container Image', record.image],
      ['Labels', (record.labels || []).join(', ')],
      ['Container ID', record.container_id],
      ['Queued At', when(record.queued_at || record.created_at)],
      ['Started At', when(record.started_at)],
      ['Completed At', when(record.completed_at)],
      ['Duration', duration(record.duration_seconds)],
      ['Failure Reason', record.failure_reason || '—'],
    ];

    const logSections = Object.entries(logs.logs || {})
      .map(([name, content]) => `<h2>${esc(name.toUpperCase())} Log</h2><pre>${esc(content || '(empty)')}</pre>`)
      .join('');

    $('#drawer-body').innerHTML = `
      <dl class="kv">${fields.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${esc(v ?? '—')}</dd>`).join('')}</dl>
      ${logSections}
    `;
  } catch (err) {
    $('#drawer-body').innerHTML = `<p class="msg err">${esc(err.message)}</p>`;
  }
}

function openAuditDetail(eventObj) {
  const drawer = $('#drawer');
  drawer.hidden = false;
  $('#drawer-title').textContent = `Audit: ${eventObj.action}`;
  $('#drawer-body').innerHTML = `
    <h2>Audit Event Attribution</h2>
    <dl class="kv">
      <dt>Event ID</dt><dd>${esc(eventObj.id)}</dd>
      <dt>Timestamp</dt><dd>${when(eventObj.created_at)}</dd>
      <dt>Actor</dt><dd><strong>${esc(eventObj.actor)}</strong></dd>
      <dt>Action</dt><dd>${esc(eventObj.action)}</dd>
      <dt>Target</dt><dd>${esc(eventObj.target || '—')}</dd>
      <dt>Result</dt><dd>${esc(eventObj.result || 'ok')}</dd>
      <dt>Correlation ID</dt><dd class="mono">${esc(eventObj.correlation_id || '—')}</dd>
    </dl>
    <h2>Attribution Metadata</h2>
    <pre>${esc(JSON.stringify(eventObj.detail || {}, null, 2))}</pre>
  `;
}

// --- Users View (Admin Only) --------------------------------------------

views.users = async () => {
  const data = await api('/api/users');
  return `
    <h2>User Management & Access Control</h2>
    <p class="muted small">Create and manage operator accounts with role-based access control (READ, AUDIT, ADMIN). All passwords expire automatically after 1 hour.</p>

    <form id="create-user-form" class="styled-box">
      <h3>Create New Operator Account</h3>
      <div class="form-grid-2">
        <div class="field-group">
          <label for="new-user-username">Username</label>
          <input id="new-user-username" name="username" placeholder="operator_karan" required pattern="^[a-zA-Z0-9_.-]{3,32}$">
        </div>
        <div class="field-group">
          <label for="new-user-email">Email Address</label>
          <input id="new-user-email" name="email" type="email" placeholder="karan@winfosolutions.com" required>
        </div>
      </div>
      <div class="field-group">
        <label for="new-user-role">Assigned Role</label>
        <select id="new-user-role" name="role">
          <option value="read">READ (View Dashboard, Runners, Executions)</option>
          <option value="audit">AUDIT (READ + View Security Audit Trail)</option>
          <option value="admin" selected>ADMIN (Full Control: Users, Capacity, Credentials, Schedules)</option>
        </select>
      </div>
      <div class="form-actions">
        <button class="primary" type="submit">Create User Account</button>
        <span id="create-user-msg" class="msg"></span>
      </div>
    </form>

    <h2>Configured User Accounts</h2>
    ${table([
      { label: 'Username', key: 'username', render: (u) => `<strong>${esc(u.username)}</strong>` },
      { label: 'Email', key: 'email', render: (u) => u.email ? esc(u.email) : '<span class="muted">—</span>' },
      { label: 'Role', key: 'role', render: (u) => `<span class="user-role-badge role-badge-${esc(u.role)}">${esc(u.role)}</span>` },
      { label: 'Status', key: 'is_active', render: (u) => `<span class="pill ${u.is_active ? 'pill-ok' : 'pill-err'}">${u.is_active ? 'active' : 'disabled'}</span>` },
      { label: 'Password Expiry', key: 'password_expires_at', render: (u) => u.password_expires_at ? when(u.password_expires_at) : '<span class="muted">1h default</span>' },
      { label: 'Last Login', key: 'last_login_at', render: (u) => when(u.last_login_at) },
      { label: 'Actions', key: 'actions', render: (u) => `
        <div style="display:flex; gap:0.4rem;">
          <button class="ghost small admin-reset-pwd-btn" data-username="${esc(u.username)}" type="button" title="Send password reset email">Reset Pwd</button>
          <button class="ghost small admin-toggle-user-btn" data-username="${esc(u.username)}" data-active="${u.is_active}" type="button">${u.is_active ? 'Disable' : 'Enable'}</button>
          <button class="ghost small admin-delete-user-btn" data-username="${esc(u.username)}" type="button" style="color:var(--err);" title="Delete user">Delete</button>
        </div>
      ` },
    ], data.users || [])}
  `;
};

// --- Application Shell & Navigation --------------------------------------

let currentView = 'dashboard';
let currentUserRole = 'admin';

async function checkBootstrapState() {
  try {
    const status = await api('/api/auth/bootstrap-status');
    const bootstrapCard = $('#bootstrap-card');
    const signinCard = $('#signin-card');
    if (status && status.needs_bootstrap) {
      if (bootstrapCard) { bootstrapCard.hidden = false; bootstrapCard.style.display = 'block'; }
      if (signinCard) { signinCard.hidden = true; signinCard.style.display = 'none'; }
    } else {
      if (bootstrapCard) { bootstrapCard.hidden = true; bootstrapCard.style.display = 'none'; }
      if (signinCard) { signinCard.hidden = false; signinCard.style.display = 'block'; }
    }
  } catch {
    // If endpoint fails, default to standard sign-in card
    const bootstrapCard = $('#bootstrap-card');
    const signinCard = $('#signin-card');
    if (bootstrapCard) { bootstrapCard.hidden = true; bootstrapCard.style.display = 'none'; }
    if (signinCard) { signinCard.hidden = false; signinCard.style.display = 'block'; }
  }
}

function showLoginView(message = '') {
  // Completely hide and remove app view contents
  const appView = $('#app-view');
  if (appView) {
    appView.hidden = true;
    appView.style.display = 'none';
  }
  const loginView = $('#login-view');
  if (loginView) {
    loginView.hidden = false;
    loginView.style.display = 'flex';
  }
  const msgEl = $('#login-msg');
  if (msgEl) {
    if (message) {
      msgEl.textContent = message;
      msgEl.className = 'msg err';
      msgEl.style.display = 'block';
    } else {
      msgEl.textContent = '';
      msgEl.style.display = 'none';
    }
  }
  checkBootstrapState();
}

function updateNavForRole(role) {
  currentUserRole = role || 'read';
  const roleBadge = $('#current-user-role');
  if (roleBadge) {
    roleBadge.textContent = currentUserRole.toUpperCase();
    roleBadge.className = `user-role-badge role-badge-${currentUserRole}`;
  }

  // Filter tabs by RBAC
  const tabConfig = $('button[data-view="config"]');
  const tabUsers = $('button[data-view="users"]');
  const tabCleanup = $('button[data-view="cleanup"]');
  const tabAudit = $('button[data-view="audit"]');

  if (tabConfig) tabConfig.hidden = currentUserRole !== 'admin';
  if (tabUsers) tabUsers.hidden = currentUserRole !== 'admin';
  if (tabCleanup) tabCleanup.hidden = currentUserRole !== 'admin';
  if (tabAudit) tabAudit.hidden = currentUserRole !== 'admin' && currentUserRole !== 'audit';
}

function showAppView(userRecord = null) {
  const loginView = $('#login-view');
  if (loginView) {
    loginView.hidden = true;
    loginView.style.display = 'none';
  }
  const appView = $('#app-view');
  if (appView) {
    appView.hidden = false;
    appView.style.display = 'flex';
  }

  const username = (userRecord && userRecord.username) || getStoredUser();
  const role = (userRecord && userRecord.role) || 'admin';
  $('#current-user-name').textContent = username;
  updateNavForRole(role);

  // If force_reset is true, immediately require user to change password
  if (userRecord && userRecord.force_reset) {
    showChangePasswordModal(true, 'Temporary password in use. Please set a new password to continue.');
  }

  render(currentView);
  refreshHealth();
}

function showChangePasswordModal(isForced = false, message = '') {
  const modal = $('#change-pwd-modal');
  if (!modal) return;
  modal.hidden = false;
  const desc = $('#change-pwd-desc');
  if (desc && message) desc.textContent = message;
  const closeBtn = $('#change-pwd-close');
  const cancelBtn = $('#change-pwd-cancel');
  if (closeBtn) closeBtn.hidden = isForced;
  if (cancelBtn) cancelBtn.hidden = isForced;
  const msgEl = $('#change-pwd-msg');
  if (msgEl) { msgEl.textContent = ''; msgEl.style.display = 'none'; }
}

async function render(view) {
  // Prevent unauthorized view navigation on frontend
  if (currentUserRole === 'read' && ['config', 'users', 'cleanup', 'audit'].includes(view)) {
    view = 'dashboard';
  } else if (currentUserRole === 'audit' && ['config', 'users', 'cleanup'].includes(view)) {
    view = 'dashboard';
  }

  currentView = view;
  document.querySelectorAll('#tabs button').forEach((b) =>
    b.classList.toggle('active', b.dataset.view === view));
  $('#page-title').textContent = view.toUpperCase();
  $('#main').innerHTML = '<div class="loading-state"><div class="spinner"></div><p class="muted">Loading...</p></div>';

  try {
    if (views[view]) {
      $('#main').innerHTML = await views[view]();
    }
  } catch (err) {
    if (err.status === 401) {
      showLoginView('Your session has expired. Please sign in again.');
      return;
    }
    $('#main').innerHTML = `<p class="msg err">Could not load view: ${esc(err.message)}</p>`;
  }
}

async function refreshHealth() {
  if (!getToken()) return;
  try {
    const health = await api('/healthz');
    const chipCtrl = $('#health-controller');
    if (chipCtrl) {
      chipCtrl.textContent = `Controller: ${health.status}`;
      chipCtrl.className = `status-chip ${health.status === 'ok' ? 'ok' : 'err'}`;
    }

    const chipDocker = $('#health-docker');
    if (chipDocker) {
      const dockerOk = health.docker && health.docker.available;
      chipDocker.textContent = `Docker: ${dockerOk ? 'ok' : 'offline'}`;
      chipDocker.className = `status-chip ${dockerOk ? 'ok' : 'err'}`;
    }

    const versionEl = $('#version');
    if (versionEl) {
      versionEl.textContent = `v${health.version || 'dev'} · ${(health.git_sha || '').slice(0, 8)}`;
    }
  } catch {
    const chipCtrl = $('#health-controller');
    if (chipCtrl) chipCtrl.className = 'status-chip err';
  }
}

async function checkAuthSession() {
  if (!getToken()) {
    showLoginView();
    return;
  }
  try {
    const res = await api('/api/auth/session');
    if (res && res.authenticated) {
      showAppView(res);
    } else {
      setToken('');
      showLoginView();
    }
  } catch {
    setToken('');
    showLoginView();
  }
}

// --- Event Listeners -----------------------------------------------------

document.addEventListener('click', async (event) => {
  // Navigation tabs
  const tab = event.target.closest('#tabs button');
  if (tab) return render(tab.dataset.view);

  // Execution row click
  const execRow = event.target.closest('tr[data-execution]');
  if (execRow) return openExecution(execRow.dataset.execution);

  // Audit row click
  const auditRow = event.target.closest('tr[data-audit-row]');
  if (auditRow) {
    try {
      const obj = JSON.parse(auditRow.dataset.auditRow);
      return openAuditDetail(obj);
    } catch {}
  }

  // State filter in Executions
  if (event.target.classList.contains('filter-state-btn')) {
    execFilterState = event.target.dataset.state;
    return render('executions');
  }

  // Drawer close
  if (event.target.id === 'drawer-close') { $('#drawer').hidden = true; return; }

  // Forgot password triggers
  if (event.target.id === 'forgot-password-trigger') {
    $('#forgot-modal').hidden = false;
    $('#forgot-msg').textContent = '';
    return;
  }
  if (event.target.id === 'forgot-modal-close' || event.target.id === 'forgot-cancel') {
    $('#forgot-modal').hidden = true;
    return;
  }

  // Refresh button
  if (event.target.id === 'refresh-btn') {
    refreshHealth();
    return render(currentView);
  }

  // Logout button
  if (event.target.id === 'logout-btn') {
    try { await api('/api/auth/logout', { method: 'POST' }); } catch {}
    setToken('');
    showLoginView('You have been signed out.');
    return;
  }

  // Run cleanup now
  if (event.target.id === 'run-now') {
    const msg = $('#run-now-msg');
    msg.className = 'msg';
    msg.textContent = 'Running cleanup…';
    msg.style.display = 'block';
    try {
      const res = await api('/api/cleanup/run', { method: 'POST', body: JSON.stringify({ idle_threshold_secs: 1800 }) });
      msg.className = 'msg ok';
      msg.textContent = `Cleaned up: ${res.idle_removed || 0} idle, ${res.orphans_removed || 0} orphans, ${res.exited_removed || 0} exited.`;
      setTimeout(() => render('cleanup'), 1200);
    } catch (err) {
      msg.className = 'msg err';
      msg.textContent = err.message;
    }
    return;
  }

  // Edit group capacity button
  const editCapBtn = event.target.closest('.edit-group-cap');
  if (editCapBtn) {
    $('#cap-scope').value = editCapBtn.dataset.group;
    $('#cap-max').value = editCapBtn.dataset.max;
    $('#cap-max').focus();
    return;
  }

  // Delete group capacity override button
  const delCapBtn = event.target.closest('.delete-group-cap');
  if (delCapBtn) {
    const scope = delCapBtn.dataset.group;
    if (confirm(`Reset limit for group "${scope}" back to defaults?`)) {
      try {
        await api(`/api/capacity/${encodeURIComponent(scope)}`, { method: 'DELETE' });
        render('config');
      } catch (err) {
        alert(err.message);
      }
    }
    return;
  }

  // Delete credential button
  const delCredBtn = event.target.closest('.delete-cred-btn');
  if (delCredBtn) {
    const name = delCredBtn.dataset.name;
    if (confirm(`Delete database credential configuration for "${name}"?`)) {
      try {
        await api(`/api/credentials/${encodeURIComponent(name)}`, { method: 'DELETE' });
        render('config');
      } catch (err) {
        alert(err.message);
      }
    }
    return;
  }

  // Admin user action buttons
  const resetUserBtn = event.target.closest('.admin-reset-pwd-btn');
  if (resetUserBtn) {
    const username = resetUserBtn.dataset.username;
    if (confirm(`Send a temporary password reset email to user "${username}"?`)) {
      try {
        const res = await api(`/api/users/${encodeURIComponent(username)}/reset-password`, { method: 'POST' });
        alert(res.email_sent ? `Password reset email dispatched to ${username}.` : `Password reset generated for ${username} (SMTP not configured).`);
        render('users');
      } catch (err) {
        alert(err.message);
      }
    }
    return;
  }

  const toggleUserBtn = event.target.closest('.admin-toggle-user-btn');
  if (toggleUserBtn) {
    const username = toggleUserBtn.dataset.username;
    const currentlyActive = toggleUserBtn.dataset.active === 'true';
    try {
      await api(`/api/users/${encodeURIComponent(username)}`, {
        method: 'PUT',
        body: JSON.stringify({ is_active: !currentlyActive }),
      });
      render('users');
    } catch (err) {
      alert(err.message);
    }
    return;
  }

  const deleteUserBtn = event.target.closest('.admin-delete-user-btn');
  if (deleteUserBtn) {
    const username = deleteUserBtn.dataset.username;
    if (confirm(`Permanently delete operator account "${username}"?`)) {
      try {
        await api(`/api/users/${encodeURIComponent(username)}`, { method: 'DELETE' });
        render('users');
      } catch (err) {
        alert(err.message);
      }
    }
    return;
  }
});

document.addEventListener('submit', async (event) => {
  event.preventDefault();

  // Bootstrap initial admin form submit
  if (event.target.id === 'bootstrap-form') {
    const msg = $('#bootstrap-msg');
    msg.className = 'msg';
    msg.textContent = 'Creating administrator account…';
    msg.style.display = 'block';

    const username = $('#bootstrap-username').value.trim();
    const email = $('#bootstrap-email').value.trim();
    const password = $('#bootstrap-password').value.trim();

    try {
      const res = await api('/api/auth/bootstrap', {
        method: 'POST',
        body: JSON.stringify({ username, email, password }),
      });
      setToken(res.token, res.username);
      showAppView(res);
    } catch (err) {
      msg.className = 'msg err';
      msg.textContent = err.message || 'Failed to bootstrap admin account.';
    }
    return;
  }

  // Login form submit
  if (event.target.id === 'login-form') {
    const msg = $('#login-msg');
    msg.className = 'msg';
    msg.textContent = 'Signing in…';
    msg.style.display = 'block';

    const username = $('#login-username').value.trim();
    const password = $('#login-password').value.trim();

    try {
      const res = await api('/api/auth/login', {
        method: 'POST',
        body: JSON.stringify({ username, password }),
      });
      setToken(res.token, res.username);
      showAppView(res);
    } catch (err) {
      msg.className = 'msg err';
      msg.textContent = err.message || 'Invalid username or password.';
    }
    return;
  }

  // Create user form submit
  if (event.target.id === 'create-user-form') {
    const msg = $('#create-user-msg');
    msg.className = 'msg';
    msg.textContent = 'Creating user account…';
    msg.style.display = 'block';

    const username = $('#new-user-username').value.trim();
    const email = $('#new-user-email').value.trim();
    const role = $('#new-user-role').value;

    try {
      const res = await api('/api/users', {
        method: 'POST',
        body: JSON.stringify({ username, email, role }),
      });
      msg.className = 'msg ok';
      msg.textContent = res.email_sent ? `User "${username}" created and credentials emailed.` : `User "${username}" created.`;
      setTimeout(() => render('users'), 1000);
    } catch (err) {
      msg.className = 'msg err';
      msg.textContent = err.message;
    }
    return;
  }

  // Forgot password form submit
  if (event.target.id === 'forgot-form') {
    const msg = $('#forgot-msg');
    msg.className = 'msg';
    msg.textContent = 'Requesting reset code…';
    msg.style.display = 'block';

    const email = $('#forgot-email').value.trim();
    try {
      const res = await api('/api/auth/forgot-password', {
        method: 'POST',
        body: JSON.stringify({ email }),
      });
      msg.className = 'msg ok';
      msg.textContent = res.message || 'Reset code dispatched.';
    } catch (err) {
      msg.className = 'msg err';
      msg.textContent = err.message;
    }
    return;
  }

  // Reset confirmation form submit
  if (event.target.id === 'reset-confirm-form') {
    const msg = $('#reset-confirm-msg');
    msg.className = 'msg';
    msg.textContent = 'Validating and updating password…';
    msg.style.display = 'block';

    const token = $('#confirm-token').value.trim();
    const new_password = $('#confirm-new-pwd').value.trim();
    try {
      const res = await api('/api/auth/reset-password-confirm', {
        method: 'POST',
        body: JSON.stringify({ token, new_password }),
      });
      msg.className = 'msg ok';
      msg.textContent = res.message || 'Password updated successfully. You may now sign in.';
      setTimeout(() => {
        $('#forgot-modal').hidden = true;
        showLoginView('Password updated successfully. Please sign in with your new password.');
      }, 1200);
    } catch (err) {
      msg.className = 'msg err';
      msg.textContent = err.message;
    }
    return;
  }

  // Global capacity form submit
  if (event.target.id === 'global-capacity-form') {
    const msg = $('#capacity-msg');
    msg.className = 'msg';
    msg.textContent = 'Saving limit…';
    msg.style.display = 'block';

    const scope = $('#cap-scope').value.trim();
    const max_runners = Number($('#cap-max').value);

    try {
      await api('/api/capacity', {
        method: 'PUT',
        body: JSON.stringify({ scope, min_runners: 0, max_runners }),
      });
      msg.className = 'msg ok';
      msg.textContent = `Limit for "${scope}" updated to ${max_runners}.`;
      setTimeout(() => render('config'), 800);
    } catch (err) {
      msg.className = 'msg err';
      msg.textContent = err.message;
    }
    return;
  }

  // Credential form submit
  if (event.target.id === 'credential-form') {
    const msg = $('#credential-msg');
    msg.className = 'msg';
    msg.textContent = 'Saving credential mount…';
    msg.style.display = 'block';

    const name = $('#cred-name').value.trim();
    const source = $('#cred-source').value.trim();
    const target = $('#cred-target').value.trim();
    const mode = $('#cred-mode').value;
    let envObj = {};
    const rawEnv = $('#cred-env').value.trim();
    if (rawEnv) {
      try { envObj = JSON.parse(rawEnv); }
      catch {
        msg.className = 'msg err';
        msg.textContent = 'Environment variables must be a valid JSON object.';
        return;
      }
    }

    try {
      await api('/api/credentials', {
        method: 'PUT',
        body: JSON.stringify({ name, source, target, mode, env: envObj, is_active: true }),
      });
      msg.className = 'msg ok';
      msg.textContent = `Credential "${name}" saved.`;
      setTimeout(() => render('config'), 800);
    } catch (err) {
      msg.className = 'msg err';
      msg.textContent = err.message;
    }
    return;
  }

  // Schedule form submit
  if (event.target.id === 'schedule-form') {
    const msg = $('#schedule-msg');
    msg.className = 'msg';
    msg.textContent = 'Saving schedule…';
    msg.style.display = 'block';

    const name = $('#sch-name').value.trim();
    const idle_threshold_secs = Number($('#sch-idle').value);
    const interval_secs = Number($('#sch-interval').value);

    try {
      await api('/api/schedules', {
        method: 'PUT',
        body: JSON.stringify({ name, enabled: true, idle_threshold_secs, interval_secs }),
      });
      msg.className = 'msg ok';
      msg.textContent = 'Schedule saved.';
      setTimeout(() => render('cleanup'), 800);
    } catch (err) {
      msg.className = 'msg err';
      msg.textContent = err.message;
    }
    return;
  }

  // Change password form submit
  if (event.target.id === 'change-pwd-form') {
    const msg = $('#change-pwd-msg');
    msg.className = 'msg';
    msg.textContent = 'Updating password…';
    msg.style.display = 'block';

    const current_password = $('#change-current-pwd').value.trim();
    const new_password = $('#change-new-pwd').value.trim();

    try {
      const res = await api('/api/auth/change-password', {
        method: 'POST',
        body: JSON.stringify({ current_password, new_password }),
      });
      msg.className = 'msg ok';
      msg.textContent = res.message || 'Password changed successfully.';
      setTimeout(() => {
        $('#change-pwd-modal').hidden = true;
      }, 1000);
    } catch (err) {
      msg.className = 'msg err';
      msg.textContent = err.message || 'Failed to update password.';
    }
    return;
  }
});

document.addEventListener('click', (event) => {
  if (event.target.id === 'change-pwd-close' || event.target.id === 'change-pwd-cancel') {
    $('#change-pwd-modal').hidden = true;
  }
  if (event.target.id === 'forgot-password-trigger') {
    $('#forgot-modal').hidden = false;
  }
  if (event.target.id === 'forgot-modal-close' || event.target.id === 'forgot-cancel') {
    $('#forgot-modal').hidden = true;
  }
});

document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') {
    $('#drawer').hidden = true;
    $('#forgot-modal').hidden = true;
    if ($('#change-pwd-close') && !$('#change-pwd-close').hidden) {
      $('#change-pwd-modal').hidden = true;
    }
  }
});

// Initialization
checkAuthSession();
setInterval(refreshHealth, 15000);
setInterval(() => {
  if (getToken() && (currentView === 'dashboard' || currentView === 'runners')) {
    render(currentView);
  }
}, 15000);
