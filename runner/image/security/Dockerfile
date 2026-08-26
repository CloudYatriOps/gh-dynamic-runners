FROM winfo-gh-runner-platform:latest
USER root
ARG TRIVY_VERSION=0.55.2
ARG GITLEAKS_VERSION=8.21.2
RUN curl -fsSL -o /tmp/trivy.deb https://github.com/aquasecurity/trivy/releases/download/v${TRIVY_VERSION}/trivy_${TRIVY_VERSION}_Linux-64bit.deb && dpkg -i /tmp/trivy.deb && rm /tmp/trivy.deb
RUN curl -fsSL -o /tmp/gitleaks.tgz https://github.com/gitleaks/gitleaks/releases/download/v${GITLEAKS_VERSION}/gitleaks_${GITLEAKS_VERSION}_linux_x64.tar.gz && tar -xzf /tmp/gitleaks.tgz -C /usr/local/bin gitleaks && rm /tmp/gitleaks.tgz
USER runner
