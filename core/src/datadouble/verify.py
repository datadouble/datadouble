# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Verification of a packaged golden image, restored into scratch space.

Every format of every image is restored and checked: row counts against the
working database, references between the image's tables and the spec's
assertions. The PII scan of text and JSON columns runs once per image, on the
first format that restores, since every format holds the same rows
(decision 170). Reports carry counts, never
values, so a report never repeats the personal data it found.
"""

from collections import Counter, defaultdict
from enum import StrEnum
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict

from datadouble import progress
from datadouble.catalog import ColumnKind
from datadouble.engine import RestoredImage, TableCount, Unscanned, UnscannedReason
from datadouble.locales import packs
from datadouble.names import ColumnRef
from datadouble.pii import WARNINGS, ColumnScan, Detectors, Findings, like_pattern
from datadouble.planner import Plan, PlannedGroup
from datadouble.spec import ImageFormat, Locale

if TYPE_CHECKING:
    import re

    from datadouble.locales import Detector


class CheckKind(StrEnum):
    """The kinds of verification check."""

    RESTORE = "restore"
    ROW_COUNTS = "row-counts"
    REFERENCES = "references"
    PII_SCAN = "pii-scan"
    ASSERTION = "assertion"


class _Model(BaseModel):
    model_config = ConfigDict(strict=True, frozen=True, extra="forbid")


class Check(_Model):
    """One check's outcome."""

    kind: CheckKind
    name: str
    passed: bool
    detail: str = ""
    warning: bool = False
    """A finding that passes but needs a look, such as a PII scan finding by
    a JSON key's name alone."""


class FormatReport(_Model):
    """The checks run against one restored format."""

    format: ImageFormat
    checks: tuple[Check, ...]

    def passed(self) -> bool:
        """Whether every check passed."""
        return all(check.passed for check in self.checks)


class VerificationReport(_Model):
    """Verification of one image, all formats."""

    group: str
    locales: tuple[Locale, ...] = (Locale.US,)
    """The locale packs the PII scan ran, so a pass reads as a pass of those
    countries' checks. Reports written without them come from versions whose
    scan had only the ``us`` checks."""
    formats: tuple[FormatReport, ...]

    def passed(self) -> bool:
        """Whether every format passed every check; an empty report never passes."""
        return bool(self.formats) and all(report.passed() for report in self.formats)

    def checks(self) -> tuple[Check, ...]:
        """Every check, across formats."""
        return tuple(check for report in self.formats for check in report.checks)


def restore_failed(image_format: ImageFormat, reason: str) -> FormatReport:
    """The report for a format that could not be restored at all."""
    return FormatReport(
        format=image_format,
        checks=(Check(kind=CheckKind.RESTORE, name="restore", passed=False, detail=reason),),
    )


def check_image(
    plan: Plan,
    group: PlannedGroup,
    image_format: ImageFormat,
    restored: RestoredImage,
    expected: tuple[TableCount, ...],
) -> FormatReport:
    """Run every check but the PII scan (``pii_scan``) against a restored format."""
    checks = [Check(kind=CheckKind.RESTORE, name="restore", passed=True)]
    progress.step(f"counting the {image_format} format's rows")
    checks.append(_row_counts(restored, expected))
    progress.step(f"checking the {image_format} format's references")
    checks.extend(_references(plan, group, restored))
    if plan.assertions:
        progress.step(f"running {len(plan.assertions)} assertion(s)")
    checks.extend(
        Check(
            kind=CheckKind.ASSERTION,
            name=assertion.name,
            passed=(failing := restored.failing_rows(assertion.sql)) == 0,
            detail="" if failing == 0 else f"{failing} row(s) returned",
        )
        for assertion in plan.assertions
    )
    return FormatReport(format=image_format, checks=tuple(checks))


