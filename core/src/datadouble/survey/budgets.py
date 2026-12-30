# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Inquiry budgets: how much of the source each actor's inquiries may use in an hour.

Inquiries read production data, so the session's owner can bound what each
actor's inquiries use (:class:`~datadouble.survey.model.Budget`): inquiries
asked, rows read from the source, and calls to the judge model, each in any
hour. Budgets are ``budget.set`` events in the survey, so they outlast a
restart; what each actor used is kept here, in memory only.

- **Checked when asked, charged as used.** An inquiry asked while any of its
  actor's limits is used up is refused with :class:`OverBudgetError`, which
  names the limit and when it frees up; it is never queued. Rows and judge
  calls are charged as the inquiry reads and calls, through
  :func:`metered`, so the inquiry that crosses a limit finishes, and the
  next one is refused.
- **A sliding hour.** Each charge counts for an hour from when it was made,
  so a limit frees up as the oldest charges age out, not all at once.
- **The session's own work.** The judge pass is charged as ``session/survey``,
  whose budget is its own: the default never applies to it. Over its
  budget, the pass waits instead of failing.
"""

import dataclasses
import datetime as dt
import threading
from collections.abc import Callable, Mapping, Sequence
from enum import StrEnum
from typing import Final

from datadouble.classify import Brief, Explainer, Judge, Judged, Judgement, Row
from datadouble.engine import (
    EngineError,
    Inquiring,
    Profile,
    Sample,
    SampleRow,
    Selection,
    TableStats,
    Typed,
)
from datadouble.names import ColumnName, TableName
from datadouble.survey.inquiries import Inside
from datadouble.survey.model import Budget
from datadouble.survey.state import SurveyError

WINDOW: Final = dt.timedelta(hours=1)
"""How long a charge counts against a budget."""


class Spend(StrEnum):
    """What a budget limits: one of :class:`~datadouble.survey.model.Budget`'s fields."""

    INQUIRIES = "inquiries"
    ROWS = "rows"
    JUDGE_CALLS = "judge_calls"

    @property
    def noun(self) -> str:
        """The limit's name in a sentence."""
        return {"inquiries": "inquiries", "rows": "rows read", "judge_calls": "judge calls"}[self]


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


class OverBudgetError(SurveyError):
    """An inquiry asked while one of its actor's limits is used up."""

    def __init__(
        self, actor: str, spend: Spend, allowed: int, used: int, resets: dt.datetime | None
    ) -> None:
        """``actor`` has used ``used`` of the ``allowed`` ``spend`` an hour, until ``resets``."""
        self.actor = actor
        self.spend = spend
        self.allowed = allowed
        self.used = used
        self.resets = resets
        if resets is None:
            message = (
                f"{actor}'s budget allows no {spend.noun}; the session's owner can raise it"
                " with POST /budgets"
            )
        else:
            message = (
                f"{actor} has used {used} of the {allowed} {spend.noun} an hour its budget"
                f" allows; ask again after {resets.isoformat(timespec='seconds')}"
            )
        super().__init__(message)


@dataclasses.dataclass(frozen=True, slots=True)
class _Charge:
    at: dt.datetime
    spend: Spend
    amount: int


class Ledger:
    """What each actor's inquiries used in the last hour, in memory only. Safe from any thread."""

    def __init__(self, now: Callable[[], dt.datetime] = _now) -> None:
        """An empty ledger on the clock ``now``."""
        self.now = now
        self._lock = threading.Lock()
        self._charges: dict[str, list[_Charge]] = {}

    def charge(self, actor: str, spend: Spend, amount: int = 1) -> None:
        """Count ``amount`` of ``spend`` against ``actor``, from now."""
        if amount <= 0:
            return
        with self._lock:
            self._charges.setdefault(actor, []).append(_Charge(self.now(), spend, amount))

    def _recent(self, actor: str) -> list[_Charge]:
        """``actor``'s charges in the last hour, oldest first; older ones are dropped."""
        since = self.now() - WINDOW
        kept = [charge for charge in self._charges.get(actor, []) if charge.at > since]
        if kept:
            self._charges[actor] = kept
        else:
            self._charges.pop(actor, None)
        return kept

    def used(self, actor: str) -> dict[Spend, int]:
        """What ``actor`` used in the last hour, of each limit."""
        with self._lock:
            recent = self._recent(actor)
        return {spend: sum(c.amount for c in recent if c.spend is spend) for spend in Spend}

    def actors(self) -> list[str]:
        """Every actor that used anything in the last hour, sorted."""
        with self._lock:
            return sorted(actor for actor in list(self._charges) if self._recent(actor))

    def over(self, actor: str, budget: Budget | None) -> OverBudgetError | None:
        """The first limit of ``budget`` that ``actor`` has used up, as the error it gives."""
        if budget is None:
            return None
        with self._lock:
            recent = self._recent(actor)
        for spend in Spend:
            allowed: int | None = getattr(budget, spend.value)
            if allowed is None:
                continue
            charges = [charge for charge in recent if charge.spend is spend]
            used = sum(charge.amount for charge in charges)
            if used >= allowed:
                return OverBudgetError(actor, spend, allowed, used, _frees(charges, allowed))
        return None


def _frees(charges: Sequence[_Charge], allowed: int) -> dt.datetime | None:
    """When enough of ``charges`` age out that less than ``allowed`` is used; None for never."""
    left = sum(charge.amount for charge in charges)
    for charge in charges:
        left -= charge.amount
        if left < allowed:
            return charge.at + WINDOW
    return None


