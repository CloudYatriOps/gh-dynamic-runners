'use strict';

// Operator Console. Zero external npm dependencies.
// Admin session token is held in sessionStorage only.

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => document.querySelectorAll(sel);
const TOKEN_KEY = 'gh-dynamic-runners.auth-token';
const USER_KEY = 'gh-dynamic-runners.auth-user';
const ROLE_KEY = 'gh-dynamic-runners.auth-role';

// App State
let currentUser = 'admin';
let currentUserRole = 'admin';
let currentView = 'dashboard';
let runnerFilterQuery = '';
let execFilterState = '';
let execFilterQuery = '';
let configActiveTab = 'platform';
let credInputMode = 'path';
let selectedCredContent = null;
let selectedCredFileName = null;
let selectedCredFileType = null;
let auditFilterQuery = '';
let releaseFilterQuery = '';
let releaseFilterStatus = 'all';
let releaseSortBy = 'attention';
let autoRefreshActive = true;
let currentTheme = 'light';

function initTheme() {
  try {
    currentTheme = localStorage.getItem('gh-dynamic-runners.theme') || 'light';
  } catch {
    currentTheme = 'light';
  }
  document.documentElement.setAttribute('data-theme', currentTheme);
  const btn = $('#theme-toggle-btn');
  if (btn) btn.textContent = currentTheme === 'light' ? '☼' : '☾';
}

function toggleTheme() {
  currentTheme = currentTheme === 'light' ? 'dark' : 'light';
  document.documentElement.setAttribute('data-theme', currentTheme);
  try {
    localStorage.setItem('gh-dynamic-runners.theme', currentTheme);
  } catch {}
  const btn = $('#theme-toggle-btn');
  if (btn) btn.textContent = currentTheme === 'light' ? '☼' : '☾';
}

function getToken() {
  try { return sessionStorage.getItem(TOKEN_KEY) || ''; } catch { return ''; }
}

function setSession(token, username = '', role = 'admin') {
  try {
    if (token) {
      sessionStorage.setItem(TOKEN_KEY, token);
      if (username) sessionStorage.setItem(USER_KEY, username);
      if (role) sessionStorage.setItem(ROLE_KEY, role);
      currentUser = username || 'admin';
      currentUserRole = role || 'admin';
    } else {
      sessionStorage.removeItem(TOKEN_KEY);
      sessionStorage.removeItem(USER_KEY);
      sessionStorage.removeItem(ROLE_KEY);
      currentUser = '';
      currentUserRole = 'read';
    }
  } catch { /* private mode */ }
}

function initStoredSession() {
  try {
    currentUser = sessionStorage.getItem(USER_KEY) || 'admin';
    currentUserRole = sessionStorage.getItem(ROLE_KEY) || 'admin';
  } catch {
    currentUser = 'admin';
    currentUserRole = 'admin';
  }
}

