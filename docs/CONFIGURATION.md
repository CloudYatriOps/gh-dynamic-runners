# Runner configuration

`config/runners.yml` (copy of `config/runners.example.yml`, seeded by
`deploy.yml` on first deploy only - later deploys leave your edits alone).
This is the entire generic routing/capacity/credential model. Adding a group,
a label, or a credential is always a change here, never in
`backend/controller/app/`.

## The four concepts, kept separate

| Concept | Lives in | Example |
|---|---|---|
| **Dynamic-provisioning trigger** | `dynamic_label` | `dynamic-runner` - a job without this label is never touched, regardless of anything else |
| **GitHub runner group** | `runs-on.group` + the `dynamic-group-<name>` label | `example-build` - a real, GitHub-side access-control boundary |
| **Runner labels** | `runs-on.labels`, passed straight through to the new runner's registration | `linux`, `docker`, whatever the job needs |
| **Docker profile** | `groups.<name>.profile`, never a label | `base` - image, credentials, CPU/memory |

Why the group needs its own label at all, and why it's validated rather than
trusted: `docs/adr/0002-runner-group-routing.md`.

## Minimal workflow example

```yaml
runs-on:
  group: example-build
  labels: [dynamic-runner, dynamic-group-example-build, linux]
```

A job with no group intent at all still works if it carries `dynamic-runner`
- see `default_group` below.

## Top-level keys

```yaml
dynamic_label: dynamic-runner        # opt-in trigger
label_prefixes:
  group: dynamic-group-              # prefix stripped to get the group name
default_group: ""                    # fallback when no group label is present;
                                      # blank = GitHub's own default group
max_runners_total: 10                # ceiling across every group combined

defaults:                            # applied to any group with no entry below
  max_runners: 3
  min_runners: 0
  profile: base

profiles:                            # keyed by name; image must exist in GHCR
  base:
    image: ghcr.io/<org>/gh-runner-base:latest
    required_credentials: []         # job fails cleanly if any is unavailable
    optional_credentials: [git]      # mounted if present, skipped if not
    cpu_limit: 1.0
    memory_limit: 2g
    pids_limit: 512

groups:                              # capacity/profile overrides, keyed by
  example-build:                     # the REAL GitHub runner group name
    max_runners: 3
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
3. Workflows use `runs-on.group: <name>` plus the `dynamic-group-<name>`
   label. Nothing else changes.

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
