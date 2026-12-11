<!-- Copyright (c) 2026- Tight Line LLC -->
<!-- SPDX-License-Identifier: MIT -->

# Running a refine session {#refine}

A pipeline's [survey](../survey-format.md) holds what is known and decided
about its source. Refining it is a conversation: an agent asks the source a
question, proposes a rule, and a person accepts it or asks something back.
All of them need to see the same survey, and their writes must not trample
each other.

A **refine session** is the process that makes this work. It holds one
survey's log, serves an HTTP API that people's tools and agents call, runs
[inquiries](../inquiries.md) against the source in the background, and keeps
every change in the log as it happens. This page covers:

1. starting a session, and the options it takes;
2. spec files: starting a survey from them, and hand edits between sessions;
3. how writes avoid trampling each other;
4. inquiries, and what happens to decisions when the ground under them moves;
5. previewing the specs;
6. stopping, crashing and carrying on;
7. what a session doesn't do yet.

The [refine session API](refine-api.md) page documents every endpoint.

## Starting a session {#start}

`datadouble refine serve` starts a session on a **state directory**. The
directory holds the survey's `events.jsonl` and the session's lock file,
`session.lock`, and nothing else. A new survey needs its pipeline's name and
how many parts its tables' names have, 2 for MySQL and 3 for PostgreSQL:

```console
$ datadouble refine serve --state surveys/crm --pipeline crm --table-parts 2 \
    --spec specs/crm-qa.yml
refine: serving the crm survey at http://127.0.0.1:8750, from surveys/crm (event 1); a person ends the session with POST /close
```

The session runs until a person closes it through the API, or until it gets
a signal such as Ctrl-C. When it ends, it prints one line saying whether the
session was closed or only stopped, and at which event.

The options are:

- `--state DIR`, the state directory. It is the only option a session always
  needs.
- `--pipeline` and `--table-parts`, to start a survey in a directory that has
  none. For an existing survey they may be left out; if given, they must
  match the survey's header.
- `--spec SPEC`, one of the pipeline's specs. Its sources answer inquiries,
  and the judge model its `discover.model` names answers `verdict` and
  `example` inquiries. Without it, the session takes no inquiries. Running
  inquiries reads real data, so a session with a spec runs only on a machine
  inside the privacy boundary, like `discover`.
- `--specs DIR`, the directory of the pipeline's spec files, which the
  session compares with the survey each time it opens (next section).
  Without it, a session given `--spec` reads the spec files beside that
  spec.
- `--listen HOST:PORT`, where the API listens. The default is
  `127.0.0.1:8750`, and port 0 picks a free port.
- `--owner`, the person starting the session. It defaults to the
  operating-system user. The owner is who every API caller acts as, for now.
- `--workers N`, how many inquiries run at once (default 2), and `--timeout
  SECONDS`, how long each of an inquiry's profiling queries may run (default
  30).
- `--queue N`, how many more inquiries may wait for a worker (default 100).
  Past that, asking another gets `429 Too Many Requests`, and the caller asks
  again once some have ended.

A session listens on a loopback address only, such as `127.0.0.1`, `[::1]`
or `localhost`. Sessions don't check who calls them yet, so anyone who could
reach the port would act as the owner. A later release adds tokens, and with
them other addresses.

Only one session runs on a state directory at a time. A second one fails at
once and names the first:

```console
$ datadouble refine serve --state surveys/crm
error: another refine session is running on surveys/crm: ana@example.com's, started 2026-12-11T09:00:00+00:00 on http://127.0.0.1:8750 (process 41234); stop it first, or use another state directory
```

The lock is an operating-system file lock, which the system releases when the
process ends, however it ends. A session that crashed never leaves a lock
behind.

## Spec files and hand edits {#from-specs}

