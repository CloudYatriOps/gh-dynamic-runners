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

let runnerFilterQuery = '';
let configActiveTab = 'profiles';
let credInputMode = 'upload';

views.dashboard = async () => {
  const [data, status, execData] = await Promise.all([
    api('/api/dashboard'),
    api('/api/status'),
    api('/api/executions?limit=5'),
  ]);

  const activeCount = (data.runners || []).filter((r) => r.status === 'running').length;
  const maxTotal = (status.config && status.config.max_runners_total) || 10;
  const cards = [
    ['Active Runners', activeCount, '⚡'],
    ['Running Jobs', data.running || 0, '▶️'],
    ['Queued Jobs', data.queued || 0, '⏳'],
    ['Completed (24h)', data.completed || 0, '✓'],
    ['Failed (24h)', data.failed || 0, '✗'],
    ['Capacity Usage', `${activeCount} / ${maxTotal}`, '📊'],
  ];

  const dep = (name, ok, detail) =>
    `<dt>${esc(name)}</dt><dd><span class="pill ${ok ? 'pill-ok' : 'pill-err'}">${ok ? 'Operational' : 'Unavailable'}</span> ${esc(detail || '')}</dd>`;

  return `
    <div class="cards">
      ${cards.map(([k, n, icon]) => `
        <div class="card">
          <div style="display:flex; justify-content:space-between; align-items:center;">
            <span style="font-size:1.2rem;">${icon}</span>
            <div class="n">${esc(n ?? 0)}</div>
          </div>
          <div class="k">${esc(k)}</div>
        </div>
      `).join('')}
    </div>

    <div style="display:flex; justify-content:space-between; align-items:center; margin-top:1.5rem;">
      <h2>Active Ephemeral Runners</h2>
      <button type="button" class="ghost btn-sm" id="dash-view-runners-btn">View All Runners →</button>
    </div>
    ${table([
      { label: 'Runner Name', key: 'name', render: (r) => `<span class="mono"><strong>${esc(r.name)}</strong></span>` },
      { label: 'Requester', key: 'actor', render: (r) => r.actor ? `<span class="actor-badge">👤 @${esc(r.actor)}</span>` : '<span class="muted">—</span>' },
      { label: 'Runner Group', key: 'group', render: (r) => `<span class="pill pill-run">${esc(r.group || 'default')}</span>` },
      { label: 'Requested Tags', key: 'labels', render: (r) => (r.labels && r.labels.length) ? r.labels.map((l) => `<span class="tag-pill">${esc(l)}</span>`).join(' ') : '<span class="tag-pill">winfo-runner</span>' },
      { label: 'Status', key: 'status', render: (r) => pill(r.status) },
      { label: 'Job / Repository', key: 'repository', render: (r) => r.repository ? `${esc(r.repository)} ${r.job_name ? `<span class="muted">(${esc(r.job_name)})</span>` : ''}` : '<span class="muted">—</span>' },
      { label: 'Created', key: 'created_at', render: (r) => r.created_at ? when(Number(r.created_at) * 1000) : '—' },
    ], (data.runners || []).slice(0, 8), (r) => r.execution_id ? `class="clickable" data-execution="${esc(r.execution_id)}"` : '')}

    <h2>Recent Job Executions</h2>
    ${table([
      { label: 'Execution ID', key: 'execution_id', render: (r) => `<span class="mono">${esc((r.execution_id || '').slice(0, 12))}</span>` },
      { label: 'State', key: 'state', render: (r) => pill(r.state) },
      { label: 'Requester', key: 'actor', render: (r) => r.actor ? `@${esc(r.actor)}` : '<span class="muted">—</span>' },
      { label: 'Repository', key: 'repository' },
      { label: 'Workflow', key: 'workflow_name' },
      { label: 'Group', key: 'runner_group' },
      { label: 'Created', key: 'created_at', render: (r) => when(r.created_at) },
      { label: 'Duration', key: 'duration_seconds', render: (r) => duration(r.duration_seconds) },
    ], (execData.executions || []).slice(0, 5), (r) => `class="clickable" data-execution="${esc(r.execution_id)}"`)}

    <h2>Platform Health & Dependencies</h2>
    <dl class="kv">
      ${dep('GitHub App Authentication', status.github_app && status.github_app.connected, status.github_app && status.github_app.error)}
      ${dep('PostgreSQL Database', status.database && status.database.connected, `schema v${status.database && status.database.schema_version}`)}
      ${dep('Docker Engine Host', status.docker && status.docker.available, '')}
      ${dep('Runner Catalog Model', status.config && status.config.loaded, status.config && status.config.error)}
      <dt>Dynamic Runner Tag</dt><dd><span class="tag-pill">${esc(status.config && status.config.dynamic_label)}</span></dd>
      <dt>Default Runner Group</dt><dd><strong>${esc((status.config && status.config.default_group) || 'winfo-rg')}</strong></dd>
      <dt>Effective Total Max Capacity</dt><dd><strong>${esc(status.config && status.config.max_runners_total)}</strong> runners</dd>
    </dl>
  `;
};

