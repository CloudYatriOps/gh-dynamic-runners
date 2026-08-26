# ADR 0002: Runner group routing is label-based, validated, and documented

Status: accepted. Corrects the routing design from ADR 0001 / the initial
generic-config commit, which used a `runner-group-<name>` label as an
unvalidated proxy for the GitHub runner group - a hidden convention, not a
documented contract, and one that never checked the name against anything
real.

## The constraint (verified, not assumed)

GitHub does not expose the requested runner group anywhere in the
`workflow_job` webhook, at any point in a job's lifecycle:

- `runner_group_name` / `runner_group_id` are `null` while `status: queued`.
- The *requested* group (as opposed to whatever a job eventually lands on)
  is never included in the payload at all - confirmed by GitHub's own
  still-open feature request asking for exactly this:
  [community discussion #158000](https://github.com/orgs/community/discussions/158000).
- `labels` contains only what `runs-on.labels` specified - never the value of
  `runs-on.group`.

So `labels` is the only routing signal a webhook-driven controller has at
queue time. This is a platform limitation, not a design choice available to
route around.

## The decision

1. **A label carries the routing intent, and it is documented as a
   first-class platform contract**, not an implementation shortcut:
   `dynamic-group-<name>` (configurable prefix, `config/runners.yml`
   `label_prefixes.group`). A workflow using a custom group therefore states
   it twice - once in `runs-on.group` (GitHub's own access control and
   job-to-runner matching) and once in this label (our placement decision) -
   because there is no third option that avoids stating it at all.

2. **The label is never trusted.** Before creating anything, the resolved
   group name is checked against `GET /orgs/{org}/actions/runner-groups` -
   the real list of groups that exist and that this installation can see.
   An unmatched name is rejected (`unknown_runner_group`), not silently
   used. Runner groups are a GitHub access-control boundary; this
   controller reads from that boundary and never writes to it - no runner
   group is ever created by workflow input.

3. **Case A - no group stated at all** (`runs-on: [self-hosted, linux, x64]`,
   still carrying the `dynamic_label` opt-in) falls back to
   `config.default_group`, or - if that is left blank - whichever group
   GitHub itself reports as `default: true`. Every organisation has exactly
   one, so this works with zero configuration.

4. **Profile is never a label.** `runner-profile-<name>` is removed. Profile
   (Docker image, credentials, CPU/memory, capacity) is resolved purely from
   `config/runners.yml`'s `groups.<name>.profile`, matching the requirement
   that a workflow author should not need to know the internal Docker
   profile - only the GitHub group and labels they'd write anyway.

5. **Provisioning moved from registration-token + `config.sh` to JIT
   config** (`POST /orgs/{org}/actions/runners/generate-jitconfig`), because
   it *requires* `runner_group_id` as a parameter - an integer, meaning
   group resolution has to happen, and happen correctly, before the call can
   even be made. This is a second, structural enforcement of point 2 (the
   API itself will reject a bogus ID), and it closes a previously-flagged
   finding: the old registration token was org-wide, valid ~1 hour, and sat
   in a plain container env var (`RUNNER_TOKEN`) for the container's whole
   life. The JIT blob is single-use and scoped to exactly one runner
   registration in one resolved group.

## What this does not solve

The label/`runs-on.group` duplication is not eliminated - it cannot be,
given GitHub's own payload limitation. What changed is that the duplication
is now an explicit, documented contract with a validated fallback (§2, §3),
not a silent assumption that a label string equals a real group.