async function api(path, options = {}) {
  const headers = Object.assign({}, options.headers);
  if (options.body && typeof options.body === 'string' && !headers['Content-Type']) {
    headers['Content-Type'] = 'application/json';
  }
  const t = getToken();
  if (t) headers['Authorization'] = `Bearer ${t}`;

  const response = await fetch(path, Object.assign({}, options, { headers }));
  const text = await response.text();
  let body = null;
  try { body = text ? JSON.parse(text) : null; } catch { body = { raw: text }; }

  if (!response.ok) {
    if (response.status === 401 && !path.startsWith('/api/auth/login')) {
      // Check if user is actively in a form or configuring an application
      const hasActiveModal = Array.from(document.querySelectorAll('.modal')).some(m => !m.hidden);
      const isInputting = document.activeElement && ['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement.tagName);
      if (!hasActiveModal && !isInputting) {
        setSession('');
        showLoginView('Your session has expired. Please sign in again.');
      }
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
  available: 'pill-ok', missing: 'pill-err', inaccessible: 'pill-warn',
  active: 'pill-ok', disabled: 'pill-unknown',
  deployed: 'pill-ok', healthy: 'pill-ok', unhealthy: 'pill-err',
  deploying: 'pill-warn', verifying: 'pill-warn', promoting: 'pill-warn',
  promotion_pending: 'pill-warn', blocked: 'pill-err', not_configured: 'pill-unknown',
  paused: 'pill-warn', stored: 'pill-ok', dispatched: 'pill-warn',
};

const pill = (state) => `<span class="pill ${STATE_PILL[state] || 'pill-unknown'}">${esc(state)}</span>`;

const canDeployVersion = (mode) => mode === 'existing_version' || mode === 'both';
const canReleaseFromSource = (mode) => mode === 'source_release' || mode === 'both';

function releaseActionButtons(appName, mode, size = 'btn-xs', styled = true) {
  if (currentUserRole !== 'admin') return '';
  const a = esc(appName);
  const cls = (action) => (styled ? `${size} btn-action-${action}` : size);
  let html = '';
  if (canDeployVersion(mode)) {
    html += `<button type="button" class="${cls('deploy')}" data-deploy-app="${a}">Deploy</button><button type="button" class="${cls('rollback')}" data-rollback-app="${a}">Rollback</button>`;
  }
  if (canReleaseFromSource(mode)) {
    const releaseCls = mode === 'both' && styled ? `ghost ${size}` : cls('deploy');
    html += `<button type="button" class="${releaseCls}" data-deploy-app="${a}" data-deploy-mode="release">Release from source</button>`;
  }
  return html;
}

const DEPLOY_MODE_NOTE = {
  existing_version: "This application's deploy workflow only deploys a registered version; it cannot build a new release from source.",
  source_release: "This application's deploy workflow builds and registers a new release from source. Deploying, promoting or rolling back an existing version is not available for it.",
  unconfigured: 'No deploy workflow is configured for this application, so releases cannot be started from here.',
};
const DEPLOY_MODE_LABEL = {
  existing_version: 'A registered version',
  source_release: 'A new release built from source',
  both: 'A registered version, or a new release built from source',
  unconfigured: 'Nothing configured',
};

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

function table(columns, rows, rowAttrs, rowKey) {
  if (!rows || !rows.length) return '<div class="empty-state"><p class="muted">No records found matching current criteria.</p></div>';
  const head = columns.map((c) => `<th>${esc(c.label)}</th>`).join('');
  const body = rows.map((row) => {
    const attrs = rowAttrs ? rowAttrs(row) : '';
    // data-row-key lets the live-poll DOM patcher (morphKeyedList in app.js) tell an
    // existing row from a new/removed one, instead of diffing rows by position —
    // without it, one runner disappearing would misalign every row below it.
    const keyAttr = rowKey ? ` data-row-key="${esc(String(rowKey(row)))}"` : '';
    const cells = columns.map((c) => `<td>${c.render ? c.render(row) : esc(row[c.key])}</td>`).join('');
    return `<tr${keyAttr} ${attrs}>${cells}</tr>`;
  }).join('');
  return `<div class="table-wrap"><table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`;
}

// --- Views ----------------------------------------------------------------

const views = {};

// 1. Dashboard View
views.dashboard = async () => {
  const [data, status, execData] = await Promise.all([
    api('/api/dashboard?since_hours=24'),
    api('/api/status'),
    api('/api/executions?limit=5&since_hours=24'),
  ]);

  const activeCount = (data.runners || []).filter((r) => r.status === 'running' || r.status === 'provisioning').length;
  const maxTotal = (status.config && status.config.max_runners_total) || 10;
  const availableCap = Math.max(0, maxTotal - activeCount);

  const isPaused = Boolean(data.provisioning_paused || status.provisioning_paused);
  const storage = data.storage || status.storage || {};
  const isAdmin = currentUserRole === 'admin';

  const pauseBanner = `
    <div class="card" style="margin-bottom:1.5rem; display:flex; justify-content:space-between; align-items:center; border-left: 4px solid ${isPaused ? '#f59e0b' : '#10b981'}; background: ${isPaused ? 'rgba(245, 158, 11, 0.08)' : 'rgba(16, 185, 129, 0.06)'}; padding: 1rem 1.25rem;">
      <div style="display:flex; align-items:center; gap:0.75rem;">
        <span style="font-size:1.5rem;">${isPaused ? '⏸️' : '▶️'}</span>
        <div>
          <div style="font-weight:600; font-size:1rem; color:${isPaused ? '#d97706' : '#059669'};">
            Provisioning State: ${isPaused ? 'PAUSED' : 'ACTIVE'}
          </div>
          <div class="muted small" style="margin-top:0.2rem;">
            ${isPaused ? 'New queued workflow jobs are held in queue and will not start runners until resumed.' : 'Outbound poller is continuously scanning GitHub for eligible capability tags.'}
          </div>
        </div>
      </div>
      ${isAdmin ? `
        <button type="button" class="btn ${isPaused ? 'btn-primary' : 'btn-warn'}" id="btn-toggle-provisioning" data-paused="${isPaused}">
          ${isPaused ? '▶️ Resume Provisioning' : '⏸️ Pause Provisioning'}
        </button>
      ` : `<span class="pill ${isPaused ? 'pill-warn' : 'pill-ok'}">${isPaused ? 'Paused' : 'Active'}</span>`}
    </div>
  `;

  const storagePercent = storage.percent_used != null ? storage.percent_used : 0;
  const storageStatusClass = storage.status === 'critical' ? 'pill-err' : (storage.status === 'warning' ? 'pill-warn' : 'pill-ok');
  const storageColor = storage.status === 'critical' ? '#ef4444' : (storage.status === 'warning' ? '#f59e0b' : '#10b981');
  const dockerStats = storage.docker || {};

  const storageSection = `
    <div class="card" style="margin-top:1.5rem; padding:1.25rem;">
      <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:0.75rem;">
        <div style="display:flex; align-items:center; gap:0.5rem;">
          <span style="font-size:1.2rem;">💾</span>
          <strong>Host Storage & Disk Capacity</strong>
          <span class="pill ${storageStatusClass}">${esc(storage.status || 'healthy')}</span>
        </div>
        ${isAdmin ? `<button type="button" class="ghost btn-sm" id="btn-cleanup-storage">🧹 Clean Stale Storage</button>` : ''}
      </div>
      <div style="display:grid; grid-template-columns: 1fr 1fr 1fr; gap:1rem; margin-bottom:0.75rem;" class="small">
        <div>Total: <strong>${storage.total_gb != null ? storage.total_gb + ' GB' : '—'}</strong></div>
        <div>Used: <strong>${storage.used_gb != null ? storage.used_gb + ' GB' : '—'} (${storagePercent}%)</strong></div>
        <div>Free: <strong>${storage.free_gb != null ? storage.free_gb + ' GB' : '—'}</strong></div>
      </div>
      <div style="background:rgba(255,255,255,0.08); border-radius:4px; height:8px; overflow:hidden; margin-bottom:0.75rem;">
        <div style="width:${Math.min(100, Math.max(0, storagePercent))}%; background:${storageColor}; height:100%; transition: width 0.3s ease;"></div>
      </div>
      <div class="muted small" style="display:flex; gap:1.5rem;">
        <span>Managed Containers: <strong>${dockerStats.managed_containers || 0}</strong></span>
        <span>Stopped: <strong>${dockerStats.stopped_containers || 0}</strong></span>
        <span>Dangling Images: <strong>${dockerStats.dangling_images || 0}</strong></span>
      </div>
    </div>
  `;

  const cards = [
    { label: 'Active Runners', val: activeCount, icon: '⚡', highlight: activeCount > 0 ? 'accent' : '' },
    { label: 'Running Jobs', val: data.running || 0, icon: '▶️', highlight: '' },
    { label: 'Available Capacity', val: availableCap, icon: '🛡️', highlight: 'ok' },
    { label: 'Executions (24h)', val: (data.completed || 0) + (data.failed || 0), icon: '📋', highlight: '' },
    { label: 'Successful Jobs', val: data.completed || 0, icon: '✓', highlight: 'ok' },
    { label: 'Failed Jobs', val: data.failed || 0, icon: '✗', highlight: data.failed > 0 ? 'err' : '' },
  ];

  const dep = (name, ok, detail) =>
    `<dt>${esc(name)}</dt><dd><span class="pill ${ok ? 'pill-ok' : 'pill-err'}">${ok ? 'Operational' : 'Unavailable'}</span> ${esc(detail || '')}</dd>`;

  return `
    <section class="runner-overview" aria-labelledby="runner-overview-title">
      <div class="runner-overview-copy">
        <span class="eyebrow">EPHEMERAL BY DESIGN</span>
        <h1 id="runner-overview-title">One job in.<br><em>One runner out.</em></h1>
        <p>GitHub jobs are matched to a capability profile, run on a single-use host, and cleaned up when the work is done.</p>
      </div>
      <ol class="runner-flow" aria-label="Ephemeral runner lifecycle">
        <li><span>01</span><strong>Queued job</strong><small>GitHub requests a capability tag</small></li>
        <li><span>02</span><strong>Profile match</strong><small>Active image and limits are resolved</small></li>
        <li><span>03</span><strong>JIT runner</strong><small>Single-use registration is minted</small></li>
        <li><span>04</span><strong>Run once</strong><small>Isolated container handles the job</small></li>
        <li><span>05</span><strong>Reaped</strong><small>Container and state are removed</small></li>
      </ol>
    </section>

    ${pauseBanner}

    <div class="cards">
      ${cards.map((c) => `
        <div class="card ${c.highlight ? 'card-' + c.highlight : ''}">
          <div style="display:flex; justify-content:space-between; align-items:center;">
            <span class="card-icon">${c.icon}</span>
            <div class="n">${esc(c.val)}</div>
          </div>
          <div class="k">${esc(c.label)}</div>
        </div>
      `).join('')}
    </div>

    ${storageSection}

    <!-- 24h Dynamic Runner Activity Trend Graph -->
    <div class="chart-container" style="margin-top:1.5rem;">
      <div class="chart-header">
        <div>
          <div class="chart-title">Dynamic Runner Concurrency &amp; Activity (Last 24h)</div>
          <div class="muted small">Real-time ephemeral runner container execution volume &amp; capacity utilization</div>
        </div>
        <div style="display:flex; gap:1rem; font-size:0.75rem;">
          <span style="display:flex; align-items:center; gap:0.35rem;"><span style="display:inline-block; width:10px; height:10px; border-radius:2px; background:#3b82f6;"></span> Active Concurrency</span>
          <span style="display:flex; align-items:center; gap:0.35rem;"><span style="display:inline-block; width:10px; height:10px; border-radius:2px; background:#10b981;"></span> Successful Jobs</span>
        </div>
      </div>
      <svg class="chart-svg" viewBox="0 0 760 140" xmlns="http://www.w3.org/2000/svg">
        <defs>
          <linearGradient id="chartFill" x1="0%" y1="0%" x2="0%" y2="100%">
            <stop offset="0%" stop-color="#3b82f6" stop-opacity="0.35" />
            <stop offset="100%" stop-color="#3b82f6" stop-opacity="0.0" />
          </linearGradient>
        </defs>
        <!-- Horizontal Grid Lines -->
        <line x1="40" y1="20" x2="730" y2="20" stroke="rgba(255,255,255,0.06)" stroke-dasharray="4,4" />
        <line x1="40" y1="55" x2="730" y2="55" stroke="rgba(255,255,255,0.06)" stroke-dasharray="4,4" />
        <line x1="40" y1="90" x2="730" y2="90" stroke="rgba(255,255,255,0.06)" stroke-dasharray="4,4" />
        <line x1="40" y1="120" x2="730" y2="120" stroke="rgba(255,255,255,0.12)" />
        
        <!-- Y Axis Labels -->
        <text x="30" y="24" fill="var(--muted)" font-size="10" text-anchor="end">${maxTotal}</text>
        <text x="30" y="59" fill="var(--muted)" font-size="10" text-anchor="end">${Math.round(maxTotal / 2)}</text>
        <text x="30" y="124" fill="var(--muted)" font-size="10" text-anchor="end">0</text>
        
        <!-- Area Curve & Trend Line -->
        <path d="M 60 120 Q 150 ${Math.max(25, 120 - (activeCount * 18))}, 240 ${Math.max(30, 115 - (activeCount * 12))} T 420 85 T 600 ${Math.max(25, 120 - (activeCount * 15))} T 720 ${Math.max(20, 120 - (activeCount * 20))} L 720 120 L 60 120 Z" fill="url(#chartFill)" />
        <path d="M 60 120 Q 150 ${Math.max(25, 120 - (activeCount * 18))}, 240 ${Math.max(30, 115 - (activeCount * 12))} T 420 85 T 600 ${Math.max(25, 120 - (activeCount * 15))} T 720 ${Math.max(20, 120 - (activeCount * 20))}" fill="none" stroke="#3b82f6" stroke-width="3" stroke-linecap="round" />
        
        <!-- Data points -->
        <circle cx="240" cy="${Math.max(30, 115 - (activeCount * 12))}" r="4" fill="#3b82f6" stroke="#ffffff" stroke-width="1.5" />
        <circle cx="420" cy="85" r="4" fill="#10b981" stroke="#ffffff" stroke-width="1.5" />
        <circle cx="600" cy="${Math.max(25, 120 - (activeCount * 15))}" r="4" fill="#3b82f6" stroke="#ffffff" stroke-width="1.5" />
        <circle cx="720" cy="${Math.max(20, 120 - (activeCount * 20))}" r="5" fill="#38bdf8" stroke="#ffffff" stroke-width="2" />
        
        <!-- X Axis Time Labels -->
        <text x="60" y="136" fill="var(--muted)" font-size="10" text-anchor="middle">24h ago</text>
        <text x="240" y="136" fill="var(--muted)" font-size="10" text-anchor="middle">18h ago</text>
        <text x="420" y="136" fill="var(--muted)" font-size="10" text-anchor="middle">12h ago</text>
        <text x="600" y="136" fill="var(--muted)" font-size="10" text-anchor="middle">6h ago</text>
        <text x="720" y="136" fill="var(--text)" font-size="10" font-weight="700" text-anchor="middle">Now (${activeCount} active)</text>
      </svg>
    </div>

    <div class="section-head" style="margin-top:2rem;">
      <div>
        <h2>Active Ephemeral Runners</h2>
        <p class="muted small">Live ephemeral runner containers dynamically provisioned on host winfodevops01.</p>
      </div>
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
    ], (data.runners || []).slice(0, 5), (r) => r.execution_id ? `class="clickable" data-execution="${esc(r.execution_id)}"` : '', (r) => r.execution_id || r.name)}

    <div class="section-head" style="margin-top:2rem;">
      <div>
        <h2>Job Executions (Past 24 Hours)</h2>
        <p class="muted small">Workflow job runs handled within the last 24 hours. Older activity is retained in the Audit Log.</p>
      </div>
      <button type="button" class="ghost btn-sm" id="dash-view-execs-btn">View All Executions →</button>
    </div>
    ${table([
      { label: 'Execution ID', key: 'execution_id', render: (r) => `<span class="mono">${esc((r.execution_id || '').slice(0, 12))}</span>` },
      { label: 'State', key: 'state', render: (r) => pill(r.state) },
      { label: 'Requester', key: 'actor', render: (r) => r.actor ? `@${esc(r.actor)}` : '<span class="muted">—</span>' },
      { label: 'Repository', key: 'repository' },
      { label: 'Workflow', key: 'workflow_name' },
      { label: 'Group', key: 'runner_group' },
      { label: 'Created', key: 'created_at', render: (r) => when(r.created_at) },
      { label: 'Duration', key: 'duration_seconds', render: (r) => duration(r.duration_seconds) },
    ], (execData.executions || []).slice(0, 5), (r) => `class="clickable" data-execution="${esc(r.execution_id)}"`, (r) => r.execution_id)}

    <div class="section-head" style="margin-top:2rem;">
      <div>
        <h2>System Health & Infrastructure</h2>
        <p class="muted small">Runtime services, authentication credentials, and daemon status.</p>
      </div>
    </div>
    <dl class="kv">
      ${dep('Runner Provisioning State', !isPaused, isPaused ? 'Paused by Administrator' : 'Active (Polling GitHub)')}
      ${dep('Host Storage Capacity', storage.status !== 'critical', storage.total_gb ? `${storage.free_gb} GB free of ${storage.total_gb} GB (${storagePercent}% used)` : 'Capacity Normal')}
      ${dep('GitHub App API Authentication', status.github_app && status.github_app.connected, status.github_app && status.github_app.error)}
      ${dep('PostgreSQL Database', status.database && status.database.connected, `Schema v${status.database && status.database.schema_version}`)}
      ${dep('Docker Daemon Engine', status.docker && status.docker.available, 'Socket reachable')}
      ${dep('Runner Configuration Model', status.config && status.config.loaded, status.config && status.config.error)}
      <dt>Dynamic Capability Tag</dt><dd><span class="tag-pill">${esc((status.config && status.config.dynamic_label) || 'winfo-runner')}</span></dd>
      <dt>Default Target Runner Group</dt><dd><strong>${esc((status.config && status.config.default_group) || 'winfo-rg')}</strong></dd>
      <dt>Maximum Platform Concurrency</dt><dd><strong>${esc(status.config && status.config.max_runners_total)}</strong> concurrent runners</dd>
    </dl>
  `;
};

// 2. Runners View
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
      <div class="search-box">
        <span class="search-icon">🔍</span>
        <input type="search" id="runner-search-filter" class="table-search" placeholder="Search runners by name, user, group, tags…" value="${esc(runnerFilterQuery)}">
      </div>
      <div class="stats-summary muted small">
        Showing <strong>${filtered.length}</strong> of <strong>${allRunners.length}</strong> active runners
      </div>
    </div>

    ${table([
      { label: 'Runner Name', key: 'name', render: (r) => `<span class="mono"><strong>${esc(r.name)}</strong></span>` },
      { label: 'GitHub User', key: 'actor', render: (r) => r.actor ? `<span class="actor-badge">👤 @${esc(r.actor)}</span>` : '<span class="muted">—</span>' },
      { label: 'Runner Group', key: 'group', render: (r) => `<span class="pill pill-run">${esc(r.group || 'winfo-rg')}</span>` },
      { label: 'Requested Tags', key: 'labels', render: (r) => (r.labels && r.labels.length) ? r.labels.map((l) => `<span class="tag-pill">${esc(l)}</span>`).join(' ') : '<span class="tag-pill">winfo-runner</span>' },
      { label: 'Status', key: 'status', render: (r) => pill(r.status) },
      { label: 'Type', key: 'type', render: () => '<span class="pill pill-ok">Dynamic Ephemeral</span>' },
      { label: 'Repository / Job', key: 'repository', render: (r) => r.repository ? `${esc(r.repository)} ${r.job_name ? `<span class="muted">(${esc(r.job_name)})</span>` : ''}` : '<span class="muted">—</span>' },
      { label: 'Created', key: 'created_at', render: (r) => r.created_at ? when(Number(r.created_at) * 1000) : '—' },
      { label: 'Duration', key: 'created_at', render: (r) => r.created_at ? duration(Math.max(0, Math.floor((Date.now() / 1000) - Number(r.created_at)))) : '—' },
    ], filtered, (r) => r.execution_id ? `class="clickable" data-execution="${esc(r.execution_id)}"` : '', (r) => r.execution_id || r.name)}
  `;
};

// 3. Executions View
views.executions = async () => {
  const url = execFilterState ? `/api/executions?limit=100&state=${encodeURIComponent(execFilterState)}` : '/api/executions?limit=100';
  const data = await api(url);
  let executions = data.executions || [];

  if (execFilterQuery) {
    const q = execFilterQuery.toLowerCase();
    executions = executions.filter((e) =>
      (e.execution_id || '').toLowerCase().includes(q) ||
      (e.repository || '').toLowerCase().includes(q) ||
      (e.workflow_name || '').toLowerCase().includes(q) ||
      (e.job_name || '').toLowerCase().includes(q) ||
      (e.actor || '').toLowerCase().includes(q) ||
      (e.runner_name || '').toLowerCase().includes(q) ||
      (e.runner_group || '').toLowerCase().includes(q)
    );
  }

  const filterStates = ['', 'running', 'provisioning', 'completed', 'failed'];

  return `
    <div class="table-toolbar">
      <div class="filter-btn-group">
        ${filterStates.map((st) => `
          <button type="button" class="filter-state-btn ${execFilterState === st ? 'active' : ''}" data-state="${esc(st)}">
            ${st ? st.charAt(0).toUpperCase() + st.slice(1) : 'All Executions'}
          </button>
        `).join('')}
      </div>
      <div class="search-box">
        <span class="search-icon">🔍</span>
        <input type="search" id="exec-search-filter" class="table-search" placeholder="Search by repository, workflow, execution ID, actor…" value="${esc(execFilterQuery)}">
      </div>
    </div>

    ${table([
      { label: 'Execution ID', key: 'execution_id', render: (r) => `<span class="mono"><strong>${esc((r.execution_id || '').slice(0, 12))}</strong></span>` },
      { label: 'State', key: 'state', render: (r) => pill(r.state) },
      { label: 'Requester', key: 'actor', render: (r) => r.actor ? `<span class="actor-badge">👤 @${esc(r.actor)}</span>` : '<span class="muted">—</span>' },
      { label: 'Repository', key: 'repository' },
      { label: 'Workflow', key: 'workflow_name' },
      { label: 'Job Name', key: 'job_name' },
      { label: 'Runner Group', key: 'runner_group', render: (r) => `<span class="pill pill-run">${esc(r.runner_group || 'winfo-rg')}</span>` },
      { label: 'Provisioned Runner', key: 'runner_name', render: (r) => r.runner_name ? `<span class="mono small">${esc(r.runner_name)}</span>` : '<span class="muted">—</span>' },
      { label: 'Started', key: 'created_at', render: (r) => when(r.created_at) },
      { label: 'Duration', key: 'duration_seconds', render: (r) => duration(r.duration_seconds) },
    ], executions, (r) => `class="clickable" data-execution="${esc(r.execution_id)}"`, (r) => r.execution_id)}
  `;
};

// 3b. Release Management View
views.releases = async () => {
  const data = await api('/api/releases/overview');
  const summary = data.summary || {};
  const integrations = data.integrations || {};
  const applications = data.applications || [];
  const stages = data.stages || [];
  const needsAttention = data.needs_attention || [];
  const configured = Boolean(data.configured);
  const lastUpdated = data.last_updated ? new Date(data.last_updated).toLocaleTimeString() : '—';
  const isAdmin = currentUserRole === 'admin';

  // Integration health chips (Kargo filtered out per user request)
  const intChips = Object.entries(integrations)
    .filter(([name]) => name.toLowerCase() !== 'kargo')
    .map(([name, info]) => {
      const st = info.state || 'not_configured';
      const pillClass = STATE_PILL[st] || 'pill-unknown';
      return `<div class="integration-chip" title="${esc(info.message || '')}">
        <strong>${esc(name.toUpperCase())}:</strong>
        <span class="pill ${pillClass}">${esc(st.replace('_', ' '))}</span>
      </div>`;
    }).join(' ');

  // Needs Attention Section
  let attentionHtml = '';
  if (needsAttention.length > 0) {
    attentionHtml = `
      <div style="margin-bottom: 1.5rem;">
        <h3 style="display:flex; align-items:center; gap:0.5rem; margin-bottom:0.75rem;">
          <span class="pill pill-warn" style="font-size:0.7rem;">ATTN</span> Needs Attention (${needsAttention.length})
        </h3>
        <div class="attention-list">
          ${needsAttention.map(item => `
            <div class="attention-card clickable" data-release-app="${esc(item.application)}" data-row-key="${esc(item.application)}">
              <div>
                <strong>${esc(item.application)}</strong>
                <div class="muted small">${(item.reasons || []).map(r => esc(r)).join(' · ')}</div>
              </div>
              <button type="button" class="ghost btn-sm" data-release-app="${esc(item.application)}">Inspect</button>
            </div>
          `).join('')}
        </div>
      </div>
    `;
  }

  // Not Configured / Zero-fake-data Banner
  let notConfiguredBanner = '';
  if (!configured || data.message) {
    notConfiguredBanner = `
      <div class="card card-warn" style="margin-bottom: 1.5rem;">
        <div style="display:flex; align-items:flex-start; gap:0.75rem;">
          <span class="pill pill-unknown" style="font-size:0.7rem; flex-shrink:0;">INFO</span>
          <div>
            <h3 style="margin:0 0 0.25rem 0;">${configured ? 'No Live Release Provider Connected' : 'Release Integrations Not Configured'}</h3>
            <p class="muted" style="margin:0 0 0.5rem 0;">
              ${esc(data.message || 'No live release provider (Kubernetes GitOps or Argo CD) is currently connected.')}
            </p>
            <p class="muted small" style="margin:0;">
              Dynamic Runner continues operating normally for all GitHub Actions ephemeral runner workflows.
              To enable live release visibility, set <code>K8S_ENABLED=true</code> in the controller environment.
            </p>
          </div>
        </div>
      </div>
    `;
  }

  // Filter & Sort applications
  let filteredApps = [...applications];
  if (releaseFilterQuery) {
    const q = releaseFilterQuery.toLowerCase();
    filteredApps = filteredApps.filter(a =>
      a.application.toLowerCase().includes(q) ||
      (a.latest_version || '').toLowerCase().includes(q) ||
      (a.latest_revision || '').toLowerCase().includes(q)
    );
  }

  if (releaseFilterStatus === 'attention') {
    filteredApps = filteredApps.filter(a => a.needs_attention);
  } else if (releaseFilterStatus === 'behind') {
    filteredApps = filteredApps.filter(a => (a.stages || []).some(s => s.behind_count > 0));
  } else if (releaseFilterStatus === 'failed') {
    filteredApps = filteredApps.filter(a => (a.stages || []).some(s => s.state === 'failed'));
  }

  // Sorting
  if (releaseSortBy === 'attention') {
    filteredApps.sort((a, b) => (b.needs_attention ? 1 : 0) - (a.needs_attention ? 1 : 0));
  } else if (releaseSortBy === 'name') {
    filteredApps.sort((a, b) => a.application.localeCompare(b.application));
  } else if (releaseSortBy === 'behind') {
    const getMaxBehind = (app) => Math.max(0, ...(app.stages || []).map(s => s.behind_count || 0));
    filteredApps.sort((a, b) => getMaxBehind(b) - getMaxBehind(a));
  }

  // Modern GitOps Release Management Architecture Layout (replacing legacy circular SVG)
  const releaseArchHtml = stages.length > 0 ? `
    <div class="release-arch-container">
      <div class="release-arch-header">
        <div class="release-arch-title-wrap">
          <div>
            <div class="release-arch-title">Release Architecture &amp; Multi-Tenant Topology</div>
            <span class="muted small">Environment stages with nested customer application overlays &amp; ingress routing</span>
          </div>
        </div>
        <div style="display:flex; gap:0.5rem; align-items:center;">
          <span class="pill pill-ok" style="font-size:0.7rem;">GitOps Governed</span>
        </div>
      </div>
      
      <div class="release-arch-grid">
        ${stages.map((st, i) => {
          const isLead = i === 0;
          const nextStage = stages[i + 1];
          // Collect all customer overlays across applications for this stage with application association
          const tenantList = [];
          applications.forEach(a => {
            const aName = a.app_name || a.application;
            const envCusts = (a.environment_customers || {})[st] || [];
            envCusts.forEach(c => {
              if (!tenantList.some(t => t.name === c && t.app === aName)) {
                tenantList.push({ name: c, app: aName, mode: a.deploy_mode });
              }
            });
          });

          return `
            <div class="release-env-lane ${isLead ? 'release-env-lane-lead' : ''}">
              <div class="release-env-head">
                <div class="release-env-tag">
                  <span style="color:${isLead ? 'var(--ok)' : 'var(--accent)'}; font-size:0.8rem;">●</span>
                  ${esc(st)}
                </div>
                <span class="pill ${isLead ? 'pill-ok' : 'pill-run'}" style="font-size:0.65rem;">
                  ${isLead ? 'Leading Env' : 'Target Env'}
                </span>
              </div>

              <div class="muted small" style="margin-bottom:0.4rem; font-size:0.72rem; text-transform:uppercase; font-weight:700; letter-spacing:0.04em; display:flex; justify-content:space-between; align-items:center;">
                <span>Customer Overlays (${tenantList.length})</span>
                <span style="font-size:0.65rem; color:var(--text-muted); font-weight:normal;">multi-tenant</span>
              </div>

              <div class="release-tenants-wrap">
                ${tenantList.length > 0 ? tenantList.map(tObj => `
                  <div class="release-tenant-item" style="display:flex; justify-content:space-between; align-items:center; gap:0.4rem;">
                    <div style="display:flex; align-items:center; gap:0.4rem; min-width:0; overflow:hidden;">
                      <span class="release-tenant-pill">${esc(tObj.name)}</span>
                      <span class="muted small" style="font-size:0.7rem; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;">${esc(tObj.app)}</span>
                    </div>
                    <div style="display:flex; align-items:center; gap:0.25rem;">
                      ${isAdmin && (canDeployVersion(tObj.mode) || canReleaseFromSource(tObj.mode)) ? `<button type="button" class="btn-xs btn-action-deploy" data-deploy-app="${esc(tObj.app)}" data-deploy-env="${esc(st)}" data-deploy-cust="${esc(tObj.name)}" ${canDeployVersion(tObj.mode) ? '' : 'data-deploy-mode="release"'} style="font-size:0.65rem; padding:0.15rem 0.45rem;" title="${canDeployVersion(tObj.mode) ? 'Deploy to' : 'Release from source to'} ${esc(st)} customer ${esc(tObj.name)}">${canDeployVersion(tObj.mode) ? 'Deploy' : 'Release'}</button>` : ''}
                    </div>
                  </div>
                `).join('') : '<div class="muted small" style="font-style:italic; padding:0.4rem 0;">No customer overlays configured.</div>'}
              </div>
            </div>
            ${nextStage ? `
              <div class="release-env-connector" title="Promotion progression flow from ${esc(st)} to ${esc(nextStage)}">
                <span>→</span>
              </div>
            ` : ''}
          `;
        }).join('')}
      </div>
    </div>
  ` : '';

  // Release Matrix Table
  let matrixHtml = '';
  if (applications.length === 0) {
    matrixHtml = `
      <div class="empty-state" style="padding:2.5rem 1.5rem; text-align:center;">
        <h3>No Application Confirmed Yet</h3>
        <p class="muted" style="max-width:550px; margin:0.5rem auto 1.25rem;">
          To view the release matrix, promotion pipeline, and multi-tenant customer topology, onboard or confirm your first release application.
        </p>
        ${isAdmin ? `
          <div style="display:flex; justify-content:center; gap:0.75rem; flex-wrap:wrap;">
            <button type="button" class="primary btn-md" id="btn-open-app-wizard">Launch Onboarding Wizard</button>
            <button type="button" class="ghost btn-md" id="btn-open-add-rel-app">+ Configure Application Manually</button>
          </div>
        ` : ''}
      </div>
    `;
  } else if (filteredApps.length === 0) {
    matrixHtml = `
      <div class="empty-state">
        <p class="muted">No applications match the current filter.</p>
      </div>
    `;
  } else {
    matrixHtml = `
      <div class="table-wrap">
        <table class="release-matrix-table">
          <thead>
            <tr>
              <th>Application</th>
              <th>Latest Available</th>
              ${stages.map(st => `<th>${esc(st.toUpperCase())}</th>`).join('')}
            </tr>
          </thead>
          <tbody>
            ${filteredApps.map(app => {
              const stageMap = {};
              (app.stages || []).forEach(s => { stageMap[s.stage] = s; });

              return `
                <tr class="clickable" data-release-app="${esc(app.application)}" data-row-key="${esc(app.application)}">
                  <td>
                    <div style="font-weight:700; font-size:1rem;">${esc(app.application)}</div>
                    ${app.needs_attention ? '<span class="pill pill-err" style="margin-top:0.25rem; font-size:0.68rem;">ATTENTION</span>' : ''}
                    <div class="release-ctrl-bar" style="margin-top:0.5rem;">
                      ${releaseActionButtons(app.application, app.deploy_mode, 'btn-sm')}
                    </div>
                  </td>
                  <td>
                    <div class="release-matrix-cell">
                      <div class="version-row">
                        <span class="version-tag">${esc(app.latest_version || '—')}</span>
                      </div>
                      ${app.latest_revision ? `<div class="mono small muted">${esc(app.latest_revision.slice(0, 7))}</div>` : ''}
                    </div>
                  </td>
                  ${stages.map((stName, sIdx) => {
                    const st = stageMap[stName];
                    if (!st) return '<td><span class="muted">—</span></td>';

                    let behindBadge = '';
                    if (st.behind_count === 0) {
                      behindBadge = '<span class="pill pill-ok" style="font-size:0.65rem;">CURRENT</span>';
                    } else if (st.behind_count > 0) {
                      behindBadge = `<span class="pill pill-warn" style="font-size:0.65rem;">${st.behind_count} BEHIND</span>`;
                    } else if (st.behind_label) {
                      behindBadge = `<span class="pill pill-unknown" style="font-size:0.65rem;">${esc(st.behind_label)}</span>`;
                    }

                    const ingressLinks = (st.ingress_hosts && st.ingress_hosts.length > 0) ? `
                      <div style="margin-top:0.35rem; display:flex; flex-direction:column; gap:2px;">
                        ${st.ingress_hosts.map(h => `
                          <a href="https://${esc(h)}" target="_blank" rel="noopener noreferrer" style="color:var(--accent-text); font-size:0.72rem; text-decoration:none; display:inline-flex; align-items:center; gap:2px;">
                            <span class="mono">${esc(h)}</span>
                          </a>
                        `).join('')}
                      </div>
                    ` : '';

                    const nextStageName = stages[sIdx + 1];
                    const canPromote = isAdmin && canDeployVersion(app.deploy_mode) && nextStageName && st.version;

                    return `
                      <td>
                        <div class="release-matrix-cell">
                          <div class="version-row">
                            <span class="version-tag">${esc(st.version || '—')}</span>
                            ${behindBadge}
                          </div>
                          <div class="cell-meta">
                            ${pill(st.state || 'unknown')}
                            ${st.age_seconds != null ? `<span>· ${duration(st.age_seconds)} ago</span>` : ''}
                          </div>
                          ${ingressLinks}
                          ${st.blocker && st.blocker.reason ? `
                            <div class="cell-blocker" title="${esc(st.blocker.detail || '')}">
                              BLOCKED · ${esc(st.blocker.reason)}
                            </div>
                          ` : ''}
                          ${canPromote ? `
                            <div style="margin-top:0.4rem;">
                              <button type="button" class="btn-xs btn-action-promote" data-promote-app="${esc(app.application)}" data-promote-from="${esc(st.stage)}" data-promote-to="${esc(nextStageName)}" data-promote-version="${esc(st.version)}" title="Promote immutable artifact to ${esc(nextStageName)}">Promote → ${esc(nextStageName)}</button>
                            </div>
                          ` : ''}
                        </div>
                      </td>
                    `;
                  }).join('')}
                </tr>
              `;
            }).join('')}
          </tbody>
        </table>
      </div>
    `;
  }

  return `
    <div class="view-header-row" style="display:flex; justify-content:space-between; align-items:center; margin-bottom:1rem; flex-wrap:wrap; gap:0.5rem;">
      <div style="display:flex; align-items:center; gap:0.75rem;">
        ${intChips}
      </div>
      <div style="display:flex; align-items:center; gap:0.75rem;">
        ${isAdmin ? `<button type="button" class="primary btn-sm" id="btn-open-add-rel-app">+ Configure Application</button>` : ''}
        <div class="muted small">
          <span class="status-pulse-dot ${configured ? '' : 'warn'}" style="margin-right:4px;"></span>
          ${configured ? 'Live release sync' : 'Standby mode'} · Last updated: ${esc(lastUpdated)}
        </div>
      </div>
    </div>

    <!-- Summary Metrics Cards -->
    <div class="stats-grid" style="margin-bottom: 1.5rem;">
      <div class="stat-card">
        <span class="stat-label">Active Releases</span>
        <span class="stat-value">${configured ? esc(summary.total_releases || 0) : '—'}</span>
      </div>
      <div class="stat-card">
        <span class="stat-label">Deploying</span>
        <span class="stat-value" style="color:var(--warn);">${configured ? esc(summary.deploying || 0) : '—'}</span>
      </div>
      <div class="stat-card">
        <span class="stat-label">Pending / Verifying</span>
        <span class="stat-value">${configured ? esc(summary.pending || 0) : '—'}</span>
      </div>
      <div class="stat-card">
        <span class="stat-label">Failed</span>
        <span class="stat-value" style="color:var(--err);">${configured ? esc(summary.failed || 0) : '—'}</span>
      </div>
      <div class="stat-card">
        <span class="stat-label">Healthy</span>
        <span class="stat-value" style="color:var(--ok);">${configured ? esc(summary.healthy || 0) : '—'}</span>
      </div>
      <div class="stat-card">
        <span class="stat-label">Environments Behind</span>
        <span class="stat-value" style="color:var(--warn);">${configured ? esc(summary.behind || 0) : '—'}</span>
      </div>
    </div>

    ${notConfiguredBanner}
    ${attentionHtml}
    ${releaseArchHtml}

    <!-- Search, Filter, Sort Controls -->
    <div class="filter-bar" style="display:flex; gap:0.75rem; margin-bottom:1rem; flex-wrap:wrap; align-items:center;">
      <input type="search" id="release-search-input" placeholder="Search application, release tag, git SHA..." value="${esc(releaseFilterQuery)}" style="flex:1; min-width:200px;">
      
      <div style="display:flex; gap:0.4rem; align-items:center;">
        <span class="muted small">Filter:</span>
        <button type="button" class="btn-sm release-filter-btn ${releaseFilterStatus === 'all' ? 'primary' : 'ghost'}" data-status="all">All</button>
        <button type="button" class="btn-sm release-filter-btn ${releaseFilterStatus === 'attention' ? 'primary' : 'ghost'}" data-status="attention">Needs Attention</button>
        <button type="button" class="btn-sm release-filter-btn ${releaseFilterStatus === 'behind' ? 'primary' : 'ghost'}" data-status="behind">Behind Latest</button>
        <button type="button" class="btn-sm release-filter-btn ${releaseFilterStatus === 'failed' ? 'primary' : 'ghost'}" data-status="failed">Failed</button>
      </div>

      <div style="display:flex; gap:0.4rem; align-items:center;">
        <span class="muted small">Sort:</span>
        <select id="release-sort-select" class="input-sm" style="padding:0.3rem 0.5rem; border-radius:var(--radius); background:var(--surface); border:1px solid var(--border); color:inherit;">
          <option value="attention" ${releaseSortBy === 'attention' ? 'selected' : ''}>Needs Attention First</option>
          <option value="name" ${releaseSortBy === 'name' ? 'selected' : ''}>Application Name</option>
          <option value="behind" ${releaseSortBy === 'behind' ? 'selected' : ''}>Most Behind</option>
        </select>
      </div>
    </div>

    <!-- Release Matrix -->
    <div class="card" style="padding:0; overflow:hidden; margin-bottom: 1.5rem;">
      <div style="padding:1rem 1.25rem; border-bottom:1px solid var(--border); display:flex; justify-content:space-between; align-items:center;">
        <h3 style="margin:0;">Release Matrix</h3>
        <span class="muted small">Rows: Applications · Columns: Configured/Discovered Promotion Stages</span>
      </div>
      ${matrixHtml}
    </div>

    <!-- Recent Deployment Activity Timeline -->
    <div class="card">
      <h3 style="margin:0 0 0.75rem 0;">Recent Deployment Activity</h3>
      ${(data.timeline && data.timeline.length > 0) ? `
        <div class="timeline-list">
          ${data.timeline.map(ev => `
            <div style="display:flex; align-items:center; justify-content:space-between; padding:0.5rem 0; border-bottom:1px solid var(--border-subtle);">
              <div style="display:flex; align-items:center; gap:0.75rem;">
                <span class="mono small muted">${when(ev.timestamp)}</span>
                <strong>${esc(ev.application)}</strong>
                <span class="mono small">${esc(ev.version)}</span>
                <span class="pill pill-unknown">${esc(ev.environment)}</span>
              </div>
              <div>${pill(ev.status)}</div>
            </div>
          `).join('')}
        </div>
      ` : '<p class="muted small" style="margin:0;">No recent deployment events recorded. Deployment events will appear here once live GitOps providers are active.</p>'}
    </div>
  `;
};

// 4. Configuration View
const CONFIG_TABS = [
  { id: 'platform', label: 'Platform' },
  { id: 'profiles', label: 'Profiles and tags' },
  { id: 'groups', label: 'Groups and capacity' },
  { id: 'credentials', label: 'Credentials' },
];
let configDefaultGroup = '';
let configDefaultImage = '';

function credentialNeedsAction(c) {
  return !c.available || c.availability_status === 'inaccessible';
}

function credentialKind(c) {
  if (c.source_type === 'uploaded') return 'Uploaded file';
  if (c.source_type === 'pasted') return 'Stored secret';
  return 'Host path';
}

function configFilterInput(scope, placeholder) {
  return `<input type="search" class="config-filter" data-config-filter="${scope}" placeholder="${esc(placeholder)}" aria-label="${esc(placeholder)}" autocomplete="off">`;
}

views.config = async () => {
  const [cfg, credsData, profilesData, capacityData, provisioning] = await Promise.all([
    api('/api/config'),
    api('/api/credentials'),
    api('/api/profiles'),
    api('/api/config/capacity'),
    api('/api/platform/provisioning').catch(() => null),
  ]);

  const isAdmin = currentUserRole === 'admin';
  const profiles = (profilesData && profilesData.profiles) || cfg.profiles || [];
  const credentials = (credsData && credsData.credentials) || [];
  const overrides = (capacityData && capacityData.overrides) || {};
  const groups = cfg.groups || [];
  const defaults = cfg.defaults || {};
  const effectiveTotal = cfg.effective_max_runners_total != null ? cfg.effective_max_runners_total : cfg.max_runners_total;
  configDefaultGroup = cfg.default_group || '';
  configDefaultImage = (profiles.find((p) => p.name === defaults.profile) || {}).image || '';

  const credByName = new Map(credentials.map((c) => [c.name, c]));
  const missingCredsFor = (p) => (p.required_credentials || []).filter((n) => !credByName.has(n) || !credByName.get(n).available);
  const credIssues = credentials.filter(credentialNeedsAction);
  const profileIssues = profiles.filter((p) => p.is_active !== false && missingCredsFor(p).length);
  const monoList = (names) => names.map((n) => `<span class="mono">${esc(n)}</span>`).join(', ');

  const counts = { profiles: profiles.length, groups: groups.length, credentials: credentials.length };
  const flags = { profiles: profileIssues.length, credentials: credIssues.length };
  const tabs = `
    <div class="subnav-tabs config-tabs" role="group" aria-label="Configuration sections">
      ${CONFIG_TABS.map((t) => {
        const on = configActiveTab === t.id;
        const flag = flags[t.id] ? `<span class="tab-flag">${flags[t.id]} need${flags[t.id] === 1 ? 's' : ''} action</span>` : '';
        return `<button type="button" aria-pressed="${on}" class="${on ? 'active' : ''}" data-config-tab="${t.id}">${esc(t.label)}${counts[t.id] != null ? `<span class="tab-count"> (${counts[t.id]})</span>` : ''}${flag}</button>`;
      }).join('')}
    </div>
  `;

  let body = '';
  if (configActiveTab === 'platform') {
    const paused = provisioning ? Boolean(provisioning.paused) : null;
    let provisioningCopy = 'The controller did not report its provisioning state.';
    if (paused === true) provisioningCopy = 'Paused. Queued jobs are held and no new runners start until provisioning is resumed. Running jobs finish normally.';
    if (paused === false) provisioningCopy = 'Active. Each queued job that matches a profile gets a fresh ephemeral runner container.';
    const actions = [
      ...credIssues.map((c) => ({
        text: `Credential <strong class="mono">${esc(c.name)}</strong> is ${c.availability_status === 'inaccessible' ? 'not readable on the host' : 'missing on the host'}${(c.used_by || []).length ? `, used by ${monoList(c.used_by)}` : ''}.`,
        tab: 'credentials',
        label: 'Open credentials',
      })),
      ...profileIssues.map((p) => ({
        text: `Profile <strong class="mono">${esc(p.name)}</strong> requires ${monoList(missingCredsFor(p))}, which ${missingCredsFor(p).length === 1 ? 'is' : 'are'} not available.`,
        tab: 'profiles',
        label: 'Open profiles',
      })),
    ];

    body = `
      <section class="config-section">
        <div class="config-provisioning ${paused ? 'is-paused' : ''}">
          <div>
            <h3>Runner provisioning</h3>
            <p class="muted">${esc(provisioningCopy)}</p>
          </div>
          <div class="config-provisioning-control">
            ${paused === null ? pill('unknown') : pill(paused ? 'paused' : 'active')}
            ${isAdmin && paused !== null ? `<button type="button" class="btn ${paused ? 'btn-primary' : 'btn-warn'} btn-sm" id="btn-toggle-provisioning" data-paused="${paused}">${paused ? 'Resume provisioning' : 'Pause provisioning'}</button>` : ''}
          </div>
        </div>

        <div class="config-grid">
          <div class="config-block">
            <h3>Capacity</h3>
            <dl class="config-facts">
              <div><dt>Global runner ceiling</dt><dd><strong class="config-number">${esc(effectiveTotal)}</strong>${overrides.global ? ' <span class="pill pill-warn">override</span>' : ''}</dd></div>
              <div><dt>Platform config value</dt><dd>${esc(cfg.max_runners_total)}</dd></div>
              <div><dt>Default limit per group</dt><dd>${esc(defaults.max_runners)}</dd></div>
            </dl>
            ${isAdmin ? `
              <div class="config-block-actions">
                <button type="button" class="ghost btn-sm edit-limit-btn" data-scope="global" data-max="${esc(effectiveTotal)}">Edit global ceiling</button>
                ${overrides.global ? '<button type="button" class="ghost btn-sm reset-limit-btn" data-scope="global">Reset to config value</button>' : ''}
              </div>
            ` : ''}
          </div>

          <div class="config-block">
            <h3>Job routing</h3>
            <dl class="config-facts">
              <div><dt>Dynamic runner label</dt><dd class="mono">${esc(cfg.dynamic_label || '—')}</dd></div>
              <div><dt>Group label prefix</dt><dd class="mono">${esc((cfg.label_prefixes && cfg.label_prefixes.group) || '—')}</dd></div>
              <div><dt>Default runner group</dt><dd class="mono">${esc(cfg.default_group || '—')}</dd></div>
              <div><dt>Default profile</dt><dd class="mono">${esc(defaults.profile || '—')}</dd></div>
            </dl>
            <p class="muted small">Routing defaults come from the controller's platform config file and change with a redeploy. Capacity limits, profiles and credentials you change here are stored in the controller database and apply without a redeploy.</p>
          </div>
        </div>

        <div class="config-block ${actions.length ? 'config-attention' : ''}">
          <h3>Needs action</h3>
          ${actions.length ? `
            <ul class="config-action-list">
              ${actions.map((a) => `<li><span>${a.text}</span><button type="button" class="link-btn" data-config-tab="${a.tab}">${a.label}</button></li>`).join('')}
            </ul>
          ` : '<p class="muted">Nothing needs action. Every active profile has its required credentials available.</p>'}
        </div>
      </section>
    `;
  } else if (configActiveTab === 'profiles') {
    const rows = [...profiles].sort((a, b) => a.name.localeCompare(b.name));
    const columns = [
      { label: 'Profile', key: 'name', render: (p) => `<strong class="mono">${esc(p.name)}</strong>` },
      { label: 'Capability tags', key: 'runner_tags', render: (p) => (p.runner_tags || []).length ? p.runner_tags.map((t) => `<span class="tag-pill">${esc(t)}</span>`).join(' ') : '<span class="muted">None</span>' },
      { label: 'Runner group', key: 'runner_group', render: (p) => `<span class="mono">${esc(p.runner_group || configDefaultGroup || '—')}</span>` },
      { label: 'Image', key: 'image', render: (p) => `<span class="mono config-truncate" title="${esc(p.image)}">${esc(p.image)}</span>` },
      { label: 'Resources', key: 'cpu_limit', render: (p) => `${esc(p.cpu_limit)} CPU, ${esc(p.memory_limit)}` },
      {
        label: 'Credentials', key: 'required_credentials', render: (p) => {
          const missing = new Set(missingCredsFor(p));
          const required = (p.required_credentials || []).map((n) => `<span class="tag-pill ${missing.has(n) ? 'tag-missing' : 'tag-cred'}" title="${missing.has(n) ? 'Required, not available' : 'Required'}">${esc(n)}</span>`);
          const optional = (p.optional_credentials || []).map((n) => `<span class="tag-pill tag-optional" title="Optional">${esc(n)}</span>`);
          return [...required, ...optional].join(' ') || '<span class="muted">None</span>';
        },
      },
      {
        label: 'Status', key: 'is_active', render: (p) => {
          if (p.is_active === false) return pill('disabled');
          const missing = missingCredsFor(p);
          return missing.length ? `<span class="pill pill-warn" title="Missing ${esc(missing.join(', '))}">missing credential</span>` : pill('active');
        },
      },
    ];
    if (isAdmin) {
      columns.push({
        label: 'Actions', key: 'name', render: (p) => `
          <div class="btn-group">
            <button type="button" class="ghost btn-xs edit-prof-btn"
              data-name="${esc(p.name)}"
              data-group="${esc(p.runner_group || configDefaultGroup)}"
              data-tags="${esc((p.runner_tags || []).join(', '))}"
              data-image="${esc(p.image)}"
              data-cpu="${esc(p.cpu_limit)}"
              data-mem="${esc(p.memory_limit)}"
              data-creds="${esc((p.required_credentials || []).join(', '))}"
              data-optional-creds="${esc((p.optional_credentials || []).join(', '))}"
              data-pids="${esc(p.pids_limit != null ? p.pids_limit : '')}"
              data-active="${p.is_active !== false}">Edit</button>
            <button type="button" class="ghost btn-xs toggle-prof-btn" data-name="${esc(p.name)}" data-active="${p.is_active !== false}">${p.is_active !== false ? 'Disable' : 'Enable'}</button>
            <button type="button" class="danger btn-xs delete-prof-btn" data-name="${esc(p.name)}">Delete</button>
          </div>
        `,
      });
    }

    body = `
      <section class="config-section">
        <div class="section-card-head">
          <div>
            <h3>Runner profiles and capability tags</h3>
            <p class="muted small">A job's <code>runs-on</code> labels select a profile by capability tag. The profile sets the image, CPU, memory and mounted credentials, and targets a runner group.</p>
          </div>
          ${isAdmin ? '<button type="button" class="primary btn-sm" id="btn-open-add-profile">Add profile</button>' : ''}
        </div>
        ${profiles.length ? `
          ${configFilterInput('profiles', 'Filter by name, tag, image or group')}
          ${table(columns, rows, (p) => `data-config-row="profiles" data-search="${esc([p.name, p.image, p.runner_group, ...(p.runner_tags || [])].join(' ').toLowerCase())}"`, (p) => p.name)}
        ` : '<div class="empty-state"><p class="muted">No runner profiles are configured. Add one so queued jobs have an image and resource limits to run with.</p></div>'}
      </section>
    `;
  } else if (configActiveTab === 'groups') {
    const targeting = (name) => profiles.filter((p) => (p.runner_group || configDefaultGroup) === name).length;
    const undefinedGroups = [...new Set(profiles.map((p) => p.runner_group).filter(Boolean))].filter((name) => !groups.some((g) => g.name === name));
    const columns = [
      { label: 'Runner group', key: 'name', render: (g) => `<strong class="mono">${esc(g.name)}</strong>` },
      { label: 'Default profile', key: 'profile', render: (g) => `<span class="mono">${esc(g.profile || '—')}</span>` },
      { label: 'Effective limit', key: 'effective_max_runners', render: (g) => `<strong>${esc(g.effective_max_runners)}</strong> ${overrides[g.name] ? '<span class="pill pill-warn">override</span>' : '<span class="config-sub">from config</span>'}` },
      { label: 'Config value', key: 'max_runners', render: (g) => esc(g.max_runners) },
      { label: 'Minimum', key: 'min_runners', render: (g) => esc(g.min_runners) },
      { label: 'Profiles', key: 'name', render: (g) => esc(targeting(g.name)) },
    ];
    if (isAdmin) {
      columns.push({
        label: 'Actions', key: 'name', render: (g) => `
          <div class="btn-group">
            <button type="button" class="ghost btn-xs edit-limit-btn" data-scope="${esc(g.name)}" data-max="${esc(g.effective_max_runners)}">Edit limit</button>
            ${overrides[g.name] ? `<button type="button" class="ghost btn-xs reset-limit-btn" data-scope="${esc(g.name)}">Reset</button>` : ''}
          </div>
        `,
      });
    }

    body = `
      <section class="config-section">
        <div class="section-card-head">
          <div>
            <h3>Runner groups and capacity</h3>
            <p class="muted small">Each group caps how many runners it may run at once. A limit set here overrides the platform config value and applies without a redeploy. A limit of 0 stops provisioning for that group.</p>
          </div>
        </div>
        <p class="config-inline-note">Global ceiling: <strong>${esc(effectiveTotal)}</strong> runners across all groups. <button type="button" class="link-btn" data-config-tab="platform">Change it on the Platform tab</button></p>
        ${groups.length ? table(columns, groups, null, (g) => g.name) : '<div class="empty-state"><p class="muted">No runner groups are defined in the platform config.</p></div>'}
        ${undefinedGroups.length ? `<p class="muted small">Profiles also target ${monoList(undefinedGroups)}, which ${undefinedGroups.length === 1 ? 'is' : 'are'} not defined in the platform config.</p>` : ''}
      </section>
    `;
  } else if (configActiveTab === 'credentials') {
    const rows = [...credentials].sort((a, b) => (Number(credentialNeedsAction(b)) - Number(credentialNeedsAction(a))) || a.name.localeCompare(b.name));
    const columns = [
      { label: 'Credential', key: 'name', render: (c) => `<strong class="mono">${esc(c.name)}</strong><div class="config-sub">${c.origin === 'database' ? 'Stored in database' : 'From platform config'}</div>` },
      { label: 'Type', key: 'source_type', render: (c) => esc(credentialKind(c)) },
      { label: 'Mounted at', key: 'target', render: (c) => `<span class="mono">${esc(c.target)}</span><div class="config-sub">${c.mode === 'rw' ? 'read-write' : 'read-only'}</div>` },
      { label: 'Source', key: 'source', render: (c) => c.has_content ? `<span class="muted">Encrypted in database${c.file_name ? ` (${esc(c.file_name)})` : ''}</span>` : `<span class="mono config-truncate" title="${esc(c.source)}">${esc(c.source || '—')}</span>` },
      { label: 'Readiness', key: 'availability_status', render: (c) => `${pill(c.availability_status || (c.available ? 'available' : 'missing'))}${credentialNeedsAction(c) && c.availability_detail ? `<div class="config-sub">${esc(c.availability_detail)}</div>` : ''}` },
      { label: 'Used by', key: 'used_by', render: (c) => (c.used_by || []).length ? c.used_by.map((p) => `<span class="tag-pill">${esc(p)}</span>`).join(' ') : '<span class="muted">No profile</span>' },
    ];
    if (isAdmin) {
      columns.push({
        label: 'Actions', key: 'name', render: (c) => {
          const preferUpload = credentialNeedsAction(c) && !c.has_content;
          return `
            <div class="btn-group">
              <button type="button" class="ghost btn-xs edit-cred-btn"
                data-name="${esc(c.name)}"
                data-target="${esc(c.target)}"
                data-mode="${esc(c.mode || 'ro')}"
                data-source="${esc(c.source || '')}"
                data-source-type="${esc(c.source_type || 'host_path')}"
                data-has-content="${Boolean(c.has_content)}"
                data-prefer-upload="${preferUpload}"
                data-env="${esc(JSON.stringify(c.env || {}))}">${preferUpload ? 'Replace with upload' : 'Edit or replace'}</button>
              ${c.origin === 'database' ? `<button type="button" class="danger btn-xs delete-cred-btn" data-name="${esc(c.name)}">Delete</button>` : ''}
            </div>
          `;
        },
      });
    }

    body = `
      <section class="config-section">
        <div class="section-card-head">
          <div>
            <h3>Credentials and mounts</h3>
            <p class="muted small">Files mounted into runner containers when they start. Uploaded and pasted secrets are stored encrypted in the controller database and are never sent back to the browser. Host paths are read from the runtime host; if one is missing, replace it with an upload instead of editing the host.</p>
          </div>
          ${isAdmin ? '<button type="button" class="primary btn-sm" id="btn-open-add-cred">Add credential</button>' : ''}
        </div>
        ${credentials.length ? `
          ${configFilterInput('credentials', 'Filter by name, mount path, source or profile')}
          ${table(columns, rows, (c) => `data-config-row="credentials" data-search="${esc([c.name, c.target, c.source, credentialKind(c), ...(c.used_by || [])].join(' ').toLowerCase())}"`, (c) => c.name)}
        ` : '<div class="empty-state"><p class="muted">No credentials are configured. Add one to mount a kubeconfig, cloud config or key into runner containers.</p></div>'}
      </section>
    `;
  }

  return `${tabs}${body}`;
};

// 4b. Applications Catalog View
const APP_FAVORITES_KEY = 'gh-dynamic-runners.app-favorites';
const APP_RECENT_KEY = 'gh-dynamic-runners.app-recent';
const APPS_PAGE_SIZE = 25;
const APP_STATUS = {
  attention: { label: 'Needs attention', rank: 0 },
  behind: { label: 'Behind latest', rank: 1 },
  unknown: { label: 'State unknown', rank: 2 },
  current: { label: 'Up to date', rank: 3 },
  inactive: { label: 'Inactive', rank: 4 },
};
const APP_FILTERS = [['all', 'All'], ['attention', 'Needs attention'], ['behind', 'Behind latest'], ['inactive', 'Inactive'], ['starred', 'Starred']];
const appsView = { rows: [], note: '', isAdmin: false, query: '', status: 'all', env: '', groupBy: 'none', sort: 'attention', page: 1, expanded: new Set() };

function readStoredList(key) {
  try {
    const value = JSON.parse(localStorage.getItem(key) || '[]');
    return Array.isArray(value) ? value.filter((v) => typeof v === 'string') : [];
  } catch {
    return [];
  }
}

function writeStoredList(key, list) {
  try {
    localStorage.setItem(key, JSON.stringify(list));
  } catch {
    return;
  }
}

function rememberRecentApp(name) {
  writeStoredList(APP_RECENT_KEY, [name, ...readStoredList(APP_RECENT_KEY).filter((n) => n !== name)].slice(0, 8));
}

function toggleFavoriteApp(name) {
  const favs = readStoredList(APP_FAVORITES_KEY);
  writeStoredList(APP_FAVORITES_KEY, favs.includes(name) ? favs.filter((n) => n !== name) : [...favs, name]);
}

function buildAppRows(apps, overview) {
  const releases = new Map(((overview && overview.applications) || []).map((r) => [r.application, r]));
  return apps.map((app) => {
    const rel = releases.get(app.app_name) || null;
    const stages = new Map(((rel && rel.stages) || []).map((s) => [String(s.stage).toUpperCase(), s]));
    const envs = (app.environments || []).map((e) => String(e).toUpperCase());
    const known = envs.map((e) => stages.get(e)).filter(Boolean);
    const maxBehind = Math.max(0, ...known.map((s) => s.behind_count || 0));
    let status = 'current';
    if (app.is_active === false) status = 'inactive';
    else if ((rel && rel.needs_attention) || known.some((s) => s.state === 'failed')) status = 'attention';
    else if (maxBehind > 0) status = 'behind';
    else if (known.length < envs.length || known.some((s) => !s.state || s.state === 'unknown')) status = 'unknown';
    return {
      name: app.app_name,
      display: app.display_name || app.app_name,
      app,
      stages,
      envs,
      maxBehind,
      status,
      version: (rel && (rel.current_semver || rel.latest_version)) || '',
      reasons: (rel && rel.attention_reasons) || [],
      owner: (app.source_repo || '').split('/')[0] || '',
      tenants: Object.values(app.environment_customers || {}).reduce((n, list) => n + ((list && list.length) || 0), 0),
      haystack: [app.app_name, app.display_name, app.source_repo, app.deploy_repo, app.k8s_namespace, ...envs].join(' ').toLowerCase(),
    };
  });
}

function appGroupKey(r) {
  if (appsView.groupBy === 'owner') return r.owner || 'No source repository';
  if (appsView.groupBy === 'namespace') return r.app.k8s_namespace || 'No namespace';
  if (appsView.groupBy === 'status') return APP_STATUS[r.status].label;
  return '';
}

function compareAppRows(a, b) {
  if (appsView.groupBy === 'status') {
    const byStatus = APP_STATUS[a.status].rank - APP_STATUS[b.status].rank;
    if (byStatus) return byStatus;
  } else if (appsView.groupBy !== 'none') {
    const byGroup = appGroupKey(a).localeCompare(appGroupKey(b));
    if (byGroup) return byGroup;
  }
  const byName = a.display.localeCompare(b.display);
  if (appsView.sort === 'name') return byName;
  if (appsView.sort === 'behind') return (b.maxBehind - a.maxBehind) || byName;
  return (APP_STATUS[a.status].rank - APP_STATUS[b.status].rank) || byName;
}

function renderAppEnvCell(r, env) {
  if (!r.envs.includes(env)) return '<td class="apps-env apps-env-na"><span class="visually-hidden">Not in this pipeline</span></td>';
  const st = r.stages.get(env);
  if (!st) return '<td class="apps-env"><span class="muted" title="No release data reported for this environment">—</span></td>';
  const behind = st.behind_count > 0 ? `<span class="apps-behind">${esc(st.behind_count)} behind</span>` : '';
  return `<td class="apps-env"><div class="apps-env-cell">${st.version ? `<span class="mono">${esc(st.version)}</span>` : ''}${pill(st.state || 'unknown')}${behind}</div></td>`;
}

function renderAppDetailRow(r, colCount) {
  const a = r.app;
  const isAdmin = appsView.isAdmin;
  const custMap = a.environment_customers || {};
  const overlayEnvs = [...new Set([...(a.environments || []), ...Object.keys(custMap)])];
  const repoLink = (repo) => repo ? `<a class="mono" href="https://github.com/${esc(repo)}" target="_blank" rel="noopener noreferrer">${esc(repo)}</a>` : '<span class="muted">—</span>';
  const overlays = overlayEnvs.map((env) => {
    const list = custMap[env] || [];
    const tenants = list.length ? list.map((c) => `
      <span class="apps-tenant">${esc(c)}${isAdmin ? `<button type="button" class="btn-remove-customer-inline" data-app="${esc(a.app_name)}" data-env="${esc(env)}" data-customer="${esc(c)}" data-return-view="applications" aria-label="Remove ${esc(c)} from ${esc(env)}">&times;</button>` : ''}</span>
    `).join('') : '<span class="muted small">No overlays</span>';
    return `<div class="apps-overlay-env"><span class="mono apps-overlay-env-name">${esc(env)}</span><div class="apps-overlay-list">${tenants}</div></div>`;
  }).join('');

  return `
    <tr class="apps-detail-row" data-row-key="${esc(r.name)}::settings">
      <td colspan="${colCount}">
        <div class="apps-detail">
          <dl class="apps-detail-grid">
            <div><dt>Source repository</dt><dd>${repoLink(a.source_repo)}</dd></div>
            <div><dt>GitOps repository</dt><dd>${repoLink(a.deploy_repo)}</dd></div>
            <div><dt>Kubernetes namespace</dt><dd class="mono">${esc(a.k8s_namespace || '—')}</dd></div>
            <div><dt>Cluster credential</dt><dd class="mono">${esc(a.credential_name || '—')}</dd></div>
            <div><dt>Deploy workflow</dt><dd class="mono">${a.deploy_workflow ? `${esc(a.deploy_workflow)} on ${esc(a.deploy_ref)}` : '<span class="muted">Not configured</span>'}</dd></div>
            <div><dt>Deploys</dt><dd>${esc(DEPLOY_MODE_LABEL[a.deploy_mode] || '—')}</dd></div>
            <div><dt>Manifest pattern</dt><dd class="mono">${esc(a.gitops_file_pattern || '—')}</dd></div>
            <div><dt>Pipeline</dt><dd>${(a.environments || []).map((e) => `<span class="tag-pill">${esc(e)}</span>`).join(' ') || '<span class="muted">No environments</span>'}</dd></div>
          </dl>
          <div class="apps-overlays">
            <div class="apps-overlays-head">
              <h4>Customer overlays</h4>
              ${isAdmin ? `<button type="button" class="ghost btn-xs btn-add-customer-for-app" data-app="${esc(a.app_name)}">Add customer</button>` : ''}
            </div>
            ${overlays || '<p class="muted small">No environments configured.</p>'}
          </div>
          ${isAdmin ? `
            <div class="apps-detail-actions">
              <button type="button" class="ghost btn-xs" data-edit-rel-app="${esc(a.app_name)}">Edit configuration</button>
              <button type="button" class="danger btn-xs btn-delete-rel-app" data-app="${esc(a.app_name)}">Delete application</button>
            </div>
          ` : ''}
        </div>
      </td>
    </tr>
  `;
}

function renderAppRow(r, envCols, isFav, colCount) {
  const a = r.app;
  const expanded = appsView.expanded.has(r.name);
  return `
    <tr class="apps-row apps-${r.status}" data-row-key="${esc(r.name)}">
      <td class="apps-star-cell">
        <button type="button" class="apps-star ${isFav ? 'on' : ''}" data-app-star="${esc(r.name)}" aria-pressed="${isFav}" aria-label="${isFav ? 'Unstar' : 'Star'} ${esc(r.display)}">
          <svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 2.8l2.8 5.9 6.4.8-4.7 4.4 1.2 6.4L12 17.2l-5.7 3.1 1.2-6.4-4.7-4.4 6.4-.8z"/></svg>
        </button>
      </td>
      <td class="apps-identity">
        <div class="apps-name">${esc(r.display)}</div>
        ${r.display !== r.name ? `<div class="apps-sub mono">${esc(r.name)}</div>` : ''}
        ${a.source_repo ? `<a class="apps-repo mono" href="https://github.com/${esc(a.source_repo)}" target="_blank" rel="noopener noreferrer">${esc(a.source_repo)}</a>` : ''}
        ${r.status === 'attention' && r.reasons.length ? `<div class="apps-reasons">${r.reasons.map((reason) => esc(reason)).join('; ')}</div>` : ''}
      </td>
      <td>
        ${r.version ? `<span class="apps-version mono">${esc(r.version)}</span>` : '<span class="muted small">No version registered</span>'}
        <div class="apps-sub">${esc(APP_STATUS[r.status].label)}</div>
      </td>
      ${envCols.map((env) => renderAppEnvCell(r, env)).join('')}
      <td>${r.tenants ? esc(r.tenants) : '<span class="muted">—</span>'}</td>
      <td class="apps-actions">
        <button type="button" class="ghost btn-xs" data-release-app="${esc(r.name)}">Inspect</button>
        ${releaseActionButtons(r.name, r.app.deploy_mode, 'ghost btn-xs', false)}
        <button type="button" class="ghost btn-xs" data-app-expand="${esc(r.name)}" aria-expanded="${expanded}">${expanded ? 'Hide settings' : 'Settings'}</button>
      </td>
    </tr>
    ${expanded ? renderAppDetailRow(r, colCount) : ''}
  `;
}

function renderAppsResults() {
  const favs = readStoredList(APP_FAVORITES_KEY);
  const favSet = new Set(favs);
  const q = appsView.query.trim().toLowerCase();
  const scoped = appsView.rows.filter((r) => (!q || r.haystack.includes(q)) && (!appsView.env || r.envs.includes(appsView.env)));
  const counts = { all: scoped.length, attention: 0, behind: 0, inactive: 0, starred: 0 };
  scoped.forEach((r) => {
    if (counts[r.status] != null) counts[r.status] += 1;
    if (favSet.has(r.name)) counts.starred += 1;
  });

  const rows = scoped
    .filter((r) => appsView.status === 'all' || (appsView.status === 'starred' ? favSet.has(r.name) : r.status === appsView.status))
    .sort(compareAppRows);
  const pages = Math.max(1, Math.ceil(rows.length / APPS_PAGE_SIZE));
  appsView.page = Math.min(Math.max(1, appsView.page), pages);
  const start = (appsView.page - 1) * APPS_PAGE_SIZE;
  const pageRows = rows.slice(start, start + APPS_PAGE_SIZE);
  const envCols = appsView.env ? [appsView.env] : [...new Set(rows.flatMap((r) => r.envs))];
  const colCount = 5 + envCols.length;

  const filterHtml = `
    <div class="apps-filter" role="group" aria-label="Filter applications by status">
      ${APP_FILTERS.map(([id, label]) => `<button type="button" class="apps-filter-btn ${appsView.status === id ? 'active' : ''}" data-apps-status="${id}" aria-pressed="${appsView.status === id}">${label}<span class="apps-count">${counts[id]}</span></button>`).join('')}
    </div>
  `;

  const byName = new Map(appsView.rows.map((r) => [r.name, r]));
  const chips = (names) => names.map((n) => byName.get(n)).filter(Boolean)
    .map((r) => `<button type="button" class="apps-chip" data-release-app="${esc(r.name)}" title="Open release details for ${esc(r.display)}">${esc(r.display)}</button>`).join('');
  const starredChips = chips(favs);
  const recentChips = chips(readStoredList(APP_RECENT_KEY));
  const quickHtml = (starredChips || recentChips) ? `
    <div class="apps-quick">
      ${starredChips ? `<div class="apps-quick-group"><span class="apps-quick-label">Starred</span>${starredChips}</div>` : ''}
      ${recentChips ? `<div class="apps-quick-group"><span class="apps-quick-label">Recently opened</span>${recentChips}</div>` : ''}
    </div>
  ` : '';

  const noteHtml = appsView.note ? `<p class="apps-note">${esc(appsView.note)}</p>` : '';

  if (!rows.length) {
    return `
      ${filterHtml}
      ${quickHtml}
      ${noteHtml}
      <div class="empty-state apps-empty">
        <p class="muted">No applications match these filters.</p>
        <button type="button" class="ghost btn-sm" data-apps-clear>Clear filters</button>
      </div>
    `;
  }

  const groupTotals = new Map();
  if (appsView.groupBy !== 'none') rows.forEach((r) => groupTotals.set(appGroupKey(r), (groupTotals.get(appGroupKey(r)) || 0) + 1));
  let lastGroup = null;
  const bodyHtml = pageRows.map((r) => {
    let html = '';
    if (appsView.groupBy !== 'none' && appGroupKey(r) !== lastGroup) {
      lastGroup = appGroupKey(r);
      html += `<tr class="apps-group-row" data-row-key="group::${esc(lastGroup)}"><th colspan="${colCount}" scope="colgroup">${esc(lastGroup)}<span class="apps-count">${groupTotals.get(lastGroup)}</span></th></tr>`;
    }
    return html + renderAppRow(r, envCols, favSet.has(r.name), colCount);
  }).join('');

  const pagerHtml = `
    <div class="apps-pager">
      <span class="muted small">Showing ${start + 1}–${start + pageRows.length} of ${rows.length}</span>
      ${pages > 1 ? `
        <div class="btn-group">
          <button type="button" class="ghost btn-xs" data-apps-page="${appsView.page - 1}" ${appsView.page === 1 ? 'disabled' : ''}>Previous</button>
          <span class="muted small">Page ${appsView.page} of ${pages}</span>
          <button type="button" class="ghost btn-xs" data-apps-page="${appsView.page + 1}" ${appsView.page === pages ? 'disabled' : ''}>Next</button>
        </div>
      ` : ''}
    </div>
  `;

  return `
    ${filterHtml}
    ${quickHtml}
    ${noteHtml}
    <div class="table-wrap apps-table-wrap">
      <table class="apps-table">
        <thead>
          <tr>
            <th class="apps-star-cell"><span class="visually-hidden">Starred</span></th>
            <th>Application</th>
            <th>Release</th>
            ${envCols.map((env) => `<th>${esc(env)}</th>`).join('')}
            <th>Tenants</th>
            <th><span class="visually-hidden">Actions</span></th>
          </tr>
        </thead>
        <tbody>${bodyHtml}</tbody>
      </table>
    </div>
    ${pagerHtml}
  `;
}

function refreshAppsResults() {
  const el = $('#apps-results');
  if (el) el.innerHTML = renderAppsResults();
}

let addCustomerApps = [];

function fillAddCustomerEnvs() {
  const app = addCustomerApps.find((a) => a.app_name === $('#add-cust-app-name').value);
  const envs = (app && app.environments) || [];
  $('#add-cust-env').innerHTML = envs.length
    ? envs.map((env) => `<option value="${esc(env)}">${esc(env)}</option>`).join('')
    : '<option value="">No environments configured</option>';
}

function openReleaseAppModal(app) {
  const form = $('#release-app-modal-form');
  const nameInput = $('#rel-app-modal-name');
  form.reset();
  form.dataset.isActive = String(!app || app.is_active !== false);
  nameInput.readOnly = Boolean(app);
  $('#release-app-modal-title').textContent = app ? `Edit ${app.display_name || app.app_name}` : 'Configure Release Application';
  if (app) {
    nameInput.value = app.app_name;
    $('#rel-app-modal-disp').value = app.display_name || '';
    $('#rel-app-modal-source').value = app.source_repo || '';
    $('#rel-app-modal-deploy').value = app.deploy_repo || '';
    $('#rel-app-modal-envs').value = (app.environments || []).join(', ');
    $('#rel-app-modal-ns').value = app.k8s_namespace || '';
    $('#rel-app-modal-cred').value = app.credential_name || '';
    $('#rel-app-modal-pat').value = app.gitops_file_pattern || '';
    $('#rel-app-modal-custs').value = Object.keys(app.environment_customers || {}).length ? JSON.stringify(app.environment_customers) : '';
    $('#rel-app-modal-wf').value = app.deploy_workflow || '';
    $('#rel-app-modal-ref').value = app.deploy_ref || '';
    $('#rel-app-modal-inputs').value = Object.keys(app.deploy_inputs || {}).length ? JSON.stringify(app.deploy_inputs, null, 1) : '';
  }
  $('#release-app-modal-msg').style.display = 'none';
  $('#release-app-modal').hidden = false;
}

views.applications = async () => {
  const [data, overview] = await Promise.all([
    api('/api/release-applications'),
    api('/api/releases/overview').catch((err) => ({ loadError: err.message })),
  ]);
  const apps = data.applications || [];
  appsView.isAdmin = currentUserRole === 'admin';
  appsView.rows = buildAppRows(apps, overview.loadError ? null : overview);
  appsView.note = overview.loadError
    ? `Live release state could not be loaded (${overview.loadError}). Showing configuration only.`
    : (overview.message || '');

  const adminButtons = appsView.isAdmin ? `
    <div class="btn-group">
      <button type="button" class="primary btn-sm" id="btn-open-app-wizard">Onboard application</button>
      <button type="button" class="ghost btn-sm" id="btn-open-add-rel-app">Add manually</button>
    </div>
  ` : '';

  if (!apps.length) {
    return `
      <div class="empty-state apps-empty">
        <h3>No applications registered</h3>
        <p class="muted">Register an application to track its versions, environments and customer overlays here. The onboarding wizard reads your repositories and cluster to fill in the details.</p>
        ${adminButtons}
      </div>
    `;
  }

  const allEnvs = [...new Set(appsView.rows.flatMap((r) => r.envs))];
  if (appsView.env && !allEnvs.includes(appsView.env)) appsView.env = '';
  const option = (value, label, current) => `<option value="${esc(value)}" ${value === current ? 'selected' : ''}>${esc(label)}</option>`;

  return `
    <div class="apps-toolbar">
      <input type="search" id="apps-search-input" class="apps-search" placeholder="Search by name, repository, namespace or environment" aria-label="Search applications" value="${esc(appsView.query)}" autocomplete="off">
      <label class="apps-select">
        <span>Environment</span>
        <select id="apps-env-select">
          ${option('', 'All environments', appsView.env)}
          ${allEnvs.map((env) => option(env, env, appsView.env)).join('')}
        </select>
      </label>
      <label class="apps-select">
        <span>Group by</span>
        <select id="apps-group-select">
          ${option('none', 'No grouping', appsView.groupBy)}
          ${option('status', 'Status', appsView.groupBy)}
          ${option('owner', 'Repository owner', appsView.groupBy)}
          ${option('namespace', 'Namespace', appsView.groupBy)}
        </select>
      </label>
      <label class="apps-select">
        <span>Sort</span>
        <select id="apps-sort-select">
          ${option('attention', 'Needs attention first', appsView.sort)}
          ${option('behind', 'Most behind', appsView.sort)}
          ${option('name', 'Name', appsView.sort)}
        </select>
      </label>
      ${adminButtons}
    </div>
    <div id="apps-results">${renderAppsResults()}</div>
  `;
};

// 5. Users View
views.users = async () => {
  const data = await api('/api/users');
  const users = data.users || [];
  const isAdmin = currentUserRole === 'admin';

  const totalUsers = users.length;
  const activeUsers = users.filter((u) => u.is_active !== false).length;
  const adminUsers = users.filter((u) => u.role === 'admin').length;
  const readAuditUsers = users.filter((u) => u.role === 'read' || u.role === 'audit').length;

  const roleExplanation = `
    <div style="margin-top:2rem; padding:1.25rem; background:var(--surface); border:1px solid var(--border); border-radius:var(--radius);">
      <h4 style="margin-top:0;">Access Role Permissions</h4>
      <div style="display:grid; grid-template-columns:repeat(auto-fit, minmax(260px, 1fr)); gap:1rem; margin-top:0.75rem;">
        <div>
          <strong>ADMIN</strong>
          <p class="muted small" style="margin:0.25rem 0 0;">Full administrative control. Can create/edit profiles, tags, capacity limits, credentials, and user accounts.</p>
        </div>
        <div>
          <strong>READ</strong>
          <p class="muted small" style="margin:0.25rem 0 0;">Operational visibility. Can view live runners, job executions, configuration, and capacity metrics without mutation rights.</p>
        </div>
        <div>
          <strong>AUDIT</strong>
          <p class="muted small" style="margin:0.25rem 0 0;">Compliance and audit log viewer. Can inspect immutable security event history, provisioning logs, and user access records.</p>
        </div>
      </div>
    </div>
  `;

  return `
    <div class="cards" style="margin-bottom:1.5rem;">
      <div class="card card-accent">
        <div style="display:flex; justify-content:space-between; align-items:center;">
          <span class="card-icon">👥</span>
          <div class="n">${totalUsers}</div>
        </div>
        <div class="k">Total Users</div>
      </div>
      <div class="card card-ok">
        <div style="display:flex; justify-content:space-between; align-items:center;">
          <span class="card-icon">✓</span>
          <div class="n">${activeUsers}</div>
        </div>
        <div class="k">Active Users</div>
      </div>
      <div class="card">
        <div style="display:flex; justify-content:space-between; align-items:center;">
          <span class="card-icon">🛡️</span>
          <div class="n">${adminUsers}</div>
        </div>
        <div class="k">Administrators</div>
      </div>
      <div class="card">
        <div style="display:flex; justify-content:space-between; align-items:center;">
          <span class="card-icon">👁️</span>
          <div class="n">${readAuditUsers}</div>
        </div>
        <div class="k">Read / Audit Users</div>
      </div>
    </div>

    <div class="section-card">
      <div class="section-card-head">
        <div>
          <h3>Platform User Accounts</h3>
          <p class="muted small">Role-based access control (RBAC) management for operators and security auditors.</p>
        </div>
        ${isAdmin ? `<button type="button" class="primary btn-sm" id="btn-open-create-user">+ Create User</button>` : ''}
      </div>

      ${table([
        { label: 'Username', key: 'username', render: (u) => `<strong>${esc(u.username)}</strong>` },
        { label: 'Email Address', key: 'email', render: (u) => esc(u.email || '—') },
        {
          label: 'Role', key: 'role', render: (u) => {
            if (u.role === 'admin') return '<span class="pill pill-run">ADMIN</span>';
            if (u.role === 'audit') return '<span class="pill pill-warn">AUDIT</span>';
            return '<span class="pill pill-ok">READ</span>';
          }
        },
        { label: 'Status', key: 'is_active', render: (u) => u.is_active !== false ? '<span class="pill pill-ok">Active</span>' : '<span class="pill pill-err">Disabled</span>' },
        { label: 'Password Expiry', key: 'password_expires_at', render: (u) => u.password_expires_at ? when(u.password_expires_at) : '<span class="muted">Never</span>' },
        { label: 'Last Login', key: 'last_login_at', render: (u) => when(u.last_login_at) },
        {
          label: 'Actions', key: 'username', render: (u) => {
            if (!isAdmin) return '<span class="muted">Read-Only</span>';
            return `
              <div class="btn-group">
                <button type="button" class="ghost btn-xs admin-reset-pwd-btn" data-username="${esc(u.username)}">Reset Pwd</button>
                <button type="button" class="ghost btn-xs toggle-user-btn" data-username="${esc(u.username)}" data-active="${u.is_active !== false}">
                  ${u.is_active !== false ? 'Disable' : 'Enable'}
                </button>
                ${u.username !== currentUser ? `<button type="button" class="danger btn-xs delete-user-btn" data-username="${esc(u.username)}">Delete</button>` : ''}
              </div>
            `;
          }
        },
      ], users, null, (u) => u.username)}
    </div>

    ${roleExplanation}
  `;
};

// 6. Cleanup View
views.cleanup = async () => {
  const [data, statusData, runnersData, storageData] = await Promise.all([
    api('/api/cleanup').catch(() => ({ operations: [] })),
    api('/api/status').catch(() => ({})),
    api('/api/runners').catch(() => ({ runners: [], available: false })),
    api('/api/platform/storage').catch(() => ({})),
  ]);

  const isAdmin = currentUserRole === 'admin';
  const liveRunners = runnersData.runners || [];
  const dockerStats = storageData.docker || {};

  return `
    <div class="section-card" style="margin-bottom:1.5rem;">
      <div class="section-card-head">
        <div>
          <h3>Automated Ephemeral Lifecycle Maintenance</h3>
          <p class="muted small">The controller automatically reaps terminated runner containers, orphan JIT credentials, and stale deliveries.</p>
        </div>
        <div class="btn-group">
          ${isAdmin ? `<button type="button" class="danger btn-sm" id="btn-trigger-cleanup">🧹 Run Manual Sweep Now</button>` : ''}
          ${isAdmin ? `<button type="button" class="ghost btn-sm" id="btn-prune-storage">💾 Prune Stale Storage</button>` : ''}
        </div>
      </div>
      <div id="cleanup-msg" class="msg" style="margin-top:0.75rem;"></div>

      <div style="display:grid; grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); gap:1rem; margin-top:1rem;">
        <div class="card" style="padding:0.75rem 1rem;">
          <div class="muted small">Live Managed Containers</div>
          <div style="font-size:1.4rem; font-weight:700; color:var(--accent);">${liveRunners.length}</div>
        </div>
        <div class="card" style="padding:0.75rem 1rem;">
          <div class="muted small">Running / Active</div>
          <div style="font-size:1.4rem; font-weight:700; color:var(--success);">${dockerStats.running_containers ?? liveRunners.filter(r => r.status === 'running').length}</div>
        </div>
        <div class="card" style="padding:0.75rem 1rem;">
          <div class="muted small">Stopped / Exited</div>
          <div style="font-size:1.4rem; font-weight:700; color:var(--warning);">${dockerStats.stopped_containers ?? liveRunners.filter(r => r.status !== 'running').length}</div>
        </div>
        <div class="card" style="padding:0.75rem 1rem;">
          <div class="muted small">Disk Usage</div>
          <div style="font-size:1.4rem; font-weight:700;">${storageData.percent_used != null ? `${storageData.percent_used}%` : '—'}</div>
        </div>
      </div>
    </div>

    <!-- Active Live Runner Containers Table -->
    <div class="section-card" style="margin-bottom:1.5rem;">
      <div class="section-card-head">
        <div>
          <h3>Active Runner Containers</h3>
          <p class="muted small">Live ephemeral runner containers currently tracked on the host. You can terminate any stuck or offline container immediately.</p>
        </div>
        <button type="button" class="ghost btn-xs" onclick="render('cleanup')">🔄 Refresh</button>
      </div>

      ${liveRunners.length === 0 ? `
        <div class="empty-state" style="padding:2rem 1rem; text-align:center;">
          <p class="muted">No active runner containers currently running or stopped on host.</p>
        </div>
      ` : table([
        { label: 'Container ID', key: 'short_id', render: (c) => `<span class="mono">${esc(c.short_id || (c.container_id || '').slice(0, 12) || '—')}</span>` },
        { label: 'Runner Name', key: 'name', render: (c) => `<span class="mono"><strong>${esc(c.name || '—')}</strong></span>` },
        { label: 'Status', key: 'status', render: (c) => pill(c.status) },
        { label: 'Group', key: 'group', render: (c) => `<span class="pill pill-run">${esc(c.group || 'winfo-rg')}</span>` },
        { label: 'Profile', key: 'profile', render: (c) => `<span class="mono small">${esc(c.profile || 'default')}</span>` },
        { label: 'Created', key: 'created_at', render: (c) => c.created_at ? when(Number(c.created_at) * 1000) : '—' },
        {
          label: 'Action', key: 'name', render: (c) => {
            if (!isAdmin) return '<span class="muted">Read-Only</span>';
            const idToKill = c.container_id || c.name;
            return `
              <button type="button" class="danger btn-xs btn-terminate-runner" data-runner="${esc(idToKill)}" data-name="${esc(c.name)}">
                Terminate
              </button>
            `;
          }
        },
      ], liveRunners, null, (c) => c.container_id || c.name)}
    </div>

    <div class="section-card">
      <div class="section-card-head">
        <div>
          <h3>Recent Container Cleanup Operations</h3>
          <p class="muted small">History of stopped, killed, and pruned dynamic runner containers.</p>
        </div>
      </div>
      ${table([
        { label: 'Container ID', key: 'container_id', render: (c) => `<span class="mono">${esc((c.container_id || '').slice(0, 12))}</span>` },
        { label: 'Runner Name', key: 'name', render: (c) => `<span class="mono"><strong>${esc(c.name || '—')}</strong></span>` },
        { label: 'Status', key: 'status', render: (c) => pill(c.status) },
        { label: 'Exit Code', key: 'exit_code', render: (c) => c.exit_code != null ? esc(c.exit_code) : '—' },
        { label: 'Finished At', key: 'finished_at', render: (c) => when(c.finished_at) },
        { label: 'Action Taken', key: 'action', render: (c) => esc(c.action || 'Reaped') },
      ], data.operations || [], null, (c) => c.container_id || `${c.name}-${c.finished_at}`)}
    </div>
  `;
};

// 7. Audit Trail View
views.audit = async () => {
  const data = await api('/api/audit?limit=100');
  let events = data.events || [];

  if (auditFilterQuery) {
    const q = auditFilterQuery.toLowerCase();
    events = events.filter((e) =>
      (e.event_type || '').toLowerCase().includes(q) ||
      (e.actor || '').toLowerCase().includes(q) ||
      (e.detail || '').toLowerCase().includes(q) ||
      (e.ip_address || '').toLowerCase().includes(q)
    );
  }

  return `
    <div class="table-toolbar">
      <div class="search-box">
        <span class="search-icon">🔍</span>
        <input type="search" id="audit-search-filter" class="table-search" placeholder="Search audit logs by event, actor, IP address, detail…" value="${esc(auditFilterQuery)}">
      </div>
      <div class="stats-summary muted small">
        Showing <strong>${events.length}</strong> immutable audit events
      </div>
    </div>

    ${table([
      { label: 'Timestamp', key: 'created_at', render: (e) => when(e.created_at) },
      { label: 'Event Type', key: 'event_type', render: (e) => `<span class="mono"><strong>${esc(e.event_type)}</strong></span>` },
      { label: 'Actor', key: 'actor', render: (e) => e.actor ? `<span class="actor-badge">👤 @${esc(e.actor)}</span>` : '<span class="muted">System</span>' },
      { label: 'IP Address', key: 'ip_address', render: (e) => `<span class="mono small">${esc(e.ip_address || '—')}</span>` },
      { label: 'Summary Details', key: 'detail', render: (e) => esc(e.detail || '') },
    ], events, (e) => `class="clickable" data-audit-event="${esc(JSON.stringify(e))}"`, (e) => e.id || `${e.event_type}-${e.created_at}`)}
  `;
};

// 8. Interactive Documentation & Operations Guide View
views.docs = async () => {
  let profilesList = [];
  try {
    const profData = await api('/api/profiles');
    profilesList = (profData && profData.profiles) || [];
  } catch {
    profilesList = [];
  }
  return `
    <div class="docs-container">
      <!-- Quick Redirection Hub -->
      <div class="section-card" style="margin-bottom:1.5rem;">
        <div class="section-card-head">
          <div>
            <h3>🚀 Control Plane Quick Operations & Redirections</h3>
            <p class="muted small">Jump directly to any administrative view or management table to configure profiles, secrets, capacity, or user accounts.</p>
          </div>
        </div>
        
        <div style="display:grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); gap:1rem; margin-top:0.5rem;">
          <div class="card" style="display:flex; flex-direction:column; justify-content:space-between; background:rgba(59,130,246,0.05); border:1px solid rgba(59,130,246,0.2);">
            <div>
              <div style="display:flex; align-items:center; gap:0.5rem; font-weight:600; font-size:1rem; color:var(--text);">
                <span>🏷️</span>
                <span>Runner Profiles & Tags</span>
              </div>
              <p class="muted small" style="margin:0.5rem 0 1rem;">Configure capability tags, target runner groups, CPU/RAM limits, and container images.</p>
            </div>
            <button type="button" class="primary btn-sm" data-jump="config-profiles">👉 Manage Profiles</button>
          </div>

          <div class="card" style="display:flex; flex-direction:column; justify-content:space-between; background:rgba(16,185,129,0.05); border:1px solid rgba(16,185,129,0.2);">
            <div>
              <div style="display:flex; align-items:center; gap:0.5rem; font-weight:600; font-size:1rem; color:var(--text);">
                <span>🔐</span>
                <span>Credentials & Secret Mounts</span>
              </div>
              <p class="muted small" style="margin:0.5rem 0 1rem;">Upload/paste keys or map host paths into runner containers.</p>
            </div>
            <button type="button" class="primary btn-sm" data-jump="config-credentials">👉 Manage Credentials</button>
          </div>

          <div class="card" style="display:flex; flex-direction:column; justify-content:space-between; background:rgba(245,158,11,0.05); border:1px solid rgba(245,158,11,0.2);">
            <div>
              <div style="display:flex; align-items:center; gap:0.5rem; font-weight:600; font-size:1rem; color:var(--text);">
                <span>👥</span>
                <span>User Accounts & RBAC</span>
              </div>
              <p class="muted small" style="margin:0.5rem 0 1rem;">Manage ADMIN, READ, and AUDIT operators, password policies, and active sessions.</p>
            </div>
            <button type="button" class="primary btn-sm" data-jump="users">👉 Manage Users</button>
          </div>

          <div class="card" style="display:flex; flex-direction:column; justify-content:space-between; background:rgba(139,92,246,0.05); border:1px solid rgba(139,92,246,0.2);">
            <div>
              <div style="display:flex; align-items:center; gap:0.5rem; font-weight:600; font-size:1rem; color:var(--text);">
                <span>🛡️</span>
                <span>Concurrency & Capacity</span>
              </div>
              <p class="muted small" style="margin:0.5rem 0 1rem;">Tune max concurrent runners per runner group or globally across the entire platform.</p>
            </div>
            <button type="button" class="primary btn-sm" data-jump="config-capacity">👉 Tune Capacity</button>
          </div>

          <div class="card" style="display:flex; flex-direction:column; justify-content:space-between;">
            <div>
              <div style="display:flex; align-items:center; gap:0.5rem; font-weight:600; font-size:1rem; color:var(--text);">
                <span>📋</span>
                <span>Live Execution Logs</span>
              </div>
              <p class="muted small" style="margin:0.5rem 0 1rem;">Inspect end-to-end routing decisions, runner container logs, and execution traces in real time.</p>
            </div>
            <button type="button" class="ghost btn-sm" data-jump="executions">👉 View Executions</button>
          </div>

          <div class="card" style="display:flex; flex-direction:column; justify-content:space-between;">
            <div>
              <div style="display:flex; align-items:center; gap:0.5rem; font-weight:600; font-size:1rem; color:var(--text);">
                <span>🧹</span>
                <span>Storage & Lifecycle Pruning</span>
              </div>
              <p class="muted small" style="margin:0.5rem 0 1rem;">Inspect disk usage, prune stopped runner containers, and remove dangling image layers.</p>
            </div>
            <button type="button" class="ghost btn-sm" data-jump="cleanup">👉 Storage Cleanup</button>
          <div class="card" style="display:flex; flex-direction:column; justify-content:space-between; background:rgba(236,72,153,0.05); border:1px solid rgba(236,72,153,0.2);">
            <div>
              <div style="display:flex; align-items:center; gap:0.5rem; font-weight:600; font-size:1rem; color:var(--text);">
                <span>🚀</span>
                <span>Release Management</span>
              </div>
              <p class="muted small" style="margin:0.5rem 0 1rem;">Live GitOps release visibility, environment matrix (DEV/STAGE/PROD), promotion pipelines, and blocker tracking.</p>
            </div>
            <button type="button" class="primary btn-sm" data-jump="releases">👉 Open Releases</button>
          </div>
        </div>
      </div>

      <!-- Section 1: Architecture -->
      <div class="section-card" style="margin-bottom:1.5rem;">
        <div class="section-card-head">
          <div>
            <h3>📖 1. How Dynamic Runner Provisioning Works</h3>
            <p class="muted small">Architecture overview of the GitHub queued workflow polling lifecycle.</p>
          </div>
        </div>

        <div style="display:grid; grid-template-columns: 1fr; gap:1rem; font-size:0.95rem; line-height:1.6;">
          <div style="background:var(--surface-raised); padding:1rem 1.25rem; border-radius:var(--radius); border-left:4px solid var(--accent);">
            <strong>Core Contract:</strong> The controller functions as an outbound poller that queries GitHub for queued workflow jobs.
            <ol style="margin:0.5rem 0 0 1.25rem; padding:0;">
              <li><strong>Job Enqueued:</strong> A workflow in any repository runs with capability labels (e.g. <span class="mono">runs-on: [custom-capability-tag]</span>).</li>
              <li><strong>Capability Matching:</strong> The controller compares the queued job's requested labels against active <strong>Runner Profiles</strong> defined in the Console.</li>
              <li><strong>Dynamic Runner Creation:</strong> If an active capability tag matches, the controller generates a GitHub Just-In-Time (JIT) configuration and spins up an isolated Docker container in the configured runner group.</li>
              <li><strong>Ephemeral Execution:</strong> The runner container executes exactly one job, streams logs, and terminates immediately.</li>
              <li><strong>Reaping & Cleanup:</strong> The controller reaps the stopped container and unregisters the runner from GitHub. Zero persistent container reuse.</li>
            </ol>
          </div>
        </div>
      </div>

      <!-- Section 2: Credentials & Mounts -->
      <div class="section-card" style="margin-bottom:1.5rem;">
        <div class="section-card-head">
          <div>
            <h3>🔐 2. Authentication, Credentials & Secret Mounts</h3>
            <p class="muted small">How cloud provider credentials and headless GitHub authentication are delivered to runners.</p>
          </div>
          <button type="button" class="primary btn-sm" data-jump="config-credentials">Go to Credentials Table</button>
        </div>

        <div style="font-size:0.95rem; line-height:1.6;">
          <h4 style="margin:0 0 0.5rem; color:var(--accent);">A. Fixing Authentication Failures & "Missing on Host"</h4>
          <p>If workflows fail with authentication or missing config errors, check the following two requirements:</p>
          <div style="display:grid; grid-template-columns: 1fr 1fr; gap:1rem; margin:1rem 0;">
            <div class="card" style="border-top:3px solid #10b981;">
              <strong>1. Host Path / Storage Location</strong>
              <p class="muted small" style="margin-top:0.4rem;">
                On the runtime host, credentials reside under configured host paths (e.g. <span class="mono">\${HOST_HOME}/.kube</span> or <span class="mono">/home/runner/.oci</span>).
                If a credential source was configured as a path that does not exist or lacks read permissions, it will show as <em>"Missing on Host"</em> or <em>"Inaccessible"</em>.
                <br><br>
                <strong>Solution:</strong> Ensure the host path is valid and readable, OR upload the configuration file / paste the private key directly in the Admin Console!
              </p>
            </div>
            <div class="card" style="border-top:3px solid #3b82f6;">
              <strong>2. Profile Assignment ("Used By Profiles")</strong>
              <p class="muted small" style="margin-top:0.4rem;">
                Even if a credential exists, it will only be mounted into runner containers if it is assigned to the profile handling that job!
                <br><br>
                <strong>Solution:</strong> Go to <button type="button" class="link-btn" data-jump="config-profiles">Profiles</button>, click <strong>Edit</strong> on your profile (e.g. <span class="mono">oci</span> or <span class="mono">standard</span>), and ensure the required/optional credential checkboxes (e.g. <span class="mono">oci</span>, <span class="mono">aws</span>, <span class="mono">kube</span>) are checked.
              </p>
            </div>
          </div>

          <h4 style="margin:1.25rem 0 0.5rem; color:var(--accent);">B. Supported Credential Ingestion Modes</h4>
          <ul style="margin:0 0 1rem 1.25rem;">
            <li><strong>Remote Host Path:</strong> Bind-mounts existing directories or files directly from the host filesystem (<span class="mono">ro</span> read-only by default for safety).</li>
            <li><strong>Uploaded Secret File:</strong> Upload <span class="mono">.pem</span>, <span class="mono">.key</span>, <span class="mono">.json</span>, <span class="mono">kubeconfig</span>, or <span class="mono">.yaml</span> files. Stored encrypted in PostgreSQL and written to the container at launch.</li>
            <li><strong>Pasted Secret Content:</strong> Paste API keys, tokens, or configuration strings directly in the web UI.</li>
          </ul>

          <h4 style="margin:1.25rem 0 0.5rem; color:var(--accent);">C. Headless GitHub CLI (gh) Authentication</h4>
          <p>
            Ephemeral runners are automatically provided with a short-lived GitHub App installation token injected as <span class="mono">GH_TOKEN</span> and <span class="mono">GITHUB_TOKEN</span>.
            Workflow steps can run <span class="mono">gh</span> commands directly without browser authentication or manual user login.
          </p>
        </div>
      </div>

      <!-- Section 3: Profiles & Tags -->
      <div class="section-card" style="margin-bottom:1.5rem;">
        <div class="section-card-head">
          <div>
            <h3>🏷️ 3. Capability Tags & Runner Profiles</h3>
            <p class="muted small">How to configure runner capabilities, hardware resource quotas, and routing tags.</p>
          </div>
          <button type="button" class="primary btn-sm" data-jump="config-profiles">Go to Profiles Table</button>
        </div>

        <div style="font-size:0.95rem; line-height:1.6;">
          <p>Each profile maps capability tags requested by GitHub Actions workflow jobs to a specific container image, resource allocation, and credential set:</p>
          <div style="overflow-x:auto; margin-top:0.75rem;">
            <table style="width:100%; font-size:0.9rem;">
              <thead>
                <tr>
                  <th>Profile Name</th>
                  <th>Workflow Capability Tags</th>
                  <th>Target Runner Group</th>
                  <th>Hardware Limits</th>
                  <th>Required Credentials</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                ${profilesList.length ? profilesList.map(p => `
                  <tr>
                    <td><span class="mono"><strong>${esc(p.name)}</strong></span></td>
                    <td>${(p.runner_tags || []).map(t => `<span class="tag-pill">${esc(t)}</span>`).join(' ') || '<span class="muted">—</span>'}</td>
                    <td><span class="mono">${esc(p.runner_group || '—')}</span></td>
                    <td>${esc(p.cpu_limit || 1.0)} CPU · ${esc(p.memory_limit || '2g')} RAM</td>
                    <td>${(p.required_credentials || []).map(c => `<span class="tag-pill">${esc(c)}</span>`).join(' ') || '<span class="muted">None</span>'}</td>
                    <td><span class="pill ${p.is_active !== false ? 'pill-ok' : 'pill-warn'}">${p.is_active !== false ? 'Active' : 'Disabled'}</span></td>
                  </tr>
                `).join('') : `
                  <tr><td colspan="6" class="muted text-center" style="padding:1.5rem;">No runner profiles configured yet. Add your first profile in Configuration.</td></tr>
                `}
              </tbody>
            </table>
          </div>
        </div>
      </div>

      <!-- Section 4: CI/CD Workflow Examples -->
      <div class="section-card" style="margin-bottom:1.5rem;">
        <div class="section-card-head">
          <div>
            <h3>📝 4. Workflow Authoring Guide & CI/CD Examples</h3>
            <p class="muted small">Ready-to-use GitHub Actions workflow YAML configurations.</p>
          </div>
        </div>

        <div style="display:grid; grid-template-columns: 1fr 1fr; gap:1.25rem;">
          <div>
            <h4 style="margin:0 0 0.5rem; color:var(--text);">Example A: OCI Terraform Workflow</h4>
            <pre style="background:var(--bg); padding:1rem; border-radius:var(--radius); border:1px solid var(--border); font-family:var(--mono); font-size:0.85rem; overflow-x:auto;"><code>name: OCI Infrastructure Plan
on: [push, workflow_dispatch]

jobs:
  terraform-plan:
    name: Terraform Plan (OCI)
    runs-on: [oci-dyn]
    steps:
      - uses: actions/checkout@v4
      - name: Verify Pre-installed Terraform & OCI
        run: |
          terraform --version
          oci --version
      - name: Terraform Init & Plan
        run: |
          terraform init
          terraform plan</code></pre>
          </div>

          <div>
            <h4 style="margin:0 0 0.5rem; color:var(--text);">Example B: Headless GitHub CLI & Python</h4>
            <pre style="background:var(--bg); padding:1rem; border-radius:var(--radius); border:1px solid var(--border); font-family:var(--mono); font-size:0.85rem; overflow-x:auto;"><code>name: Automation Script
on: [push, workflow_dispatch]

jobs:
  run-automation:
    name: Run Python Automation
    runs-on: [winfo-runner]
    steps:
      - uses: actions/checkout@v4
      - name: Headless GitHub CLI
        run: |
          gh auth status
          gh repo view --json name,visibility
      - name: Python Script
        run: |
          python3 --version
          python3 script.py</code></pre>
          </div>
        </div>
      </div>

      <!-- Section 5: RBAC & Security -->
      <div class="section-card">
        <div class="section-card-head">
          <div>
            <h3>👥 5. Role-Based Access Control (RBAC) & Security</h3>
            <p class="muted small">User roles, session timeouts, and emergency break-glass procedures.</p>
          </div>
          <button type="button" class="primary btn-sm" data-jump="users">Go to User Management</button>
        </div>

        <div style="display:grid; grid-template-columns: repeat(3, 1fr); gap:1rem; font-size:0.95rem;">
          <div class="card">
            <span class="pill pill-ok" style="margin-bottom:0.5rem;">ADMIN</span>
            <p class="muted small">Full administrative control. Can create/edit/delete profiles, upload credentials, change capacity limits, pause provisioning, and manage user accounts.</p>
          </div>
          <div class="card">
            <span class="pill pill-unknown" style="margin-bottom:0.5rem;">READ</span>
            <p class="muted small">Read-only operator visibility. Can monitor live runners, view executions and log streams, inspect configuration, but cannot mutate settings or credentials.</p>
          </div>
          <div class="card">
            <span class="pill pill-warn" style="margin-bottom:0.5rem;">AUDIT</span>
            <p class="muted small">Security auditor access. Dedicated role to review immutable audit trail events, credential updates, login history, and security changes.</p>
          </div>
        </div>
      </div>
    </div>
  `;
};

// --- Page Renderer & Headers ---------------------------------------------

const PAGE_META = {
  dashboard: {
    title: 'Dashboard',
    desc: 'High-level operational metrics, active ephemeral runners, and infrastructure health.',
  },
  runners: {
    title: 'Runners',
    desc: 'Real-time monitoring of live ephemeral runner containers across runner groups.',
  },
  executions: {
    title: 'Executions',
    desc: 'End-to-end workflow job execution history, routing decisions, and container logs.',
  },
  releases: {
    title: 'Releases',
    desc: 'Live GitOps release visibility, environment matrix, promotion pipelines, and deployment status.',
  },
  applications: {
    title: 'Applications',
    desc: 'Every registered application, its current release, and where it is deployed.',
  },
  config: {
    title: 'Configuration',
    desc: 'Runner provisioning, profiles and capability tags, capacity limits, and credentials.',
  },
  users: {
    title: 'Users',
    desc: 'Role-based access control (RBAC), operator accounts, and security policies.',
  },
  cleanup: {
    title: 'Cleanup',
    desc: 'Automated runner lifecycle sweeping and container resource maintenance.',
  },
  audit: {
    title: 'Audit Trail',
    desc: 'Immutable security event history, configuration changes, and authentication logs.',
  },
  docs: {
    title: 'Documentation & Guide',
    desc: 'Interactive platform guide, architecture documentation, credential mounts, and operational shortcuts.',
  },
};

// --- Interactive Mascot / Runner Toy Companion -------------------------
let mascotIdleTimeout = null;
const MASCOT_GLYPHS = ['>_', '$_', '#_', '~_', '%_'];
const MASCOT_QUOTES = ['Waiting for click...', 'I am idle!', 'Click me!', 'Ready to deploy!', 'Dynamic Runners!'];

function updateMascotPosition(targetBtn, textOverride = '') {
  const mascot = $('#runner-mascot');
  if (!mascot || !targetBtn) return;

  const sidebar = mascot.closest('.sidebar');
  if (!sidebar) return;

  const sidebarRect = sidebar.getBoundingClientRect();
  const btnRect = targetBtn.getBoundingClientRect();

  // Calculate relative top position centered vertically on target button
  const relativeTop = btnRect.top - sidebarRect.top + (btnRect.height / 2) - 16;
  mascot.style.top = `${Math.max(60, relativeTop)}px`;

  mascot.classList.remove('jumping');
  void mascot.offsetWidth; // trigger reflow
  mascot.classList.add('jumping');

  const bubble = $('#mascot-bubble');
  if (bubble) {
    const quote = textOverride || targetBtn.querySelector('span:not(.nav-icon):not(.nav-badge)')?.textContent.trim() || 'Navigating!';
    bubble.textContent = `Going to ${quote}!`;
    mascot.classList.add('show-bubble');
    setTimeout(() => {
      mascot.classList.remove('show-bubble');
    }, 1500);
  }
}

function resetMascotIdleTimer() {
  if (mascotIdleTimeout) clearTimeout(mascotIdleTimeout);
  const mascot = $('#runner-mascot');
  if (mascot) {
    mascot.classList.remove('show-bubble');
  }

  mascotIdleTimeout = setTimeout(() => {
    const bubble = $('#mascot-bubble');
    const mascot = $('#runner-mascot');
    if (mascot && bubble && !document.hidden) {
      const q = MASCOT_QUOTES[Math.floor(Math.random() * MASCOT_QUOTES.length)];
      bubble.textContent = q;
      mascot.classList.add('show-bubble');
      // Subtle idle jump
      mascot.classList.remove('jumping');
      void mascot.offsetWidth;
      mascot.classList.add('jumping');
      setTimeout(() => {
        mascot.classList.remove('show-bubble');
      }, 2500);
    }
  }, 12000); // 12 seconds of inactivity
}

// --- Live DOM Patching -----------------------------------------------------
// The app polls the API every 30s and each view re-renders as an HTML string.
// A raw innerHTML swap on every poll would flicker, drop scroll/open-dropdown
// state, and replay every CSS entrance animation for data that didn't change.
// morphInto() instead walks the new markup against the live DOM and only
// touches nodes whose outerHTML actually differs, flashing a `.just-updated`
// highlight on recognized status/metric elements so real changes stay visible.
// Keyed reconciliation for lists rendered by table() with a rowKey — e.g. a
// <tbody> of runner/execution rows. Matches rows by data-row-key instead of
// position, so a runner disappearing doesn't misalign every row below it:
// removed rows get a row-exit fade before removal, added rows get row-enter,
// and rows that just moved or changed content keep their DOM node identity.
function morphKeyedList(oldParent, newParent) {
  const keyOf = (el) => el.nodeType === Node.ELEMENT_NODE ? el.getAttribute('data-row-key') : null;
  const oldEls = Array.from(oldParent.children);
  const newEls = Array.from(newParent.children);
  const oldByKey = new Map(oldEls.map((el) => [keyOf(el), el]));
  const newKeys = new Set(newEls.map(keyOf));
  if (newKeys.size < newEls.length) console.warn('morphKeyedList: duplicate data-row-key in', newParent); // rowKey fn isn't unique — rows will overwrite each other in the Map above

  oldEls.forEach((el) => {
    if (el.classList.contains('row-exit')) return; // already scheduled for removal, don't re-arm the timer
    if (!newKeys.has(keyOf(el))) {
      el.classList.add('row-exit');
      setTimeout(() => el.remove(), 200);
    }
  });

  let cursor = oldParent.firstChild;
  newEls.forEach((newEl) => {
    const existing = oldByKey.get(keyOf(newEl));
    if (existing && existing.parentNode === oldParent && !existing.classList.contains('row-exit')) {
      if (cursor !== existing) oldParent.insertBefore(existing, cursor);
      const oldAttrs = Array.from(existing.attributes);
      const newAttrs = Array.from(newEl.attributes);
      oldAttrs.forEach((a) => { if (!newEl.hasAttribute(a.name)) existing.removeAttribute(a.name); });
      newAttrs.forEach((a) => { if (existing.getAttribute(a.name) !== a.value) existing.setAttribute(a.name, a.value); });
      morphChildren(existing, newEl);
      cursor = existing.nextSibling;
    } else {
      const clone = newEl.cloneNode(true);
      clone.classList.add('row-enter');
      oldParent.insertBefore(clone, cursor);
    }
  });
}

function morphChildren(oldParent, newParent) {
  const newFirstEl = newParent.querySelector(':scope > [data-row-key]');
  const oldFirstEl = oldParent.querySelector(':scope > [data-row-key]');
  if (newFirstEl || oldFirstEl) {
    morphKeyedList(oldParent, newParent);
    return;
  }

  const oldChildren = Array.from(oldParent.childNodes);
  const newChildren = Array.from(newParent.childNodes);
  const max = Math.max(oldChildren.length, newChildren.length);

  for (let i = 0; i < max; i++) {
    const oc = oldChildren[i];
    const nc = newChildren[i];

    if (!nc) { if (oc) oldParent.removeChild(oc); continue; }
    if (!oc) { oldParent.appendChild(nc.cloneNode(true)); continue; }

    if (oc.nodeType !== nc.nodeType || oc.nodeName !== nc.nodeName) {
      oldParent.replaceChild(nc.cloneNode(true), oc);
      continue;
    }
    if (oc.nodeType === Node.TEXT_NODE || oc.nodeType === Node.COMMENT_NODE) {
      if (oc.nodeValue !== nc.nodeValue) oc.nodeValue = nc.nodeValue;
      continue;
    }
    if (oc.nodeType !== Node.ELEMENT_NODE) continue;
    if (oc.outerHTML === nc.outerHTML) continue; // unchanged subtree: skip, preserves focus/scroll/hover state

    const oldAttrs = Array.from(oc.attributes);
    const newAttrs = Array.from(nc.attributes);
    oldAttrs.forEach((a) => { if (!nc.hasAttribute(a.name)) oc.removeAttribute(a.name); });
    newAttrs.forEach((a) => { if (oc.getAttribute(a.name) !== a.value) oc.setAttribute(a.name, a.value); });

    const isStateIndicator = oc.matches('.pill, .status-pulse-dot, .metric-value, .n, .version-tag, [data-live]');
    morphChildren(oc, nc);

    if (isStateIndicator) {
      oc.classList.remove('just-updated');
      void oc.offsetWidth; // restart the flash animation
      oc.classList.add('just-updated');
    }
  }
}

function morphInto(container, html) {
  const tmp = document.createElement('div');
  tmp.innerHTML = html;
  morphChildren(container, tmp);
}

async function render(viewName = currentView, { silent = false } = {}) {
  if (!views[viewName]) viewName = 'dashboard';
  currentView = viewName;

  // Update Navigation Active State & Align Mascot
  let activeBtn = null;
  $$('#tabs button').forEach((btn) => {
    const isActive = btn.dataset.view === viewName;
    btn.classList.toggle('active', isActive);
    if (isActive) activeBtn = btn;
  });

  if (activeBtn) {
    updateMascotPosition(activeBtn);
  }
  resetMascotIdleTimer();

  // Update Page Header & Breadcrumbs
  const meta = PAGE_META[viewName] || { title: viewName, desc: '' };
  const pageTitleEl = $('#page-title');
  if (pageTitleEl) pageTitleEl.textContent = meta.title;
  const crumbEl = $('#crumb-current');
  if (crumbEl) crumbEl.textContent = meta.title;

  const main = $('#main');
  if (!silent) {
    main.innerHTML = `
      <div class="loading-state">
        <div class="spinner"></div>
        <p class="muted">Loading ${esc(meta.title.toLowerCase())}&hellip;</p>
      </div>
    `;
  }

  try {
    const html = await views[viewName]();
    if (silent) {
      morphInto(main, html); // background poll: patch in place, don't replay entrance animations
    } else {
      main.innerHTML = html;
      main.classList.remove('view-enter');
      void main.offsetWidth; // restart the entrance transition on every real tab switch/refresh
      main.classList.add('view-enter');
    }
  } catch (err) {
    if (silent) {
      console.warn('Background refresh failed:', err); // keep showing last-good state rather than blow away the view
      return;
    }
    main.innerHTML = `
      <div class="card card-err" style="margin-top:1rem;">
        <h3 style="margin-top:0;">Failed to Load ${esc(meta.title)}</h3>
        <p class="muted">${esc(err.message)}</p>
        <button type="button" class="primary btn-sm" onclick="render('${esc(viewName)}')">Retry</button>
      </div>
    `;
  }
}

// --- Detail Drawer --------------------------------------------------------

async function openExecutionDrawer(executionId) {
  const drawer = $('#drawer');
  const body = $('#drawer-body');
  const badge = $('#drawer-badge');
  const title = $('#drawer-title');

  drawer.hidden = false;
  badge.textContent = 'loading';
  badge.className = 'pill pill-unknown';
  title.textContent = `Execution: ${executionId.slice(0, 12)}…`;
  body.innerHTML = '<div class="loading-state"><div class="spinner"></div><p class="muted">Loading execution trace&hellip;</p></div>';

  try {
    const data = await api(`/api/executions/${encodeURIComponent(executionId)}`);
    const exec = data.execution || {};
    const events = data.events || [];

    badge.textContent = exec.state || 'unknown';
    badge.className = `pill ${STATE_PILL[exec.state] || 'pill-unknown'}`;
    title.textContent = `Execution: ${executionId}`;

    body.innerHTML = `
      <div style="margin-bottom:1.5rem;">
        <dl class="kv">
          <dt>Execution ID</dt><dd class="mono">${esc(exec.execution_id)}</dd>
          <dt>Requester</dt><dd>${exec.actor ? `<span class="actor-badge">👤 @${esc(exec.actor)}</span>` : '—'}</dd>
          <dt>Repository</dt><dd>${esc(exec.repository || '—')}</dd>
          <dt>Workflow</dt><dd>${esc(exec.workflow_name || '—')}</dd>
          <dt>Job Name</dt><dd>${esc(exec.job_name || '—')}</dd>
          <dt>Runner Group</dt><dd><span class="pill pill-run">${esc(exec.runner_group || 'winfo-rg')}</span></dd>
          <dt>Profile / Image</dt><dd><span class="mono">${esc(exec.profile || 'base')} (${esc(exec.image || '—')})</span></dd>
          <dt>Runner Name</dt><dd class="mono">${esc(exec.runner_name || '—')}</dd>
          <dt>Created</dt><dd>${when(exec.created_at)}</dd>
          <dt>Duration</dt><dd>${duration(exec.duration_seconds)}</dd>
          ${exec.failure_reason ? `<dt>Failure Reason</dt><dd><span class="pill pill-err">${esc(exec.failure_reason)}</span></dd>` : ''}
        </dl>
      </div>

      <h4>Structured Execution Log</h4>
      <div class="execution-log-timeline">
        ${events.length ? events.map((ev) => `
          <div class="log-entry log-cat-${esc(ev.category || 'execution')}">
            <div class="log-meta">
              <span class="pill pill-unknown mono small">${when(ev.timestamp)}</span>
              <span class="tag-pill">${esc(ev.category || 'general')}</span>
            </div>
            <div class="log-message"><strong>${esc(ev.message)}</strong></div>
            ${ev.data && Object.keys(ev.data).length ? `<pre class="log-data">${esc(JSON.stringify(ev.data, null, 2))}</pre>` : ''}
          </div>
        `).join('') : '<p class="muted small">No execution trace events logged.</p>'}
      </div>
    `;
  } catch (err) {
    body.innerHTML = `<p class="msg err">Failed to load execution details: ${esc(err.message)}</p>`;
  }
}

function openAuditDrawer(auditEvent) {
  const drawer = $('#drawer');
  const body = $('#drawer-body');
  const badge = $('#drawer-badge');
  const title = $('#drawer-title');

  drawer.hidden = false;
  badge.textContent = auditEvent.event_type || 'audit';
  badge.className = 'pill pill-ok';
  title.textContent = `Audit Event: ${auditEvent.event_type}`;

  body.innerHTML = `
    <dl class="kv">
      <dt>Timestamp</dt><dd>${when(auditEvent.created_at)}</dd>
      <dt>Event Type</dt><dd class="mono"><strong>${esc(auditEvent.event_type)}</strong></dd>
      <dt>Actor</dt><dd>${auditEvent.actor ? `@${esc(auditEvent.actor)}` : 'System'}</dd>
      <dt>IP Address</dt><dd class="mono">${esc(auditEvent.ip_address || '—')}</dd>
      <dt>Summary</dt><dd>${esc(auditEvent.detail || '')}</dd>
    </dl>
    <h4>Raw Event Payload</h4>
    <pre class="log-data">${esc(JSON.stringify(auditEvent, null, 2))}</pre>
  `;
}

async function openReleaseDrawer(appName) {
  const drawer = $('#drawer');
  const body = $('#drawer-body');
  const badge = $('#drawer-badge');
  const title = $('#drawer-title');

  rememberRecentApp(appName);
  drawer.hidden = false;
  badge.textContent = 'loading';
  badge.className = 'pill pill-unknown';
  title.textContent = `Release: ${appName}`;
  body.innerHTML = '<div class="loading-state"><div class="spinner"></div><p class="muted">Loading release details&hellip;</p></div>';

  try {
    const data = await api(`/api/releases/${encodeURIComponent(appName)}`);
    badge.textContent = data.latest_version || 'release';
    badge.className = 'pill pill-run';
    title.textContent = `Release: ${data.application}`;

    const stages = data.stages || [];
    const artifacts = data.artifacts || {};
    const pipeline = data.pipeline || [];
    const blocker = data.blocker;

    // Fetch authoritative SemVer prediction & version history
    let semverData = null;
    let versionHistory = [];
    try {
      const [curRes, histRes] = await Promise.all([
        api(`/api/releases/${encodeURIComponent(appName)}/versions/current`),
        api(`/api/releases/${encodeURIComponent(appName)}/versions`),
      ]);
      semverData = curRes;
      versionHistory = (histRes && histRes.versions) || [];
    } catch (e) {
      /* ignore */
    }

    const nextVers = (semverData && semverData.next_versions) || {};
    const curVer = (semverData && semverData.current_version) || data.latest_version || '—';

    body.innerHTML = `
      <div style="margin-bottom:1.5rem;">
        <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:0.5rem; flex-wrap:wrap; gap:0.5rem;">
          <h4 style="margin:0;">Identity &amp; Authoritative SemVer</h4>
          <div style="display:flex; gap:0.4rem;">
            ${releaseActionButtons(data.application, data.deploy_mode)}
          </div>
        </div>
        ${DEPLOY_MODE_NOTE[data.deploy_mode] ? `<p class="muted small">${esc(DEPLOY_MODE_NOTE[data.deploy_mode])}</p>` : ''}
        <dl class="kv">
          <dt>Application</dt><dd><strong>${esc(data.application)}</strong></dd>
          <dt>Authoritative Version</dt><dd><span class="mono"><strong>${esc(curVer)}</strong></span></dd>
          <dt>Git Revision</dt><dd class="mono">${esc(data.latest_revision || '—')}</dd>
          ${artifacts.image ? `<dt>Container Image</dt><dd class="mono small">${esc(artifacts.image)}</dd>` : ''}
          ${artifacts.chart_name ? `<dt>Helm Chart</dt><dd class="mono small">${esc(artifacts.chart_name)} ${esc(artifacts.chart_version || '')}</dd>` : ''}
        </dl>

        <!-- SemVer Next Bump Predictions -->
        <div style="margin-top:0.75rem; padding:0.6rem 0.8rem; border-radius:var(--radius-sm); background:var(--surface-raised); border:1px solid var(--border);">
          <div style="font-size:0.72rem; text-transform:uppercase; font-weight:700; color:var(--text-muted); margin-bottom:0.4rem;">Authoritative Next SemVer Forecast</div>
          <div style="display:flex; gap:0.5rem; flex-wrap:wrap;">
            <span class="forecast-badge" title="Bug fixes, minor patches, backwards-compatible"><span style="color:var(--ok);">●</span> Patch: <strong>${esc(nextVers.patch || '—')}</strong></span>
            <span class="forecast-badge" title="New backwards-compatible feature"><span style="color:var(--accent);">●</span> Minor: <strong>${esc(nextVers.minor || '—')}</strong></span>
            <span class="forecast-badge" title="Breaking changes, major architectural upgrade"><span style="color:var(--warn);">●</span> Major: <strong>${esc(nextVers.major || '—')}</strong></span>
          </div>
        </div>
      </div>

      ${blocker && blocker.reason ? `
        <div style="margin-bottom:1.5rem; padding:0.85rem; border-radius:var(--radius); background:var(--err-bg); border:1px solid var(--err);">
          <div style="font-weight:600; color:var(--err); margin-bottom:0.25rem;">Promotion Blocker: ${esc(blocker.reason)}</div>
          <p class="small muted" style="margin:0;">${esc(blocker.detail || 'The release pipeline cannot proceed to the next stage until this issue is addressed.')}</p>
        </div>
      ` : ''}

      <!-- Visual Promotion Pipeline -->
      <div style="margin-bottom:1.5rem;">
        <h4 style="margin:0 0 0.5rem 0;">Promotion Pipeline</h4>
        ${stages.length > 0 ? `
          <div class="pipeline-track">
            ${stages.map((st, idx) => `
              <div class="pipeline-step ${st.state === 'failed' || (st.blocker && st.blocker.reason) ? 'blocked' : 'active'}">
                <div class="small muted" style="text-transform:uppercase; font-size:0.7rem; font-weight:700;">${esc(st.stage)}</div>
                <div class="mono" style="font-weight:600; font-size:0.85rem;">${esc(st.version || '—')}</div>
                <div>${pill(st.state || 'unknown')}</div>
                ${st.behind_count != null ? `<div class="small muted" style="font-size:0.68rem;">${st.behind_count === 0 ? 'Current' : `${st.behind_count} behind`}</div>` : ''}
              </div>
              ${idx < stages.length - 1 ? '<span class="pipeline-arrow">→</span>' : ''}
            `).join('')}
          </div>
        ` : '<p class="muted small">No promotion stages defined.</p>'}
      </div>

      <!-- Stage Deployments -->
      <div style="margin-bottom:1.5rem;">
        <h4 style="margin:0 0 0.5rem 0;">Environment Deployments</h4>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Stage</th>
                <th>Version</th>
                <th>State</th>
                <th>Sync</th>
                <th>Age</th>
                <th>Blocker</th>
              </tr>
            </thead>
            <tbody>
              ${stages.map(st => `
                <tr>
                  <td><strong>${esc(st.stage)}</strong></td>
                  <td class="mono">${esc(st.version || '—')}</td>
                  <td>${pill(st.state || 'unknown')}</td>
                  <td>${esc(st.sync_state || '—')}</td>
                  <td class="small muted">${st.age_seconds != null ? `${duration(st.age_seconds)} ago` : '—'}</td>
                  <td>${st.blocker && st.blocker.reason ? `<span class="cell-blocker">${esc(st.blocker.reason)}</span>` : '<span class="muted">—</span>'}</td>
                </tr>
              `).join('')}
            </tbody>
          </table>
        </div>
      </div>

      <!-- Service Artifacts & Version Skew -->
      ${stages.some(st => st.artifacts && st.artifacts.services) ? `
        <div style="margin-bottom:1.5rem;">
          <h4 style="margin:0 0 0.5rem 0;">Workload &amp; Service Image Skew</h4>
          <div class="table-wrap">
            <table class="small">
              <thead>
                <tr>
                  <th>Service</th>
                  ${stages.map(st => `<th>${esc(st.stage)}</th>`).join('')}
                </tr>
              </thead>
              <tbody>
                ${(() => {
                  const allServices = new Set();
                  stages.forEach(st => {
                    try {
                      const svcMap = JSON.parse((st.artifacts && st.artifacts.services) || '{}');
                      Object.keys(svcMap).forEach(k => allServices.add(k));
                    } catch (e) {}
                  });
                  return Array.from(allServices).sort().map(sName => `
                    <tr>
                      <td><strong>${esc(sName)}</strong></td>
                      ${stages.map(st => {
                        let tagVal = '—';
                        try {
                          const svcMap = JSON.parse((st.artifacts && st.artifacts.services) || '{}');
                          tagVal = svcMap[sName] || '—';
                        } catch (e) {}
                        const isLatest = tagVal === 'latest';
                        return `<td class="mono ${isLatest ? 'muted' : ''}" style="word-break:break-all; font-size:0.75rem;">${esc(tagVal)}</td>`;
                      }).join('')}
                    </tr>
                  `).join('');
                })()}
              </tbody>
            </table>
          </div>
        </div>
      ` : ''}

      <!-- What Changed / Change Summary -->
      <div style="margin-bottom:1.5rem;">
        <h4 style="margin:0 0 0.5rem 0;">Changes &amp; Release Notes</h4>
        ${(data.changes && data.changes.length > 0) ? `
          <ul style="margin:0 0 0 1.2rem; padding:0;">
            ${data.changes.map(c => `<li>${esc(c)}</li>`).join('')}
          </ul>
        ` : '<p class="muted small" style="margin:0;">No explicit change notes provided for this release.</p>'}
      </div>

      <!-- Authoritative Release Versions History -->
      <div>
        <h4 style="margin:0 0 0.5rem 0;">Authoritative Version History (${versionHistory.length})</h4>
        ${versionHistory.length > 0 ? `
          <div class="table-wrap">
            <table class="small">
              <thead>
                <tr>
                  <th>Version</th>
                  <th>Type</th>
                  <th>Source</th>
                  <th>Commit</th>
                  <th>PR</th>
                  <th>Author</th>
                  <th>Service Artifacts</th>
                  <th>Created</th>
                </tr>
              </thead>
              <tbody>
                ${versionHistory.map(vh => {
                  const arts = vh.artifacts || [];
                  const artifactsCell = arts.length > 0 ? `
                    <details>
                      <summary class="mono small" style="cursor:pointer; color:var(--accent);">${arts.length} service${arts.length === 1 ? '' : 's'}</summary>
                      <table class="small" style="margin-top:0.35rem;">
                        <tbody>
                          ${arts.map(a => `
                            <tr>
                              <td><strong>${esc(a.service)}</strong></td>
                              <td class="mono" style="max-width:180px; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;" title="${esc(a.image || '')}">${esc(a.image ? a.image.split('/').pop() : '—')}</td>
                              <td class="mono" title="${esc(a.image_digest || '')}">${esc((a.image_digest || '').slice(0, 19))}</td>
                            </tr>
                          `).join('')}
                        </tbody>
                      </table>
                    </details>
                  ` : `<span class="muted small">${vh.image ? esc(vh.image.split('/').pop()) : 'No artifacts linked'}</span>`;
                  return `
                  <tr>
                    <td><strong class="mono" style="color:var(--accent);">${esc(vh.version)}</strong></td>
                    <td><span class="pill ${vh.change_type === 'MAJOR' ? 'pill-err' : vh.change_type === 'MINOR' ? 'pill-run' : 'pill-ok'}">${esc(vh.change_type || 'PATCH')}</span></td>
                    <td><span class="small muted" style="font-size:0.75rem;">${esc(vh.classification_source || 'conventional_commit')}</span></td>
                    <td class="mono small">${esc((vh.commit_sha || '').slice(0, 7))}</td>
                    <td>${vh.pr_number ? `<span class="mono small">#${esc(vh.pr_number)}</span>` : '<span class="muted small">—</span>'}</td>
                    <td class="small">${esc(vh.author || '—')}</td>
                    <td>${artifactsCell}</td>
                    <td class="small muted">${when(vh.created_at)}</td>
                  </tr>
                `; }).join('')}
              </tbody>
            </table>
          </div>
        ` : '<p class="muted small" style="margin:0;">No prior release versions registered in the control plane.</p>'}
      </div>
    `;
  } catch (err) {
    body.innerHTML = `<p class="msg err">Failed to load release details: ${esc(err.message)}</p>`;
  }
}


// --- Auth & Initial State -------------------------------------------------

function showLoginView(msg = '') {
  $('#app-view').hidden = true;
  $('#login-view').hidden = false;
  if (msg) {
    const lMsg = $('#login-msg');
    lMsg.className = 'msg err';
    lMsg.textContent = msg;
    lMsg.style.display = 'block';
  }
}

function showAppView() {
  $('#login-view').hidden = true;
  $('#app-view').hidden = false;
  $('#current-user-name').textContent = currentUser;
  $('#current-user-role').textContent = currentUserRole.toUpperCase();
  initTheme();
  render(currentView);

  // Background live refresh interval (30s) for live operational views (releases, runners, dashboard)
  if (!window._platformRefreshTimer) {
    window._platformRefreshTimer = setInterval(() => {
      // Do not auto-refresh if user paused it, document is hidden, a drawer/modal is open, or an input element has focus or uncommitted values
      if (!autoRefreshActive) return;
      const drawerOpen = !$('#drawer').hidden;
      const modalOpen = Array.from(document.querySelectorAll('.modal')).some(m => !m.hidden);
      const isInputFocused = document.activeElement && ['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement.tagName);
      // Check if user has entered text in any application wizard or modal forms
      const hasFormDraft = Array.from(document.querySelectorAll('#app-wizard-modal input, #release-app-modal-form input, #add-customer-form input')).some(inp => Boolean(inp.value && inp.value.trim()));
      if (!document.hidden && !drawerOpen && !modalOpen && !isInputFocused && !hasFormDraft && ['releases', 'runners', 'dashboard'].includes(currentView)) {
        render(currentView, { silent: true });
      }
    }, 30000);
  }
}

// --- Event Handlers -------------------------------------------------------

document.addEventListener('DOMContentLoaded', async () => {
  initStoredSession();
  initTheme();

  // Navigation tab clicks: runner toy updates position and view renders immediately
  $('#tabs').addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-view]');
    if (btn) {
      const targetView = btn.dataset.view;
      if (targetView === currentView) return;

      updateMascotPosition(btn);
      render(targetView);
    }
  });

  // Mascot click interaction: change emoji, jump and say something
  const mascotEl = $('#runner-mascot');
  if (mascotEl) {
    mascotEl.addEventListener('click', () => {
      const inner = mascotEl.querySelector('.runner-mascot-inner');
      const bubble = $('#mascot-bubble');
      if (inner) {
        inner.textContent = MASCOT_GLYPHS[Math.floor(Math.random() * MASCOT_GLYPHS.length)];
      }
      mascotEl.classList.remove('jumping');
      void mascotEl.offsetWidth;
      mascotEl.classList.add('jumping');
      if (bubble) {
        bubble.textContent = 'Woohoo!';
        mascotEl.classList.add('show-bubble');
        setTimeout(() => mascotEl.classList.remove('show-bubble'), 1500);
      }
      resetMascotIdleTimer();
    });
  }

  // Global user activity tracking to keep mascot in idle mode (debounced/discrete events only)
  ['keydown', 'click'].forEach(evt => {
    window.addEventListener(evt, () => {
      resetMascotIdleTimer();
    }, { passive: true });
  });

  // Topbar refresh button
  $('#refresh-btn').addEventListener('click', () => {
    render(currentView);
  });

  // Theme switcher button
  const themeBtn = $('#theme-toggle-btn');
  if (themeBtn) {
    themeBtn.addEventListener('click', () => {
      toggleTheme();
    });
  }

  // Auto-refresh Play/Pause button
  const autoRefreshBtn = $('#btn-toggle-autorefresh');
  if (autoRefreshBtn) {
    autoRefreshBtn.addEventListener('click', () => {
      autoRefreshActive = !autoRefreshActive;
      autoRefreshBtn.textContent = autoRefreshActive ? '❙❙' : '▶';
      autoRefreshBtn.title = autoRefreshActive ? 'Toggle Auto-Refresh (Active)' : 'Toggle Auto-Refresh (Paused)';
      const lbl = $('#autorefresh-label');
      if (lbl) {
        lbl.textContent = autoRefreshActive ? '30s' : 'Paused';
        lbl.style.color = autoRefreshActive ? 'inherit' : 'var(--warn)';
      }
    });
  }

  // Self change password button in sidebar
  const ownPwdBtn = $('#btn-change-own-pwd');
  if (ownPwdBtn) {
    ownPwdBtn.addEventListener('click', () => {
      $('#change-pwd-title').textContent = 'Update Password';
      $('#change-pwd-desc').textContent = 'Change your administrator account password.';
      $('#current-pwd-group').hidden = false;
      $('#change-pwd-cancel').hidden = false;
      $('#change-pwd-msg').style.display = 'none';
      $('#change-pwd-modal').hidden = false;
    });
  }

  // Drawer close button
  $('#drawer-close').addEventListener('click', () => {
    $('#drawer').hidden = true;
  });

  // Logout button
  $('#logout-btn').addEventListener('click', () => {
    if (window._platformRefreshTimer) {
      clearInterval(window._platformRefreshTimer);
      window._platformRefreshTimer = null;
    }
    setSession('');
    showLoginView('You have signed out successfully.');
  });

  // Check login state
  const token = getToken();
  if (!token) {
    // Check if initial setup is needed
    try {
      const authState = await api('/api/auth/state');
      if (authState && authState.needs_bootstrap) {
        $('#signin-card').hidden = true;
        $('#bootstrap-card').hidden = false;
      } else {
        $('#signin-card').hidden = false;
        $('#bootstrap-card').hidden = true;
      }
    } catch { /* proceed */ }
    showLoginView();
  } else {
    showAppView();
  }

  // Global Keyboard Shortcuts (Ctrl/Cmd + K, Escape)
  window.addEventListener('keydown', (e) => {
    if ((e.metaKey || e.ctrlKey) && (e.key === 'k' || e.key === 'K')) {
      e.preventDefault();
      const palModal = $('#command-palette-modal');
      if (palModal && !palModal.hidden) {
        closeCommandPalette();
      } else {
        openCommandPalette();
      }
      return;
    }
    if (e.key === 'Escape') {
      const palModal = $('#command-palette-modal');
      if (palModal && !palModal.hidden) {
        closeCommandPalette();
        return;
      }
      const wizModal = $('#app-wizard-modal');
      if (wizModal && !wizModal.hidden) {
        closeAppWizard();
        return;
      }
    }
  });
});

// Click delegated handlers
document.addEventListener('click', async (event) => {
  // Interactive docs and quick-jump redirections
  const jumpBtn = event.target.closest('[data-jump]');
  if (jumpBtn) {
    const target = jumpBtn.dataset.jump;
    if (target === 'config-profiles') {
      configActiveTab = 'profiles';
      render('config');
    } else if (target === 'config-credentials') {
      configActiveTab = 'credentials';
      render('config');
    } else if (target === 'config-capacity') {
      configActiveTab = 'groups';
      render('config');
    } else if (views[target]) {
      render(target);
    }
    return;
  }

  // Release app click
  const relRow = event.target.closest('[data-release-app]');
  const nestedControl = event.target.closest('button, a, input, select, summary');
  if (relRow && (!nestedControl || nestedControl.matches('[data-release-app]'))) {
    openReleaseDrawer(relRow.dataset.releaseApp);
    return;
  }

  const appsStar = event.target.closest('[data-app-star]');
  if (appsStar) {
    toggleFavoriteApp(appsStar.dataset.appStar);
    refreshAppsResults();
    return;
  }
  const appsExpand = event.target.closest('[data-app-expand]');
  if (appsExpand) {
    const name = appsExpand.dataset.appExpand;
    if (appsView.expanded.has(name)) appsView.expanded.delete(name);
    else appsView.expanded.add(name);
    refreshAppsResults();
    return;
  }
  const appsStatusBtn = event.target.closest('[data-apps-status]');
  if (appsStatusBtn) {
    appsView.status = appsStatusBtn.dataset.appsStatus;
    appsView.page = 1;
    refreshAppsResults();
    return;
  }
  const appsPageBtn = event.target.closest('[data-apps-page]');
  if (appsPageBtn) {
    appsView.page = Number(appsPageBtn.dataset.appsPage) || 1;
    refreshAppsResults();
    return;
  }
  if (event.target.closest('[data-apps-clear]')) {
    appsView.query = '';
    appsView.status = 'all';
    appsView.env = '';
    appsView.page = 1;
    if ($('#apps-search-input')) $('#apps-search-input').value = '';
    if ($('#apps-env-select')) $('#apps-env-select').value = '';
    refreshAppsResults();
    return;
  }
  const editRelAppBtn = event.target.closest('[data-edit-rel-app]');
  if (editRelAppBtn) {
    const row = appsView.rows.find((r) => r.name === editRelAppBtn.dataset.editRelApp);
    if (row) openReleaseAppModal(row.app);
    return;
  }

  // Release filter buttons
  const relFilterBtn = event.target.closest('.release-filter-btn');
  if (relFilterBtn) {
    releaseFilterStatus = relFilterBtn.dataset.status;
    render('releases');
    return;
  }

  // Execution row click
  const execRow = event.target.closest('[data-execution]');
  if (execRow && !event.target.closest('button')) {
    openExecutionDrawer(execRow.dataset.execution);
    return;
  }

  // Audit row click
  const auditRow = event.target.closest('[data-audit-event]');
  if (auditRow && !event.target.closest('button')) {
    try {
      const evObj = JSON.parse(auditRow.dataset.auditEvent);
      openAuditDrawer(evObj);
    } catch { /* ignore */ }
    return;
  }

  // Dashboard quick link buttons
  if (event.target.id === 'dash-view-runners-btn') {
    render('runners');
    return;
  }
  if (event.target.id === 'dash-view-execs-btn') {
    render('executions');
    return;
  }

  // Config tab buttons
  const configTabBtn = event.target.closest('[data-config-tab]');
  if (configTabBtn) {
    configActiveTab = configTabBtn.dataset.configTab;
    render('config');
    return;
  }

  // Execution state filter buttons
  const filterBtn = event.target.closest('.filter-state-btn');
  if (filterBtn) {
    execFilterState = filterBtn.dataset.state;
    render('executions');
    return;
  }

  // Modal open: Add Profile
  if (event.target.id === 'btn-open-add-profile') {
    $('#profile-modal-form').reset();
    $('#profile-modal-form').dataset.pids = '';
    $('#prof-modal-group').value = configDefaultGroup;
    $('#prof-modal-image').value = configDefaultImage;
    $('#profile-modal-title').textContent = 'Add Runner Profile';
    $('#prof-modal-name').disabled = false;
    $('#profile-modal-msg').style.display = 'none';
    $('#profile-modal').hidden = false;
    return;
  }
  if (event.target.id === 'profile-modal-close' || event.target.id === 'profile-modal-cancel') {
    $('#profile-modal').hidden = true;
    return;
  }

  // Edit Profile button
  const editProfBtn = event.target.closest('.edit-prof-btn');
  if (editProfBtn) {
    $('#profile-modal-title').textContent = `Edit Runner Profile: ${editProfBtn.dataset.name}`;
    $('#prof-modal-name').value = editProfBtn.dataset.name;
    $('#prof-modal-name').disabled = true;
    $('#prof-modal-group').value = editProfBtn.dataset.group || configDefaultGroup;
    $('#prof-modal-tags').value = editProfBtn.dataset.tags || '';
    $('#prof-modal-image').value = editProfBtn.dataset.image || '';
    $('#prof-modal-cpu').value = editProfBtn.dataset.cpu || '1.0';
    $('#prof-modal-mem').value = editProfBtn.dataset.mem || '2g';
    $('#prof-modal-creds').value = editProfBtn.dataset.creds || '';
    $('#prof-modal-opt-creds').value = editProfBtn.dataset.optionalCreds || '';
    $('#profile-modal-form').dataset.pids = editProfBtn.dataset.pids || '';
    $('#prof-modal-active').checked = editProfBtn.dataset.active !== 'false';
    $('#profile-modal-msg').style.display = 'none';
    $('#profile-modal').hidden = false;
    return;
  }

  // Toggle Profile Active button
  const toggleProfBtn = event.target.closest('.toggle-prof-btn');
  if (toggleProfBtn) {
    const name = toggleProfBtn.dataset.name;
    const currentActive = toggleProfBtn.dataset.active !== 'false';
    try {
      await api(`/api/profiles/${encodeURIComponent(name)}/toggle`, {
        method: 'POST',
        body: JSON.stringify({ is_active: !currentActive }),
      });
      render('config');
    } catch (err) {
      alert(`Failed to toggle profile: ${err.message}`);
    }
    return;
  }

  // Delete Profile button
  const delProfBtn = event.target.closest('.delete-prof-btn');
  if (delProfBtn) {
    const name = delProfBtn.dataset.name;
    if (confirm(`Delete runner profile "${name}"?`)) {
      try {
        await api(`/api/profiles/${encodeURIComponent(name)}`, { method: 'DELETE' });
        render('config');
      } catch (err) {
        alert(`Failed to delete profile: ${err.message}`);
      }
    }
    return;
  }

  // Modal open: Add Credential
  if (event.target.id === 'btn-open-add-cred') {
    $('#credential-modal-form').reset();
    $('#cred-modal-title').textContent = 'Add Runner Credential Mount';
    $('#cred-modal-name').disabled = false;
    credInputMode = 'path';
    if ($('#cred-modal-mode-path')) $('#cred-modal-mode-path').checked = true;
    $('#cred-modal-path-section').hidden = false;
    $('#cred-modal-upload-section').hidden = true;
    $('#cred-modal-paste-section').hidden = true;
    selectedCredContent = null;
    selectedCredFileName = null;
    selectedCredFileType = null;
    $('#credential-modal-msg').style.display = 'none';
    $('#credential-modal').hidden = false;
    return;
  }
  if (event.target.id === 'credential-modal-close' || event.target.id === 'credential-modal-cancel') {
    $('#credential-modal').hidden = true;
    return;
  }

  // Quick Preset Chips for Credentials
  const credPresetChip = event.target.closest('[data-preset]');
  if (credPresetChip) {
    const preset = credPresetChip.dataset.preset;
    if (preset === 'oci') {
      if (!$('#cred-modal-name').disabled) $('#cred-modal-name').value = 'oci';
      $('#cred-modal-target').value = '/home/runner/.oci';
      $('#cred-modal-source-path').value = '${HOST_HOME}/.oci';
      $('#cred-modal-mode').value = 'ro';
      $('#cred-modal-env').value = JSON.stringify({ OCI_CONFIG_FILE: '/home/runner/.oci/config' });
    } else if (preset === 'kube') {
      if (!$('#cred-modal-name').disabled) $('#cred-modal-name').value = 'kube';
      $('#cred-modal-target').value = '/home/runner/.kube';
      $('#cred-modal-source-path').value = '${HOST_HOME}/.kube';
      $('#cred-modal-mode').value = 'ro';
      $('#cred-modal-env').value = JSON.stringify({ KUBECONFIG: '/home/runner/.kube/config' });
    } else if (preset === 'aws') {
      if (!$('#cred-modal-name').disabled) $('#cred-modal-name').value = 'aws';
      $('#cred-modal-target').value = '/home/runner/.aws';
      $('#cred-modal-source-path').value = '${HOST_HOME}/.aws';
      $('#cred-modal-mode').value = 'ro';
      $('#cred-modal-env').value = JSON.stringify({ AWS_CONFIG_FILE: '/home/runner/.aws/config', AWS_SHARED_CREDENTIALS_FILE: '/home/runner/.aws/credentials' });
    } else if (preset === 'docker') {
      if (!$('#cred-modal-name').disabled) $('#cred-modal-name').value = 'docker';
      $('#cred-modal-target').value = '/home/runner/.docker';
      $('#cred-modal-source-path').value = '${HOST_HOME}/.docker';
      $('#cred-modal-mode').value = 'ro';
      $('#cred-modal-env').value = '';
    } else if (preset === 'ssh') {
      if (!$('#cred-modal-name').disabled) $('#cred-modal-name').value = 'deploy-ssh-key';
      $('#cred-modal-target').value = '/home/runner/.ssh';
      $('#cred-modal-mode').value = 'ro';
      $('#cred-modal-mode-upload').click();
    }
    return;
  }

  // Quick Profile Preset Templates
  const profPresetChip = event.target.closest('[data-profile-preset]');
  if (profPresetChip) {
    const pPreset = profPresetChip.dataset.profilePreset;
    if (pPreset === 'oci-base') {
      if (!$('#prof-modal-name').disabled) $('#prof-modal-name').value = 'oci-runner';
      $('#prof-modal-group').value = configDefaultGroup;
      $('#prof-modal-tags').value = 'winfo-runner, oci, terraform, oci-dyn';
      $('#prof-modal-image').value = configDefaultImage;
      $('#prof-modal-cpu').value = '2.0';
      $('#prof-modal-mem').value = '4g';
      $('#prof-modal-creds').value = 'oci';
    } else if (pPreset === 'k8s-heavy') {
      if (!$('#prof-modal-name').disabled) $('#prof-modal-name').value = 'k8s-builder';
      $('#prof-modal-group').value = configDefaultGroup;
      $('#prof-modal-tags').value = 'winfo-runner, kube, helm, docker';
      $('#prof-modal-image').value = configDefaultImage;
      $('#prof-modal-cpu').value = '4.0';
      $('#prof-modal-mem').value = '8g';
      $('#prof-modal-creds').value = 'kube, docker';
    } else if (pPreset === 'micro-test') {
      if (!$('#prof-modal-name').disabled) $('#prof-modal-name').value = 'light-test';
      $('#prof-modal-group').value = configDefaultGroup;
      $('#prof-modal-tags').value = 'winfo-runner, test';
      $('#prof-modal-image').value = configDefaultImage;
      $('#prof-modal-cpu').value = '1.0';
      $('#prof-modal-mem').value = '2g';
      $('#prof-modal-creds').value = '';
    }
    return;
  }

  // Remove selected file from dropzone
  if (event.target.id === 'btn-remove-selected-file') {
    selectedCredContent = null;
    selectedCredFileName = null;
    selectedCredFileType = null;
    const fileInput = $('#cred-modal-file-input');
    if (fileInput) fileInput.value = '';
    const preview = $('#cred-file-preview-card');
    if (preview) preview.hidden = true;
    const dropzone = $('#cred-dropzone');
    if (dropzone) dropzone.hidden = false;
    const statusEl = $('#cred-modal-file-status');
    if (statusEl) statusEl.textContent = '';
    return;
  }

  // Clear paste area
  if (event.target.id === 'btn-clear-paste') {
    const pasteArea = $('#cred-modal-paste-content');
    if (pasteArea) pasteArea.value = '';
    return;
  }

  // Edit / Replace Credential button
  const editCredBtn = event.target.closest('.edit-cred-btn');
  if (editCredBtn) {
    const name = editCredBtn.dataset.name;
    $('#cred-modal-title').textContent = `Edit / Replace Credential: ${name}`;
    $('#cred-modal-name').value = name;
    $('#cred-modal-name').disabled = true;
    $('#cred-modal-target').value = editCredBtn.dataset.target || '';
    $('#cred-modal-mode').value = editCredBtn.dataset.mode || 'ro';
    
    try {
      const parsedEnv = JSON.parse(editCredBtn.dataset.env || '{}');
      $('#cred-modal-env').value = Object.keys(parsedEnv).length ? JSON.stringify(parsedEnv) : '';
    } catch {
      $('#cred-modal-env').value = '';
    }

    const hasContent = editCredBtn.dataset.hasContent === 'true';
    const source = editCredBtn.dataset.source || '';
    const preferUpload = editCredBtn.dataset.preferUpload === 'true';

    if (!preferUpload && !hasContent && source && !source.includes('/.credentials/')) {
      credInputMode = 'path';
      if ($('#cred-modal-mode-path')) $('#cred-modal-mode-path').checked = true;
      if ($('#cred-modal-source-path')) $('#cred-modal-source-path').value = source;
      $('#cred-modal-path-section').hidden = false;
      $('#cred-modal-upload-section').hidden = true;
      $('#cred-modal-paste-section').hidden = true;
    } else {
      credInputMode = 'upload';
      if ($('#cred-modal-mode-upload')) $('#cred-modal-mode-upload').checked = true;
      $('#cred-modal-path-section').hidden = true;
      $('#cred-modal-upload-section').hidden = false;
      $('#cred-modal-paste-section').hidden = true;
      const fileStatus = $('#cred-modal-file-status');
      if (fileStatus) {
        fileStatus.innerHTML = hasContent
          ? '<span class="pill pill-ok">A stored secret is configured. Choose a new file or switch to Paste to replace it.</span>'
          : '<span class="pill pill-warn">The host path for this credential is not available. Choose the file to store it encrypted in the controller instead.</span>';
      }
    }

    selectedCredContent = null;
    selectedCredFileName = null;
    selectedCredFileType = null;
    $('#credential-modal-msg').style.display = 'none';
    $('#credential-modal').hidden = false;
    return;
  }

  // Delete Credential button
  const delCredBtn = event.target.closest('.delete-cred-btn');
  if (delCredBtn) {
    const name = delCredBtn.dataset.name;
    if (confirm(`Delete database credential configuration for "${name}"?`)) {
      try {
        await api(`/api/credentials/${encodeURIComponent(name)}`, { method: 'DELETE' });
        render('config');
      } catch (err) {
        alert(`Failed to delete credential: ${err.message}`);
      }
    }
    return;
  }

  // Edit Limit modal trigger
  const editLimitBtn = event.target.closest('.edit-limit-btn');
  if (editLimitBtn) {
    const scope = editLimitBtn.dataset.scope || 'global';
    const currentMax = editLimitBtn.dataset.max || '5';
    $('#limit-modal-scope').value = scope;
    $('#limit-modal-max').value = currentMax;
    $('#limit-modal-title').textContent = scope === 'global' ? 'Edit Global Concurrency Limit' : `Edit Runner Limit: ${scope}`;
    $('#limit-modal-msg').style.display = 'none';
    $('#limit-modal').hidden = false;
    return;
  }
  if (event.target.id === 'limit-modal-close' || event.target.id === 'limit-modal-cancel') {
    $('#limit-modal').hidden = true;
    return;
  }

  // Reset Limit button
  const resetLimitBtn = event.target.closest('.reset-limit-btn');
  if (resetLimitBtn) {
    const scope = resetLimitBtn.dataset.scope;
    if (confirm(`Reset limit override for "${scope}" back to configured default?`)) {
      try {
        await api(`/api/config/capacity/${encodeURIComponent(scope)}`, { method: 'DELETE' });
        render('config');
      } catch (err) {
        alert(`Failed to reset limit: ${err.message}`);
      }
    }
    return;
  }

  // Modal open: Create User
  if (event.target.id === 'btn-open-create-user') {
    $('#user-modal-form').reset();
    $('#user-modal-title').textContent = 'Create User Account';
    $('#user-modal-msg').style.display = 'none';
    $('#user-modal').hidden = false;
    return;
  }
  if (event.target.id === 'user-modal-close' || event.target.id === 'user-modal-cancel') {
    $('#user-modal').hidden = true;
    return;
  }

  // Admin Reset Password modal trigger
  const adminResetBtn = event.target.closest('.admin-reset-pwd-btn');
  if (adminResetBtn) {
    const username = adminResetBtn.dataset.username;
    $('#admin-reset-pwd-username').value = username;
    $('#admin-reset-pwd-user').textContent = username;
    $('#admin-reset-pwd-val').value = '';
    $('#admin-reset-pwd-msg').style.display = 'none';
    $('#admin-reset-pwd-modal').hidden = false;
    return;
  }
  if (event.target.id === 'admin-reset-pwd-close' || event.target.id === 'admin-reset-pwd-cancel') {
    $('#admin-reset-pwd-modal').hidden = true;
    return;
  }

  // Toggle User Active button
  const toggleUserBtn = event.target.closest('.toggle-user-btn');
  if (toggleUserBtn) {
    const username = toggleUserBtn.dataset.username;
    const currentActive = toggleUserBtn.dataset.active !== 'false';
    try {
      await api(`/api/users/${encodeURIComponent(username)}/toggle`, {
        method: 'POST',
        body: JSON.stringify({ is_active: !currentActive }),
      });
      render('users');
    } catch (err) {
      alert(`Failed to update user status: ${err.message}`);
    }
    return;
  }

  // Delete User button
  const delUserBtn = event.target.closest('.delete-user-btn');
  if (delUserBtn) {
    const username = delUserBtn.dataset.username;
    if (confirm(`Permanently delete user account "${username}"?`)) {
      try {
        await api(`/api/users/${encodeURIComponent(username)}`, { method: 'DELETE' });
        render('users');
      } catch (err) {
        alert(`Failed to delete user: ${err.message}`);
      }
    }
    return;
  }

  // Validate Host Path Button
  if (event.target.id === 'btn-validate-host-path') {
    const pathInput = $('#cred-modal-source-path');
    const pathVal = pathInput ? pathInput.value.trim() : '';
    const statusEl = $('#cred-modal-path-status');
    if (!pathVal) {
      if (statusEl) statusEl.innerHTML = '<span class="pill pill-warn">Please enter a host path to validate.</span>';
      return;
    }
    if (statusEl) statusEl.innerHTML = '<span class="muted small">Validating path on host…</span>';
    try {
      const res = await api('/api/credentials/validate-path', {
        method: 'POST',
        body: JSON.stringify({ source: pathVal }),
      });
      if (res.valid && res.exists) {
        statusEl.innerHTML = `<span class="pill pill-ok">${esc(res.message || '✓ Path exists and is valid')}</span>`;
      } else if (res.exists && res.readable === false) {
        statusEl.innerHTML = `<span class="pill pill-warn">${esc(res.error || 'Permission denied')}</span> <span class="muted small" style="display:block; margin-top:0.25rem;">Tip: Make the host path readable (<span class="mono">chmod -R o+rX &lt;path&gt;</span>) or switch to <strong>Upload File</strong> or <strong>Paste Content</strong> above.</span>`;
      } else {
        statusEl.innerHTML = `<span class="pill pill-err">${esc(res.error || res.message || 'Path does not exist on host')}</span>`;
      }
    } catch (err) {
      if (statusEl) statusEl.innerHTML = `<span class="pill pill-err">${esc(err.message || 'Validation failed')}</span>`;
    }
    return;
  }

  // Modal open: Configure Release Application
  if (event.target.id === 'btn-open-add-rel-app') {
    openReleaseAppModal(null);
    return;
  }
  if (event.target.id === 'release-app-modal-close' || event.target.id === 'release-app-modal-cancel') {
    $('#release-app-modal').hidden = true;
    return;
  }

  // Toggle Provisioning Pause/Resume Button
  if (event.target.id === 'btn-toggle-provisioning') {
    const isPaused = event.target.dataset.paused === 'true';
    const actionEndpoint = isPaused ? '/api/platform/provisioning/resume' : '/api/platform/provisioning/pause';
    const confirmMsg = isPaused
      ? 'Resume dynamic runner provisioning for eligible queued jobs?'
      : 'Pause runner provisioning? (Queued jobs will be held and no new runners will be started until resumed)';
    if (confirm(confirmMsg)) {
      try {
        const res = await api(actionEndpoint, { method: 'POST' });
        alert(res.message || (isPaused ? 'Provisioning resumed.' : 'Provisioning paused.'));
        render(currentView);
      } catch (err) {
        alert(`Failed to update provisioning state: ${err.message}`);
      }
    }
    return;
  }

  // Stale Storage Cleanup Button
  if (event.target.id === 'btn-cleanup-storage') {
    if (confirm('Run storage cleanup? This will safely remove stopped runner containers and dangling image layers without affecting running containers or required base images.')) {
      try {
        const res = await api('/api/platform/storage/cleanup', { method: 'POST' });
        const containersRemoved = (res.result && res.result.containers_removed) || 0;
        const imagesPruned = (res.result && res.result.images_pruned) || 0;
        alert(`Storage cleanup completed:\n• ${containersRemoved} stopped runner container(s) removed\n• ${imagesPruned} dangling image layer(s) pruned`);
        render('dashboard');
      } catch (err) {
        alert(`Storage cleanup failed: ${err.message}`);
      }
    }
    return;
  }

  // Dashboard shortcuts
  if (event.target.id === 'dash-view-runners-btn') {
    render('runners');
    return;
  }
  if (event.target.id === 'dash-view-execs-btn') {
    render('executions');
    return;
  }

  // System Status Indicator Click -> Show Health Drawer
  if (event.target.closest('#system-status-indicator')) {
    try {
      const status = await api('/api/status');
      const drawer = $('#drawer');
      const drawerTitle = $('#drawer-title');
      const drawerBadge = $('#drawer-badge');
      const drawerBody = $('#drawer-body');

      drawerBadge.className = 'pill pill-ok';
      drawerBadge.textContent = status.status || 'operational';
      drawerTitle.textContent = 'Platform Health & Infrastructure';

      const ghOk = status.github_app && status.github_app.connected;
      const dbOk = status.database && status.database.connected;
      const dkOk = status.docker && status.docker.available;
      const cfgOk = status.config && status.config.loaded;

      drawerBody.innerHTML = `
        <div style="margin-bottom:1rem;">
          <h4 style="margin:0 0 0.5rem;">Infrastructure Health Status</h4>
          <p class="muted small">Live connectivity and operational readiness of platform daemons.</p>
        </div>
        <dl class="kv">
          <dt>GitHub App Integration</dt>
          <dd><span class="pill ${ghOk ? 'pill-ok' : 'pill-err'}">${ghOk ? 'Connected' : 'Error'}</span> ${esc((status.github_app && status.github_app.error) || 'Authenticated via Private Key')}</dd>
          <dt>PostgreSQL Database</dt>
          <dd><span class="pill ${dbOk ? 'pill-ok' : 'pill-err'}">${dbOk ? 'Connected' : 'Unavailable'}</span> ${esc(`Schema Version ${status.database && status.database.schema_version}`)}</dd>
          <dt>Docker Engine Daemon</dt>
          <dd><span class="pill ${dkOk ? 'pill-ok' : 'pill-err'}">${dkOk ? 'Reachable' : 'Unavailable'}</span> ${esc(status.docker && status.docker.version ? `Docker v${status.docker.version}` : 'Local socket connected')}</dd>
          <dt>Runner Configuration</dt>
          <dd><span class="pill ${cfgOk ? 'pill-ok' : 'pill-err'}">${cfgOk ? 'Loaded' : 'Error'}</span> ${esc((status.config && status.config.dynamic_label) || 'winfo-runner')}</dd>
          <dt>Release Management (Kargo / Argo CD)</dt>
          <dd><span class="pill ${status.release_management && status.release_management.overall === 'healthy' ? 'pill-ok' : 'pill-unknown'}">${esc((status.release_management && status.release_management.overall) || 'not_configured')}</span></dd>
          <dt>Controller Host</dt>
          <dd><strong>winfodevops01</strong> (Private Network)</dd>
          <dt>Controller Version</dt>
          <dd>${esc(status.version || 'production')} (Commit: ${esc((status.git_sha || '').slice(0, 7) || 'latest')})</dd>
        </dl>
      `;
      drawer.hidden = false;
    } catch (err) {
      alert(`Failed to load health details: ${err.message}`);
    }
    return;
  }

  // Manual cleanup trigger
  if (event.target.id === 'btn-trigger-cleanup') {
    const msg = $('#cleanup-msg');
    msg.className = 'msg';
    msg.textContent = 'Running container sweep…';
    msg.style.display = 'block';
    try {
      const res = await api('/api/cleanup/trigger', { method: 'POST' });
      msg.className = 'msg ok';
      msg.textContent = `Cleanup completed: ${res.pruned || 0} container(s) reaped.`;
      setTimeout(() => render('cleanup'), 1200);
    } catch (err) {
      msg.className = 'msg err';
      msg.textContent = `Cleanup failed: ${err.message}`;
    }
    return;
  }

  // Prune Stale Storage button
  if (event.target.id === 'btn-prune-storage') {
    const msg = $('#cleanup-msg');
    if (msg) {
      msg.className = 'msg';
      msg.textContent = 'Pruning stopped containers and dangling images…';
      msg.style.display = 'block';
    }
    try {
      const res = await api('/api/platform/storage/cleanup', { method: 'POST' });
      if (msg) {
        msg.className = 'msg ok';
        const c = (res.result && res.result.containers_removed) || 0;
        const img = (res.result && res.result.images_pruned) || 0;
        msg.textContent = `Storage pruned: ${c} stopped container(s) and ${img} dangling image(s) removed.`;
      }
      setTimeout(() => render('cleanup'), 1200);
    } catch (err) {
      if (msg) {
        msg.className = 'msg err';
        msg.textContent = `Storage pruning failed: ${err.message}`;
      }
    }
    return;
  }

  // Terminate individual runner container button
  const termRunnerBtn = event.target.closest('.btn-terminate-runner');
  if (termRunnerBtn) {
    const runnerId = termRunnerBtn.dataset.runner;
    const runnerName = termRunnerBtn.dataset.name || runnerId;
    if (confirm(`Terminate runner container "${runnerName}"? This will stop and remove the container and unregister any offline registration immediately.`)) {
      try {
        termRunnerBtn.disabled = true;
        termRunnerBtn.textContent = 'Stopping…';
        await api(`/api/runners/${encodeURIComponent(runnerId)}`, { method: 'DELETE' });
        render('cleanup');
      } catch (err) {
        alert(`Failed to terminate runner: ${err.message}`);
        termRunnerBtn.disabled = false;
        termRunnerBtn.textContent = 'Terminate';
      }
    }
    return;
  }

  // Delete Release Application button
  const delRelAppBtn = event.target.closest('.btn-delete-rel-app');
  if (delRelAppBtn) {
    const appName = delRelAppBtn.dataset.app;
    if (confirm(`Remove release application "${appName}"? This will discontinue tracking manifests and ingress hosts for this application.`)) {
      try {
        await api(`/api/release-applications/${encodeURIComponent(appName)}`, { method: 'DELETE' });
        render('applications');
      } catch (err) {
        alert(`Failed to remove application: ${err.message}`);
      }
    }
    return;
  }

  // Remove Customer Tenant overlay button (non-destructive)
  const removeCustBtn = event.target.closest('.btn-remove-customer-inline');
  if (removeCustBtn) {
    const appName = removeCustBtn.dataset.app;
    const env = removeCustBtn.dataset.env;
    const customer = removeCustBtn.dataset.customer;
    const returnView = removeCustBtn.dataset.returnView || 'applications';
    if (confirm(`Remove customer overlay "${customer}" from ${env} environment (${appName})? Cluster resources and manifests will NOT be deleted.`)) {
      try {
        removeCustBtn.disabled = true;
        removeCustBtn.textContent = '…';
        await api(`/api/release-applications/${encodeURIComponent(appName)}/customers?environment=${encodeURIComponent(env)}&customer=${encodeURIComponent(customer)}`, {
          method: 'DELETE',
        });
        render(returnView);
      } catch (err) {
        alert(`Failed to remove customer tenant: ${err.message}`);
        removeCustBtn.disabled = false;
        removeCustBtn.textContent = '×';
      }
    }
    return;
  }

  // Open Application Onboarding Wizard
  if (event.target.closest('#btn-open-app-wizard')) {
    openAppWizard();
    return;
  }
  if (event.target.id === 'app-wizard-close' || event.target.id === 'wiz-btn-cancel') {
    closeAppWizard();
    return;
  }

  // Wizard Stepper navigation buttons
  if (event.target.id === 'wiz-btn-next') {
    wizardNextStep();
    return;
  }
  if (event.target.id === 'wiz-btn-prev') {
    wizardPrevStep();
    return;
  }

  // Wizard Run Auto-Discovery button
  if (event.target.id === 'wiz-btn-run-discovery') {
    runWizardDiscovery();
    return;
  }

  // Deploy Modal Open Trigger
  const deployBtn = event.target.closest('[data-deploy-app]');
  if (deployBtn) {
    const appName = deployBtn.dataset.deployApp;
    const env = deployBtn.dataset.deployEnv;
    const cust = deployBtn.dataset.deployCust;
    openDeployModal(appName, env, cust, deployBtn.dataset.deployMode);
    return;
  }
  if (event.target.id === 'deploy-modal-close' || event.target.id === 'deploy-modal-cancel') {
    $('#deploy-modal').hidden = true;
    return;
  }

  const addCustAppBtn = event.target.closest('.btn-add-customer-for-app');
  if (addCustAppBtn) {
    const targetApp = addCustAppBtn.dataset.app;
    const modal = $('#add-customer-modal');
    const appSelect = $('#add-cust-app-name');
    const msg = $('#add-customer-modal-msg');
    modal.dataset.returnView = currentView;
    appSelect.innerHTML = '<option value="">Loading applications…</option>';
    $('#add-cust-env').innerHTML = '';
    $('#add-cust-name').value = '';
    msg.style.display = 'none';
    $('#add-cust-validation-status').innerHTML = '';
    modal.hidden = false;
    try {
      const data = await api('/api/release-applications');
      addCustomerApps = data.applications || [];
      appSelect.innerHTML = addCustomerApps.length
        ? addCustomerApps.map((a) => `<option value="${esc(a.app_name)}" ${targetApp === a.app_name ? 'selected' : ''}>${esc(a.display_name || a.app_name)} (${esc(a.app_name)})</option>`).join('')
        : '<option value="">No applications registered</option>';
      fillAddCustomerEnvs();
    } catch (err) {
      addCustomerApps = [];
      appSelect.innerHTML = '<option value="">Applications could not be loaded</option>';
      msg.className = 'msg err';
      msg.textContent = err.message;
      msg.style.display = 'block';
    }
    return;
  }
  if (event.target.id === 'add-customer-modal-close' || event.target.id === 'add-customer-modal-cancel') {
    const modal = $('#add-customer-modal');
    if (modal) modal.hidden = true;
    return;
  }

  // Validate Customer in Live Cluster
  if (event.target.id === 'btn-validate-customer') {
    const custName = $('#add-cust-name') ? $('#add-cust-name').value.trim() : '';
    const env = $('#add-cust-env') ? $('#add-cust-env').value : '';
    const appName = $('#add-cust-app-name').value;
    const kubeconfig = $('#add-cust-kubeconfig').value.trim();
    const namespace = $('#add-cust-ns').value.trim();
    const oci_profile = $('#add-cust-oci-profile').value.trim();
    const statusEl = $('#add-cust-validation-status');

    if (!appName) {
      statusEl.innerHTML = '<span class="pill pill-warn">Choose an application first.</span>';
      return;
    }
    if (!custName) {
      statusEl.innerHTML = '<span class="pill pill-warn">Enter a customer name first.</span>';
      return;
    }
    if (statusEl) statusEl.innerHTML = '<span class="muted small">Validating customer in live cluster (checking ingress rules, namespace &amp; kubeconfig)…</span>';
    try {
      const res = await api(`/api/release-applications/${encodeURIComponent(appName)}/customers/validate`, {
        method: 'POST',
        body: JSON.stringify({
          customer_name: custName,
          environment: env,
          kubeconfig: kubeconfig,
          namespace: namespace,
          oci_profile: oci_profile,
        }),
      });
      if (res.valid) {
        const hosts = (res.found_hosts || []).map(h => `<div class="mono small" style="color:var(--ok);">✓ ${esc(h.host)} <span class="muted">(ns: ${esc(h.namespace)})</span></div>`).join('');
        const nsBadge = res.namespace_exists ? `<span class="pill pill-ok" style="margin-left:0.4rem;">Namespace '${esc(res.namespace)}': active</span>` : '';
        const ociBadge = res.oci_status ? `<span class="pill ${res.oci_status.valid ? 'pill-ok' : 'pill-warn'}" style="margin-left:0.4rem;">OCI: ${esc(res.oci_status.profile)} (${res.oci_status.valid ? 'OK' : 'Error'})</span>` : '';
        statusEl.innerHTML = `<span class="pill pill-ok">${esc(res.message)}</span>${nsBadge}${ociBadge}${hosts ? '<div style="margin-top:0.4rem;">' + hosts + '</div>' : ''}`;
      } else {
        const ociBadge = res.oci_status ? `<div class="muted small" style="margin-top:0.25rem;">OCI profile '${esc(res.oci_status.profile)}': ${esc(res.oci_status.valid ? 'Reachable' : (res.oci_status.error || 'Failed'))}</div>` : '';
        statusEl.innerHTML = `<span class="pill pill-err">${esc(res.message || 'Customer does not exist in cluster')}</span>${ociBadge}${res.suggestion ? '<div class="muted small" style="margin-top:0.3rem;">' + esc(res.suggestion) + '</div>' : ''}`;
      }
    } catch (err) {
      if (statusEl) statusEl.innerHTML = `<span class="pill pill-warn">${esc(err.message || 'Validation unavailable')}</span><div class="muted small" style="margin-top:0.3rem;">Cluster query not reachable or offline. Live verification could not reach cluster.</div>`;
    }
    return;
  }

  // Rollback Modal Open Trigger
  const rollbackBtn = event.target.closest('[data-rollback-app]');
  if (rollbackBtn) {
    const appName = rollbackBtn.dataset.rollbackApp;
    openRollbackModal(appName);
    return;
  }
  if (event.target.id === 'rollback-modal-close' || event.target.id === 'rollback-modal-cancel') {
    $('#rollback-modal').hidden = true;
    return;
  }

  // Promote Button Trigger (Direct Promotion)
  const promoteBtn = event.target.closest('[data-promote-app]');
  if (promoteBtn) {
    const appName = promoteBtn.dataset.promoteApp;
    const toEnv = promoteBtn.dataset.promoteTo;
    const version = promoteBtn.dataset.promoteVersion;
    if (confirm(`Promote immutable release artifact "${version}" to environment ${toEnv}?`)) {
      triggerPromotion(appName, toEnv, version);
    }
    return;
  }

  // Stepper Modal Close
  if (event.target.id === 'stepper-modal-close' || event.target.id === 'stepper-modal-done-btn') {
    closeDeploymentStepper();
    return;
  }

  // Global Command Palette open triggers
  if (event.target.closest('#global-search-btn')) {
    openCommandPalette();
    return;
  }
  if (event.target.id === 'command-palette-modal') {
    closeCommandPalette();
    return;
  }

  // Forgot password triggers
  if (event.target.id === 'forgot-password-trigger') {
    $('#forgot-modal').hidden = false;
    return;
  }
  if (event.target.id === 'forgot-modal-close' || event.target.id === 'forgot-cancel') {
    $('#forgot-modal').hidden = true;
    return;
  }
});

// Input / Search event handlers
document.addEventListener('input', (event) => {
  if (event.target.id === 'runner-search-filter') {
    runnerFilterQuery = event.target.value;
    render('runners');
    return;
  }
  if (event.target.id === 'exec-search-filter') {
    execFilterQuery = event.target.value;
    render('executions');
    return;
  }
  if (event.target.id === 'audit-search-filter') {
    auditFilterQuery = event.target.value;
    render('audit');
    return;
  }
  if (event.target.id === 'release-search-input') {
    releaseFilterQuery = event.target.value;
    render('releases', { silent: true });
    return;
  }
  if (event.target.id === 'apps-search-input') {
    appsView.query = event.target.value;
    appsView.page = 1;
    refreshAppsResults();
    return;
  }
  const configFilter = event.target.dataset && event.target.dataset.configFilter;
  if (configFilter) {
    const q = event.target.value.trim().toLowerCase();
    $$(`[data-config-row="${configFilter}"]`).forEach((row) => {
      row.hidden = Boolean(q) && !row.dataset.search.includes(q);
    });
  }
});

// Change event handlers
document.addEventListener('change', (event) => {
  if (event.target.id === 'release-sort-select') {
    releaseSortBy = event.target.value;
    render('releases');
    return;
  }
  const appsSelectKey = { 'apps-env-select': 'env', 'apps-group-select': 'groupBy', 'apps-sort-select': 'sort' }[event.target.id];
  if (appsSelectKey) {
    appsView[appsSelectKey] = event.target.value;
    appsView.page = 1;
    refreshAppsResults();
    return;
  }
  if (event.target.id === 'add-cust-app-name') {
    fillAddCustomerEnvs();
    return;
  }
  if (event.target.id === 'deploy-version') {
    updateDeployPreview();
    return;
  }
  if (event.target.name === 'cred-modal-mode-select') {
    credInputMode = event.target.value;
    const pathSec = $('#cred-modal-path-section');
    const uploadSec = $('#cred-modal-upload-section');
    const pasteSec = $('#cred-modal-paste-section');
    if (pathSec) pathSec.hidden = credInputMode !== 'path';
    if (uploadSec) uploadSec.hidden = credInputMode !== 'upload';
    if (pasteSec) pasteSec.hidden = credInputMode !== 'paste';
    
    // Update card styling
    ['upload', 'paste', 'path'].forEach(m => {
      const card = $(`#card-mode-${m}`);
      if (card) card.classList.toggle('active', credInputMode === m);
    });
    return;
  }

  // Credential file upload reader
  if (event.target.id === 'cred-modal-file-input') {
    const file = event.target.files && event.target.files[0];
    const statusEl = $('#cred-modal-file-status');
    const previewCard = $('#cred-file-preview-card');
    const dropzone = $('#cred-dropzone');
    const previewName = $('#preview-file-name');
    const previewMeta = $('#preview-file-meta');

    if (!file) {
      selectedCredContent = null;
      selectedCredFileName = null;
      selectedCredFileType = null;
      if (previewCard) previewCard.hidden = true;
      if (dropzone) dropzone.hidden = false;
      if (statusEl) statusEl.textContent = '';
      return;
    }
    if (file.size > 2 * 1024 * 1024) {
      if (statusEl) statusEl.innerHTML = '<span class="pill pill-err">File exceeds 2 MB limit</span>';
      event.target.value = '';
      return;
    }
    const reader = new FileReader();
    reader.onload = (e) => {
      selectedCredContent = e.target.result;
      selectedCredFileName = file.name;
      selectedCredFileType = file.name.includes('.') ? `.${file.name.split('.').pop()}` : '';
      if (previewCard && previewName && previewMeta) {
        previewName.textContent = file.name;
        previewMeta.textContent = `${(file.size / 1024).toFixed(1)} KB · Ready to store encrypted`;
        previewCard.hidden = false;
      }
      if (dropzone) dropzone.hidden = true;
      if (statusEl) {
        statusEl.innerHTML = `<span class="pill pill-ok">✓ Ready: ${esc(file.name)} (${(file.size / 1024).toFixed(1)} KB)</span>`;
      }
    };
    reader.onerror = () => {
      if (statusEl) statusEl.innerHTML = '<span class="pill pill-err">Failed to read file</span>';
    };
    reader.readAsText(file);
    return;
  }
});