views.runners = async () => {
  const data = await api('/api/runners');
  if (!data.available) return '<p class="muted">Docker daemon is unavailable, so live runners cannot be listed.</p>';

  const allRunners = data.runners || [];
  const filtered = allRunners.filter((r) => {
    if (!runnerFilterQuery) return true;
    const q = runnerFilterQuery.toLowerCase();
    return (
      (r.name || '').toLowerCase().includes(q) ||
      (r.actor || '').toLowerCase().includes(q) ||
      (r.group || '').toLowerCase().includes(q) ||
      (r.status || '').toLowerCase().includes(q) ||
      (r.repository || '').toLowerCase().includes(q) ||
      (r.labels || []).some((l) => l.toLowerCase().includes(q))
    );
  });

  return `
    <div class="table-toolbar">
      <div>
        <h2>Active Ephemeral Runners</h2>
        <p class="muted small">Live ephemeral runner containers dynamically provisioned on winfodevops01.</p>
      </div>
      <input type="search" id="runner-search-filter" class="table-search" placeholder="Filter runners by name, user, group, tags…" value="${esc(runnerFilterQuery)}">
    </div>

    ${table([
      { label: 'Runner Name', key: 'name', render: (r) => `<span class="mono"><strong>${esc(r.name)}</strong></span>` },
      { label: 'GitHub User', key: 'actor', render: (r) => r.actor ? `<span class="actor-badge">👤 @${esc(r.actor)}</span>` : '<span class="muted">—</span>' },
      { label: 'Runner Group', key: 'group', render: (r) => `<span class="pill pill-run">${esc(r.group || 'winfo-rg')}</span>` },
      { label: 'Requested Tags', key: 'labels', render: (r) => (r.labels && r.labels.length) ? r.labels.map((l) => `<span class="tag-pill">${esc(l)}</span>`).join(' ') : '<span class="tag-pill">winfo-runner</span>' },
      { label: 'Status', key: 'status', render: (r) => pill(r.status) },
      { label: 'Repository / Job', key: 'repository', render: (r) => r.repository ? `${esc(r.repository)} ${r.job_name ? `<span class="muted">(${esc(r.job_name)})</span>` : ''}` : '<span class="muted">—</span>' },
      { label: 'Created', key: 'created_at', render: (r) => r.created_at ? when(Number(r.created_at) * 1000) : '—' },
      { label: 'Duration', key: 'created_at', render: (r) => r.created_at ? duration(Math.max(0, Math.floor((Date.now() / 1000) - Number(r.created_at)))) : '—' },
    ], filtered, (r) => r.execution_id ? `class="clickable" data-execution="${esc(r.execution_id)}"` : '')}
  `;
};

views.executions = async () => {
  const url = execFilterState ? `/api/executions?limit=100&state=${encodeURIComponent(execFilterState)}` : '/api/executions?limit=100';
  const data = await api(url);
  const executions = data.executions || [];

  const filterStates = ['', 'running', 'provisioning', 'completed', 'failed'];

  return `
    <div class="table-toolbar">
      <div>
        <h2>Workflow Job Executions</h2>
        <p class="muted small">Complete execution history, routing decisions, and container logs.</p>
      </div>
      <div class="filter-btn-group">
        ${filterStates.map((st) => `
          <button type="button" class="filter-state-btn ${execFilterState === st ? 'active' : ''}" data-state="${esc(st)}">
            ${st ? st.charAt(0).toUpperCase() + st.slice(1) : 'All Executions'}
          </button>
        `).join('')}
      </div>
    </div>

    ${table([
      { label: 'Execution ID', key: 'execution_id', render: (r) => `<span class="mono">${esc((r.execution_id || '').slice(0, 12))}</span>` },
      { label: 'State', key: 'state', render: (r) => pill(r.state) },
      { label: 'Requester', key: 'actor', render: (r) => r.actor ? `<span class="actor-badge">👤 @${esc(r.actor)}</span>` : '<span class="muted">—</span>' },
      { label: 'Repository', key: 'repository' },
      { label: 'Workflow', key: 'workflow_name' },
      { label: 'Job Name', key: 'job_name' },
      { label: 'Runner Group', key: 'runner_group', render: (r) => `<span class="pill pill-run">${esc(r.runner_group || 'winfo-rg')}</span>` },
      { label: 'Runner Name', key: 'runner_name', render: (r) => r.runner_name ? `<span class="mono small">${esc(r.runner_name)}</span>` : '<span class="muted">—</span>' },
      { label: 'Created', key: 'created_at', render: (r) => when(r.created_at) },
      { label: 'Duration', key: 'duration_seconds', render: (r) => duration(r.duration_seconds) },
    ], executions, (r) => `class="clickable" data-execution="${esc(r.execution_id)}"`)}
  `;
};

