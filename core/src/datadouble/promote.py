# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""``promote``: the only way an image leaves production.

``promote`` runs in production. It copies images from the build's store into
the export stores, the only storage non-production can read, and advances a
channel there, then rewrites the group's index (``index.json``), which stores
that cannot list keys are read through. It checks every image before copying
any, and refuses an image unless:

- verification passed, with every check run and none failed;
- it was built with strict-mode levels, for every kind, at least as strict as
  required;
- it carries a signature the spec's ``trust`` settings accept;
- every archive's content matches the hash in its summary.
"""

import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict

from datadouble.boundary import require_inside
from datadouble.channels import point_channel
from datadouble.images import (
    ImageSummary,
    digest,
    generations,
    held,
    image_lines,
    line_engine,
    named,
    read_summary,
    stored,
    write_index,
)
from datadouble.names import Generation, GroupName
from datadouble.signing import SigningError, bundle_key, verify
from datadouble.spec import FILES, CosignTrust, Spec, Strict
from datadouble.storage import Store

if TYPE_CHECKING:
    from datadouble.registry import Registry


class PromoteError(Exception):
    """Images that may not cross into non-production, and why."""

    def __init__(self, problems: tuple[str, ...]) -> None:
        """Keep every reason."""
        count = len(problems)
        super().__init__(f"promote refused: {count} problem{'s' if count != 1 else ''}")
        self.problems = problems


class Promoted(BaseModel):
    """One image now in the export stores."""

    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")

    summary: ImageSummary
    channel: str
    stores: tuple[str, ...]


@dataclass(frozen=True)
class _Candidate:
    prefix: str
    summary: ImageSummary
    bundle: bytes
    files: dict[str, Path]


def check_signature(store: Store, summary: ImageSummary, trust: CosignTrust) -> bytes:
    """The image's signature bundle, verified; raises :class:`SigningError`."""
    if summary.signature is None:
        message = "the image is not signed"
        raise SigningError(message)
    bundle = store.get_bytes(summary.signature)
    if bundle is None:
        message = f"its signature {summary.signature} is missing"
        raise SigningError(message)
    verify(summary, bundle, trust)
    return bundle


def _problems(summary: ImageSummary, required: Strict) -> list[str]:
    name = summary.identity.location()
    problems: list[str] = []
    verification = summary.verification
    if not verification.passed or verification.failed or not verification.checks:
        problems.append(f"{name}: verification did not pass")
    problems.extend(
        f"{name}: built with strict mode {kind} {summary.strict.level(kind)}, "
        f"but {required.level(kind)} is required"
        for kind in summary.strict.weaker(required)
    )
    return problems