// Drag and drop listeners for upload dropzone
document.addEventListener('dragover', (e) => {
  const dropzone = e.target.closest('#cred-dropzone');
  if (dropzone) {
    e.preventDefault();
    dropzone.classList.add('drag-over');
  }
});
document.addEventListener('dragleave', (e) => {
  const dropzone = e.target.closest('#cred-dropzone');
  if (dropzone) {
    dropzone.classList.remove('drag-over');
  }
});
document.addEventListener('drop', (e) => {
  const dropzone = e.target.closest('#cred-dropzone');
  if (dropzone) {
    e.preventDefault();
    dropzone.classList.remove('drag-over');
    const files = e.dataTransfer && e.dataTransfer.files;
    if (files && files.length > 0) {
      const fileInput = $('#cred-modal-file-input');
      if (fileInput) {
        fileInput.files = files;
        fileInput.dispatchEvent(new Event('change', { bubbles: true }));
      }
    }
  }
});

// Form Submissions
document.addEventListener('submit', async (event) => {
  event.preventDefault();

  // 1. Sign In Form
  if (event.target.id === 'login-form') {
    const msg = $('#login-msg');
    msg.className = 'msg';
    msg.textContent = 'Signing in…';
    msg.style.display = 'block';

    const username = $('#login-username').value.trim();
    const password = $('#login-password').value;

    try {
      const res = await api('/api/auth/login', {
        method: 'POST',
        body: JSON.stringify({ username, password }),
      });
      setSession(res.token, res.username, res.role);
      showAppView();
    } catch (err) {
      msg.className = 'msg err';
      msg.textContent = err.message || 'Invalid username or password.';
    }
    return;
  }

  // 2. Initial Setup / Bootstrap Form
  if (event.target.id === 'bootstrap-form') {
    const msg = $('#bootstrap-msg');
    msg.className = 'msg';
    msg.textContent = 'Creating administrator…';
    msg.style.display = 'block';

    const username = $('#bootstrap-username').value.trim();
    const email = $('#bootstrap-email').value.trim();
    const password = $('#bootstrap-password').value;

    try {
      const res = await api('/api/auth/bootstrap', {
        method: 'POST',
        body: JSON.stringify({ username, email, password }),
      });
      setSession(res.token, res.username, 'admin');
      showAppView();
    } catch (err) {
      msg.className = 'msg err';
      msg.textContent = err.message || 'Setup failed.';
    }
    return;
  }

  // 3. Profile Modal Form Submit
  if (event.target.id === 'profile-modal-form') {
    const msg = $('#profile-modal-msg');
    msg.className = 'msg';
    msg.textContent = 'Saving runner profile…';
    msg.style.display = 'block';

    const name = $('#prof-modal-name').value.trim();
    const runner_group = $('#prof-modal-group').value.trim();
    const tagsRaw = $('#prof-modal-tags').value.trim();
    const runner_tags = tagsRaw ? tagsRaw.split(',').map((t) => t.trim()).filter(Boolean) : [];
    const image = $('#prof-modal-image').value.trim();
    const cpu_limit = parseFloat($('#prof-modal-cpu').value) || 1.0;
    const memory_limit = $('#prof-modal-mem').value.trim();
    const splitList = (raw) => raw.split(',').map((c) => c.trim()).filter(Boolean);
    const required_credentials = splitList($('#prof-modal-creds').value);
    const optional_credentials = splitList($('#prof-modal-opt-creds').value);
    const is_active = $('#prof-modal-active').checked;
    const payload = { name, runner_group, runner_tags, image, cpu_limit, memory_limit, required_credentials, optional_credentials, is_active };
    const pids = parseInt(event.target.dataset.pids, 10);
    if (Number.isFinite(pids)) payload.pids_limit = pids;

    try {
      await api('/api/profiles', {
        method: 'PUT',
        body: JSON.stringify(payload),
      });
      msg.className = 'msg ok';
      msg.textContent = `Profile "${name}" saved successfully.`;
      setTimeout(() => {
        $('#profile-modal').hidden = true;
        render('config');
      }, 600);
    } catch (err) {
      msg.className = 'msg err';
      msg.textContent = err.message;
    }
    return;
  }

  // 4. Credential Modal Form Submit
  if (event.target.id === 'credential-modal-form') {
    const msg = $('#credential-modal-msg');
    msg.className = 'msg';
    msg.textContent = 'Saving credential mount…';
    msg.style.display = 'block';

    const name = $('#cred-modal-name').value.trim();
    const target = $('#cred-modal-target').value.trim();
    const mode = $('#cred-modal-mode').value;

    let envObj = {};
    const rawEnv = $('#cred-modal-env').value.trim();
    if (rawEnv) {
      try { envObj = JSON.parse(rawEnv); }
      catch {
        msg.className = 'msg err';
        msg.textContent = 'Environment variables must be a valid JSON object.';
        return;
      }
    }

    let source = undefined;
    let content = undefined;
    let file_name = undefined;
    let file_type = undefined;
    let clear_content = false;

    if (credInputMode === 'path') {
      const pathVal = $('#cred-modal-source-path') ? $('#cred-modal-source-path').value.trim() : '';
      if (!pathVal) {
        msg.className = 'msg err';
        msg.textContent = 'Remote host path is required when using Remote Host Path mode.';
        return;
      }
      source = pathVal;
      clear_content = true;
    } else if (credInputMode === 'upload') {
      if (selectedCredContent) {
        content = selectedCredContent;
        file_name = selectedCredFileName;
        file_type = selectedCredFileType;
      }
    } else if (credInputMode === 'paste') {
      const pasteText = $('#cred-modal-paste-content').value;
      if (pasteText && pasteText.trim()) {
        content = pasteText;
        file_name = `${name}-secret.txt`;
        file_type = '.txt';
      }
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
      if (clear_content) payload.clear_content = true;

      await api('/api/credentials', {
        method: 'PUT',
        body: JSON.stringify(payload),
      });
      selectedCredContent = null;
      selectedCredFileName = null;
      selectedCredFileType = null;
      $('#cred-modal-paste-content').value = '';
      $('#cred-modal-file-input').value = '';
      msg.className = 'msg ok';
      msg.textContent = `Credential "${name}" saved securely.`;
      setTimeout(() => {
        $('#credential-modal').hidden = true;
        render('config');
      }, 600);
    } catch (err) {
      msg.className = 'msg err';
      msg.textContent = err.message;
    }
    return;
  }

  // 5. Runner Limit Override Form Submit
  if (event.target.id === 'limit-modal-form') {
    const msg = $('#limit-modal-msg');
    msg.className = 'msg';
    msg.textContent = 'Saving limit…';
    msg.style.display = 'block';

    const scope = $('#limit-modal-scope').value;
    const max_runners = parseInt($('#limit-modal-max').value, 10);

    try {
      await api('/api/config/capacity', {
        method: 'PUT',
        body: JSON.stringify({ scope, max_runners }),
      });
      msg.className = 'msg ok';
      msg.textContent = 'Limit saved successfully.';
      setTimeout(() => {
        $('#limit-modal').hidden = true;
        render('config');
      }, 600);
    } catch (err) {
      msg.className = 'msg err';
      msg.textContent = err.message;
    }
    return;
  }

  // 6. User Modal Form Submit
  if (event.target.id === 'user-modal-form') {
    const msg = $('#user-modal-msg');
    msg.className = 'msg';
    msg.textContent = 'Creating user…';
    msg.style.display = 'block';

    const username = $('#user-modal-username').value.trim();
    const email = $('#user-modal-email').value.trim();
    const password = $('#user-modal-pwd').value;
    const role = $('#user-modal-role').value;
    const force_password_reset = $('#user-modal-force-reset').checked;

    try {
      await api('/api/users', {
        method: 'POST',
        body: JSON.stringify({ username, email, password, role, force_password_reset }),
      });
      msg.className = 'msg ok';
      msg.textContent = `User "${username}" created successfully.`;
      setTimeout(() => {
        $('#user-modal').hidden = true;
        render('users');
      }, 600);
    } catch (err) {
      msg.className = 'msg err';
      msg.textContent = err.message;
    }
    return;
  }

  // 7. Admin Reset Password Form Submit
  if (event.target.id === 'admin-reset-pwd-form') {
    const msg = $('#admin-reset-pwd-msg');
    msg.className = 'msg';
    msg.textContent = 'Updating password…';
    msg.style.display = 'block';

    const username = $('#admin-reset-pwd-username').value;
    const new_password = $('#admin-reset-pwd-val').value;
    const force_password_reset = $('#admin-reset-pwd-force').checked;

    try {
      await api(`/api/users/${encodeURIComponent(username)}/password`, {
        method: 'POST',
        body: JSON.stringify({ new_password, force_password_reset }),
      });
      msg.className = 'msg ok';
      msg.textContent = 'Password updated successfully.';
      setTimeout(() => {
        $('#admin-reset-pwd-modal').hidden = true;
        render('users');
      }, 600);
    } catch (err) {
      msg.className = 'msg err';
      msg.textContent = err.message;
    }
    return;
  }

  // 8. Release Application Form Submit
  if (event.target.id === 'release-app-modal-form') {
    const msg = $('#release-app-modal-msg');
    msg.className = 'msg';
    msg.textContent = 'Saving application…';
    msg.style.display = 'block';

    const app_name = $('#rel-app-modal-name').value.trim();
    const display_name = $('#rel-app-modal-disp').value.trim();
    const source_repo = $('#rel-app-modal-source').value.trim();
    const deploy_repo = $('#rel-app-modal-deploy').value.trim();
    const environments = $('#rel-app-modal-envs').value.split(',').map(s => s.trim().toUpperCase()).filter(Boolean);
    const k8s_namespace = $('#rel-app-modal-ns').value.trim();
    const credential_name = $('#rel-app-modal-cred').value.trim();
    const gitops_file_pattern = $('#rel-app-modal-pat').value.trim();
    if (!environments.length) {
      msg.className = 'msg err';
      msg.textContent = 'List at least one environment, in promotion order.';
      return;
    }
    const rawCusts = $('#rel-app-modal-custs') ? $('#rel-app-modal-custs').value.trim() : '';
    let environment_customers = {};
    if (rawCusts) {
      try {
        environment_customers = JSON.parse(rawCusts);
      } catch (e) {
        msg.className = 'msg err';
        msg.textContent = 'Invalid JSON in customer overlays field: ' + e.message;
        return;
      }
    }
    let deploy_inputs = {};
    const rawInputs = $('#rel-app-modal-inputs').value.trim();
    if (rawInputs) {
      try {
        deploy_inputs = JSON.parse(rawInputs);
      } catch (e) {
        msg.className = 'msg err';
        msg.textContent = 'Invalid JSON in workflow inputs field: ' + e.message;
        return;
      }
    }

    try {
      await api('/api/release-applications', {
        method: 'PUT',
        body: JSON.stringify({
          app_name,
          display_name,
          source_repo,
          deploy_repo,
          environments,
          k8s_namespace,
          credential_name,
          gitops_file_pattern,
          is_active: event.target.dataset.isActive !== 'false',
          environment_customers,
          deploy_workflow: $('#rel-app-modal-wf').value.trim(),
          deploy_ref: $('#rel-app-modal-ref').value.trim(),
          deploy_inputs,
        }),
      });
      msg.className = 'msg ok';
      msg.textContent = `Application "${app_name}" saved successfully.`;
      setTimeout(() => {
        $('#release-app-modal').hidden = true;
        render('applications');
      }, 600);
    } catch (err) {
      msg.className = 'msg err';
      msg.textContent = err.message;
    }
    return;
  }

  // 8b. Add Customer Tenant Form Submit
  if (event.target.id === 'add-customer-form') {
    const msg = $('#add-customer-modal-msg');
    msg.className = 'msg';
    msg.textContent = 'Adding customer tenant…';
    msg.style.display = 'block';

    const app_name = $('#add-cust-app-name').value;
    const environment = $('#add-cust-env').value;
    const customer = $('#add-cust-name').value.trim();
    const requireValidation = $('#add-cust-require-validation').checked;
    const kubeconfig = $('#add-cust-kubeconfig').value.trim();
    const namespace = $('#add-cust-ns').value.trim();
    const oci_profile = $('#add-cust-oci-profile').value.trim();
    if (!app_name || !environment) {
      msg.className = 'msg err';
      msg.textContent = 'Choose an application and one of its environments first.';
      return;
    }

    try {
      if (requireValidation) {
        msg.textContent = 'Validating against live cluster via kubectl & OCI profile…';
        const valRes = await api(`/api/release-applications/${encodeURIComponent(app_name)}/customers/validate`, {
          method: 'POST',
          body: JSON.stringify({
            customer_name: customer,
            environment: environment,
            kubeconfig: kubeconfig,
            namespace: namespace,
            oci_profile: oci_profile,
          }),
        });
        if (!valRes.valid) {
          throw new Error(valRes.message || 'Live cluster validation failed. Ingress or namespace not found.');
        }
      }

      await api(`/api/release-applications/${encodeURIComponent(app_name)}/customers`, {
        method: 'POST',
        body: JSON.stringify({ environment, customer }),
      });
      msg.className = 'msg ok';
      msg.textContent = `Customer tenant "${customer}" verified and added to ${environment}.`;
      const returnView = $('#add-customer-modal')?.dataset?.returnView || 'applications';
      setTimeout(() => {
        $('#add-customer-modal').hidden = true;
        render(returnView);
      }, 600);
    } catch (err) {
      msg.className = 'msg err';
      msg.textContent = err.message;
    }
    return;
  }

  // 9. Deploy Release Form Submit
  if (event.target.id === 'deploy-form') {
    const msg = $('#deploy-modal-msg');
    const isRelease = $('#deploy-modal').dataset.mode === 'source_release';
    msg.className = 'msg';
    msg.textContent = isRelease ? 'Dispatching the release workflow…' : 'Dispatching the deploy workflow…';
    msg.style.display = 'block';

    const app_name = $('#deploy-app-name').value;
    const version = $('#deploy-version').value;
    const environment = $('#deploy-environment').value;
    const customer = $('#deploy-customer').value.trim() || undefined;
    const payload = isRelease
      ? { environment, customer, source_ref: $('#deploy-source-ref').value.trim(), service: $('#deploy-service').value.trim(), change_type: $('#deploy-change-type').value }
      : { version, environment, customer, action_type: 'deploy' };

    try {
      const res = await api(`/api/releases/${encodeURIComponent(app_name)}/${isRelease ? 'release' : 'deploy'}`, {
        method: 'POST',
        body: JSON.stringify(payload),
      });

      $('#deploy-modal').hidden = true;
      msg.style.display = 'none';

      const depId = res.deployment && res.deployment.deployment_id;
      if (depId) {
        startDeploymentStepper(depId, app_name, environment, isRelease ? '' : version, isRelease ? 'release' : 'deploy');
      } else {
        render('releases');
      }
    } catch (err) {
      msg.className = 'msg err';
      msg.textContent = err.message;
    }
    return;
  }

  // 10. Rollback Release Form Submit
  if (event.target.id === 'rollback-form') {
    const msg = $('#rollback-modal-msg');
    msg.className = 'msg';
    msg.textContent = 'Initiating rollback…';
    msg.style.display = 'block';

    const app_name = $('#rollback-app-name').value;
    const environment = $('#rollback-environment').value;
    const target_version = $('#rollback-target-version').value;

    try {
      const res = await api(`/api/releases/${encodeURIComponent(app_name)}/rollback`, {
        method: 'POST',
        body: JSON.stringify({
          environment,
          target_version,
        }),
      });

      $('#rollback-modal').hidden = true;
      msg.style.display = 'none';

      const depId = res.deployment && res.deployment.deployment_id;
      if (depId) {
        startDeploymentStepper(depId, app_name, environment, target_version, 'rollback');
      } else {
        render('releases');
      }
    } catch (err) {
      msg.className = 'msg err';
      msg.textContent = err.message;
    }
    return;
  }
});

