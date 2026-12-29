# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

.PHONY: check lint lint-workflows typecheck test page test-js test-page test-integration test-group integration clean-work test-k8s test-btrfs test-ci validate-plugin test-skills seed-salesforce record-salesforce record-salesforce-hidden docs docs-serve screenshots clean

# Everything that must pass before a pull request: lint, types, unit tests.
check: lint lint-workflows typecheck test test-js

lint:
	uv run ruff format --check .
	uv run ruff check .
	uv run python scripts/check_source.py
	uv run python scripts/format_yaml.py --check
	uv run python scripts/reference.py check

# GitHub workflows: actionlint for syntax and shell, zizmor for security; the
# workflows the GitHub Actions adapter writes (its golden files); and that the
# nightly run's generated workflows are current (scripts/nightly.py).
lint-workflows:
	actionlint
	actionlint -config-file ci/github-actions/tests/actionlint.yaml ci/github-actions/tests/golden/*/*.golden
	uv run python scripts/nightly.py check
	uv run python scripts/check_workflows.py
	uvx --from zizmor==1.32.0 zizmor --offline .github/workflows

typecheck:
	uv run mypy
	uv run pyright

# Unit tests on the host, with the 100% coverage gate over the code they can
# reach. Adapter code that needs a database is covered by test-integration.
test:
	uv run pytest -m "not integration and not ci_conformance" --cov=core/src --cov=ci/github-actions/src --cov=ci/gitlab/src --cov=ci/jenkins/src --cov=ci/kubernetes/src --cov=scripts

# The refine session's web view (core/ui, docs/refine-ui.md#build). Its npm
# packages install at the versions package-lock.json pins, and none of them
# runs an install script.
UI := core/ui
UI_PACKAGES := $(UI)/node_modules/.package-lock.json

$(UI_PACKAGES): $(UI)/package.json $(UI)/package-lock.json
	npm ci --prefix $(UI) --ignore-scripts --no-audit --no-fund
	touch $@

# Build the page into the Python package, where a session finds it. Git
# ignores what it writes.
page: $(UI_PACKAGES)
	npm run --prefix $(UI) build

# Lint, type-check, build and test the page. The tests write their coverage
# to core/ui/.coverage/lcov.info, for SonarQube Cloud.
test-js: page
	npm run --prefix $(UI) lint
	npm run --prefix $(UI) typecheck
	npm run --prefix $(UI) test -- --coverage

# Open every part of the built page in a browser, on a refine session over an
# invented shop, and fail on an error or on anything the page's security
# policy blocks. Needs Docker.
test-page: page
	uv run --group screenshots playwright install chromium-headless-shell
	uv run --group screenshots python dev/screenshots/check.py

# The integration suite, in groups (tests/integration-groups.txt), each run as
# the user its engine's copies are served as, with only the Compose services
# it needs. `make test-integration` runs every group and combines their
# coverage into one report with the 100% gate; `make test-group GROUP=mysql`
# runs one, as each CI job does. DOCKER=host uses the host's own Docker daemon
# instead of Docker-in-Docker (compose.host.yaml), as CI does; EXTRA_COMPOSE
# adds Compose files. BUILD=no uses the test image (datadouble-test) already on
# the Docker daemon instead of building it: CI builds it once per run and loads
# it into every job. Reports are copied out of the stopped test container
# rather than bind-mounted.
DOCKER ?= dind
BUILD ?= yes
NO_BUILD := $(filter no,$(BUILD))
HOST_WORK ?= /var/tmp/datadouble-work
EXTRA_COMPOSE ?=
COMPOSE := docker compose -f compose.yaml$(if $(filter host,$(DOCKER)), -f compose.host.yaml)$(foreach file,$(EXTRA_COMPOSE), -f $(file))
DAEMON := $(if $(filter host,$(DOCKER)),,docker)

# The whole suite also runs each CI/CD system's conformance suite (test-ci),
# whose coverage joins the groups' before the combined report and its gate.
CI_SYSTEMS := github-actions gitlab jenkins jenkins-kubernetes kubernetes

test-integration:
	rm -f .reports/.coverage.*
	@$(MAKE) --no-print-directory integration RUN_GROUPS="$$(scripts/integration.sh groups)"
	@for system in $(CI_SYSTEMS); do \
		$(MAKE) --no-print-directory test-ci SYSTEM=$$system COVERAGE_FILE=.reports/.coverage.ci-$$system \
			PYTEST_ARGS="--cov --cov-report= --cov-fail-under=0" || exit 1; \
	done
	REPORTS=.reports COVERAGE="uv run coverage" PYTHON="uv run python" scripts/integration.sh report

test-group:
	@test -n "$(GROUP)" || { echo "name a group: make test-group GROUP=<$$(scripts/integration.sh groups | tr '\n' '|')>"; exit 2; }
	@$(MAKE) --no-print-directory integration RUN_GROUPS="$(GROUP)"

# A group may need no services (salesforce), and `up` with none would start
# them all, so `up` runs only when there are some.
integration:
	mkdir -p .reports
	$(if $(filter host,$(DOCKER)),install -d -m 1777 $(HOST_WORK))
	$(if $(NO_BUILD),,DATADOUBLE_HOST_WORK=$(HOST_WORK) $(COMPOSE) build test)
	$(if $(filter host,$(DOCKER)),$(MAKE) --no-print-directory clean-work)
	services="$(DAEMON) $$(scripts/integration.sh services $(RUN_GROUPS))"; \
	status=0; \
	if [ -n "$$(echo $$services)" ]; then \
		DATADOUBLE_HOST_WORK=$(HOST_WORK) $(COMPOSE) up -d --wait $$services; \
		status=$$?; \
	fi; \
	if [ $$status -eq 0 ]; then \
		DATADOUBLE_HOST_WORK=$(HOST_WORK) $(COMPOSE) run --name $${COMPOSE_PROJECT_NAME:-datadouble}-tests --no-deps test \
			bash -c '/src/scripts/integration.sh test $(RUN_GROUPS)'; \
		status=$$?; \
		docker cp $${COMPOSE_PROJECT_NAME:-datadouble}-tests:/reports/. .reports/ || true; \
		docker rm -f $${COMPOSE_PROJECT_NAME:-datadouble}-tests > /dev/null; \
	fi; \
	DATADOUBLE_HOST_WORK=$(HOST_WORK) $(COMPOSE) down --volumes; \
	exit $$status

# Empty HOST_WORK, where DOCKER=host runs keep temporary files. A failed
# test's directory stays there to be read, until this or the next run; its
# files belong to the engines' users, so the test container removes them as
# root. (Docker-in-Docker runs keep theirs in a volume each run removes.)
clean-work:
	@test ! -d $(HOST_WORK) || DATADOUBLE_HOST_WORK=$(HOST_WORK) \
		docker compose -f compose.yaml -f compose.host.yaml run --rm --no-deps test \
		find $(HOST_WORK) -mindepth 1 -delete

# Opt-in groups that need privileged containers: k3s, and a loop-mounted btrfs.
# EXTRA_COMPOSE adds Compose files here too, such as CI's registry mirror for
# k3s (compose.mirror.yaml).
test-k8s:
	$(COMPOSE) --profile k8s up $(if $(NO_BUILD),,--build) --abort-on-container-exit --exit-code-from test-k8s k3s test-k8s; \
	status=$$?; \
	$(COMPOSE) --profile k8s down --volumes; \
	exit $$status

test-btrfs:
	$(COMPOSE) --profile btrfs up $(if $(NO_BUILD),,--build) --abort-on-container-exit --exit-code-from test-btrfs test-btrfs; \
	status=$$?; \
	$(COMPOSE) --profile btrfs down --volumes; \
	exit $$status

# The CI/CD conformance suite for one system, such as `make test-ci
# SYSTEM=github-actions`: real generated jobs, run in the system's local
# runtime (act for GitHub Actions, GitLab CE and a runner for GitLab, Jenkins
# for Jenkins, Jenkins with Kubernetes agents on kind for jenkins-kubernetes,
# kind with Argo CD for kubernetes) with the Datadouble image built from this
# checkout. Worlds live under CI_WORK, which the Docker daemon must see. A
# system's tests are ci/SYSTEM/tests, unless CI_TESTS_SYSTEM names others.
# SHARD=K/N runs the Kth of N shards of them, balanced by the durations in
# tests/integration-durations.json (scripts/shard.py), as CI does for a
# system whose suite outlasts the other jobs.
CI_IMAGE ?= datadouble:ci-test
CI_WORK ?= /var/tmp
CI_TESTS_jenkins := ci/jenkins/tests --ignore=ci/jenkins/tests/test_jenkins_kubernetes_conformance.py
CI_TESTS_jenkins-kubernetes := ci/jenkins/tests/test_jenkins_kubernetes_conformance.py

test-ci:
	@test -n "$(SYSTEM)" || { echo "name a system: make test-ci SYSTEM=github-actions"; exit 2; }
	docker build --target runtime --tag $(CI_IMAGE) .
	DATADOUBLE_TEST_CI_IMAGE=$(CI_IMAGE) DATADOUBLE_TEST_CI_WORK=$(CI_WORK) \
		$(if $(COVERAGE_FILE),COVERAGE_FILE=$(COVERAGE_FILE)) \
		uv run pytest -p no:cacheprovider -m ci_conformance $(or $(CI_TESTS_$(SYSTEM)),ci/$(SYSTEM)/tests) \
		$(if $(SHARD),--shard $(SHARD) --shard-durations tests/integration-durations.json) $(PYTEST_ARGS)

# The Claude Code plugin: its manifests and skills, and the skill scenarios
# (evals/), run by `claude plugin eval` against a copy of only the plugin's
# files, since the scenarios' sandbox reads the whole plugin directory. The
# scenarios run Claude on your own credential, and `datadouble` from this
# checkout, installed with its own Python inside the copy: the sandbox reads
# only the copy and the directories on PATH, not the home directory, where uv
# keeps .venv's Python. The copy's path is resolved first (macOS's /tmp is a
# symlink to /private/tmp), since the sandbox matches the paths the venv's
# scripts and links name literally. The judge model is pinned because with
# the default model the judge failed on an expired claude.ai login, though
# ANTHROPIC_API_KEY was set. The checkout is installed at the plugin's
# version (SETUPTOOLS_SCM_PRETEND_VERSION): a development version would fail
# the skills' version check and `ci init` (decision 165). EVAL_ARGS adds
# options, such as `--case build-github --runs 1`.
validate-plugin:
	claude plugin validate . --strict

test-skills:
	copy=$$(cd "$$(mktemp -d /tmp/datadouble-plugin.XXXXXX)" && pwd -P); \
	cp -R .claude-plugin skills evals README.md LICENSE "$$copy"/ && \
	SETUPTOOLS_SCM_PRETEND_VERSION="$$(jq -r .version .claude-plugin/plugin.json)" \
	UV_PYTHON_INSTALL_DIR="$$copy/.python" UV_PROJECT_ENVIRONMENT="$$copy/.venv" \
		uv sync --frozen --all-packages --no-dev --no-editable --managed-python --quiet && \
	PATH="$$copy/.venv/bin:$$PATH" claude plugin eval "$$copy" --scaffold \
		--allow-tools Bash Edit Write --trust-plugin --no-publish --ablation none \
		--judge-model claude-haiku-4-5 \
		--output-dir $(CURDIR)/.reports/skills $(EVAL_ARGS); \
	status=$$?; rm -rf "$$copy"; exit $$status

# The Salesforce adapter's cassette (adapters/salesforce/tests/cassettes),
# recorded against an org you have logged in to with `sf org login web
# --alias <alias>`, and scrubbed of tokens, session IDs, instance URLs and
# org IDs before it is written. ORG names the alias; SF_OBJECTS the objects
# to record. The access token goes from `sf` to the recorder through a pipe.
SF_OBJECTS ?= Account,Contact,Opportunity,Case
# plan-subscriptions.json also loads subscriptions, for an org with the
# Subscription__c custom object.
SF_SEED_PLAN ?= plan.json
# Fields, as Object.Field and comma-separated, that field-level security may
# hide from the org user while recording.
SF_HIDDEN ?=
# Loads invented records that look real into an org standing in for a source,
# so the cassette exercises references, empty fields, odd text and data the
# PII scan flags. Each run adds another copy of them.
seed-salesforce:
	@test -n "$(ORG)" || { echo "name an org: make seed-salesforce ORG=<alias>"; exit 2; }
	sf data import tree --plan adapters/salesforce/tests/org/$(SF_SEED_PLAN) --target-org "$(ORG)"

record-salesforce:
	@test -n "$(ORG)" || { echo "name an org: make record-salesforce ORG=<alias>"; exit 2; }
	{ sf org display --target-org "$(ORG)" --json \
		&& sf org auth show-access-token --target-org "$(ORG)" --json; } \
		| uv run python -m datadouble_salesforce.record --objects "$(SF_OBJECTS)" --hidden "$(SF_HIDDEN)" \
			> adapters/salesforce/tests/cassettes/org.json.partial \
		|| { rm -f adapters/salesforce/tests/cassettes/org.json.partial; exit 1; }
	mv adapters/salesforce/tests/cassettes/org.json.partial adapters/salesforce/tests/cassettes/org.json

# Records only the catalog, which fails while field-level security hides
# fields from the org user: record it with the access that shows them removed.
record-salesforce-hidden:
	@test -n "$(ORG)" || { echo "name an org: make record-salesforce-hidden ORG=<alias>"; exit 2; }
	{ sf org display --target-org "$(ORG)" --json \
		&& sf org auth show-access-token --target-org "$(ORG)" --json; } \
		| uv run python -m datadouble_salesforce.record --objects "$(SF_OBJECTS)" --catalog-only \
			> adapters/salesforce/tests/cassettes/org-hidden.json.partial \
		|| { rm -f adapters/salesforce/tests/cassettes/org-hidden.json.partial; exit 1; }
	mv adapters/salesforce/tests/cassettes/org-hidden.json.partial adapters/salesforce/tests/cassettes/org-hidden.json

docs:
	uv run --group docs zensical build --strict

docs-serve:
	uv run --group docs zensical serve

# The documentation's screenshots of the refine session's web view, written to
# docs/assets/refine (docs/project/screenshots.md). It needs Docker, and the
# browser Playwright drives, which the first line installs once. SHOTS names
# some to take, such as SHOTS="regions.png sizes-tab.png"; by default, all.
# Not part of `check`.
SHOTS ?=
screenshots: page
	uv run --group screenshots playwright install chromium-headless-shell
	uv run --group screenshots python dev/screenshots/generate.py $(SHOTS)

clean:
	docker compose down --volumes --remove-orphans
	rm -rf .reports site .coverage coverage.xml
