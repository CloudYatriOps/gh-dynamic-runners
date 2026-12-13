# Contributing to Dynamic Runners

Maintainer / Owner: **@kparmar-winfo** (`karan.parmar@winfosolutions.com`)

Thank you for contributing! Before opening a pull request, please ensure:

1. **Zero Hardcoded Values**: Do not include organization names, domains, tenant IDs, client IDs, hostnames, or credentials in code, tests, or configuration.
2. **Lint & Syntax Checks**:
   ```bash
   ruff check backend/controller/app backend/controller/tests
   node --check frontend/src/app.js
   ```
3. **Test Suite**:
   ```bash
   PYTHONPATH=backend/controller pytest -q backend/controller/tests
   ```
4. **Security Disclosures**: Please report security issues privately to `karan.parmar@winfosolutions.com` rather than opening a public issue.