views.config = async () => {
  const [cfg, credsData, profilesData] = await Promise.all([
    api('/api/config'),
    api('/api/credentials'),
    api('/api/profiles'),
  ]);

  const isAdmin = currentUserRole === 'admin';
  const profilesList = (profilesData && profilesData.profiles) || cfg.profiles || [];

  // Tab Navigation
  const navTabs = `
    <div class="subnav-tabs">
      <button type="button" class="${configActiveTab === 'profiles' ? 'active' : ''}" data-config-tab="profiles">Runner Profiles & Tags</button>
      <button type="button" class="${configActiveTab === 'groups' ? 'active' : ''}" data-config-tab="groups">Runner Groups & Limits</button>
      <button type="button" class="${configActiveTab === 'credentials' ? 'active' : ''}" data-config-tab="credentials">Runner Credentials & Mounts</button>
    </div>
  `;

  if (configActiveTab === 'profiles') {
    const profilesTable = table([
      { label: 'Profile Name', key: 'name', render: (p) => `<strong>${esc(p.name)}</strong>` },
      { label: 'Status', key: 'is_active', render: (p) => `<span class="pill ${p.is_active !== false ? 'pill-ok' : 'pill-warn'}">${p.is_active !== false ? 'Active' : 'Disabled'}</span>` },
      { label: 'Target Runner Group', key: 'runner_group', render: (p) => `<span class="pill pill-run">${esc(p.runner_group || 'winfo-rg')}</span>` },
      { label: 'Workflow Tags', key: 'runner_tags', render: (p) => (p.runner_tags && p.runner_tags.length) ? p.runner_tags.map((t) => `<span class="tag-pill">${esc(t)}</span>`).join(' ') : '<span class="tag-pill">winfo-runner</span>' },
      { label: 'Container Image', key: 'image', render: (p) => `<span class="mono">${esc(p.image)}</span>` },
      { label: 'Resources', key: 'cpu_limit', render: (p) => `${p.cpu_limit} CPU · ${esc(p.memory_limit || '2g')}` },
      { label: 'Required Credentials', key: 'required_credentials', render: (p) => (p.required_credentials && p.required_credentials.length) ? p.required_credentials.join(', ') : '<span class="muted">none</span>' },
      { label: 'Actions', key: 'name', render: (p) => isAdmin ? `
        <div style="display:flex; gap:0.4rem;">
          <button type="button" class="ghost btn-sm edit-profile-btn" data-name="${esc(p.name)}" data-group="${esc(p.runner_group || 'winfo-rg')}" data-tags="${esc((p.runner_tags || []).join(', '))}" data-image="${esc(p.image)}" data-cpu="${esc(p.cpu_limit)}" data-mem="${esc(p.memory_limit)}" data-creds="${esc((p.required_credentials || []).join(', '))}" data-active="${p.is_active !== false}">Edit</button>
          <button type="button" class="ghost btn-sm toggle-profile-btn" data-name="${esc(p.name)}" data-active="${p.is_active !== false}">${p.is_active !== false ? 'Disable' : 'Enable'}</button>
          ${p.name !== 'base' ? `<button type="button" class="danger btn-sm delete-profile-btn" data-name="${esc(p.name)}">Delete</button>` : ''}
        </div>
      ` : '<span class="muted small">Read-only</span>' },
    ], profilesList);

    const profileForm = isAdmin ? `
      <form id="profile-form" class="styled-box" style="margin-top:2rem;">
        <h3 id="profile-form-title">Add / Update Runner Profile</h3>
        <p class="muted small">Profiles configure runner images, resource limits, target runner groups, and workflow self-hosted tags.</p>
        <div class="form-grid-2">
          <div class="field-group">
            <label for="prof-name">Profile Name (e.g. oci-runner, k8s-builder)</label>
            <input id="prof-name" name="name" placeholder="oci-runner" required pattern="^[a-zA-Z0-9_-]+$">
          </div>
          <div class="field-group">
            <label for="prof-group">Target Runner Group (e.g. winfo-rg)</label>
            <input id="prof-group" name="runner_group" value="winfo-rg" required>
          </div>
        </div>
        <div class="form-grid-2">
          <div class="field-group">
            <label for="prof-tags">Workflow Runner Tags (comma-separated, e.g. winfo-runner, oci, terraform)</label>
            <input id="prof-tags" name="runner_tags" placeholder="winfo-runner, oci, terraform" required>
          </div>
          <div class="field-group">
            <label for="prof-image">Container Image</label>
            <input id="prof-image" name="image" value="ghcr.io/winfosolutions/runner-base:latest" required>
          </div>
        </div>
        <div class="form-grid-2">
          <div class="field-group">
            <label for="prof-cpu">CPU Limit (cores)</label>
            <input id="prof-cpu" name="cpu_limit" type="number" step="0.25" min="0.25" max="32" value="1.0" required>
          </div>
          <div class="field-group">
            <label for="prof-mem">Memory Limit (e.g. 2g, 4g, 8g)</label>
            <input id="prof-mem" name="memory_limit" value="2g" required pattern="^[0-9]+[mMgG]$">
          </div>
        </div>
        <div class="field-group">
          <label for="prof-creds">Required Credentials (comma-separated names e.g. oci, aws)</label>
          <input id="prof-creds" name="required_credentials" placeholder="oci">
        </div>
        <div class="field-group">
          <label class="radio-label">
            <input type="checkbox" id="prof-active" name="is_active" checked>
            Enable Runner Profile & Tags for Workflows
          </label>
        </div>
        <div class="form-actions">
          <button class="primary" type="submit">Save Runner Profile</button>
          <button class="ghost" type="button" id="prof-reset-btn">Clear</button>
          <span id="profile-msg" class="msg"></span>
        </div>
      </form>
    ` : '';

    return `
      ${navTabs}
      <h2>Runner Profiles & Tag Catalogs</h2>
      <p class="muted small">Define runner configurations and map standard workflow tags to runner groups.</p>
      ${profilesTable}
      ${profileForm}
    `;
  }

  if (configActiveTab === 'groups') {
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
      { label: 'Runner Group', key: 'group', render: (r) => `<strong>${esc(r.group)}</strong>` },
      { label: 'Assigned Profile', key: 'profile', render: (r) => `<span class="pill pill-unknown">${esc(r.profile)}</span>` },
      { label: 'Effective Max Runners', key: 'effective_max', render: (r) => `<strong>${esc(r.effective_max)}</strong> ${r.is_overridden ? '<span class="pill pill-warn">Override</span>' : '<span class="pill pill-ok">Configured</span>'}` },
      { label: 'Actions', key: 'group', render: (r) => isAdmin ? `
        <button type="button" class="ghost btn-sm edit-group-cap" data-group="${esc(r.group)}" data-max="${esc(r.effective_max)}">Edit Limit</button>
        ${r.is_overridden ? `<button type="button" class="danger btn-sm delete-group-cap" data-group="${esc(r.group)}">Reset to Default</button>` : ''}
      ` : '<span class="muted small">Read-only</span>' },
    ], groupsRows);

    return `
      ${navTabs}
      <h2>Runner Groups & Capacity Limits</h2>
      <p class="muted small">Manage runner groups and concurrency limits. Concurrency limits are strictly enforced during provisioning.</p>
      
      <div class="cards" style="margin-bottom:1.5rem;">
        <div class="card">
          <div class="n">${esc(cfg.effective_max_runners_total)}</div>
          <div class="k">Global Concurrency Ceiling</div>
          ${isAdmin ? `<button type="button" class="ghost btn-sm" id="edit-global-cap-btn" data-current="${esc(cfg.effective_max_runners_total)}" style="margin-top:0.5rem;">Edit Global Limit</button>` : ''}
        </div>
        <div class="card">
          <div class="n">${esc(cfg.defaults.max_runners)}</div>
          <div class="k">Default Per-Group Max</div>
        </div>
      </div>

      <h2>Configured Runner Groups</h2>
      ${groupsTable}
    `;
  }

  if (configActiveTab === 'credentials') {
    const credsTable = table([
      { label: 'Credential Name', key: 'name', render: (c) => `<strong>${esc(c.name)}</strong>` },
      { label: 'Container Mount Target', key: 'target', render: (c) => `<span class="mono">${esc(c.target)}</span>` },
      { label: 'Mode', key: 'mode', render: (c) => `<span class="pill pill-unknown">${esc(c.mode)}</span>` },
      { label: 'Source Type', key: 'has_content', render: (c) => c.has_content ? `<span class="pill pill-ok">Stored Secret (${esc(c.file_name || 'custom')})</span>` : `<span class="mono small">${esc(c.source || 'Host Mount')}</span>` },
      { label: 'Host Availability', key: 'available', render: (c) => `<span class="pill ${c.available ? 'pill-ok' : 'pill-err'}">${c.available ? 'Available' : 'Missing'}</span>` },
      { label: 'Actions', key: 'name', render: (c) => isAdmin ? `
        <div style="display:flex; gap:0.4rem;">
          <button type="button" class="ghost btn-sm edit-cred-btn" data-name="${esc(c.name)}" data-target="${esc(c.target)}" data-mode="${esc(c.mode)}" data-source="${esc(c.source || '')}" data-has-content="${!!c.has_content}" data-env='${esc(JSON.stringify(c.env || {}))}'>Edit / Replace</button>
          ${c.origin === 'database' ? `<button type="button" class="danger btn-sm delete-cred-btn" data-name="${esc(c.name)}">Delete</button>` : ''}
        </div>
      ` : '<span class="muted small">Read-only</span>' },
    ], credsData.credentials || []);

    const credForm = isAdmin ? `
      <form id="credential-form" class="styled-box" style="margin-top:2rem;">
        <h3 id="cred-form-title">Add / Update Runner Credential Mount</h3>
        <p class="muted small">Configure secrets, configuration files, and volume mounts into ephemeral runners. Secret contents are encrypted and never shown in the UI.</p>
        <div class="form-grid-2">
          <div class="field-group">
            <label for="cred-name">Credential Name (e.g. oci, aws, kube, custom-certs)</label>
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
        <div class="field-group">
          <label for="cred-target">Container Target Path (Absolute path in runner, e.g. /home/runner/.oci)</label>
          <input id="cred-target" name="target" placeholder="/home/runner/.oci" required pattern="^/.*$">
        </div>
        
        <div class="field-group">
          <label>Secret & Mount Input Method</label>
          <div style="display:flex; gap:1rem; margin-bottom:0.5rem; flex-wrap:wrap;">
            <label style="display:flex; align-items:center; gap:0.4rem; cursor:pointer;">
              <input type="radio" name="cred-mode-select" value="upload" ${credInputMode === 'upload' ? 'checked' : ''} id="cred-mode-upload">
              Upload File (Max 2 MB)
            </label>
            <label style="display:flex; align-items:center; gap:0.4rem; cursor:pointer;">
              <input type="radio" name="cred-mode-select" value="paste" ${credInputMode === 'paste' ? 'checked' : ''} id="cred-mode-paste">
              Paste Content
            </label>
            <label style="display:flex; align-items:center; gap:0.4rem; cursor:pointer;">
              <input type="radio" name="cred-mode-select" value="path" ${credInputMode === 'path' ? 'checked' : ''} id="cred-mode-path">
              Remote Server Path (Host File or Directory)
            </label>
          </div>
          <div id="cred-upload-section" ${credInputMode === 'upload' ? '' : 'hidden'}>
            <input type="file" id="cred-file-input" accept=".pem,.key,.pub,.crt,.cert,.json,.yaml,.yml,.conf,.config,.cfg,.ini,.env,.txt">
            <p class="muted small" style="margin-top:0.25rem;">Supported formats: .pem, .key, .json, .yaml, .conf, .config, .ini, .env, id_rsa, kubeconfig. Max size: 2 MB.</p>
          </div>
          <div id="cred-paste-section" ${credInputMode === 'paste' ? '' : 'hidden'}>
            <textarea id="cred-paste-content" rows="6" placeholder="Paste PEM private key, JSON configuration, or YAML content here..."></textarea>
            <p class="muted small" style="margin-top:0.25rem;">Secret contents are stored securely and never visible in GET APIs or UI.</p>
          </div>
          <div id="cred-path-section" ${credInputMode === 'path' ? '' : 'hidden'}>
            <input id="cred-source-path" name="source_path" placeholder="/home/runner/.oci or ${'${HOST_HOME}'}/.oci">
            <p class="muted small" style="margin-top:0.25rem;">Direct host filesystem path to mount into the runner container.</p>
          </div>
        </div>

        <div class="field-group">
          <label for="cred-env">Environment Variables (JSON object, optional)</label>
          <input id="cred-env" name="env" placeholder='{"OCI_CONFIG_FILE": "/home/runner/.oci/config"}'>
        </div>
        <div class="form-actions">
          <button class="primary" type="submit">Save Credential Mount</button>
          <button class="ghost" type="button" id="cred-reset-btn">Clear</button>
          <span id="credential-msg" class="msg"></span>
        </div>
      </form>
    ` : '';

    return `
      ${navTabs}
      <h2>Runner Credentials & Secret Mounts</h2>
      <p class="muted small">Host secrets and configuration files securely mounted into ephemeral runners.</p>
      ${credsTable}
      ${credForm}
    `;
  }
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

