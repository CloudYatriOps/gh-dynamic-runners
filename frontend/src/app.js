'use strict';

// Operator Console. Zero external npm dependencies.
// The session lives in an HttpOnly cookie; no token is readable from script.

const $ = (sel) => document.querySelector(sel);
const $$ = (sel) => document.querySelectorAll(sel);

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
let autoRefreshActive = true;
let currentTheme = 'light';

function initTheme() {
  try {
    currentTheme = localStorage.getItem('gh-dynamic-runners.theme') || 'light';
  } catch {
    currentTheme = 'light';
  }
  document.documentElement.setAttribute('data-theme', currentTheme);
  paintThemeButton();
}

function icon(name, cls = '') {
  return `<svg class="icon ${cls}" aria-hidden="true"><use href="#i-${name}"/></svg>`;
}

function paintThemeButton() {
  const btn = $('#theme-toggle-btn');
  if (!btn) return;
  btn.innerHTML = icon(currentTheme === 'light' ? 'moon' : 'sun');
  btn.title = currentTheme === 'light' ? 'Switch to dark theme' : 'Switch to light theme';
}

function toggleTheme() {
  currentTheme = currentTheme === 'light' ? 'dark' : 'light';
  document.documentElement.setAttribute('data-theme', currentTheme);
  try {
    localStorage.setItem('gh-dynamic-runners.theme', currentTheme);
  } catch {}
  paintThemeButton();
}

let signedIn = false;

function getToken() {
  return signedIn ? 'cookie' : '';
}

function setSession(token, username = '', role = 'admin') {
  signedIn = Boolean(token);
  currentUser = signedIn ? (username || 'admin') : '';
  currentUserRole = signedIn ? (role || 'admin') : 'read';
}

function initStoredSession() {
  currentUser = '';
  currentUserRole = 'read';
}