def _row_counts(restored: RestoredImage, expected: tuple[TableCount, ...]) -> Check:
    actual = restored.counts(count.table for count in expected)
    wrong = [
        f"{count.table}: {actual.get(count.table, 0)} rows, expected {count.rows}"
        for count in expected
        if actual.get(count.table, 0) != count.rows
    ]
    return Check(
        kind=CheckKind.ROW_COUNTS,
        name="row counts",
        passed=not wrong,
        detail="; ".join(wrong) or f"{len(expected)} tables match",
    )


def _references(plan: Plan, group: PlannedGroup, restored: RestoredImage) -> list[Check]:
    members = set(group.packaged())
    rowless = group.rowless()
    checks: list[Check] = []
    for edge in plan.edges:
        if edge.child not in members or edge.parent not in members:
            continue
        if edge.parent in rowless and edge.child not in rowless:
            continue  # The image holds the parent's structure only, on purpose.
        orphans = restored.orphans(edge)
        checks.append(
            Check(
                kind=CheckKind.REFERENCES,
                name=edge.name,
                passed=orphans == 0,
                detail="" if orphans == 0 else f"{orphans} row(s) of {edge.child} have no parent",
            )
        )
    return checks


_SCANNED = (ColumnKind.TEXT, ColumnKind.JSON)


def pii_scan(plan: Plan, group: PlannedGroup, restored: RestoredImage) -> list[Check]:
    """Scan a restored format's text and JSON columns for personal data."""
    allow: defaultdict[ColumnRef, dict[tuple[str, Detector | None], list[re.Pattern[str]]]]
    allow = defaultdict(dict)
    for rule in plan.pii_allow:
        patterns = allow[rule.column].setdefault((rule.path, rule.kind), [])
        patterns.extend(like_pattern(p) for p in rule.patterns)
    checks: list[Check] = []
    members = set(group.packaged())
    detectors = Detectors(packs(plan.locales))
    scanned = [table for table in plan.catalog.tables if table.name in members]
    for table in progress.each("scanning for personal data, table", scanned, lambda t: t.name):
        for column in table.columns:
            if column.kind not in _SCANNED:
                continue
            ref = ColumnRef(table=table.name, column=column.name)
            scan = ColumnScan(detectors, table.name.name, column.name, allow.get(ref, {}))
            unscanned: Counter[UnscannedReason] = Counter()
            for value in restored.text_values(ref):
                if isinstance(value, Unscanned):
                    unscanned[value.reason] += 1
                else:
                    scan.add(value)
            checks.extend(_findings(str(ref), scan.findings()))
            checks.extend(
                Check(
                    kind=CheckKind.PII_SCAN,
                    name=str(ref),
                    passed=True,
                    detail=f"{count} value(s) {reason}",
                    warning=True,
                )
                for reason, count in sorted(unscanned.items())
            )
    failed = sum(not check.passed for check in checks)
    warned = len(checks) - failed
    detail = f"{failed} location(s) with possible personal data" if failed else "clean"
    if warned:
        detail += f", {warned} to review"
    detail += f" (locale packs: {', '.join(plan.locales)})"
    checks.append(Check(kind=CheckKind.PII_SCAN, name="pii scan", passed=not failed, detail=detail))
    return checks


def _findings(column: str, found: Findings) -> list[Check]:
    """One check per JSON path with findings: failing, or a warning for warning kinds alone."""
    by_path: defaultdict[str, dict[Detector, int]] = defaultdict(dict)
    for (path, kind), count in found.items():
        by_path[path][kind] = count
    checks: list[Check] = []
    for path, kinds in sorted(by_path.items()):
        summary = ", ".join(f"{n} value(s) look like {k}" for k, n in sorted(kinds.items()))
        warning = all(kind in WARNINGS for kind in kinds)
        checks.append(
            Check(
                kind=CheckKind.PII_SCAN,
                name=column + path,
                passed=warning,
                detail=summary,
                warning=warning,
            )
        )
    return checks