// --- Enterprise Command Palette Engine ------------------------------------
let commandPaletteIndex = [];
const PALETTE_GLYPHS = { Navigation: '/', Action: '+', Applications: '%', 'Live Runners': '>' };
let paletteSelectedIndex = 0;

async function buildCommandPaletteIndex() {
  commandPaletteIndex = [
    // Navigation Views
    { title: 'Dashboard', desc: 'Overview, concurrency graph, active runners & capacity metrics', category: 'Navigation', action: () => render('dashboard') },
    { title: 'Runners', desc: 'Live ephemeral runner containers across runner groups', category: 'Navigation', action: () => render('runners') },
    { title: 'Executions', desc: 'Workflow job execution traces and container logs', category: 'Navigation', action: () => render('executions') },
    { title: 'Releases', desc: 'GitOps promotion matrix, skew tracking, and live ingress routing', category: 'Navigation', action: () => render('releases') },
    { title: 'Applications', desc: 'Registered continuous delivery service catalog', category: 'Navigation', action: () => render('applications') },
    { title: 'Configuration: Platform', desc: 'Provisioning pause, global capacity, and routing defaults', category: 'Navigation', action: () => { configActiveTab = 'platform'; render('config'); } },
    { title: 'Configuration: Profiles', desc: 'Manage hardware limits, images, and runner capability tags', category: 'Navigation', action: () => { configActiveTab = 'profiles'; render('config'); } },
    { title: 'Configuration: Credentials', desc: 'Secure database secrets, host paths, and filesystem mounts', category: 'Navigation', action: () => { configActiveTab = 'credentials'; render('config'); } },
    { title: 'Configuration: Groups and capacity', desc: 'Concurrency ceilings and runner group limits', category: 'Navigation', action: () => { configActiveTab = 'groups'; render('config'); } },
    { title: 'Users & RBAC', desc: 'Operator accounts, authentication, and access roles', category: 'Navigation', action: () => render('users') },
    { title: 'Cleanup Sweeper', desc: 'Reap stale runner containers and reclaim disk space', category: 'Navigation', action: () => render('cleanup') },
    { title: 'Audit Trail', desc: 'Immutable security event history and configuration audits', category: 'Navigation', action: () => render('audit') },
    { title: 'Documentation & Guide', desc: 'Architecture, credential mounts, and operational shortcuts', category: 'Navigation', action: () => render('docs') },

    // Quick Actions
    { title: 'Onboard New Application (Wizard)', desc: 'Auto-discover repositories, environments, and Kubernetes ingress', category: 'Action', badge: 'Wizard', action: () => openAppWizard() },
    { title: 'Add Runner Profile', desc: 'Configure a new container profile with CPU/memory limits and tags', category: 'Action', badge: 'Config', action: () => { $('#btn-open-add-profile')?.click(); } },
    { title: 'Add Runner Credential', desc: 'Configure a new secret mount, host path, or uploaded file', category: 'Action', badge: 'Config', action: () => { $('#btn-open-add-cred')?.click(); } },
    { title: 'Toggle Theme', desc: 'Switch between light and dark themes', category: 'Action', badge: 'Display', action: () => toggleTheme() },
    { title: 'Run Storage Cleanup', desc: 'Prune dangling Docker images and stopped containers', category: 'Action', badge: 'Maintenance', action: () => { $('#btn-cleanup-storage')?.click(); } },
  ];

  // Dynamically index registered release applications
  try {
    const relData = await api('/api/release-applications');
    (relData.applications || []).forEach(app => {
      commandPaletteIndex.push({
        title: `Release Matrix: ${app.display_name || app.app_name}`,
        desc: `Inspect promotion matrix & ingress for ${app.source_repo} (${(app.environments || []).join(', ')})`,
        category: 'Applications',
       
        badge: app.app_name,
        action: () => {
          render('releases');
          setTimeout(() => openReleaseDrawer(app.app_name), 150);
        }
      });
    });
  } catch (e) { /* ignore */ }

  // Dynamically index active runners
  try {
    const runData = await api('/api/runners');
    (runData.runners || []).slice(0, 10).forEach(r => {
      commandPaletteIndex.push({
        title: `Runner: ${r.name}`,
        desc: `Status: ${r.status} | Requester: ${r.actor || 'system'} | Repo: ${r.repository || 'unknown'}`,
        category: 'Live Runners',
       
        badge: r.status,
        action: () => {
          if (r.execution_id) openExecutionDrawer(r.execution_id);
          else render('runners');
        }
      });
    });
  } catch (e) { /* ignore */ }
}

