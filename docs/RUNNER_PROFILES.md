# Runner profiles

A profile is purely internal: Docker image, credential requirements, and
resource limits. It is never exposed to a workflow as a label - a workflow
states its GitHub group and its labels; the profile is resolved from the
group in `config/runners.yml` (`groups.<name>.profile`, or `defaults.profile`
for an unconfigured group). Full schema and the group-routing relationship:
`docs/CONFIGURATION.md`. Why profile deliberately isn't a label:
`docs/adr/0002-runner-group-routing.md` §4.

## Shipped profiles

| Profile | Image | Contains |
|---|---|---|
| `base` | `runner/image/base/` | The Actions runner tarball, `ca-certificates`, `curl`, `git`, `jq`. Nothing else. |

That's it - one profile, deliberately. The original PoC shipped a single
multi-gigabyte image with `azure-cli`, `aws-cli`, `oci-cli`, `terraform`,
`helm`, `helmfile`, `argocd`, `kubectl` and `docker.io` all in one layer,
which every job paid to pull regardless of whether it used any of them.

## Adding a profile

1. `runner/image/<name>/Dockerfile` - keep it narrow. A profile per toolchain
   beats one image carrying every CLI.
2. Add a build step for it in `.github/workflows/build.yml` (copy the runner base image step) and an entry in the build manifest, or publish the image elsewhere and reference it by digest.
3. Add a `profiles.<name>` entry in `config/runners.yml`, listing exactly the
   credentials that profile needs (`required_credentials` fails the job
   cleanly if absent; `optional_credentials` is mounted only if present).
4. Point a `groups.<name>.profile` entry at it, or leave a group unconfigured
   to keep using `defaults.profile`.

`build.yml` loads `config/runners.example.yml` with the real loader on every
run, so a profile entry that does not parse fails the build.

## Sizing discipline

Priority order, in case of conflict: **security > correctness > startup
reliability > image size > convenience.** Within that, minimize aggressively
- every layer is pull time on the critical path between a job queuing and a
runner picking it up. Inspect the published image's size with
`docker buildx imagetools inspect`; don't guess.
