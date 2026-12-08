# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Which nodes Datadouble's pods run on: node selectors and tolerations.

Many clusters keep workloads apart with taints, such as one pool of nodes per
team, each tainted ``pool=<name>:NoSchedule``. A pod runs on a tainted node
only if it tolerates the taint, and a node selector picks the nodes it may
run on, such as the one pool that can reach a source database.

These settings live on the ``kubernetes`` runtime, and every pod Datadouble
defines carries them: the runtime's engine pods, and the pods ``ci init``
writes for the jobs themselves (Jenkins' Kubernetes agents, the Argo CD
chart's). ``node`` is shorthand for a single host, the node selector
``kubernetes.io/hostname: <node>``. Tolerations take Kubernetes' own form,
and a field left out of one is left out of the pods too.
"""

from enum import StrEnum
from typing import Annotated, Self

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints, model_validator

HOSTNAME = "kubernetes.io/hostname"
"""The node label ``node`` selects on."""

_LABEL_NAME = r"[A-Za-z0-9]([-A-Za-z0-9_.]{0,61}[A-Za-z0-9])?"
_LABEL_KEY = rf"^([a-z0-9]([-a-z0-9.]{{0,251}}[a-z0-9])?/)?{_LABEL_NAME}$"
_LABEL_VALUE = rf"^({_LABEL_NAME})?$"

LabelKey = Annotated[str, StringConstraints(pattern=_LABEL_KEY)]
"""A Kubernetes label key, such as ``pool`` or ``kubernetes.io/hostname``."""
LabelValue = Annotated[str, StringConstraints(pattern=_LABEL_VALUE)]
"""A Kubernetes label value, which may be empty."""

PLACEMENT_FIELDS = ("node", "node_selector", "tolerations")
"""The ``kubernetes`` runtime's settings that say which nodes pods run on."""


class Operator(StrEnum):
    """How a toleration matches a taint's value."""

    EQUAL = "Equal"
    """The taint's value must equal the toleration's: Kubernetes' default."""
    EXISTS = "Exists"
    """Any value matches; without a key, any taint does."""


class Effect(StrEnum):
    """What a taint does to pods that don't tolerate it."""

    NO_SCHEDULE = "NoSchedule"
    PREFER_NO_SCHEDULE = "PreferNoSchedule"
    NO_EXECUTE = "NoExecute"


class Toleration(BaseModel):
    """One toleration, in Kubernetes' own form."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    key: LabelKey | None = None
    """The taint's key; left out, the toleration matches every key, with ``Exists``."""
    operator: Operator | None = None
    """``Equal`` (Kubernetes' default when left out) or ``Exists``."""
    value: LabelValue | None = None
    """The taint's value, for ``Equal``."""
    effect: Effect | None = None
    """The taint's effect; left out, the toleration matches every effect."""
    toleration_seconds: int | None = Field(default=None, ge=0, alias="tolerationSeconds")
    """How long a pod stays on a node once a ``NoExecute`` taint is added."""

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        exists = self.operator is Operator.EXISTS
        if self.key is None and not exists:
            message = "a toleration without a key matches every taint, so it must use Exists"
            raise ValueError(message)
        if exists and self.value is not None:
            message = "a toleration with Exists matches any value, so it takes none"
            raise ValueError(message)
        if self.toleration_seconds is not None and self.effect is not Effect.NO_EXECUTE:
            message = "tolerationSeconds applies only to the NoExecute effect"
            raise ValueError(message)
        return self

    def manifest(self) -> dict[str, JsonValue]:
        """The toleration as a pod spec has it, without the fields left out."""
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)


class Placement(BaseModel):
    """Which nodes a pod runs on: a node selector and tolerations."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    node: str | None = Field(default=None, min_length=1)
    """Shorthand for one host: the node selector ``kubernetes.io/hostname: <node>``."""
    node_selector: dict[LabelKey, LabelValue] = Field(default_factory=dict[str, str])
    """Node labels and the values a node must have for the pods to run on it."""
    tolerations: tuple[Toleration, ...] = ()
    """Taints the pods tolerate, such as a node pool's."""

    @model_validator(mode="after")
    def _agree(self) -> Self:
        named = self.node_selector.get(HOSTNAME)
        if self.node is not None and named is not None and named != self.node:
            message = (
                f"node is {self.node}, but node_selector's {HOSTNAME} is {named}; give one,"
                " or the same host in both"
            )
            raise ValueError(message)
        return self

    def selector(self) -> dict[str, str]:
        """The whole node selector: ``node``'s hostname, then ``node_selector``."""
        hostname = {HOSTNAME: self.node} if self.node is not None else {}
        return hostname | self.node_selector

    def one_node(self) -> bool:
        """Whether the pods all run on one named node, so a ReadWriteOnce claim is enough."""
        return HOSTNAME in self.selector()

    def pod_fields(self) -> dict[str, JsonValue]:
        """The pod spec's ``nodeSelector`` and ``tolerations``, each only when set."""
        fields: dict[str, JsonValue] = {}
        if selector := self.selector():
            fields["nodeSelector"] = dict[str, JsonValue](selector)
        if self.tolerations:
            fields["tolerations"] = [toleration.manifest() for toleration in self.tolerations]
        return fields
