# Security

- Use private repositories and restrict repository access per runner group.
- Use a GitHub App rather than a user PAT.
- Keep the private key and `.env` outside Git.
- Validate webhook HMAC signatures. This controller rejects unsigned or invalid requests.
- The Docker socket grants powerful host access. Only trusted workflows should use these runners.
- Host authentication is mounted from `/home/oci`. Mount only required paths and prefer read-only mounts.
- Do not allow untrusted fork pull requests to execute on this host.
- Review workflow changes with branch protection and CODEOWNERS.

## Authentication path compatibility

OCI and kube files are mounted at their original `/home/oci` paths so absolute key and certificate paths inside existing configuration remain valid. AWS, Azure, Docker and ArgoCD profiles are mounted into the runner home at their conventional locations.