Each time a session opens with the pipeline's spec files, it reads every
`<pipeline>-*.yml`, `.yaml` and `.json` file in their directory and runs
[drift](../survey-rendering.md#drift): it compares the files with what the
survey renders, and proposes every difference. That serves two cases.

The first is a pipeline whose specs were written by hand, and which has no
survey yet. Drift against the new, empty survey finds everything. Every setting the survey owns becomes a
proposed decision, and whatever a survey can't hold becomes a question. All
of them are written by the `unknown` actor, since nobody knows who chose
them or why.

```console
$ datadouble refine serve --state surveys/crm --pipeline crm --table-parts 2 \
    --specs specs --spec specs/crm-qa.yml
```

The proposals then go through the session like any other: a person reads
each one, accepts it or replaces it, and the survey renders the same specs
again. Accepting every proposal unchanged renders specs equal to the files
the survey started from.

The second is a hand edit made between sessions, such as someone changing
the dev size's seeds in `crm-dev.yml`. At the next open, drift proposes the
edit as a decision by the `unknown` actor. Until a person decides it,
rendering keeps what the file says, so the edit is never undone without
someone choosing to undo it.

Drift proposes nothing that already has an open proposal with the same
choice, and asks no question that is already open. Nor does it propose again
a value a person turned down: when a file still says what drift last
proposed for a setting, and a person rejected that proposal or superseded
it, the file hasn't changed since, and drift leaves it. A file that changes
to another value, or back to an older one, is proposed again. So opening a
session again on unchanged files writes nothing new, even when the survey
has moved on from what the files say. A directory that holds none of
the pipeline's spec files is refused.

## Writing without trampling {#versions}

Several people and agents write to one survey at once. Each of them reads
some state, thinks, and writes a change. If someone else changed the same
subject in between, the change may rest on something no longer true.

Every subject therefore has a **version**: the sequence number of the last
event about it. Every write names the version its writer read, as
`if_version`, along with its `reasoning`. If the subject has moved on, the
session refuses the write with `409 Conflict` and returns the events the
writer missed. The writer reads them, decides again, and retries with the
new version. Writes to different subjects never conflict.

Questions about the survey as a whole, and closing the session, use the
survey-wide version: the sequence number of the last event that has no
subject.

Each write returns the event it caused, the events the session wrote because
of it (see the next section), and the subject's new version.

## Inquiries and stale decisions {#inquiries}

`POST /inquiries` asks the source a question. The session records an
`inquiry.asked` event, answers `202 Accepted` at once, and runs the inquiry
in the background. Each inquiry opens its own connection to the source that
holds its table, with the source's read-only, time-limited profiling session,
and closes it when it ends. When the inquiry finishes, the session appends
its facts, written by the actor who asked, and an `inquiry.ended` event that
lists them. A failed inquiry ends with an error message in Datadouble's
words, which quotes no value. `GET /inquiries/{id}` shows an inquiry's
status, and while the session runs, its whole answer.

An answer can disagree with an earlier one. When a new fact answers the same
question as an older fact, such as the row count of the same table under the
same condition, and gives a different answer, the session marks the older
fact contradicted. An `example` never contradicts anything, since each one
is a new value the judge invents.

A decision rests on the facts and decisions it names in `rests_on`. When one
of those stops holding, because a fact is contradicted or a decision is
superseded, the decision itself doesn't change. The session instead flags it
stale and asks its decider about it:

```text
Decision 57 rests on decision 41, which is no longer current (decision 63 replaces it). Does it still hold? Accept it again to keep it, or propose another and supersede it.
```

The question goes to whoever accepted the decision, or for a proposal, to
whoever proposed it. When that was the session or the `unknown` actor, it
goes to the session's owner. A new decision can't rest on a fact that is
contradicted or a decision that is superseded.

## Previewing the specs {#render}

`POST /render` renders every spec of the pipeline from the accepted
decisions, as [rendering](../survey-rendering.md) describes, and returns each
file's name and text. It writes nothing. Send the current spec files' texts
in the request, and each spec is rendered into its file, keeping every line
the survey doesn't own.

## Stopping and carrying on {#restart}

A session that stops leaves its survey open: Ctrl-C, a signal or a crash all
end the process, but not the session. Serving the same state directory again
replays the log and carries on. The `session.opened` event is not written
again, and every subject keeps its version, so clients carry on where they
were. A client watching `GET /events/stream` reconnects with the
`Last-Event-ID` header, or `?since=`, and gets every event it missed.

Every write is synced to disk before the API answers it. A crash in the
middle of a write can leave half a line at the end of `events.jsonl`. That
line was never acknowledged, so the restarted session drops it, says so,
and writes the next event in its place.

The restart also tidies what the crash interrupted:

- An inquiry that was running ends as `interrupted`. Nothing runs it again on
  its own; whoever asked can ask again. Facts it had already written stay,
  and an older fact one of them disagrees with is marked contradicted, as
  the answer would have done.
- A decision whose ground changed, but which the crash left unflagged, is
  flagged stale and its decider asked, as above.

A person closes the session with `POST /close`. The session ends any
inquiries still running as `interrupted`, writes `session.closed`, and the
process exits. Serving the directory again then opens a new session, owned by
whoever starts it. Only a person can close a session; an agent's request is
refused.

## Limits {#limits}

A session is the first part of a larger design, and some of it isn't there
yet:

- Every caller acts as the owner. Tokens, and with them callers who are agents
  or other people, come later.
- No web interface or MCP server comes with Datadouble yet. Clients use the
  HTTP API directly.
- An inquiry's whole answer is kept in memory only. After a restart, its facts
  are in the survey but the answer itself is gone.
- A session starts no span models, so a `try_rule` inquiry on a `scrub` rule
  counts each value it tries under the `no_model` error.
