# Release Management & GitOps Visibility

## 1. Overview & Product Purpose

The **Release Management Dashboard** provides unified, executive-grade operational release visibility across environments (e.g. `DEV`, `QA`, `STAGE`, `PROD`) from a single screen.

It answers the ten critical operator questions:
1. **WHAT is being released?** Latest version tag, Git revision SHA, container image tag, and Helm chart.
2. **WHAT is currently deployed?** Deployed version per environment and sync/health status.
3. **WHERE is it deployed?** Across dynamically configured environments/stages.
4. **WHICH environment is leading?** Authoritative position difference (e.g. `DEV is leading PROD by 3 releases`).
5. **WHICH environment is behind?** Clear cell badges (`CURRENT`, `1 BEHIND`, `3 BEHIND`, or `Comparison unavailable`).
6. **WHAT is currently deploying?** Live deployment progress and `deploying` state indicators.
7. **WHAT failed?** Failed deployments and verification failure alerts.
8. **WHAT is waiting for promotion?** Unpromoted releases, approvals pending, or verification stages.
9. **WHAT changed between environments?** Commit count delta, revision diffs, and change summaries.
10. **WHAT requires operator attention?** High-visibility "Needs Attention" cards.

---

## 2. Architectural Independence

```text
┌────────────────────────────────────────────────────────┐
│      Dynamic Runner Engine (Ephemeral Provisioning)     │
│  GitHub Queued Job ──► Poller ──► Routing ──► Docker   │
│  (100% independent; zero dependency on GitOps/Kargo)   │
└────────────────────────────────────────────────────────┘
                          ▲
                          │ Clean separation
                          ▼
┌────────────────────────────────────────────────────────┐
│       Release Management Layer (Visibility Only)       │
│  Optional Providers: Kargo / Argo CD / GitHub Deploy   │
│  Normalized Model ──► REST API ──► Web Console Matrix  │
└────────────────────────────────────────────────────────┘
```

- **Dynamic Runner provisioning is unburdened**: No runner polling, container creation, JIT token generation, or credential mounting is involved in or delayed by Release Management.
- **Kargo & Argo CD are completely optional**: The platform ships in Standby Mode with zero fake/mock data when neither provider is configured.
- **Additive & Removable**: Release Management is an isolated module in `backend/controller/app/release_management.py` and a dedicated view in `frontend/src/app.js`.

---

## 3. Core Concepts & Terminology

| Concept | Description |
|---|---|
| **Release** | The primary user-facing entity: application name, version tag, Git commit, container image, and Helm chart. |
| **Freight** *(Future Kargo)* | Source-system release artifact representation in Kargo. Mapped transparently to the normalized **Release** model. |
| **Stage / Environment** | Target deployment boundary (e.g. `DEV`, `QA`, `STAGE`, `PROD`). Dynamic and configured via `RELEASE_ENVIRONMENTS`. |
| **Promotion** | Transition of a release from an upstream stage to a downstream stage. |
| **Blocker** | Specific, operational cause preventing progression (e.g. `Approval required`, `Verification failed`). |
| **Leading / Behind** | Relative progression metric computed using authoritative release history ordering. |

---

## 4. Configuration

Release Management configuration is managed via environment variables in `infra/docker/.env`:

| Environment Variable | Default | Purpose |
|---|---|---|
| `RELEASE_ENVIRONMENTS` | *(empty/dynamic)* | Comma-separated list of ordered environments (e.g. `DEV,TST,UAT` or `DEV,QA,STAGE,PROD`). |
| `RELEASE_APP` | *(empty)* | Target application name for release discovery. Empty disables the dashboard. |
| `RELEASE_REFRESH_INTERVAL` | `30` | Auto-refresh interval in seconds for the web console. |
| `K8S_ENABLED` | `false` | Enable direct Kubernetes/GitOps workload visibility provider. |
| `KUBECONFIG` | *(auto-discovered)* | Path to kubeconfig (auto-detects from `$HOST_HOME/.kube/config` or `~/.kube/config`). |
| `K8S_NAMESPACE` | *(all)* | Target namespace filter for workload resolution. |
| `KARGO_ENABLED` | `false` | Enable Kargo integration adapter. |
| `KARGO_API_URL` | *(empty)* | Kargo REST API endpoint URL. |
| `KARGO_TOKEN` | *(empty)* | Bearer token for Kargo API (held server-side only). |
| `ARGOCD_ENABLED` | `false` | Enable Argo CD integration adapter. |
| `ARGOCD_API_URL` | *(empty)* | Argo CD REST API endpoint URL. |
| `ARGOCD_TOKEN` | *(empty)* | Bearer token for Argo CD API (held server-side only). |

