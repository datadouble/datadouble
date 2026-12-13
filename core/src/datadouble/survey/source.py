# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Where a refine session's inquiries run: a pipeline spec's sources, inside the boundary.

:class:`SpecSource` opens a connection to the source that holds an
inquiry's table for each inquiry, with the source's read-only, time-limited
profiling session, and closes it when the inquiry ends, so an idle session
holds no connection a server could drop. The judge model a spec's
``survey.model`` names, from the machine's model list, starts once with
the session and answers ``verdict`` and ``example`` inquiries.
"""

from collections.abc import Callable, Generator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from datadouble.catalog import Catalog
from datadouble.classify import ClassifyError, Judge, ModelEntry, load_models, select
from datadouble.engine import Inquiring, Profiling
from datadouble.planner import SourceCatalog, collisions, merge
from datadouble.registry import Registry, RegistryError
from datadouble.run import catalogs
from datadouble.spec import Spec
from datadouble.survey.adopt import table_keys
from datadouble.survey.inquiries import InquiryError, Inside, find_table
from datadouble.survey.keys import SubjectKey, TableKey, parent
from datadouble.survey.state import SurveyError

if TYPE_CHECKING:
    from pydantic import JsonValue


def table_of(subject: SubjectKey) -> TableKey:
    """The table a column, JSON path or table key is in."""
    current: SubjectKey | None = subject
    while current is not None:
        if isinstance(current, TableKey):
            return current
        current = parent(current)
    message = f"{subject} is not in a table"
    raise InquiryError(message)


@dataclass
class SpecSource:
    """Inquiries against the sources of ``spec``, one connection per inquiry."""

    spec: Spec
    registry: Registry
    timeout: int = 30
    """Seconds each profiling query may run."""
    judge: Judge | None = None
    model: str | None = None

    @contextmanager
    def inside(self, subject: SubjectKey) -> Generator[Inside]:
        """A profiling session on the source that holds ``subject``'s table."""
        table = table_of(subject)
        engine = self.registry.engine(self.spec.engine)
        with ExitStack() as stack:
            for source in self.spec.sources.values():
                session = stack.enter_context(engine.connect(source.connection))
                catalog = session.catalog()
                if find_table(catalog, table) is None:
                    continue
                if not isinstance(session, Profiling):
                    message = f"{self.spec.engine} sources don't take inquiries yet"
                    raise InquiryError(message)
                profile = stack.enter_context(session.profile(self.timeout))
                if not isinstance(profile, Inquiring):
                    message = f"{self.spec.engine} sources don't take inquiries yet"
                    raise InquiryError(message)
                yield Inside(
                    profile=profile,
                    catalog=catalog,
                    capabilities=engine.capabilities(),
                    judge=self.judge,
                    model=self.model,
                    locales=self.spec.verify.pii_scan.locales,
                )
                return
        message = f"no source of {self.spec.name} has the table {table}"
        raise InquiryError(message)


def sources(spec: Spec, registry: Registry) -> tuple[SourceCatalog, ...]:
    """The live catalog of every source of ``spec``, read on connections closed again at once."""
    engine = registry.engine(spec.engine)
    with ExitStack() as stack:
        sessions = {
            name: stack.enter_context(engine.connect(source.connection))
            for name, source in spec.sources.items()
        }
        found = catalogs(sessions)
    problems = collisions(found)
    if problems:
        raise SurveyError("; ".join(problems))
    return found


def table_sources(spec: Spec, registry: Registry, table_parts: int) -> dict[TableKey, str]:
    """The name of the source that holds each table, by the survey's key for the table.

    A table whose name has too few parts for the survey, or whose key two
    tables of one source share, has none.
    """
    return {
        key: str(found.name)
        for found in sources(spec, registry)
        for key in table_keys(found.catalog, table_parts)[0].values()
    }


def read_catalog(spec: Spec, registry: Registry) -> Catalog:
    """Every source's live catalog, merged: what a new survey records before it adopts specs."""
    return merge(sources(spec, registry))


def start_judge(
    spec: Spec,
    registry: Registry,
    stack: ExitStack,
    *,
    work: Path,
    log: Callable[[str], None],
) -> tuple[Judge, ModelEntry] | None:
    """Start the judge model ``spec`` names from the machine's model list, kept open on ``stack``.

    A model that isn't a judge, or that won't start, leaves the session
    without one: ``verdict`` and ``example`` inquiries then fail, saying so.
    """
    try:
        entry = select(load_models(), spec.survey.model)
        if entry is None:
            return None
        factory = registry.classifier(entry.kind)
        runtime = None
        if spec.runtime is not None:
            ((kind, settings),) = spec.runtime.items()
            runtime = registry.runtime(kind, settings)
        started = stack.enter_context(factory(entry, runtime, (work / ".model").resolve()))
    except (ClassifyError, RegistryError) as error:
        log(f"the judge model didn't start, so verdicts and examples can't be asked for: {error}")
        return None
    if not isinstance(started, Judge):
        return None
    return started, entry


def connection_variables(spec: Spec) -> dict[str, tuple[str, ...]]:
    """The environment variables each source's ``connection`` reads, by the source's name.

    Only the names: a session says whether each is set on its server, never its value.
    """
    found: dict[str, tuple[str, ...]] = {}
    for name, source in spec.sources.items():
        names: list[str] = []
        pending: list[JsonValue] = [source.connection]
        while pending:
            value = pending.pop(0)
            if isinstance(value, dict):
                env = value.get("env")
                if len(value) == 1 and isinstance(env, str):
                    names.append(env)
                else:
                    pending.extend(value.values())
            elif isinstance(value, list):
                pending.extend(value)
        found[str(name)] = tuple(dict.fromkeys(names))
    return found