function showLimitModal(scope, currentMax = 5) {
  const modal = $('#limit-modal');
  if (!modal) return;
  modal.hidden = false;
  $('#limit-modal-scope').value = scope;
  $('#limit-modal-max').value = currentMax;
  $('#limit-modal-title').textContent = scope === 'global' ? 'Edit Global Concurrency Limit' : `Edit Limit for Group: ${scope}`;
  $('#limit-modal-desc').textContent = scope === 'global'
    ? 'Set the total maximum number of concurrent ephemeral runners allowed across all runner groups.'
    : `Set the maximum concurrency ceiling for runner group "${scope}". Setting to 0 disables provisioning for this group.`;
  const msg = $('#limit-modal-msg');
  if (msg) { msg.textContent = ''; msg.style.display = 'none'; }
  $('#limit-modal-max').focus();
}

const VIEW_TITLES = {
  dashboard: 'Dashboard',
  runners: 'Runners',
  executions: 'Executions',
  config: 'Configuration',
  users: 'Users',
  cleanup: 'Cleanup',
  audit: 'Audit Trail',
};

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
  $('#page-title').textContent = VIEW_TITLES[view] || view;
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
    const statusIndicator = $('#system-status-indicator');
    const statusLabel = $('#system-status-label');
    const ctrlOk = health.status === 'ok';
    const dockerOk = health.docker && health.docker.available;
    const allOk = ctrlOk && dockerOk;

    if (statusIndicator) {
      statusIndicator.className = `system-status-indicator ${allOk ? 'ok' : 'err'}`;
      statusIndicator.title = `Platform Status: ${allOk ? 'All Systems Operational' : 'Degraded Services'}\n• Controller: ${health.status}\n• Docker: ${dockerOk ? 'Connected' : 'Offline'}`;
    }
    if (statusLabel) {
      statusLabel.textContent = allOk ? 'Operational' : 'Degraded';
    }

    const versionEl = $('#version');
    if (versionEl) {
      versionEl.textContent = `v${health.version || 'dev'} · ${(health.git_sha || '').slice(0, 8)}`;
    }
  } catch {
    const statusIndicator = $('#system-status-indicator');
    const statusLabel = $('#system-status-label');
    if (statusIndicator) statusIndicator.className = 'system-status-indicator err';
    if (statusLabel) statusLabel.textContent = 'Unreachable';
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

document.addEventListener('input', (event) => {
  if (event.target.id === 'runner-search-filter') {
    runnerFilterQuery = event.target.value;
    const rows = document.querySelectorAll('main tbody tr');
    const q = runnerFilterQuery.toLowerCase().trim();
    rows.forEach((row) => {
      if (!q) {
        row.style.display = '';
        return;
      }
      const text = row.textContent.toLowerCase();
      row.style.display = text.includes(q) ? '' : 'none';
    });
  }
});

document.addEventListener('change', (event) => {
  // Credential input radio change
  if (event.target.name === 'cred-mode-select') {
    credInputMode = event.target.value;
    const upSec = $('#cred-upload-section');
    const pasteSec = $('#cred-paste-section');
    const pathSec = $('#cred-path-section');
    if (upSec) upSec.hidden = credInputMode !== 'upload';
    if (pasteSec) pasteSec.hidden = credInputMode !== 'paste';
    if (pathSec) pathSec.hidden = credInputMode !== 'path';
  }

  // File upload input change
  if (event.target.id === 'cred-file-input') {
    const file = event.target.files && event.target.files[0];
    const statusEl = $('#cred-file-status');
    selectedCredContent = null;
    selectedCredFileName = null;
    selectedCredFileType = null;

    if (!file) {
      if (statusEl) statusEl.textContent = '';
      return;
    }

    if (file.size > 2 * 1024 * 1024) {
      if (statusEl) {
        statusEl.innerHTML = `<span class="pill pill-err">File exceeds 2 MB limit (${(file.size / (1024 * 1024)).toFixed(2)} MB)</span>`;
      }
      event.target.value = '';
      return;
    }

    const reader = new FileReader();
    reader.onload = (e) => {
      selectedCredContent = e.target.result;
      selectedCredFileName = file.name;
      selectedCredFileType = file.name.includes('.') ? file.name.slice(file.name.lastIndexOf('.')) : 'custom';
      if (statusEl) {
        statusEl.innerHTML = `<span class="pill pill-ok">Selected: ${esc(file.name)} (${(file.size / 1024).toFixed(1)} KB)</span>`;
      }
    };
    reader.onerror = () => {
      if (statusEl) statusEl.innerHTML = '<span class="pill pill-err">Could not read file</span>';
    };
    reader.readAsText(file);
  }
});

document.addEventListener('click', async (event) => {
  // Navigation tabs
  const tab = event.target.closest('#tabs button');
  if (tab) return render(tab.dataset.view);

  // Configuration subnav tabs
  const configTabBtn = event.target.closest('button[data-config-tab]');
  if (configTabBtn) {
    configActiveTab = configTabBtn.dataset.configTab;
    return render('config');
  }

  // Quick navigation buttons
  if (event.target.id === 'dash-view-runners-btn') return render('runners');
  if (event.target.id === 'dash-view-execs-btn') return render('executions');

  // Execution row click
  const execRow = event.target.closest('tr[data-execution]');
  if (execRow && !event.target.closest('button')) {
    return openExecution(execRow.dataset.execution);
  }

  // Audit row click
  const auditRow = event.target.closest('tr[data-audit-row]');
  if (auditRow && !event.target.closest('button')) {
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

  // Limit modal triggers
  const editCapBtn = event.target.closest('.edit-group-cap');
  if (editCapBtn) {
    showLimitModal(editCapBtn.dataset.group, Number(editCapBtn.dataset.max || 5));
    return;
  }
  if (event.target.id === 'edit-global-cap-btn') {
    showLimitModal('global', Number(event.target.dataset.current || 10));
    return;
  }
  if (event.target.id === 'limit-modal-close' || event.target.id === 'limit-modal-cancel') {
    $('#limit-modal').hidden = true;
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

  // Edit Profile button
  const editProfBtn = event.target.closest('.edit-profile-btn');
  if (editProfBtn) {
    const form = $('#profile-form');
    if (form) {
      $('#prof-name').value = editProfBtn.dataset.name || '';
      $('#prof-group').value = editProfBtn.dataset.group || 'winfo-rg';
      $('#prof-tags').value = editProfBtn.dataset.tags || '';
      $('#prof-image').value = editProfBtn.dataset.image || '';
      $('#prof-cpu').value = editProfBtn.dataset.cpu || '1.0';
      $('#prof-mem').value = editProfBtn.dataset.mem || '2g';
      $('#prof-creds').value = editProfBtn.dataset.creds || '';
      if ($('#prof-active')) $('#prof-active').checked = editProfBtn.dataset.active !== 'false';
      $('#profile-form-title').textContent = `Edit Runner Profile: ${editProfBtn.dataset.name}`;
      form.scrollIntoView({ behavior: 'smooth' });
    }
    return;
  }

  // Toggle Profile Enable/Disable button
  const toggleProfBtn = event.target.closest('.toggle-profile-btn');
  if (toggleProfBtn) {
    const name = toggleProfBtn.dataset.name;
    const currentActive = toggleProfBtn.dataset.active === 'true';
    try {
      await api(`/api/profiles/${encodeURIComponent(name)}/toggle`, {
        method: 'POST',
        body: JSON.stringify({ is_active: !currentActive }),
      });
      render('config');
    } catch (err) {
      alert(err.message);
    }
    return;
  }

  // Clear Profile Form button
  if (event.target.id === 'prof-reset-btn') {
    const form = $('#profile-form');
    if (form) {
      form.reset();
      $('#profile-form-title').textContent = 'Add / Update Runner Profile';
      $('#prof-group').value = 'winfo-rg';
      $('#prof-cpu').value = '1.0';
      $('#prof-mem').value = '2g';
      if ($('#prof-active')) $('#prof-active').checked = true;
    }
    return;
  }

  // Delete Profile button
  const delProfBtn = event.target.closest('.delete-profile-btn');
  if (delProfBtn) {
    const name = delProfBtn.dataset.name;
    if (confirm(`Delete runner profile "${name}"?`)) {
      try {
        await api(`/api/profiles/${encodeURIComponent(name)}`, { method: 'DELETE' });
        render('config');
      } catch (err) {
        alert(err.message);
      }
    }
    return;
  }

  // Edit / Replace Credential button
  const editCredBtn = event.target.closest('.edit-cred-btn');
  if (editCredBtn) {
    const form = $('#credential-form');
    if (form) {
      const name = editCredBtn.dataset.name || '';
      const source = editCredBtn.dataset.source || '';
      const hasContent = editCredBtn.dataset.hasContent === 'true';
      $('#cred-name').value = name;
      $('#cred-target').value = editCredBtn.dataset.target || '';
      $('#cred-mode').value = editCredBtn.dataset.mode || 'ro';
      try {
        const parsedEnv = JSON.parse(editCredBtn.dataset.env || '{}');
        $('#cred-env').value = Object.keys(parsedEnv).length ? JSON.stringify(parsedEnv) : '';
      } catch {
        $('#cred-env').value = '';
      }
      $('#cred-form-title').textContent = `Edit / Replace Credential: ${name}`;

      if (!hasContent && source && !source.includes('/.credentials/')) {
        credInputMode = 'path';
        if ($('#cred-mode-path')) $('#cred-mode-path').checked = true;
        if ($('#cred-source-path')) $('#cred-source-path').value = source;
      } else {
        credInputMode = 'upload';
        if ($('#cred-mode-upload')) $('#cred-mode-upload').checked = true;
        if ($('#cred-source-path')) $('#cred-source-path').value = '';
      }
      const upSec = $('#cred-upload-section');
      const pasteSec = $('#cred-paste-section');
      const pathSec = $('#cred-path-section');
      if (upSec) upSec.hidden = credInputMode !== 'upload';
      if (pasteSec) pasteSec.hidden = credInputMode !== 'paste';
      if (pathSec) pathSec.hidden = credInputMode !== 'path';

      const pasteArea = $('#cred-paste-content');
      if (pasteArea) pasteArea.value = '';
      const fileInp = $('#cred-file-input');
      if (fileInp) fileInp.value = '';
      const fileStatus = $('#cred-file-status');
      if (fileStatus) {
        fileStatus.innerHTML = hasContent
          ? '<span class="pill pill-ok">Stored secret is currently configured. Upload or paste new content to replace it.</span>'
          : '<span class="pill pill-unknown">Configured via host path. Switch input mode to replace with uploaded/pasted secret.</span>';
      }
      selectedCredContent = null;
      selectedCredFileName = null;
      selectedCredFileType = null;
      form.scrollIntoView({ behavior: 'smooth' });
    }
    return;
  }

  // Clear Credential Form button
  if (event.target.id === 'cred-reset-btn') {
    const form = $('#credential-form');
    if (form) {
      form.reset();
      $('#cred-form-title').textContent = 'Add / Update Runner Credential Mount';
      $('#cred-mode').value = 'ro';
      credInputMode = 'upload';
      if ($('#cred-mode-upload')) $('#cred-mode-upload').checked = true;
      if ($('#cred-source-path')) $('#cred-source-path').value = '';
      const upSec = $('#cred-upload-section');
      const pasteSec = $('#cred-paste-section');
      const pathSec = $('#cred-path-section');
      if (upSec) upSec.hidden = false;
      if (pasteSec) pasteSec.hidden = true;
      if (pathSec) pathSec.hidden = true;
      const fileStatus = $('#cred-file-status');
      if (fileStatus) fileStatus.textContent = '';
      selectedCredContent = null;
      selectedCredFileName = null;
      selectedCredFileType = null;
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

  // Profile form submit
  if (event.target.id === 'profile-form') {
    const msg = $('#profile-msg');
    msg.className = 'msg';
    msg.textContent = 'Saving runner profile…';
    msg.style.display = 'block';

    const name = $('#prof-name').value.trim();
    const runner_group = $('#prof-group').value.trim();
    const runner_tags = $('#prof-tags').value.split(',').map((t) => t.trim()).filter(Boolean);
    const image = $('#prof-image').value.trim();
    const cpu_limit = Number($('#prof-cpu').value);
    const memory_limit = $('#prof-mem').value.trim();
    const required_credentials = $('#prof-creds').value.split(',').map((c) => c.trim()).filter(Boolean);
    const is_active = $('#prof-active') ? $('#prof-active').checked : true;

    try {
      await api('/api/profiles', {
        method: 'PUT',
        body: JSON.stringify({
          name, runner_group, runner_tags, image, cpu_limit, memory_limit,
          required_credentials, optional_credentials: [], pids_limit: 512,
          is_active,
        }),
      });
      msg.className = 'msg ok';
      msg.textContent = `Profile "${name}" saved successfully.`;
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

    let content = undefined;
    let file_name = undefined;
    let file_type = undefined;
    let source = undefined;

    if (credInputMode === 'upload') {
      if (selectedCredContent) {
        content = selectedCredContent;
        file_name = selectedCredFileName;
        file_type = selectedCredFileType;
      }
    } else if (credInputMode === 'paste') {
      const pasteText = $('#cred-paste-content').value;
      if (pasteText && pasteText.trim()) {
        content = pasteText;
        file_name = `${name}-secret.txt`;
        file_type = '.txt';
      }
    } else if (credInputMode === 'path') {
      const pathVal = $('#cred-source-path') ? $('#cred-source-path').value.trim() : '';
      if (!pathVal) {
        msg.className = 'msg err';
        msg.textContent = 'Remote server host path is required when using Remote Server Path mode.';
        return;
      }
      source = pathVal;
    }

    try {
      const payload = {
        name,
        target,
        mode,
        env: envObj,
        is_active: true,
      };
      if (source !== undefined) payload.source = source;
      if (content !== undefined) payload.content = content;
      if (file_name !== undefined) payload.file_name = file_name;
      if (file_type !== undefined) payload.file_type = file_type;

      await api('/api/credentials', {
        method: 'PUT',
        body: JSON.stringify(payload),
      });
      msg.className = 'msg ok';
      msg.textContent = `Credential "${name}" saved securely.`;
      setTimeout(() => render('config'), 800);
    } catch (err) {
      msg.className = 'msg err';
      msg.textContent = err.message;
    }
    return;
  }

  // Limit modal form submit
  if (event.target.id === 'limit-modal-form') {
    const msg = $('#limit-modal-msg');
    msg.className = 'msg';
    msg.textContent = 'Saving limit…';
    msg.style.display = 'block';

    const scope = $('#limit-modal-scope').value.trim();
    const max_runners = Number($('#limit-modal-max').value);

    try {
      await api('/api/capacity', {
        method: 'PUT',
        body: JSON.stringify({ scope, min_runners: 0, max_runners }),
      });
      msg.className = 'msg ok';
      msg.textContent = `Limit updated to ${max_runners}.`;
      setTimeout(() => {
        $('#limit-modal').hidden = true;
        render('config');
      }, 700);
    } catch (err) {
      msg.className = 'msg err';
      msg.textContent = err.message;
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
      msg.textContent = 'Schedule saved successfully.';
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
    $('#limit-modal').hidden = true;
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
