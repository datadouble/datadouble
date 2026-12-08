# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Which nodes pods run on: the node selector and tolerations every pod carries."""

import re

import pytest
from pydantic import JsonValue

from datadouble.placement import HOSTNAME, Placement
from datadouble.settings import SettingsError, parse_settings


def placed(**settings: JsonValue) -> Placement:
    return parse_settings(Placement, settings, "the spec's runtime.kubernetes")


def test_nothing_set_places_nothing() -> None:
    nowhere = placed()
    assert nowhere.selector() == {}
    assert not nowhere.one_node()
    assert nowhere.pod_fields() == {}


def test_node_is_shorthand_for_the_hostname_label() -> None:
    node = placed(node="worker-3")
    assert node.selector() == {HOSTNAME: "worker-3"}
    assert node.one_node()
    assert node.pod_fields() == {"nodeSelector": {HOSTNAME: "worker-3"}}
    both = placed(node="worker-3", node_selector={HOSTNAME: "worker-3", "pool": "batch"})
    assert both.selector() == {HOSTNAME: "worker-3", "pool": "batch"}
    assert placed(node_selector={HOSTNAME: "worker-3"}).one_node()
    assert not placed(node_selector={"pool": "batch"}).one_node()


def test_tolerations_keep_only_the_fields_given() -> None:
    tolerations: list[JsonValue] = [
        {"key": "pool", "operator": "Equal", "value": "batch", "effect": "NoSchedule"},
        {"key": "pool", "value": "batch"},
        {"key": "dedicated", "operator": "Exists"},
        {"operator": "Exists"},
        {"key": "node.kubernetes.io/unreachable", "effect": "NoExecute", "tolerationSeconds": 30},
        {"key": "spot", "operator": "Exists", "effect": "PreferNoSchedule"},
        {"key": "pool", "value": ""},
    ]
    fields = placed(node_selector={"pool": "batch"}, tolerations=tolerations).pod_fields()
    assert fields == {"nodeSelector": {"pool": "batch"}, "tolerations": tolerations}


@pytest.mark.parametrize(
    ("settings", "problem"),
    [
        (
            {"node": "worker-3", "node_selector": {HOSTNAME: "worker-4"}},
            "node is worker-3, but node_selector's kubernetes.io/hostname is worker-4",
        ),
        ({"node": ""}, "node: String should have at least 1 character"),
        ({"nodes": "worker-3"}, "nodes: Extra inputs are not permitted"),
        ({"node_selector": {"pool": 7}}, "node_selector.pool: Input should be a valid string"),
        ({"node_selector": {"Pool!": "batch"}}, "node_selector.Pool!.[key]: String should match"),
        ({"node_selector": {"pool": "a b"}}, "node_selector.pool: String should match"),
        ({"tolerations": {"key": "pool"}}, "tolerations: Input should be a valid array"),
        ({"tolerations": [{"value": "batch"}]}, "without a key matches every taint"),
        ({"tolerations": [{"key": "pool", "operator": "Exists", "value": "b"}]}, "takes none"),
        (
            {"tolerations": [{"key": "pool", "tolerationSeconds": 30}]},
            "tolerationSeconds applies only to the NoExecute effect",
        ),
        (
            {"tolerations": [{"key": "pool", "effect": "NoExecute", "tolerationSeconds": -1}]},
            "tolerationSeconds: Input should be greater than or equal to 0",
        ),
        (
            {"tolerations": [{"key": "pool", "operator": "In"}]},
            "operator: Input should be 'Equal' or 'Exists'",
        ),
        (
            {"tolerations": [{"key": "pool", "effect": "NoRun"}]},
            "effect: Input should be 'NoSchedule', 'PreferNoSchedule' or 'NoExecute'",
        ),
        (
            {"tolerations": [{"key": "pool", "toleration_seconds": 30}]},
            "toleration_seconds: Extra inputs are not permitted",
        ),
    ],
)
def test_placement_is_checked(settings: dict[str, JsonValue], problem: str) -> None:
    with pytest.raises(SettingsError, match=re.escape(problem)):
        placed(**settings)