class _Promotion:
    def __init__(self, spec: Spec, registry: "Registry", scratch: Path) -> None:
        if spec.promote is None or spec.trust is None:
            message = "the spec needs `promote` and `trust` sections to promote images"
            raise PromoteError((message,))
        if not spec.store:
            raise PromoteError(("the spec lists no stores to promote from",))
        self.spec = spec
        self.settings = spec.promote
        self.trust = spec.trust.cosign
        self.source = registry.store(*next(iter(spec.store[0].items())))
        self.targets = [
            registry.store(kind, settings)
            for entry in spec.promote.to
            for kind, settings in entry.items()
        ]
        self.scratch = scratch

    def chosen(
        self, group: str, prefixes: list[str], name: str
    ) -> tuple[Generation, list[str]] | str:
        """The generation ``name`` means and the lines holding it, or why there is none.

        A directory's name is looked up on the group's database lines, since the
        files line's directory carries another server version; the ID it finds
        then names the generation on every line. A spec with ``files`` needs it on
        a files line too, as the group's lines travel together.
        """
        known = {prefix: stored(self.source, prefix) for prefix in prefixes}
        database = [p for p in prefixes if line_engine(p) == self.spec.engine]
        found = next((g for p in database if (g := named(known[p], name)) is not None), None)
        if found is None:
            return f"{self.spec.name}/{group}: no generation {name}"
        lines = [p for p in prefixes if found in known[p]]
        if self.spec.files is not None and not any(line_engine(p) == FILES for p in lines):
            return f"{self.spec.name}/{group}: generation {found} has no files image"
        return found, lines

    def candidate(self, prefix: str, generation: Generation | None) -> _Candidate | str:
        """The image to promote from one line (its newest without ``generation``), or why not."""
        if generation is None:
            known = generations(self.source, prefix)
            if not known:
                return f"{prefix}: no generation has a readable summary"
            generation = known[-1]
        summary = read_summary(self.source, prefix, generation)
        if summary is None:
            return f"{prefix}: the summary of {generation} is missing"
        problems = _problems(summary, self.settings.strict)
        try:
            bundle = check_signature(self.source, summary, self.trust)
        except SigningError as error:
            problems.append(f"{summary.identity.location()}: {error}")
            bundle = b""
        for target in self.targets:
            others = held(target, summary.identity.location()) - {generation}
            if others:
                problems.append(
                    f"{summary.identity.location()}: {target.describe()} already holds"
                    f" generation {min(others)} there; build a new generation"
                )
        files: dict[str, Path] = {}
        for archive in summary.archives:
            local = self.scratch / archive.key.replace("/", "_")
            if not self.source.get_file(archive.key, local):
                problems.append(f"{archive.key} is missing")
            elif digest(local) != archive.digest:
                problems.append(f"{archive.key} does not match the hash in its summary")
            files[archive.key] = local
        return "; ".join(problems) if problems else _Candidate(prefix, summary, bundle, files)

    def copy(self, candidate: _Candidate) -> Promoted:
        summary = candidate.summary
        report_key = summary.identity.report_key()
        report = self.source.get_bytes(report_key)
        for target in self.targets:
            for key, local in candidate.files.items():
                target.put_file(key, local)
            if report is not None:
                target.put_bytes(report_key, report)
            target.put_bytes(bundle_key(summary), candidate.bundle)
            target.put_bytes(
                summary.identity.summary_key(), summary.model_dump_json(indent=2).encode()
            )
            # The index names the generation's directory before the channel names
            # the generation, so a fetch through the index never finds a channel
            # pointing at a generation it cannot locate.
            write_index(target, summary.identity.spec, summary.identity.group)
            point_channel(
                target, candidate.prefix, self.settings.channel, summary.identity.generation
            )
        return Promoted(
            summary=summary,
            channel=self.settings.channel,
            stores=tuple(target.describe() for target in self.targets),
        )


def promote(
    spec: Spec,
    registry: "Registry",
    *,
    groups: tuple[GroupName, ...] = (),
    generation: Generation | None = None,
) -> tuple[Promoted, ...]:
    """Promote the newest (or the given) generation of each group; all or nothing.

    ``generation`` is a generation ID or the name of its directory.
    """
    require_inside("promote", registry)
    with tempfile.TemporaryDirectory(prefix="dd-promote-") as directory:
        promotion = _Promotion(spec, registry, Path(directory))
        wanted = groups or tuple(spec.images)
        candidates: list[_Candidate] = []
        problems: list[str] = []
        for group in wanted:
            prefixes = image_lines(promotion.source, spec.name, group)
            if not prefixes:
                problems.append(f"{spec.name}/{group}: no images in {promotion.source.describe()}")
                continue
            if generation is None:
                found = [promotion.candidate(prefix, None) for prefix in prefixes]
            else:
                chosen = promotion.chosen(group, prefixes, generation)
                if isinstance(chosen, str):
                    problems.append(chosen)
                    continue
                found = [promotion.candidate(prefix, chosen[0]) for prefix in chosen[1]]
            problems.extend(item for item in found if isinstance(item, str))
            candidates.extend(item for item in found if isinstance(item, _Candidate))
        if problems:
            raise PromoteError(tuple(problems))
        return tuple(promotion.copy(candidate) for candidate in candidates)
