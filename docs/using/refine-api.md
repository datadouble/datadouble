<!-- Copyright (c) 2026- Tight Line LLC -->
<!-- SPDX-License-Identifier: MIT -->

# Refine session API {#refine-api}

A [refine session](refine.md) serves this HTTP API. People's tools and agents
use it to read a survey, follow its changes, propose and decide, ask
questions, and run inquiries. An agent can use it through the
[MCP server](refine.md#mcp-server) instead. This page covers the conventions every
endpoint shares, how a caller presents a token, then the endpoints that
read, the event stream, the endpoints that write and the assistant that plans
writes, claims and budgets, the
endpoints for roles, agents' grants and locks, the token endpoints, signing
in through an organization's provider, the web view's files, and the errors.

## Conventions {#conventions}

Requests and responses are JSON. Every request carries a token or a
browser's sign-in, and the caller's role decides what they may do. The
[refine session](refine.md#reach) page explains tokens, roles and TLS.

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

## Presenting a token {#auth}

A program sends its token in a header on every request:

```console
$ curl -H "Authorization: Bearer ddr_5f0c2a9e41b7d368_..." https://survey-host:8750/survey
```

A browser can't add that header to every request it makes, and an
`EventSource` can't add headers at all. So a browser opens a URL with the
token in its query, `?token=`, as in the owner URL. The session answers
`303 See Other`, signs the browser in with a cookie, and sends the browser
to the same URL without the token, so the token leaves the address bar and
the history. From then on the browser's requests carry the cookie, the
event stream's included.

The cookie never holds the token. It holds a sign-in the session makes from
the token, `ddb_...`, which:

- lasts 12 hours at most, and never past the token's own expiry;
- ends when the token is revoked, and when the browser sends
  `POST /sign-out`;
- is kept in the session's memory only, so a restart signs every browser
  out; open the URL with `?token=` again.

The cookie is named for the session's port, `datadouble_refine_8750`, and is
`HttpOnly`, `SameSite=Strict`, and `Secure` over HTTPS or through a TLS
proxy named with `--allow-host`. Browsers keep cookies apart by host but not
by port, so the name keeps two sessions on one machine from signing each
other's browsers out. What the name can't do is hide the cookie: the
browser sends it to every server on the same host name, whatever its port.
Another web server on that host can read the sign-in from its requests and
act as its holder until the sign-in ends. That is why the cookie holds a
short-lived sign-in and not the token. Don't sign in with a browser at a
host name that serves pages you don't trust, and sign out when done.

A write that carries only the cookie must also carry an `Origin` header
naming the host it was sent to, as a browser's own `fetch` from the
session's page does. A page on another site can't write with the browser's
cookie that way. Programs use the header instead, and need no `Origin`.

A session compares a token with its stored digest in constant time, and
no response or message quotes a token.

Before it reads a token, a session checks three things about every
request, which the [refine session](refine.md#tokens) page explains: its
`Host` names the session, its `Origin`, if any, is the session's own, and a
`POST` has `Content-Type: application/json`, even one with an empty body
(send `{}`).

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
| `unresolved` | How many decisions are `proposed`, `stale`, `unreviewed` and `adopted`, and how many `questions` are open. |
| `questions` | The open questions about the survey as a whole, such as which sizes to keep, each as `GET /subjects/{key}` gives a subject's. |
| `subjects` | How many subjects have history. |
| `rendered` | Each spec's last `spec.rendered` event and digest. |
| `inquiries` | The inquiries still running. |
| `claims` | Every live [work claim](#claims), as `GET /claims` lists them. |
| `source` | Whether the session can run inquiries. |
| `judge_pass` | How far the session's [judge pass](refine.md#judge-pass) has got, or null when it runs none. |
| `pulled` | The last pull: `at`, `seq` (the last event it took) and `by` (who pulled); null before the first. The session keeps it in memory only, so a restart forgets it. |
| `sources` | Each of the spec's sources by `name`, with the environment `variables` its connection reads: each one's `name`, and whether it is `set` on the server. Never a value. Empty for a session started without a spec. |
| `restart_help` | Whether the session was started with `--restart-help`, whose text `GET /restart-help` gives. |

A session reads a source's connection variables when a connection opens,
from the environment it was started in. A variable that isn't set can't be
set from outside: whoever runs the session sets it and restarts it.
`refine serve --restart-help FILE` names a Markdown file with the
deployment's own steps for that, read once when the session starts, and
`GET /restart-help` serves it as `text/markdown`, or answers `404` when the
session has none.

### `GET /subjects` {#get-subjects}

A summary of every subject with history, in key order. Two query parameters
narrow the list:

- `unresolved=true`, only subjects with a proposed or stale decision, or an
  open question;
- `under=KEY`, only the subject and what is inside it, such as a table's
  columns and their JSON paths.

Each summary has the subject's `key`, its `kind` (`table`, `column`, `path`,
`size`, `code`, `pattern` or `policy`), its `parent`, `version` and `aliases`, its `fact_count`,
its `current` decision on each channel, the ids of its `proposed`, `stale`,
`unreviewed` and `adopted` decisions, its open `questions`, as `choosing`
the most choices any of them offers (0 when none offers any), its running `inquiries`,
whether it is `unresolved`, the kind the newest verdict that still holds
gives it as `judged` (such as `email`, or `none` when the judge found
nothing personal; `null` before any verdict), how many values were read when
every one was `empty` (otherwise 0), the hooks that rewrite it as `rewritten_by`,
for a table the `source` that holds it, and its `live` decisions, the
proposed and accepted ones, in brief:

| Field | Holds |
| --- | --- |
| `id`, `channel`, `status`, `choice` | The decision. |
| `by` | Who last acted on it: whoever accepted it, or for a proposal, whoever proposed it. |
| `at` | When that was: the time of the decision's last event. |
| `reviewed` | Whether a person accepted it in a session, or confirmed it, or a policy a person accepted made it. |
| `review` | For an accepted decision, `reviewed`, `unreviewed` (a session accepted it) or `adopted` (its owner accepted it from a starting spec, and nobody has confirmed it yet); null for any other. |
| `stale` | Whether something it rests on has changed. |

Beside `subjects`, `covered` maps the key of each table in the list, or
holding a subject in it, to the table pattern it takes its disposition from:
the pattern's key, its `glob`, its `disposition` and the pattern's
`decision`. A table a spec excludes only by a pattern has no decision of its
own, and this is how a client knows it is decided. The session matches
patterns with its spec's `case_sensitive` setting.

A table's `source` is the name of the spec's source that holds it. A spec
with one source holds every table there. With several, the session reads
their catalogs once it starts, and `source` is `null` until it has, and for
good if a source can't be reached. It is `null` for every other subject.

A column an `after_transform` hook declares in its `rewrites` is handled by
that hook, and `rewritten_by` lists each such hook in the order they run:
its `file`, `stage`, `number` and `name`, and a `label` to show, such as
`rewritten by hook 2 (blank statuses) of crm-qa.yml`. It is empty for every
other subject.

So one request gives a client every subject's decisions, who made them and
when, which is what the [web view](refine.md#web-view) shows.

### `GET /subjects/{key}` {#get-subject}

One subject's summary, as above, with everything about it in full: its
`events`, as they are in the log, oldest first, which make its audit trail,
and its `facts`, `decisions`, `questions` and `inquiries`. Here `questions`
and `inquiries` list every one, open or not. A question's `choices` lists
the decisions it offers to pick from, as a decision's `choice` is written,
or is empty. A spec that gives a subject two rules leaves such a question,
and a person's decision on that channel answers it. An old key finds the subject
under its new name. A table's `covered` is the table pattern it takes its
disposition from, as in `GET /subjects`, or null. Its `claim` is the live
[work claim](#claims) on the subject or on one that holds it, or null.

### `GET /policies` {#get-policies}

Every [policy](refine.md#policies) decision that is proposed or accepted,
in full as `GET /subjects/{key}` gives a decision, with what it selects
now:

| Field | Holds |
| --- | --- |
| `matches` | The subjects it selects and decides, or would decide once accepted. |
| `held` | The subjects it selects that it leaves alone: a person decided them, or another current policy did first. |
| `decided` | The subjects whose live decision rests on it. |

So a person sees what accepting a policy will do before accepting it.

### `GET /events?since=N&limit=M` {#get-events}

The events after sequence number `since` (default 0), at most `limit` of
them (default 1000), and the log's last sequence number as `seq`. A client
that reads in pages asks again from the last event it got.

### `GET /survey/events.jsonl` {#get-survey-log}

The survey's log, `events.jsonl`, byte for byte as the session wrote it so
far, as `application/x-ndjson`. It ends at the last whole line. This is what
[`datadouble refine pull`](refine.md#pull) fetches. A `GET` with
`?record=true`, as `refine pull` sends, counts as a pull in `GET /survey`'s
`pulled`; other reads of the log, and any `HEAD`, don't. A contributor may pull; `POST
/close?pull=true`, like any close, needs the owner. A client that writes the log anywhere
should check its hash chain first, as `refine pull` does.

### `GET /inquiries/{id}` {#get-inquiry}

One inquiry, named by its `inquiry.asked` event: its `subject`, its kind as
`inquiry`, the `asked` event, its `status` (`running`, `answered`, `failed`
or `interrupted`), the `inquiry.ended` event as `ended`, the `facts` it
wrote, its `error` when it failed, and its whole `answer`. The answer is
kept only while the session that ran the inquiry is running.

### `GET /preview/{table}` {#get-preview}

A table's rows, sampled from the source, with rules applied. Deciding a
table's rules is easier with whole rows in view, and this is what the web
view's row preview shows. The session samples up to 50 rows, inside the
boundary as an [inquiry](../inquiries.md) does, and keeps the sample in
memory so a person can page through it. Four query parameters say what to
send:

| Parameter | Holds |
| --- | --- |
| `values` | `synthetic` (the default) or `real`. |
| `rules` | `none`, `spec` (the default) or `proposals`. |
| `sample` | A sample an earlier preview took, to page through or to see under other rules. Without it, the session takes a new sample. |
| `offset` | The first row of the sample to send, from 0. |

The rules say what each column gets. `none` applies no rule at all. `spec`
applies the accepted decisions, as the spec stands. `proposals` applies the
accepted decisions with each open proposal accepted on top, the newest on a
subject winning. The rules run as the [`try_rule`](../inquiries.md#try-rule) inquiry
runs them, in the anonymizer with a key made for the sample, so a cell shows
what a build makes, though never the same fake or hash. A rule on a whole
column wins over rules on its JSON paths. An `expression` rule runs in the
source's engine, which a preview doesn't ask, so its cells come back
withheld.

The values say what a person may see. With `synthetic`, no real value
leaves the session. A value no rule replaces whole is swapped for a
stand-in: an invented value in the same shape, chosen from the value's class
as the survey's profiling classes it. An email gets a fake email from the
locale pack, a date a valid date, short text a fake the column's name
suggests when it suggests one, and other text the same characters with each
letter and digit replaced. A JSON document keeps its structure and its
keys, except keys that look like data, and gets a stand-in for every value
in it. `scrub`, `shorten` and `paths` rules then run on the stand-in, since they leave
part of what they read in place. `faker`, `hash` and `null` rules read the
real value, as a build does, because nothing of it is left. A value keeps
its stand-in across pages and rule modes.

With `real`, the cells are the values as the rules leave them. Real values
are an exception to the survey's rule that drivers never see a real value,
so a session sends them only when started with `--allow-real-preview`, only
to its owner, and only while it is open. Every other caller gets 403. Each
real response writes a [`preview.viewed`](../survey-format.md#event-types)
event, the table, the rule mode and the row count, before it is sent, and
carries `Cache-Control: no-store`, `Pragma: no-cache` and `Expires: 0`.
[The web view](refine.md#web-preview) explains what a person agrees to
first.

The answer:

| Field | Holds |
| --- | --- |
| `table`, `values`, `rules` | What was asked. |
| `real_preview` | Whether this caller may ask for real values, so a client knows whether to offer them. |
| `sample`, `method`, `sampled` | The sample's id, how the engine chose its rows, and how many it holds. |
| `offset`, `next` | The first row sent, and the offset to ask for next; null when the sample has no more rows. |
| `disposition` | The table's disposition under the rules, `keep`, `structure_only` or `exclude`, perhaps through a table pattern; null when nothing decides it, or under `none`. |
| `columns` | Each column's `name`, `kind` and `type`, its `method` and `rule` in words under the rules, whether a proposal changes it (`proposed`), and whether the engine computes it (`generated`). |
| `rows` | At most five rows, each its `row` number in the sample and its `cells`, one per column. |

A cell holds its `value`, which is null for a null. It also says
`stand_in: true` when any of the value is a stand-in, `error` with one of
`try_rule`'s [reasons](../inquiries.md#try-rule) when the rule failed on it, and
`withheld: "expression"` for an expression's cell. Under `proposals`, each
cell of a column a proposal changes has `before`: the cell as the spec
stands, so a client can show what the proposal does.

A preview never cuts a value short, however large. Instead one response
holds at most 4 MiB of rows. A row that would pass the limit waits for the
next request, and a row too large to send at all comes back as `omitted:
true`, with no cells, so paging carries on past it.

The session keeps the 16 samples used most recently. Asking for an older
one, or for a sample of another table, gets 404, and the client takes a
new sample.
### `POST /rows` {#post-rows}

A few real rows of a table, for an agent an owner [lets read
them](refine.md#agent-rows). Nobody else may call it, and it answers 403
without a live grant, or in a session started without `--allow-agent-rows`.

```json
{"subject": "crm.contacts", "columns": ["title", "notes"], "rows": 10, "client_reported": "asked"}
```

`columns` leaves out nothing when it is missing, and `rows` is 1 to 50, 20 by
default. `client_reported` says how the client got its user's approval:
`asked`, when it asked them, or `option`, when its server was started with
`--allow-rows`. The session records what it is told and can't check it. Any
holder of the agent's token can send either, so the controls that hold are the
owner's grant and the operator's `--allow-agent-rows`.

The answer has the `table`, the `columns` sent, the `rows`, each a list of
values as text in that order, the columns `withheld`, and how many values were
`cut` at 500 characters. A single value that looks like a card or social
security number comes back as `[withheld]`. An answer holds at most 256 KiB of
rows. A `rows.read` event is written first, and the response carries
`Cache-Control: no-store`.

From then on, a write by an agent that quotes one of those values
[directly](refine.md#agent-rows-quotes) is refused with 422.

### `GET /hooks` {#get-hooks}

Every hook of the session's spec files, in file order and then in the order
each stage runs them, as the session [checked](refine.md#hooks) them when
it started:

```json
{"hooks": [{"file": "crm-qa.yml", "stage": "after_transform", "number": 1, "name": "blank statuses", "sql": "UPDATE crm.contacts SET status = NULL;", "rewrites": ["crm.contacts.status"], "check": "matches", "writes": ["crm.contacts.status"], "undeclared": [], "unwritten": [], "unanalyzed": [], "columns": ["crm.contacts.status"], "rewritten": ["crm.contacts.status"], "proposals": [{"statement": "UPDATE crm.contacts SET status = NULL", "subject": "crm.contacts.status", "decisions": [212]}], "judge": null}]}
```

`check` is `matches`, `writes_undeclared` or `unanalyzed`, and `null` for a
`before_load` hook. `writes` names what the script rewrites as it spells
it, and `columns` the survey's keys for the columns it declares or writes
that the survey knows, and `rewritten` the survey's keys for the columns it
declares. `proposals` are the
statements the session proposed as rules, each with the decisions that cite
it. `judge` is the judge model's reading of an `unanalyzed` hook: its
`state` is `reading` while the model reads, then `read`, with the `columns`
the model thinks the script rewrites, or `failed`; `model` names the model.
`judge` is `null` for a hook the model hasn't been asked about.

### `GET /core` {#get-core}

The [core-table ranking](survey.md#sizes), and each way to seed a size from
each ranked table, with a proposal and an estimate per window:

```json
{"ranking": [{"table": "crm.contacts", "fact": 140, "role": "root", "rank": 1, "tables": 2, "rows": 91000, "share": 0.85, "referenced_by": 0, "down": [{"parent": "crm.contacts", "child": "crm.activities.contact_id"}], "busiest": "crm.activities.contact_id"}], "ways": [{"root": "crm.contacts", "seeding": "own", "table": "crm.contacts", "column": "created_at", "follow": ["crm.contacts -> crm.activities.contact_id"], "core": 140, "windows": [{"days": 30, "condition": "\"created_at\" >= :as_of - interval '30 days'", "selected": 1200, "rows": 9100, "bytes": 2048000, "estimated": false, "fact": 151, "name": "contacts-30d", "choice": {"extends": "all", "seeds": {"crm.contacts": "\"created_at\" >= :as_of - interval '30 days'", "crm.activities": "FALSE"}, "follow": ["crm.contacts -> crm.activities.contact_id"]}, "described": "the crm.contacts rows written in the last 30 days, by created_at, with every row that descends from them through 1 child edge: 1,200 crm.contacts rows, and 9,100 rows and 2,048,000 bytes in all"}]}]}
```

`ranking` lists the core tables (`root`), other candidates and lookups, each
with its `core` fact's fields and that fact's sequence number. `ways` lists,
for each core table and candidate, seeding it on its own time `column` or
seeding its busiest child (`seeding` is `child`), with the edges each
follows. A way's windows come from its `seed` facts: `rows` and `bytes` are
`null` when the table's time column changed since profiling counted it.
`choice` is the sizes decision to propose or add, and `name` the size's
suggested name. The list is empty when the survey ranked no table.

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
nothing. When a request has both, the header wins: a browser's
`EventSource` reconnects to the URL it first opened, `?since=` and all, and
says in the header how far it got. A quiet stream gets a comment line every 15 seconds, which keeps
proxies from closing it.

The stream also sends the live [work claims](#claims) whenever they change,
an expiry included, as a message of its own with no `id`, so a reconnect's
`Last-Event-ID` still names the last event:

```text
event: claims
data: {"claims":[{"subject":"crm.contacts","actor":{"id":"survey-agent","kind":"agent","...":"..."},"note":"mapping the contacts","claimed_at":"...","renewed_at":"...","expires_at":"..."}]}
```

It sends none until there is a claim, and an empty list once the last one
goes. When someone [pulls the survey](refine.md#pull), the stream says so in
the same way, as `GET /survey` does under `pulled`. A stream opened after a
pull starts with the last one:

```text
event: pulled
data: {"pulled":{"at":"2026-12-12T09:20:00+00:00","seq":63,"by":"ana@example.com"}}
```

The stream ends after `session.closed`, and when
the session stops.

## Writing {#writing}

Each of these takes `reasoning` and `if_version` too. The version to send is
the version of the subject in the table's last column. `reasoning` is
optional where the body column says so; everywhere else it is required.

| Endpoint | Body | Writes | Version of |
| --- | --- | --- | --- |
| `POST /decisions` | `subject`, `choice`, optional `rests_on` and `evidence` | `decision.proposed`, or `decision.supported` when an open proposal on the subject's channel makes the same choice | the subject |
| `POST /decisions/{id}/amend` | `choice`, optional `rests_on` and `evidence` | `decision.amended` | the decision's subject |
| `POST /decisions/{id}/accept` | optional `reasoning` | `decision.accepted`, and for a person, `decision.rejected` for each other open proposal on its channel. A person who accepts a proposal for a subject that already has a decision on its channel makes a change instead: a new `decision.proposed` with the proposal's choice and grounds, `decision.superseded` for the old one, `decision.accepted`, and `decision.rejected` for the proposal | the decision's subject |
| `POST /decisions/{id}/confirm` | optional `reasoning` | `decision.confirmed`, and for a person, `decision.rejected` for each other open proposal on its channel | the decision's subject |
| `POST /decisions/{id}/reject` | | `decision.rejected` | the decision's subject |
| `POST /decisions/{id}/supersede` | optional `by`, the decision that replaces it | `decision.superseded` | the decision's subject |
| `POST /questions` | `question`, optional `subject`, `to` and `about` | `question.asked` | the subject, or the survey |
| `POST /questions/{id}/answer` | `answer` | `question.answered` | the question's subject, or the survey |
| `POST /questions/{id}/withdraw` | | `question.withdrawn` | the question's subject, or the survey |
| `POST /inquiries` | `subject`, `inquiry`, and the kind's parameters | `inquiry.asked` | the subject |
| `POST /budgets` | optional `holder` and `budget` | `budget.set` | the survey |
| `POST /close` | | `session.closed` | the survey |
| `POST /changes` | `subject`, `choice`, optional `reasoning`, `rests_on` and `evidence` | `decision.proposed`, `decision.superseded` if the subject had a decision, `decision.accepted`, and for a person, `decision.rejected` for each other open proposal on its channel | the subject |
| `POST /changes/{id}/undo` | optional `reasoning` | the events that put back what change `id` replaced | the change's subject |
| `POST /sizes` | `name`, optional `extends`, `seeds`, `follow`, `on_missing` and `reasoning` | as `POST /changes`, for `size/NAME` | the size |
| `POST /sizes/remove` | `name`, optional `reasoning` | `decision.superseded` | the size |
| `POST /patterns` | `glob`, `disposition` (`exclude.tables` or `structure_only`), optional `reasoning` | as `POST /changes`, for `pattern/GLOB` | the pattern |
| `POST /patterns/remove` | `glob`, optional `reasoning` | `decision.superseded`, and a `question.asked` on each table the pattern leaves with no disposition | the pattern |

A contributor may propose, amend, ask, answer, withdraw, inquire, claim and
release subjects, render and ask the assistant. Accepting, rejecting, superseding,
confirming and changing a decision, adding or removing a size or a table
pattern, and undoing one's own change take a decider's role at the subject.
Setting a budget and closing take the
owner's role. An agent may accept a
decision of a kind an owner's grant names, within the grant's subjects
([agents' grants](#post-grants-agents)), and never does the rest. A question
addressed `to` `role/decider` asks whoever decides its subject, and only a
decider there, or an owner, may answer it; one addressed to `role/owner`
takes an owner.

A decision's `choice` is one of the [decision channels](../survey-format.md#decisions):

```json
{"subject": "crm.contacts.email", "choice": {"channel": "handling", "method": "fake", "rule": {"faker": "email"}}, "rests_on": [40], "reasoning": "The app emails these addresses.", "if_version": 40}
```

The [survey format](../survey-format.md) gives the rules each write follows.
Accepting a policy also writes the decisions it makes, in the response's
`also`. A decision can't rest on a contradicted fact or a superseded
decision. Superseding a
decision flags each live decision that rests on it stale and asks its decider
about it, in the response's `also`.

`POST /inquiries` answers `202 Accepted` with the `inquiry.asked` event, and
the inquiry waits for one of the session's workers and runs in the
background. A session takes as many inquiries as it has workers and queue
places; past that it answers `429` and writes nothing. An inquiry asked
while its actor's [budget](#budgets) is used up gets `429 over_budget`, and
writes nothing either. Its parameters are those of the
[kind](../inquiries.md#kinds):

| Kind | Parameters |
| --- | --- |
| `count` | optional `condition` |
| `shape`, `distinct` | none |
| `verdict` | optional `usage`, how the application uses the subject |
| `references` | optional `parents`, the columns to check |
| `example` | `judged`, the kind of value to invent |
| `try_rule` | `rule`, and optional `where` and `parents` |

### Changing a decision {#changes}

`POST /changes` gives a subject a new decision in one request: it proposes
the choice, supersedes the subject's current decision on that channel, if
there is one, and accepts the new one, so the subject is never without a
decision in between. A subject with no decision, such as a column nobody has
decided, takes its first one the same way. Decisions that rested on the one
replaced are flagged stale, as when one is superseded by hand. Choosing what
the current decision already says is refused.

A reason is optional when a person changes, accepts or confirms a decision,
since the choice often speaks for itself. A handling method can still
require one, whatever the request, when choosing it is only safe for a
stated reason. `public_data` does: its reasoning says why the values are
public, and rendering writes it into the spec, so proposing it, changing to
it, amending it and accepting it all need a `reasoning` that isn't blank.
A change to `public_data` with only a new `reasoning` is a change, since the
reason is part of the decision.

`POST /sizes` adds a size, and `POST /patterns` a table pattern, each as a
change on its subject. Each refuses a size or pattern the survey already
has, which is changed with `POST /changes` instead, and a size that extends
one the survey doesn't have. A pattern that keeps the tables it matches
isn't a pattern a spec writes, so it is refused. So, with `422`, is one
that matches a table a person decided to keep with rows, naming those
tables; and `POST /changes` or `POST /decisions/{id}/accept` keeping, with
rows, a table such a pattern covers is refused the same way, naming the
pattern (see [changing and undoing](refine.md#change)). Removing either supersedes
its decision, and no spec renders it any more. A size another size extends
can't be removed until that one is removed or changed.

`POST /decisions/{id}/confirm` confirms a decision adopted from the spec a
survey [started from](refine.md#start-from-specs). Its owner accepted it when
the survey started, without anyone looking at it in a session, so it reads
as `adopted` until a person confirms it. Accepting it again is refused: a
person confirms it instead. Once confirmed it reads as `reviewed`. The same
request confirms a decision the session or an agent accepted, which reads
as `unreviewed` until then: the confirmation changes nothing in the spec,
and the decision keeps its decider. A decision a person accepted has
nothing to confirm, and the request is refused with `422`.

### `POST /accept` {#post-accept}

Accepts what waits inside a table, schema or database at once, as one
[batch](refine.md#batch), or with `dry_run` says what that would do.

| Field | Holds |
| --- | --- |
| `scope` | A database (`crm`), schema (`crm.public`) or table key, or a glob of keys such as `crm.public.order*`. It holds every subject it names and everything inside them. |
| `filter` | Optional: the web view's search, which narrows the batch to the keys it matches, as the tree matches them. |
| `show` | Optional: the statuses the web view's tree shows, such as `["proposed", "unreviewed"]`. The batch takes only subjects whose status is one of them. Default: every status. |
| `changed` | Optional: the tree's "changed since" filter, `all` (the default), `session` (since the session opened) or `pull` (since the last pull). The batch takes only subjects that changed since then. |
| `proposals` | Accept each open proposal. Default false. |
| `unreviewed` | Confirm each decision the session or an agent accepted, and keep each undecided table, and each column the judge found nothing personal in, as a build would. Default false. |
| `reasoning` | Optional; kept on every event the batch writes. |
| `dry_run` | Only say what the batch would do. Default false. |
| `confirm` | For a database scope, the database's name, which must match. |
| `digest` | Optional: the preview's `plan.digest`. The batch is refused with `422` if what it would write is no longer what that preview showed. |

A scope is a database scope when it names a database, or is a glob that
reaches more than one schema, or more than one table in a survey with no
schemas. Without `confirm` set to the database's name, such a batch is
refused with `422`; a glob that reaches more than one database is always
refused. Anyone may preview a batch, but only a person accepts one: an
agent's request without `dry_run` gets `403`. A batch with nothing to do
is refused with `422`.

The answer holds `plan`, what the batch would do, and `dry_run`. `plan` has
the `scope`, `filter`, `level` (`database`, `schema` or `table`), `confirm`
(the name a database scope needs typed, or null), `seq` (the event it was
planned at), `digest` (a short hash of every subject, action and decision
it would write, to send back with the write), `skipped` (each subject left alone, with `why` and `reason`),
and two sides, `proposals` and `unreviewed`, each with its `count`, `kinds`
(the count of each decision kind, such as `handling/keep_real`),
`keeps_real` (how many keep real values) and `items` (each subject, its
`action`: `accept`, `confirm` or `keep`, and its decision and choice). A
batch that writes adds `event`, `also` and `version`, as other writes do,
and `change`, its number in [`GET /changes`](#get-changes).

Each event the batch writes is the person's, and names the batch in a
`batch` field: `first`, the batch's first event, `scope` and `filter`.

### `GET /changes` {#get-changes}

The changes the caller made in the open session, newest first. With
`everyone=true`, every person's. A change is one request in which a person
decided something: `change` (a `POST /changes`, size or pattern added),
`accept`, `reject`, `supersede` (or a size or pattern removed), `confirm`,
and `batch`, a [`POST /accept`](#post-accept). The session
reads them from the log, so a restart keeps them.

| Field | Holds |
| --- | --- |
| `id` | The change's number: the sequence number of its first event. |
| `kind`, `actor`, `at` | What the change did, who made it and when. |
| `subject`, `channel`, `decision`, `choice` | The decision it acted on, and that decision's choice. For a change, the new decision. |
| `before` | What there was before: `unresolved`, `proposed`, `accepted`, `adopted` or `unreviewed`; for a batch, `waiting`. |
| `replaced` | For a change that replaced a decision, that decision's id and choice; otherwise null. |
| `events` | The sequence numbers of the events it wrote. |
| `undone_by` | The first event of its undo, once it is undone; otherwise null. |
| `batch` | For a batch, its `scope` and `filter`, how many it `accepted`, `confirmed` and `kept`, and its `items`, each with its `kind`, subject, channel, decision and choice; otherwise null. A batch's `subject` is its scope. |
| `can_undo`, `why_not` | Whether the caller can undo it now, and if not, why, in plain words that name who and when rather than event or decision numbers, such as "a later change on crm.contacts.email handling, by ana@example.com at 2026-12-11 10:05 UTC, came after it; undo that first". |

### `POST /changes/{id}/undo` {#post-undo}

Undoes a change. Undo never removes events: it writes new ones, each
carrying `undoes`, the change's number, that put back what was there:

| Change | Undo writes |
| --- | --- |
| a change | `decision.superseded` for the new decision, and `decision.accepted` for the one it replaced, if any, which is then current again |
| an acceptance of a proposal | `decision.reopened`, which makes the decision a proposal again, waiting as it did before |
| a rejection | `decision.reopened`, which makes the decision a proposal again |
| a supersession | `decision.accepted`, which makes the decision current again |
| a confirmation | `decision.unconfirmed`, so the decision reads as `adopted`, or `unreviewed`, again |
| a batch | the undo of each acceptance, confirmation and keep in it, all at once |

A decision accepted again by an undo comes back as it was: whoever accepted
it, adopted or reviewed, confirmed or not. Only the person who made a
change, while they still decide at its subject, or the session's owner, may
undo it; anyone else gets `403`. A lock binds an undo as it binds the
change, with `423`. Undo
goes from the newest back: a change on a subject and channel that a later
change, not yet undone, also touched is refused with `422`, naming the later
one. So is a change already undone, one whose decision the session itself
has moved on since, a size another size now extends, and an acceptance of a
decision that was already accepted, a reaffirmation or a review, which has
nothing to put back. A batch is undone whole: its undo checks no
`if_version`, since it is about many subjects, and is refused instead while
anything in it has moved on.

### `GET /patterns/preview?glob=GLOB` {#get-pattern-preview}

The survey's tables a table pattern would match, as a person types it,
before anything is decided. It matches exactly as a build does, part by part
from the right and with the spec's `case_sensitive` setting. Each of its
`tables` has the `table`, its own `disposition`, the pattern that `covered`
it so far, its newest write on the source (`written`), and `named`: why a
spec keeps it by name, if it does. A size seeds it, a rule anonymizes one of
its columns, or a person accepted keeping it. `kept_by_name` lists those
tables, since a pattern that excludes one takes it out of the copy all the
same. A glob that isn't a table pattern, such as a plain name, is refused.

### `POST /sizes/estimate` {#post-sizes-estimate}

About how many rows and bytes of each table a size would copy, worked out from
what the survey recorded. It asks the source nothing and writes nothing, so it
takes no `reasoning` or `if_version`. It is a `POST` because a size's rules
don't fit in a URL. The body has at least one of `size` and `choice`:

| Field | Meaning |
|---|---|
| `size` | The name of a size. Alone, it estimates the size's decision, or its newest proposal when it has none |
| `choice` | A size's rules, saved or not: `extends`, `seeds`, `follow` and `on_missing`, as `POST /sizes` takes them. An empty `follow` or `on_missing` says there are none, and leaving it out keeps what the size's spec file says. With `size`, it stands in for that size's own |
| `limit` | The most tables to list. The totals still count every table |
| `references` | `true` to list too what each reference adds or saves (below) |

```json
{"size": "contacts-30d", "seq": 212, "rows": 9100, "bytes": 2048000, "full_rows": 107000, "full_bytes": 24100000, "unknown": [], "unselected": "fail", "problems": [], "tables": [{"table": "crm.activities", "rows": 7900, "bytes": 1777000, "share": 0.8677, "full_rows": 91000, "full_bytes": 20470000, "certainty": "estimated", "why": "child", "reasons": [{"why": "child", "rows": 7900, "parent": "crm.contacts", "child": "crm.activities.contact_id"}], "condition": null, "basis": null, "needs_fallback": [], "dropped": [], "shortened": [], "unmeasured": []}], "more": 11}
```

`tables` are largest first, and `more` counts those `limit` left out. `full_rows`
and `full_bytes` are the source's. A number the survey doesn't have is `null`.
`unknown` lists the tables whose bytes no total includes, since the survey has no
size for them. `problems` lists what a build may refuse, or the estimate can't
follow: a seed for a table the survey doesn't know, two seeds for one table, a
reference that fits several columns, or a spec file that can't be read. Of two
seeds, the estimate uses the size's own. A table's other fields are:

| Field | Meaning |
|---|---|
| `certainty` | `counted`, `estimated` from counts, `guess` when something it rests on was never counted, or `unknown` |
| `why`, `reasons` | What gives it rows, the reason with the most first: `whole`, `condition`, `child` (it comes with the parent), `parent` (the child refers to it), `unselected`, `empty` or `left_out` |
| `condition`, `basis` | Its condition in this size, and what a guess rests on, when that is the condition or the table's size |
| `needs_fallback` | The columns that refer to it and would need an `on_missing` if it had no rows |
| `dropped` | Its columns with `on_missing: drop` that leave out some of the rows it would have |
| `shortened`, `unmeasured` | Its columns with an accepted `shorten`: those whose saving `bytes` counts, and those it counts at full length, since the survey can't tell what theirs saves. Both are empty when the size copies none of the table's rows |

With `references`, the answer has `follow`, every reference the size follows down,
and `references`, a list of those it decides about:

```json
{"follow": "crm.contacts -> crm.activities.contact_id", "on_missing": "crm.activities.contact_id -> crm.contacts", "parent": "crm.contacts", "child": "crm.activities.contact_id", "setting": "follow", "tie": "part", "reason": "An activity is one contact's.", "fact": 188, "rows": 7900, "bytes": 1777000}
```

| Field | Meaning |
|---|---|
| `follow`, `on_missing` | The reference as those two fields of a size's choice write it |
| `setting` | `follow` when the size copies the child rows, `fallback` when it doesn't bring in the parent rows, or `left_out` when it could follow the reference and doesn't |
| `tie`, `reason`, `fact` | [What a child row is to its parent](refine.md#finding-references), why, and the `tie` fact that says so. `null` when nothing does |
| `rows`, `bytes` | What the followed rows add to the size, or what the size would gain without the fallback, or by following the reference |

It lists at most 60, followed ones first, and stops estimating after 3 seconds. The
rest then have `null` for `rows` and `bytes`. Two references that bring in the same
rows each count them only when the other doesn't, so the numbers don't add up to
the total.

[How it estimates](refine.md#largest-tables) says what it assumes. An unknown
size answers `404`. A body with neither field, a base size the survey doesn't
have, and a size whose spec file uses a Jailer model answer `422`.

### Closing {#close}

`POST /close` ends the session. Only a person can close it, and the process
exits once it answers. Since nothing can pull the survey after that,
`POST /close?pull=true` also returns the log as it closed, as `log`, the
text of `events.jsonl` with `session.closed` at its end, and counts as a
pull. `refine pull --close` uses it.

Where a [lock](#locks) holds a subject's channel, a proposal from anyone
but its locker or an owner is written as a `question.asked` event to the
locker instead of a decision. The question quotes the proposed choice, and
its `about` names the locked decision and the proposal's `rests_on`. The
answer has that event as its `event`, so a caller reads its `type` to tell
which it got. Amending, accepting or superseding where a lock holds answers
`423`.

### `POST /render` {#post-render}

A preview of every spec the accepted decisions render, without writing any
file. The body may hold `files`, the current spec files' texts by name, and
each spec is rendered into its file. It takes no `reasoning` or
`if_version`, since it writes nothing.

```json
{"specs": [{"file": "crm-qa.yml", "text": "name: crm-qa\n..."}]}
```

### `POST /assistant` {#post-assistant}

A person can ask for something in plain words, such as "show me an example of
what this column holds" or "fake these the same way as `crm.contacts.email`".
The session asks its judge model, which runs inside the privacy boundary, to
turn the request into a plan: the writes above that would carry it out. The
endpoint only plans, and the web view doesn't use it. It writes nothing and
runs nothing, so like `POST /render` it takes no `reasoning` or `if_version`. A
client shows the plan, and once the person confirms it, sends each step itself
with the person's own sign-in. Their role, locks, grants and budget then apply
to every step, as if they had clicked the buttons.

The body holds the `request`, up to 2,000 characters, and optionally the
`subject` the person has in view:

```json
{"request": "fake the name columns as names", "subject": "crm.contacts"}
```

The answer names the `model` that planned, gives its `reply`, the `steps` of
its plan, and how many steps it `dropped`:

```json
{"model": "example/instruct-70b", "reply": "I'll fake the name column as names.", "steps": [{"method": "POST", "path": "changes", "body": {"subject": "crm.contacts.name", "choice": {"channel": "handling", "method": "fake", "rule": {"faker": "name"}}, "reasoning": "The column holds people's names."}, "says": "Fake crm.contacts.name as names", "version_of": "crm.contacts.name"}], "dropped": 0}
```

Each step is a `POST` to a `path` relative to the session's address:
`decisions`, `decisions/{id}/accept`, `decisions/{id}/reject`,
`decisions/{id}/confirm`, `changes`, `changes/{id}/undo`, `inquiries`,
`questions`, `questions/{id}/answer`, `patterns`, `patterns/remove`, `sizes`
or `sizes/remove`. The session checks each step's `body` against that
endpoint's own body, and drops a step with any other path, a body that
doesn't fit, or an id the survey doesn't have. A body holds no `if_version`.
The browser sends the version of the subject `version_of` names, as the
[table above](#writing) says, or the survey's version when it is null. A
step the model gave no reason gets one that quotes the request, and `says`
tells the person what the step does. A plan may have no steps when the model
only answers in its `reply`. An answer the session can't read has none
either, and its reply says so.

The model never sees a real value. It reads the pipeline's name, the caller
and their role, and the subject in view: its live decisions, its open
questions, its facts, which hold counts, shapes, verdicts and invented
examples, and for a table its columns. It also reads the decisions of the
subjects the request names, the caller's own changes in the session, the
sizes and table patterns, and up to 500 of the survey's table keys.

Each request spends one of the caller's judge calls from their
[budget](#budgets), and one made while any limit of that budget is used up
gets `429 over_budget`. A session with no judge model that can plan answers
`503 no_model`: one started without a spec, or whose judge isn't a
generative model. A model that fails answers `502 model`, whose
message quotes neither the request nor the answer. Any role may ask, and so
may agents, since the endpoint writes nothing.

## Claims and budgets {#coordination}

The [refine session](refine.md#side-by-side) page explains what claims and
budgets are for. These endpoints take no `reasoning` or `if_version`, except
`POST /budgets` above, since a claim isn't an event.

### `GET /claims` {#claims}

Every live claim, in subject order:

```json
{"claims": [{"subject": "crm.contacts", "actor": {"id": "survey-agent", "kind": "agent", "model": "claude-opus-5-5", "sponsor": "ana@example.com"}, "note": "mapping the contacts", "claimed_at": "2026-12-12T09:00:00+00:00", "renewed_at": "2026-12-12T09:12:41+00:00", "expires_at": "2026-12-12T09:42:41+00:00"}]}
```

`renewed_at` is when the claimant last claimed the subject again or wrote
about it, and `expires_at` is 30 minutes after that.

### `POST /claims` {#post-claims}

Claims `subject` for the caller, with an optional `note`, and answers with
the `claim`. Claiming a subject the caller already holds renews the claim,
and keeps its note unless a new one is given. A claim on a subject that
holds the caller's own claims, such as a table holding a column they
claimed, takes those in. When another actor holds a live claim on the
subject, on one inside it or on one that holds it, the answer is
`409 claimed`, whose `claim` is theirs.

### `POST /claims/release` {#post-claims-release}

Ends the claim on `subject`, and answers with it as `released`. A caller
releases their own claim; the owner may release anyone's. Another
contributor's attempt is refused, and a subject nobody holds gets `404`.

### `GET /budgets` {#budgets}

Every [inquiry budget](refine.md#budgets) and what it has used:

```json
{"window": 3600, "default": {"inquiries": 60}, "actors": [{"actor": "session/survey", "budget": {"judge_calls": 500}, "from": "own", "used": {"inquiries": 12, "rows": 2400, "judge_calls": 12}, "over": null}, {"actor": "survey-agent", "budget": {"inquiries": 60}, "from": "default", "used": {"inquiries": 60, "rows": 9000, "judge_calls": 4}, "over": {"limit": "inquiries", "allowed": 60, "used": 60, "resets_at": "2026-12-12T10:02:13+00:00"}}]}
```

`window` is the hour, in seconds. `default` is the budget of every person
and agent without one of their own. `actors` lists every actor with a budget
of its own, every actor that used anything in the window, and always
`session/survey`, the session's judge pass. For each, `budget` is the one it
spends and `from` says whose that is, `own` or `default`, or null with no
budget. `used` counts what it used in the window, and `over` names the limit
it has used up, if any, and when that frees up; a `resets_at` of null means
a limit of 0. Any caller may read it.

## Roles, agents' grants and locks {#access}

These endpoints change who may decide what. Each takes `reasoning` and
`if_version` too, and writes an event the [survey
format](../survey-format.md#access) describes, so what they set travels with
the survey into every later session.

| Endpoint | Body | Writes | Version of |
| --- | --- | --- | --- |
| `POST /grants/roles` | `holder`, `role`, optional `within` | `role.granted` | the survey |
| `POST /grants/agents` | `agent`, `accept`, `lock`, `rows_until`, optional `within` | `agent.granted` | the survey |
| `POST /grants/{id}/revoke` | | `grant.revoked` | the survey |
| `POST /locks` | `decision`, `subject` or `policy` | `lock.placed` | the subject, or the survey for a policy |
| `POST /locks/{id}/lift` | | `lock.lifted` | the lock's subject, or the survey |

Grants answer `201 Created`, and so does placing a lock.

### `GET /access` {#get-access}

Every role grant, agent's grant and lock, revoked and lifted ones included,
as `roles`, `agents` and `locks`. A grant has its `id`, who it names, what
it gives, its `within`, who granted it (`by`), when, and the event that
`revoked` it, if one did. A lock has its `id`, its `subject`, `decision` or
`policy`, who placed it (`by`), whether an agent did (`agents`), its
`reasoning`, and the event that `lifted` it, if one did. Each subject's
summary in `GET /subjects` also lists, as `locks`, the ids of the live locks
that hold anything of it.

### `POST /grants/roles` {#post-grants-roles}

Owner only. Gives a person a role, `contributor`, `decider` or `owner`, on
top of the one their token or sign-in carries. `within` lists the subjects it
holds in, as subject keys or globs such as `crm.leads.*`; without it, the
role holds in the whole survey. A role grant never takes a role away.

```json
{"holder": "ben@example.com", "role": "decider", "within": ["crm.leads"], "reasoning": "Ben owns the leads tables.", "if_version": 88}
```

### `POST /grants/agents` {#post-grants-agents}

Owner only. Lets an agent accept the decision kinds `accept` names, and with
`lock` set, place locks, within `within`. A kind is a channel, such as
`relations`, or a channel and a method or disposition, such as
`handling/false_alarm` or `disposition/exclude`. What the agent accepts names
it as `decided_by` and stays unreviewed until a person accepts it again.

`rows_until`, a time with its offset at most 7 days ahead, lets the agent read
[real rows](#post-rows) of those tables until then, or until the session is
closed. `GET /access` then shows it as null. A session started without
`--allow-agent-rows` refuses it. A grant gives at least one of the three.

```json
{"agent": "survey-agent", "accept": ["handling/false_alarm"], "within": ["crm.contacts"], "reasoning": "Its name-hint calls on contacts were right every time.", "if_version": 90}
```

### `POST /grants/{id}/revoke` {#post-grants-revoke}

Owner only. Ends a role grant or an agent's grant.

### Locks {#locks}

`POST /locks` places a lock with its `reasoning`, which says why the
decision is settled. It names one of:

- `decision`, an accepted decision, whose channel it holds while the
  decision is accepted;
- `subject`, which it holds with everything inside it, every channel;
- `policy`, a policy's id, with no subject.

A decider places locks where they decide, an owner anywhere, and an agent
where its grant lets it lock. `POST /locks/{id}/lift` lifts a lock. Its
locker and owners may lift it, and any person who decides where it holds
may lift a lock an agent placed.

## Callers and tokens {#tokens}

### `GET /me` {#get-me}

Who the caller is: their `actor`, their `role` in the survey as a whole,
what the survey grants them, as `granted` (`roles` for a person, `agents`
for an agent, as `GET /access` shows them), and their `token`'s record, as
below. A browser signed in through the organization's provider has no
token, so `token` is `null`.

### `POST /sign-out` {#post-sign-out}

Ends the browser sign-in the request's cookie holds, and clears the cookie.
It answers `{"signed_out": true}`, or `false` for a request that came with
a bearer token, which it leaves alone. Revoke a token to end it.

### Streams re-check their token {#stream-tokens}

`GET /events/stream` checks its caller's token when it connects, and again
on every event and every second after. When the token is revoked or
expires, when an agent's sponsor no longer holds a live token, or when a
browser's sign-in ends, the stream sends the comment
`: the token no longer works; the stream ends` and ends.

### `POST /tokens` {#post-tokens}

Owner only. Issues a token and answers `201 Created` with it, as `token`,
and its `record`. The token is shown in this response only; the session
keeps its digest.

| Field | Holds |
| --- | --- |
| `holder` | The person's login or address, or the agent's name, as an [actor id](../survey-format.md#actors). |
| `kind` | `human` or `agent`. |
| `model` | For an agent, the model it runs on. |
| `sponsor` | For an agent, the person it acts for, who must hold a live token. Default: the caller. |
| `role` | `contributor` (the default), `decider` or `owner`. An agent's token is always a contributor's. |
| `expires_in_hours` | How long the token lasts, 1 to 2160 hours. Default: 168, a week. |

```json
{"holder": "survey-agent", "kind": "agent", "model": "claude-opus-5-5", "expires_in_hours": 24}
```

### `GET /tokens` {#get-tokens}

Owner only. Every token's record, live or not, in the order they were
issued. A record has the token's `id`, its `actor`, `role`, `issued_by`,
`issued_at`, `expires_at` and `revoked_at`, whether it is the owner's own
token (`founding`), and whether it is `live` now. It never holds the token
or its digest.

### `POST /tokens/{id}/revoke` {#post-revoke}

Owner only. Revokes a token at once, and answers with its record. Revoking
a token again changes nothing. The owner's own token can't be revoked
here: serve the session again with `--new-owner-token` to replace it.

## Signing in through a provider {#oidc}

A session started with `--oidc` ([signing in](refine.md#oidc)) also signs
browsers in through the organization's OpenID Connect provider. Neither
endpoint needs a token.

### `GET /oidc/sign-in` {#get-oidc-sign-in}

Sends the browser to the provider's sign-in page with `303 See Other`, using
the authorization-code flow with PKCE. It sets a short-lived cookie,
`datadouble_refine_8750_oidc`, that ties the sign-in to this browser. A
session without a sign-in file answers `404`.

### `GET /oidc/callback` {#get-oidc-callback}

Where the provider sends the browser back. The session trades the code for
an ID token, checks it, and finds the person in the sign-in file. It then
sets the same sign-in cookie a token's URL sets and answers with a page that
moves on to `/` by itself. A sign-in this browser didn't start, or one older
than 10 minutes, answers `401`. A token that doesn't hold also answers `401`.
A person the file doesn't list answers `403`, and a provider that can't be
reached or answers wrongly answers `502`.

## The web view's files {#web-view}

### `GET /` and `GET /ui/{name}` {#get-web-view}

The [web view](refine.md#web-view): `GET /` is its page, where the owner URL
lands, and `GET /ui/{name}` the files it loads. They hold nothing about the
survey, so they need no token, though they pass the same checks of `Host`
and `Origin` as every request, and a `?token=` on them signs a browser in.
Each is sent with a `Content-Security-Policy` that allows only the
session's own files and no inline script, `X-Content-Type-Options:
nosniff`, and an `ETag`, so a browser asks again with `If-None-Match` and
gets `304 Not Modified` while the file is unchanged.

## Errors {#errors}

A request that fails gets a JSON body with an `error` code and a `message`
that explains it:

| Status | `error` | When |
| --- | --- | --- |
| 401 | `unauthorized` | The request has no token, or one that is unknown, expired or revoked, or an agent's whose sponsor holds no live token. The response has a `WWW-Authenticate: Bearer` header. |
| 403 | `forbidden` | The caller's role doesn't allow the endpoint, or the write at that subject, or an agent's grants don't; the `Origin` is another site's; a write carried only the cookie and no `Origin`; a real preview was asked of a session that doesn't serve one, or by someone other than its owner; or an undo of someone else's change by a person who isn't the session's owner. |
| 404 | `not_found` | No decision, question, inquiry, subject, token or preview sample has that id or key. |
| 409 | `claimed` | A claim on a subject another actor holds a live claim on, or on one inside or around it. The body also has their `claim`. |
| 409 | `stale_version` | `if_version` is not the subject's version. The body also has the `subject`, its `version`, and the `events` the caller missed. |
| 410 | `closed` | The session is closed and takes no more writes, or sends no real preview. |
| 415 | `unsupported_media_type` | A `POST` without `Content-Type: application/json`. |
| 421 | `misdirected` | The `Host` doesn't name the session. |
| 422 | `invalid_request` | The body doesn't fit the endpoint. `details` lists each problem's `location` and `problem`. |
| 422 | `refused` | The survey's rules refuse the write, a key or a spec file can't be read, or a preview's parameters, table or sample can't be used. |
| 423 | `locked` | A lock holds what the write would change, and the caller is not its locker or an owner. Propose the change instead. |
| 429 | `over_budget` | An inquiry, or a request to the assistant, while one of its actor's budget limits is used up. The body also has the `actor`, the `limit`, how much is `allowed` and `used`, and `resets_at`, when it frees up, or null for a limit of 0. A `Retry-After` header gives the seconds to wait. |
| 429 | `too_many_inquiries` | An inquiry, while as many are running or waiting as the session takes (`--workers` plus `--queue`). Ask again once some have ended. |
| 502 | `provider` | Signing in through the organization's provider, which couldn't be reached or answered with something the session can't use. |
| 502 | `model` | A request to the assistant, whose judge model failed. The message quotes neither the request nor the model's answer. |
| 503 | `no_source` | An inquiry or a preview, in a session started without a spec. |
| 503 | `source_unreachable` | A preview of rows whose source can't be connected to. |
| 503 | `no_model` | A request to the assistant, in a session with no judge model that can plan: one started without a spec, or whose judge isn't a generative model. |

A 409 is not a failure to report: the caller reads the missed events, decides
again whether the write still makes sense, and retries it with the new
version.
