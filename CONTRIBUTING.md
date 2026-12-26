# Contributing to Dynamic Runners

Thank you for contributing! Every change must come through a pull request targeting `main` and pass all required CI checks before merging.

Before opening a pull request, please ensure:

1. **Zero Hardcoded Values**: Do not include organization names, domains, tenant IDs, client IDs, hostnames, usernames, or credentials in code, tests, docs, or configuration.
2. **Lint & Syntax Checks**:
   ```bash
   ruff check backend/controller/app backend/controller/tests
   node --check frontend/src/app.js
   ```
3. **Test Suite**:
   ```bash
   PYTHONPATH=backend/controller pytest -q backend/controller/tests
   ```
4. **Security Disclosures**: Please report security vulnerabilities privately via GitHub Security Advisories on this repository rather than opening a public issue.
