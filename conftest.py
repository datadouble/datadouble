# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Hooks for every test run: ``--shard`` (scripts/shard.py), and the boundary mark."""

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
    """An empty model list, so discover runs the detectors alone (decision 181).

    Without it, discover would start the built-in span model's container. Tests
    of model labelling give discover a list of their own.
    """
    listed = tmp_path_factory.mktemp("models") / "models.yml"
    listed.write_text("[]\n", encoding="utf-8")
    monkeypatch.setenv("DATADOUBLE_MODELS", str(listed))