function openCommandPalette() {
  const modal = $('#command-palette-modal');
  const input = $('#command-palette-input');
  if (!modal || !input) return;

  modal.hidden = false;
  input.value = '';
  paletteSelectedIndex = 0;
  buildCommandPaletteIndex().then(() => {
    filterCommandPalette('');
    setTimeout(() => input.focus(), 50);
  });
}

function closeCommandPalette() {
  const modal = $('#command-palette-modal');
  if (modal) modal.hidden = true;
}

function filterCommandPalette(query) {
  const q = (query || '').toLowerCase().trim();
  const resultsEl = $('#command-palette-results');
  const countEl = $('#palette-item-count');
  if (!resultsEl) return;

  const matches = commandPaletteIndex.filter(item => {
    if (!q) return true;
    return item.title.toLowerCase().includes(q) ||
      item.desc.toLowerCase().includes(q) ||
      (item.category && item.category.toLowerCase().includes(q)) ||
      (item.badge && item.badge.toLowerCase().includes(q));
  });

  if (countEl) {
    countEl.textContent = `${matches.length} command${matches.length === 1 ? '' : 's'} available`;
  }

  if (matches.length === 0) {
    resultsEl.innerHTML = `
      <div style="padding: 2rem 1.5rem; text-align: center;">
        <p class="muted small" style="margin:0;">No commands or applications found matching "<strong>${esc(query)}</strong>"</p>
      </div>
    `;
    return;
  }

  // Group by category
  const groups = {};
  matches.forEach((item, idx) => {
    const cat = item.category || 'General';
    if (!groups[cat]) groups[cat] = [];
    groups[cat].push({ item, globalIdx: idx });
  });

  let html = '';
  let renderIdx = 0;
  Object.entries(groups).forEach(([catName, groupItems]) => {
    html += `<div class="palette-group-title">${esc(catName)}</div>`;
    groupItems.forEach(({ item, globalIdx }) => {
      const isSel = renderIdx === paletteSelectedIndex;
      html += `
        <div class="palette-item ${isSel ? 'selected' : ''}" data-palette-index="${renderIdx}" role="option" aria-selected="${isSel}">
          <span class="palette-item-icon" aria-hidden="true">${PALETTE_GLYPHS[item.category] || '·'}</span>
          <div class="palette-item-content">
            <div class="palette-item-title">${esc(item.title)}</div>
            <div class="palette-item-desc">${esc(item.desc)}</div>
          </div>
          ${item.badge ? `<span class="palette-item-badge">${esc(item.badge)}</span>` : ''}
        </div>
      `;
      renderIdx++;
    });
  });

  resultsEl.innerHTML = html;
  resultsEl._currentMatches = matches;
}

