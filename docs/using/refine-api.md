<!-- Copyright (c) 2026- Tight Line LLC -->
<!-- SPDX-License-Identifier: MIT -->

# Refine session API {#refine-api}

A [refine session](refine.md) serves this HTTP API. People's tools and agents
use it to read a survey, follow its changes, propose and decide, ask
questions, and run inquiries. This page covers the conventions every
endpoint shares, then the endpoints that read, the event stream, the
endpoints that write, and the errors.

## Conventions {#conventions}

Requests and responses are JSON. Every request passes through the session's
authorization step first. For now that step treats every caller as the
session's owner, and the session listens on a loopback address only.

**Subjects** are written as [subject keys](../survey-format.md#keys), such as
`crm.contacts`, `crm.contacts.email`, `crm.contacts.profile:$.address.city`,
`size/qa` or `code/web-app@4f2a1c`. A key in a path is written as it is, dots
and all: `GET /subjects/crm.contacts.email`.

**Events** come back as they are in the log, in the
[survey format](../survey-format.md#events), with fields that have no value
left out.

**Every write** takes two fields besides its own:

- `reasoning`, why the caller is doing it, in their own words;
- `if_version`, the version of the subject the caller read: the sequence
  number of the subject's last event, or 0 for a subject with no history.
  Writes about the survey as a whole use the survey-wide version from
  `GET /survey`.

A write answers with what it wrote:

```json
{"event": {"seq": 63, "type": "decision.superseded", "...": "..."}, "also": [{"seq": 64, "type": "decision.flagged_stale", "...": "..."}, {"seq": 65, "type": "question.asked", "...": "..."}], "version": 63}
```

`event` is the write's own event, `also` lists the events the session wrote
because of it, such as stale flags and their questions, and `version` is the
subject's version after the write.

## Reading {#reading}

### `GET /survey` {#get-survey}

The survey as a whole:

| Field | Holds |
| --- | --- |
| `pipeline`, `table_parts`, `created_at` | The survey's header. |
| `seq` | The last event's sequence number. |
| `version` | The survey-wide version, for writes about the survey as a whole. |
| `session` | The open session: `opened` (its event), `owner`, `mode` and `at`; null when none is open. |
| `closed` | Whether a person has closed this process's session. |
| `unresolved` | How many decisions are `proposed`, `stale` and `unreviewed`, and how many `questions` are open. |
| `subjects` | How many subjects have history. |
| `code` | Each code base's current revision. |
| `rendered` | Each spec's last `spec.rendered` event and digest. |
| `inquiries` | The inquiries still running. |
| `source` | Whether the session can run inquiries. |

### `GET /subjects` {#get-subjects}

A summary of every subject with history, in key order. Two query parameters
narrow the list:

- `unresolved=true`, only subjects with a proposed or stale decision, or an
  open question;
- `under=KEY`, only the subject and what is inside it, such as a table's
  columns and their JSON paths.

Each summary has the subject's `key`, its `kind` (`table`, `column`, `path`,
`size` or `code`), its `parent`, `version` and `aliases`, its `fact_count`,
its `current` decision on each channel, the ids of its `proposed`, `stale`
and `unreviewed` decisions, its open `questions`, its running `inquiries`,
and whether it is `unresolved`.

### `GET /subjects/{key}` {#get-subject}

One subject's summary, as above, with everything about it in full: its
`events`, and its `facts`, `decisions`, `questions` and `inquiries`. Here
`questions` and `inquiries` list every one, open or not. An old key finds the
subject under its new name.

### `GET /events?since=N&limit=M` {#get-events}

The events after sequence number `since` (default 0), at most `limit` of
them (default 1000), and the log's last sequence number as `seq`. A client
that reads in pages asks again from the last event it got.

### `GET /inquiries/{id}` {#get-inquiry}

One inquiry, named by its `inquiry.asked` event: its `subject`, its kind as
`inquiry`, the `asked` event, its `status` (`running`, `answered`, `failed`
or `interrupted`), the `inquiry.ended` event as `ended`, the `facts` it
wrote, its `error` when it failed, and its whole `answer`. The answer is
kept only while the session that ran the inquiry is running.

## Following changes {#stream}

### `GET /events/stream` {#get-events-stream}

The survey's events as [server-sent events](https://html.spec.whatwg.org/multipage/server-sent-events.html),
from the one after `since`, then each new event as the session writes it:

```text
id: 63
event: decision.superseded
data: {"seq":63,"type":"decision.superseded",...}
```

Each message's `id` is the event's sequence number, so a client that
reconnects with the standard `Last-Event-ID` header, or `?since=`, misses
nothing. A quiet stream gets a comment line every 15 seconds, which keeps
proxies from closing it. The stream ends after `session.closed`, and when
the session stops.

## Writing {#writing}

Each of these takes `reasoning` and `if_version` too. The version to send is
the version of the subject in the table's last column.

| Endpoint | Body | Writes | Version of |
| --- | --- | --- | --- |
| `POST /decisions` | `subject`, `choice`, optional `rests_on` and `evidence` | `decision.proposed` | the subject |
| `POST /decisions/{id}/amend` | `choice`, optional `rests_on` and `evidence` | `decision.amended` | the decision's subject |
| `POST /decisions/{id}/accept` | | `decision.accepted` | the decision's subject |
| `POST /decisions/{id}/reject` | | `decision.rejected` | the decision's subject |
| `POST /decisions/{id}/supersede` | optional `by`, the decision that replaces it | `decision.superseded` | the decision's subject |
| `POST /questions` | `question`, optional `subject`, `to` and `about` | `question.asked` | the subject, or the survey |
| `POST /questions/{id}/answer` | `answer` | `question.answered` | the question's subject, or the survey |
| `POST /questions/{id}/withdraw` | | `question.withdrawn` | the question's subject, or the survey |
| `POST /inquiries` | `subject`, `inquiry`, and the kind's parameters | `inquiry.asked` | the subject |
| `POST /code` | `subject` (a code key), optional `location` and `uses` | `code.added` or `code.updated`, then a fact for each use | the code key |
| `POST /close` | | `session.closed` | the survey |

A decision's `choice` is one of the [decision channels](../survey-format.md#decisions):

```json
{"subject": "crm.contacts.email", "choice": {"channel": "handling", "method": "fake", "rule": {"faker": "email"}}, "rests_on": [40], "reasoning": "The app emails these addresses.", "if_version": 40}
```

The [survey format](../survey-format.md) gives the rules each write follows.
Only a person accepts, rejects or supersedes; an agent proposes. A decision
can't rest on a contradicted fact or a superseded decision. Superseding a
decision flags each live decision that rests on it stale and asks its decider
about it, in the response's `also`.

`POST /inquiries` answers `202 Accepted` with the `inquiry.asked` event, and
the inquiry waits for one of the session's workers and runs in the
background. A session takes as many inquiries as it has workers and queue
places; past that it answers `429` and writes nothing. Its parameters are those of the
[kind](../inquiries.md#kinds):

| Kind | Parameters |
| --- | --- |
| `count` | optional `condition` |
| `shape`, `distinct`, `verdict`, `references` | none |
| `example` | `judged`, the kind of value to invent |
| `try_rule` | `rule`, and optional `where` and `parents` |

`POST /code` records a code base at a revision, `code/web-app@4f2a1c`. Each
of its `uses` is a place in the code that uses a table, column or JSON path:
`{"subject": "crm.contacts.email", "path": "app/models/contact.rb", "line": 12, "use": "read"}`.
The session writes each use as a `code_use` fact. A code base seen before
moves to the new revision.

`POST /close` ends the session. Only a person can close it, and the process
exits once it answers.

### `POST /render` {#post-render}

A preview of every spec the accepted decisions render, without writing any
file. The body may hold `files`, the current spec files' texts by name, and
each spec is rendered into its file. It takes no `reasoning` or
`if_version`, since it writes nothing.

```json
{"specs": [{"file": "crm-qa.yml", "text": "name: crm-qa\n..."}]}
```

## Errors {#errors}

A request that fails gets a JSON body with an `error` code and a `message`
that explains it:

| Status | `error` | When |
| --- | --- | --- |
| 401 or 403 | `unauthorized` | The authorization step refused the caller. |
| 404 | `not_found` | No decision, question, inquiry or subject has that id or key. |
| 409 | `stale_version` | `if_version` is not the subject's version. The body also has the `subject`, its `version`, and the `events` the caller missed. |
| 410 | `closed` | The session is closed and takes no more writes. |
| 422 | `invalid_request` | The body doesn't fit the endpoint. `details` lists each problem's `location` and `problem`. |
| 422 | `refused` | The survey's rules refuse the write, or a key or a spec file can't be read. |
| 429 | `too_many_inquiries` | An inquiry, while as many are running or waiting as the session takes (`--workers` plus `--queue`). Ask again once some have ended. |
| 503 | `no_source` | An inquiry, in a session started without a spec. |

A 409 is not a failure to report: the caller reads the missed events, decides
again whether the write still makes sense, and retries it with the new
version.
