# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Hooks for every test run: ``--shard`` (scripts/shard.py), and the boundary mark."""

import fcntl
from collections.abc import Generator

import pytest
from shard import pytest_addoption, pytest_collection_modifyitems, pytest_configure

__all__ = ["pytest_addoption", "pytest_collection_modifyitems", "pytest_configure"]


@pytest.fixture(autouse=True)
def inside_the_boundary(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests read only their own fixtures, so every test runs marked as inside (decision 98).

    The unit tests run on GitHub's hosted runners, which say so in
    ``RUNNER_ENVIRONMENT``; tests of the hosted-runner refusal set it themselves.
    """
    monkeypatch.setenv("DATADOUBLE_BOUNDARY", "inside")
    monkeypatch.delenv("RUNNER_ENVIRONMENT", raising=False)


@pytest.fixture(autouse=True)
def no_models(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """An empty model list, so a survey runs the detectors alone (decision 181).

    Without it, a survey would start the built-in span model's container. Tests
    of model labelling give the survey a list of their own.
    """
    listed = tmp_path_factory.mktemp("models") / "models.yml"
    listed.write_text("[]\n", encoding="utf-8")
    monkeypatch.setenv("DATADOUBLE_MODELS", str(listed))


@pytest.fixture(autouse=True)
def server_wide_tests_run_alone(
    request: pytest.FixtureRequest, tmp_path_factory: pytest.TempPathFactory
) -> Generator[None]:
    """A test marked ``server_wide`` runs while no other integration test does.

    Integration groups run their tests in parallel (pytest-xdist), all against
    the same source servers. A test that changes what every database on a
    server sees, such as installing a MySQL plugin, which every catalog lists,
    holds an exclusive lock on a file all workers share; every other
    integration test holds it shared. A waiting exclusive holder first takes
    the gate, which shared holders pass through, so a steady stream of other
    tests can't keep it waiting.
    """
    if request.node.get_closest_marker("integration") is None:
        yield
        return
    # Each worker's base directory is popen-gwN, inside the run's own.
    shared = tmp_path_factory.getbasetemp().parent
    exclusive = request.node.get_closest_marker("server_wide") is not None
    with (
        (shared / "server-wide.gate").open("a") as gate,
        (shared / "server-wide.lock").open("a") as lock,
    ):
        fcntl.flock(gate, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        fcntl.flock(lock, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
        if not exclusive:
            fcntl.flock(gate, fcntl.LOCK_UN)
        yield