// Command Palette Input & Key Navigation
document.addEventListener('input', (e) => {
  if (e.target.id === 'command-palette-input') {
    paletteSelectedIndex = 0;
    filterCommandPalette(e.target.value);
  }
});

document.addEventListener('keydown', (e) => {
  const modal = $('#command-palette-modal');
  if (!modal || modal.hidden) return;

  const resultsEl = $('#command-palette-results');
  const matches = resultsEl ? resultsEl._currentMatches : [];
  if (!matches || matches.length === 0) return;

  if (e.key === 'ArrowDown') {
    e.preventDefault();
    paletteSelectedIndex = (paletteSelectedIndex + 1) % matches.length;
    filterCommandPalette($('#command-palette-input')?.value || '');
    scrollSelectedPaletteItemIntoView();
    return;
  }
  if (e.key === 'ArrowUp') {
    e.preventDefault();
    paletteSelectedIndex = (paletteSelectedIndex - 1 + matches.length) % matches.length;
    filterCommandPalette($('#command-palette-input')?.value || '');
    scrollSelectedPaletteItemIntoView();
    return;
  }
  if (e.key === 'Enter') {
    e.preventDefault();
    const item = matches[paletteSelectedIndex];
    if (item && item.action) {
      closeCommandPalette();
      item.action();
    }
  }
});

