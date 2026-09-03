# Minimal GitHub Actions runner. Base profile: run a job, nothing more.
#
# Deliberately excluded: azure-cli, aws-cli, oci-cli, terraform, helm,
# helmfile, helm-docs, argocd, kubectl, docker.io. Every one of those was in
# the old single image, which is why it was multi-gigabyte. Tools belong in the
# profile that needs them, not in the base every job pays to pull.
#
# The runner tarball itself plus installdependencies.sh is the irreducible
# floor here (~250MB); the rest is kept as thin as the runner allows.
FROM ubuntu:24.04

ARG RUNNER_VERSION=2.337.0
ARG TERRAFORM_VERSION=1.9.5
ARG TARGETARCH=x64
ENV DEBIAN_FRONTEND=noninteractive

# ca-certificates+curl to fetch and to talk to GitHub over TLS; git is required
# by actions/checkout; the rest is what installdependencies.sh needs.
# libicu74: not pulled in by installdependencies.sh on 24.04, but required
# by the .NET runner binary's globalization support - without it the runner
# process crashes on startup (FailFast, exit 134).
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      ca-certificates curl git jq libicu74 python3 python3-pip unzip wget \
 && mkdir -p -m 755 /etc/apt/keyrings \
 && wget -qO- https://cli.github.com/packages/githubcli-archive-keyring.gpg | tee /etc/apt/keyrings/githubcli-archive-keyring.gpg > /dev/null \
 && chmod go+r /etc/apt/keyrings/githubcli-archive-keyring.gpg \
 && echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" | tee /etc/apt/sources.list.d/github-cli.list > /dev/null \
 && apt-get update \
 && apt-get install -y --no-install-recommends gh \
 && curl -fsSL -o /tmp/terraform.zip "https://releases.hashicorp.com/terraform/${TERRAFORM_VERSION}/terraform_${TERRAFORM_VERSION}_linux_amd64.zip" \
 && unzip -q /tmp/terraform.zip -d /usr/local/bin/ \
 && chmod +x /usr/local/bin/terraform \
 && rm -f /tmp/terraform.zip \
 && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*

RUN useradd --uid 10001 --create-home --shell /bin/bash runner
WORKDIR /home/runner/actions-runner

RUN curl -fsSL -o runner.tgz \
      "https://github.com/actions/runner/releases/download/v${RUNNER_VERSION}/actions-runner-linux-${TARGETARCH}-${RUNNER_VERSION}.tar.gz" \
 && tar -xzf runner.tgz \
 && rm runner.tgz \
 && ./bin/installdependencies.sh \
 && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/* /tmp/*

COPY entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh && ln -s /home/runner /home/oci && chown -R runner:runner /home/runner

# No sudo, and not in the docker group. The old image gave the runner user
# NOPASSWD:ALL plus docker group membership, which together with the socket
# mount was host root for any job.
USER runner
ENV HOME=/home/runner
ENTRYPOINT ["/entrypoint.sh"]
