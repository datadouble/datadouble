# The survey format {#survey-format}

Working out what a pipeline should copy takes many rounds. Someone profiles
the source, a judge model looks at the columns, a person reads the code that
uses a table, an agent proposes a rule, and someone accepts it or asks a
question. If what each round learned lives in spec comments, chat logs and
people's heads, the next round starts over.

A **survey** keeps all of it in one place: what is known about a pipeline's
source (facts), what has been decided (decisions), what is still open
(questions), and who did each thing, when and why. There is one survey per
pipeline, and the pipeline's specs, such as `crm-qa` and `crm-dev`, are
rendered from it. A survey holds no real values, so it can leave the privacy
boundary and be committed beside the specs.

This page describes the survey's file format. It covers, in order:

1. the log file and its header;
2. the names, called subject keys, that every fact, decision and question is
   filed under;
3. the events, starting with what they share;
4. facts, decisions and questions, and the rules for each;
5. how the current state is built from the log;
6. how the log guards its integrity;
7. why the format can't hold a real value.

The `datadouble.survey` package of the core library reads and writes the
format (decision 196), and [rendering](survey-rendering.md) turns a survey
into its pipeline's specs. A [refine session](using/refine.md) holds a survey
while people and agents work on it.

## The log {#log}

A survey is one file, `events.jsonl`, and it is the only durable store. It is
append-only: lines are added at the end and never changed. Each line is one
JSON object.

The first line is the **header**:

```json
{"format_version":1,"pipeline":"crm","table_parts":2,"created_at":"2026-12-11T09:00:00Z"}
```

- `format_version` is the version of this format. A release reads the
  versions it knows and refuses any other, with a message that names the
  version it found.
- `pipeline` is the pipeline's name. Specs rendered from the survey are named
  from it.
- `table_parts` is how many parts the survey names a table with, which
  follows how the pipeline's specs name tables. Specs whose MySQL source URL
  names a database can name tables bare, `contacts`, so their survey takes 1.
  Specs that write `crm.contacts` take 2, and PostgreSQL's
  `crm.public.contacts` takes 3. A survey that `datadouble survey` starts
  takes every part the source's catalog gives a table, 2 for MySQL and 3 for
  PostgreSQL, and its rendered specs name tables in full. The next section
  explains why the log needs it.
- `created_at` is when the survey was started.

Every line after the header is one **event**. An event records one thing that
happened, such as a fact found or a decision accepted. Its sequence number
(`seq`) is its place in the log, starting at 1.

## Subject keys {#keys}

Every fact and decision, and most questions, are about something in the
source: a table, a column, a value inside a JSON column. A **subject key**
names that thing in a form a person can read and type.

| Subject | Key | Example |
| --- | --- | --- |
| source | `source/` and the source's name | `source/crm` |
| table | the table's namespaces and name | `crm.contacts` |
| column | the table's key and the column | `crm.contacts.email` |
| JSON path | a column's key, `:`, and a path | `crm.leads.payload:$.consumer.phone` |
| size | `size/` and the size's name | `size/qa` |
| code base | `code/`, a name, `@` and a revision | `code/web-app@4f2a1c` |
| table pattern | `pattern/` and the glob | `pattern/tmp_*` |
| policy | `policy/` and the policy's name | `policy/staff-names` |

