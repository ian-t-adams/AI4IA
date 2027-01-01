# AI4IA backend image (Python FastAPI on Azure Container Apps).
# Build context is app/api (see azure.yaml); the model catalog is bundled into
# the package by scripts/gen-model-catalog.py before build.
#
# ---------------------------------------------------------------------------
# Base image is pinned to an immutable DIGEST, not just the moving `3.12-alpine`
# tag (audit finding P1-7). A tag is a mutable pointer: docker-build.yml
# resolves it when the PR runs and `azd deploy` resolves it again later, so the
# image CI proved and the image production runs can be different builds of
# different Python patch releases with no diff anywhere in the repo to show it.
# With the digest present, the two builds use the same base bytes or the pull fails.
#
# The TAG is kept in the reference alongside the digest on purpose: it is what
# Dependabot's docker ecosystem tracks (its `FROM_LINE` regex parses
# `image:tag@sha256:...` and `UpdateChecker#updated_requirements` rewrites the
# tag and the digest together), and it keeps major.minor legible to a human.
#
# Do NOT assume the digest keeps itself fresh. dependabot-core suppresses a
# digest-only refresh of an UNCHANGED comparable tag behind the server-side
# `docker_digest_only_update_suppression` experiment, whose state is not
# observable from this repo -- and `3.12-alpine` is a floating tag whose NAME
# never changes, so if that experiment is on, no PR is ever opened here.
# Treat refreshing this digest as a manual audit step.
#
# Reviewed 2026-11-15: sha256:c5ba3dee... is the official Python 3.12.16 /
# Alpine 3.24 OCI index. Raw-body SHA-256 and the registry header agree.
# Debian slim's unfixed HIGH findings require a distro change, not an exclusion.
# APK updates below remain inventoried; the final-image scan is authoritative.
#
# To refresh:
#   docker buildx imagetools inspect python:3.12-alpine --format '{{json .Manifest.Digest}}'
#
# That prints the MANIFEST LIST (OCI image index) digest, which is the only
# correct value here -- verified: for this tag it returns exactly the digest
# pinned above, and `--format '{{.Manifest.MediaType}}'` on the same reference
# returns `application/vnd.oci.image.index.v1+json`.
#
# Two ways to get a PLATFORM-SPECIFIC digest by accident, both of which look
# identical in shape and neither of which CI can catch (docker-build runs on
# amd64, so an amd64-only pin passes every check):
#
#   1. `docker inspect` on a locally pulled image. The daemon only ever holds
#      the manifest for ITS platform, so RepoDigests/Id give you the amd64
#      digest, not the index. This is the likelier mistake, because
#      `docker inspect` is the more familiar command.
#   2. Copying from the `Manifests:` block that bare
#      `docker buildx imagetools inspect python:3.12-slim` prints underneath
#      the index digest -- one entry per platform, not the shared index.
#
# Either mistake makes the image unbuildable on every other architecture, and
# it fails confusingly: a local `azd deploy` from an arm64 Mac reports a
# manifest/platform mismatch that never mentions the pin.
#
# A wrong digest fails docker-build.yml on the PR that introduces it;
# scripts/tests/test_base_image_pins.py fails if the pin is dropped altogether.
#
# Keep the MAJOR.MINOR in sync with app-ci.yml's actions/setup-python version
# and the invariant documented in AGENTS.md ("CI uses Python 3.12"). Bump it
# deliberately alongside a CI version update (and note the reason here), not
# via an unreviewed Dependabot major-version merge: see AI4IA#187 for a
# base-image drift that reached python:3.14-slim without an image test.
# Production warning reports prompted the review, but the audit did not
# establish that Python 3.14 caused those warnings.
# ---------------------------------------------------------------------------
FROM python:3.12-alpine@sha256:f78d4aeebc7903c6a445e7480e2d765dc0f67e6d235564e66f1f556172e60612 AS base

# Preserve native C++ wheel dependencies and the system TZif workflow contract.
# Upgrade the base's fixable krb5-libs findings without deleting its APK inventory.
# libcrypto3/libssl3 repair CVE-2026-124709 (HIGH, OpenSSL): Alpine v3.25 main
# publishes 3.5.10-r0, fixing the base's installed 3.5.9-r0.
# busybox/busybox-binsh/ssl_client repair CVE-2026-140044 (HIGH): Alpine v3.25
# main publishes 1.38.0-r13; the earlier 1.38.0-r9 pin is superseded and no
# longer in the index.
# krb5-libs repairs CVE-2026-137717 (HIGH): 1.22.5-r0 is the current v3.25 revision;
# 1.22.4-r0 is superseded and no longer in the index.
# sqlite-libs retains the CVE-2026-119586 (HIGH) fix; Alpine v3.25 replaced 3.54.1-r1 with 3.54.1-r2.
RUN apk add --no-cache \
    busybox=1.38.0-r13 \
    busybox-binsh=1.38.0-r13 \
    krb5-libs=1.22.5-r0 \
    libcrypto3=3.5.10-r0 \
    libssl3=3.5.10-r0 \
    libstdc++=15.2.0-r9 \
    sqlite-libs=3.54.1-r2 \
    ssl_client=1.38.0-r13 \
    tzdata=2026f-r0

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8080

WORKDIR /app

FROM base AS build

# Keep this default aligned with app-ci.yml's UV_VERSION; the coupling is tested.
ARG UV_VERSION=0.12.10
ENV UV_PYTHON_DOWNLOADS=never \
    UV_PYTHON=/usr/local/bin/python \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_DEFAULT_INDEX=https://pypi.org/simple \
    UV_NO_CONFIG=1 \
    UV_NO_CACHE=1

RUN python -m pip install "uv==${UV_VERSION}"

# --frozen alone accepts a stale manifest. Check first without network resolution;
# a missing lock also fails COPY. Neither path may regenerate the committed lock.
COPY pyproject.toml uv.lock README.md ./
RUN uv lock --check --offline \
    && uv sync --frozen --no-dev --no-default-groups --no-install-project --no-build

COPY src ./src
RUN uv sync --frozen --no-dev --no-default-groups --no-editable

FROM base AS runtime

ENV PATH="/opt/venv/bin:$PATH"
# Copy only the installed, non-editable runtime, not uv, its cache, or build inputs.
# Root ownership keeps the application user from rewriting installed dependencies.
COPY --from=build /opt/venv /opt/venv

EXPOSE 8080

# Non-root runtime.
RUN adduser -D -u 10001 appuser
USER appuser

CMD ["sh", "-c", "exec uvicorn ai4ia_api.main:app --host 0.0.0.0 --port ${PORT}"]
