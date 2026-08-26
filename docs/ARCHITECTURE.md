# Architecture

```text
PR/push -> workflow job queued -> organisation webhook -> NGINX -> controller
                                                        -> Docker API
                                                        -> ephemeral runner container
                                                        -> temporary registration in winfotest/psai/oci
                                                        -> job executes once
                                                        -> runner exits, logs archived, container removed
```

The controller itself is not a runner. It validates the webhook HMAC signature, deduplicates delivery IDs, reads job labels, selects a runner group and image, obtains a short-lived registration token, and starts one ephemeral container.

Routing labels:

- `winfo-dynamic`: controller opt-in
- `winfo-group-winfotest`, `winfo-group-psai`, `winfo-group-oci`: group selection
- `winfo-image-security`: optional security image selection
