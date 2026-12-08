# Third Party Notices

AI4IA depends on third-party open-source software through its application packages, container base images, and GitHub Actions. This file highlights the notable sources; package managers and lock files remain the dependency-level source of truth.

## Application dependencies

- `app/web` uses Next.js, React, TypeScript, ESLint, Vitest, Testing Library, MSAL browser packages, and their transitive npm dependencies. See `app/web/package.json` and `app/web/package-lock.json`.
- `app/api` uses FastAPI, Pydantic, httpx, Azure SDKs, PyJWT, Durable Task, Web IQ, OpenTelemetry/Azure Monitor packages, pytest, ruff, pyright, and their transitive Python dependencies. See `app/api/pyproject.toml` and `app/api/uv.lock`.

## Tooling, containers, and actions

- Container images are based on Python Alpine images and Node Alpine images as declared in Dockerfiles.
- GitHub Actions workflows use pinned actions and tools such as CodeQL, Trivy, gitleaks, actionlint, PSScriptAnalyzer, hadolint, yamllint, Bicep, and check-jsonschema.

This notice is not a generated software bill of materials. For release or redistribution, generate dependency-specific license reports from the lock files and image manifests.