async function api(path, options = {}) {
  const headers = Object.assign({}, options.headers);
  if (options.body && typeof options.body === 'string' && !headers['Content-Type']) {
    headers['Content-Type'] = 'application/json';
  }
  headers['X-Requested-With'] = 'gh-dynamic-runners';

  let response;
  try {
    response = await fetch(path, Object.assign({ credentials: 'same-origin' }, options, { headers }));
  } catch (cause) {
    const err = new Error(navigator.onLine === false
      ? 'Your browser is offline. Check your network connection and try again.'
      : 'The console could not reach the controller. Check your network or VPN connection. If it persists, the service may be restarting or unavailable; try again in a minute.');
    err.status = 0;
    err.network = true;
    err.cause = cause;
    throw err;
  }
  const text = await response.text();
  let body = null;
  try { body = text ? JSON.parse(text) : null; } catch { body = { raw: text }; }

  if (!response.ok) {
    if (response.status === 401 && !path.startsWith('/api/auth/') && getToken()) {
      setSession('');
      showLoginView('Your session has expired. Please sign in again.');
    }
    if (response.status === 403 && body && body.error === 'password_change_required') promptForcedPasswordChange();
    const gateway = [502, 503, 504].includes(response.status);
    const err = new Error((body && !body.raw && (body.detail || body.message || body.error))
      || (gateway ? `The controller is temporarily unavailable (HTTP ${response.status}). It may be restarting; try again in a minute.` : `HTTP ${response.status}`));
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
  paused: 'pill-warn', stored: 'pill-ok', dispatched: 'pill-warn', succeeded: 'pill-ok',
};

const pill = (state) => `<span class="pill ${STATE_PILL[state] || 'pill-unknown'}">${esc(String(state).replace(/_/g, ' '))}</span>`;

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

function table(columns, rows, rowAttrs, rowKey, empty) {
  if (!rows || !rows.length) return empty || emptyState('Nothing to show yet', 'This list fills in as the platform records activity.');
  const head = columns.map((c) => `<th class="${c.cls || ''}">${esc(c.label)}</th>`).join('');
  const body = rows.map((row) => {
    const attrs = rowAttrs ? rowAttrs(row) : '';
    // data-row-key lets the live-poll DOM patcher (morphKeyedList in app.js) tell an
    // existing row from a new/removed one, instead of diffing rows by position —
    // without it, one runner disappearing would misalign every row below it.
    const keyAttr = rowKey ? ` data-row-key="${esc(String(rowKey(row)))}"` : '';
    const cells = columns.map((c) => `<td class="${c.cls || ''}">${c.render ? c.render(row) : esc(row[c.key])}</td>`).join('');
    return `<tr${keyAttr} ${attrs}>${cells}</tr>`;
  }).join('');
  return `<div class="table-wrap table-fluid"><table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table></div>`;
}

// --- Shared presentation helpers -------------------------------------------

const HUMANIZE_ACRONYMS = new Set(['ttl', 'id', 'ip', 'url', 'api', 'sha', 'pr', 'ci', 'jwt', 'smtp', 'tls', 'ui', 'db', 'oci', 'jit']);

function humanize(text) {
  const words = String(text ?? '').replace(/[_\-.]+/g, ' ').trim();
  if (!words) return '';
  const spelled = words.split(' ').map((w) => (HUMANIZE_ACRONYMS.has(w.toLowerCase()) ? w.toUpperCase() : w)).join(' ');
  return spelled.charAt(0).toUpperCase() + spelled.slice(1);
}

function formatValue(value) {
  if (value === null || value === undefined || value === '') return '—';
  if (typeof value === 'boolean') return value ? 'Yes' : 'No';
  if (Array.isArray(value)) return value.length ? value.map(formatValue).join(', ') : '—';
  if (typeof value === 'object') {
    const entries = Object.entries(value);
    return entries.length ? entries.map(([k, v]) => `${humanize(k)}: ${formatValue(v)}`).join('; ') : '—';
  }
  return String(value);
}

function detailRows(detail) {
  if (detail === null || detail === undefined || detail === '') return [];
  if (typeof detail !== 'object') return [['Detail', formatValue(detail)]];
  return Object.entries(detail).map(([k, v]) => [humanize(k), formatValue(v)]);
}

function emptyState(title, why, actionHtml = '') {
  return `<div class="empty-state"><h4>${esc(title)}</h4><p class="muted">${esc(why)}</p>${actionHtml}</div>`;
}

// --- Views ----------------------------------------------------------------

const views = {};

// 1. Dashboard View
views.dashboard = async () => {
  const [data, status, execData, releaseData, deployData, savingsData] = await Promise.all([
    api('/api/dashboard?since_hours=24'),
    api('/api/status'),
    api('/api/executions?limit=5&since_hours=24'),
    api('/api/releases/overview').catch((err) => ({ error: err.message })),
    api('/api/releases/deployments?limit=5').catch((err) => ({ deployments: [], error: err.message })),
    api('/api/analytics/savings?hours=24').catch(() => null),
  ]);

  const runners = data.runners || [];
  const activeCount = runners.filter((r) => r.status === 'running' || r.status === 'provisioning').length;
  const maxTotal = status.config && status.config.max_runners_total;
  const availableCap = maxTotal != null ? Math.max(0, maxTotal - activeCount) : null;
  const isPaused = Boolean(data.provisioning_paused || status.provisioning_paused);
  const storage = data.storage || status.storage || {};
  const storagePercent = storage.percent_used != null ? storage.percent_used : null;
  const isAdmin = currentUserRole === 'admin';
  const failed = data.failed || 0;
  const completed = data.completed || 0;
  const running = data.running || 0;
  const deployments = deployData.deployments || [];
  const failedDeployments = deployments.filter((d) => d.status === 'failed');
  const releaseAttention = releaseData ? (releaseData.needs_attention || []) : [];

  const { services } = summarizeHealth(status);

  const issues = [];
  services.filter(([, ok]) => !ok).forEach(([name, , detail]) => issues.push({
    tone: 'err', title: `${name} is unavailable`, body: detail || 'The controller cannot reach it, so runners may not start.', action: '',
  }));
  [['Release state', releaseData], ['Recent deployments', deployData]].filter(([, loaded]) => loaded && loaded.error)
    .forEach(([name, loaded]) => issues.push({ tone: 'warn', title: `${name} could not be loaded`, body: loaded.error, action: '' }));
  if (isPaused) {
    issues.push({
      tone: 'warn', title: 'Provisioning is paused', body: 'Queued jobs are held and no new runners start until provisioning is resumed.',
      action: isAdmin ? `<button type="button" class="primary btn-sm" id="btn-toggle-provisioning" data-paused="true">${icon('play')}<span>Resume provisioning</span></button>` : '',
    });
  }
  if (storage.status === 'critical' || storage.status === 'warning') {
    issues.push({
      tone: storage.status === 'critical' ? 'err' : 'warn', title: `Host storage is ${storage.status}`,
      body: storagePercent != null ? `${storagePercent}% of ${storage.total_gb} GB is used. Stopped runner containers and dangling images can be removed safely.` : 'Free space is low.',
      action: '<button type="button" class="ghost btn-sm" data-jump="cleanup">Open cleanup</button>',
    });
  }
  if (failed > 0) {
    issues.push({ tone: 'warn', title: `${failed} job${failed === 1 ? '' : 's'} failed in the last 24 hours`, body: 'Open executions to see which repositories and workflows are affected.', action: '<button type="button" class="ghost btn-sm" data-jump="executions">Open executions</button>' });
  }
  if (releaseAttention.length) {
    issues.push({ tone: 'warn', title: `${releaseAttention.length} application${releaseAttention.length === 1 ? '' : 's'} need release attention`, body: releaseAttention.slice(0, 3).map((x) => x.application).join(', '), action: '<button type="button" class="ghost btn-sm" data-jump="releases">Open releases</button>' });
  }
  if (failedDeployments.length) {
    issues.push({ tone: 'err', title: `${failedDeployments.length} recent deployment${failedDeployments.length === 1 ? '' : 's'} failed`, body: failedDeployments.slice(0, 3).map((d) => `${d.app_name} to ${d.environment}`).join(', '), action: '<button type="button" class="ghost btn-sm" data-jump="releases">Open releases</button>' });
  }

  const hasErr = issues.some((x) => x.tone === 'err');
  const verdict = issues.length === 0 ? 'ok' : (hasErr ? 'err' : 'warn');
  const verdictText = { ok: 'The platform is healthy', warn: `${issues.length} item${issues.length === 1 ? ' needs' : 's need'} attention`, err: `${issues.length} item${issues.length === 1 ? ' needs' : 's need'} attention, including a service outage` }[verdict];

  const stat = (label, value, hint, tone = '') => `
    <div class="stat ${tone ? `stat-${tone}` : ''}">
      <span class="stat-k">${esc(label)}</span>
      <span class="stat-v">${esc(value)}</span>
      <span class="stat-hint">${esc(hint)}</span>
    </div>`;

  const attentionHtml = issues.length ? `
    <div class="attention-list">${issues.map((x) => `
      <div class="attention-card attention-${x.tone}">
        <div>
          <strong>${esc(x.title)}</strong>
          <div class="muted small">${esc(x.body)}</div>
        </div>
        ${x.action}
      </div>`).join('')}</div>` : emptyState('Nothing needs attention', 'Every service is reachable, provisioning is active, storage is within limits, and no job or deployment failed recently.');

  const noRunnersHelp = isPaused
    ? 'Provisioning is paused, so queued jobs are held. Resume provisioning to start runners.'
    : 'Runners are created when a queued GitHub job asks for a capability tag that matches a profile. If jobs are queued but nothing starts, check that provisioning is active, capacity is available, and the job label matches a profile under Configuration.';

  const provisioningStat = isPaused
    ? stat('Provisioning', 'Paused', 'Queued jobs are held', 'warn')
    : (status.poller && status.poller.enabled === false
      ? stat('Provisioning', 'Not polling', 'Polling is switched off in the controller configuration, so queued jobs are not picked up', 'warn')
      : stat('Provisioning', 'Active', 'Polling GitHub for queued jobs', 'ok'));

  return `
    <section class="verdict verdict-${verdict}" aria-live="polite">
      <div>
        <h2>${esc(verdictText)}</h2>
        <p class="muted small">Checked against live controller status, the last 24 hours of executions, and recent deployments.</p>
      </div>
      ${isAdmin && !isPaused ? '<button type="button" class="ghost btn-sm" id="btn-toggle-provisioning" data-paused="false">' + icon('pause') + '<span>Pause provisioning</span></button>' : ''}
    </section>

    <div class="stat-grid">
      ${stat('Runners available', availableCap != null ? availableCap : 'Unknown', maxTotal != null ? `${activeCount} in use of ${maxTotal} allowed` : 'No maximum is configured', availableCap === 0 ? 'err' : '')}
      ${stat('Jobs running', running, `${activeCount} active runner${activeCount === 1 ? '' : 's'}`)}
      ${stat('Failed jobs, 24h', failed, `${completed} completed`, failed > 0 ? 'warn' : '')}
      ${provisioningStat}
      ${stat('Host storage', storagePercent != null ? `${storagePercent}%` : 'Unknown', storage.total_gb != null ? `${storage.free_gb} GB free of ${storage.total_gb} GB` : 'Storage usage was not reported', storage.status === 'critical' ? 'err' : (storage.status === 'warning' ? 'warn' : ''))}
      ${releaseData ? stat('Releases needing attention', releaseAttention.length, `${(releaseData.applications || []).length} application${(releaseData.applications || []).length === 1 ? '' : 's'} tracked`, releaseAttention.length ? 'warn' : '') : ''}
      ${savingsData ? stat('Runner minutes, 24h', `${savingsData.total_minutes}m`, `~$${Number(savingsData.estimated_hosted_cost_usd || 0).toFixed(2)} hosted equiv. · ${savingsData.success_rate_pct}% pass · ${savingsData.avg_queue_wait_seconds}s avg wait`) : ''}
    </div>

    <section class="dash-section">
      <div class="section-head"><h2>Needs attention</h2></div>
      ${attentionHtml}
    </section>

    <section class="dash-section">
      <div class="section-head">
        <div>
          <h2>Active runners</h2>
          <p class="muted small">Single-use runner containers currently on this host.</p>
        </div>
        <button type="button" class="ghost btn-sm" id="dash-view-runners-btn">Open runners</button>
      </div>
      ${runners.length ? table([
        { label: 'Runner', key: 'name', render: (r) => `<span class="mono"><strong>${esc(r.name)}</strong></span>` },
        { label: 'Requester', key: 'actor', render: (r) => r.actor ? `@${esc(r.actor)}` : '<span class="muted">Unknown</span>' },
        { label: 'Group', key: 'group', render: (r) => `<span class="tag-pill">${esc(r.group || 'default')}</span>` },
        { label: 'Tags', key: 'labels', render: (r) => (r.labels && r.labels.length) ? r.labels.map((l) => `<span class="tag-pill">${esc(l)}</span>`).join(' ') : '<span class="muted">None reported</span>' },
        { label: 'Status', key: 'status', render: (r) => pill(r.status) },
        { label: 'Job', key: 'repository', render: (r) => r.repository ? `${esc(r.repository)}${r.job_name ? ` <span class="muted">(${esc(r.job_name)})</span>` : ''}` : '<span class="muted">Not assigned yet</span>' },
        { label: 'Created', key: 'created_at', render: (r) => r.created_at ? when(Number(r.created_at) * 1000) : '<span class="muted">Unknown</span>' },
      ], runners.slice(0, 5), (r) => r.execution_id ? `class="clickable" tabindex="0" data-execution="${esc(r.execution_id)}"` : '', (r) => r.execution_id || r.name) : emptyState('No runners are running', noRunnersHelp)}
    </section>

    <section class="dash-section">
      <div class="section-head">
        <div>
          <h2>Recent executions</h2>
          <p class="muted small">Workflow jobs from the last 24 hours. Older activity stays in the Audit Trail.</p>
        </div>
        <button type="button" class="ghost btn-sm" id="dash-view-execs-btn">Open executions</button>
      </div>
      ${(execData.executions || []).length ? table([
        { label: 'Execution', key: 'execution_id', render: (r) => `<span class="mono">${esc((r.execution_id || '').slice(0, 12))}</span>` },
        { label: 'State', key: 'state', render: (r) => pill(r.state) },
        { label: 'Requester', key: 'actor', render: (r) => r.actor ? `@${esc(r.actor)}` : '<span class="muted">Unknown</span>' },
        { label: 'Repository', key: 'repository' },
        { label: 'Workflow', key: 'workflow_name', render: (r) => {
          const url = workflowActionUrl(r);
          return `${esc(r.workflow_name || '—')}${url ? ` <a href="${esc(url)}" target="_blank" rel="noopener noreferrer" onclick="event.stopPropagation()" class="small">Action ↗</a>` : ''}`;
        } },
        { label: 'Group', key: 'runner_group' },
        { label: 'Created', key: 'created_at', render: (r) => when(r.created_at) },
        { label: 'Duration', key: 'duration_seconds', render: (r) => duration(r.duration_seconds) },
      ], (execData.executions || []).slice(0, 5), (r) => `class="clickable" tabindex="0" data-execution="${esc(r.execution_id)}"`, (r) => r.execution_id) : emptyState('No executions in the last 24 hours', 'An execution is recorded each time a queued GitHub job is matched to a runner. If you expected jobs, confirm the workflow targets a configured capability tag and that provisioning is active.')}
    </section>

    <section class="dash-section">
      <div class="section-head">
        <div>
          <h2>Releases and deployments</h2>
          <p class="muted small">Deployments requested from this console, with the outcome the workflow reported.</p>
        </div>
        <button type="button" class="ghost btn-sm" data-jump="releases">Open releases</button>
      </div>
      ${deployments.length ? table([
        { label: 'When', key: 'started_at', render: (x) => `<span class="nowrap">${when(x.started_at)}</span>` },
        { label: 'Application', key: 'app_name' },
        { label: 'Action', key: 'action_type', render: (x) => esc(humanize(x.action_type || 'deploy')) },
        { label: 'Target', key: 'environment', render: (x) => `${esc(x.environment)}${x.customer ? ` <span class="muted">/ ${esc(x.customer)}</span>` : ''}` },
        { label: 'Status', key: 'status', render: (x) => pill(x.status) },
      ], deployments, null, (x) => x.deployment_id) : emptyState('No deployments yet', 'Deploy, promote, rollback and release-from-source requests appear here. Start one from an application under Applications.')}
    </section>

    <section class="dash-section">
      <div class="section-head"><h2>System health</h2></div>
      <dl class="kv">
        ${services.map(([name, ok, detail]) => `<dt>${esc(name)}</dt><dd><span class="pill ${ok ? 'pill-ok' : 'pill-err'}">${ok ? 'Operational' : 'Unavailable'}</span> ${esc(detail || '')}</dd>`).join('')}
        <dt>Capability tag</dt><dd>${status.config && status.config.dynamic_label ? `<span class="tag-pill">${esc(status.config.dynamic_label)}</span>` : '<span class="muted">Not configured</span>'}</dd>
        <dt>Default runner group</dt><dd>${status.config && status.config.default_group ? `<strong>${esc(status.config.default_group)}</strong>` : '<span class="muted">Not configured</span>'}</dd>
        <dt>Maximum concurrency</dt><dd>${maxTotal != null ? `<strong>${esc(maxTotal)}</strong> concurrent runners` : '<span class="muted">Not configured</span>'}</dd>
      </dl>
    </section>
  `;
};

// 2. Runners View
views.runners = async () => {
  const data = await api('/api/runners');
  if (!data.available) {
    return emptyState('Live runners cannot be listed', 'The controller cannot reach the Docker socket, so it cannot see or start runner containers. Queued jobs will not get runners until this is fixed. Check that Docker is running on the host and that the controller has access to its socket. System health on the Dashboard shows the current state.', '<button type="button" class="ghost btn-sm" data-jump="dashboard">Open Dashboard</button>');
  }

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
        <span class="search-icon">${icon('search')}</span>
        <input type="search" id="runner-search-filter" class="table-search" placeholder="Search runners by name, user, group, tags…" value="${esc(runnerFilterQuery)}">
      </div>
      <div class="stats-summary muted small">
        Showing <strong>${filtered.length}</strong> of <strong>${allRunners.length}</strong> active runners
      </div>
    </div>

    ${table([
      { label: 'Runner', key: 'name', render: (r) => `<span class="mono"><strong>${esc(r.name)}</strong></span>` },
      { label: 'GitHub User', key: 'actor', render: (r) => r.actor ? `<span class="actor-badge">@${esc(r.actor)}</span>` : '<span class="muted">—</span>' },
      { label: 'Runner Group', key: 'group', render: (r) => `<span class="tag-pill">${esc(r.group || 'Default')}</span>` },
      { label: 'Requested Tags', key: 'labels', render: (r) => (r.labels && r.labels.length) ? r.labels.map((l) => `<span class="tag-pill">${esc(l)}</span>`).join(' ') : '<span class="muted">None reported</span>' },
      { label: 'Status', key: 'status', render: (r) => pill(r.status) },
      { label: 'Repository / Job', key: 'repository', render: (r) => r.repository ? `${esc(r.repository)} ${r.job_name ? `<span class="muted">(${esc(r.job_name)})</span>` : ''}` : '<span class="muted">—</span>' },
      { label: 'Created', key: 'created_at', render: (r) => r.created_at ? when(Number(r.created_at) * 1000) : '—' },
      { label: 'Duration', key: 'created_at', render: (r) => r.created_at ? duration(Math.max(0, Math.floor((Date.now() / 1000) - Number(r.created_at)))) : '—' },
    ], filtered, (r) => r.execution_id ? `class="clickable" tabindex="0" data-execution="${esc(r.execution_id)}"` : '', (r) => r.execution_id || r.name, allRunners.length
      ? emptyState('No runners match', 'The search excludes every active runner. Clear it to see all of them.')
      : emptyState('No runners are running', 'Runners exist only while a job uses them. One appears when a queued GitHub job asks for a capability tag that matches an active profile, and is removed when the job ends. If jobs are queued but nothing starts, check provisioning and capacity on the Dashboard.', '<button type="button" class="ghost btn-sm" data-jump="dashboard">Open Dashboard</button>'))}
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
            ${st ? st.charAt(0).toUpperCase() + st.slice(1) : 'All'}
          </button>
        `).join('')}
      </div>
      <div class="search-box">
        <span class="search-icon">${icon('search')}</span>
        <input type="search" id="exec-search-filter" class="table-search" placeholder="Search by repository, workflow, execution ID, actor…" value="${esc(execFilterQuery)}">
      </div>
    </div>

    ${table([
      { label: 'Execution', key: 'execution_id', render: (r) => {
        const url = workflowActionUrl(r);
        const label = r.workflow_name || r.job_name ? esc([r.workflow_name, r.job_name].filter(Boolean).join(' / ')) : 'No workflow recorded';
        const link = url ? ` · <a href="${esc(url)}" target="_blank" rel="noopener noreferrer" onclick="event.stopPropagation()">Open Action ↗</a>` : '';
        return `<span class="mono"><strong>${esc((r.execution_id || '').slice(0, 12))}</strong></span><div class="config-sub">${label}${link}</div>`;
      } },
      { label: 'State', key: 'state', render: (r) => pill(r.state) },
      { label: 'Requester', key: 'actor', render: (r) => r.actor ? `<span class="actor-badge">@${esc(r.actor)}</span>` : '<span class="muted">Unknown</span>' },
      { label: 'Repository', key: 'repository', render: (r) => r.repository ? esc(r.repository) : '<span class="muted">Unknown</span>' },
      { label: 'Runner', key: 'runner_name', render: (r) => r.runner_name ? `<span class="mono small">${esc(r.runner_name)}</span><div class="config-sub">${r.runner_group ? esc(r.runner_group) : 'Default group'}</div>` : '<span class="muted">Not provisioned</span>' },
      { label: 'Started', key: 'created_at', render: (r) => `<span class="nowrap">${when(r.created_at)}</span>` },
      { label: 'Duration', key: 'duration_seconds', render: (r) => duration(r.duration_seconds) },
    ], executions, (r) => `class="clickable" tabindex="0" data-execution="${esc(r.execution_id)}"`, (r) => r.execution_id, (execFilterState || execFilterQuery)
      ? emptyState('No executions match', `${execFilterState ? `No execution is ${execFilterState}` : 'No execution matches the search'}${execFilterState && execFilterQuery ? ' and matches the search' : ''}. Change or clear the filter to see others.`)
      : emptyState('No executions recorded', 'An execution is recorded each time a queued GitHub job is matched to a runner. None has been yet. If you expected some, check that workflows target a capability tag from a profile and that provisioning is active.'))}
  `;
};

// --- Release vocabulary shared by Applications and Releases ---------------

const STAGE_TONE = {
  healthy: 'ok', deployed: 'ok', synced: 'ok',
  failed: 'err', unhealthy: 'err', blocked: 'err',
  deploying: 'warn', verifying: 'warn', promoting: 'warn', promotion_pending: 'warn', pending: 'warn',
};

function stageTone(st) {
  return (st && STAGE_TONE[st.state]) || 'unknown';
}

function stageVersionText(st) {
  if (!st) return '—';
  if (st.semver) return `v${st.semver}`;
  if (st.git_sha) return `rev ${st.git_sha}`;
  return st.version ? String(st.version) : '—';
}

function stageMapOf(app) {
  const map = new Map();
  ((app && app.stages) || []).forEach((s) => map.set(String(s.stage).toUpperCase(), s));
  return map;
}

function envPipeline(envs, stages) {
  if (!envs.length) return '<span class="muted small">No environments configured</span>';
  return `<ol class="env-pipeline">${envs.map((env) => {
    const st = stages.get(env);
    return `<li class="env-node env-${stageTone(st)}" title="${esc(env)}: ${esc(st ? humanize(st.state || 'unknown') : 'no data reported')}"><span class="env-name">${esc(env)}</span><span class="env-ver mono">${esc(stageVersionText(st))}</span><span class="env-state">${esc(st ? humanize(st.state || 'unknown') : 'No data')}</span></li>`;
  }).join('')}</ol>`;
}

function registeredVersionText(version) {
  return version ? `v${version}` : 'None registered';
}

function actionAvailability({ isAdmin, mode, versionCount }) {
  const no = (reason) => ({ ok: false, reason });
  const yes = (reason) => ({ ok: true, reason });
  if (!isAdmin) {
    const reason = 'Only administrators can change releases.';
    return { deploy: no(reason), rollback: no(reason), release: no(reason) };
  }
  const deployReason = mode === 'unconfigured'
    ? 'No deploy workflow is configured. Set one under Configuration.'
    : (!canDeployVersion(mode) ? 'The deploy workflow builds from source and cannot deploy a registered version.' : (versionCount === 0 ? 'No versions have been registered yet.' : ''));
  return {
    deploy: deployReason ? no(deployReason) : yes('Sends the chosen registered version to the workflow. No new version is created.'),
    rollback: deployReason ? no(deployReason) : (versionCount < 2 ? no('A rollback needs at least two registered versions.') : yes('Sends an earlier registered version to the workflow. No new version is created.')),
    release: canReleaseFromSource(mode) ? yes('Builds from source. The workflow registers the new version.') : no(mode === 'unconfigured' ? 'No deploy workflow is configured. Set one under Configuration.' : 'The deploy workflow only deploys registered versions.'),
  };
}

// 3b. Release Management View
const releasesView = { query: '', status: 'all', overview: null, deployments: [] };

function releaseAppRows(overview) {
  return (overview.applications || []).map((app) => {
    const stages = stageMapOf(app);
    const envs = (overview.stages || []).filter((s) => stages.has(String(s).toUpperCase())).map((s) => String(s).toUpperCase());
    const ordered = (app.stages || []).map((s) => String(s.stage).toUpperCase());
    const known = ordered.length ? ordered : envs;
    const behind = Math.max(0, ...(app.stages || []).map((s) => s.behind_count || 0));
    const failed = (app.stages || []).some((s) => s.state === 'failed');
    const stateKnown = (app.stages || []).some((s) => s.state && s.state !== 'unknown');
    const registered = app.current_semver || app.latest_version || '';
    const differences = (app.stages || []).filter((s) => s.semver && registered && s.semver !== registered).map((s) => ({ env: String(s.stage).toUpperCase(), have: s.semver, behind: s.behind_count }));
    return { app, name: app.application, stages, envs: known, behind, failed, stateKnown, registered, differences };
  });
}

function renderReleaseRows() {
  const overview = releasesView.overview;
  const q = releasesView.query.trim().toLowerCase();
  let rows = releaseAppRows(overview).filter((r) => !q || r.name.toLowerCase().includes(q) || r.registered.toLowerCase().includes(q));
  if (releasesView.status === 'attention') rows = rows.filter((r) => r.app.needs_attention);
  if (releasesView.status === 'behind') rows = rows.filter((r) => r.behind > 0 || r.differences.length);
  if (releasesView.status === 'failed') rows = rows.filter((r) => r.failed);
  rows.sort((x, y) => (Number(y.app.needs_attention) - Number(x.app.needs_attention)) || x.name.localeCompare(y.name));
  if (!rows.length) {
    return (overview.applications || []).length
      ? emptyState('No applications match', 'The search or filter excludes every application.', '<button type="button" class="ghost btn-sm" data-releases-clear>Clear filters</button>')
      : emptyState('No applications registered', 'Releases appear here once an application is registered and a version has been registered for it.', currentUserRole === 'admin' ? '<button type="button" class="primary btn-sm" id="btn-open-app-wizard">Onboard an application</button>' : '');
  }
  return `<div class="release-list">${rows.map((r) => `
    <article class="release-item ${r.app.needs_attention ? 'needs-attention' : ''}" data-row-key="${esc(r.name)}">
      <header>
        <div>
          <h3>${esc(r.name)}</h3>
          <div class="muted small">Registered <strong class="mono">${esc(registeredVersionText(r.registered))}</strong>${r.app.latest_revision && r.app.latest_revision !== 'configured' ? ` at <span class="mono">${esc(String(r.app.latest_revision).slice(0, 7))}</span>` : ''}</div>
        </div>
        <div class="btn-group">
          <button type="button" class="ghost btn-xs" data-release-app="${esc(r.name)}">${icon('details')}<span>Details</span></button>
          <button type="button" class="primary btn-xs" data-open-app="${esc(r.name)}" data-open-tab="overview">Open</button>
        </div>
      </header>
      ${envPipeline(r.envs, r.stages)}
      ${r.differences.length ? `<p class="release-diff">${r.differences.map((d) => `${esc(d.env)} runs v${esc(d.have)}, registered is ${esc(registeredVersionText(r.registered))}${d.behind ? ` (${esc(d.behind)} behind)` : ''}`).join('; ')}.</p>` : ''}
      ${r.app.needs_attention && (r.app.attention_reasons || []).length ? `<p class="release-attention">${r.app.attention_reasons.map(esc).join('; ')}</p>` : ''}
    </article>`).join('')}</div>`;
}

function refreshReleaseRows() {
  const el = $('#release-rows');
  if (el) el.innerHTML = renderReleaseRows();
}

views.releases = async () => {
  const [data, recent] = await Promise.all([
    api('/api/releases/overview'),
    api('/api/releases/deployments?limit=12').catch(() => ({ deployments: [] })),
  ]);
  releasesView.overview = data;
  releasesView.deployments = recent.deployments || [];
  const summary = data.summary || {};
  const applications = data.applications || [];
  const configured = Boolean(data.configured);
  const rows = releaseAppRows(data);
  const attention = data.needs_attention || [];
  const failedDeployments = releasesView.deployments.filter((d) => d.status === 'failed').length;
  const inFlight = releasesView.deployments.filter((d) => d.status === 'dispatched' || d.status === 'running').length;
  const anyDifferences = rows.some((r) => r.differences.length);
  const integrations = data.integrations || {};
  const chips = Object.entries(integrations).filter(([name]) => name !== 'kargo').map(([name, st]) => `<span class="integration-chip" title="${esc(st.message || '')}"><strong>${esc(humanize(name))}</strong> ${pill(st.state || 'unknown')}</span>`).join(' ');
  const isAdmin = currentUserRole === 'admin';

  const summaryStrip = `
    <div class="release-summary">
      <div><span class="k">Applications</span><span class="v">${applications.length}</span></div>
      <div class="${attention.length ? 'is-warn' : ''}"><span class="k">Need attention</span><span class="v">${attention.length}</span></div>
      <div class="${summary.behind ? 'is-warn' : ''}"><span class="k">Environments behind</span><span class="v">${configured || applications.length ? esc(summary.behind || 0) : '—'}</span></div>
      <div class="${inFlight ? 'is-warn' : ''}"><span class="k">Deployments in flight</span><span class="v">${inFlight}</span></div>
      <div class="${failedDeployments ? 'is-err' : ''}"><span class="k">Recent failures</span><span class="v">${failedDeployments}</span></div>
    </div>`;

  const banner = data.message
    ? `<div class="release-note">${icon('info')}<div><strong>${configured ? 'Live environment state is not available' : 'No release providers are configured'}</strong><p class="muted small">${esc(data.message)}</p></div></div>`
    : '';

  const attentionHtml = attention.length ? `
    <section class="release-section">
      <h3>Needs attention</h3>
      <div class="attention-list">${attention.map((item) => `
        <div class="attention-card clickable" role="button" tabindex="0" data-open-app="${esc(item.application)}" data-open-tab="overview">
          <div><strong>${esc(item.application)}</strong><div class="muted small">${(item.reasons || []).map(esc).join('; ')}</div></div>
          <button type="button" class="ghost btn-sm" data-open-app="${esc(item.application)}" data-open-tab="overview">Review</button>
        </div>`).join('')}</div>
    </section>` : '';

  const differencesHtml = `
    <section class="release-section">
      <h3>Release differences</h3>
      ${anyDifferences
        ? `<ul class="release-diff-list">${rows.filter((r) => r.differences.length).map((r) => `<li><strong>${esc(r.name)}</strong>: ${r.differences.map((d) => `${esc(d.env)} runs v${esc(d.have)}`).join(', ')}; registered is ${esc(registeredVersionText(r.registered))}.</li>`).join('')}</ul>`
        : emptyState('No differences to report', rows.some((r) => r.stateKnown)
          ? 'Every environment that reports a version matches its registered release.'
          : 'No environment reports which version it runs, so differences cannot be computed. Connect Kubernetes or Argo CD to compare environments with the registered release.')}
    </section>`;

  const activity = releasesView.deployments;
  const activityHtml = `
    <section class="release-section">
      <h3>Deployment activity</h3>
      ${activity.length ? table([
        { label: 'When', key: 'started_at', render: (d) => `<span class="nowrap">${when(d.started_at)}</span>` },
        { label: 'Application', key: 'app_name', render: (d) => `<strong>${esc(d.app_name)}</strong>` },
        { label: 'Action', key: 'action_type', render: (d) => esc(humanize(d.action_type || 'deploy')) },
        { label: 'Version', key: 'version', render: (d) => d.version ? `<span class="mono">v${esc(d.version)}</span>` : '<span class="muted">Assigned by the workflow</span>' },
        { label: 'Target', key: 'environment', render: (d) => `${esc(d.environment)}${d.customer ? ` <span class="muted">/ ${esc(d.customer)}</span>` : ''}` },
        { label: 'Status', key: 'status', render: (d) => `${pill(d.status)}${d.error_message ? `<div class="config-sub">${esc(d.error_message)}</div>` : ''}` },
        { label: '', key: 'deployment_id', render: (d) => `<button type="button" class="ghost btn-xs" data-deployment-id="${esc(d.deployment_id)}">${icon('details')}<span>Details</span></button>` },
      ], activity, null, (d) => d.deployment_id) : emptyState('No deployments yet', 'Deployments requested from this console are listed here with the exact outcome reported by the workflow. Nothing has been requested since the database was created.')}
    </section>`;

  return `
    <div class="release-head">
      <div class="release-chips">${chips}</div>
      <div class="muted small"><span class="status-pulse-dot ${configured ? '' : 'warn'}"></span> ${data.last_updated ? `Updated ${when(data.last_updated)}` : ''}</div>
    </div>
    ${summaryStrip}
    ${banner}
    ${attentionHtml}
    <section class="release-section">
      <div class="release-section-head">
        <h3>Environment state</h3>
        <div class="release-controls">
          <input type="search" id="release-search-input" placeholder="Search application or version" aria-label="Search releases" value="${esc(releasesView.query)}" autocomplete="off">
          <div class="apps-filter" role="group" aria-label="Filter releases">
            ${[['all', 'All'], ['attention', 'Needs attention'], ['behind', 'Behind'], ['failed', 'Failed']].map(([id, label]) => `<button type="button" class="apps-filter-btn ${releasesView.status === id ? 'active' : ''}" data-releases-status="${id}" aria-pressed="${releasesView.status === id}">${label}</button>`).join('')}
          </div>
        </div>
      </div>
      <div id="release-rows">${renderReleaseRows()}</div>
    </section>
    ${differencesHtml}
    ${activityHtml}
    ${isAdmin ? '' : '<p class="muted small">Release changes are limited to administrators.</p>'}
  `;
};

// 4. Configuration View
const CONFIG_TABS = [
  { id: 'platform', label: 'Platform' },
  { id: 'profiles', label: 'Profiles and tags' },
  { id: 'groups', label: 'Groups and capacity' },
  { id: 'credentials', label: 'Credentials' },
  { id: 'users', label: 'Users', adminOnly: true },
];
let configDefaultGroup = '';
let configDefaultImage = '';
const configData = { cfg: {}, profiles: [], credentials: [], overrides: {}, groups: [], defaults: {} };

function credentialNeedsAction(c) {
  return !c.available || c.availability_status === 'inaccessible';
}

function credentialKind(c) {
  if (c.source_type === 'uploaded') return 'Uploaded file';
  if (c.source_type === 'pasted') return 'Pasted secret';
  return 'Host path';
}

function configFilterInput(scope, placeholder) {
  return `<input type="search" class="config-filter" data-config-filter="${scope}" placeholder="${esc(placeholder)}" aria-label="${esc(placeholder)}" autocomplete="off">`;
}

function tagChips(tags, limit = 4) {
  const list = tags || [];
  if (!list.length) return '<span class="muted">None</span>';
  const shown = list.slice(0, limit).map((t) => `<span class="tag-pill">${esc(t)}</span>`).join(' ');
  return list.length > limit ? `${shown} <span class="muted small">+${list.length - limit}</span>` : shown;
}

function profileMissingCredentials(p) {
  const byName = new Map(configData.credentials.map((c) => [c.name, c]));
  return (p.required_credentials || []).filter((n) => !byName.has(n) || !byName.get(n).available);
}

views.config = async () => {
  const isAdmin = currentUserRole === 'admin';
  if (!isAdmin && configActiveTab === 'users') configActiveTab = 'platform';
  const [cfg, credsData, profilesData, capacityData, provisioning, emailData, ssoData, retentionData, usersData] = await Promise.all([
    api('/api/config'),
    api('/api/credentials'),
    api('/api/profiles'),
    api('/api/config/capacity'),
    api('/api/platform/provisioning').catch(() => null),
    isAdmin ? api('/api/platform/email').catch(() => null) : Promise.resolve(null),
    isAdmin ? api('/api/platform/sso').catch(() => null) : Promise.resolve(null),
    isAdmin ? api('/api/platform/retention').catch(() => null) : Promise.resolve(null),
    isAdmin ? api('/api/users').catch(() => null) : Promise.resolve(null),
  ]);
  const profiles = (profilesData && profilesData.profiles) || cfg.profiles || [];
  const credentials = (credsData && credsData.credentials) || [];
  const overrides = (capacityData && capacityData.overrides) || {};
  const groups = cfg.groups || [];
  const defaults = cfg.defaults || {};
  const effectiveTotal = cfg.effective_max_runners_total != null ? cfg.effective_max_runners_total : cfg.max_runners_total;
  configDefaultGroup = cfg.default_group || '';
  configDefaultImage = (profiles.find((p) => p.name === defaults.profile) || {}).image || '';
  Object.assign(configData, { cfg, profiles, credentials, overrides, groups, defaults });

  const credIssues = credentials.filter(credentialNeedsAction);
  const profileIssues = profiles.filter((p) => p.is_active !== false && profileMissingCredentials(p).length);
  const monoList = (names) => names.map((n) => `<span class="mono">${esc(n)}</span>`).join(', ');

  const visibleTabs = CONFIG_TABS.filter((t) => !t.adminOnly || isAdmin);
  const counts = {
    profiles: profiles.length,
    groups: groups.length,
    credentials: credentials.length,
    users: (usersData && usersData.users) ? usersData.users.length : null,
  };
  const flags = { profiles: profileIssues.length, credentials: credIssues.length };
  const tabs = `
    <div class="subnav-tabs config-tabs" role="group" aria-label="Configuration sections">
      ${visibleTabs.map((t) => {
        const on = configActiveTab === t.id;
        const flag = flags[t.id] ? `<span class="tab-flag">${flags[t.id]} need${flags[t.id] === 1 ? 's' : ''} action</span>` : '';
        return `<button type="button" aria-pressed="${on}" class="${on ? 'active' : ''}" data-config-tab="${t.id}">${esc(t.label)}${counts[t.id] != null ? `<span class="tab-count"> (${counts[t.id]})</span>` : ''}${flag}</button>`;
      }).join('')}
    </div>
  `;

  let body = '';
  if (configActiveTab === 'platform') {
    const paused = provisioning ? Boolean(provisioning.paused) : null;
    let provisioningCopy = 'The controller did not report its provisioning state, so no control is offered.';
    if (paused === true) provisioningCopy = 'Paused. Queued jobs are held and no new runners start until provisioning is resumed. Running jobs finish normally.';
    if (paused === false) provisioningCopy = 'Active. Each queued job that matches a profile gets a fresh ephemeral runner container.';
    const actions = [
      ...['missing', 'inaccessible'].map((kind) => {
        const group = credIssues.filter((c) => (c.availability_status === 'inaccessible' ? 'inaccessible' : 'missing') === kind);
        if (!group.length) return null;
        const names = group.slice(0, 6).map((c) => c.name);
        return {
          text: `${group.length} credential${group.length === 1 ? ' is' : 's are'} ${kind === 'inaccessible' ? 'not readable by the controller' : 'missing on the host'}: ${monoList(names)}${group.length > 6 ? ` and ${group.length - 6} more` : ''}. Profiles that use ${group.length === 1 ? 'it' : 'them'} cannot mount ${group.length === 1 ? 'it' : 'them'}.`,
          tab: 'credentials',
          label: 'Review credentials',
        };
      }).filter(Boolean),
      ...profileIssues.map((p) => ({
        text: `Profile <strong class="mono">${esc(p.name)}</strong> requires ${monoList(profileMissingCredentials(p))}, which ${profileMissingCredentials(p).length === 1 ? 'is' : 'are'} not available.`,
        tab: 'profiles',
        label: 'Review profiles',
      })),
    ];

    body = `
      <section class="config-section">
        <div class="config-provisioning ${paused ? 'is-paused' : ''}">
          <div>
            <h3>Provisioning</h3>
            <p class="muted">${esc(provisioningCopy)}</p>
          </div>
          <div class="config-provisioning-control">
            ${paused === null ? pill('unknown') : pill(paused ? 'paused' : 'active')}
            ${isAdmin && paused !== null ? `<button type="button" class="${paused ? 'primary' : 'ghost'} btn-sm" id="btn-toggle-provisioning" data-paused="${paused}">${icon(paused ? 'play' : 'pause')}<span>${paused ? 'Resume provisioning' : 'Pause provisioning'}</span></button>` : ''}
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
                <button type="button" class="ghost btn-sm edit-limit-btn" data-scope="global" data-max="${esc(effectiveTotal)}">${icon('edit')}<span>Edit ceiling</span></button>
                ${overrides.global ? `<button type="button" class="ghost btn-sm reset-limit-btn" data-scope="global">${icon('refresh')}<span>Reset to config value</span></button>` : ''}
              </div>
            ` : ''}
          </div>

          <div class="config-block">
            <h3>Routing</h3>
            <dl class="config-facts">
              <div><dt>Dynamic runner label</dt><dd class="mono">${esc(cfg.dynamic_label || '—')}</dd></div>
              <div><dt>Group label prefix</dt><dd class="mono">${esc((cfg.label_prefixes && cfg.label_prefixes.group) || '—')}</dd></div>
              <div><dt>Default runner group</dt><dd class="mono">${esc(cfg.default_group || '—')}</dd></div>
              <div><dt>Default profile</dt><dd class="mono">${esc(defaults.profile || '—')}</dd></div>
            </dl>
            <p class="muted small">These defaults come from the controller's platform config file and change with a redeploy. Capacity limits, profiles and credentials edited here are stored in the controller database and apply immediately.</p>
          </div>
        </div>

        <div class="config-block ${actions.length ? 'config-attention' : ''}">
          <h3>Needs attention</h3>
          ${actions.length ? `
            <ul class="config-action-list">
              ${actions.map((x) => `<li><span>${x.text}</span><button type="button" class="link-btn" data-config-tab="${x.tab}">${x.label}</button></li>`).join('')}
            </ul>
          ` : '<p class="muted">Nothing needs attention. Every active profile has its required credentials available.</p>'}
        </div>

        ${isAdmin ? (() => {
          const em = (emailData && emailData.email) || {};
          const eff = (emailData && emailData.effective_smtp) || {};
          const sso = (ssoData && ssoData.sso) || {};
          const ret = (retentionData && retentionData.retention) || { enabled: true, retention_hours: 24 };
          const emailMode = em.mode || (em.smtp_host ? 'smtp' : 'graph');
          const callbackUrl = `${window.location.origin}/api/auth/sso/callback`;
          return `
            <div class="config-grid" style="margin-top:1.5rem;">
              <div class="config-block">
                <h3>Email &amp; Notifications</h3>
                <p class="muted small">Configure Microsoft Graph (Client ID / Secret) or SMTP for password resets and automated alerts.${eff.configured ? ' Delivery is configured.' : ''}</p>
                <form id="platform-email-form" style="margin-top:0.75rem;display:flex;flex-direction:column;gap:0.65rem;">
                  <label class="checkbox-label"><input type="checkbox" id="email-enabled" ${em.enabled ? 'checked' : ''}> Enable email notifications</label>
                  <div class="field-group">
                    <label for="email-mode">Delivery Provider</label>
                    <select id="email-mode" onchange="const g=this.value==='graph';document.getElementById('email-graph-fields').hidden=!g;document.getElementById('email-smtp-fields').hidden=g;">
                      <option value="graph" ${emailMode === 'graph' ? 'selected' : ''}>Microsoft Graph / Entra ID (Client ID &amp; Secret)</option>
                      <option value="smtp" ${emailMode === 'smtp' ? 'selected' : ''}>SMTP Server</option>
                    </select>
                  </div>
                  <div id="email-graph-fields" ${emailMode === 'graph' ? '' : 'hidden'} style="display:flex;flex-direction:column;gap:0.65rem;">
                    <div class="field-group"><label for="email-tenant-id">Tenant ID</label><input id="email-tenant-id" type="text" value="${esc(em.tenant_id || '')}" placeholder="<tenant-id>"></div>
                    <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.5rem;">
                      <div class="field-group"><label for="email-client-id">Client ID</label><input id="email-client-id" type="text" value="${esc(em.client_id || '')}" placeholder="<client-id>"></div>
                      <div class="field-group"><label for="email-client-secret">Client Secret</label><input id="email-client-secret" type="password" placeholder="${em.has_client_secret ? 'Saved (leave blank to keep)' : 'Enter client secret'}"></div>
                    </div>
                    <div style="display:grid;grid-template-columns:1.5fr 1fr;gap:0.5rem;">
                      <div class="field-group"><label for="email-from-email">From Email</label><input id="email-from-email" type="email" value="${esc(em.from_email || em.smtp_from || '')}" placeholder="alerts@example.com"></div>
                      <div class="field-group"><label for="email-from-name">From Name</label><input id="email-from-name" type="text" value="${esc(em.from_name || '')}" placeholder="GHA Runners"></div>
                    </div>
                  </div>
                  <div id="email-smtp-fields" ${emailMode === 'smtp' ? '' : 'hidden'} style="display:flex;flex-direction:column;gap:0.65rem;">
                    <div style="display:grid;grid-template-columns:2fr 1fr;gap:0.5rem;">
                      <div class="field-group"><label for="email-host">SMTP Host</label><input id="email-host" type="text" value="${esc(em.smtp_host || '')}" placeholder="${esc(eff.host || 'smtp.office365.com')}"></div>
                      <div class="field-group"><label for="email-port">Port</label><input id="email-port" type="number" value="${esc(em.smtp_port || 587)}"></div>
                    </div>
                    <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.5rem;">
                      <div class="field-group"><label for="email-user">SMTP Username</label><input id="email-user" type="text" value="${esc(em.smtp_username || '')}" placeholder="alerts@example.com"></div>
                      <div class="field-group"><label for="email-pass">SMTP Password</label><input id="email-pass" type="password" placeholder="${em.has_smtp_password ? 'Saved (leave blank to keep)' : 'Enter SMTP password'}"></div>
                    </div>
                    <div class="field-group"><label for="email-from">From Address</label><input id="email-from" type="email" value="${esc(em.smtp_from || '')}" placeholder="gha-runners@example.com"></div>
                    <label class="checkbox-label"><input type="checkbox" id="email-tls" ${em.smtp_use_tls !== false ? 'checked' : ''}> Use STARTTLS</label>
                  </div>
                  <div class="field-group"><label for="email-recipients">Alert Recipients (comma-separated)</label><input id="email-recipients" type="text" value="${esc((em.notification_recipients || []).join(', '))}" placeholder="devops@example.com, ops@example.com"></div>
                  <div style="display:flex;gap:1rem;flex-wrap:wrap;">
                    <label class="checkbox-label"><input type="checkbox" id="email-notify-failure" ${em.notify_on_runner_failure !== false ? 'checked' : ''}> Runner failures</label>
                    <label class="checkbox-label"><input type="checkbox" id="email-notify-release" ${em.notify_on_release !== false ? 'checked' : ''}> Releases</label>
                  </div>
                  <div style="display:flex;gap:0.5rem;align-items:center;margin-top:0.25rem;flex-wrap:wrap;">
                    <button type="submit" class="primary btn-sm">Save Email Settings</button>
                    <input id="email-test-to" type="email" placeholder="Test recipient email" style="max-width:210px;">
                    <button type="button" class="ghost btn-sm" id="btn-test-email">Send Test</button>
                  </div>
                </form>
              </div>

              <div class="config-block">
                <h3>Single Sign-On (OIDC / Entra ID)</h3>
                <p class="muted small">Configure OpenID Connect using Tenant ID or Issuer URL, Client ID, and Client Secret. Callback URL: <code class="mono">${esc(callbackUrl)}</code></p>
                <form id="platform-sso-form" style="margin-top:0.75rem;display:flex;flex-direction:column;gap:0.65rem;">
                  <label class="checkbox-label"><input type="checkbox" id="sso-enabled" ${sso.enabled ? 'checked' : ''}> Enable SSO Sign-In</label>
                  <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.5rem;">
                    <div class="field-group"><label for="sso-provider">Provider Name</label><input id="sso-provider" type="text" value="${esc(sso.provider_name || 'Microsoft Entra ID')}" placeholder="Microsoft Entra ID"></div>
                    <div class="field-group"><label for="sso-tenant-id">Tenant ID (Entra ID)</label><input id="sso-tenant-id" type="text" value="${esc(sso.tenant_id || '')}" placeholder="<tenant-id>"></div>
                  </div>
                  <div class="field-group"><label for="sso-issuer">OIDC Issuer URL (auto-filled from Tenant ID if blank)</label><input id="sso-issuer" type="url" value="${esc(sso.issuer_url || '')}" placeholder="https://login.microsoftonline.com/<tenant-id>/v2.0"></div>
                  <div style="display:grid;grid-template-columns:1fr 1fr;gap:0.5rem;">
                    <div class="field-group"><label for="sso-client-id">Client ID</label><input id="sso-client-id" type="text" value="${esc(sso.client_id || '')}" placeholder="Application (client) ID"></div>
                    <div class="field-group"><label for="sso-client-secret">Client Secret</label><input id="sso-client-secret" type="password" placeholder="${sso.has_client_secret ? 'Saved (leave blank to keep)' : 'Enter client secret'}"></div>
                  </div>
                  <div style="display:grid;grid-template-columns:2fr 1fr;gap:0.5rem;">
                    <div class="field-group"><label for="sso-scopes">Scopes</label><input id="sso-scopes" type="text" value="${esc(sso.scopes || 'openid email profile')}"></div>
                    <div class="field-group"><label for="sso-role">Default Role</label>
                      <select id="sso-role">
                        <option value="viewer" ${sso.default_role === 'viewer' ? 'selected' : ''}>Viewer</option>
                        <option value="operator" ${sso.default_role === 'operator' ? 'selected' : ''}>Operator</option>
                        <option value="admin" ${sso.default_role === 'admin' ? 'selected' : ''}>Admin</option>
                      </select>
                    </div>
                  </div>
                  <div class="field-group">
                    <label for="sso-group-map">Group-to-Role Mapping (JSON, optional)</label>
                    <input id="sso-group-map" type="text" value="${esc(Object.keys(sso.group_role_map || {}).length ? JSON.stringify(sso.group_role_map) : '')}" placeholder='{"<entra-group-id>": "admin"}'>
                  </div>
                  <label class="checkbox-label"><input type="checkbox" id="sso-auto-create" ${sso.auto_create_users !== false ? 'checked' : ''}> Auto-create users on first SSO sign-in</label>
                  <div style="margin-top:0.25rem;">
                    <button type="submit" class="primary btn-sm">Save SSO Settings</button>
                  </div>
                </form>
              </div>
            </div>

            <div class="config-block" style="margin-top:1.5rem;">
              <h3>Database Retention (Auto-Sweep)</h3>
              <p class="muted small">Automatically purges operational records (executions, webhook deliveries, audit events, cleanup runs, expired sessions) older than the retention window.${ret.last_sweep_at ? ` Last sweep: ${when(ret.last_sweep_at)}.` : ''}</p>
              <form id="platform-retention-form" style="margin-top:0.75rem;display:flex;gap:1rem;align-items:flex-end;flex-wrap:wrap;">
                <label class="checkbox-label"><input type="checkbox" id="retention-enabled" ${ret.enabled !== false ? 'checked' : ''}> Enable automatic sweep</label>
                <div class="field-group" style="max-width:160px;">
                  <label for="retention-hours">Retention Window (hours)</label>
                  <input id="retention-hours" type="number" min="1" max="8760" value="${esc(ret.retention_hours || 24)}">
                </div>
                <button type="submit" class="primary btn-sm">Save Retention</button>
                <button type="button" class="ghost btn-sm" id="btn-retention-sweep">Sweep Now</button>
              </form>
            </div>
          `;
        })() : ''}
      </section>
    `;
  } else if (configActiveTab === 'profiles') {
    const rows = [...profiles].sort((a2, b2) => a2.name.localeCompare(b2.name));
    const columns = [
      { label: 'Profile', key: 'name', render: (p) => `<strong class="mono">${esc(p.name)}</strong>` },
      { label: 'Routes jobs tagged', key: 'runner_tags', render: (p) => tagChips(p.runner_tags) },
      { label: 'Runner group', key: 'runner_group', render: (p) => `<span class="mono">${esc(p.runner_group || configDefaultGroup || '—')}</span>` },
      {
        label: 'Status', key: 'is_active', render: (p) => {
          if (p.is_active === false) return pill('disabled');
          const missing = profileMissingCredentials(p);
          return missing.length ? `<span class="pill pill-warn" title="Missing ${esc(missing.join(', '))}">missing credential</span>` : pill('active');
        },
      },
      {
        label: 'Actions', key: 'name', render: (p) => `
          <div class="btn-group">
            <button type="button" class="ghost btn-xs" data-profile-details="${esc(p.name)}">${icon('details')}<span>Details</span></button>
            ${isAdmin ? `<button type="button" class="ghost btn-xs" data-profile-edit="${esc(p.name)}">${icon('edit')}<span>Edit</span></button>` : ''}
          </div>
        `,
      },
    ];
    body = `
      <section class="config-section">
        <div class="section-card-head">
          <div>
            <h3>Runner profiles</h3>
            <p class="muted small">A job's <code>runs-on</code> labels select a profile by capability tag. The profile sets the image, resources and mounted credentials for the runner that serves it.</p>
          </div>
          ${isAdmin ? `<button type="button" class="primary btn-sm" id="btn-open-add-profile">${icon('plus')}<span>Add profile</span></button>` : ''}
        </div>
        ${profiles.length ? `
          ${configFilterInput('profiles', 'Filter by name, tag or runner group')}
          ${table(columns, rows, (p) => `data-config-row="profiles" data-search="${esc([p.name, p.runner_group, ...(p.runner_tags || [])].join(' ').toLowerCase())}"`, (p) => p.name)}
        ` : emptyState('No runner profiles', `Without a profile, queued jobs have no image or resource limits to run with and are not served.${isAdmin ? ' Use Add profile above to create the first one.' : ''}`)}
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
            <button type="button" class="ghost btn-xs edit-limit-btn" data-scope="${esc(g.name)}" data-max="${esc(g.effective_max_runners)}">${icon('edit')}<span>Edit</span></button>
            ${overrides[g.name] ? `<button type="button" class="ghost btn-xs reset-limit-btn" data-scope="${esc(g.name)}">${icon('refresh')}<span>Reset</span></button>` : ''}
          </div>
        `,
      });
    }
    body = `
      <section class="config-section">
        <div class="section-card-head">
          <div>
            <h3>Runner groups and capacity</h3>
            <p class="muted small">Each group caps how many runners it may run at once. A limit set here overrides the platform config value and applies immediately. A limit of 0 stops provisioning for that group.</p>
          </div>
        </div>
        <p class="config-inline-note">Global ceiling: <strong>${esc(effectiveTotal)}</strong> runners across all groups. <button type="button" class="link-btn" data-config-tab="platform">Change it on the Platform tab</button></p>
        ${groups.length ? table(columns, groups, null, (g) => g.name) : emptyState('No runner groups defined', 'Groups come from the controller platform config file. Add a group there and redeploy to manage its capacity here.')}
        ${undefinedGroups.length ? `<p class="muted small">Profiles also target ${monoList(undefinedGroups)}, which ${undefinedGroups.length === 1 ? 'is' : 'are'} not defined in the platform config.</p>` : ''}
      </section>
    `;
  } else if (configActiveTab === 'credentials') {
    const rows = [...credentials].sort((x, y) => (Number(credentialNeedsAction(y)) - Number(credentialNeedsAction(x))) || x.name.localeCompare(y.name));
    const columns = [
      { label: 'Credential', key: 'name', render: (c) => `<strong class="mono">${esc(c.name)}</strong><div class="config-sub">${c.origin === 'database' ? 'Managed here' : 'From platform config'}</div>` },
      { label: 'Source and mount', key: 'source_type', render: (c) => `${esc(credentialKind(c))}<div class="config-sub">${c.has_content ? `Stored by the controller${c.file_name ? `, ${esc(c.file_name)}` : ''}` : `<span class="mono">${esc(c.source || '—')}</span>`}</div><div class="config-sub">Mounted at <span class="mono">${esc(c.target)}</span>, ${c.mode === 'rw' ? 'read and write' : 'read-only'}</div>` },
      { label: 'Readiness', key: 'availability_status', cls: 'col-readiness', render: (c) => `<span data-cred-ready="${esc(c.name)}">${pill(c.availability_status || (c.available ? 'available' : 'missing'))}${credentialNeedsAction(c) && c.availability_detail ? `<div class="config-sub">${esc(c.availability_detail)}</div>` : ''}</span>` },
      { label: 'Used by', key: 'used_by', render: (c) => (c.used_by || []).length ? c.used_by.map((p) => `<span class="tag-pill">${esc(p)}</span>`).join(' ') : '<span class="muted">No profile</span>' },
    ];
    if (isAdmin) {
      columns.push({
        label: 'Actions', key: 'name', cls: 'col-actions', render: (c) => `
          <div class="btn-group">
            <button type="button" class="ghost btn-xs" data-cred-action="edit" data-name="${esc(c.name)}">${icon('edit')}<span>Edit</span></button>
            <button type="button" class="ghost btn-xs" data-cred-action="replace" data-name="${esc(c.name)}">${icon('replace')}<span>Replace</span></button>
            <button type="button" class="ghost btn-xs" data-cred-action="validate" data-name="${esc(c.name)}">${icon('validate')}<span>Validate</span></button>
            ${c.origin === 'database' ? `<button type="button" class="danger btn-xs" data-cred-action="delete" data-name="${esc(c.name)}">${icon('trash')}<span>Delete</span></button>` : ''}
          </div>
        `,
      });
    }
    body = `
      <section class="config-section">
        <div class="section-card-head">
          <div>
            <h3>Credentials</h3>
            <p class="muted small">Files mounted into runner containers when they start. Uploaded and pasted secrets are stored in the controller database and are never sent back to the browser. A missing host path can be fixed by replacing it with an upload.</p>
          </div>
          ${isAdmin ? `<button type="button" class="primary btn-sm" id="btn-open-add-cred">${icon('plus')}<span>Add credential</span></button>` : ''}
        </div>
        ${credentials.length ? `
          ${configFilterInput('credentials', 'Filter by name, mount path, source or profile')}
          ${table(columns, rows, (c) => `data-config-row="credentials" data-search="${esc([c.name, c.target, c.source, credentialKind(c), ...(c.used_by || [])].join(' ').toLowerCase())}"`, (c) => c.name)}
        ` : emptyState('No credentials', `Runners start without any mounted secrets.${isAdmin ? ' Use Add credential above to give jobs a kubeconfig, cloud configuration or key.' : ''}`)}
      </section>
    `;
  } else if (configActiveTab === 'users' && isAdmin) {
    body = renderUsersSection(usersData || { users: [] });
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
const appsView = { rows: [], note: '', isAdmin: false, query: '', status: 'all', env: '', groupBy: 'none', sort: 'attention', page: 1, open: null, tab: 'overview', detail: null };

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

function renderAppItem(r, isFav) {
  const a = r.app;
  const tenantEnvs = Object.entries(a.environment_customers || {}).filter(([, list]) => (list || []).length).length;
  return `
    <article class="app-item app-${r.status}" data-row-key="${esc(r.name)}">
      <header class="app-item-head">
        <button type="button" class="apps-star ${isFav ? 'on' : ''}" data-app-star="${esc(r.name)}" aria-pressed="${isFav}" aria-label="${isFav ? 'Unstar' : 'Star'} ${esc(r.display)}">${icon('star')}</button>
        <div class="app-item-title">
          <h3>${esc(r.display)}</h3>
          <div class="muted small">${r.display !== r.name ? `<span class="mono">${esc(r.name)}</span> in ` : ''}${a.source_repo ? `<a class="mono" href="https://github.com/${esc(a.source_repo)}" target="_blank" rel="noopener noreferrer">${esc(a.source_repo)}</a>` : 'No source repository'}</div>
        </div>
        <span class="pill ${{ attention: 'pill-err', behind: 'pill-warn', unknown: 'pill-unknown', current: 'pill-ok', inactive: 'pill-unknown' }[r.status]}">${esc(APP_STATUS[r.status].label)}</span>
        <button type="button" class="primary btn-sm" data-open-app="${esc(r.name)}" data-open-tab="overview">Open</button>
      </header>
      <dl class="app-item-facts">
        <div><dt>Registered release</dt><dd><strong class="mono">${esc(registeredVersionText(r.version))}</strong></dd></div>
        <div class="app-item-envs"><dt>Environments</dt><dd>${envPipeline(r.envs, r.stages)}</dd></div>
        <div><dt>Tenants</dt><dd>${r.tenants ? `${esc(r.tenants)} across ${esc(tenantEnvs)} environment${tenantEnvs === 1 ? '' : 's'}` : '<span class="muted">None</span>'}</dd></div>
      </dl>
      ${r.status === 'attention' && r.reasons.length ? `<p class="release-attention">${r.reasons.map((x) => esc(x)).join('; ')}</p>` : ''}
    </article>`;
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

  const filterHtml = `
    <div class="apps-filter" role="group" aria-label="Filter applications by status">
      ${APP_FILTERS.map(([id, label]) => `<button type="button" class="apps-filter-btn ${appsView.status === id ? 'active' : ''}" data-apps-status="${id}" aria-pressed="${appsView.status === id}">${label}<span class="apps-count">${counts[id]}</span></button>`).join('')}
    </div>
  `;
  const byName = new Map(appsView.rows.map((r) => [r.name, r]));
  const chips = (names) => names.map((n) => byName.get(n)).filter(Boolean)
    .map((r) => `<button type="button" class="apps-chip" data-open-app="${esc(r.name)}" data-open-tab="overview" title="Open ${esc(r.display)}">${esc(r.display)}</button>`).join('');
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
      ${emptyState('No applications match these filters', `${appsView.rows.length} applications are registered; none match the current search, environment or status filter.`, '<button type="button" class="ghost btn-sm" data-apps-clear>Clear filters</button>')}
    `;
  }

  const groupTotals = new Map();
  if (appsView.groupBy !== 'none') rows.forEach((r) => groupTotals.set(appGroupKey(r), (groupTotals.get(appGroupKey(r)) || 0) + 1));
  let lastGroup = null;
  const listHtml = pageRows.map((r) => {
    let html = '';
    if (appsView.groupBy !== 'none' && appGroupKey(r) !== lastGroup) {
      lastGroup = appGroupKey(r);
      html += `<h4 class="apps-group">${esc(lastGroup)}<span class="apps-count">${groupTotals.get(lastGroup)}</span></h4>`;
    }
    return html + renderAppItem(r, favSet.has(r.name));
  }).join('');

  const pagerHtml = `
    <div class="apps-pager">
      <span class="muted small">Showing ${start + 1} to ${start + pageRows.length} of ${rows.length}</span>
      ${pages > 1 ? `
        <div class="btn-group">
          <button type="button" class="ghost btn-xs" data-apps-page="${appsView.page - 1}" ${appsView.page === 1 ? 'disabled' : ''}>Previous</button>
          <span class="muted small">Page ${appsView.page} of ${pages}</span>
          <button type="button" class="ghost btn-xs" data-apps-page="${appsView.page + 1}" ${appsView.page === pages ? 'disabled' : ''}>Next</button>
        </div>
      ` : ''}
    </div>
  `;
  return `${filterHtml}${quickHtml}${noteHtml}<div class="apps-list">${listHtml}</div>${pagerHtml}`;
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

const APP_TABS = [['overview', 'Overview'], ['environments', 'Environments'], ['releases', 'Releases'], ['deployments', 'Deployments'], ['configuration', 'Configuration']];

function openApplication(name, tab = 'overview') {
  appsView.open = name;
  appsView.tab = tab;
  appsView.detail = null;
  rememberRecentApp(name);
  return render('applications');
}

async function loadAppDetail(name, rows) {
  const enc = encodeURIComponent(name);
  const [cfg, hist, deps] = await Promise.all([
    api(`/api/release-applications/${enc}`),
    api(`/api/releases/${enc}/versions`).catch(() => ({ versions: [] })),
    api(`/api/releases/${enc}/deployments`).catch(() => ({ deployments: [] })),
  ]);
  const row = rows.find((r) => r.name === name) || null;
  appsView.detail = { name, cfg, row, versions: hist.versions || [], deployments: deps.deployments || [] };
}

function renderVersionHistory(versions) {
  if (!versions.length) return emptyState('No versions registered', 'A version is registered when the release workflow runs for this application. Until then there is nothing to deploy or roll back.');
  return table([
    { label: 'Version', key: 'version', render: (v) => `<strong class="mono">v${esc(v.version)}</strong>` },
    { label: 'Change', key: 'change_type', render: (v) => `<span class="pill ${v.change_type === 'MAJOR' ? 'pill-err' : v.change_type === 'MINOR' ? 'pill-run' : 'pill-ok'}">${esc(v.change_type || 'PATCH')}</span>` },
    { label: 'Built from', key: 'source_ref', render: (v) => v.source_ref ? `<span class="mono">${esc(v.source_ref)}</span>` : '<span class="muted">Not recorded</span>' },
    { label: 'Commit', key: 'commit_sha', render: (v) => `<span class="mono">${esc((v.commit_sha || '').slice(0, 7)) || '—'}</span>${v.pr_number ? ` <span class="muted">#${esc(v.pr_number)}</span>` : ''}` },
    { label: 'Author', key: 'author', render: (v) => esc(v.author || '—') },
    {
      label: 'Artifacts', key: 'artifacts', render: (v) => {
        const arts = v.artifacts || [];
        if (!arts.length) return v.image ? `<span class="mono small">${esc(v.image.split('/').pop())}</span>` : '<span class="muted">None linked</span>';
        return `<details><summary class="mono small">${arts.length} service${arts.length === 1 ? '' : 's'}</summary><div class="artifact-list">${arts.map((x) => `<div><strong>${esc(x.service)}</strong> <span class="mono small">${esc((x.image || '').split('/').pop())}</span> <span class="mono small muted" title="${esc(x.image_digest || '')}">${esc((x.image_digest || '').slice(0, 19))}</span></div>`).join('')}</div></details>`;
      },
    },
    { label: 'Registered', key: 'created_at', render: (v) => `<span class="nowrap">${when(v.created_at)}</span>` },
  ], versions, null, (v) => v.version);
}

function renderAppOverview(d) {
  const isAdmin = appsView.isAdmin;
  const mode = d.cfg.deploy_mode || 'unconfigured';
  const av = actionAvailability({ isAdmin, mode, versionCount: d.versions.length });
  const latest = d.versions[0];
  const stages = d.row ? d.row.stages : new Map();
  const envs = d.row ? d.row.envs : (d.cfg.environments || []).map((e) => String(e).toUpperCase());
  const card = (title, what, availability, buttonHtml) => `
    <div class="action-card ${availability.ok ? 'is-available' : 'is-unavailable'}">
      <div><h4>${esc(title)}</h4><p class="muted small">${esc(what)}</p></div>
      <div class="action-card-state">
        <p class="small"><strong>${availability.ok ? 'Available' : 'Unavailable'}:</strong> ${esc(availability.reason)}</p>
        ${availability.ok ? buttonHtml : ''}
      </div>
    </div>`;
  return `
    <div class="app-overview-grid">
      <section class="config-block">
        <h3>Registered release</h3>
        ${latest ? renderKeyValueRows([
          ['Version', `<strong class="mono">v${esc(latest.version)}</strong> <span class="pill ${latest.change_type === 'MAJOR' ? 'pill-err' : latest.change_type === 'MINOR' ? 'pill-run' : 'pill-ok'}">${esc(latest.change_type || 'PATCH')}</span>`],
          ['Built from', latest.source_ref ? `<span class="mono">${esc(latest.source_ref)}</span>` : '<span class="muted">Not recorded</span>'],
          ['Commit', `<span class="mono">${esc((latest.commit_sha || '').slice(0, 7)) || '—'}</span>`],
          ['Artifacts', (latest.artifacts || []).length ? `${latest.artifacts.length} service${latest.artifacts.length === 1 ? '' : 's'}: ${latest.artifacts.map((x) => esc(x.service)).join(', ')}` : '<span class="muted">None linked</span>'],
          ['Registered', when(latest.created_at)],
        ]) : emptyState('No version registered', 'The release workflow registers a version when it runs. Nothing has been registered for this application yet.')}
      </section>
      <section class="config-block ${d.row && d.row.status === 'attention' ? 'config-attention' : ''}">
        <h3>Attention</h3>
        ${d.row && d.row.reasons.length ? `<ul class="config-action-list">${d.row.reasons.map((x) => `<li><span>${esc(x)}</span></li>`).join('')}</ul>` : `<p class="muted">${d.row && d.row.stages.size ? 'Nothing needs attention.' : 'No environment reports its state, so attention cannot be evaluated. Connect Kubernetes or Argo CD to see health and drift.'}</p>`}
      </section>
    </div>
    <section class="config-block">
      <h3>Environments</h3>
      ${envPipeline(envs, stages)}
    </section>
    <section class="config-block">
      <h3>What you can do</h3>
      <div class="action-cards">
        ${card('Deploy a registered version', 'Send an existing version to an environment.', av.deploy, `<button type="button" class="primary btn-sm" data-deploy-app="${esc(d.name)}">Deploy a version</button>`)}
        ${card('Roll back', 'Return an environment to an earlier registered version.', av.rollback, `<button type="button" class="ghost btn-sm" data-rollback-app="${esc(d.name)}">Roll back</button>`)}
        ${card('Release from source', 'Build the current source. The workflow registers the new version.', av.release, `<button type="button" class="ghost btn-sm" data-deploy-app="${esc(d.name)}" data-deploy-mode="release">Release from source</button>`)}
      </div>
    </section>`;
}

function renderAppEnvironments(d) {
  const isAdmin = appsView.isAdmin;
  const cfg = d.cfg;
  const envs = (cfg.environments || []).map((e) => String(e).toUpperCase());
  const stages = d.row ? d.row.stages : new Map();
  const mode = cfg.deploy_mode || 'unconfigured';
  const custMap = cfg.environment_customers || {};
  if (!envs.length) return emptyState('No environments', 'Add at least one environment under Configuration so releases have somewhere to go.');
  return `<div class="env-cards">${envs.map((env, idx) => {
    const st = stages.get(env);
    const next = envs[idx + 1];
    const tenants = custMap[env] || [];
    const canPromote = isAdmin && canDeployVersion(mode) && next && st && st.semver;
    const promoteWhy = !isAdmin ? 'Only administrators can promote.' : (!canDeployVersion(mode) ? 'The deploy workflow cannot deploy a registered version.' : (!next ? `${env} is the last environment.` : 'No version is reported in this environment, so there is nothing to promote.'));
    return `
      <section class="env-card env-${stageTone(st)}">
        <header>
          <h3>${esc(env)}</h3>
          <span class="pill ${{ ok: 'pill-ok', warn: 'pill-warn', err: 'pill-err', unknown: 'pill-unknown' }[stageTone(st)]}">${esc(st ? humanize(st.state || 'unknown') : 'No data reported')}</span>
        </header>
        ${renderKeyValueRows([
          ['Running', `<strong class="mono">${esc(stageVersionText(st))}</strong>`],
          ['Sync', esc(st && st.sync_state ? st.sync_state : '—')],
          ['Hosts', st && (st.ingress_hosts || []).length ? st.ingress_hosts.map((h) => `<a class="mono" href="https://${esc(h)}" target="_blank" rel="noopener noreferrer">${esc(h)}</a>`).join('<br>') : '<span class="muted">None reported</span>'],
        ])}
        <div class="env-tenants">
          <div class="env-tenants-head"><strong class="small">Tenants</strong>${isAdmin ? `<button type="button" class="ghost btn-xs btn-add-customer-for-app" data-app="${esc(d.name)}">${icon('plus')}<span>Add tenant</span></button>` : ''}</div>
          ${tenants.length ? `<div class="apps-overlay-list">${tenants.map((c) => `<span class="apps-tenant">${esc(c)}${canDeployVersion(mode) && isAdmin ? `<button type="button" class="tenant-deploy" data-deploy-app="${esc(d.name)}" data-deploy-env="${esc(env)}" data-deploy-cust="${esc(c)}" title="Deploy to ${esc(c)}">Deploy</button>` : ''}${isAdmin ? `<button type="button" class="btn-remove-customer-inline" data-app="${esc(d.name)}" data-env="${esc(env)}" data-customer="${esc(c)}" aria-label="Remove ${esc(c)} from ${esc(env)}">${icon('x')}</button>` : ''}</span>`).join('')}</div>` : '<p class="muted small">No tenants in this environment. Deployments here go to the environment itself.</p>'}
        </div>
        ${isAdmin ? `<div class="env-actions">
          ${canDeployVersion(mode) ? `<button type="button" class="primary btn-xs" data-deploy-app="${esc(d.name)}" data-deploy-env="${esc(env)}">Deploy to ${esc(env)}</button>` : ''}
          ${canPromote ? `<button type="button" class="ghost btn-xs" data-promote-app="${esc(d.name)}" data-promote-to="${esc(next)}" data-promote-version="${esc(st.semver)}">Promote to ${esc(next)}</button>` : `<span class="muted small">Promote: ${esc(promoteWhy)}</span>`}
        </div>` : ''}
      </section>`;
  }).join('')}</div>`;
}

function renderAppDeployments(d) {
  if (!d.deployments.length) return emptyState('No deployments yet', 'Deployments, promotions and rollbacks requested from this console for this application appear here with the exact outcome the workflow reported.');
  return table([
    { label: 'When', key: 'started_at', render: (x) => `<span class="nowrap">${when(x.started_at)}</span>` },
    { label: 'Action', key: 'action_type', render: (x) => esc(humanize(x.action_type || 'deploy')) },
    { label: 'Version', key: 'version', render: (x) => x.version ? `<span class="mono">v${esc(x.version)}</span>` : '<span class="muted">Assigned by the workflow</span>' },
    { label: 'Target', key: 'environment', render: (x) => `${esc(x.environment)}${x.customer ? ` <span class="muted">/ ${esc(x.customer)}</span>` : ''}` },
    { label: 'Status', key: 'status', render: (x) => `${pill(x.status)}${x.error_message ? `<div class="config-sub">${esc(x.error_message)}</div>` : ''}` },
    { label: 'Requested by', key: 'initiated_by', render: (x) => esc(x.initiated_by || '—') },
    { label: '', key: 'deployment_id', render: (x) => `<button type="button" class="ghost btn-xs" data-deployment-id="${esc(x.deployment_id)}">${icon('details')}<span>Details</span></button>` },
  ], d.deployments, null, (x) => x.deployment_id);
}

function renderAppConfiguration(d) {
  const cfg = d.cfg;
  const isAdmin = appsView.isAdmin;
  const repo = (r) => r ? `<a class="mono" href="https://github.com/${esc(r)}" target="_blank" rel="noopener noreferrer">${esc(r)}</a>` : '<span class="muted">—</span>';
  return `
    <div class="app-overview-grid">
      <section class="config-block">
        <h3>Source and cluster</h3>
        ${renderKeyValueRows([
          ['Source repository', repo(cfg.source_repo)],
          ['GitOps repository', repo(cfg.deploy_repo)],
          ['Manifest pattern', `<span class="mono">${esc(cfg.gitops_file_pattern || '—')}</span>`],
          ['Kubernetes namespace', cfg.k8s_namespace ? `<span class="mono">${esc(cfg.k8s_namespace)}</span>` : '<span class="muted">Not set</span>'],
          ['Cluster credential', `<span class="mono">${esc(cfg.credential_name || '—')}</span>`],
          ['Environments, in order', (cfg.environments || []).map((e) => `<span class="tag-pill">${esc(e)}</span>`).join(' ') || '<span class="muted">None</span>'],
        ])}
      </section>
      <section class="config-block">
        <h3>Deployment</h3>
        ${renderKeyValueRows([
          ['Deploy workflow', cfg.deploy_workflow ? `<span class="mono">${esc(cfg.deploy_workflow)}</span> on <span class="mono">${esc(cfg.deploy_ref)}</span>` : '<span class="muted">Not configured</span>'],
          ['What it deploys', esc(DEPLOY_MODE_LABEL[cfg.deploy_mode] || '—')],
          ['Inputs', Object.keys(cfg.deploy_inputs || {}).length ? Object.entries(cfg.deploy_inputs).map(([k, v]) => `<span class="mono">${esc(k)} = ${esc(v)}</span>`).join('<br>') : '<span class="muted">None</span>'],
        ])}
        ${DEPLOY_MODE_NOTE[cfg.deploy_mode] ? `<p class="muted small">${esc(DEPLOY_MODE_NOTE[cfg.deploy_mode])}</p>` : ''}
      </section>
    </div>
    ${isAdmin ? `<div class="drawer-actions">
      <button type="button" class="primary btn-sm" data-edit-rel-app="${esc(d.name)}">${icon('edit')}<span>Edit</span></button>
      <button type="button" class="danger btn-sm btn-delete-rel-app" data-app="${esc(d.name)}">${icon('trash')}<span>Delete</span></button>
    </div>` : ''}`;
}

function renderAppDetailBody() {
  const d = appsView.detail;
  return {
    overview: renderAppOverview,
    environments: renderAppEnvironments,
    releases: (x) => renderVersionHistory(x.versions),
    deployments: renderAppDeployments,
    configuration: renderAppConfiguration,
  }[appsView.tab](d);
}

function renderAppDetail() {
  const d = appsView.detail;
  const cfg = d.cfg;
  const status = d.row ? d.row.status : (cfg.is_active === false ? 'inactive' : 'unknown');
  return `
    <div class="app-detail">
      <button type="button" class="link-btn" data-app-back>${icon('chevron-right', 'flip')}<span>All applications</span></button>
      <header class="app-detail-head">
        <div>
          <h2>${esc(cfg.display_name || cfg.app_name)}</h2>
          <div class="muted small"><span class="mono">${esc(cfg.app_name)}</span></div>
        </div>
        <span class="pill ${{ attention: 'pill-err', behind: 'pill-warn', unknown: 'pill-unknown', current: 'pill-ok', inactive: 'pill-unknown' }[status]}">${esc(APP_STATUS[status].label)}</span>
      </header>
      <div class="subnav-tabs app-tabs" role="group" aria-label="Application sections">
        ${APP_TABS.map(([id, label]) => `<button type="button" class="${appsView.tab === id ? 'active' : ''}" aria-pressed="${appsView.tab === id}" data-app-tab="${id}">${label}</button>`).join('')}
      </div>
      <div id="app-detail-body">${renderAppDetailBody()}</div>
    </div>`;
}

function refreshAppDetail() {
  const body = $('#app-detail-body');
  if (!body || !appsView.detail) return;
  body.innerHTML = renderAppDetailBody();
  $$('.app-tabs button').forEach((btn) => {
    const on = btn.dataset.appTab === appsView.tab;
    btn.classList.toggle('active', on);
    btn.setAttribute('aria-pressed', String(on));
  });
}

async function openDeploymentDrawer(deploymentId) {
  $('#drawer-badge').textContent = 'loading';
  $('#drawer-badge').className = 'pill pill-unknown';
  $('#drawer-title').textContent = 'Deployment';
  $('#drawer-body').innerHTML = '<div class="loading-state"><div class="spinner"></div></div>';
  $('#drawer').hidden = false;
  try {
    const { deployment: dep } = await api(`/api/releases/deployments/${encodeURIComponent(deploymentId)}`);
    $('#drawer-badge').textContent = dep.status;
    $('#drawer-badge').className = `pill ${{ completed: 'pill-ok', failed: 'pill-err' }[dep.status] || 'pill-warn'}`;
    $('#drawer-title').textContent = `${humanize(dep.action_type || 'deploy')} ${dep.app_name}`;
    $('#drawer-body').innerHTML = `
      ${renderKeyValueRows([
        ['Application', esc(dep.app_name)],
        ['Version', dep.version ? `<span class="mono">v${esc(dep.version)}</span>` : '<span class="muted">Assigned by the workflow</span>'],
        ['Target', `${esc(dep.environment)}${dep.customer ? ` / ${esc(dep.customer)}` : ''}`],
        ['Status', pill(dep.status)],
        ['Current step', esc(dep.current_step || '—')],
        ['Requested by', esc(dep.initiated_by || '—')],
        ['Started', when(dep.started_at)],
        ['Finished', dep.completed_at ? when(dep.completed_at) : '<span class="muted">Not finished</span>'],
      ])}
      ${dep.error_message ? `<p class="guided-warning">${esc(dep.error_message)}</p>` : ''}
      ${dep.status === 'dispatched' ? '<p class="muted small">The workflow has been dispatched. This deployment only changes when the workflow reports back.</p>' : ''}
      <h4>Steps</h4>
      ${(dep.steps || []).length ? `<ol class="deploy-steps">${dep.steps.map((s) => `<li class="${esc(s.status)}"><span>${esc(s.name)}</span>${pill(s.status === 'in_progress' ? 'running' : s.status)}</li>`).join('')}</ol>` : '<p class="muted small">No steps recorded.</p>'}
      <h4>Log</h4>
      ${dep.logs ? `<pre class="log-data">${esc(dep.logs)}</pre>` : '<p class="muted small">Nothing has been logged yet.</p>'}`;
  } catch (err) {
    $('#drawer-body').innerHTML = `<p class="msg err">${esc(err.message)}</p>`;
  }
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

  if (appsView.open) {
    const name = appsView.open;
    try {
      await loadAppDetail(name, appsView.rows);
      return renderAppDetail();
    } catch (err) {
      appsView.open = null;
      appsView.detail = null;
      return `<div class="app-detail"><button type="button" class="link-btn" data-app-back>All applications</button>${emptyState(`${name} could not be opened`, err.status === 404 ? 'The application no longer exists. It may have been deleted.' : err.message)}</div>`;
    }
  }

  const adminButtons = appsView.isAdmin ? `
    <div class="btn-group">
      <button type="button" class="primary btn-sm" id="btn-open-app-wizard">${icon('plus')}<span>Onboard application</span></button>
      <button type="button" class="ghost btn-sm" id="btn-open-add-rel-app">Add manually</button>
    </div>
  ` : '';

  if (!apps.length) {
    return emptyState('No applications registered', 'Register an application to track its versions, environments and tenants here. The onboarding wizard reads your repositories and cluster to fill in the details.', adminButtons);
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
function renderUsersSection(data) {
  const users = (data && data.users) || [];
  const isAdmin = currentUserRole === 'admin';
  const stat = (label, value, hint) => `<div class="stat"><span class="stat-k">${esc(label)}</span><span class="stat-v">${esc(value)}</span><span class="stat-hint">${esc(hint)}</span></div>`;
  const active = users.filter((u) => u.is_active !== false).length;
  const mustChange = users.filter((u) => u.force_reset).length;
  const passwordState = (u) => {
    if (!u.force_reset) return '<span class="muted">Set by the user</span>';
    const expired = u.password_expires_at && new Date(u.password_expires_at).getTime() < Date.now();
    return expired
      ? '<span class="pill pill-err">Temporary, expired</span><div class="config-sub">Cannot sign in until it is reset</div>'
      : `<span class="pill pill-warn">Temporary</span><div class="config-sub">${u.password_expires_at ? `Expires ${when(u.password_expires_at)}` : 'Must be changed at sign-in'}</div>`;
  };
  const roleLabel = { admin: 'Administrator', audit: 'Auditor', read: 'Read only' };
  const rolePill = { admin: 'pill-run', audit: 'pill-warn', read: 'pill-ok' };

  return `
    <div class="stat-grid">
      ${stat('Accounts', users.length, `${active} active`)}
      ${stat('Administrators', users.filter((u) => u.role === 'admin').length, 'Can change configuration')}
      ${stat('Disabled', users.length - active, 'Cannot sign in')}
      ${stat('Must change password', mustChange, 'Holding a temporary password')}
    </div>

    <section class="dash-section">
      <div class="section-head">
        <div>
          <h2>Accounts</h2>
          <p class="muted small">Who can sign in and what they can do.</p>
        </div>
        ${isAdmin ? `<button type="button" class="primary btn-sm" id="btn-open-create-user">${icon('plus')}<span>Add user</span></button>` : ''}
      </div>
      ${users.length ? table([
        { label: 'User', key: 'username', render: (u) => `<strong>${esc(u.username)}</strong>${u.username === currentUser ? ' <span class="muted small">(you)</span>' : ''}<div class="config-sub">${esc(u.email || 'No email')}</div>` },
        { label: 'Role', key: 'role', render: (u) => `<span class="pill ${rolePill[u.role] || 'pill-ok'}">${esc(roleLabel[u.role] || humanize(u.role))}</span>` },
        { label: 'Status', key: 'is_active', render: (u) => u.is_active !== false ? '<span class="pill pill-ok">Active</span>' : '<span class="pill pill-err">Disabled</span>' },
        { label: 'Password', key: 'force_reset', render: passwordState },
        { label: 'Last sign-in', key: 'last_login_at', render: (u) => u.last_login_at ? when(u.last_login_at) : '<span class="muted">Never</span>' },
        {
          label: 'Actions', key: 'username', cls: 'col-actions col-actions-wide', render: (u) => {
            if (!isAdmin) return '<span class="muted">View only</span>';
            return `
              <div class="btn-group">
                <button type="button" class="ghost btn-xs admin-reset-pwd-btn" data-username="${esc(u.username)}">${icon('replace')}<span>Reset password</span></button>
                <button type="button" class="ghost btn-xs toggle-user-btn" data-username="${esc(u.username)}" data-active="${u.is_active !== false}"><span>${u.is_active !== false ? 'Disable' : 'Enable'}</span></button>
                ${u.username !== currentUser ? `<button type="button" class="danger btn-xs delete-user-btn" data-username="${esc(u.username)}">${icon('trash')}<span>Delete</span></button>` : ''}
              </div>`;
          },
        },
      ], users, null, (u) => u.username) : emptyState('No accounts', 'Add a user to give someone access to this console.')}
    </section>

    <section class="dash-section">
      <div class="section-head"><h2>Roles</h2></div>
      <dl class="kv">
        <dt>Administrator</dt><dd>Changes configuration, credentials, users, releases and cleanup.</dd>
        <dt>Read only</dt><dd>Views runners, executions, configuration and releases. Cannot change anything.</dd>
        <dt>Auditor</dt><dd>Views the Audit Trail and operational state. Cannot change anything.</dd>
      </dl>
    </section>
  `;
}

views.users = async () => renderUsersSection(await api('/api/users'));

// 6. Cleanup View
views.cleanup = async () => {
  const [data, runnersData, storageData] = await Promise.all([
    api('/api/cleanup').catch((err) => ({ runs: [], error: err.message })),
    api('/api/runners').catch((err) => ({ runners: [], available: false, error: err.message })),
    api('/api/platform/storage').catch(() => ({})),
  ]);

  const isAdmin = currentUserRole === 'admin';
  const dockerAvailable = runnersData.available !== false;
  const containers = runnersData.runners || [];
  const running = containers.filter((r) => r.status === 'running' || r.status === 'provisioning');
  const stale = containers.filter((r) => !(r.status === 'running' || r.status === 'provisioning'));
  const dockerStats = storageData.docker || {};
  const runs = data.runs || [];
  const removedParts = (d) => [['idle_removed', 'idle'], ['exited_removed', 'finished'], ['orphans_removed', 'orphaned registrations']]
    .filter(([key]) => d && d[key]).map(([key, label]) => `${d[key]} ${label}`).join(', ');

  const terminateButton = (c, label) => isAdmin
    ? `<button type="button" class="danger btn-xs btn-terminate-runner" data-runner="${esc(c.container_id || c.name)}" data-name="${esc(c.name)}">${icon('trash')}<span>${esc(label)}</span></button>`
    : '<span class="muted">View only</span>';
  const cols = (label) => [
    { label: 'Runner', key: 'name', render: (c) => `<span class="mono"><strong>${esc(c.name || 'Unnamed')}</strong></span><div class="config-sub mono">${esc(c.short_id || (c.container_id || '').slice(0, 12))}</div>` },
    { label: 'Status', key: 'status', render: (c) => pill(c.status) },
    { label: 'Group', key: 'group', render: (c) => c.group ? `<span class="tag-pill">${esc(c.group)}</span>` : '<span class="muted">Default</span>' },
    { label: 'Profile', key: 'profile', render: (c) => c.profile ? `<span class="mono small">${esc(c.profile)}</span>` : '<span class="muted">None</span>' },
    { label: 'Created', key: 'created_at', render: (c) => c.created_at ? when(Number(c.created_at) * 1000) : '<span class="muted">Unknown</span>' },
    { label: '', key: 'name', render: (c) => terminateButton(c, label) },
  ];

  return `
    <div id="cleanup-msg" class="msg"></div>
    ${dockerAvailable ? '' : `<div class="release-note">${icon('alert')}<div><strong>${runnersData.error ? 'Runner containers could not be loaded' : 'The Docker socket is not reachable'}</strong><p class="muted small">${runnersData.error ? esc(runnersData.error) : 'Live containers cannot be listed or cleaned up until the controller can reach Docker. Recorded history below is still available.'}</p></div></div>`}

    <section class="dash-section">
      <div class="section-head">
        <div>
          <h2>Safe maintenance</h2>
          <p class="muted small">Removes only what is already finished. Running jobs are not touched.</p>
        </div>
      </div>
      <div class="action-cards">
        <div class="action-card">
          <div><h4>Sweep finished runners</h4><p class="muted small">Removes finished runner containers, runners that have waited more than 30 minutes without a job, and orphaned registrations. Runners that are executing a job are left alone.</p></div>
          ${isAdmin ? '<div><button type="button" class="primary btn-sm" id="btn-trigger-cleanup">Run sweep</button></div>' : '<p class="muted small">Administrators only.</p>'}
        </div>
        <div class="action-card">
          <div><h4>Clean stale storage</h4><p class="muted small">Removes stopped containers and dangling image layers. ${storageData.percent_used != null ? `Disk is ${esc(storageData.percent_used)}% used; ${esc(dockerStats.stopped_containers ?? stale.length)} stopped container(s) and ${esc(dockerStats.dangling_images ?? 0)} dangling image(s) are eligible.` : 'Disk usage was not reported.'}</p></div>
          ${isAdmin ? '<div><button type="button" class="ghost btn-sm" id="btn-prune-storage">Clean storage</button></div>' : '<p class="muted small">Administrators only.</p>'}
        </div>
      </div>
    </section>

    <section class="dash-section">
      <div class="section-head">
        <div>
          <h2>Stale or orphaned containers</h2>
          <p class="muted small">Runner containers that are not running. Usually leftovers from a job that ended abnormally.</p>
        </div>
        <button type="button" class="ghost btn-xs" data-refresh-view="cleanup">${icon('refresh')}<span>Refresh</span></button>
      </div>
      ${stale.length ? table(cols('Remove'), stale, null, (c) => c.container_id || c.name) : emptyState('No stale containers', dockerAvailable ? 'Every runner container on this host is running. Nothing is left over.' : 'Docker is not reachable, so containers cannot be listed.')}
    </section>

    <section class="dash-section">
      <div class="section-head">
        <div>
          <h2>Running containers</h2>
          <p class="muted small">Terminating one stops its job immediately. Use this only for a runner that is stuck.</p>
        </div>
      </div>
      ${running.length ? table(cols('Terminate'), running, null, (c) => c.container_id || c.name) : emptyState('No running containers', 'Runners appear here while a job is using them and disappear when it finishes.')}
    </section>

    <section class="dash-section">
      <div class="section-head">
        <div>
          <h2>History</h2>
          <p class="muted small">Recorded cleanup of finished runner containers. Nothing here can be undone or acted on.</p>
        </div>
      </div>
      ${data.error ? `<div class="release-note">${icon('alert')}<div><strong>Cleanup history could not be loaded</strong><p class="muted small">${esc(data.error)}</p></div></div>` : (runs.length ? table([
        { label: 'Finished', key: 'finished_at', render: (r) => r.finished_at ? when(r.finished_at) : '<span class="muted">Unknown</span>' },
        { label: 'Started by', key: 'schedule_name', render: (r) => r.schedule_name === 'manual' ? 'An administrator' : `Schedule <span class="mono">${esc(r.schedule_name)}</span>` },
        { label: 'Result', key: 'failure', render: (r) => r.failure ? pill('failed') : pill('ok') },
        { label: 'Removed', key: 'removed_count', render: (r) => r.failure ? `<span class="muted">${esc(r.failure)}</span>` : `${esc(r.removed_count || 0)}${removedParts(r.detail) ? `<div class="config-sub">${esc(removedParts(r.detail))}</div>` : ''}` },
      ], runs, null, (r) => `${r.schedule_name}-${r.finished_at}`) : emptyState('No cleanup history', 'An entry appears each time a sweep runs, whether an administrator starts it or a schedule does.'))}
    </section>
  `;
};

// 7. Audit Trail View
const auditView = { events: [], query: '', result: 'all' };

const AUDIT_LABELS = {
  ui_login_success: 'Signed in',
  ui_login_failed: 'Sign-in failed',
  initial_admin_bootstrapped: 'First administrator created',
  provisioning_paused: 'Runner provisioning paused',
  provisioning_resumed: 'Runner provisioning resumed',
  runner_profile_saved: 'Runner profile saved',
  credential_configured: 'Credential saved',
  credential_deleted: 'Credential deleted',
  release_application_upserted: 'Application saved',
  release_application_deleted: 'Application deleted',
  release_version_registered: 'Release version registered',
  release_artifact_registered: 'Release artifact linked',
  release_deploy: 'Deployment requested',
  release_promote: 'Promotion requested',
  release_rollback: 'Rollback requested',
  release_release: 'Release from source requested',
};

function auditLabel(event) {
  return AUDIT_LABELS[event.action] || humanize(event.action);
}

function auditSummary(event) {
  const rows = detailRows(event.detail).slice(0, 3);
  return rows.length ? rows.map(([k, v]) => `${k}: ${v}`).join(' · ') : '';
}

function auditMatches(event, q) {
  return [auditLabel(event), event.action, event.actor, event.target, event.result, formatValue(event.detail)]
    .some((field) => String(field || '').toLowerCase().includes(q));
}

function renderAuditResults() {
  const q = auditView.query.trim().toLowerCase();
  const events = auditView.events.filter((e) => (auditView.result === 'all' || (e.result || 'ok') === auditView.result) && (!q || auditMatches(e, q)));
  const total = auditView.events.length;
  const empty = total === 0
    ? emptyState('No audit events yet', 'Sign-ins, configuration changes and release actions are recorded here as they happen. Nothing has been recorded since the database was created.')
    : emptyState('No events match these filters', `${total} events are recorded; none match the current search or result filter.`, '<button type="button" class="ghost btn-sm" data-audit-clear>Clear filters</button>');
  return `
    <p class="muted small audit-count">${events.length === total ? `${total} events` : `${events.length} of ${total} events`}, newest first. Sensitive values are redacted by the controller before they reach this page.</p>
    ${table([
      { label: 'Time', key: 'created_at', render: (e) => `<span class="nowrap">${when(e.created_at)}</span>` },
      { label: 'Event', key: 'action', render: (e) => `<strong>${esc(auditLabel(e))}</strong><div class="config-sub mono">${esc(e.action)}</div>` },
      { label: 'Result', key: 'result', render: (e) => pill((e.result || 'ok') === 'ok' ? 'succeeded' : 'failed') },
      { label: 'Actor', key: 'actor', render: (e) => e.actor ? `<span class="mono">${esc(e.actor)}</span>` : '<span class="muted">System</span>' },
      { label: 'Target', key: 'target', render: (e) => e.target ? `<span class="mono">${esc(e.target)}</span>` : '<span class="muted">—</span>' },
      { label: 'Summary', key: 'detail', cls: 'col-summary', render: (e) => `<span class="audit-summary">${esc(auditSummary(e))}</span>` },
      { label: '', key: 'id', render: (e) => `<button type="button" class="ghost btn-xs" data-audit-id="${esc(e.id)}">${icon('details')}<span>Details</span></button>` },
    ], events, (e) => `data-audit-id="${esc(e.id)}" class="clickable" tabindex="0"`, (e) => String(e.id), empty)}
  `;
}

function refreshAuditResults() {
  const el = $('#audit-results');
  if (el) el.innerHTML = renderAuditResults();
}

views.audit = async () => {
  const data = await api('/api/audit?limit=200');
  auditView.events = data.events || [];
  return `
    <div class="table-toolbar">
      <div class="search-box">
        <span class="search-icon">${icon('search')}</span>
        <input type="search" id="audit-search-filter" class="table-search" placeholder="Search by event, person, target or detail" aria-label="Search audit events" value="${esc(auditView.query)}" autocomplete="off">
      </div>
      <label class="apps-select"><span>Result</span>
        <select id="audit-result-select">
          ${[['all', 'All results'], ['ok', 'Succeeded'], ['failed', 'Failed']].map(([v, l]) => `<option value="${v}" ${auditView.result === v ? 'selected' : ''}>${l}</option>`).join('')}
        </select>
      </label>
      <div class="btn-group">
        <a href="/api/audit/export?format=csv&limit=500" class="ghost btn-sm" style="text-decoration:none;">Export CSV</a>
        <a href="/api/audit/export?format=json&limit=500" class="ghost btn-sm" style="text-decoration:none;">Export JSON</a>
      </div>
    </div>
    <div id="audit-results">${renderAuditResults()}</div>
  `;
};

// 8. Documentation: operator guide
const DOC_SECTIONS = [
  ['overview', 'How the platform fits together'],
  ['getting-started', 'Getting started'],
  ['execution', 'Job execution lifecycle'],
  ['routing', 'Routing and capability profiles'],
  ['runners', 'Runners'],
  ['capacity', 'Capacity and limits'],
  ['credentials', 'Credentials'],
  ['versions', 'How versions are created'],
  ['applications', 'Applications'],
  ['activity', 'Activity'],
  ['environments', 'Environments and tenants'],
  ['deployments', 'Deploy, promote and roll back'],
  ['releases', 'The Releases page'],
  ['cleanup', 'Cleanup and storage'],
  ['users', 'Users, roles and sessions'],
  ['security', 'Security and data handling'],
  ['troubleshooting', 'Troubleshooting'],
  ['reference', 'Reference'],
];

const DOC_WORKFLOW_EXAMPLE = `name: Build
on: [push, workflow_dispatch]
jobs:
  build:
    runs-on: [<capability-tag>]
    steps:
      - uses: actions/checkout@v4
      - run: echo "Runs once on a fresh runner"`;

const DOC_REGISTER_EXAMPLE = `POST /api/releases/<application>/versions/register
Authorization: Bearer <admin API token>
Content-Type: application/json

{
  "commit_sha": "<full commit sha>",
  "change_type": "MINOR",
  "source_repo": "<owner>/<repo>",
  "source_ref": "main",
  "image": "<registry>/<image>",
  "image_digest": "sha256:<digest>"
}`;

views.docs = async () => {
  const [profileData, statusData] = await Promise.all([
    api('/api/profiles').catch(() => ({ profiles: [] })),
    api('/api/status').catch(() => ({})),
  ]);
  const profiles = profileData.profiles || [];
  const dynamicLabel = statusData.config && statusData.config.dynamic_label;
  const jump = (target, label) => `<button type="button" class="link-btn" data-jump="${target}">${esc(label)}</button>`;
  const section = (id, title, body) => `<section class="doc-section" id="doc-${id}"><h2>${esc(title)}</h2>${body}</section>`;

  const profileTable = profiles.length ? table([
    { label: 'Profile', key: 'name', render: (p) => `<strong>${esc(p.name)}</strong>` },
    { label: 'Capability tags', key: 'runner_tags', render: (p) => (p.runner_tags || []).map((t) => `<span class="tag-pill">${esc(t)}</span>`).join(' ') || '<span class="muted">None</span>' },
    { label: 'Runner group', key: 'runner_group', render: (p) => p.runner_group ? esc(p.runner_group) : '<span class="muted">Default</span>' },
    { label: 'Credentials', key: 'required_credentials', render: (p) => (p.required_credentials || []).map((c) => `<span class="tag-pill">${esc(c)}</span>`).join(' ') || '<span class="muted">None</span>' },
    { label: 'Status', key: 'is_active', render: (p) => p.is_active !== false ? '<span class="pill pill-ok">Active</span>' : '<span class="pill pill-unknown">Disabled</span>' },
  ], profiles, null, (p) => p.name) : emptyState('No profiles yet', 'Profiles you add under Configuration are listed here, so this guide always matches your setup.');

  return `
    <div class="doc-layout">
      <nav class="doc-toc" aria-label="Documentation sections">
        ${DOC_SECTIONS.map(([id, label]) => `<button type="button" class="doc-toc-link" data-doc-anchor="doc-${id}">${esc(label)}</button>`).join('')}
      </nav>
      <div class="doc-body">
        ${section('overview', 'How the platform fits together', `
          <p>The platform has two independent halves that share one console and one database. Neither half depends on the other to work.</p>
          <dl class="kv">
            <dt>Runner engine</dt><dd>Finds queued GitHub Actions jobs, picks a profile for each, starts one container per job and removes it afterwards. It needs GitHub and Docker only.</dd>
            <dt>Release management</dt><dd>Records application versions, shows what each environment is running, and starts deployments by dispatching your own deploy workflow. It needs GitHub, and optionally Kubernetes, Argo CD or Kargo for live state.</dd>
          </dl>
          <p>The parts you will see named in this guide:</p>
          <dl class="kv">
            <dt>Controller</dt><dd>The service behind this console. It runs three loops: the poller (finds queued jobs), the reaper (removes finished, stale and orphaned runners) and the cleanup scheduler. It also serves the API.</dd>
            <dt>PostgreSQL</dt><dd>Holds configuration, credentials (encrypted), executions, versions, deployments, users, sessions and the audit trail. Container logs are archived to the controller's log directory.</dd>
            <dt>Docker host</dt><dd>Where runner containers are created. The controller reaches Docker through its socket and never uses another machine.</dd>
            <dt>GitHub App</dt><dd>The controller's identity. It lists repositories and queued jobs, creates single-use runner registrations, and, for releases, reads the deploy repository and dispatches workflows. The Dashboard shows whether it is connected.</dd>
            <dt>Reverse proxy</dt><dd>Serves this console and forwards the API to the controller. Behind a load balancer it receives plain HTTP and cookies are marked Secure regardless.</dd>
          </dl>
          <p>Nothing connects into the controller from GitHub. The controller only makes outbound requests, so no webhook or public address is needed.</p>`)}
        ${section('getting-started', 'Getting started', `
          <p>This console manages ephemeral GitHub Actions runners. Each queued job gets its own container, which is removed when the job ends. It also tracks application releases and deployments.</p>
          <ol class="doc-steps">
            <li><strong>Sign in.</strong> On first start the sign-in page asks you to create the initial administrator account.</li>
            <li><strong>Check the Dashboard.</strong> It answers whether the platform is healthy and lists anything that needs attention. Red items name the failing service.</li>
            <li><strong>Create a credential</strong> if jobs need one, under ${jump('config-credentials', 'Configuration, Credentials')}.</li>
            <li><strong>Create a profile</strong> that maps a capability tag to a container image, resources and credentials, under ${jump('config-profiles', 'Configuration, Profiles and tags')}.</li>
            <li><strong>Resume provisioning</strong> from the Dashboard if it is paused. While paused no runner starts and jobs stay queued.</li>
            <li><strong>Target the tag</strong> from a workflow with <code>runs-on</code>. A runner starts when the job queues.</li>
            <li><strong>Register applications</strong> under ${jump('applications', 'Applications')} to track and deploy their releases.</li>
          </ol>`)}
        ${section('execution', 'Job execution lifecycle', `
          <p>An execution is the record of one GitHub job being matched to one runner. It is created when the controller decides to start a runner and is kept after the container is gone.</p>
          <ol class="doc-steps">
            <li><strong>Discover.</strong> By default every 5 seconds (<code>CONTROLLER_POLL_INTERVAL_SECONDS</code>) the poller lists the repositories the GitHub App can see, then their queued workflow runs and each run's jobs. Only jobs in the <code>queued</code> state are considered. When provisioning is paused the cycle is skipped entirely.</li>
            <li><strong>Skip what is already handled.</strong> A job that already has an execution is left alone while its container is running, created or restarting, and during the first 60 seconds of provisioning, which covers image pulls.</li>
            <li><strong>Route.</strong> The job's <code>runs-on</code> labels are matched to one active profile, see Routing. A job that matches nothing is not an error and nothing is recorded; it simply is not ours.</li>
            <li><strong>Check capacity.</strong> The total ceiling and then the profile's runner group limit are checked. If either is full the job stays queued and is tried again on the next cycle.</li>
            <li><strong>Check credentials.</strong> Every credential the profile requires must be available. If one is missing the execution is recorded as <code>failed</code> with <code>missing_required_credentials</code> and the names of the missing ones, and no container is started. Optional credentials that are missing are skipped.</li>
            <li><strong>Register.</strong> The controller asks GitHub for a just-in-time configuration for a new runner in the profile's runner group. It is single use: the runner can take one job, and GitHub removes the registration when that job finishes.</li>
            <li><strong>Provision.</strong> The state is <code>provisioning</code>. The image is pulled if it is not present, then the container is created with the profile's limits, started, and the state becomes <code>starting</code>.</li>
            <li><strong>Run.</strong> The runner inside the container connects to GitHub, takes the job and runs it. Output goes to the container log.</li>
            <li><strong>Finish.</strong> When the container exits the reaper reads its exit code and the job result the runner logged, archives its log, removes it and closes the execution. The runner exits 0 whether its job passed or failed, so the logged result decides: <code>Succeeded</code> (or with issues, or skipped) is <code>completed</code>; <code>Failed</code>, <code>Canceled</code> or <code>Abandoned</code> is <code>failed</code> with <code>job_result:Result</code>. A non-zero exit code is <code>failed</code> with <code>runner_exit_code:N</code>.</li>
          </ol>
          <dl class="kv">
            <dt>Retries</dt><dd>If a job is still queued but its container is gone or never became active, the poller starts a replacement, up to three times, and records each attempt in the audit trail as <code>queued_job_reprovision_retry</code>. After three it stops trying; use Executions to see why.</dd>
            <dt>A runner that ran another job</dt><dd>A runner is not tied to the job it was started for: GitHub gives it to any queued job with matching labels, usually the oldest. Its execution then shows <code>completed</code> (or <code>failed</code> with <code>job_result:...</code> if the job it ran failed) while that job is still queued. The poller treats GitHub's status as the truth: 30 seconds after the runner exits, a job that is still queued gets a new runner, up to ten times, recorded as <code>queued_job_runner_taken_by_another_job</code> with the previous runner's name.</dd>
            <dt>Other end states</dt><dd>An execution that is stopped by cleanup ends in the reason it was removed: <code>stale</code>, <code>idle</code>, <code>manual_termination</code> or <code>stale_stopped_cleanup</code>.</dd>
            <dt>Logs</dt><dd>Executions lists every job with its routing decision. Open one to read the controller's own steps (resolved routing, container started, container removed) and the runner's container output, which is archived when the container is removed.</dd>
            <dt>Provisioning failures</dt><dd>If the container cannot be created, the execution is closed as <code>failed</code> with the error type as the reason.</dd>
          </dl>`)}
        ${section('routing', 'Routing and capability profiles', `
          <p>A job is routed by its <code>runs-on</code> labels. Profiles are the only source of truth: there are no built-in tags.${dynamicLabel ? ` This installation's dynamic label is <span class="tag-pill">${esc(dynamicLabel)}</span>.` : ''}</p>
          <pre class="log-data">${esc(DOC_WORKFLOW_EXAMPLE)}</pre>
          <p>Replace <code>&lt;capability-tag&gt;</code> with a tag from one of your profiles:</p>
          ${profileTable}
          <p>The controller applies these rules in order:</p>
          <ol class="doc-steps">
            <li>The labels <code>self-hosted</code>, <code>linux</code>, <code>windows</code>, <code>macos</code>, <code>x64</code>, <code>x86</code>, <code>arm</code> and <code>arm64</code> are ignored. What remains are the job's capability tags.</li>
            <li>If no capability tag remains, or any remaining tag belongs to no active profile, the job is not picked up (<code>no_matching_capability_tag</code>).</li>
            <li>The job needs one active profile that carries every requested tag. Tags that exist only on different profiles are <code>conflicting_capabilities</code>. Two profiles that both carry all of them are <code>ambiguous_profile_match</code>. Fix this by making tags unique or by requesting a more specific set.</li>
            <li>The profile must name a runner group (<code>profile_missing_runner_group</code>) that exists in GitHub (<code>unknown_runner_group</code>) and whose maximum is above zero (<code>group_disabled</code>).</li>
          </ol>
          <p class="muted small">Disabled profiles are ignored. Routing never guesses: it either finds exactly one profile or it declines the job.</p>`)}
        ${section('runners', 'Runners', `
          <p>A runner is one Docker container, created for one job and removed afterwards. The Runners page lists live ones.</p>
          <dl class="kv">
            <dt>Name</dt><dd>Built from the person who triggered the job, the runner group and the capability tags, ending in the first six characters of the execution id, for example <code>alice-default-build-3f9a1c</code>.</dd>
            <dt>Labels</dt><dd>Every runner container carries labels for the group, profile, execution id, GitHub job and run ids, and creation time. Only containers with the managed label are ever touched by cleanup.</dd>
            <dt>Image</dt><dd>Set per profile. The controller pulls it if it is not on the host.</dd>
            <dt>Resources</dt><dd>CPU, memory and process limits come from the profile. A job cannot exceed them.</dd>
            <dt>Docker access</dt><dd>Only profiles with Docker socket access mount the host's socket. That gives the job control of the host's Docker, so enable it deliberately.</dd>
            <dt>GitHub token</dt><dd>Only profiles with the GitHub token option receive a short-lived <code>GH_TOKEN</code> and <code>GITHUB_TOKEN</code>, so <code>gh</code> works without a login.</dd>
            <dt>Privileges</dt><dd>Steps can use <code>sudo</code> inside the container, for example to install packages. The container is not read only.</dd>
            <dt>Credentials</dt><dd>Mounted or copied in before the container starts. See Credentials.</dd>
            <dt>Removal</dt><dd>Normally when the job ends. The reaper also removes exited containers, containers that outlive the stale limit without running a job (default 600 seconds, <code>RUNNER_STALE_SECONDS</code>), and offline registrations in GitHub that have no container. It never removes a runner GitHub reports as busy, and if GitHub cannot be asked it treats every running runner as busy.</dd>
            <dt>Terminate</dt><dd>Stops one runner now from the Runners or Cleanup page. A job running in it fails.</dd>
          </dl>`)}
        ${section('capacity', 'Capacity and limits', `
          <p>Two limits apply to every job, checked in this order. Set them under ${jump('config-capacity', 'Configuration, Groups and capacity')}.</p>
          <dl class="kv">
            <dt>Total ceiling</dt><dd>The most runner containers that may exist at once on the host. The deployment default is 10.</dd>
            <dt>Group maximum</dt><dd>The most runners for one runner group. A maximum of zero disables the group, and jobs for it are declined.</dd>
          </dl>
          <p>When a limit is reached the job is not failed. It stays queued in GitHub and is started when a runner finishes and frees a slot. The Dashboard shows how many are in use of how many are allowed.</p>`)}
        ${section('credentials', 'Credentials', `
          <p>A credential gives runners access to something they need, such as a kubeconfig, an API key or a key file. Add one with the guided flow under ${jump('config-credentials', 'Configuration, Credentials')}.</p>
          <dl class="kv">
            <dt>Upload file</dt><dd>The file is stored encrypted in the controller database and copied into the container before it starts.</dd>
            <dt>Paste content</dt><dd>Pasted text is stored the same way. It is never shown again after saving.</dd>
            <dt>Path on the controller host</dt><dd>An existing file or directory inside the credentials home on the runtime host is mounted into the container. Validate reports it as available only when the controller can read it.</dd>
          </dl>
          <p>A credential reaches a job only when it is associated with the profile that job uses, as required or optional.</p>
          <dl class="kv">
            <dt>Required</dt><dd>If it is unavailable the job is not started and the execution fails with <code>missing_required_credentials</code>. Other jobs are unaffected.</dd>
            <dt>Optional</dt><dd>If it is unavailable it is skipped silently.</dd>
            <dt>Destination and permissions</dt><dd>Where it appears inside the container, whether it is read only, and any environment variables set alongside it.</dd>
            <dt>Edit</dt><dd>Changes the destination, permissions, environment variables or profile associations. The name cannot be changed and the stored secret is kept.</dd>
            <dt>Replace</dt><dd>Swaps the secret or its source. The old secret is overwritten and cannot be recovered.</dd>
            <dt>Validate</dt><dd>Available means the secret is stored or the host path is readable. Missing means the host path does not exist. Inaccessible means it exists but the controller cannot read it.</dd>
            <dt>Delete</dt><dd>Removes the credential and destroys any stored secret. Profiles that use it are named in the confirmation and keep its name in their list, so edit them afterwards.</dd>
          </dl>
          <p>Stored secrets are encrypted with a key held on the host, not in the database. A database backup alone does not reveal them, and without the key they cannot be recovered.</p>`)}
        ${section('versions', 'How versions are created', `
          <p>A version is a permanent record that a specific commit of an application was built, with the images that were produced. Versions use <code>MAJOR.MINOR.PATCH</code>. They are created by the build, not by clicking in this console.</p>
          <dl class="kv">
            <dt>Who creates one</dt><dd>The application's release workflow, by calling the register endpoint with the administrator API token, or an administrator who uses Release from source, which dispatches that same workflow.</dd>
            <dt>Required</dt><dd>The full commit sha. A version always belongs to one commit.</dd>
            <dt>Number</dt><dd>The controller takes the highest existing version for the application and bumps it by the change type: <strong>MAJOR</strong> adds one to major and resets minor and patch, <strong>MINOR</strong> adds one to minor and resets patch, <strong>PATCH</strong> adds one to patch. Any other value is treated as PATCH. The first version of an application is 0.0.1, 0.1.0 or 1.0.0.</dd>
            <dt>Explicit version</dt><dd>A workflow may supply its own <code>MAJOR.MINOR.PATCH</code> instead. A leading <code>v</code> is accepted and stored without it.</dd>
            <dt>Concurrency</dt><dd>Registration for one application is serialised, so two simultaneous builds cannot receive the same number.</dd>
            <dt>Immutable</dt><dd>A version cannot be re-registered for a different commit, and an image digest recorded for a version or service cannot be replaced. Either attempt is refused with a conflict. Registering the same commit again is harmless.</dd>
            <dt>Artifacts</dt><dd>Each service's image and digest is attached to the version. Deploying and rolling back reuse these exact images; nothing is rebuilt.</dd>
            <dt>Recorded</dt><dd>Source ref, commit, author, pull request, release summary, classification source and previous version, plus an audit entry.</dd>
          </dl>
          <pre class="log-data">${esc(DOC_REGISTER_EXAMPLE)}</pre>
          <p class="muted small">Artifacts are attached afterwards with <code>POST /api/releases/&lt;application&gt;/versions/&lt;version&gt;/artifacts</code>, one call per service.</p>`)}
        ${section('applications', 'Applications', `
          <p>Open an application from ${jump('applications', 'Applications')}. Its page has five sections:</p>
          <dl class="kv">
            <dt>Overview</dt><dd>Registered release, what needs attention, and the actions available now.</dd>
            <dt>Environments</dt><dd>Each environment's running version, tenants, and Deploy or Promote.</dd>
            <dt>Releases</dt><dd>Every registered version with its source ref, commit and artifacts.</dd>
            <dt>Deployments</dt><dd>Requests made from this console and the outcome the workflow reported.</dd>
            <dt>Configuration</dt><dd>Repositories, namespace, environments and the deploy workflow.</dd>
          </dl>
          <p>What you set when you register or edit one:</p>
          <dl class="kv">
            <dt>Name and display name</dt><dd>The name is permanent and is what release workflows use in the API path.</dd>
            <dt>Source repository</dt><dd>Where the code is built. The deploy workflow is dispatched here.</dd>
            <dt>Deploy repository</dt><dd>The GitOps repository that declares what each environment runs.</dd>
            <dt>Environments</dt><dd>The stages in promotion order, for example DEV, TST, UAT. Promote moves a version to the next one in this list.</dd>
            <dt>Tenants</dt><dd>Customer overlays inside each environment. See Environments and tenants.</dd>
            <dt>Namespace and credential</dt><dd>The Kubernetes namespace and the kubeconfig credential used to read live ingress hosts.</dd>
            <dt>File pattern</dt><dd>Where an environment's file lives in the deploy repository. The default is <code>_env/{env}.yaml</code>, with <code>{env}</code> in lower case.</dd>
            <dt>Deploy workflow, ref and inputs</dt><dd>The workflow file in the source repository, the branch or tag to dispatch on, and the inputs to send. Inputs are templates that may use <code>{environment}</code>, <code>{environment_lower}</code>, <code>{customer}</code>, <code>{target}</code>, <code>{version}</code>, <code>{version_tag}</code>, <code>{commit_sha}</code>, <code>{deployment_id}</code>, <code>{action}</code>, <code>{source_ref}</code>, <code>{service}</code> and <code>{change_type}</code>. Empty results are not sent.</dd>
          </dl>
          <p>The inputs decide what the application can do. Inputs that use <code>{version}</code> or <code>{version_tag}</code> mean the workflow deploys a registered version. Inputs that use <code>{source_ref}</code>, <code>{service}</code> or <code>{change_type}</code> mean it builds from source and registers a new one. Both together mean both. With no workflow, ref or inputs the application is tracked but nothing can be started from here, and each action says so.</p>`)}
        ${section('activity', 'Activity', `
          <p>Activity shows what is happening in your repositories without leaving the console. It reads GitHub live through the GitHub App, keeps nothing of its own, and caches each answer for 60 seconds.</p>
          <dl class="kv">
            <dt>Repository</dt><dd>Every repository the App is installed on, most recently pushed first. Only repositories of the configured organization are shown.</dd>
            <dt>Commits</dt><dd>Newest first for the default branch, or the branch you type. Each commit shows its short sha, its first line, the author and the time. A conventional prefix such as <code>feat</code> or <code>fix</code> is shown as a tag, <code>!</code> or a BREAKING CHANGE note as Breaking, a title that starts with Revert as Revert, and commits with two parents as Merge.</dd>
            <dt>Pull requests</dt><dd>Open, closed or all, most recently updated first, with state (open, merged or closed), draft flag, labels, author and branches.</dd>
            <dt>Workflow runs</dt><dd>The latest runs with workflow, branch, commit, result, who started them and when.</dd>
          </dl>
          <p>Each App permission it needs is read-only: Contents for commits, Pull requests for pull requests and Actions for workflow runs. If one is missing the tab says which, and the fix is the same as for release data: grant it on the App and accept the update on the installation.</p>`)}
        ${section('environments', 'Environments and tenants', `
          <p>An <strong>environment</strong> is a promotion stage such as DEV, TST or UAT. A <strong>tenant</strong> is a named customer or overlay that runs inside one environment, such as <code>dev</code>, <code>dev2</code>, <code>sandbox</code>, <code>qa</code>, <code>demo</code> or <code>edemo</code>. The same tenant name can be used in different environments.</p>
          <dl class="kv">
            <dt>Add tenants</dt><dd>Environments tab, Add tenant. Choose the environment and type one name or several separated by commas or spaces, for example <code>dev, dev2, dev3</code>. Names use letters, numbers, hyphens and underscores and are stored in lower case. Adding a name that exists is harmless.</dd>
            <dt>Verify against the cluster</dt><dd>Optional. Validate in Cluster looks for the name among the cluster's ingress hosts and namespaces using the application's kubeconfig credential, so a typo is caught. It needs kubectl and a readable kubeconfig on the controller. Leave Enforce off to add names without a cluster check.</dd>
            <dt>Remove a tenant</dt><dd>Stops tracking it in that environment. Nothing in the cluster or in Git is changed.</dd>
            <dt>Deploy to a tenant</dt><dd>Choose the tenant in the Deploy dialog. The workflow receives it as <code>{customer}</code>, and <code>{target}</code> is the tenant, or the environment in lower case when none is chosen. After a deployment to one tenant the console offers to deploy the same version to the environment's other tenants.</dd>
          </dl>
          <h3>Where an environment's running version comes from</h3>
          <ol class="doc-steps">
            <li>The controller reads the environment's file from the deploy repository, for example <code>_env/dev.yaml</code>, on the repository's default branch. Results are cached for two minutes.</li>
            <li>In that file's <code>services</code> section it takes the first long image tag (30 or more characters, a commit sha) from a main service, or any service, as the commit running there.</li>
            <li>The lead environment, the first in the list, is the reference. Every other environment is compared to it by commit and labelled CURRENT, N BEHIND, DIVERGED or Comparison unavailable.</li>
            <li>With a kubeconfig the controller also reads live ingress hosts for the namespace. Without one it states that health is not checked.</li>
          </ol>
          <p>If an environment shows <strong>No data reported</strong>, the file was not found or could not be read. The Releases page marks Kubernetes as Degraded and its tooltip gives the reason. The usual cause is that the GitHub App has no <strong>Contents: Read</strong> permission on the deploy repository; see Troubleshooting.</p>`)}
        ${section('deployments', 'Deploy, promote and roll back', `
          <p>All four actions work the same way: the controller records a deployment, then dispatches your deploy workflow with the inputs you configured. It does not change the cluster itself.</p>
          <dl class="kv">
            <dt>Deploy</dt><dd>Registered version to an environment, optionally a tenant.</dd>
            <dt>Promote</dt><dd>The version running in one environment to the next in the list. Nothing is rebuilt.</dd>
            <dt>Roll back</dt><dd>An earlier registered version to an environment. Its stored images are reused.</dd>
            <dt>Release from source</dt><dd>Dispatches the workflow that builds the code, registers a new version and deploys it.</dd>
          </dl>
          <p>A deployment moves through these states:</p>
          <ol class="doc-steps">
            <li><strong>Created.</strong> Steps are listed, the dispatch is attempted. If it is blocked or GitHub rejects it, the deployment is <code>failed</code> at once and the reason is shown.</li>
            <li><strong>Dispatched.</strong> GitHub accepted the workflow run. The controller does not know the outcome yet.</li>
            <li><strong>Running.</strong> The workflow has called back with progress, a step name, a status and log lines.</li>
            <li><strong>Completed or failed.</strong> Set only when the workflow reports it. A finished deployment cannot be changed.</li>
          </ol>
          <p>The workflow reports with <code>POST /api/releases/deployments/&lt;deployment_id&gt;/callback</code> using the administrator API token; the deployment id is passed to it through the <code>{deployment_id}</code> input. A deployment whose workflow never calls back stays <strong>dispatched</strong>, so a workflow that is meant to be tracked must call back at least once at the end. If it reports a version that is registered, it is linked to the deployment.</p>`)}
        ${section('releases', 'The Releases page', `
          <p>The Releases page compares what is registered with what each environment reports as running.</p>
          <ul>
            <li><strong>Registered release</strong> is the authoritative version recorded when the release workflow ran.</li>
            <li><strong>Environment state</strong> is the version and health an environment reports. Without a connected provider, environment state is unknown and says so.</li>
            <li><strong>Leading and behind</strong> compares each environment to the lead one by commit, so it says how many commits an environment is behind.</li>
            <li><strong>Needs attention</strong> lists failed deployments, environments that diverged or are behind, and integrations that are degraded.</li>
            <li>Each action shows the version, target, what is running there now, and whether it is available. When it is unavailable, it says why.</li>
          </ul>
          <p>Kubernetes, Argo CD and Kargo are optional. The page works without them and shows only what is known.</p>`)}
        ${section('cleanup', 'Cleanup and storage', `
          <p>${jump('cleanup', 'Cleanup')} separates four kinds of action. Automatic cleanup also runs on its own, so most of this happens without you.</p>
          <dl class="kv">
            <dt>Reaper, every 60 seconds</dt><dd>Removes runner containers that have exited, archives their logs and closes their executions, removes containers that are past the stale limit and not running a job, and deletes offline runner registrations that have no container. Registrations whose name contains <code>bootstrap</code> or <code>static</code> and runners the platform did not create are never touched.</dd>
            <dt>Schedules</dt><dd>An administrator can add schedules that also remove containers older than an idle threshold whose runner GitHub reports as not busy. Both the idle threshold and the interval are between 60 and 86400 seconds. Each run is recorded in History.</dd>
            <dt>Safe maintenance</dt><dd>Removes only stopped runner containers older than 30 minutes and dangling images.</dd>
            <dt>Run sweep</dt><dd>Runs the idle clean now with a threshold you choose, then the reaper.</dd>
            <dt>Terminate</dt><dd>Stops one running container. Use it for stuck runners only.</dd>
            <dt>History</dt><dd>One entry per sweep, started by an administrator or by a schedule, with what it removed. It is read only.</dd>
          </dl>
          <p>Host storage turns to warning at 80 percent used and critical at 90 percent. Every action that removes something shows what will happen and asks for confirmation, and each is written to the Audit Trail.</p>`)}
        ${section('users', 'Users, roles and sessions', `
          <p>Manage accounts under ${jump('users', 'Users')}.</p>
          <dl class="kv">
            <dt>Administrator</dt><dd>Changes configuration, credentials, users, releases and cleanup.</dd>
            <dt>Read only</dt><dd>Views runners, executions, configuration and releases.</dd>
            <dt>Auditor</dt><dd>Views the Audit Trail and operational state.</dd>
          </dl>
          <dl class="kv">
            <dt>Add user</dt><dd>Creates the account with the password you enter.</dd>
            <dt>Reset password</dt><dd>Emails the user a single-use reset code. Their current password keeps working until they enter the code under Forgot your password on the sign-in screen and choose a new one. If email is not configured, or the user has no address, nothing is changed and the dialog says so; enter a temporary password instead and give it to them directly. A temporary password replaces theirs immediately, signs them out, works for one hour and must be changed at sign-in.</dd>
            <dt>Update password</dt><dd>The lock icon in the sidebar changes your own password and signs out your other sessions. Passwords you choose do not expire; only temporary passwords do.</dd>
            <dt>Disable</dt><dd>Blocks sign-in and signs the user out without deleting the account. The only active administrator cannot be disabled.</dd>
            <dt>Delete</dt><dd>Removes the account. Its Audit Trail entries are kept.</dd>
            <dt>Sessions</dt><dd>A sign-in lasts one hour. The session lives in a cookie that scripts cannot read and that is sent only to this site.</dd>
            <dt>Repeated failures</dt><dd>Too many failed sign-ins for an account or from an address make further attempts wait. The message says how long.</dd>
          </dl>
          <p>The Audit Trail is visible to Auditors and Administrators. Select an event to see its details. Sensitive values are redacted.</p>`)}
        ${section('security', 'Security and data handling', `
          <dl class="kv">
            <dt>Credentials at rest</dt><dd>Encrypted with AES-256-GCM using a key kept on the host.</dd>
            <dt>Sessions</dt><dd>Only a hash of the session token is stored. State-changing requests must carry the console's request header, which blocks cross-site requests.</dd>
            <dt>Secrets in output</dt><dd>The audit trail and logs redact tokens, passwords and keys before they are stored or shown.</dd>
            <dt>Runner isolation</dt><dd>One container per job, with resource limits, removed afterwards. The Docker socket is mounted only when a profile asks for it.</dd>
            <dt>API token</dt><dd>The administrator API token used by release workflows has full administrator rights. Keep it in your workflow secrets and rotate it if it leaks.</dd>
            <dt>Outbound only</dt><dd>GitHub never connects to the controller. Only the console needs to be reachable, and only by your users.</dd>
          </dl>`)}
        ${section('troubleshooting', 'Troubleshooting', `
          <dl class="kv">
            <dt>A job stays queued</dt><dd>Check that provisioning is active, capacity is available, and the job's <code>runs-on</code> tag belongs to an active profile. Jobs that match no profile leave no execution; the reason is written to the controller log as <code>start_runner_rejected</code>.</dd>
            <dt>A job cannot authenticate</dt><dd>Check that the credential is associated with the profile, and that a host path credential passes Validate.</dd>
            <dt>Execution failed with missing_required_credentials</dt><dd>A credential the profile requires is not stored or its host path is not readable. Validate it, or make it optional.</dd>
            <dt>Execution failed with runner_exit_code</dt><dd>The runner process exited with that code. Open the execution's container log.</dd>
            <dt>Execution failed with job_result</dt><dd>The runner worked; the workflow job itself failed or was cancelled. Open the job on GitHub to see which step failed.</dd>
            <dt>Environment state is unknown or No data reported</dt><dd>The controller could not read the environment's file. The Kubernetes chip on the Releases page explains why. If it says <strong>Resource not accessible by integration</strong>, open the GitHub App's settings, grant <strong>Repository permissions, Contents: Read-only</strong>, and accept the new permission on the installation under the organization's Installed GitHub Apps. Also confirm the app is installed on the deploy repository. Values refresh within two minutes.</dd>
            <dt>An environment is missing from the Environments tab</dt><dd>Environments are listed by the application, in Configuration. Add or reorder them there. Tenant names are added under each environment.</dd>
            <dt>Deploy is unavailable</dt><dd>The application's deploy workflow is not configured, or it cannot deploy a registered version. The action card says which.</dd>
            <dt>Deployment stays dispatched</dt><dd>The workflow has started but has not reported back. Open its details to see the last step and log, and check that the workflow calls the callback.</dd>
            <dt>GitHub rejected the dispatch</dt><dd>The workflow file does not exist on that ref, it has no <code>workflow_dispatch</code> trigger, an input name does not match, or the GitHub App lacks Actions write permission.</dd>
            <dt>GitHub App or Docker unavailable</dt><dd>The Dashboard lists the failing service. Fix it on the host, then refresh.</dd>
            <dt>"Current password is incorrect"</dt><dd>Update password needs your current password. Nothing was changed.</dd>
            <dt>Reset says no email was sent</dt><dd>The reset happened but the temporary password could not be delivered. Configure email, then reset again.</dd>
          </dl>`)}
        ${section('reference', 'Reference', `
          <dl class="kv">
            <dt>Statuses</dt><dd>Healthy and completed are good. Dispatched and in progress are still working. Failed needs action. Unknown means the state was not reported.</dd>
            <dt>Actions</dt><dd>Add creates something. Edit changes it. Replace swaps a secret or its source. Validate checks it works. Delete removes it. Details opens the record.</dd>
            <dt>Pause provisioning</dt><dd>Dashboard. New runners stop starting and jobs stay queued. Running runners continue. Resume undoes it.</dd>
            <dt>Keyboard</dt><dd>Ctrl K opens search. Escape closes the open dialog or drawer.</dd>
          </dl>
          <table class="data-table"><thead><tr><th>Setting</th><th>Default</th><th>Effect</th></tr></thead><tbody>
            <tr><td><code>CONTROLLER_POLL_INTERVAL_SECONDS</code></td><td>5</td><td>How often queued jobs are looked for.</td></tr>
            <tr><td><code>CONTROLLER_POLL_ENABLED</code></td><td>true</td><td>Turns job discovery on or off.</td></tr>
            <tr><td><code>MAX_RUNNERS_TOTAL</code></td><td>10</td><td>Total runner ceiling before it is changed in the console.</td></tr>
            <tr><td><code>RUNNER_STALE_SECONDS</code></td><td>600</td><td>Age after which a runner that is not running a job is removed.</td></tr>
            <tr><td><code>CLEANUP_INTERVAL_SECONDS</code></td><td>60</td><td>How often the reaper runs.</td></tr>
            <tr><td><code>RELEASE_ENVIRONMENTS</code></td><td>none</td><td>Fallback environment list when an application has none.</td></tr>
            <tr><td><code>K8S_ENABLED</code></td><td>false</td><td>Reads release state from Git and, with a kubeconfig, the cluster.</td></tr>
          </tbody></table>`)}
      </div>
    </div>
  `;
};

const activityView = { repos: null, repo: '', tab: 'commits', branch: '', state: 'all', data: null, error: '' };
const ACTIVITY_TABS = [['commits', 'Commits'], ['pulls', 'Pull requests'], ['runs', 'Workflow runs']];

async function loadActivity() {
  const v = activityView;
  v.error = '';
  v.data = null;
  if (!v.repos) v.repos = (await api('/api/activity/repos')).repositories || [];
  if (!v.repo && v.repos.length) v.repo = v.repos[0].full_name;
  if (!v.repo) return;
  const [owner, name] = v.repo.split('/');
  const params = new URLSearchParams({ per_page: '50' });
  if (v.tab === 'commits' && v.branch) params.set('branch', v.branch);
  if (v.tab === 'pulls') params.set('state', v.state);
  try {
    v.data = await api(`/api/activity/${v.tab}/${encodeURIComponent(owner)}/${encodeURIComponent(name)}?${params}`);
  } catch (err) {
    v.error = err.message;
  }
}

function activityLink(url, label) {
  return url ? `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(label)}</a>` : esc(label);
}

function renderActivityResults() {
  const v = activityView;
  if (!v.repos || !v.repos.length) return emptyState('No repositories', 'The GitHub App is not installed on any repository.');
  if (v.error) return `<div class="msg err">${esc(v.error)}</div>`;
  const data = v.data || {};
  if (v.tab === 'commits') {
    return table([
      { label: 'Commit', key: 'short', render: (c) => `<span class="mono">${activityLink(c.url, c.short)}</span>` },
      { label: 'Change', key: 'title', cls: 'col-summary', render: (c) => `<strong>${esc(c.title)}</strong> ${c.type !== 'other' ? `<span class="tag-pill">${esc(c.type)}</span>` : ''}${c.breaking ? ' <span class="pill pill-err">Breaking</span>' : ''}${c.revert ? ' <span class="pill pill-warn">Revert</span>' : ''}${c.merge ? ' <span class="pill pill-unknown">Merge</span>' : ''}` },
      { label: 'Author', key: 'author', render: (c) => esc(c.author || '—') },
      { label: 'When', key: 'date', render: (c) => `<span class="nowrap">${when(c.date)}</span>` },
    ], data.commits || [], null, (c) => c.sha, emptyState('No commits', 'This branch has no commits to show.'));
  }
  if (v.tab === 'pulls') {
    const tone = { open: 'pill-ok', merged: 'pill-unknown', closed: 'pill-err' };
    return table([
      { label: '#', key: 'number', render: (p) => `<span class="mono">${activityLink(p.url, `#${p.number}`)}</span>` },
      { label: 'Title', key: 'title', cls: 'col-summary', render: (p) => `<strong>${esc(p.title)}</strong>${p.draft ? ' <span class="tag-pill">draft</span>' : ''}${(p.labels || []).map((l) => ` <span class="tag-pill">${esc(l)}</span>`).join('')}` },
      { label: 'State', key: 'state', render: (p) => `<span class="pill ${tone[p.state] || 'pill-unknown'}">${esc(humanize(p.state))}</span>` },
      { label: 'Author', key: 'author', render: (p) => esc(p.author || '—') },
      { label: 'Branch', key: 'head', render: (p) => `<span class="mono">${esc(p.head)} → ${esc(p.base)}</span>` },
      { label: 'Updated', key: 'updated_at', render: (p) => `<span class="nowrap">${when(p.updated_at)}</span>` },
    ], data.pulls || [], null, (p) => String(p.number), emptyState('No pull requests', 'Nothing matches this filter.'));
  }
  const outcome = (r) => (r.status !== 'completed' ? humanize(r.status) : (r.conclusion === 'success' ? 'succeeded' : (r.conclusion === 'failure' ? 'failed' : humanize(r.conclusion || 'unknown'))));
  return table([
    { label: 'Workflow', key: 'name', render: (r) => `<strong>${activityLink(r.url, r.name || 'Workflow')}</strong><div class="config-sub">${esc(r.title)}</div>` },
    { label: 'Branch', key: 'branch', render: (r) => `<span class="mono">${esc(r.branch)}</span>` },
    { label: 'Commit', key: 'sha', render: (r) => `<span class="mono">${esc(r.sha)}</span>` },
    { label: 'Result', key: 'conclusion', render: (r) => pill(outcome(r)) },
    { label: 'By', key: 'actor', render: (r) => esc(r.actor || '—') },
    { label: 'When', key: 'created_at', render: (r) => `<span class="nowrap">${when(r.created_at)}</span>` },
  ], data.runs || [], null, (r) => String(r.id), emptyState('No workflow runs', 'This repository has not run a workflow.'));
}

views.activity = async () => {
  await loadActivity();
  const v = activityView;
  return `
    <div class="table-toolbar">
      <label class="apps-select"><span>Repository</span>
        <select id="activity-repo-select">
          ${(v.repos || []).map((r) => `<option value="${esc(r.full_name)}" ${v.repo === r.full_name ? 'selected' : ''}>${esc(r.name)}${r.private ? '' : ' (public)'}</option>`).join('')}
        </select>
      </label>
      ${v.tab === 'commits' ? `<label class="apps-select"><span>Branch</span><input id="activity-branch" placeholder="Default branch" value="${esc(v.branch)}" autocomplete="off"></label>` : ''}
      ${v.tab === 'pulls' ? `<label class="apps-select"><span>State</span><select id="activity-pr-state">${[['all', 'All'], ['open', 'Open'], ['closed', 'Closed']].map(([k, l]) => `<option value="${k}" ${v.state === k ? 'selected' : ''}>${l}</option>`).join('')}</select></label>` : ''}
    </div>
    <div class="subnav-tabs" role="group" aria-label="Activity sections">
      ${ACTIVITY_TABS.map(([k, l]) => `<button type="button" class="${v.tab === k ? 'active' : ''}" aria-pressed="${v.tab === k}" data-activity-tab="${k}">${l}</button>`).join('')}
    </div>
    <div id="activity-results">${renderActivityResults()}</div>
  `;
};

// --- Page Renderer & Headers ---------------------------------------------

const PAGE_META = {
  dashboard: { title: 'Dashboard', desc: 'Is the platform healthy, and does anything need attention?' },
  runners: { title: 'Runners', desc: 'Single-use runner containers currently on this host.' },
  executions: { title: 'Executions', desc: 'Every job the platform matched to a runner, with its outcome and logs.' },
  releases: { title: 'Releases', desc: 'Registered versions compared with what each environment is running.' },
  activity: { title: 'Activity', desc: 'Commits, pull requests and workflow runs for every repository the platform can see.' },
  applications: { title: 'Applications', desc: 'Every registered application, its current release and where it is deployed.' },
  config: { title: 'Configuration', desc: 'How jobs are routed, which runners they get, and what those runners can access.' },
  users: { title: 'Users', desc: 'Who can sign in and what they are allowed to do.' },
  cleanup: { title: 'Cleanup', desc: 'Remove finished or stuck runner containers and free host storage.' },
  audit: { title: 'Audit Trail', desc: 'A record of who changed what, with sensitive values redacted.' },
  docs: { title: 'Documentation', desc: 'How to operate runners, credentials, releases and access.' },
};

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

  if (!silent) closeTransientOverlays();
  $$('#tabs button').forEach((btn) => {
    const isActive = btn.dataset.view === viewName;
    btn.classList.toggle('active', isActive);
    if (isActive) btn.setAttribute('aria-current', 'page');
    else btn.removeAttribute('aria-current');
  });

  // Update Page Header & Breadcrumbs
  const meta = PAGE_META[viewName] || { title: viewName, desc: '' };
  const pageTitleEl = $('#page-title');
  if (pageTitleEl) pageTitleEl.textContent = meta.title;
  const pageDescEl = $('#page-desc');
  if (pageDescEl) pageDescEl.textContent = meta.desc || '';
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

function workflowActionUrl(exec) {
  if (!exec || !exec.repository || !exec.github_run_id) return '';
  const base = `https://github.com/${exec.repository}/actions/runs/${exec.github_run_id}`;
  return exec.github_job_id ? `${base}/job/${exec.github_job_id}` : base;
}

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
    const [data, logData] = await Promise.all([
      api(`/api/executions/${encodeURIComponent(executionId)}`),
      api(`/api/executions/${encodeURIComponent(executionId)}/logs`).catch(() => null),
    ]);
    const exec = data.execution || data;
    const logs = Object.entries((logData && logData.logs) || {}).filter(([, text]) => String(text || '').trim());

    badge.textContent = exec.state || 'unknown';
    badge.className = `pill ${STATE_PILL[exec.state] || 'pill-unknown'}`;
    title.textContent = `Execution: ${executionId}`;

    body.innerHTML = `
      <div style="margin-bottom:1.5rem;">
        <dl class="kv">
          <dt>Execution ID</dt><dd class="mono">${esc(exec.execution_id)}</dd>
          <dt>Requester</dt><dd>${exec.actor ? `<span class="actor-badge">@${esc(exec.actor)}</span>` : '—'}</dd>
          <dt>Repository</dt><dd>${esc(exec.repository || '—')}</dd>
          <dt>Workflow</dt><dd>${esc(exec.workflow_name || '—')}</dd>
          <dt>GitHub Action</dt><dd>${(() => {
            const url = workflowActionUrl(exec);
            return url ? `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer" class="mono">View workflow run #${esc(exec.github_run_id)}${exec.github_job_id ? ` / job #${esc(exec.github_job_id)}` : ''} ↗</a>` : '<span class="muted">—</span>';
          })()}</dd>
          <dt>Job Name</dt><dd>${esc(exec.job_name || '—')}</dd>
          <dt>Runner Group</dt><dd><span class="tag-pill">${esc(exec.runner_group || 'Default')}</span></dd>
          <dt>Profile</dt><dd>${exec.profile ? `<span class="mono">${esc(exec.profile)}</span>` : '<span class="muted">None recorded</span>'}</dd>
          <dt>Image</dt><dd>${exec.image ? `<span class="mono">${esc(exec.image)}</span>` : '<span class="muted">None recorded</span>'}</dd>
          <dt>Runner Name</dt><dd class="mono">${esc(exec.runner_name || '—')}</dd>
          <dt>Created</dt><dd>${when(exec.created_at)}</dd>
          <dt>Duration</dt><dd>${duration(exec.duration_seconds)}</dd>
          ${exec.failure_reason ? `<dt>Failure Reason</dt><dd><span class="pill pill-err">${esc(exec.failure_reason)}</span></dd>` : ''}
        </dl>
      </div>

      <h4>Logs</h4>
      ${logs.length ? logs.map(([category, text]) => `
        <details class="log-section" open>
          <summary>${esc(category === 'runner' ? 'Container Logs (Runner)' : humanize(category))}</summary>
          <pre class="log-data">${esc(text)}</pre>
        </details>`).join('') : '<p class="muted small">No log output has been recorded for this execution. Logs are written while the runner starts, runs the job and is cleaned up, so an execution that never started a container has none.</p>'}
    `;
  } catch (err) {
    body.innerHTML = `<p class="msg err">Failed to load execution details: ${esc(err.message)}</p>`;
  }
}

function openAuditDrawer(auditEvent) {
  const drawer = $('#drawer');
  const ok = (auditEvent.result || 'ok') === 'ok';
  $('#drawer-badge').textContent = ok ? 'succeeded' : 'failed';
  $('#drawer-badge').className = `pill ${ok ? 'pill-ok' : 'pill-err'}`;
  $('#drawer-title').textContent = auditLabel(auditEvent);
  const rows = detailRows(auditEvent.detail);
  $('#drawer-body').innerHTML = `
    <dl class="kv">
      <dt>Time</dt><dd>${when(auditEvent.created_at)}</dd>
      <dt>Event</dt><dd><strong>${esc(auditLabel(auditEvent))}</strong><div class="config-sub mono">${esc(auditEvent.action)}</div></dd>
      <dt>Result</dt><dd>${pill(ok ? 'succeeded' : 'failed')}</dd>
      <dt>Actor</dt><dd>${auditEvent.actor ? `<span class="mono">${esc(auditEvent.actor)}</span>` : 'System'}</dd>
      <dt>Target</dt><dd>${auditEvent.target ? `<span class="mono">${esc(auditEvent.target)}</span>` : '—'}</dd>
      ${auditEvent.correlation_id ? `<dt>Correlation</dt><dd class="mono">${esc(auditEvent.correlation_id)}</dd>` : ''}
    </dl>
    <h4>What was recorded</h4>
    ${rows.length ? `<dl class="kv">${rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd class="audit-value">${esc(v)}</dd>`).join('')}</dl>` : '<p class="muted small">This event carries no additional details.</p>'}
    <details class="audit-raw"><summary>Raw event (redacted by the controller)</summary><pre class="log-data">${esc(JSON.stringify(auditEvent, null, 2))}</pre></details>
  `;
  drawer.hidden = false;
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
            <span class="forecast-badge" title="Bug fixes, minor patches, backwards-compatible"><span class="dot dot-ok"></span> Patch: <strong>${esc(nextVers.patch || '—')}</strong></span>
            <span class="forecast-badge" title="New backwards-compatible feature"><span class="dot dot-accent"></span> Minor: <strong>${esc(nextVers.minor || '—')}</strong></span>
            <span class="forecast-badge" title="Breaking changes, major architectural upgrade"><span class="dot dot-warn"></span> Major: <strong>${esc(nextVers.major || '—')}</strong></span>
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
              ${idx < stages.length - 1 ? `<span class="pipeline-arrow">${icon('chevron-right')}</span>` : ''}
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

function refreshSsoLoginButton() {
  const wrap = $('#sso-login-wrap');
  const btn = $('#sso-login-btn');
  const hint = $('#sso-login-hint');
  if (!wrap || !btn) return;
  wrap.hidden = false;
  api('/api/auth/sso/status').then((sso) => {
    const provider = (sso && sso.provider_name) || 'Microsoft Entra ID';
    btn.textContent = `Sign in with ${provider}`;
    if (sso && sso.enabled) {
      btn.setAttribute('aria-disabled', 'false');
      btn.style.opacity = '';
      if (hint) hint.hidden = true;
    } else {
      btn.setAttribute('aria-disabled', 'true');
      btn.style.opacity = '0.65';
      if (hint) {
        hint.textContent = 'SSO is not enabled yet. Sign in as admin to configure it under Configuration → Platform.';
        hint.hidden = false;
      }
    }
  }).catch(() => {});
}

function showLoginView(msg = '') {
  hideBootScreen();
  if (window._platformRefreshTimer) {
    clearInterval(window._platformRefreshTimer);
    window._platformRefreshTimer = null;
  }
  document.querySelectorAll('.modal, .drawer').forEach((el) => { el.hidden = true; });
  document.querySelectorAll('input[type="password"], [data-secret]').forEach((input) => { input.value = ''; });
  $('#main').innerHTML = '';
  $('#app-view').hidden = true;
  $('#login-view').hidden = false;
  refreshSsoLoginButton();
  if (msg) {
    const lMsg = $('#login-msg');
    lMsg.className = 'msg err';
    lMsg.textContent = msg;
    lMsg.style.display = 'block';
  }
}

function summarizeHealth(status) {
  const db = status.database || {};
  const services = [
    ['GitHub App', status.github_app && status.github_app.connected, status.github_app && status.github_app.error],
    ['PostgreSQL', db.connected && db.migrated !== false, db.migrated === false
      ? `Schema v${db.schema_version}, but this version needs v${db.expected_schema_version}. A database migration did not apply; check the controller log.`
      : (db.schema_version != null ? `Schema v${db.schema_version}` : '')],
    ['Docker', status.docker && status.docker.available, status.docker && status.docker.available ? 'Socket reachable' : 'The Docker socket is not reachable'],
    ['Runner configuration', status.config && status.config.loaded, status.config && status.config.error],
  ];
  const down = services.filter(([, ok]) => !ok).map(([name]) => name);
  if (down.length) return { state: 'err', text: 'Degraded', detail: `Unavailable: ${down.join(', ')}. Runners may not start until this is fixed.`, services };
  if (status.provisioning_paused) return { state: 'warn', text: 'Paused', detail: 'Every service is reachable, but provisioning is paused.', services };
  return { state: 'ok', text: 'Operational', detail: 'Every service is reachable and provisioning is active.', services };
}

async function refreshHealthIndicator() {
  const box = $('#system-status-indicator');
  if (!box) return;
  let health = { state: 'err', text: 'Unreachable', detail: 'The controller did not answer.' };
  try {
    const status = await api('/api/status');
    health = summarizeHealth(status);
    $('#version').textContent = status.version || '';
  } catch (err) {
    health.detail = err.message;
  }
  $('#system-status-label').textContent = health.text;
  box.title = health.detail;
  ['ok', 'warn', 'err'].forEach((k) => box.classList.toggle(k, k === health.state));
  $('#system-status-dot').className = `status-pulse-dot ${health.state === 'ok' ? '' : health.state}`.trim();
}

function hideBootScreen() {
  const boot = $('#boot-screen');
  if (boot) boot.hidden = true;
}

function applyRole(role) {
  currentUserRole = role || 'read';
  $('#current-user-name').textContent = currentUser;
  $('#current-user-name').title = currentUser;
  $('#current-user-role').textContent = currentUserRole.toUpperCase();
  $$('#tabs button').forEach((btn) => {
    const view = btn.dataset.view;
    btn.hidden = (view === 'users' && currentUserRole !== 'admin') || (view === 'audit' && !['admin', 'audit'].includes(currentUserRole));
  });
}

function showAppView() {
  hideBootScreen();
  $('#login-view').hidden = true;
  $('#app-view').hidden = false;
  applyRole(currentUserRole);
  initTheme();
  render(currentView);
  refreshHealthIndicator();
  api('/api/auth/session').then((s) => {
    if (!s) return;
    if (s.role && s.role !== currentUserRole) {
      applyRole(s.role);
      render(currentView);
    }
    const ends = s.expires_at ? new Date(s.expires_at) : null;
    $('#session-expiry-text').textContent = ends && !Number.isNaN(ends.getTime()) ? `Session ends ${ends.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}` : '';
    if (s.force_reset) promptForcedPasswordChange();
  }).catch(() => {});

  // Background live refresh interval (30s) for live operational views (releases, runners, dashboard)
  if (!window._platformRefreshTimer) {
    window._platformRefreshTimer = setInterval(() => {
      // Do not auto-refresh if user paused it, document is hidden, a drawer/modal is open, or an input element has focus or uncommitted values
      if (!autoRefreshActive) return;
      const drawerOpen = !$('#drawer').hidden;
      const modalOpen = Array.from(document.querySelectorAll('.modal')).some(m => !m.hidden);
      const isInputFocused = document.activeElement && ['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement.tagName);
      if (!document.hidden && !drawerOpen && !modalOpen && !isInputFocused && ['releases', 'runners', 'dashboard'].includes(currentView)) {
        render(currentView, { silent: true });
      }
      if (!document.hidden) refreshHealthIndicator();
    }, 30000);
  }
}

function promptForcedPasswordChange() {
  $('#change-pwd-title').textContent = 'Choose a new password';
  $('#change-pwd-desc').textContent = 'Your password was set or reset by an administrator. Choose a new one to continue. This step cannot be skipped.';
  $('#current-pwd-group').hidden = false;
  $('#change-pwd-cancel').hidden = true;
  $('#change-pwd-close').hidden = true;
  $('#change-pwd-msg').style.display = 'none';
  $('#change-pwd-modal').hidden = false;
}

// --- Guided flows and confirmation ----------------------------------------

const guided = {
  profile: { modal: '#profile-modal', form: '#profile-modal-form', steps: '#profile-modal-steps', desc: '#profile-modal-step-desc', msg: '#profile-modal-msg', keys: [], index: 0 },
  credential: { modal: '#credential-modal', form: '#credential-modal-form', steps: '#credential-modal-steps', desc: '#credential-modal-step-desc', msg: '#credential-modal-msg', keys: [], index: 0 },
};

function guidedPane(kind, key) {
  return $(guided[kind].form).querySelector(`.guided-pane[data-step="${key}"]`);
}

function guidedRender(kind) {
  const g = guided[kind];
  const form = $(g.form);
  const key = g.keys[g.index];
  form.querySelectorAll('.guided-pane').forEach((pane) => { pane.hidden = pane.dataset.step !== key; });
  $(g.steps).innerHTML = g.keys.map((k, i) => {
    const pane = guidedPane(kind, k);
    const state = i < g.index ? 'done' : (i === g.index ? 'current' : '');
    return `<li class="${state}" ${i === g.index ? 'aria-current="step"' : ''}><span class="guided-step-dot">${i < g.index ? icon('check') : i + 1}</span><span>${esc(pane.dataset.title)}</span></li>`;
  }).join('');
  $(g.desc).textContent = guidedPane(kind, key).dataset.desc || '';
  const last = g.index === g.keys.length - 1;
  form.querySelector('[data-guided-back]').hidden = g.index === 0;
  form.querySelector('[data-guided-next]').hidden = last;
  form.querySelector('button[type="submit"]').hidden = !last;
  const msg = $(g.msg);
  msg.textContent = '';
  msg.style.display = 'none';
  if (guidedHooks[kind].enter[key]) guidedHooks[kind].enter[key]();
  const first = guidedPane(kind, key).querySelector('input:not([type=hidden]):not([type=radio]):not([type=checkbox]), select, textarea');
  if (first && !first.disabled && first.offsetParent !== null && !first.readOnly) first.focus();
}

function guidedStart(kind, keys) {
  guided[kind].keys = keys;
  guided[kind].index = 0;
  guidedRender(kind);
}

function guidedError(kind, text) {
  const msg = $(guided[kind].msg);
  msg.className = 'msg err';
  msg.textContent = text;
  msg.style.display = 'block';
}

function guidedNext(kind) {
  const g = guided[kind];
  const problem = guidedHooks[kind].validate[g.keys[g.index]]?.();
  if (problem) return guidedError(kind, problem);
  if (g.index < g.keys.length - 1) {
    g.index += 1;
    guidedRender(kind);
  }
  return undefined;
}

function guidedBack(kind) {
  const g = guided[kind];
  if (g.index > 0) {
    g.index -= 1;
    guidedRender(kind);
  }
}

function guidedValidateAll(kind) {
  const g = guided[kind];
  for (let i = 0; i < g.keys.length; i += 1) {
    const problem = guidedHooks[kind].validate[g.keys[i]]?.();
    if (problem) {
      g.index = i;
      guidedRender(kind);
      guidedError(kind, problem);
      return false;
    }
  }
  return true;
}

let confirmSettle = null;

function settleConfirm(result) {
  if (!confirmSettle) return;
  const settle = confirmSettle;
  confirmSettle = null;
  settle(result);
}

function confirmAction({ title, body, consequences = [], confirmLabel = 'Confirm', danger = false }) {
  settleConfirm(false);
  $('#confirm-title').textContent = title;
  $('#confirm-body').innerHTML = `<p>${esc(body)}</p>${consequences.length ? `<ul class="confirm-list">${consequences.map((c) => `<li>${esc(c)}</li>`).join('')}</ul>` : ''}`;
  const ok = $('#confirm-ok');
  ok.textContent = confirmLabel;
  ok.className = danger ? 'danger' : 'primary';
  $('#confirm-modal').hidden = false;
  ok.focus();
  return new Promise((resolve) => { confirmSettle = resolve; });
}

// --- Profile and credential editors ---------------------------------------

function toast(message, tone = 'ok') {
  let host = $('#toast-host');
  if (!host) {
    host = document.createElement('div');
    host.id = 'toast-host';
    host.setAttribute('role', 'status');
    host.setAttribute('aria-live', 'polite');
    document.body.appendChild(host);
  }
  const el = document.createElement('div');
  el.className = `toast toast-${tone}`;
  el.textContent = message;
  host.appendChild(el);
  setTimeout(() => el.remove(), tone === 'err' ? 8000 : 4500);
}

const splitList = (raw) => String(raw || '').split(',').map((v) => v.trim()).filter(Boolean);

function credentialPickRows(container, selected) {
  const known = configData.credentials.map((c) => ({ name: c.name, ready: c.available, detail: c.availability_status }));
  const referenced = [...selected.required, ...selected.optional].filter((n) => !known.some((k) => k.name === n));
  const rows = [...known, ...referenced.map((n) => ({ name: n, ready: false, detail: 'not configured' }))];
  container.innerHTML = rows.length ? rows.map((r) => {
    const value = selected.required.includes(r.name) ? 'required' : (selected.optional.includes(r.name) ? 'optional' : '');
    return `
      <label class="cred-pick-row">
        <span class="cred-pick-name"><span class="mono">${esc(r.name)}</span> ${r.ready ? pill('available') : `<span class="pill pill-warn">${esc(r.detail || 'unavailable')}</span>`}</span>
        <select data-cred-pick="${esc(r.name)}" aria-label="Use ${esc(r.name)}">
          <option value="" ${value === '' ? 'selected' : ''}>Not used</option>
          <option value="required" ${value === 'required' ? 'selected' : ''}>Required</option>
          <option value="optional" ${value === 'optional' ? 'selected' : ''}>Optional</option>
        </select>
      </label>`;
  }).join('') : '<p class="muted small">No credentials are configured yet. Add credentials on the Credentials tab and attach them here later.</p>';
}

function collectCredentialPicks(container) {
  const picks = { required: [], optional: [] };
  container.querySelectorAll('select[data-cred-pick]').forEach((sel) => {
    if (sel.value === 'required') picks.required.push(sel.dataset.credPick);
    if (sel.value === 'optional') picks.optional.push(sel.dataset.credPick);
  });
  return picks;
}

let profileEditing = null;

function openProfileEditor(profile) {
  profileEditing = profile;
  const form = $('#profile-modal-form');
  form.reset();
  $('#profile-modal-title').textContent = profile ? `Edit profile ${profile.name}` : 'Add runner profile';
  $('#prof-modal-name').value = profile ? profile.name : '';
  $('#prof-modal-name').readOnly = Boolean(profile);
  $('#prof-modal-tags').value = profile ? (profile.runner_tags || []).join(', ') : '';
  $('#prof-modal-group').value = profile ? (profile.runner_group || configDefaultGroup) : configDefaultGroup;
  $('#prof-modal-image').value = profile ? (profile.image || '') : configDefaultImage;
  $('#prof-modal-cpu').value = profile ? (profile.cpu_limit || 1) : 1;
  $('#prof-modal-mem').value = profile ? (profile.memory_limit || '2g') : '2g';
  $('#prof-modal-pids').value = profile && profile.pids_limit != null ? profile.pids_limit : '';
  $('#prof-modal-active').checked = profile ? profile.is_active !== false : true;
  $('#prof-modal-docker').checked = Boolean(profile && profile.docker_socket);
  $('#prof-modal-token').checked = Boolean(profile && profile.app_token);
  $('#prof-groups-list').innerHTML = configData.groups.map((g) => `<option value="${esc(g.name)}"></option>`).join('');
  credentialPickRows($('#prof-cred-list'), { required: profile ? (profile.required_credentials || []) : [], optional: profile ? (profile.optional_credentials || []) : [] });
  guidedStart('profile', ['identity', 'routing', 'runtime', 'resources', 'credentials', 'review']);
  $('#profile-modal').hidden = false;
}

function profileFormValues() {
  const picks = collectCredentialPicks($('#prof-cred-list'));
  const pids = parseInt($('#prof-modal-pids').value, 10);
  return {
    name: $('#prof-modal-name').value.trim(),
    runner_tags: splitList($('#prof-modal-tags').value),
    runner_group: $('#prof-modal-group').value.trim(),
    image: $('#prof-modal-image').value.trim(),
    cpu_limit: parseFloat($('#prof-modal-cpu').value),
    memory_limit: $('#prof-modal-mem').value.trim(),
    pids_limit: Number.isFinite(pids) ? pids : (profileEditing && profileEditing.pids_limit != null ? profileEditing.pids_limit : undefined),
    required_credentials: picks.required,
    optional_credentials: picks.optional,
    is_active: $('#prof-modal-active').checked,
    docker_socket: $('#prof-modal-docker').checked,
    app_token: $('#prof-modal-token').checked,
  };
}

function elevatedAccess(p) {
  const granted = [p.docker_socket ? 'Host Docker' : '', p.app_token ? 'Controller GitHub token' : ''].filter(Boolean);
  return granted.length ? `<span class="pill pill-warn">${esc(granted.join(' and '))}</span>` : '<span class="muted">None</span>';
}

function renderKeyValueRows(rows) {
  return `<dl class="kv">${rows.map(([k, v]) => `<dt>${esc(k)}</dt><dd>${v}</dd>`).join('')}</dl>`;
}

const guidedHooks = {
  profile: {
    validate: {
      identity: () => (!/^[A-Za-z0-9_-]+$/.test($('#prof-modal-name').value.trim()) ? 'Enter a profile name using letters, numbers, hyphens or underscores.' : ''),
      routing: () => {
        if (!splitList($('#prof-modal-tags').value).length) return 'Add at least one capability tag so jobs can be routed to this profile.';
        return $('#prof-modal-group').value.trim() ? '' : 'Choose the runner group this profile registers runners into.';
      },
      runtime: () => ($('#prof-modal-image').value.trim() ? '' : 'Enter the container image runners start from.'),
      resources: () => {
        const cpu = parseFloat($('#prof-modal-cpu').value);
        if (!(cpu >= 0.25 && cpu <= 32)) return 'CPU must be between 0.25 and 32 cores.';
        if (!/^[0-9]+[mMgG]$/.test($('#prof-modal-mem').value.trim())) return 'Memory must be a number followed by m or g, for example 2g.';
        const pids = $('#prof-modal-pids').value.trim();
        return pids && !(parseInt(pids, 10) >= 16) ? 'The process limit must be 16 or more, or left empty.' : '';
      },
    },
    enter: {
      review: () => {
        const v = profileFormValues();
        const missing = v.required_credentials.filter((n) => !configData.credentials.some((c) => c.name === n && c.available));
        const clash = configData.profiles.filter((p) => p.name !== v.name && (p.runner_tags || []).some((t) => v.runner_tags.includes(t))).map((p) => p.name);
        $('#prof-review').innerHTML = `
          ${renderKeyValueRows([
            ['Name', `<strong class="mono">${esc(v.name)}</strong> ${v.is_active ? pill('active') : pill('disabled')}`],
            ['Routes jobs tagged', tagChips(v.runner_tags, 8)],
            ['Runner group', `<span class="mono">${esc(v.runner_group)}</span>`],
            ['Image', `<span class="mono">${esc(v.image)}</span>`],
            ['Resources', `${esc(v.cpu_limit)} CPU, ${esc(v.memory_limit)} memory${v.pids_limit != null ? `, ${esc(v.pids_limit)} processes` : ''}`],
            ['Elevated access', elevatedAccess(v)],
            ['Required credentials', v.required_credentials.length ? v.required_credentials.map((n) => `<span class="tag-pill">${esc(n)}</span>`).join(' ') : '<span class="muted">None</span>'],
            ['Optional credentials', v.optional_credentials.length ? v.optional_credentials.map((n) => `<span class="tag-pill">${esc(n)}</span>`).join(' ') : '<span class="muted">None</span>'],
          ])}
          ${v.docker_socket ? '<p class="guided-warning">Host Docker access lets any job on this profile start containers on the runtime host, which is equivalent to administrator access to that host. Grant it only to profiles that build images.</p>' : ''}
          ${v.app_token ? '<p class="guided-warning">The controller GitHub token lets any job on this profile act with the GitHub App rights across every repository the App is installed on. Prefer passing the workflow token in the job instead.</p>' : ''}
          ${missing.length ? `<p class="guided-warning">Required credentials not available on the controller: ${missing.map((n) => `<span class="mono">${esc(n)}</span>`).join(', ')}. Jobs routed to this profile cannot start until they are added.</p>` : ''}
          ${clash.length ? `<p class="guided-warning">Some of these tags are also used by ${clash.map((n) => `<span class="mono">${esc(n)}</span>`).join(', ')}. A job carrying a shared tag can match more than one profile.</p>` : ''}
        `;
      },
    },
  },
  credential: {
    validate: {
      source: () => (credInputMode ? '' : 'Choose how the credential is provided.'),
      content: () => {
        if (credInputMode === 'upload') return selectedCredContent ? '' : 'Choose a file to upload.';
        if (credInputMode === 'paste') return $('#cred-modal-paste-content').value.trim() ? '' : 'Paste the credential text.';
        return $('#cred-modal-source-path').value.trim() ? '' : 'Enter the path on the controller host.';
      },
      destination: () => {
        if (!/^[A-Za-z0-9_-]+$/.test($('#cred-modal-name').value.trim())) return 'Enter a credential name using letters, numbers, hyphens or underscores.';
        return $('#cred-modal-target').value.trim().startsWith('/') ? '' : 'The mount path must be an absolute path starting with /.';
      },
      usage: () => {
        const bad = envRowValues().find(([k]) => k && !/^[A-Za-z_][A-Za-z0-9_]*$/.test(k));
        return bad ? `"${bad[0]}" is not a valid environment variable name.` : '';
      },
    },
    enter: {
      content: () => {
        $('#cred-modal-upload-section').hidden = credInputMode !== 'upload';
        $('#cred-modal-paste-section').hidden = credInputMode !== 'paste';
        $('#cred-modal-path-section').hidden = credInputMode !== 'path';
      },
      review: () => {
        const v = credentialFormValues();
        const src = credentialEditing.mode === 'edit'
          ? (credentialEditing.cred.has_content ? 'Stored secret kept as it is' : `Host path ${esc(credentialEditing.cred.source || '')}`)
          : ({ upload: `Uploaded file <span class="mono">${esc(selectedCredFileName || '')}</span>`, paste: `Pasted text (${$('#cred-modal-paste-content').value.length} characters, hidden)`, path: `Host path <span class="mono">${esc($('#cred-modal-source-path').value.trim())}</span>` }[credInputMode] || '—');
        const picks = collectCredentialPicks($('#cred-profile-rows'));
        $('#cred-review').innerHTML = renderKeyValueRows([
          ['Name', `<strong class="mono">${esc(v.name)}</strong>`],
          ['Source', src],
          ['Mounted at', `<span class="mono">${esc(v.target)}</span>, ${v.mode === 'rw' ? 'read and write' : 'read-only'}`],
          ['Environment variables', Object.keys(v.env).length ? Object.entries(v.env).map(([k, val]) => `<span class="mono">${esc(k)}=${esc(val)}</span>`).join('<br>') : '<span class="muted">None</span>'],
          ['Profiles', picks.required.length || picks.optional.length ? [...picks.required.map((n) => `${esc(n)} (required)`), ...picks.optional.map((n) => `${esc(n)} (optional)`)].join(', ') : '<span class="muted">None. Attach it to a profile later.</span>'],
        ]) + (credentialEditing.mode === 'replace' ? '<p class="guided-warning">The current secret is overwritten and cannot be recovered.</p>' : '');
      },
    },
  },
};

let credentialEditing = { mode: 'create', cred: null };

function envRowValues() {
  return Array.from($('#cred-env-rows').querySelectorAll('.kv-row')).map((row) => [row.querySelector('.kv-key').value.trim(), row.querySelector('.kv-val').value]);
}

function addEnvRow(key = '', value = '') {
  const row = document.createElement('div');
  row.className = 'kv-row';
  row.innerHTML = `<input class="kv-key" placeholder="NAME" aria-label="Variable name" value="${esc(key)}" autocomplete="off"><input class="kv-val" placeholder="value" aria-label="Variable value" value="${esc(value)}" autocomplete="off"><button type="button" class="ghost btn-xs env-row-remove" aria-label="Remove variable">${icon('x')}</button>`;
  $('#cred-env-rows').appendChild(row);
}

function credentialFormValues() {
  const env = {};
  envRowValues().forEach(([k, v]) => { if (k) env[k] = v; });
  return { name: $('#cred-modal-name').value.trim(), target: $('#cred-modal-target').value.trim(), mode: $('#cred-modal-mode').value, env };
}

function openCredentialEditor(mode, cred) {
  credentialEditing = { mode, cred };
  $('#credential-modal-form').reset();
  selectedCredContent = null;
  selectedCredFileName = null;
  selectedCredFileType = null;
  credInputMode = null;
  ['upload', 'paste', 'path'].forEach((m) => {
    const card = $(`#card-mode-${m}`);
    if (card) card.classList.remove('active');
    $(`#cred-modal-mode-${m}`).checked = false;
  });
  $('#cred-file-preview-card').hidden = true;
  $('#cred-dropzone').hidden = false;
  $('#cred-modal-file-status').textContent = '';
  $('#cred-modal-path-status').textContent = '';
  $('#cred-env-rows').innerHTML = '';
  const titleName = cred ? cred.name : '';
  $('#cred-modal-title').textContent = { create: 'Add credential', edit: `Edit credential ${titleName}`, replace: `Replace credential ${titleName}` }[mode];
  $('#cred-modal-name').value = titleName;
  $('#cred-modal-name').readOnly = Boolean(cred);
  $('#cred-modal-target').value = cred ? cred.target : '';
  $('#cred-modal-mode').value = cred ? (cred.mode || 'ro') : 'ro';
  Object.entries(cred ? (cred.env || {}) : {}).forEach(([k, v]) => addEnvRow(k, v));
  const picks = { required: [], optional: [] };
  configData.profiles.forEach((p) => {
    if ((p.required_credentials || []).includes(titleName)) picks.required.push(p.name);
    if ((p.optional_credentials || []).includes(titleName)) picks.optional.push(p.name);
  });
  const rows = $('#cred-profile-rows');
  rows.innerHTML = configData.profiles.length ? configData.profiles.map((p) => {
    const value = picks.required.includes(p.name) ? 'required' : (picks.optional.includes(p.name) ? 'optional' : '');
    return `<label class="cred-pick-row"><span class="cred-pick-name"><span class="mono">${esc(p.name)}</span></span><select data-cred-pick="${esc(p.name)}" aria-label="Use in ${esc(p.name)}"><option value="" ${value === '' ? 'selected' : ''}>Not used</option><option value="required" ${value === 'required' ? 'selected' : ''}>Required</option><option value="optional" ${value === 'optional' ? 'selected' : ''}>Optional</option></select></label>`;
  }).join('') : '<p class="muted small">No profiles exist yet. Add a profile, then attach this credential to it.</p>';
  credentialEditing.originalPicks = picks;
  $('#cred-keep-note').hidden = mode !== 'replace';
  const keys = { create: ['source', 'content', 'destination', 'usage', 'review'], edit: ['destination', 'usage', 'review'], replace: ['source', 'content', 'review'] }[mode];
  guidedStart('credential', keys);
  $('#credential-modal').hidden = false;
}

async function saveCredential() {
  const v = credentialFormValues();
  const { mode, cred } = credentialEditing;
  const payload = { name: v.name, target: v.target, mode: v.mode, env: v.env, is_active: mode === 'edit' ? cred.is_active !== false : true };
  if (mode === 'edit') {
    if (!cred.has_content) payload.source = cred.source;
  } else if (credInputMode === 'upload') {
    payload.content = selectedCredContent;
    payload.file_name = selectedCredFileName;
    payload.file_type = selectedCredFileType;
  } else if (credInputMode === 'paste') {
    payload.content = $('#cred-modal-paste-content').value;
  } else {
    payload.source = $('#cred-modal-source-path').value.trim();
    payload.clear_content = true;
  }
  await api('/api/credentials', { method: 'PUT', body: JSON.stringify(payload) });

  const picks = collectCredentialPicks($('#cred-profile-rows'));
  const original = credentialEditing.originalPicks || { required: [], optional: [] };
  const failures = [];
  for (const p of configData.profiles) {
    const wasRequired = original.required.includes(p.name);
    const wasOptional = original.optional.includes(p.name);
    const nowRequired = picks.required.includes(p.name);
    const nowOptional = picks.optional.includes(p.name);
    if (wasRequired === nowRequired && wasOptional === nowOptional) continue;
    const drop = (list) => (list || []).filter((n) => n !== v.name);
    const body = {
      name: p.name, runner_group: p.runner_group, runner_tags: p.runner_tags, image: p.image, cpu_limit: p.cpu_limit,
      memory_limit: p.memory_limit, pids_limit: p.pids_limit, is_active: p.is_active !== false,
      docker_socket: p.docker_socket === true, app_token: p.app_token === true,
      required_credentials: nowRequired ? [...drop(p.required_credentials), v.name] : drop(p.required_credentials),
      optional_credentials: nowOptional ? [...drop(p.optional_credentials), v.name] : drop(p.optional_credentials),
    };
    try {
      await api('/api/profiles', { method: 'PUT', body: JSON.stringify(body) });
    } catch (err) {
      failures.push(`${p.name}: ${err.message}`);
    }
  }
  selectedCredContent = null;
  selectedCredFileName = null;
  selectedCredFileType = null;
  $('#cred-modal-paste-content').value = '';
  $('#cred-modal-file-input').value = '';
  return failures;
}

function openProfileDrawer(name) {
  const p = configData.profiles.find((x) => x.name === name);
  if (!p) return;
  const isAdmin = currentUserRole === 'admin';
  const missing = profileMissingCredentials(p);
  const credLine = (n, kind) => {
    const c = configData.credentials.find((x) => x.name === n);
    return `<div class="drawer-line"><span class="mono">${esc(n)}</span> <span class="muted small">${kind}</span> ${c ? (c.available ? pill('available') : `<span class="pill pill-warn">${esc(c.availability_status || 'unavailable')}</span>`) : '<span class="pill pill-warn">not configured</span>'}</div>`;
  };
  $('#drawer-badge').textContent = p.is_active === false ? 'disabled' : 'active';
  $('#drawer-badge').className = `pill ${p.is_active === false ? 'pill-unknown' : 'pill-ok'}`;
  $('#drawer-title').textContent = `Profile ${p.name}`;
  $('#drawer-body').innerHTML = `
    <section class="drawer-section"><h4>Routing</h4>
      ${renderKeyValueRows([['Capability tags', tagChips(p.runner_tags, 20)], ['Runner group', `<span class="mono">${esc(p.runner_group || configDefaultGroup || '—')}</span>`]])}
    </section>
    <section class="drawer-section"><h4>Runtime</h4>
      ${renderKeyValueRows([['Image', `<span class="mono">${esc(p.image)}</span>`], ['Elevated access', elevatedAccess(p)]])}
    </section>
    <section class="drawer-section"><h4>Resources</h4>
      ${renderKeyValueRows([['CPU', `${esc(p.cpu_limit)} cores`], ['Memory', esc(p.memory_limit)], ['Processes', p.pids_limit != null ? esc(p.pids_limit) : 'Platform default']])}
    </section>
    <section class="drawer-section"><h4>Credentials</h4>
      ${(p.required_credentials || []).map((n) => credLine(n, 'required')).join('') + (p.optional_credentials || []).map((n) => credLine(n, 'optional')).join('') || '<p class="muted small">No credentials are mounted for this profile.</p>'}
      ${missing.length ? `<p class="guided-warning">Required credentials that are not available: ${missing.map((n) => `<span class="mono">${esc(n)}</span>`).join(', ')}. Jobs routed to this profile cannot start.</p>` : ''}
    </section>
    ${isAdmin ? `<div class="drawer-actions">
      <button type="button" class="primary btn-sm" data-profile-edit="${esc(p.name)}">${icon('edit')}<span>Edit</span></button>
      <button type="button" class="ghost btn-sm" data-profile-toggle="${esc(p.name)}">${p.is_active === false ? 'Enable' : 'Disable'}</button>
      <button type="button" class="danger btn-sm" data-profile-delete="${esc(p.name)}">${icon('trash')}<span>Delete</span></button>
    </div>` : ''}
  `;
  $('#drawer').hidden = false;
}

async function validateCredential(name) {
  const c = configData.credentials.find((x) => x.name === name);
  if (!c) return;
  const cell = document.querySelector(`[data-cred-ready="${CSS.escape(name)}"]`);
  const show = (tone, text) => {
    if (cell) cell.innerHTML = `${pill(tone === 'ok' ? 'available' : (tone === 'warn' ? 'inaccessible' : 'missing'))}<div class="config-sub">${esc(text)}</div>`;
    toast(`${name}: ${text}`, tone === 'ok' ? 'ok' : 'err');
  };
  if (c.has_content) return show('ok', 'stored by the controller and copied into each runner when it starts. Its contents are never shown.');
  if (cell) cell.innerHTML = '<span class="muted small">Checking…</span>';
  try {
    const res = await api('/api/credentials/validate-path', { method: 'POST', body: JSON.stringify({ source: c.source }) });
    if (res.valid && res.exists) return show('ok', res.message || 'the path exists and is readable.');
    if (res.exists && res.readable === false) return show('warn', res.error || 'the path exists but is not readable by the controller.');
    return show('err', res.error || res.message || 'the path does not exist on the controller host.');
  } catch (err) {
    return show('err', err.message || 'validation failed.');
  }
}

// --- Overlay lifecycle ----------------------------------------------------
// Every modal and drawer closes the same way: its close/cancel control, Escape,
// or a page change. Only the forced password change (no Cancel button) stays.

function isPersistentOverlay(el) {
  return el.id === 'change-pwd-modal' && $('#change-pwd-cancel').hidden;
}

function closeOverlay(el) {
  if (!el || el.hidden || isPersistentOverlay(el)) return false;
  if (el.id === 'confirm-modal') { el.hidden = true; settleConfirm(false); return true; }
  if (el.id === 'app-wizard-modal') closeAppWizard();
  else if (el.id === 'stepper-modal') closeDeploymentStepper({ refresh: false });
  else if (el.id === 'command-palette-modal') closeCommandPalette();
  else el.hidden = true;
  el.querySelectorAll('input[type="password"], [data-secret]').forEach((input) => { input.value = ''; });
  if (el.id === 'credential-modal') {
    selectedCredContent = null;
    selectedCredFileName = null;
    selectedCredFileType = null;
    $('#cred-modal-paste-content').value = '';
    $('#cred-modal-file-input').value = '';
  }
  const msg = el.querySelector('.msg');
  if (msg) { msg.textContent = ''; msg.style.display = 'none'; }
  return true;
}

function visibleOverlays() {
  return Array.from(document.querySelectorAll('.modal:not([hidden]), .drawer:not([hidden])'));
}

function closeTransientOverlays() {
  visibleOverlays().forEach(closeOverlay);
}

function closeTopOverlay() {
  const open = visibleOverlays().filter((el) => !isPersistentOverlay(el));
  const modals = open.filter((el) => el.classList.contains('modal'));
  return closeOverlay((modals.length ? modals : open).pop());
}

const overlayReturnFocus = new WeakMap();

function initOverlayFocus() {
  new MutationObserver((records) => {
    records.forEach((rec) => {
      const el = rec.target;
      if (!el.matches || !el.matches('.modal, .drawer')) return;
      if (!el.hidden) {
        if (overlayReturnFocus.has(el)) return;
        const from = document.activeElement;
        overlayReturnFocus.set(el, from && !el.contains(from) && from !== document.body ? from : null);
        const target = el.querySelector('input:not([type="hidden"]):not([disabled]), select:not([disabled]), textarea:not([disabled]), button:not([disabled]):not(.icon-btn-close)') || el.querySelector('.icon-btn-close, button');
        if (target) target.focus();
      } else if (overlayReturnFocus.has(el)) {
        const back = overlayReturnFocus.get(el);
        overlayReturnFocus.delete(el);
        if (back && back.isConnected) back.focus();
      }
    });
  }).observe(document.body, { subtree: true, attributes: true, attributeFilter: ['hidden'] });
}

function initDialogSemantics() {
  document.querySelectorAll('.modal, .drawer').forEach((el, index) => {
    const heading = el.querySelector('h3, h2, #drawer-title');
    el.setAttribute('role', 'dialog');
    if (el.classList.contains('modal')) el.setAttribute('aria-modal', 'true');
    if (!heading) {
      el.setAttribute('aria-label', 'Search and commands');
      return;
    }
    if (!heading.id) heading.id = `${el.id || `overlay-${index}`}-heading`;
    el.setAttribute('aria-labelledby', heading.id);
  });
  const status = $('#system-status-indicator');
  status.setAttribute('role', 'button');
  status.tabIndex = 0;
}

function trapFocus(event) {
  const modal = visibleOverlays().filter((el) => el.classList.contains('modal')).pop();
  if (!modal) return;
  const items = Array.from(modal.querySelectorAll('a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])'))
    .filter((node) => node.offsetParent !== null);
  if (!items.length) return;
  const first = items[0];
  const last = items[items.length - 1];
  if (!modal.contains(document.activeElement) || (!event.shiftKey && document.activeElement === last)) {
    event.preventDefault();
    first.focus();
  } else if (event.shiftKey && document.activeElement === first) {
    event.preventDefault();
    last.focus();
  }
}

// --- Event Handlers -------------------------------------------------------

document.addEventListener('DOMContentLoaded', async () => {
  initStoredSession();
  initTheme();
  initOverlayFocus();
  initDialogSemantics();

  refreshSsoLoginButton();
  const ssoBtn = $('#sso-login-btn');
  if (ssoBtn) {
    ssoBtn.addEventListener('click', (e) => {
      if (ssoBtn.getAttribute('aria-disabled') === 'true') {
        e.preventDefault();
        const loginMsg = $('#login-msg');
        if (loginMsg) {
          loginMsg.textContent = 'SSO is not enabled yet. Sign in as admin and configure SSO under Configuration → Platform.';
          loginMsg.className = 'msg err';
          loginMsg.style.display = 'block';
        }
      }
    });
  }
  const ssoErr = new URLSearchParams(window.location.search).get('sso_error');
  if (ssoErr) {
    const loginMsg = $('#login-msg');
    if (loginMsg) {
      loginMsg.textContent = `SSO sign-in failed: ${ssoErr}`;
      loginMsg.className = 'msg err';
    }
  }

  $('#tabs').addEventListener('click', (e) => {
    const btn = e.target.closest('button[data-view]');
    if (btn) {
      if (btn.dataset.view === 'applications') {
        appsView.open = null;
        appsView.detail = null;
      }
      render(btn.dataset.view);
    }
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
      autoRefreshBtn.innerHTML = icon(autoRefreshActive ? 'pause' : 'play');
      autoRefreshBtn.title = autoRefreshActive ? 'Pause live refresh' : 'Resume live refresh';
      autoRefreshBtn.setAttribute('aria-label', autoRefreshBtn.title);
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
      $('#change-pwd-desc').textContent = 'Enter your current password and choose a new one. Closing this dialog changes nothing.';
      $('#current-pwd-group').hidden = false;
      $('#change-pwd-cancel').hidden = false;
      $('#change-pwd-close').hidden = false;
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
    api('/api/auth/logout', { method: 'POST' }).catch(() => {});
    setSession('');
    showLoginView('You have signed out successfully.');
  });

  // Check login state
  let bootError = '';
  try {
    const existing = await Promise.race([
      api('/api/auth/session'),
      new Promise((_, reject) => setTimeout(() => reject(new Error('The controller is taking too long to answer. Check your network or VPN connection, then reload.')), 8000)),
    ]);
    if (existing && existing.authenticated) setSession(true, existing.username, existing.role);
  } catch (err) {
    if (err.status !== 401) bootError = err.message;
  }
  if (!getToken()) {
    $('#signin-card').hidden = false;
    showLoginView(bootError);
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
    if (e.key === 'Escape' && closeTopOverlay()) e.preventDefault();
    if (e.key === 'Tab') trapFocus(e);
    if ((e.key === 'Enter' || e.key === ' ') && e.target.matches && e.target.matches('.clickable, #system-status-indicator')) {
      e.preventDefault();
      e.target.click();
    }
  });
});

// Click delegated handlers
document.addEventListener('click', async (event) => {
  const clicked = event.target.closest('button, a, [role="button"]') || event.target;
  const dismiss = event.target.closest('.icon-btn-close, [data-dismiss], .modal button[id$="-cancel"], .modal button[id$="-close"], .drawer button[id$="-close"]');
  if (dismiss) {
    const overlay = dismiss.closest('.modal, .drawer');
    if (overlay && closeOverlay(overlay)) return;
  }

  // Interactive docs and quick-jump redirections
  const refreshViewBtn = event.target.closest('[data-refresh-view]');
  if (refreshViewBtn) {
    render(refreshViewBtn.dataset.refreshView);
    return;
  }

  const docAnchor = event.target.closest('[data-doc-anchor]');
  if (docAnchor) {
    const target = document.getElementById(docAnchor.dataset.docAnchor);
    if (target) target.scrollIntoView({ behavior: 'smooth', block: 'start' });
    return;
  }

  const jumpBtn = event.target.closest('[data-jump]');
  if (jumpBtn) {
    const target = jumpBtn.dataset.jump;
    if (target === 'applications') {
      appsView.open = null;
      appsView.detail = null;
    }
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

  const releasesStatus = event.target.closest('[data-releases-status]');
  if (releasesStatus) {
    releasesView.status = releasesStatus.dataset.releasesStatus;
    $$('[data-releases-status]').forEach((btn) => {
      const on = btn.dataset.releasesStatus === releasesView.status;
      btn.classList.toggle('active', on);
      btn.setAttribute('aria-pressed', String(on));
    });
    refreshReleaseRows();
    return;
  }
  if (event.target.closest('[data-releases-clear]')) {
    releasesView.query = '';
    releasesView.status = 'all';
    render('releases');
    return;
  }
  const openApp = event.target.closest('[data-open-app]');
  if (openApp) {
    await openApplication(openApp.dataset.openApp, openApp.dataset.openTab || 'overview');
    return;
  }
  if (event.target.closest('[data-app-back]')) {
    appsView.open = null;
    appsView.detail = null;
    await render('applications');
    return;
  }
  const activityTab = event.target.closest('[data-activity-tab]');
  if (activityTab) {
    activityView.tab = activityTab.dataset.activityTab;
    render('activity', { silent: true });
    return;
  }
  const appTab = event.target.closest('[data-app-tab]');
  if (appTab) {
    appsView.tab = appTab.dataset.appTab;
    refreshAppDetail();
    return;
  }
  const deploymentBtn = event.target.closest('[data-deployment-id]');
  if (deploymentBtn) {
    await openDeploymentDrawer(deploymentBtn.dataset.deploymentId);
    return;
  }

  // Execution row click
  const execRow = event.target.closest('[data-execution]');
  if (execRow && !event.target.closest('button')) {
    openExecutionDrawer(execRow.dataset.execution);
    return;
  }

  // Audit row click
  const auditRow = event.target.closest('[data-audit-id]');
  if (auditRow) {
    const found = auditView.events.find((e) => String(e.id) === auditRow.dataset.auditId);
    if (found) openAuditDrawer(found);
    return;
  }
  if (event.target.closest('[data-audit-clear]')) {
    auditView.query = '';
    auditView.result = 'all';
    if ($('#audit-search-filter')) $('#audit-search-filter').value = '';
    if ($('#audit-result-select')) $('#audit-result-select').value = 'all';
    refreshAuditResults();
    return;
  }

  // Dashboard quick link buttons
  if (clicked.id === 'dash-view-runners-btn') {
    render('runners');
    return;
  }
  if (clicked.id === 'dash-view-execs-btn') {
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

  // Profiles
  if (event.target.closest('#btn-open-add-profile')) {
    openProfileEditor(null);
    return;
  }
  const profileEdit = event.target.closest('[data-profile-edit]');
  if (profileEdit) {
    const profile = configData.profiles.find((x) => x.name === profileEdit.dataset.profileEdit);
    if (profile) {
      $('#drawer').hidden = true;
      openProfileEditor(profile);
    }
    return;
  }
  const profileDetails = event.target.closest('[data-profile-details]');
  if (profileDetails) {
    openProfileDrawer(profileDetails.dataset.profileDetails);
    return;
  }
  const profileToggle = event.target.closest('[data-profile-toggle]');
  if (profileToggle) {
    const name = profileToggle.dataset.profileToggle;
    const p = configData.profiles.find((x) => x.name === name);
    try {
      await api(`/api/profiles/${encodeURIComponent(name)}/toggle`, { method: 'POST', body: JSON.stringify({ is_active: p.is_active === false }) });
      toast(`Profile ${name} ${p.is_active === false ? 'enabled' : 'disabled'}.`);
      await render('config');
    } catch (err) {
      toast(`Could not change profile ${name}: ${err.message}`, 'err');
    }
    return;
  }
  const profileDelete = event.target.closest('[data-profile-delete]');
  if (profileDelete) {
    const name = profileDelete.dataset.profileDelete;
    const ok = await confirmAction({
      title: `Delete profile ${name}`,
      body: 'Jobs tagged for this profile will no longer be served by it.',
      consequences: ['Credentials attached to the profile are not deleted.', 'This cannot be undone.'],
      confirmLabel: 'Delete profile',
      danger: true,
    });
    if (!ok) return;
    try {
      await api(`/api/profiles/${encodeURIComponent(name)}`, { method: 'DELETE' });
      toast(`Profile ${name} deleted.`);
      await render('config');
    } catch (err) {
      toast(`Could not delete profile ${name}: ${err.message}`, 'err');
    }
    return;
  }

  // Credentials
  if (event.target.closest('#btn-open-add-cred')) {
    openCredentialEditor('create', null);
    return;
  }
  const credAction = event.target.closest('[data-cred-action]');
  if (credAction) {
    const name = credAction.dataset.name;
    const cred = configData.credentials.find((x) => x.name === name);
    const action = credAction.dataset.credAction;
    if (!cred) return;
    if (action === 'edit' || action === 'replace') {
      openCredentialEditor(action, cred);
    } else if (action === 'validate') {
      await validateCredential(name);
    } else if (action === 'delete') {
      const ok = await confirmAction({
        title: `Delete credential ${name}`,
        body: 'The credential is removed from the controller.',
        consequences: [(cred.used_by || []).length ? `Profiles that use it (${cred.used_by.join(', ')}) will no longer have it mounted.` : 'No profile uses it.', cred.has_content ? 'The stored secret is destroyed and cannot be recovered.' : 'The host path itself is not touched.'],
        confirmLabel: 'Delete credential',
        danger: true,
      });
      if (!ok) return;
      try {
        await api(`/api/credentials/${encodeURIComponent(name)}`, { method: 'DELETE' });
        toast(`Credential ${name} deleted.`);
        await render('config');
      } catch (err) {
        toast(`Could not delete credential ${name}: ${err.message}`, 'err');
      }
    }
    return;
  }

  // Guided flows
  const guidedForm = event.target.closest('form[data-guided]');
  if (guidedForm && event.target.closest('[data-guided-next]')) {
    guidedNext(guidedForm.dataset.guided);
    return;
  }
  if (guidedForm && event.target.closest('[data-guided-back]')) {
    guidedBack(guidedForm.dataset.guided);
    return;
  }
  if (event.target.closest('#btn-add-env-row')) {
    addEnvRow();
    return;
  }
  const envRemove = event.target.closest('.env-row-remove');
  if (envRemove) {
    envRemove.closest('.kv-row').remove();
    return;
  }
  if (event.target.closest('#confirm-ok')) {
    $('#confirm-modal').hidden = true;
    settleConfirm(true);
    return;
  }

  // Remove selected file from dropzone
  if (event.target.closest('#btn-remove-selected-file')) {
    selectedCredContent = null;
    selectedCredFileName = null;
    selectedCredFileType = null;
    const fileInput = $('#cred-modal-file-input');
    if (fileInput) fileInput.value = '';
    $('#cred-file-preview-card').hidden = true;
    $('#cred-dropzone').hidden = false;
    $('#cred-modal-file-status').textContent = '';
    return;
  }

  // Clear paste area
  if (clicked.id === 'btn-clear-paste') {
    $('#cred-modal-paste-content').value = '';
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
  if (clicked.id === 'limit-modal-close' || clicked.id === 'limit-modal-cancel') {
    $('#limit-modal').hidden = true;
    return;
  }

  // Reset Limit button
  const resetLimitBtn = event.target.closest('.reset-limit-btn');
  if (resetLimitBtn) {
    const scope = resetLimitBtn.dataset.scope;
    if (await confirmAction({ title: `Reset limit for ${scope}`, body: `The override for ${scope} is removed and the configured default applies again.`, consequences: ['Jobs already running are not affected.'], confirmLabel: 'Reset limit' })) {
      try {
        await api(`/api/config/capacity/${encodeURIComponent(scope)}`, { method: 'DELETE' });
        render('config');
      } catch (err) {
        toast(`Failed to reset limit: ${err.message}`, 'err');
      }
    }
    return;
  }

  // Modal open: Create User
  if (clicked.id === 'btn-open-create-user') {
    $('#user-modal-form').reset();
    $('#user-modal-title').textContent = 'Create User Account';
    $('#user-modal-msg').style.display = 'none';
    $('#user-modal').hidden = false;
    return;
  }
  if (clicked.id === 'user-modal-close' || clicked.id === 'user-modal-cancel') {
    $('#user-modal').hidden = true;
    return;
  }

  // Admin Reset Password modal trigger
  const adminResetBtn = event.target.closest('.admin-reset-pwd-btn');
  if (adminResetBtn) {
    const username = adminResetBtn.dataset.username;
    $('#admin-reset-pwd-username').value = username;
    $('#admin-reset-pwd-user').textContent = username;
    $('#admin-reset-pwd-msg').style.display = 'none';
    $('#admin-reset-pwd-temp').value = '';
    $('#admin-reset-pwd-submit-btn').hidden = false;
    $('#admin-reset-pwd-cancel').textContent = 'Cancel';
    $('#admin-reset-pwd-modal').hidden = false;
    return;
  }
  if (clicked.id === 'admin-reset-pwd-close' || clicked.id === 'admin-reset-pwd-cancel') {
    $('#admin-reset-pwd-modal').hidden = true;
    return;
  }

  // Toggle User Active button
  const toggleUserBtn = event.target.closest('.toggle-user-btn');
  if (toggleUserBtn) {
    const username = toggleUserBtn.dataset.username;
    const currentActive = toggleUserBtn.dataset.active !== 'false';
    try {
      await api(`/api/users/${encodeURIComponent(username)}`, {
        method: 'PUT',
        body: JSON.stringify({ is_active: !currentActive }),
      });
      toast(currentActive ? `${username} is disabled and has been signed out.` : `${username} can sign in again.`);
      configActiveTab = 'users';
      render('config');
    } catch (err) {
      toast(`Failed to update user status: ${err.message}`, 'err');
    }
    return;
  }

  // Delete User button
  const delUserBtn = event.target.closest('.delete-user-btn');
  if (delUserBtn) {
    const username = delUserBtn.dataset.username;
    if (await confirmAction({ title: `Delete ${username}`, body: `The account ${username} is deleted and can no longer sign in.`, consequences: ['This cannot be undone.', 'Audit Trail entries made by this user are kept.'], confirmLabel: 'Delete user', danger: true })) {
      try {
        await api(`/api/users/${encodeURIComponent(username)}`, { method: 'DELETE' });
        configActiveTab = 'users';
        render('config');
      } catch (err) {
        toast(`Failed to delete user: ${err.message}`, 'err');
      }
    }
    return;
  }

  // Validate Host Path Button
  if (clicked.id === 'btn-validate-host-path') {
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
        statusEl.innerHTML = `<span class="pill pill-ok">${esc(res.message || 'Path exists and is valid')}</span>`;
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
  if (clicked.id === 'btn-open-add-rel-app') {
    openReleaseAppModal(null);
    return;
  }
  if (clicked.id === 'release-app-modal-close' || clicked.id === 'release-app-modal-cancel') {
    $('#release-app-modal').hidden = true;
    return;
  }

  // Manual Retention Sweep Button
  if (clicked.id === 'btn-retention-sweep') {
    clicked.disabled = true;
    try {
      const hours = Number($('#retention-hours')?.value || 24);
      const res = await api('/api/platform/retention/sweep', { method: 'POST', body: JSON.stringify({ retention_hours: hours }) });
      const total = Object.values(res.deleted || {}).reduce((a, b) => a + Number(b || 0), 0);
      toast(`Database sweep completed: ${total} old record(s) deleted.`);
      render('config');
    } catch (err) {
      toast(`Retention sweep failed: ${err.message}`, 'err');
    } finally {
      clicked.disabled = false;
    }
    return;
  }

  // Test Email Button
  if (clicked.id === 'btn-test-email') {
    const toInput = $('#email-test-to');
    const to = (toInput && toInput.value || '').trim();
    if (!to) {
      toast('Enter a test recipient email address first.', 'err');
      return;
    }
    clicked.disabled = true;
    try {
      await api('/api/platform/email/test', { method: 'POST', body: JSON.stringify({ to }) });
      toast(`Test email sent to ${to}.`);
    } catch (err) {
      toast(`Test email failed: ${err.message}`, 'err');
    } finally {
      clicked.disabled = false;
    }
    return;
  }

  // Toggle Provisioning Pause/Resume Button
  if (clicked.id === 'btn-toggle-provisioning') {
    const isPaused = clicked.dataset.paused === 'true';
    const actionEndpoint = isPaused ? '/api/platform/provisioning/resume' : '/api/platform/provisioning/pause';
    const confirmMsg = isPaused
      ? 'New runners will start for eligible queued jobs.'
      : 'No new runners will start until provisioning is resumed.';
    if (await confirmAction({ title: isPaused ? 'Resume provisioning' : 'Pause provisioning', body: confirmMsg, consequences: isPaused ? ['Held jobs start runners again, within capacity limits.'] : ['Queued jobs are held.', 'Runners that are already running keep running.'], confirmLabel: isPaused ? 'Resume provisioning' : 'Pause provisioning' })) {
      try {
        const res = await api(actionEndpoint, { method: 'POST' });
        toast(res.message || (isPaused ? 'Provisioning resumed.' : 'Provisioning paused.'));
        render(currentView);
      } catch (err) {
        toast(`Failed to update provisioning state: ${err.message}`, 'err');
      }
    }
    return;
  }

  // Stale Storage Cleanup Button
  if (clicked.id === 'btn-cleanup-storage') {
    if (await confirmAction({ title: 'Clean stale storage', body: 'Stopped runner containers and dangling image layers are removed.', consequences: ['Running containers are not touched.', 'Base images that runners need are kept.'], confirmLabel: 'Clean storage' })) {
      try {
        const res = await api('/api/platform/storage/cleanup', { method: 'POST' });
        const containersRemoved = (res.result && res.result.containers_removed) || 0;
        const imagesPruned = (res.result && res.result.images_pruned) || 0;
        toast(`Storage cleanup completed: ${containersRemoved} stopped container(s) removed, ${imagesPruned} dangling image layer(s) pruned.`);
        render('dashboard');
      } catch (err) {
        toast(`Storage cleanup failed: ${err.message}`, 'err');
      }
    }
    return;
  }

  // Dashboard shortcuts
  if (clicked.id === 'dash-view-runners-btn') {
    render('runners');
    return;
  }
  if (clicked.id === 'dash-view-execs-btn') {
    render('executions');
    return;
  }

  if (event.target.closest('#system-status-indicator')) {
    try {
      const status = await api('/api/status');
      const health = summarizeHealth(status);
      const tone = { ok: 'pill-ok', warn: 'pill-warn', err: 'pill-err' }[health.state];
      $('#drawer-badge').className = `pill ${tone}`;
      $('#drawer-badge').textContent = health.text.toLowerCase();
      $('#drawer-title').textContent = 'Platform health';
      const rm = status.release_management || {};
      $('#drawer-body').innerHTML = `
        <p class="muted small">${esc(health.detail)}</p>
        <dl class="kv">
          ${health.services.map(([name, ok, detail]) => `<dt>${esc(name)}</dt><dd><span class="pill ${ok ? 'pill-ok' : 'pill-err'}">${ok ? 'operational' : 'unavailable'}</span> ${esc(detail || '')}</dd>`).join('')}
          <dt>Provisioning</dt><dd>${pill(status.provisioning_paused ? 'paused' : 'active')} ${status.provisioning_paused ? 'Queued jobs are held until provisioning is resumed.' : 'Queued jobs get runners.'}</dd>
          <dt>Release provider</dt><dd>${pill(rm.overall || 'not_configured')} ${rm.overall ? '' : 'No Kubernetes or Argo CD provider is connected, so environment state is unknown.'}</dd>
          <dt>Controller version</dt><dd>${status.version ? esc(status.version) : '<span class="muted">Not reported</span>'}${status.git_sha && status.git_sha !== 'unknown' ? ` <span class="muted mono">${esc(status.git_sha.slice(0, 7))}</span>` : ''}</dd>
        </dl>
      `;
      $('#drawer').hidden = false;
    } catch (err) {
      toast(`Health details could not be loaded: ${err.message}`, 'err');
    }
    return;
  }

  // Manual cleanup trigger
  if (clicked.id === 'btn-trigger-cleanup') {
    const okSweep = await confirmAction({ title: 'Sweep finished runners', body: 'Finished runner containers, runners waiting more than 30 minutes without a job, and orphaned registrations are removed.', consequences: ['Runners that are executing a job are not affected.'], confirmLabel: 'Run sweep' });
    if (!okSweep) return;
    const msg = $('#cleanup-msg');
    msg.className = 'msg';
    msg.textContent = 'Running container sweep…';
    msg.style.display = 'block';
    try {
      const res = await api('/api/cleanup/trigger', { method: 'POST' });
      const removed = (res.idle_removed || 0) + (res.exited_removed || 0);
      msg.className = 'msg ok';
      msg.textContent = `Sweep finished: ${removed} runner container(s) and ${res.orphans_removed || 0} orphaned registration(s) removed.`;
      setTimeout(() => render('cleanup'), 1200);
    } catch (err) {
      msg.className = 'msg err';
      msg.textContent = `Cleanup failed: ${err.message}`;
    }
    return;
  }

  // Prune Stale Storage button
  if (clicked.id === 'btn-prune-storage') {
    const okPrune = await confirmAction({ title: 'Clean stale storage', body: 'Stopped containers and dangling image layers are removed.', consequences: ['Running containers are not touched.', 'Base images that runners need are kept.'], confirmLabel: 'Clean storage' });
    if (!okPrune) return;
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
    if (await confirmAction({ title: `Terminate ${runnerName}`, body: 'The container is stopped and removed.', consequences: ['Any job it is running fails.', 'An offline GitHub registration for it is removed.'], confirmLabel: 'Terminate runner', danger: true })) {
      try {
        termRunnerBtn.disabled = true;
        termRunnerBtn.textContent = 'Stopping…';
        await api(`/api/runners/${encodeURIComponent(runnerId)}`, { method: 'DELETE' });
        render('cleanup');
      } catch (err) {
        toast(`Failed to terminate runner: ${err.message}`, 'err');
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
    if (await confirmAction({ title: `Delete ${appName}`, body: `${appName} is removed from this console.`, consequences: ['Its registered versions and deployment history are removed.', 'Cluster resources and manifests are not deleted.'], confirmLabel: 'Delete application', danger: true })) {
      try {
        await api(`/api/release-applications/${encodeURIComponent(appName)}`, { method: 'DELETE' });
        appsView.open = null;
        appsView.detail = null;
        render('applications');
      } catch (err) {
        toast(`Failed to remove application: ${err.message}`, 'err');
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
    if (await confirmAction({ title: `Remove ${customer} from ${env}`, body: `${customer} is no longer tracked in ${env} for ${appName}.`, consequences: ['Cluster resources and manifests are not deleted.'], confirmLabel: 'Remove tenant' })) {
      try {
        removeCustBtn.disabled = true;
        removeCustBtn.disabled = true;
        await api(`/api/release-applications/${encodeURIComponent(appName)}/customers?environment=${encodeURIComponent(env)}&customer=${encodeURIComponent(customer)}`, {
          method: 'DELETE',
        });
        render(returnView);
      } catch (err) {
        toast(`Failed to remove customer tenant: ${err.message}`, 'err');
        removeCustBtn.disabled = false;
        removeCustBtn.innerHTML = icon('x');
      }
    }
    return;
  }

  // Open Application Onboarding Wizard
  if (event.target.closest('#btn-open-app-wizard')) {
    openAppWizard();
    return;
  }
  if (clicked.id === 'app-wizard-close' || clicked.id === 'wiz-btn-cancel') {
    closeAppWizard();
    return;
  }

  // Wizard Stepper navigation buttons
  if (clicked.id === 'wiz-btn-next') {
    wizardNextStep();
    return;
  }
  if (clicked.id === 'wiz-btn-prev') {
    wizardPrevStep();
    return;
  }

  // Wizard Run Auto-Discovery button
  if (clicked.id === 'wiz-btn-run-discovery') {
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
  if (clicked.id === 'deploy-modal-close' || clicked.id === 'deploy-modal-cancel') {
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
  if (clicked.id === 'add-customer-modal-close' || clicked.id === 'add-customer-modal-cancel') {
    const modal = $('#add-customer-modal');
    if (modal) modal.hidden = true;
    return;
  }

  // Validate Customer in Live Cluster
  if (clicked.id === 'btn-validate-customer') {
    const custName = $('#add-cust-name') ? $('#add-cust-name').value.split(/[\s,]+/).filter(Boolean)[0] || '' : '';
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
        const hosts = (res.found_hosts || []).map(h => `<div class="mono small" style="color:var(--ok);">${esc(h.host)} <span class="muted">(ns: ${esc(h.namespace)})</span></div>`).join('');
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
  if (clicked.id === 'rollback-modal-close' || clicked.id === 'rollback-modal-cancel') {
    $('#rollback-modal').hidden = true;
    return;
  }

  // Promote Button Trigger (Direct Promotion)
  const promoteBtn = event.target.closest('[data-promote-app]');
  if (promoteBtn) {
    const appName = promoteBtn.dataset.promoteApp;
    const toEnv = promoteBtn.dataset.promoteTo;
    const version = promoteBtn.dataset.promoteVersion;
    const ok = await confirmAction({
      title: `Promote ${appName} to ${toEnv}`,
      body: `Version ${version} will be deployed to ${toEnv}.`,
      consequences: ['The same registered artifact is used; nothing is rebuilt.', `${toEnv} will change to ${version} once the workflow completes.`],
      confirmLabel: `Promote to ${toEnv}`,
    });
    if (ok) triggerPromotion(appName, toEnv, version);
    return;
  }

  // Stepper Modal Close
  if (clicked.id === 'stepper-modal-close' || clicked.id === 'stepper-modal-done-btn') {
    closeDeploymentStepper();
    return;
  }

  // Global Command Palette open triggers
  if (event.target.closest('#global-search-btn')) {
    openCommandPalette();
    return;
  }
  if (clicked.id === 'command-palette-modal') {
    closeCommandPalette();
    return;
  }

  // Forgot password triggers
  if (clicked.id === 'forgot-password-trigger') {
    $('#forgot-modal').hidden = false;
    return;
  }
  if (clicked.id === 'forgot-modal-close' || clicked.id === 'forgot-cancel') {
    $('#forgot-modal').hidden = true;
    return;
  }
});

let renderSoonTimer = null;
function renderSoon(view) {
  clearTimeout(renderSoonTimer);
  renderSoonTimer = setTimeout(() => render(view, { silent: true }), 200);
}

function guardedSubmit(flag, handler) {
  return async (event) => {
    event.preventDefault();
    const form = event.target;
    if (form.dataset[flag]) return;
    form.dataset[flag] = '1';
    try {
      await handler(event);
    } finally {
      delete form.dataset[flag];
    }
  };
}

// Input / Search event handlers
document.addEventListener('input', (event) => {
  if (event.target.id === 'runner-search-filter') {
    runnerFilterQuery = event.target.value;
    renderSoon('runners');
    return;
  }
  if (event.target.id === 'exec-search-filter') {
    execFilterQuery = event.target.value;
    renderSoon('executions');
    return;
  }
  if (event.target.id === 'audit-search-filter') {
    auditView.query = event.target.value;
    refreshAuditResults();
    return;
  }
  if (event.target.id === 'release-search-input') {
    releasesView.query = event.target.value;
    refreshReleaseRows();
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
  const activityKey = { 'activity-repo-select': 'repo', 'activity-branch': 'branch', 'activity-pr-state': 'state' }[event.target.id];
  if (activityKey) {
    activityView[activityKey] = event.target.value.trim();
    if (activityKey === 'repo') activityView.branch = '';
    render('activity', { silent: true });
    return;
  }
  if (event.target.id === 'audit-result-select') {
    auditView.result = event.target.value;
    refreshAuditResults();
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
        statusEl.innerHTML = `<span class="pill pill-ok">Ready: ${esc(file.name)} (${(file.size / 1024).toFixed(1)} KB)</span>`;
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
document.addEventListener('submit', guardedSubmit('busy1', async (event) => {
  event.preventDefault();

  if (event.target.id === 'change-pwd-form') {
    const msg = $('#change-pwd-msg');
    const current = $('#change-current-pwd').value;
    const next = $('#change-new-pwd').value;
    const submitBtn = $('#change-pwd-submit-btn');
    const show = (tone, text) => {
      msg.className = `msg ${tone}`;
      msg.textContent = text;
      msg.style.display = 'block';
    };
    if (next.length < 8) return show('err', 'The new password must be at least 8 characters.');
    if (!$('#current-pwd-group').hidden && next === current) return show('err', 'The new password must be different from the current one.');
    submitBtn.disabled = true;
    try {
      const res = await api('/api/auth/change-password', { method: 'POST', body: JSON.stringify({ current_password: current, new_password: next }) });
      $('#change-pwd-cancel').hidden = false;
      $('#change-pwd-close').hidden = false;
      closeOverlay($('#change-pwd-modal'));
      toast(res.message || 'Password changed.');
      render(currentView);
      refreshHealthIndicator();
    } catch (err) {
      show('err', err.message || 'The password could not be changed.');
    } finally {
      submitBtn.disabled = false;
    }
    return;
  }

  // Platform Email Settings Form
  if (event.target.id === 'platform-email-form') {
    try {
      const payload = {
        enabled: Boolean($('#email-enabled')?.checked),
        mode: ($('#email-mode')?.value || 'graph'),
        tenant_id: ($('#email-tenant-id')?.value || '').trim(),
        client_id: ($('#email-client-id')?.value || '').trim(),
        client_secret: ($('#email-client-secret')?.value || ''),
        from_email: ($('#email-from-email')?.value || '').trim(),
        from_name: ($('#email-from-name')?.value || '').trim(),
        smtp_host: ($('#email-host')?.value || '').trim(),
        smtp_port: Number($('#email-port')?.value || 587),
        smtp_username: ($('#email-user')?.value || '').trim(),
        smtp_password: ($('#email-pass')?.value || ''),
        smtp_from: ($('#email-from')?.value || '').trim(),
        notification_recipients: ($('#email-recipients')?.value || ''),
        smtp_use_tls: Boolean($('#email-tls')?.checked),
        notify_on_runner_failure: Boolean($('#email-notify-failure')?.checked),
        notify_on_release: Boolean($('#email-notify-release')?.checked),
      };
      await api('/api/platform/email', { method: 'PUT', body: JSON.stringify(payload) });
      toast('Email & notification settings saved.');
      render('config');
    } catch (err) {
      toast(`Failed to save email settings: ${err.message}`, 'err');
    }
    return;
  }

  // Platform SSO Settings Form
  if (event.target.id === 'platform-sso-form') {
    try {
      const rawMap = ($('#sso-group-map')?.value || '').trim();
      const group_role_map = rawMap ? JSON.parse(rawMap) : {};
      const payload = {
        enabled: Boolean($('#sso-enabled')?.checked),
        provider_name: ($('#sso-provider')?.value || 'Microsoft Entra ID').trim(),
        tenant_id: ($('#sso-tenant-id')?.value || '').trim(),
        issuer_url: ($('#sso-issuer')?.value || '').trim(),
        client_id: ($('#sso-client-id')?.value || '').trim(),
        client_secret: ($('#sso-client-secret')?.value || ''),
        scopes: ($('#sso-scopes')?.value || 'openid email profile').trim(),
        default_role: ($('#sso-role')?.value || 'viewer'),
        group_role_map,
        auto_create_users: Boolean($('#sso-auto-create')?.checked),
      };
      await api('/api/platform/sso', { method: 'PUT', body: JSON.stringify(payload) });
      toast('SSO settings saved.');
      render('config');
    } catch (err) {
      toast(`Failed to save SSO settings: ${err.message}`, 'err');
    }
    return;
  }

  // Platform Retention Settings Form
  if (event.target.id === 'platform-retention-form') {
    try {
      const payload = {
        enabled: Boolean($('#retention-enabled')?.checked),
        retention_hours: Number($('#retention-hours')?.value || 24),
      };
      await api('/api/platform/retention', { method: 'PUT', body: JSON.stringify(payload) });
      toast('Database retention settings saved.');
      render('config');
    } catch (err) {
      toast(`Failed to save retention settings: ${err.message}`, 'err');
    }
    return;
  }

  // 1. Sign In Form
  if (event.target.id === 'login-form') {
    const msg = $('#login-msg');
    msg.className = 'msg';
    msg.textContent = 'Signing in…';
    msg.style.display = 'block';

    const username = $('#login-username').value.trim();
    const password = $('#login-password').value;
    const loginBtn = $('#login-submit-btn');
    loginBtn.disabled = true;

    try {
      const res = await api('/api/auth/login', {
        method: 'POST',
        body: JSON.stringify({ username, password }),
      });
      setSession(true, res.username, res.role);
      $('#login-password').value = '';
      showAppView();
    } catch (err) {
      msg.className = 'msg err';
      msg.textContent = err.message || 'Invalid username or password.';
    } finally {
      loginBtn.disabled = false;
    }
    return;
  }

  if (event.target.id === 'forgot-form' || event.target.id === 'reset-confirm-form') {
    const confirming = event.target.id === 'reset-confirm-form';
    const msg = $(confirming ? '#reset-confirm-msg' : '#forgot-msg');
    const submitBtn = $(confirming ? '#reset-confirm-submit-btn' : '#forgot-submit-btn');
    const show = (tone, text) => {
      msg.className = `msg ${tone}`;
      msg.textContent = text;
      msg.style.display = 'block';
    };
    submitBtn.disabled = true;
    try {
      if (confirming) {
        const res = await api('/api/auth/reset-password-confirm', { method: 'POST', body: JSON.stringify({ token: $('#confirm-token').value.trim(), new_password: $('#confirm-new-pwd').value }) });
        event.target.reset();
        show('ok', res.message || 'Password updated. You can now sign in.');
      } else {
        const res = await api('/api/auth/forgot-password', { method: 'POST', body: JSON.stringify({ email: $('#forgot-email').value.trim() }) });
        show('ok', res.message || 'If an account with that email exists, a reset code has been sent to it.');
      }
    } catch (err) {
      show('err', err.message);
    } finally {
      submitBtn.disabled = false;
    }
    return;
  }

  // 3. Guided profile flow
  if (event.target.id === 'profile-modal-form') {
    if (guided.profile.index < guided.profile.keys.length - 1) {
      guidedNext('profile');
      return;
    }
    if (!guidedValidateAll('profile')) return;
    const msg = $('#profile-modal-msg');
    msg.className = 'msg';
    msg.textContent = 'Saving profile…';
    msg.style.display = 'block';
    const values = profileFormValues();
    const payload = { ...values };
    if (payload.pids_limit === undefined) delete payload.pids_limit;
    try {
      await api('/api/profiles', { method: 'PUT', body: JSON.stringify(payload) });
      toast(`Profile ${values.name} saved.`);
      await render('config');
    } catch (err) {
      guidedError('profile', err.message);
    }
    return;
  }

  // 4. Guided credential flow
  if (event.target.id === 'credential-modal-form') {
    if (guided.credential.index < guided.credential.keys.length - 1) {
      guidedNext('credential');
      return;
    }
    if (!guidedValidateAll('credential')) return;
    const msg = $('#credential-modal-msg');
    msg.className = 'msg';
    msg.textContent = 'Saving credential…';
    msg.style.display = 'block';
    try {
      const failures = await saveCredential();
      toast(failures.length ? `Credential saved, but ${failures.length} profile update${failures.length === 1 ? '' : 's'} failed: ${failures.join('; ')}` : `Credential ${$('#cred-modal-name').value.trim()} saved.`, failures.length ? 'err' : 'ok');
      await render('config');
    } catch (err) {
      guidedError('credential', err.message);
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
      closeOverlay($('#user-modal'));
      toast(`User ${username} created.`);
      configActiveTab = 'users';
      render('config');
    } catch (err) {
      msg.className = 'msg err';
      msg.textContent = err.message;
    }
    return;
  }

  // 7. Admin Reset Password Form Submit
  if (event.target.id === 'admin-reset-pwd-form') {
    const msg = $('#admin-reset-pwd-msg');
    const username = $('#admin-reset-pwd-username').value;
    const submitBtn = $('#admin-reset-pwd-submit-btn');
    submitBtn.disabled = true;
    try {
      const temporary = $('#admin-reset-pwd-temp').value.trim();
      const res = await api(`/api/users/${encodeURIComponent(username)}/reset-password`, { method: 'POST', body: JSON.stringify(temporary ? { temporary_password: temporary } : {}) });
      $('#admin-reset-pwd-temp').value = '';
      msg.className = 'msg ok';
      msg.textContent = res.delivery === 'email'
        ? `A reset code was emailed to ${username}. Their current password keeps working until they use it under "Forgot your password?" on the sign-in screen.`
        : `${username}'s password is now the temporary password you entered and their other sessions were signed out. Give it to them directly: it works for one hour and must be changed at sign-in.`;
      msg.style.display = 'block';
      submitBtn.hidden = true;
      $('#admin-reset-pwd-cancel').textContent = 'Close';
      toast(res.delivery === 'email' ? `Reset code sent to ${username}.` : `Temporary password set for ${username}.`);
      configActiveTab = 'users';
      render('config');
    } catch (err) {
      msg.className = 'msg err';
      msg.textContent = err.message;
      msg.style.display = 'block';
    } finally {
      submitBtn.disabled = false;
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
    const customers = [...new Set($('#add-cust-name').value.split(/[\s,]+/).map((c) => c.trim().toLowerCase()).filter(Boolean))];
    const requireValidation = $('#add-cust-require-validation').checked;
    const kubeconfig = $('#add-cust-kubeconfig').value.trim();
    const namespace = $('#add-cust-ns').value.trim();
    const oci_profile = $('#add-cust-oci-profile').value.trim();
    if (!app_name || !environment) {
      msg.className = 'msg err';
      msg.textContent = 'Choose an application and one of its environments first.';
      return;
    }
    if (!customers.length) {
      msg.className = 'msg err';
      msg.textContent = 'Enter at least one tenant name.';
      return;
    }

    try {
      for (const customer of customers) {
        if (requireValidation) {
          msg.textContent = `Validating ${customer} against the live cluster…`;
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
            throw new Error(`${customer}: ${valRes.message || 'Live cluster validation failed. Ingress or namespace not found.'}`);
          }
        }
        await api(`/api/release-applications/${encodeURIComponent(app_name)}/customers`, {
          method: 'POST',
          body: JSON.stringify({ environment, customer }),
        });
      }
      msg.className = 'msg ok';
      msg.textContent = `${customers.length === 1 ? `Tenant "${customers[0]}"` : `${customers.length} tenants (${customers.join(', ')})`} ${requireValidation ? 'verified in the cluster and ' : ''}added to ${environment}.`;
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
}));

// --- Enterprise Command Palette Engine ------------------------------------
let commandPaletteIndex = [];
const PALETTE_ICONS = { Navigation: 'chevron-right', Action: 'plus', Applications: 'applications', 'Live Runners': 'runners' };
let paletteSelectedIndex = 0;

async function buildCommandPaletteIndex() {
  commandPaletteIndex = [
    // Navigation Views
    { title: 'Dashboard', desc: 'Platform health, runners, jobs and what needs attention', category: 'Navigation', action: () => render('dashboard') },
    { title: 'Runners', desc: 'Runner containers that exist right now', category: 'Navigation', action: () => render('runners') },
    { title: 'Executions', desc: 'Jobs the platform has served, with their logs', category: 'Navigation', action: () => render('executions') },
    { title: 'Releases', desc: 'Registered versions and where each one is deployed', category: 'Navigation', action: () => render('releases') },
    { title: 'Applications', desc: 'Applications the platform releases and deploys', category: 'Navigation', action: () => { appsView.open = null; appsView.detail = null; render('applications'); } },
    { title: 'Configuration: Platform', desc: 'Provisioning pause, global capacity and routing defaults', category: 'Navigation', action: () => { configActiveTab = 'platform'; render('config'); } },
    { title: 'Configuration: Profiles', desc: 'Images, resource limits and capability tags', category: 'Navigation', action: () => { configActiveTab = 'profiles'; render('config'); } },
    { title: 'Configuration: Credentials', desc: 'Secrets and host paths mounted into runners', category: 'Navigation', action: () => { configActiveTab = 'credentials'; render('config'); } },
    { title: 'Configuration: Groups and capacity', desc: 'Runner group limits', category: 'Navigation', action: () => { configActiveTab = 'groups'; render('config'); } },
    { title: 'Users', desc: 'Accounts and roles (Configuration)', category: 'Navigation', role: 'admin', action: () => { configActiveTab = 'users'; render('config'); } },
    { title: 'Cleanup', desc: 'Remove finished runner containers and reclaim disk space', category: 'Navigation', action: () => render('cleanup') },
    { title: 'Activity', desc: 'Commits, pull requests and workflow runs', category: 'Navigation', action: () => render('activity') },
    { title: 'Audit Trail', desc: 'Who changed what, and when', category: 'Navigation', role: 'audit', action: () => render('audit') },
    { title: 'Documentation', desc: 'Operator guide for every page', category: 'Navigation', action: () => render('docs') },

    { title: 'Onboard an application', desc: 'Guided setup with repository and cluster discovery', category: 'Action', role: 'admin', action: () => openAppWizard() },
    { title: 'Add runner profile', desc: 'Open Configuration, Profiles and start a new profile', category: 'Action', role: 'admin', action: async () => { configActiveTab = 'profiles'; await render('config'); $('#btn-open-add-profile')?.click(); } },
    { title: 'Add credential', desc: 'Open Configuration, Credentials and start a new credential', category: 'Action', role: 'admin', action: async () => { configActiveTab = 'credentials'; await render('config'); $('#btn-open-add-cred')?.click(); } },
    { title: 'Switch theme', desc: 'Light or dark', category: 'Action', action: () => toggleTheme() },
    { title: 'Clean stale storage', desc: 'Open Cleanup and remove stopped containers and dangling images', category: 'Action', role: 'admin', action: async () => { await render('cleanup'); $('#btn-prune-storage')?.click(); } },
  ].filter((item) => !item.role || currentUserRole === 'admin' || (item.role === 'audit' && currentUserRole === 'audit'));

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
          <span class="palette-item-icon">${icon(PALETTE_ICONS[item.category] || 'chevron-right')}</span>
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
      msg.style.display = 'block';
      msg.textContent = 'Application identifier is required.';
      return;
    }
    if (!/^[a-zA-Z0-9_.-]+$/.test(appName)) {
      msg.className = 'msg err';
      msg.style.display = 'block';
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
      msg.style.display = 'block';
      msg.textContent = 'Both source and deploy repositories are required.';
      return;
    }
    if (!$('#wiz-k8s-ns').value.trim()) {
      msg.className = 'msg err';
      msg.style.display = 'block';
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
      msg.style.display = 'block';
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
        gitops_file_pattern: pattern,
        credential_name: $('#wiz-cred-name').value.trim() || undefined,
        k8s_namespace,
      }),
    });

    wizardDiscoveredData = res;
    btn.disabled = false;
    btn.textContent = 'Run discovery again';

    const envs = (res.discovered_environments || []).map(e => e.toUpperCase());
    const hosts = (res.discovered_ingresses || []).map((h) => (typeof h === 'string' ? h : (h && h.host) || '')).filter(Boolean);
    const services = res.discovered_services || [];

    if (envs.length) $('#wiz-discovered-envs').value = envs.join(', ');

    statusEl.innerHTML = `
      <div class="card card-ok" style="margin-top:1rem; padding:1rem;">
        <div style="font-weight:700; color:var(--ok); margin-bottom:0.25rem;">
          Discovery finished
        </div>
        <div class="muted small" style="margin-bottom:0.5rem;">
          Found <strong>${envs.length}</strong> environment manifest(s) and <strong>${services.length}</strong> service(s) and <strong>${hosts.length}</strong> live cluster ingress host(s).${envs.length ? '' : ' Enter the environments yourself in the next step.'}
        </div>
        <div style="display:flex; gap:0.5rem; flex-wrap:wrap;">
          ${envs.map(e => `<span class="pill pill-run">Stage: ${esc(e)}</span>`).join(' ')}
        </div>
      </div>
    `;

    // Populate verification table for Step 4
    let tableRows = '';
    envs.forEach(env => {
      const hostList = hosts.filter((h) => h.toLowerCase().includes(env.toLowerCase()));
      const imgCount = services.length;
      tableRows += `
        <tr>
          <td><strong>${esc(env)}</strong></td>
          <td class="mono small">${esc(pattern.replace('{env}', env.toLowerCase()))}</td>
          <td>${imgCount > 0 ? `<span class="pill pill-ok">${imgCount} service(s) in the repository</span>` : '<span class="pill pill-unknown">None found</span>'}</td>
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
document.addEventListener('submit', guardedSubmit('busy2', async (e) => {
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
      msg.textContent = `Application "${app_name}" saved${is_active ? ' and active' : ' as inactive'}. To enable releases, open it under Applications, go to Configuration and choose Edit to set its deploy workflow.`;
      setTimeout(() => {
        closeAppWizard();
        render('applications');
      }, 700);
    } catch (err) {
      msg.className = 'msg err';
      msg.textContent = err.message;
    }
  }
}));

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

let actionOverview = null;
let deployContextPaint = () => {};

async function refreshActionOverview() {
  try {
    actionOverview = await api('/api/releases/overview');
  } catch {
    actionOverview = null;
  }
}

function renderActionContext(hostId, { appName, action, version, versionNote, env, customer, availability }) {
  const host = $(`#${hostId}`);
  if (!host) return;
  const app = actionOverview && (actionOverview.applications || []).find((x) => x.application === appName);
  const st = app ? stageMapOf(app).get(String(env || '').toUpperCase()) : null;
  const running = st ? `${stageVersionText(st)} (${humanize(st.state || 'unknown')})` : 'Not reported. No provider is connected for this environment.';
  const same = version && st && st.semver && String(st.semver) === String(version);
  const rows = [
    ['Action', esc(action)],
    ['Application', esc(appName)],
    ['Version', version ? `<span class="mono">v${esc(version)}</span>${versionNote ? ` <span class="muted">${esc(versionNote)}</span>` : ''}` : `<span class="muted">${esc(versionNote || 'None selected')}</span>`],
    ['Target', env ? `${esc(env)}${customer ? ` / ${esc(customer)}` : ''}` : '<span class="muted">None selected</span>'],
    ['Running there now', esc(running)],
    [availability.ok ? 'Available because' : 'Unavailable because', esc(availability.reason)],
  ];
  host.innerHTML = `${renderKeyValueRows(rows)}${same ? `<p class="guided-warning">v${esc(version)} is already running in ${esc(env)}.</p>` : ''}`;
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
  submitBtn.textContent = 'Dispatch deployment';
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
  await refreshActionOverview();
  const paintContext = () => {
    const isRelease = modal.dataset.mode === 'source_release';
    const found = currentDeployVersions.find((v) => v.version === verSelect.value);
    const okMode = modal.dataset.mode === 'existing_version' || isRelease;
    renderActionContext('deploy-context', {
      appName,
      action: isRelease ? 'Release from source' : 'Deploy a registered version',
      version: isRelease ? '' : verSelect.value,
      versionNote: isRelease ? 'The workflow builds the source and registers a new version.' : (found ? `${(found.artifacts || []).length} artifact(s)` : ''),
      env: envSelect.value,
      customer: custInput.value,
      availability: okMode
        ? { ok: true, reason: isRelease ? `${(appDetail && appDetail.deploy_workflow) || 'The deploy workflow'} can build and register a release.` : `${(appDetail && appDetail.deploy_workflow) || 'The deploy workflow'} can deploy a registered version.` }
        : { ok: false, reason: appMode === 'unconfigured' ? DEPLOY_MODE_NOTE.unconfigured : (DEPLOY_MODE_NOTE[appMode] || 'The deploy workflow does not support this action.') },
    });
  };
  deployContextPaint = paintContext;
  envSelect.onchange = () => { updateCustomerDropdown(); paintContext(); };
  custSelect.onchange = () => {
    custInput.value = custSelect.value;
    paintContext();
  };
  verSelect.onchange = () => { updateDeployPreview(); paintContext(); };
  paintContext();

  if (mode === 'source_release') {
    $('#deploy-modal-title').textContent = `Release ${appName} from source`;
    submitBtn.textContent = 'Dispatch release';
    $('#deploy-version-group').hidden = true;
    $('#deploy-artifact-preview').hidden = true;
    $('#deploy-release-fields').hidden = false;
    verSelect.innerHTML = '';
    $('#deploy-release-note').textContent = `${appDetail.deploy_workflow} builds this application from source and the workflow registers the new version; no version is chosen here.`;
    submitBtn.disabled = !envs.length;
    paintContext();
    return;
  }
  if (mode !== 'existing_version') {
    paintContext();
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
  paintContext();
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
      renderActionContext('rollback-context', { appName, action: 'Roll back', version: '', env: envSelect.value, availability: { ok: false, reason: DEPLOY_MODE_NOTE[appRes.deploy_mode] || DEPLOY_MODE_NOTE.unconfigured } });
      return;
    }
    const histRes = await api(`/api/releases/${encodeURIComponent(appName)}/versions`);
    const versions = (histRes && histRes.versions) || [];
    verSelect.innerHTML = versions.length
      ? versions.map((v, idx) => `<option value="${esc(v.version)}">v${esc(v.version)}${idx === 1 ? ' (previous)' : ''} ${esc(v.change_type || '')} ${when(v.created_at)}</option>`).join('')
      : '<option value="">No registered versions</option>';
    verSelect.disabled = !versions.length;
    submitBtn.disabled = !(versions.length && envs.length);
    await refreshActionOverview();
    const paintRollback = () => renderActionContext('rollback-context', {
      appName,
      action: 'Roll back',
      version: verSelect.value,
      versionNote: versions.find((v) => v.version === verSelect.value) ? 'Registered earlier; images are reused, nothing is rebuilt.' : '',
      env: envSelect.value,
      availability: { ok: true, reason: `${appRes.deploy_workflow || 'The deploy workflow'} can deploy a registered version.` },
    });
    envSelect.onchange = paintRollback;
    verSelect.onchange = paintRollback;
    paintRollback();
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
    toast(`Promotion failed: ${err.message}`, 'err');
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
  title.textContent = `${actionName}: ${appName} to ${environment}`;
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
    if (isCompleted) iconText = icon('check');
    else if (isInProgress) iconText = '…';
    else if (isFailed) iconText = icon('x');

    return `
      <div class="stepper-step-item ${esc(status)}">
        <div class="stepper-step-icon">${iconText}</div>
        <div class="stepper-step-title">${esc(st.name)}</div>
        <div class="stepper-step-status-tag">${esc(status.replace('_', ' '))}</div>
      </div>
    `;
  }).join('');
}

function closeDeploymentStepper({ refresh = true } = {}) {
  if (deploymentStepperTimer) {
    clearInterval(deploymentStepperTimer);
    deploymentStepperTimer = null;
  }
  const modal = $('#stepper-modal');
  if (modal) modal.hidden = true;
  if (refresh && currentView === 'releases') {
    render('releases');
  }
}