A size is one of the specs the survey renders, such as the `qa` size of the
`crm` pipeline. A code base is a repository whose code uses the source, at
one revision. A decision's evidence cites it, and it needn't be recorded
anywhere first. A table pattern is a glob a spec's `exclude.tables` or
`structure_only` lists, such as `"tmp_*"` or `"TABLE *"`, written after the
prefix exactly as the spec writes it, spaces and all. It matches tables as a
build matches them, part by part from the right, and with the spec's
`case_sensitive` setting. A policy is a rule stated once that decides many
subjects, such as "staff names stay real"; [policies](#policies) describes
it. Its name follows the same rule as a size's: lowercase letters, digits,
`-` and `_`.

Every table key in one survey has the same number of parts, so the key
`crm.contacts.email` is a column in a survey that names tables in two parts
and a table in one that names them in three. That is why the header records
`table_parts`: with it, a key's number of parts says whether it names a table
or a column. An inquiry finds a key's table in the source the way a spec
does, matching its parts from the right, so `contacts` finds
`crm.contacts`. A table whose whole name is the key wins, and a key that
fits several tables fails, naming them. A reference whose parent the
survey's number of parts can't name alone is left unchecked.

A JSON path uses the same small subset of JSONPath as anonymization's
`paths` rules: `.name` or `["name"]` for a member, `[0]` for an element, and
`[*]` or `.*` for every member or element. A key always holds the path's
normal form, so `$.items.*.sku` and `$.items[*].sku` are one key, written
`crm.orders.body:$.items[*].sku`.

A part with characters other than letters, digits, `_`, `$`, `#` and `-` is
written in double quotes, with a quote inside it doubled:
`crm."order items".id`.

### Renames {#renames}

Tables and columns get renamed. When `crm.contacts` becomes `crm.people`, a
`subject.renamed` event records it, and the old key becomes an **alias** of
the new one. Everything filed under the old key moves to the new one: the
table's facts, decisions and questions, and those of its columns and JSON
paths. An event written later with the old key is filed under the new one.
Renames compose, so a column renamed and then moved with its table is found
under any of its old names.

A rename keeps a subject's kind: a table is renamed to a table. The new key
must have no history of its own, and the old key must be a subject's current
name. A key that is only an alias has no history of its own, so a rename can
use it again: after `crm.contacts` becomes `crm.people`, `crm.people` can
become `crm.contacts` once more. Renaming to a key ends every alias at that
key or inside it. So if the column `crm.people.x` became `crm.users.z`, and
then the table `crm.old` becomes `crm.people`, the key `crm.people.x` names
the column that came from `crm.old.x`, not `crm.users.z`. A code base doesn't take renames.

## Events {#events}

Every event has the same envelope, and a payload that depends on its type.

```json
{"seq":42,"at":"2026-12-11T09:14:03Z","actor":{"id":"mapper","kind":"agent","model":"claude-opus","sponsor":"ana@example.com"},"evidence":[{"event":40}],"prev":"sha256:9f2c...","subject":"crm.contacts.email","reasoning":"The column holds addresses that the app emails.","type":"decision.proposed","choice":{"channel":"handling","method":"fake","rule":{"faker":"email"}},"rests_on":[40]}
```

The envelope has these fields:

- `seq`, the event's place in the log.
- `at`, when it was written, in UTC.
- `actor`, who wrote it (below).
- `subject`, the key of what the event is about. Facts and decisions always
  have one; a question about the survey as a whole doesn't.
- `reasoning`, why the actor did it, in its own words. An amendment, a
  rejection and a stale flag must have it. A proposal, an acceptance, a
  supersession and the events below that confirm and undo may leave it out,
  since a person changing or confirming a decision often has nothing to add
  to the choice itself; the API still asks a proposal made on its own for
  one.
- `evidence`, a list of what supports it: another event (`{"event": 40}`), a
  place in a repository at a commit (`{"code": "code/web-app@4f2a1c", "path":
  "app/models/contact.rb", "line": 12}`), a PII scan finding (`{"scan":
  "email", "found": 3}`), which names the detector and how many values it
  matched, never the values, or a statement of a hook in the spec files
  (`{"hook": "UPDATE crm.contacts SET status = 'active'"}`). The count is
  left out when it isn't known, as when
  [drift](survey-rendering.md#drift) reads an allowed finding from a spec. A
  decision that cites a hook statement is a rule that does what the
  statement does; when a person accepts it, rendering takes the statement
  out of its hook (see [hooks in a refine session](using/refine.md#hooks)).
- `prev`, the hash of the line before (see [integrity](#integrity)).
- `type`, which says what the payload holds.

The log sets `seq`, `at` and `prev` when it writes the event, whatever the
writer gave.

### Actors {#actors}

An **actor** is who wrote an event. It has an `id` and a `kind`:

- `human`: a person. Only a person can close a session, confirm a
  decision, or write the events that undo a change, and a person's
  acceptance marks a decision as reviewed.
- `agent`: a program, usually a language model, acting for a person. It names
  its `model` and its `sponsor`, the person it acts for.
- `session`: the session process itself. Its id starts with `session/`, such
  as `session/survey`, and only a session's id does.
- `unknown`: someone the survey can't name, such as whoever edited a spec by
  hand. [Drift](survey-rendering.md#drift) proposes the differences it finds
  in the specs as the actor `unknown`. Like a person, it names no model and
  no sponsor.
- `policy`: a [policy](#policies) a person accepted, deciding the subjects
  it selects. Its id is the policy's key, such as `policy/staff-names`, and
  only a policy's id starts with `policy/`. The session writes its events.

Agents propose; people decide. An agent or an unknown actor can propose and
amend decisions, and ask questions, but can't reject or supersede a decision,
and accepts one only where an owner's grant lets an agent accept its kind
([access](#access)). A policy only proposes, accepts and supersedes
decisions, and only the ones its policy makes.

### Event types {#event-types}

| Type | Payload | What it records |
| --- | --- | --- |
| `fact.observed` | `fact` | Something found out about the subject. |
| `fact.contradicted` | `fact`, `by` | A fact that no longer holds, perhaps because a newer fact `by` says otherwise. |
| `fact.remapped` | `fact` | A fact that belongs to another subject: the event's `subject`. |
| `subject.renamed` | `old` | The subject's previous key, now an alias. |
| `decision.proposed` | `choice`, `rests_on`, `batch` | A proposed decision on one of the subject's channels. |
| `decision.supported` | `decision` | Another actor proposed the same choice while the decision was open, and supports it. |
| `decision.amended` | `decision`, `choice`, `rests_on` | A proposed decision's new choice. |
| `decision.accepted` | `decision`, `undoes`, `batch` | A decision accepted, or a stale one reaffirmed. With `undoes`, a superseded decision made current again by an undo. |
| `decision.rejected` | `decision` | A proposed decision turned down. |
| `decision.superseded` | `decision`, `by`, `undoes` | An accepted decision that stops being current, perhaps for decision `by`, or because an undo wrote it. |
| `decision.flagged_stale` | `decision`, `cause` | A decision whose ground changed: `cause` is a fact or decision it rests on. |
| `decision.confirmed` | `decision`, `batch` | A person says a decision adopted from a starting spec, or one a session or an agent accepted, looks right. |
| `decision.unconfirmed` | `decision`, `undoes` | An undo takes a confirmation back: the decision reads as adopted, or unreviewed, again. |
| `decision.reopened` | `decision`, `undoes` | An undo takes a rejection or an acceptance back: the decision is a proposal again. |
| `question.asked` | `question`, `to`, `about` | A question, perhaps for one actor, perhaps about facts and decisions. |
| `question.answered` | `question`, `answer` | An open question's answer. |
| `question.withdrawn` | `question` | An open question no longer needed. |
| `code.added` | `location`, `ref`, `paths`, `credentials`, `pinned` | Earlier versions only: a code base a session scanned, at the subject's revision, and where it lives. |
| `code.updated` | `previous` | Earlier versions only: a code base moved from revision `previous` to the subject's. |
| `code.removed` | | Earlier versions only: a code base taken out of the survey, at the subject's revision. |
| `inquiry.asked` | `inquiry` and its parameters | An [inquiry](inquiries.md) about the subject, started. |
| `inquiry.ended` | `inquiry`, `outcome`, `facts`, `error` | An inquiry `answered` with `facts`, `failed` with an `error`, or `interrupted`. |
| `session.opened` | `mode`, `owner` | A session of mode `survey` or `refine`, and the person who started it. |
| `session.closed` | | The session ended. |
| `spec.rendered` | `spec`, `digest` | A spec rendered from the accepted decisions, and its file's hash. |
| `spec.adopted` | `file`, `digest` | A spec file a new survey started from, by its name, and its hash. Only a person adopts a spec. |
| `budget.set` | `holder`, `budget` | An actor's [inquiry budget](using/refine.md#budgets), or with no `holder` the default; with no `budget`, the budget goes. Only a person sets one, and it has no subject. |
| `preview.viewed` | `rules`, `rows` | A person saw `rows` real rows of the subject table in a [row preview](using/refine.md#web-preview), with the rules `none`, `spec` or `proposals`. |
| `rows.read` | `columns`, `rows`, `grant`, `client_reported` | An agent was sent `rows` [real rows](using/refine.md#agent-rows) of the subject table, in those columns, under that grant. `client_reported` is how the agent's client says its user approved, `asked` or `option`, which the session can't check. |
| `role.granted` | `holder`, `role`, `within` | A person given a role, in the whole survey or within some subjects. |
| `agent.granted` | `agent`, `accept`, `lock`, `rows_until`, `within` | An agent allowed to accept some kinds of decision, to place locks, or to read real rows until a time, within some subjects. |
| `grant.revoked` | `grant` | A role or an agent's grant that no longer holds. |
| `lock.placed` | `decision`, `policy` | A decision, a subject and all inside it, or a policy, settled. |
| `lock.lifted` | `lock` | A lock that no longer holds. |

Sessions up to version 0.4 scanned the application's code and wrote the
`code.*` events and `code_use` facts. Newer sessions read them in older surveys
and write none ([decision 426](decisions.md#decision-426)). In those events,
`location` is a git URL or a directory on the session's server, `ref` the
branch, tag or commit a scan read, and `paths` the directories it read.
`credentials` is the *name* of an environment variable that held a token, never
the token. `pinned` says what the revision is: `commit`, a git commit, or
`files`, a hash of the files.

Facts, decisions and questions are named by the sequence number of the event
that created them. So `rests_on: [40, 51]` points at whatever events 40 and 51
created, a fact and a decision say, without saying which is which. An event
about an existing fact, decision or question carries that record's subject.

Every event other than `session.opened` must come while a session is open, and
only one session is open at a time.

An inquiry is named by its `inquiry.asked` event, and ends once. The facts an
`inquiry.ended` event lists must come after the inquiry, and only an answered
inquiry has facts. A session can't close while an inquiry is still running,
so whatever ends a session first ends its inquiries as `interrupted`.

A `survey` inquiry is one table's turn in a refine session's
[judge pass](using/refine.md#judge-pass). Only the session asks one, as
`session/survey`, and it takes no parameters. Its answer is the facts its
`inquiry.ended` lists, and it has no answer of its own. A `connections`
inquiry is the same for a table's [references](using/refine.md#finding-references).

Budgets are settings rather than findings, but the log is the survey's only
durable store, so a `budget.set` event keeps each one. Work claims, by
contrast, are never events: they say who is working on what right now, and
a session keeps them in memory only.

A `preview.viewed` event records that real values left the session, for a
person who agreed to see them. It names the table, the rule mode and how
many rows were shown, and never a value. Only a person writes one, and only
about a table. It doesn't change the table's version, so a preview never
makes anyone's write about the table stale. A `rows.read` event does the same
for rows sent to an agent. Only an agent writes one.

A survey started from hand-written specs begins with a `spec.adopted` event
for each spec file, written by the session's owner. The owner's
`decision.accepted` events for what the files say cite them as evidence, so
the log shows which files, at which hash, each adopted decision came from.

`undoes` names the change an undo takes back, by the sequence number of the
change's first event, which comes before the undo in the log. Undo never
removes an event; it writes these, so the log keeps both the change and its
undo, and the [refine session API](using/refine-api.md#post-undo) says which
events each kind of change is undone with.

## Facts {#facts}

A **fact** is something found out about a subject. Its `fact` field says
which kind it is:

| Kind | Subject | Holds |
| --- | --- | --- |
| `count` | table | Rows, perhaps matching a `condition`, and whether the number is an estimate. |
| `volume` | table | Rows and bytes on the source, and the last write time. |
| `structure` | column | The column's kind, its type as the catalog spells it, and whether it takes null. |
| `shape` | column, JSON path | Values read, nulls, how many of the rest were `blank`, how many non-empty values a second sample found (`topped_up`), counts per value class and per PII detector, shortest and longest length, and how many read as prose. |
| `distinct` | column, JSON path | Distinct values, and how often the most common occur, never which they are. |
| `verdict` | column, JSON path | A judge model's kind, confidence, how many calls agreed, and its `reason`, a sentence or two on why, when it gave one. `usage` says it also weighed an asker's note on how the application uses the column. |
| `label` | column, JSON path | What a span model found: kind, values checked, hits and scores. |
| `example` | column, JSON path | A synthetic example a judge model wrote to explain a verdict, how many sampled values it was `checked` against, and how many examples were `rejected` first as too close to one. |
| `reference` | column | Another column, and how many sampled values matched it. A `declared` reference is a foreign key the catalog holds; when nothing was `checked`, the catalog is the only evidence. A `composite` one is a key of several columns, recorded on its first column. |
| `tie` | column | What a row is to the row of `parent` it refers to: `part`, `record`, `mention` or `none` ([what each means](using/refine.md#finding-references)), with the judge's `model` and `reason`. Without a `model`, names alone settled it. |
| `time` | table | The table's time column: whether it is `indexed`, whether it is `named` like a time, and its `newest` value. |
| `core` | table | The table's `role` in the core-table ranking (`root`, `candidate`, `lookup` or `none`), its `rank`, the `tables` and `rows` that descend from it and their `share` of all rows, how many tables refer to a lookup (`referenced_by`), the child edges it follows `down`, its `busiest` child with a time column, the tables `attached` to its tree through references a copy doesn't follow down, and the references that are `mentions` of its rows, which a size clears. |
| `seed` | table | An estimate of a size seeded from the subject, a core table: how it is seeded (`own` or `child`), the seeded `table`, its time `column`, the window in `days` and its `condition`, the core-table rows it `selected`, the `rows` and `bytes` of the whole copy, and whether the numbers are `estimated`. |
| `log` | table | Why the table looks like a log that long text fills: its `rows` and `bytes`, how many rows were `sampled`, the long columns' `share` of the bytes, and for each of the `columns` its average `characters`, rounded to two digits, the bytes a copy saves (`saving`) if it keeps the first `kept` characters, and whether it holds JSON `documents`. The signs are whether its name says so (`named`), its `time` column when that leads an index, the tables it is `referenced_by`, and what the judge said (`judged`). |
| `code_use` | table, column, JSON path | Earlier versions only: a place in a code base that reads, writes, filters on or joins on the subject. |
| `rule_trial` | column, JSON path | A rule tried on sampled values without a build, and the problems it would hit, as counts: errors by kind, PII scan findings left, outputs too long, of the wrong type or with characters the column's character set can't store. |

The value classes, detectors and verdict kinds are the ones
[`datadouble survey`](using/survey.md) and
[AI-assisted surveys](using/ai-assisted-survey.md) record.
[Inquiries](inquiries.md) are how drivers ask for most of these facts, and
that page describes what each `rule_trial` field counts.
[Sizes](using/survey.md#sizes) describes the core-table ranking that `core`
and `seed` facts record.

A fact is never changed or removed. When a newer one says otherwise,
`fact.contradicted` marks the old one, which stays in the history.

## Decisions {#decisions}

A **decision** is a choice about one subject, on one **channel**. A subject
has at most one accepted decision per channel, which is that channel's
current decision.

| Channel | Subject | Choice |
| --- | --- | --- |
| `sizes` | size | The size's `seeds`, the size it `extends`, if it only narrows another, the edges it `follow`s down, if any, and its fallbacks (`on_missing`): `null`, `stub` or `drop` for each reference whose parent rows it doesn't bring in. An empty `follow` or `on_missing` says there are none. Without the field, the spec file decides. |
| `disposition` | table, table pattern | `keep`, `structure_only` or `exclude`. A pattern's `keep` means no spec lists it. |
| `handling` | column, JSON path | A `method`, its `rule`, and an optional `where` condition. |
| `relations` | column | The column it references as `parent`, and an optional `when` condition; or `parents`, two or more of them for a polymorphic column, each with its `when`; or none. |
| `time` | table | The table's time `column`, which seeded sizes select rows by; or none. |
| `policy` | policy | A `statement` in plain words, a `selector`, and the handling or disposition it `decides`. |

A handling decision's `method` is one of `fake`, `hash`, `scrub`, `null`,
`format_preserving`, `fixed` and `expression`, each with the spec's
anonymization rule for it, or `keep_real`, `public_data` or `false_alarm`,
which take no rule. `keep_real` keeps real values on purpose. `public_data`
keeps real values too, because they are public, such as the names of the
businesses or professionals a product lists, or their office phone numbers.
`false_alarm` says a finding was wrong. An `expression` rewrites a whole
column, so a JSON path can't take one, and `unique` fakes apply to columns
only. A `fixed` rule with the value `null` is the `null` rule, so the survey
refuses it under `fixed` and holds it as `null`. An expression's condition
goes in the decision's `where`, not inside its rule. Only an `expression`
takes a `where`: a spec can limit no other rule to some rows, and the methods
that keep real values render no rule at all, so the survey refuses a `where`
on any other method.

`shorten` is a method with a rule, the spec's
[`shorten` rule](anonymization.md#shorten), but it keeps the start of the real
text. So it counts as keeping real values, beside `keep_real`, `public_data` and
`false_alarm`, wherever the survey asks whether personal data is handled. It
applies to whole columns only. Text that needs both takes the method `scrub`,
whose rule can hold a `shorten` too.

A `public_data` decision's reasoning says why the values are public, in
the actor's own words. Rendering writes it into the spec on one line, with
runs of spaces and line breaks as single spaces, so it should make sense to
a reader of the spec who never sees the survey. The survey refuses a
`public_data` proposal, change or amendment whose reasoning is missing or
only whitespace, whoever writes it, and a log holding one doesn't replay.
Two `public_data` decisions with different reasoning are different
decisions: a person can change only the reason, and drift proposes again
when a spec's comment gives another one.

### A decision's life {#decision-status}

A decision has one of four statuses:

- `proposed` when it is written. Until someone accepts or rejects it, it can
  be amended: the amendment replaces its choice, `rests_on` and reasoning.
- `accepted` when a person or a session accepts it. It is then its channel's
  current decision. Accepting a decision while another is current on the same
  subject and channel is refused: supersede the current one first.
- `rejected` when a person or a session turns it down.
- `superseded` when an accepted decision stops being current, often for a
  newer decision on the same subject and channel.

A session can accept decisions as its own actor, such as `session/survey`,
and an agent can accept the kinds an owner's grant names. A decision a
session or an agent accepted is **unreviewed** until a person accepts it
again, which makes it theirs, or confirms it with `decision.confirmed`,
which keeps its decider. Either marks it reviewed, and a confirmed decision
counts as a person's, so no policy replaces it; `decision.unconfirmed`
makes it unreviewed again. A decision a policy accepted counts as reviewed,
since a person accepted the policy.

A person can accept what waits inside a table, schema or database at once
(a [batch](using/refine.md#batch)). Each subject still gets its own event,
and each names the batch in an optional `batch` field: `first`, the
sequence number of the batch's first event, which names it, `scope`, the
key or glob the person gave, and `filter`, the name filter that narrowed
it, if any. A proposal and acceptance that keep an undecided table or
column both name it. A log without the field reads as it always did.

A decision its owner accepted from the spec a survey started from cites a
`spec.adopted` event as evidence, and reads as **adopted**: a person accepted
it, but nobody looked at it in a session. A `decision.confirmed` event from a
person marks it reviewed, and `decision.unconfirmed` makes it adopted again.
Accepting an adopted decision again is refused unless it is stale, since a
person confirms it instead. Accepting a stale one again clears the flag as
usual, and it reads as reviewed, since a person looked at it.

Two transitions exist only to undo a person's change, and carry `undoes`:

- `decision.reopened` returns a rejected or accepted decision to
  `proposed`, with no decider. An accepted one stops being current, and
  loses its confirmation and stale flags, so it waits as it did before
  anyone accepted it. Surveys written before this read the same, since
  their `decision.reopened` events all follow a rejection.
- `decision.accepted` makes a superseded decision current again, when no
  other decision is current on its subject and channel. It comes back as it
  was, with the same decider and the same adopted, confirmed or reviewed
  standing. Nothing else accepts a superseded decision, and an undo accepts
  nothing else.

### Stale flags {#stale}

A decision's `rests_on` lists the facts and decisions it depends on. When one
of them changes, a `decision.flagged_stale` event marks the decision stale,
naming the one that changed. The flag is state built from events; the
decision's choice and status don't change. A stale accepted decision stays
current until its decider looks again. Accepting it again clears the flag,
and so does amending, rejecting or superseding it.

### Policies {#policies}

Many decisions follow one rule. "Staff names stay real, because the company
publishes them" settles a `full_name` column in a dozen tables, and the
next table that appears with one. A **policy** states such a rule once, and
the session makes the decisions it implies.

A policy is a subject, `policy/<name>`, and its decision is on the `policy`
channel:

```json
{"channel": "policy", "statement": "Staff names stay real: the company publishes them.", "selector": {"subjects": ["crm.staff*.*"], "columns": ["*_name"], "verdicts": ["person"]}, "decides": {"channel": "handling", "method": "keep_real"}}
```

The `selector` says which subjects the policy decides, and every condition
it gives must hold:

- `subjects`, globs over subject keys, such as `crm.*.email`;
- `columns`, globs over column names, which for a JSON path is the name of
  the column that holds it;
- `verdicts`, kinds a judge model gives, which a subject's latest verdict
  that still holds must be one of.

Within a list, any one glob or kind is enough. Globs are the shell's, `*`,
`?` and `[...]`, matched with the spec's `case_sensitive` setting. To match
a literal `[`, as in a JSON path's `[*]`, write `[[]`. A selector names at
least one condition.

`decides` is a `handling` or a `disposition` choice. A handling policy
selects columns and JSON paths, but never a JSON path its rule can't
decide, such as an `expression` or a `unique` fake. A disposition policy
selects tables, by key only. A policy's handling takes no `where`.

Anyone may propose a policy, but only a person accepts one; a session or
an agent can't, whatever its grant. When a person accepts it, the session decides every subject the
policy selects that no person decided. For each, the policy's own actor,
`policy/<name>`, proposes the policy's choice and accepts it, with the
policy's statement as its reasoning. The decision rests on the policy's
decision, and on the verdict a `verdicts` condition matched. If the subject
has a current decision that a session made, or that a policy made which is
no longer current, the policy supersedes it first.

A policy leaves some subjects alone:

- one with a live decision on the channel that a person proposed or
  accepted, so a person's word always wins over a rule. The exception is a
  `keep_real` handling or a `keep` disposition that the `unknown` actor
  proposed: drift and adoption write those for what a spec's silence says,
  and a policy may decide what nobody wrote a rule for. A `shorten` handling
  that the `unknown` actor proposed, or a batch accepted, is a second
  exception, for a policy whose rule anonymizes. If that rule is a `scrub`, the
  policy's decision holds the `scrub` with the column's `shorten` in it;
- one another policy decided while that policy is still current, so two
  policies that overlap don't take a subject from each other. The first to
  decide keeps it, unless it only shortens and the other anonymizes.

A policy keeps working after it is accepted. When a new fact arrives about
a subject, such as the catalog's structure of a new column or a verdict from
the judge, every current policy that now selects the subject decides it. A
decision a policy made stands until something it rests on changes. When
its verdict is contradicted, the policy decides again if the subject still
fits; if it doesn't, the decision is flagged stale and the owner is asked.

A policy that is accepted can't be amended. To change one, propose its
replacement on the same subject and supersede the old one. Superseding a
policy flags every decision resting on it stale, and the session asks one
question about them, on the policy, rather than one for each. Accepting the
replacement decides again what it selects; anything the old one decided
that the new one doesn't select stays stale until a person accepts or
supersedes it. A person who accepts a decision a policy made makes it their
own, and the policy never touches it again.

## Questions {#questions}

A **question** is something only a person, or a look at the code, can settle.
It may be about a subject or the survey as a whole, may be addressed `to` one
actor, and may point `about` facts, decisions and other questions. It stays
open until it is answered or withdrawn.

## Access {#access}

Who may decide what is part of the survey too, so it travels with the survey
into every later session. Three kinds of event record it. Each is about the
survey as a whole, has no subject except a lock's, and only a person writes
a grant.

A `role.granted` event gives a person a **role**: `contributor`, `decider`
or `owner`. The role adds to the one the person's token or sign-in carries,
and never takes it away. Its `within` lists the subjects it holds in, each a
subject key or a glob of keys, and an empty list means the whole survey. A
scope holds for each subject it matches and for everything inside one, so
`crm.leads` holds for the table and its columns, while `crm.leads.*` holds for
the columns only. Scopes match a subject's current key.

An `agent.granted` event names an agent and what it may do there: `accept`
lists **decision kinds**, each a channel such as `relations`, or a channel
and a method or disposition, such as `handling/false_alarm` or
`disposition/exclude`; `lock` lets it place locks; `rows_until` lets it read
real rows until that time, or until 7 days after the grant if that is sooner.
A `session.closed` event ends the reading of real rows for every grant before
it, and leaves the rest of the grant. An agent's acceptance
names the agent as `decided_by`, so it stays unreviewed until a person
accepts the decision again. `grant.revoked` ends either kind of grant.

A `lock.placed` event says a decision is settled. Its id is its sequence
number, and it takes one of three forms:

- With a `decision` and that decision's subject, it holds the decision's
  channel while the decision is accepted there. Only an accepted decision
  can be locked, and only once.
- With a subject alone, it holds every channel of that subject and of every
  subject inside it.
- With a `policy` alone, it names a policy by its id and has no subject. It
  holds no subject's channel.

A lock always gives its reasoning. Only its locker and owners may change
what it holds. Anyone else's proposal there is kept as a question to the
locker instead of a decision. The log checks what it can tell alone: an
agent locks only where its grant lets it, and lifts only its own locks. A
lock an agent placed is marked as an agent's, and any person who decides
where it holds may lift it with `lock.lifted`. The session checks the rest,
which depends on each caller's token or sign-in
([Running a refine session](using/refine.md#roles)).

## The current state {#state}

The state is never stored. Opening a survey reads the log from the top and
applies each event in turn, and each new event is applied right after it is
written. The state holds:

- every subject with its facts, decisions, questions and aliases, and its
  version: the sequence number of its last event;
- the current decision on each subject's channel;
- the open questions, the stale decisions, and counts of what is unresolved:
  proposed decisions, stale decisions, open questions, unreviewed decisions
  and adopted decisions nobody has confirmed;
- each code base's last revision, in an older survey, the open session, and the last
  rendering of each spec;
- the role grants, agents' grants and locks, with those revoked or lifted.

The same checks run when an event is written and when it is replayed. An
event the rules don't allow, such as accepting a rejected decision, is
refused before it is written. If one turns up in the log anyway, the survey
refuses to load.

Replaying a survey of 3,000 columns and 30,000 events takes about a second.

## Integrity {#integrity}

Each event's `prev` is `sha256:` and the SHA-256 of the line before it, as
written, without its newline. The first event's `prev` is the header's hash.
So every line is chained to the one before, and changing, dropping or
reordering a line breaks the chain at the next line.

Writing an event appends its line and a newline straight to the file, with
no buffer in between, and syncs it to disk before the write returns. A line
without its newline was never acknowledged, so nobody saw it. When the log's
last line has no newline, replay drops it and writes a message saying how
many bytes it dropped and after which event, and opening the survey to write
cuts it from the file.

A write that fails is cut from the file at once, so the next event follows
the last one acknowledged. If the file can't be cut either, the open survey
refuses every later event, and opening it again drops what the failed write
left.

One process at a time has a survey open. Opening or creating one takes an
exclusive lock on `events.jsonl`, and a second process that tries gets an
error saying another process has the log open. The lock goes when the
survey is closed or the process ends.

Any other break refuses to load the survey, with a message that names the
event where it broke:

- a line that isn't a valid event;
- a sequence number out of order;
- a `prev` that doesn't match the line before;
- an event the rules don't allow.

A survey is never repaired automatically. Edit `events.jsonl` only through
Datadouble, since any change by hand breaks the chain.

### What the chain proves {#what-the-chain-proves}

The chain catches accidents: a bad merge, an editor that changed a line, a
copy cut short in the middle. It doesn't catch forgery. The hashes need no
key, so anyone who can write the file can write a whole new chain, with
events attributed to anyone, and it replays as well as a real one. Dropping
whole lines from the end also leaves a shorter log that is still a whole
chain; a committed survey's `state.json` names the last event and its hash,
so a review can see when the log and it disagree.

So an actor's name on an event says who the session that wrote it
believed it was, and a committed survey's history is only as trustworthy as
the repository it is committed to: who may push to it, and who reviews what
they push.

## No real values {#no-real-values}

The survey leaves the privacy boundary, so it must never hold a value read
from the source. The format guarantees this by its types. Every fact is
counts, classes from fixed lists, scores, keys, names and code locations. No
field holds a sampled value, and no field is named for one.

The format has a few fields of free text, and each has a known author:

- reasoning, questions and answers, which actors write in their own words;
- conditions and expressions in decisions, count facts and rule trials,
  and policies' statements and selectors' globs, which drivers write,
  without seeing values;
- examples in `example` facts, which a judge model writes to be synthetic,
  and reasons in `verdict` facts, which it writes in its own words. The
  session drops a reason that contains any value the judge read;
- type and character set names, file paths in code bases, and model,
  actor, size and spec names;
- a code base's location, ref, paths and the name of its credentials
  variable, which a person gives when adding it;
- hook statements in evidence, which a person wrote in a spec file.

A test lists every text field in the format and fails when one is added, so
each new one gets a reviewer's check that no value can reach it.
