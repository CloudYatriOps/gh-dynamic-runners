# Runner configuration

`config/runners.yml` (copy of `config/runners.example.yml`, seeded by
`deploy.yml` on first deploy only - later deploys leave your edits alone).
This is the entire generic routing/capacity/credential model. Adding a group,
a label, or a credential is always a change here, never in
`backend/controller/app/`.

## The four concepts, kept separate

| Concept | Lives in | This deployment's value |
|---|---|---|
| **Dynamic-provisioning trigger** | `dynamic_label` | `winfo-runner` - a job without this label is never touched, regardless of anything else |
| **GitHub runner group** | auto-discovered (today - whichever group GitHub reports `default: true`), or `runs-on.group` + the `dynamic-group-<name>` label (once a second group exists) | `winfo-rg` - a real, GitHub-side access-control boundary |
| **Runner labels** | `runs-on.labels`, passed straight through to the new runner's registration | whatever the job needs beyond `winfo-runner` itself |
| **Docker profile** | `groups.<name>.profile`, never a label | `base` - image, credentials, CPU/memory |

Why the group needs its own routing mechanism at all, and why a stated group
is validated rather than trusted: `docs/adr/0002-runner-group-routing.md`.

## Minimal workflow example (today - one group)

```yaml
runs-on: [self-hosted, winfo-runner]
```

That's the entire contract application workflows need to know. No group,
no profile, no internal Docker detail - the controller resolves the target
group itself by asking GitHub which group is `default: true`
(`GET /orgs/{org}/actions/runner-groups`, cached 60s -
`app.runners.known_runner_groups`) and places the runner there. Nothing in
`config/runners.yml` has to name that group: whichever group GitHub itself
already treats as default (Organisation settings -> Actions -> Runner
groups) is used automatically, with zero deploy-time coupling between the
two. See `docs/GITHUB_APP.md`.

## Adding a second group (tomorrow)

Once more than one group exists, a workflow that wants the *other* one states
so explicitly - the simple form above still means "whatever `default_group`
is":

```yaml
runs-on:
  group: security-rg
  labels: [winfo-runner, dynamic-group-security-rg]
```

## Top-level keys

```yaml
dynamic_label: winfo-runner          # opt-in trigger
label_prefixes:
  group: dynamic-group-              # prefix stripped to get the group name,
                                      # only consulted when this label is present
default_group: ""                    # optional override; blank = use whatever
                                      # GitHub reports as its own default group
max_runners_total: 10                # ceiling across every group combined

defaults:                            # applied to any group with no entry below
  max_runners: 3
  min_runners: 0
  profile: base

profiles:                            # keyed by name; image must exist in GHCR
  base:
    image: ghcr.io/winfosolutions/gh-runner-base:latest
    required_credentials: []         # job fails cleanly if any is unavailable
    optional_credentials: [git]      # mounted if present, skipped if not
    cpu_limit: 1.0
    memory_limit: 2g
    pids_limit: 512

groups:                              # capacity/profile overrides, keyed by
  winfo-rg:                          # the REAL GitHub runner group name
    max_runners: 5
    profile: base

credentials:                         # ${HOST_HOME} expands from the env var
  oci:
    source: ${HOST_HOME}/.oci
    target: /home/runner/.oci
    mode: ro
    env: {OCI_CONFIG_FILE: /home/runner/.oci/config}
```

## Adding a runner group - no code change

1. Create the group in GitHub, restrict it to the intended repositories.
2. Optionally add an entry under `groups:` in `config/runners.yml` for
   capacity/profile tuning - or skip it and let `defaults` apply.
3. Workflows targeting it use `runs-on.group: <name>` plus the
   `dynamic-group-<name>` label. Nothing in `backend/controller/app/` changes.

## Adding a profile

1. Create `runner/image/<name>/Dockerfile`.
2. Add `<name>` to the matrix in `.github/workflows/build-runner-images.yml`.
3. Add a `profiles.<name>` entry here.

CI enforces the reverse of step 1-3: `validate.yml` fails if
`config/runners.example.yml` names a profile with no matching
`runner/image/<name>/Dockerfile`.

## Validation

`load_platform_config` (`backend/controller/app/platform_config.py`) rejects,
at startup, before anything routes:

- a group's `min_runners` exceeding its `max_runners`
- a profile or group referencing a credential/profile that doesn't exist
- a missing or unparseable file

Runner-group *existence* is checked separately, per request, against GitHub's
API - see the ADR.
