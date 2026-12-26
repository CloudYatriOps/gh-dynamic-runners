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
ARG TERRAFORM_VERSION=1.17.3
ARG HELM_VERSION=3.22.2
ARG LIQUIBASE_VERSION=5.0.5
ARG KUBECONFORM_VERSION=0.8.0
ARG KUBECTL_VALIDATE_VERSION=0.0.4
ARG TRIVY_VERSION=0.77.0
ARG TARGETARCH=x64
ENV DEBIAN_FRONTEND=noninteractive

# ca-certificates+curl to fetch and to talk to GitHub over TLS; git is required
# by actions/checkout; the rest is what installdependencies.sh needs.
# libicu74: not pulled in by installdependencies.sh on 24.04, but required
# by the .NET runner binary's globalization support - without it the runner
# process crashes on startup (FailFast, exit 134).
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      acl ca-certificates curl git jq libicu74 python3 python3-pip python3-venv unzip wget gnupg apt-transport-https lsb-release sudo postgresql-client openjdk-21-jre-headless \
 && mkdir -p -m 755 /etc/apt/keyrings \
 && wget -qO- https://cli.github.com/packages/githubcli-archive-keyring.gpg | tee /etc/apt/keyrings/githubcli-archive-keyring.gpg > /dev/null \
 && chmod go+r /etc/apt/keyrings/githubcli-archive-keyring.gpg \
 && echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/githubcli-archive-keyring.gpg] https://cli.github.com/packages stable main" | tee /etc/apt/sources.list.d/github-cli.list > /dev/null \
 && curl -fsSL https://download.docker.com/linux/ubuntu/gpg | gpg --dearmor -o /etc/apt/keyrings/docker.gpg \
 && chmod go+r /etc/apt/keyrings/docker.gpg \
 && echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu noble stable" | tee /etc/apt/sources.list.d/docker.list > /dev/null \
 && curl -fsSL https://packages.microsoft.com/keys/microsoft.asc | gpg --dearmor -o /etc/apt/keyrings/microsoft.gpg \
 && chmod go+r /etc/apt/keyrings/microsoft.gpg \
 && echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/microsoft.gpg] https://packages.microsoft.com/repos/azure-cli/ noble main" | tee /etc/apt/sources.list.d/azure-cli.list > /dev/null \
 && apt-get update \
 && apt-get install -y --no-install-recommends gh docker-ce-cli docker-buildx-plugin docker-compose-plugin azure-cli \
 && curl -fsSL -o /tmp/terraform.zip "https://releases.hashicorp.com/terraform/${TERRAFORM_VERSION}/terraform_${TERRAFORM_VERSION}_linux_amd64.zip" \
 && unzip -q /tmp/terraform.zip -d /usr/local/bin/ \
 && chmod +x /usr/local/bin/terraform \
 && rm -f /tmp/terraform.zip \
 # Install AWS CLI v2
 && curl -fsSL "https://awscli.amazonaws.com/awscli-exe-linux-x86_64.zip" -o /tmp/awscliv2.zip \
 && unzip -q /tmp/awscliv2.zip -d /tmp/ \
 && /tmp/aws/install \
 && rm -rf /tmp/aws /tmp/awscliv2.zip \
  # Install OCI CLI in isolated virtual environment to prevent Ubuntu 24.04 distutils-precedence conflicts
  && python3 -m venv /opt/oci-cli-venv \
  && /opt/oci-cli-venv/bin/pip install --no-cache-dir oci-cli \
  && ln -sf /opt/oci-cli-venv/bin/oci /usr/local/bin/oci \
 # Install kubectl
 && curl -fsSL -o /usr/local/bin/kubectl "https://dl.k8s.io/release/$(curl -L -s https://dl.k8s.io/release/stable.txt)/bin/linux/amd64/kubectl" \
 && chmod +x /usr/local/bin/kubectl \
 # Install Helm (pinned release tarball instead of curl|bash so failures abort the build)
 && curl -fsSL --retry 5 --retry-delay 2 -o /tmp/helm.tar.gz "https://get.helm.sh/helm-v${HELM_VERSION}-linux-amd64.tar.gz" \
 && tar -xzf /tmp/helm.tar.gz -C /tmp linux-amd64/helm \
 && mv /tmp/linux-amd64/helm /usr/local/bin/helm \
 && chmod +x /usr/local/bin/helm \
 && rm -rf /tmp/helm.tar.gz /tmp/linux-amd64 \
 # Install Helmfile
 && curl -fsSL -o /tmp/helmfile.tar.gz "https://github.com/helmfile/helmfile/releases/download/v0.169.2/helmfile_0.169.2_linux_amd64.tar.gz" \
 && tar -xzf /tmp/helmfile.tar.gz -C /usr/local/bin helmfile \
 && chmod +x /usr/local/bin/helmfile \
 && rm -f /tmp/helmfile.tar.gz \
 # Install helm-docs
 && curl -fsSL -o /tmp/helm-docs.tar.gz "https://github.com/norwoodj/helm-docs/releases/download/v1.14.2/helm-docs_1.14.2_Linux_x86_64.tar.gz" \
 && tar -xzf /tmp/helm-docs.tar.gz -C /usr/local/bin helm-docs \
 && chmod +x /usr/local/bin/helm-docs \
 && rm -f /tmp/helm-docs.tar.gz \
 # Install ArgoCD CLI
 && curl -fsSL -o /usr/local/bin/argocd "https://github.com/argoproj/argo-cd/releases/latest/download/argocd-linux-amd64" \
 && chmod +x /usr/local/bin/argocd \
 # Install Liquibase CLI
 && mkdir -p /opt/liquibase \
 && curl -fsSL -o /tmp/liquibase.tar.gz "https://github.com/liquibase/liquibase/releases/download/v${LIQUIBASE_VERSION}/liquibase-${LIQUIBASE_VERSION}.tar.gz" \
 && tar -xzf /tmp/liquibase.tar.gz -C /opt/liquibase \
 && ln -sf /opt/liquibase/liquibase /usr/local/bin/liquibase \
 && rm -f /tmp/liquibase.tar.gz \
 # Install kubeconform
 && curl -fsSL -o /tmp/kubeconform.tar.gz "https://github.com/yannh/kubeconform/releases/download/v${KUBECONFORM_VERSION}/kubeconform-linux-amd64.tar.gz" \
 && tar -xzf /tmp/kubeconform.tar.gz -C /usr/local/bin kubeconform \
 && chmod +x /usr/local/bin/kubeconform \
 && rm -f /tmp/kubeconform.tar.gz \
 # Install kubectl-validate
 && curl -fsSL -o /tmp/kubectl-validate.tar.gz "https://github.com/kubernetes-sigs/kubectl-validate/releases/download/v${KUBECTL_VALIDATE_VERSION}/kubectl-validate_linux_amd64.tar.gz" \
 && tar -xzf /tmp/kubectl-validate.tar.gz -C /usr/local/bin kubectl-validate \
 && chmod +x /usr/local/bin/kubectl-validate \
 && rm -f /tmp/kubectl-validate.tar.gz \
 # Install Trivy
 && curl -fsSL -o /tmp/trivy.tar.gz "https://github.com/aquasecurity/trivy/releases/download/v${TRIVY_VERSION}/trivy_${TRIVY_VERSION}_Linux-64bit.tar.gz" \
 && tar -xzf /tmp/trivy.tar.gz -C /usr/local/bin trivy \
 && chmod +x /usr/local/bin/trivy \
 && rm -f /tmp/trivy.tar.gz \
 # Ensure all CLI tools and Python venv are world readable and executable by runner user
 && chmod -R a+rX /opt/oci-cli-venv /opt/liquibase /usr/local/bin /usr/local/aws-cli \
 && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/*

RUN groupadd -f docker \
 && groupadd -g 10001 runner \
 && useradd --uid 10001 --gid 10001 --groups docker --create-home --shell /bin/bash runner \
 && echo "runner ALL=(ALL) NOPASSWD:ALL" >> /etc/sudoers.d/runner \
 && chmod 0440 /etc/sudoers.d/runner
WORKDIR /home/runner/actions-runner

RUN curl -fsSL -o runner.tgz \
      "https://github.com/actions/runner/releases/download/v${RUNNER_VERSION}/actions-runner-linux-${TARGETARCH}-${RUNNER_VERSION}.tar.gz" \
 && tar -xzf runner.tgz \
 && rm runner.tgz \
 && ./bin/installdependencies.sh \
 && rm -rf /var/lib/apt/lists/* /var/cache/apt/archives/* /tmp/*

COPY entrypoint.sh /entrypoint.sh
COPY docker-wrapper.sh /usr/local/bin/docker
RUN chmod +x /entrypoint.sh /usr/local/bin/docker && chown -R runner:runner /home/runner

# Standard GitHub runner user with passwordless sudo for workflow step package installations.
# Docker socket remains unmounted to prevent host escape.
USER runner
ENV HOME=/home/runner
ENTRYPOINT ["/entrypoint.sh"]

