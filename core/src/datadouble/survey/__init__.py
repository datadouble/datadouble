# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The survey: what is known and decided about a pipeline's source, as an event log.

A survey is one append-only, hash-chained log, ``events.jsonl``, and the only
durable store. Its current state is built in memory by replaying the log
(:mod:`datadouble.survey.state`), and every event is applied after it is
written (:mod:`datadouble.survey.log`). Events and their payloads are in
:mod:`datadouble.survey.model`, and the keys of the subjects they are about
in :mod:`datadouble.survey.keys`. ``docs/survey-format.md`` describes the
format. :mod:`datadouble.survey.render` renders a pipeline's specs from the
survey, and :mod:`datadouble.survey.drift` proposes what hand-edited specs
say that the survey doesn't (``docs/survey-rendering.md``).
"""