---

## 5. Security & RBAC

- **Server-Side Secret Isolation**: `KARGO_TOKEN` and `ARGOCD_TOKEN` are strictly retained on the controller server. They are never returned in GET responses, never logged, and never stored in the browser.
- **Role-Based Access Control**:
  - `READ`: Can view Release Management matrix, summary, and details.
  - `AUDIT`: Can view Release Management matrix, summary, and security audit trail.
  - `ADMIN`: Full visibility and ability to update platform configuration.

---

## 6. Future Kargo & Argo CD Integration

When Kargo is deployed in the environment, connect it seamlessly:
1. Set `KARGO_ENABLED=true` and provide `KARGO_API_URL` and `KARGO_TOKEN`.
2. `KargoProvider` will discover Warehouses, Freight artifacts, Stages, and Promotion CRDs, normalizing them into the Release Management Matrix.
3. If Argo CD is also present, set `ARGOCD_ENABLED=true` to augment stages with live GitOps reconciliation sync and Kubernetes runtime health.

---

## 7. GitHub Workflows Architecture & Automation

The release management lifecycle connects GitHub Actions with the GHA Dynamic Runner control plane:

### 7.1. Workflows

This repository's own build and deployment are the two workflows described in `docs/DEPLOYMENT.md`; neither registers versions in the control plane. Other applications register their versions by calling `POST /api/releases/<app>/versions/register` with the admin API token from their own release workflows.

### 7.2. Credentials

| Secret / Variable | Type | Purpose |
|---|---|---|
| `ADMIN_API_TOKEN` | Server-side, `<DEPLOY_PATH>/state/secrets.env` | Bearer token an application's release workflow uses to register versions and deployments. |

---

## 8. Application & Customer Tenant Configuration (Requirement 1 & 2)

Applications and customer overlays are linked across infrastructure components:

### 8.1. Data Relationship Model
- **Application**: Represents the software service. Contains source repo, deploy repo, namespace (configured per application), and default cluster credential.
- **Environment**: Progression stages (e.g. `DEV`, `TST`, `UAT`).
- **Customer Tenant Overlay**: Specific customer deployments running in the environment (e.g. `DEV` has `dev2`, `dev3`; `UAT` has `qa`, `demo`).
- **Kubeconfig & OCI CLI Profile**: Bound to cluster credentials to verify actual cluster ingress routes.

### 8.2. Live Infrastructure Validation (Requirement 2)
When adding or validating a customer tenant:
1. The operator enters:
   - **Target Environment** (`DEV`, `TST`, `UAT`)
   - **Customer Tenant Identifier** (e.g. `dev3`, `qa`, `demo`)
   - **Cluster Kubeconfig Credential** (e.g. `kube`)
   - **Customer Namespace** (optional, defaults to searching all namespaces)
   - **OCI CLI Profile** (optional, e.g. `DEFAULT`)
2. Clicking **"Validate in Cluster"** calls `POST /api/release-applications/<app>/customers/validate`:
   - Executes `kubectl get ingress -A -o json` via the configured kubeconfig.
   - Searches all namespaces for an ingress host matching the customer name (e.g. `dev3.dev.example.com` or `dev3.*`).
   - If an OCI profile is provided, verifies `oci os ns get --profile <profile>`.
   - **Rejection**: If the customer name does not exist in any cluster ingress rule, validation returns a clear error: `"Customer '<name>' does not exist: no matching ingress host found across all namespaces"`, preventing dummy customer entries.

---

## 9. Version Tagging & Customer Propagation (Requirement 4)

Once an authoritative version is tagged and deployed for a specific customer tenant:
1. The live deployment stepper tracks progress in real time (`POST /api/releases/<app>/deploy`).
2. Upon successful rollout, the UI displays a **"Deploy to Other Customers"** propagation card:
   > *"Version v1.5.4 was deployed for customer 'dev2'. Would you like to deploy v1.5.4 to other DEV customers?"*
3. Clicking **"Deploy to Other Customers"** opens the deployment modal pre-filled with the same immutable version (`v1.5.4`), allowing the operator to select subsequent customers (`dev3`, `qa`, `demo`) with one click.