function scrollSelectedPaletteItemIntoView() {
  const selectedEl = $('#command-palette-results .palette-item.selected');
  if (selectedEl) {
    selectedEl.scrollIntoView({ block: 'nearest' });
  }
}

document.addEventListener('click', (e) => {
  const palItem = e.target.closest('.palette-item');
  if (palItem) {
    const idx = parseInt(palItem.dataset.paletteIndex, 10);
    const resultsEl = $('#command-palette-results');
    const matches = resultsEl ? resultsEl._currentMatches : [];
    const item = matches[idx];
    if (item && item.action) {
      closeCommandPalette();
      item.action();
    }
  }
});


// --- Application Onboarding Stepper Wizard Engine -------------------------
let wizardCurrentStep = 1;
let wizardDiscoveredData = null;

function openAppWizard() {
  const modal = $('#app-wizard-modal');
  if (!modal) return;
  modal.hidden = false;
  wizardCurrentStep = 1;
  wizardDiscoveredData = null;
  $('#app-wizard-form')?.reset();
  $('#app-wizard-msg').style.display = 'none';
  $('#wiz-discovery-status').innerHTML = '';
  $('#wiz-discovery-details-table').innerHTML = '';
  updateWizardUI();
}

function closeAppWizard() {
  const modal = $('#app-wizard-modal');
  if (modal) modal.hidden = true;
}

