# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

# Stages:
#   page       the refine session's web view, built from core/ui
#   builder    Datadouble and every first-party adapter, for the runtime image
#   tools      the programs Datadouble drives: the docker command and kubectl
#              (container runtimes and Kubernetes adapters) and cosign (signing)
#   test       the workspace with its development tools on top of tools; runs
#              the test suite as an unprivileged user (docker compose)
#   runtime    the published image: Datadouble, its adapters and those tools
#
# Engine software (servers, dump and restore tools) is not installed anywhere:
# it runs in the engine vendor's own images, through a container runtime.
# Base images are pinned by digest; Dependabot keeps them current.

FROM ghcr.io/astral-sh/uv:0.14.0@sha256:63f073253f2826c7776cfd6072c08003422c4ada0ed87c7edc734ad2358f2c7f AS uv

FROM python:3.15-slim-trixie@sha256:08a4c22c92b79ec821a7ad49768480039ee5b7accac3955228e75366e30abc8e AS base
COPY --from=uv /uv /uvx /usr/local/bin/
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_FROZEN=1
WORKDIR /src

FROM node:24-trixie-slim@sha256:fc3d17e5f2086c620cceb5410af6a7b1e44e6e3079865fbd991101784c896fe6 AS page
WORKDIR /src/core/ui
COPY core/ui/package.json core/ui/package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund
COPY core/ui/ ./
RUN npm run build

FROM base AS builder
ENV UV_PROJECT_ENVIRONMENT=/opt/datadouble
# The packages take their version from Git (decision 165), which the build
# context leaves out, so the release workflow passes the tag's version in.
# Without it the packages are a development version, 0.0.0.dev0.
ARG DATADOUBLE_VERSION=0.0.0.dev0
COPY pyproject.toml uv.lock ./
COPY core/ core/
COPY --from=page /src/core/src/datadouble/survey/page/ core/src/datadouble/survey/page/
COPY adapters/ adapters/
COPY ci/ ci/
COPY conformance/ conformance/
RUN SETUPTOOLS_SCM_PRETEND_VERSION="$DATADOUBLE_VERSION" uv sync --no-dev --no-editable --package datadouble \
        --package datadouble-btrfs --package datadouble-docker --package datadouble-kubernetes \
        --package datadouble-mongodb --package datadouble-mssql --package datadouble-mysql --package datadouble-oracle --package datadouble-postgres --package datadouble-redis --package datadouble-elasticsearch --package datadouble-opensearch --package datadouble-files --package datadouble-salesforce --package datadouble-s3 --package datadouble-http \
        --package datadouble-vault --package datadouble-github-actions --package datadouble-gitlab --package datadouble-jenkins --package datadouble-argocd

FROM base AS tools
# The docker command (static), kubectl and cosign, all pinned.
COPY --from=docker:29-cli@sha256:2357639ad1ea7d0194134bf3292622fd4e562483966ed674e5d7c945b5f3b28d \
    /usr/local/bin/docker /usr/local/bin/docker
ADD --chmod=0755 \
    --checksum=sha256:c04487523e7aa7d1493f7808174c899db93d7a9cf57531420cd76b9bd415f8f4 \
    https://dl.k8s.io/release/v1.37.2/bin/linux/amd64/kubectl \
    /usr/local/bin/kubectl
ADD --chmod=0755 \
    --checksum=sha256:424e2c97d0b45fd7a6b608a87f090f35633f4c23ece5f092d48bba11aaf4bbfa \
    https://github.com/sigstore/cosign/releases/download/v3.1.4/cosign-linux-amd64 \
    /usr/local/bin/cosign

