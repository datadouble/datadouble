# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Work claims: who is working on which subject, so two drivers don't do the same work.

A claim says that an actor is working on a subject, such as a table and
everything in it. It is advisory: it refuses nobody's writes. What it
refuses is a second claim that overlaps it, a claim on the same subject,
on one inside it or on one that holds it, by another actor, which gets
:class:`ClaimedError` naming the claimant and when the claim expires.

A claim lasts :data:`TTL` from when it was made or last renewed. Claiming
the subject again renews it, and so does every event its claimant writes
about the subject or anything inside it. Claims live in the session's
memory only: they are not events, and a restart forgets them.
"""

import datetime as dt
import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Final

from datadouble.survey.keys import SubjectKey, parent
from datadouble.survey.model import Actor
from datadouble.survey.state import RefusedError, SurveyError

TTL: Final = dt.timedelta(minutes=30)
"""How long a claim lasts after it is made or renewed."""


def _now() -> dt.datetime:
    return dt.datetime.now(dt.UTC)


def within(key: SubjectKey, outer: SubjectKey) -> bool:
    """Whether ``key`` is ``outer`` or inside it, such as a column of a table."""
    current: SubjectKey | None = key
    while current is not None:
        if current == outer:
            return True
        current = parent(current)
    return False


@dataclass(frozen=True, slots=True)
class Claim:
    """An actor working on a subject, until it expires."""

    subject: SubjectKey
    actor: Actor
    note: str | None
    """What the claimant is doing, in their own words."""
    at: dt.datetime
    """When it was claimed."""
    renewed: dt.datetime
    """When it was last claimed again, or its claimant last wrote about it."""

    @property
    def expires(self) -> dt.datetime:
        """When it lapses unless renewed."""
        return self.renewed + TTL

    def overlaps(self, key: SubjectKey) -> bool:
        """Whether ``key`` is this claim's subject, inside it, or holds it."""
        return within(key, self.subject) or within(self.subject, key)


class ClaimedError(SurveyError):
    """A claim that overlaps another actor's live claim."""

    def __init__(self, claim: Claim) -> None:
        """Refused because of ``claim``."""
        self.claim = claim
        super().__init__(
            f"{claim.actor.id} claimed {claim.subject} at"
            f" {claim.at.isoformat(timespec='seconds')}, and the claim holds until"
            f" {claim.expires.isoformat(timespec='seconds')} unless they release it; work on"
            " something else, or ask them"
        )


class Claims:
    """The session's live claims, in memory only. Safe from any thread."""

    def __init__(self, now: Callable[[], dt.datetime] = _now) -> None:
        """No claims, on the clock ``now``."""
        self.now = now
        self._lock = threading.Lock()
        self._claims: dict[SubjectKey, Claim] = {}

    def _sweep(self) -> None:
        now = self.now()
        for key, claim in list(self._claims.items()):
            if claim.expires <= now:
                del self._claims[key]

    def live(self) -> list[Claim]:
        """Every claim that hasn't expired, in subject order."""
        with self._lock:
            self._sweep()
            return [self._claims[key] for key in sorted(self._claims, key=str)]

    def claim(self, actor: Actor, key: SubjectKey, note: str | None) -> Claim:
        """Claim ``key`` for ``actor``, or renew their claim on it.

        A claim by another actor that overlaps it refuses it with
        :class:`ClaimedError`. The claimant's own claims inside ``key`` give
        way to it.
        """
        with self._lock:
            self._sweep()
            for other in self._claims.values():
                if other.actor.id != actor.id and other.overlaps(key):
                    raise ClaimedError(other)
            now = self.now()
            held = self._claims.get(key)
            for inner in [k for k in self._claims if k != key and within(k, key)]:
                del self._claims[inner]
            made = (
                Claim(key, actor, note, now, now)
                if held is None
                else replace(held, renewed=now, note=note if note is not None else held.note)
            )
            self._claims[key] = made
            return made

    def release(self, actor: Actor, key: SubjectKey, *, anyone: bool = False) -> Claim:
        """End the claim on ``key``: the claimant's own, or with ``anyone``, whoever holds it."""
        with self._lock:
            self._sweep()
            held = self._claims.get(key)
            if held is None:
                message = f"nobody holds a claim on {key}"
                raise LookupError(message)
            if held.actor.id != actor.id and not anyone:
                message = (
                    f"{held.actor.id} holds the claim on {key}; only they or the session's owner"
                    " can release it"
                )
                raise RefusedError(message)
            del self._claims[key]
            return held

    def touch(self, actor: Actor, key: SubjectKey) -> bool:
        """Renew ``actor``'s claims that hold ``key``; whether any did."""
        with self._lock:
            self._sweep()
            now = self.now()
            renewed = False
            for held, claim in list(self._claims.items()):
                if claim.actor.id == actor.id and within(key, held):
                    self._claims[held] = replace(claim, renewed=now)
                    renewed = True
            return renewed

    def holding(self, key: SubjectKey) -> Claim | None:
        """The live claim on ``key`` or on a subject that holds it, if any."""
        with self._lock:
            self._sweep()
            return next((claim for held, claim in self._claims.items() if within(key, held)), None)