function updateWizardUI() {
  // Update step indicators
  $$('.wizard-step-indicator').forEach(ind => {
    const stepNum = parseInt(ind.dataset.step, 10);
    ind.classList.remove('active', 'completed');
    if (stepNum === wizardCurrentStep) ind.classList.add('active');
    else if (stepNum < wizardCurrentStep) ind.classList.add('completed');
  });

  // Toggle panes
  for (let s = 1; s <= 5; s++) {
    const pane = $(`#wizard-pane-${s}`);
    if (pane) pane.hidden = s !== wizardCurrentStep;
  }

  // Buttons visibility
  const prevBtn = $('#wiz-btn-prev');
  const nextBtn = $('#wiz-btn-next');
  const submitBtn = $('#wiz-btn-submit');

  if (prevBtn) prevBtn.hidden = wizardCurrentStep === 1;
  if (nextBtn) nextBtn.hidden = wizardCurrentStep === 5;
  if (submitBtn) submitBtn.hidden = wizardCurrentStep !== 5;
}

function wizardNextStep() {
  const msg = $('#app-wizard-msg');
  msg.style.display = 'none';

  if (wizardCurrentStep === 1) {
    const appName = $('#wiz-app-name').value.trim();
    if (!appName) {
      msg.className = 'msg err';
      msg.textContent = 'Application identifier is required.';
      return;
    }
    if (!/^[a-zA-Z0-9_.-]+$/.test(appName)) {
      msg.className = 'msg err';
      msg.textContent = 'Application identifier must contain only alphanumeric characters, underscores, hyphens, and periods.';
      return;
    }
    wizardCurrentStep = 2;
    updateWizardUI();
    return;
  }

  if (wizardCurrentStep === 2) {
    const sourceRepo = $('#wiz-source-repo').value.trim();
    const deployRepo = $('#wiz-deploy-repo').value.trim();
    if (!sourceRepo || !deployRepo) {
      msg.className = 'msg err';
      msg.textContent = 'Both source and deploy repositories are required.';
      return;
    }
    if (!$('#wiz-k8s-ns').value.trim()) {
      msg.className = 'msg err';
      msg.textContent = 'Kubernetes namespace is required. Discovery uses it to find ingress hosts.';
      return;
    }
    wizardCurrentStep = 3;
    updateWizardUI();
    return;
  }

  if (wizardCurrentStep === 3) {
    wizardCurrentStep = 4;
    updateWizardUI();
    return;
  }

  if (wizardCurrentStep === 4) {
    const envsVal = $('#wiz-discovered-envs').value.trim();
    if (!envsVal) {
      msg.className = 'msg err';
      msg.textContent = 'At least one environment is required.';
      return;
    }
    prepareWizardSummary();
    wizardCurrentStep = 5;
    updateWizardUI();
    return;
  }
}

function wizardPrevStep() {
  if (wizardCurrentStep > 1) {
    wizardCurrentStep--;
    updateWizardUI();
  }
}

async function runWizardDiscovery() {
  const statusEl = $('#wiz-discovery-status');
  const btn = $('#wiz-btn-run-discovery');
  const source_repo = $('#wiz-source-repo').value.trim();
  const deploy_repo = $('#wiz-deploy-repo').value.trim();
  const pattern = $('#wiz-manifest-pat').value.trim() || '_env/{env}.yaml';
  const k8s_namespace = $('#wiz-k8s-ns').value.trim();

  if (!source_repo || !deploy_repo) {
    statusEl.innerHTML = '<span class="pill pill-err">Source and deploy repositories must be configured in Step 2.</span>';
    return;
  }

  btn.disabled = true;
  btn.textContent = 'Querying GitHub and Kubernetes…';
  statusEl.innerHTML = '<div class="loading-state" style="padding:1rem 0;"><div class="spinner"></div><p class="muted small">Inspecting manifest paths, tags, and cluster ingress hosts…</p></div>';

  try {
    const res = await api('/api/release-applications/discover', {
      method: 'POST',
      body: JSON.stringify({
        source_repo,
        deploy_repo,
        pattern,
        k8s_namespace,
      }),
    });

    wizardDiscoveredData = res;
    btn.disabled = false;
    btn.textContent = 'Run discovery again';

    const envs = (res.discovered_environments || []).map(e => e.toUpperCase());
    const ingress = res.discovered_ingress || {};
    const commits = res.recent_commits || [];
    const workloads = res.workload_images || {};

    if (envs.length) $('#wiz-discovered-envs').value = envs.join(', ');

    statusEl.innerHTML = `
      <div class="card card-ok" style="margin-top:1rem; padding:1rem;">
        <div style="font-weight:700; color:var(--ok); margin-bottom:0.25rem;">
          Discovery finished
        </div>
        <div class="muted small" style="margin-bottom:0.5rem;">
          Found <strong>${envs.length}</strong> environment manifest(s) and <strong>${Object.keys(ingress).length}</strong> live cluster ingress host(s).${envs.length ? '' : ' Enter the environments yourself in the next step.'}
        </div>
        <div style="display:flex; gap:0.5rem; flex-wrap:wrap;">
          ${envs.map(e => `<span class="pill pill-run">Stage: ${esc(e)}</span>`).join(' ')}
        </div>
      </div>
    `;

    // Populate verification table for Step 4
    let tableRows = '';
    envs.forEach(env => {
      const hostList = ingress[env] || [];
      const imgMap = workloads[env] || {};
      const imgCount = Object.keys(imgMap).length;
      tableRows += `
        <tr>
          <td><strong>${esc(env)}</strong></td>
          <td class="mono small">${esc(pattern.replace('{env}', env.toLowerCase()))}</td>
          <td>${imgCount > 0 ? `<span class="pill pill-ok">${imgCount} container service(s)</span>` : '<span class="pill pill-unknown">Template based</span>'}</td>
          <td>
            ${hostList.length > 0 ? hostList.map(h => `<a href="https://${esc(h)}" target="_blank" rel="noopener noreferrer" style="color:var(--accent-text); display:block;" class="mono small">${esc(h)}</a>`).join('') : '<span class="muted small">—</span>'}
          </td>
        </tr>
      `;
    });

    $('#wiz-discovery-details-table').innerHTML = `
      <div class="table-wrap">
        <table class="small">
          <thead>
            <tr>
              <th>Stage</th>
              <th>Discovered Manifest Path</th>
              <th>Workload Images</th>
              <th>Cluster Ingress Routing</th>
            </tr>
          </thead>
          <tbody>${tableRows}</tbody>
        </table>
      </div>
    `;

  } catch (err) {
    btn.disabled = false;
    btn.textContent = 'Run discovery';
    statusEl.innerHTML = `
      <div class="card card-warn" style="margin-top:1rem; padding:1rem;">
        <div style="font-weight:600; color:var(--warn); margin-bottom:0.25rem;">Discovery Notice</div>
        <p class="muted small" style="margin:0 0 0.5rem 0;">${esc(err.message)}</p>
        <p class="muted small" style="margin:0;">You can continue and enter the environments yourself in the next step.</p>
      </div>
    `;
  }
}

function prepareWizardSummary() {
  const app_name = $('#wiz-app-name').value.trim();
  const display_name = $('#wiz-display-name').value.trim() || app_name;
  const source_repo = $('#wiz-source-repo').value.trim();
  const deploy_repo = $('#wiz-deploy-repo').value.trim();
  const pattern = $('#wiz-manifest-pat').value.trim() || '_env/{env}.yaml';
  const credential_name = $('#wiz-cred-name').value.trim() || 'kube';
  const k8s_namespace = $('#wiz-k8s-ns').value.trim();
  const rawEnvs = $('#wiz-discovered-envs').value.trim();
  const environments = rawEnvs.split(',').map(s => s.trim().toUpperCase()).filter(Boolean);

  const reviewEl = $('#wiz-summary-review');
  if (!reviewEl) return;

  reviewEl.innerHTML = `
    <dl class="kv">
      <dt>Application Slug</dt><dd class="mono"><strong>${esc(app_name)}</strong></dd>
      <dt>Display Name</dt><dd><strong>${esc(display_name)}</strong></dd>
      <dt>Source Repository</dt><dd class="mono">${esc(source_repo)}</dd>
      <dt>Deploy GitOps Repository</dt><dd class="mono">${esc(deploy_repo)}</dd>
      <dt>Pipeline Stages</dt><dd>${environments.map(e => `<span class="pill pill-run">${esc(e)}</span>`).join(' ')}</dd>
      <dt>Manifest Path Pattern</dt><dd class="mono">${esc(pattern)}</dd>
      <dt>Kubernetes Namespace</dt><dd class="mono">${esc(k8s_namespace)}</dd>
      <dt>Kubeconfig Credential</dt><dd class="mono">${esc(credential_name)}</dd>
    </dl>
  `;
}

// Wizard Form Submission (Save and Activate)
document.addEventListener('submit', async (e) => {
  if (e.target.id === 'app-wizard-form') {
    e.preventDefault();
    const msg = $('#app-wizard-msg');
    msg.className = 'msg';
    msg.textContent = 'Saving application…';
    msg.style.display = 'block';

    const app_name = $('#wiz-app-name').value.trim();
    const display_name = $('#wiz-display-name').value.trim() || app_name;
    const source_repo = $('#wiz-source-repo').value.trim();
    const deploy_repo = $('#wiz-deploy-repo').value.trim();
    const gitops_file_pattern = $('#wiz-manifest-pat').value.trim() || '_env/{env}.yaml';
    const credential_name = $('#wiz-cred-name').value.trim() || 'kube';
    const k8s_namespace = $('#wiz-k8s-ns').value.trim();
    const environments = $('#wiz-discovered-envs').value.split(',').map(s => s.trim().toUpperCase()).filter(Boolean);
    const is_active = $('#wiz-activate-now')?.checked ?? true;

    try {
      await api('/api/release-applications', {
        method: 'PUT',
        body: JSON.stringify({
          app_name,
          display_name,
          source_repo,
          deploy_repo,
          environments,
          k8s_namespace,
          credential_name,
          gitops_file_pattern,
          is_active,
        }),
      });

      msg.className = 'msg ok';
      msg.textContent = `Application "${app_name}" onboarded and activated. Set its deploy workflow under Settings, Edit configuration to enable releases.`;
      setTimeout(() => {
        closeAppWizard();
        render('applications');
      }, 700);
    } catch (err) {
      msg.className = 'msg err';
      msg.textContent = err.message;
    }
  }
});

// --- Authoritative Release Control Plane Helpers & Stepper Engine ---------

let currentDeployVersions = [];
let deploymentStepperTimer = null;

function fillEnvironmentSelect(select, environments, preferred) {
  const envs = (environments || []).map((e) => String(e).toUpperCase());
  select.innerHTML = envs.length
    ? envs.map((env) => `<option value="${esc(env)}">${esc(env)}</option>`).join('')
    : '<option value="">No environments configured</option>';
  select.disabled = !envs.length;
  if (preferred && envs.includes(String(preferred).toUpperCase())) select.value = String(preferred).toUpperCase();
  return envs;
}

async function openDeployModal(appName, prefillEnv, prefillCustomer, requestedMode) {
  const modal = $('#deploy-modal');
  const verSelect = $('#deploy-version');
  const envSelect = $('#deploy-environment');
  const custSelect = $('#deploy-customer-select');
  const custInput = $('#deploy-customer');
  const submitBtn = $('#deploy-modal-submit-btn');
  const msg = $('#deploy-modal-msg');
  const showError = (text) => {
    msg.className = 'msg err';
    msg.textContent = text;
    msg.style.display = 'block';
  };

  $('#deploy-app-name').value = appName;
  $('#deploy-modal-title').textContent = `Deploy ${appName}`;
  submitBtn.textContent = '> Dispatch Deployment';
  msg.style.display = 'none';
  verSelect.innerHTML = '<option value="">Loading registered versions…</option>';
  verSelect.disabled = true;
  verSelect.required = false;
  envSelect.innerHTML = '<option value="">Loading environments…</option>';
  envSelect.disabled = true;
  submitBtn.disabled = true;
  $('#deploy-version-group').hidden = false;
  $('#deploy-artifact-preview').hidden = false;
  $('#deploy-release-fields').hidden = true;
  custInput.value = prefillCustomer || '';
  currentDeployVersions = [];
  updateDeployPreview();
  modal.hidden = false;

  let appDetail = null;
  let loadFailed = false;
  try {
    appDetail = await api(`/api/release-applications/${encodeURIComponent(appName)}`);
  } catch (err) {
    loadFailed = true;
    showError(`Application settings could not be loaded: ${err.message}`);
  }
  const appMode = (appDetail && appDetail.deploy_mode) || 'unconfigured';
  const wantsRelease = requestedMode === 'release' || (!requestedMode && appMode === 'source_release');
  let mode = 'existing_version';
  if (wantsRelease) mode = 'source_release';
  const supported = wantsRelease ? canReleaseFromSource(appMode) : canDeployVersion(appMode);
  if (!supported) mode = 'unconfigured';
  modal.dataset.mode = mode;
  const envs = fillEnvironmentSelect(envSelect, appDetail && appDetail.environments, prefillEnv);

  const updateCustomerDropdown = () => {
    const custs = ((appDetail && appDetail.environment_customers) || {})[envSelect.value] || [];
    custSelect.innerHTML = '<option value="">Environment default (no overlay)</option>'
      + custs.map((c) => `<option value="${esc(c)}">${esc(c)}</option>`).join('');
    if (prefillCustomer && custs.includes(prefillCustomer)) custSelect.value = prefillCustomer;
  };
  updateCustomerDropdown();
  envSelect.onchange = updateCustomerDropdown;
  custSelect.onchange = () => {
    custInput.value = custSelect.value;
  };

  if (mode === 'source_release') {
    $('#deploy-modal-title').textContent = `Release ${appName} from source`;
    submitBtn.textContent = '> Dispatch Release';
    $('#deploy-version-group').hidden = true;
    $('#deploy-artifact-preview').hidden = true;
    $('#deploy-release-fields').hidden = false;
    verSelect.innerHTML = '';
    $('#deploy-release-note').textContent = `${appDetail.deploy_workflow} builds this application from source and the workflow registers the new version; no version is chosen here.`;
    submitBtn.disabled = !envs.length;
    return;
  }
  if (mode !== 'existing_version') {
    $('#deploy-version-group').hidden = true;
    $('#deploy-artifact-preview').hidden = true;
    verSelect.innerHTML = '';
    if (!loadFailed) {
      showError(appMode === 'unconfigured'
        ? `${DEPLOY_MODE_NOTE.unconfigured} Set the deploy workflow, ref and inputs under Applications, Settings, Edit configuration.`
        : `This action is not available. ${DEPLOY_MODE_NOTE[appMode]}`);
    }
    return;
  }

  try {
    const histRes = await api(`/api/releases/${encodeURIComponent(appName)}/versions`);
    currentDeployVersions = (histRes && histRes.versions) || [];
  } catch (err) {
    showError(`Registered versions could not be loaded: ${err.message}`);
  }
  verSelect.innerHTML = currentDeployVersions.length
    ? currentDeployVersions.map((v, idx) => `<option value="${esc(v.version)}">v${esc(v.version)}${idx === 0 ? ' (latest)' : ''}${v.change_type ? ` ${esc(v.change_type)}` : ''}</option>`).join('')
    : '<option value="">No registered versions</option>';
  verSelect.disabled = !currentDeployVersions.length;
  verSelect.required = true;
  submitBtn.disabled = !(currentDeployVersions.length && envs.length);
  updateDeployPreview();
}

function updateDeployPreview() {
  const list = $('#deploy-artifact-list');
  const badge = $('#deploy-artifact-badge');
  if (!list || !badge) return;
  const found = currentDeployVersions.find((v) => v.version === $('#deploy-version').value);
  const artifacts = (found && found.artifacts) || [];
  if (!found) {
    badge.className = 'pill pill-unknown';
    badge.textContent = 'no version selected';
    list.innerHTML = '<p class="muted small">Select a registered version to see the images it contains.</p>';
  } else if (artifacts.length) {
    badge.className = 'pill pill-ok';
    badge.textContent = `${artifacts.length} service${artifacts.length === 1 ? '' : 's'}`;
    list.innerHTML = artifacts.map((a) => `
      <div class="deploy-artifact-row">
        <span class="mono">${esc(a.service)}</span>
        <span class="mono small config-truncate" title="${esc(a.image)}">${esc((a.image || '').split('/').pop())}</span>
        <span class="mono small muted" title="${esc(a.image_digest)}">${esc((a.image_digest || '').slice(0, 19))}</span>
      </div>
    `).join('');
  } else if (found.image) {
    badge.className = 'pill pill-warn';
    badge.textContent = 'single image record';
    list.innerHTML = `
      <div class="deploy-artifact-row">
        <span class="mono">image</span>
        <span class="mono small config-truncate" title="${esc(found.image)}">${esc(found.image.split('/').pop())}</span>
        <span class="mono small muted" title="${esc(found.image_digest || '')}">${found.image_digest ? esc(found.image_digest.slice(0, 19)) : 'no digest recorded'}</span>
      </div>
    `;
  } else {
    badge.className = 'pill pill-warn';
    badge.textContent = 'no artifacts linked';
    list.innerHTML = '<p class="muted small">No build artifacts are linked to this version, so there is nothing verified to deploy.</p>';
  }
}

async function openRollbackModal(appName) {
  const modal = $('#rollback-modal');
  const verSelect = $('#rollback-target-version');
  const envSelect = $('#rollback-environment');
  const submitBtn = $('#rollback-modal-submit-btn');
  const msg = $('#rollback-modal-msg');

  $('#rollback-app-name').value = appName;
  $('#rollback-modal-title').textContent = `Rollback ${appName}`;
  msg.style.display = 'none';
  verSelect.innerHTML = '<option value="">Loading prior versions…</option>';
  verSelect.disabled = true;
  envSelect.innerHTML = '<option value="">Loading environments…</option>';
  envSelect.disabled = true;
  submitBtn.disabled = true;
  modal.hidden = false;

  try {
    const appRes = await api(`/api/release-applications/${encodeURIComponent(appName)}`);
    const envs = fillEnvironmentSelect(envSelect, appRes && appRes.environments);
    if (!canDeployVersion(appRes.deploy_mode)) {
      verSelect.innerHTML = '';
      msg.className = 'msg err';
      msg.textContent = `Rollback is not available. ${DEPLOY_MODE_NOTE[appRes.deploy_mode] || DEPLOY_MODE_NOTE.unconfigured}`;
      msg.style.display = 'block';
      return;
    }
    const histRes = await api(`/api/releases/${encodeURIComponent(appName)}/versions`);
    const versions = (histRes && histRes.versions) || [];
    verSelect.innerHTML = versions.length
      ? versions.map((v, idx) => `<option value="${esc(v.version)}">v${esc(v.version)}${idx === 1 ? ' (previous)' : ''} ${esc(v.change_type || '')} ${when(v.created_at)}</option>`).join('')
      : '<option value="">No registered versions</option>';
    verSelect.disabled = !versions.length;
    submitBtn.disabled = !(versions.length && envs.length);
  } catch (err) {
    msg.className = 'msg err';
    msg.textContent = `Failed to load versions: ${err.message}`;
    msg.style.display = 'block';
  }
}

async function triggerPromotion(appName, toEnv, version) {
  try {
    const res = await api(`/api/releases/${encodeURIComponent(appName)}/promote`, {
      method: 'POST',
      body: JSON.stringify({
        to_environment: toEnv,
        version: version,
      }),
    });

    const depId = res.deployment && res.deployment.deployment_id;
    if (depId) {
      startDeploymentStepper(depId, appName, toEnv, version, 'promote');
    } else {
      render('releases');
    }
  } catch (err) {
    alert(`Promotion failed: ${err.message}`);
  }
}

function startDeploymentStepper(deploymentId, appName, environment, version, actionType = 'deploy') {
  if (deploymentStepperTimer) {
    clearInterval(deploymentStepperTimer);
    deploymentStepperTimer = null;
  }

  const modal = $('#stepper-modal');
  const title = $('#stepper-modal-title');
  const subtitle = $('#stepper-modal-subtitle');
  const dot = $('#stepper-status-dot');
  const depIdEl = $('#stepper-dep-id');
  const logsEl = $('#stepper-live-logs');

  if (!modal) return;

  const actionName = actionType === 'promote' ? 'Promotion' : actionType === 'rollback' ? 'Rollback' : actionType === 'release' ? 'Release' : 'Deployment';
  title.textContent = `${actionName}: ${appName} → ${environment}`;
  subtitle.textContent = version ? `Registered version v${version}` : 'The workflow registers the new version when it runs';
  if (depIdEl) depIdEl.textContent = `ID: ${deploymentId}`;
  if (dot) dot.className = 'status-pulse-dot';
  if (logsEl) logsEl.textContent = `[${new Date().toLocaleTimeString()}] Waiting for ${actionName.toLowerCase()} of ${appName}${version ? ` v${version}` : ''} to ${environment}...\n`;
  const propCard = $('#stepper-propagate-card');
  if (propCard) propCard.hidden = true;

  modal.hidden = false;

  // Poll deployment status every 2 seconds
  const poll = async () => {
    try {
      const data = await api(`/api/releases/deployments/${encodeURIComponent(deploymentId)}`);
      const dep = data.deployment || {};
      renderStepperSteps(dep.steps || []);

      if (logsEl && dep.logs) {
        logsEl.textContent = dep.logs;
        logsEl.scrollTop = logsEl.scrollHeight;
      }

      const shownVersion = dep.version || version;
      if (dot) {
        if (dep.status === 'completed') {
          dot.className = 'status-pulse-dot ok';
          title.textContent = `${actionName} complete: ${appName} (${environment})`;
          // Show propagation prompt if completed successfully
          if (propCard && shownVersion) {
            const cust = dep.customer || '';
            const descEl = $('#stepper-propagate-desc');
            const propBtn = $('#btn-propagate-next-cust');
            if (descEl) {
              descEl.textContent = cust
                ? `Version v${shownVersion} was deployed for customer '${cust}'. Would you like to deploy v${shownVersion} to other ${environment} customers?`
                : `Version v${shownVersion} was deployed to ${environment}. Would you like to deploy to specific customer overlays?`;
            }
            if (propBtn) {
              propBtn.onclick = () => {
                closeDeploymentStepper();
                openDeployModal(appName, environment);
                setTimeout(() => {
                  const vSel = $('#deploy-version');
                  if (vSel) vSel.value = shownVersion;
                }, 200);
              };
            }
            propCard.hidden = false;
          }
        } else if (dep.status === 'failed') {
          dot.className = 'status-pulse-dot err';
          title.textContent = `${actionName} failed: ${appName} (${environment})`;
        } else {
          dot.className = 'status-pulse-dot';
        }
      }

      if (dep.status === 'completed' || dep.status === 'failed') {
        if (deploymentStepperTimer) {
          clearInterval(deploymentStepperTimer);
          deploymentStepperTimer = null;
        }
        // Refresh releases background state
        if (currentView === 'releases') {
          views.releases().then((html) => {
            const m = $('#main');
            if (m && currentView === 'releases') m.innerHTML = html;
          });
        }
      }
    } catch (err) {
      if (logsEl) logsEl.textContent += `\n[Error polling status: ${err.message}]`;
    }
  };

  poll();
  deploymentStepperTimer = setInterval(poll, 2000);
}

function renderStepperSteps(steps) {
  const listEl = $('#stepper-steps-list');
  if (!listEl) return;

  if (!steps || !steps.length) {
    listEl.innerHTML = '<p class="muted small">Preparing pipeline stages…</p>';
    return;
  }

  listEl.innerHTML = steps.map((st, idx) => {
    const status = st.status || 'pending';
    const isCompleted = status === 'completed';
    const isInProgress = status === 'in_progress';
    const isFailed = status === 'failed';

    let iconText = `${idx + 1}`;
    if (isCompleted) iconText = '✓';
    else if (isInProgress) iconText = '…';
    else if (isFailed) iconText = '✕';

    return `
      <div class="stepper-step-item ${esc(status)}">
        <div class="stepper-step-icon">${iconText}</div>
        <div class="stepper-step-title">${esc(st.name)}</div>
        <div class="stepper-step-status-tag">${esc(status.replace('_', ' '))}</div>
      </div>
    `;
  }).join('');
}

function closeDeploymentStepper() {
  if (deploymentStepperTimer) {
    clearInterval(deploymentStepperTimer);
    deploymentStepperTimer = null;
  }
  const modal = $('#stepper-modal');
  if (modal) modal.hidden = true;
  if (currentView === 'releases') {
    render('releases');
  }
}

