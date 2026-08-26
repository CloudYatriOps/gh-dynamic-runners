# Logging

## Structured process logs

Every controller log line is JSON (`app/platform_config.py`'s logger), with a
`component` field: `controller`, `webhook`, `github`, `provisioning`,
`runner`, `cleanup`, `database`, `audit`. `LOG_LEVEL` (default `INFO`)
controls verbosity.

## Per-execution logs

Classified, redacted, correlated by `execution_id` throughout - the webhook
handler, `start_runner()`, and the reaper all write into the same directory
for one job:

```
<LOG_DIR>/executions/YYYY/MM/DD/<execution_id>/
  metadata.json    static facts: repo, workflow, job, group, profile, image,
                    labels, which credentials were mounted, container id
  webhook.log      webhook events touching this execution
  provisioning.log routing decision, capacity checks, credential planning
  runner.log       the container's own stdout/stderr, captured at cleanup
  cleanup.log      reaper actions (exited / stale / idle removal)
```

`LOG_DIR` is a plain filesystem path (`LOG_HOST_PATH` in `infra/docker/.env`,
bind-mounted read-write into the controller). It can be local disk, NFS, or
an object-storage mount on the host - the controller only ever sees a path,
per the storage-abstraction requirement.

Viewable via the frontend's Executions tab, or:

```
GET /api/executions/<id>/logs            # all five categories
GET /api/executions/<id>/logs/<category>
```

## Redaction

`app/redact.py` runs on every write to an execution log and on every read
through the API - so a redaction improvement protects logs written before it
existed too. Two passes: key-name matching (`token`, `secret`, `password`,
`private_key`, ... as a case-insensitive substring) and value-shape matching
(PEM blocks including their body, `gh?_`/`github_pat_` tokens, AWS access key
ids, JWTs, `sha256=` hex signatures). Container stdout - the one place raw
job output reaches disk, and job output routinely echoes tokens - goes
through the same value-shape pass before it's written.

## Audit trail

Separate from execution logs: `audit_events` in PostgreSQL, one row per
administrative action (capacity change, schedule change, manual cleanup,
orphan runner deletion), each with actor/action/target/result/correlation_id.
`GET /api/audit`, redacted the same way. Never holds secrets - `detail` is
redacted before it's written, not just before it's read back.