type Charge = Callable[[Spend, int], None]
"""Counts an amount of a limit against whoever an inquiry or a judge pass runs for."""


class MeteredProfile:
    """A profiling session that charges every row it reads to a budget."""

    def __init__(self, inner: Profile, charge: Charge) -> None:
        """Read through ``inner``, charging rows with ``charge``."""
        self.inner = inner
        self.charge = charge

    def stats(self) -> tuple[TableStats, ...]:
        """Every table's statistics; no rows."""
        return self.inner.stats()

    def sample(
        self, table: TableName, columns: tuple[ColumnName, ...], rows: int, estimate: int | None
    ) -> Sample:
        """Sampled rows, each charged."""
        found = self.inner.sample(table, columns, rows, estimate)
        self.charge(Spend.ROWS, len(found.rows))
        return found

    def present(
        self, table: TableName, column: ColumnName, rows: int, estimate: int | None
    ) -> Sequence[str]:
        """Non-empty values of a sparse column, each charged as a row."""
        found = self.inner.present(table, column, rows, estimate)
        self.charge(Spend.ROWS, len(found))
        return found

    def counts_since(
        self, table: TableName, column: ColumnName, cutoffs: tuple[dt.datetime, ...]
    ) -> tuple[int, ...]:
        """Counts only; no rows."""
        return self.inner.counts_since(table, column, cutoffs)

    def parents_since(
        self,
        table: TableName,
        column: ColumnName,
        reference: ColumnName,
        cutoffs: tuple[dt.datetime, ...],
    ) -> tuple[int, ...]:
        """Counts only; no rows."""
        return self.inner.parents_since(table, column, reference, cutoffs)

    def newest(self, table: TableName, column: ColumnName) -> dt.datetime | None:
        """One value's time, read from an index; no rows."""
        return self.inner.newest(table, column)

    def matched(
        self,
        child: TableName,
        column: ColumnName | Typed,
        parent: TableName,
        key: ColumnName,
        rows: int,
    ) -> tuple[int, int] | None:
        """How many sampled values a parent holds; each value checked is charged as a row.

        A query that fails is charged for every value it was to check, since it read rows too.
        """
        try:
            found = self.inner.matched(child, column, parent, key, rows)
        except EngineError:
            self.charge(Spend.ROWS, rows)
            raise
        if found is not None:
            self.charge(Spend.ROWS, found[0])
        return found

    def since(self, column: ColumnName, days: int) -> str:
        """A seed condition; reads nothing."""
        return self.inner.since(column, days)

    def equals(self, typed: Typed) -> str:
        """A condition on one value; reads nothing."""
        return self.inner.equals(typed)


class MeteredInquiring(MeteredProfile):
    """An inquiry's profiling session that charges every row it reads to a budget."""

    def __init__(self, inner: Inquiring, charge: Charge) -> None:
        """Read through ``inner``, charging rows with ``charge``."""
        super().__init__(inner, charge)
        self.inquiring = inner

    def count(self, table: TableName, where: str | None, as_of: dt.datetime) -> int:
        """A count; no rows."""
        return self.inquiring.count(table, where, as_of)

    def matching(
        self, table: TableName, column: ColumnName, rows: int, selection: Selection
    ) -> Sequence[SampleRow]:
        """Matching rows, each charged."""
        found = self.inquiring.matching(table, column, rows, selection)
        self.charge(Spend.ROWS, len(found))
        return found

    def charsets(self, table: TableName) -> Mapping[ColumnName, str]:
        """Character sets, from the catalog; no rows."""
        return self.inquiring.charsets(table)


class MeteredJudge:
    """A judge model that charges every call to a budget, whether or not the call works."""

    def __init__(self, inner: Judge, charge: Charge) -> None:
        """Call ``inner``, charging each call with ``charge``."""
        self.inner = inner
        self.charge = charge

    def judge(
        self, brief: Brief, rows: Sequence[Row], more: Mapping[str, Sequence[str]]
    ) -> Judgement:
        """One call for verdicts."""
        self.charge(Spend.JUDGE_CALLS, 1)
        return self.inner.judge(brief, rows, more)


class MeteredExplainer(MeteredJudge):
    """A judge model that writes examples, charging every call to a budget."""

    def __init__(self, inner: Explainer, judge: Judge, charge: Charge) -> None:
        """Call ``inner``, charging each call with ``charge``."""
        super().__init__(judge, charge)
        self.explainer = inner

    def example(
        self, brief: Brief, rows: Sequence[Row], column: str, path: str | None, kind: Judged
    ) -> str | None:
        """One call for an example."""
        self.charge(Spend.JUDGE_CALLS, 1)
        return self.explainer.example(brief, rows, column, path, kind)


def metered_judge(judge: Judge, charge: Charge) -> Judge:
    """``judge``, charging each call; it writes examples only if ``judge`` does."""
    if isinstance(judge, Explainer):
        return MeteredExplainer(judge, judge, charge)
    return MeteredJudge(judge, charge)


def metered(inside: Inside, charge: Charge) -> Inside:
    """What an inquiry runs against, charging its rows and judge calls with ``charge``."""
    return dataclasses.replace(
        inside,
        profile=MeteredInquiring(inside.profile, charge),
        judge=None if inside.judge is None else metered_judge(inside.judge, charge),
    )


def charging(ledger: Ledger, actor: str) -> Charge:
    """A charge to ``actor`` in ``ledger``."""

    def charge(spend: Spend, amount: int) -> None:
        ledger.charge(actor, spend, amount)

    return charge