FROM tools AS test
# git for the source checker's tests, btrfs-progs for the btrfs replicate adapter.
RUN apt-get update \
    && apt-get install --yes --no-install-recommends btrfs-progs git \
    && rm -rf /var/lib/apt/lists/*
# The suite is built as an ordinary user. /work is where the Compose file
# mounts the volume shared with the Docker-in-Docker daemon; every test user
# writes there, and Docker fills a new volume from this directory.
RUN useradd --uid 10001 --user-group --create-home --shell /usr/sbin/nologin tester \
    && install --directory --owner tester --group tester /src /reports \
    && install --directory --mode 1777 /work
USER tester
COPY --chown=tester:tester pyproject.toml uv.lock ./
COPY --chown=tester:tester core/pyproject.toml core/README.md core/LICENSE core/
COPY --chown=tester:tester core/src/datadouble/__init__.py core/src/datadouble/
COPY --chown=tester:tester adapters/btrfs/pyproject.toml adapters/btrfs/README.md adapters/btrfs/LICENSE adapters/btrfs/
COPY --chown=tester:tester adapters/docker/pyproject.toml adapters/docker/README.md adapters/docker/LICENSE adapters/docker/
COPY --chown=tester:tester adapters/mongodb/pyproject.toml adapters/mongodb/README.md adapters/mongodb/LICENSE adapters/mongodb/
COPY --chown=tester:tester adapters/kubernetes/pyproject.toml adapters/kubernetes/README.md adapters/kubernetes/LICENSE adapters/kubernetes/
COPY --chown=tester:tester adapters/mssql/pyproject.toml adapters/mssql/README.md adapters/mssql/LICENSE adapters/mssql/
COPY --chown=tester:tester adapters/mysql/pyproject.toml adapters/mysql/README.md adapters/mysql/LICENSE adapters/mysql/
COPY --chown=tester:tester adapters/oracle/pyproject.toml adapters/oracle/README.md adapters/oracle/LICENSE adapters/oracle/
COPY --chown=tester:tester adapters/postgres/pyproject.toml adapters/postgres/README.md adapters/postgres/LICENSE adapters/postgres/
COPY --chown=tester:tester adapters/redis/pyproject.toml adapters/redis/README.md adapters/redis/LICENSE adapters/redis/
COPY --chown=tester:tester adapters/elasticsearch/pyproject.toml adapters/elasticsearch/README.md adapters/elasticsearch/LICENSE adapters/elasticsearch/
COPY --chown=tester:tester adapters/opensearch/pyproject.toml adapters/opensearch/README.md adapters/opensearch/LICENSE adapters/opensearch/
COPY --chown=tester:tester adapters/files/pyproject.toml adapters/files/README.md adapters/files/LICENSE adapters/files/
COPY --chown=tester:tester adapters/salesforce/pyproject.toml adapters/salesforce/README.md adapters/salesforce/LICENSE adapters/salesforce/
COPY --chown=tester:tester adapters/s3/pyproject.toml adapters/s3/README.md adapters/s3/LICENSE adapters/s3/
COPY --chown=tester:tester adapters/http/pyproject.toml adapters/http/README.md adapters/http/LICENSE adapters/http/
COPY --chown=tester:tester adapters/vault/pyproject.toml adapters/vault/README.md adapters/vault/LICENSE adapters/vault/
COPY --chown=tester:tester ci/github-actions/pyproject.toml ci/github-actions/README.md ci/github-actions/LICENSE ci/github-actions/
COPY --chown=tester:tester ci/gitlab/pyproject.toml ci/gitlab/README.md ci/gitlab/LICENSE ci/gitlab/
COPY --chown=tester:tester ci/jenkins/pyproject.toml ci/jenkins/README.md ci/jenkins/LICENSE ci/jenkins/
COPY --chown=tester:tester ci/kubernetes/pyproject.toml ci/kubernetes/README.md ci/kubernetes/LICENSE ci/kubernetes/
COPY --chown=tester:tester conformance/pyproject.toml conformance/README.md conformance/LICENSE conformance/
RUN uv sync --no-install-workspace
COPY --chown=tester:tester . .
RUN uv sync
# The suite runs each group as the user its engine's copies are served as
# (decision 86), so the container starts as root to switch to each, and git
# must accept a checkout another user owns. `make` names the groups to run.
USER root
RUN git config --system --add safe.directory '*'
CMD ["/src/scripts/integration.sh"]

FROM tools AS runtime
LABEL org.opencontainers.image.source=https://github.com/datadouble/datadouble \
      org.opencontainers.image.description="Realistic, safe copies of production data for development and testing" \
      org.opencontainers.image.licenses=MIT
RUN useradd --uid 10001 --user-group --no-create-home --shell /usr/sbin/nologin datadouble
COPY --from=builder /opt/datadouble /opt/datadouble
ENV PATH=/opt/datadouble/bin:$PATH
USER 10001:10001
ENTRYPOINT ["datadouble"]
CMD ["--help"]
