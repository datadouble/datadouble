<!-- Copyright (c) 2026- Tight Line LLC -->
<!-- SPDX-License-Identifier: MIT -->

# AI-assisted discovery {#ai-assisted-discovery}

Datadouble builds a [golden image](../index.md#what-datadouble-does): a
small, anonymized copy of a production system, built inside the production
boundary and copied out for developers and tests. Before the image can
leave, every column that holds personal data needs an anonymization rule.
Finding those columns is the slowest part of writing a first spec. It is
also where a mistake costs the most: one column nobody noticed puts real
people's details into every copy made from the image.

AI-assisted discovery hands that search to a generative model, a large
language model such as Llama or Qwen, that your organization runs inside
the production boundary. `datadouble discover` shows the model each table,
and the model says which columns hold personal data and what kind. A person
still decides every rule, but they start from the model's verdicts instead
of a blank schema.

This page covers, in order:

1. why finding personal data by hand is slow and easy to get wrong;
2. what the model does, with an example;
3. how that saves time, and how it keeps copies safer;
4. what reaches the model, and what comes back;
5. how discover chooses the rows the model sees;
6. what discover does when no generative model is listed;
7. turning it on;
8. the whole loop from a schema to a reviewed spec, and who does each step;
9. what it can't do.

[Discovering what to copy](discover.md) explains discover as a whole. This
page is about the model's part in it.

## Why finding personal data is hard {#problem}

A production database with 400 tables can easily have 6,000 columns.
Someone has to decide, for each one, whether it holds anything about a
person. Without a generative model, discover gives them two kinds of
evidence:

- **Detectors** match values with a known shape: email addresses, card
  numbers, US Social Security numbers, phone numbers and IP addresses.
- **Name hints** flag columns called things like `first_name`, `dob` or
  `password`.

Neither one understands what a column holds. A person's name or street
address has no shape for a detector to match. A column called `name` holds
people in `contacts` and products in `catalog`. A column called `memo`,
`data` or `extra` says nothing about what it holds. So name hints raise
false alarms on harmless columns, and both methods stay quiet on the
columns that are hardest to spot.

Everything else falls to a person reading the schema, and that is where
leaks start. Reviewing 6,000 columns takes days. By the third hour the
reviewer is skimming. A `notes` column that sometimes holds a phone number,
or a `contact` column in a table of suppliers, looks harmless at a glance.

The checks later in the pipeline don't catch these. Verification's PII scan
reads every text and JSON column of the finished image, but it finds
personal data by its shape, as the detectors do. A real name in a column
without a rule passes it
([what no pack covers](../anonymization.md#what-no-pack-covers)).

## What the model does {#what-it-does}

A generative model reads a table the way a careful reviewer would. It reads
the column names, their types and the columns next to them, together with
up to 1,000 sampled rows. From those it can tell that `partner` in a
`law_firms` table is a firm's name, and that the same column in
`households` is a person's.

For each copied table, discover sends the model the table's schema and its
sampled rows. The model answers for each column, and for each path inside a
JSON column, with a kind of personal data and a confidence from 0 to 1.
Here is a made-up `suppliers` table, with what each method finds:

| Column | Typical values | Detectors and name hints | The model |
|---|---|---|---|
| `name` | Brightwater Supply Co. | `review`: the name suggests a person | `none`, 0.93 |
| `contact` | Dana Whitfield | nothing | `person`, 0.95 |
| `county` | Franklin | nothing | `location`, 0.88 |
| `memo` | "invoices to d.whitfield@example.com" | emails in 3 of 1,000 values | `free_text`, 0.86 |
| `api_token` | 64 hexadecimal characters | `review`: the name suggests a secret | `credential`, 0.97 |

Without the model, the reviewer gets a false lead on `name` and nothing at
all on `contact`. With it, `name` is cleared and `contact` is a `high` gap.

Discover turns each personal kind into a suggested rule, as it does for a
name hint. `person` suggests `faker: name`, so the same person gets the same
fake name in every table. `credential` suggests a `hash` rule, and
`free_text` suggests `scrub` for the patterns found in it, adding `person`
and `address` when the span model also labelled names or addresses there.
When nothing in it has a pattern or a label, the gap says to scrub names
and addresses if that is what the text holds, and otherwise to null it.
Scrubbing names and addresses runs the span model during every build
([scrubbing names and addresses](choosing-models.md#scrub)), since a
generative model judges tables and can't mark where in a value a name sits. `location` and `none` suggest no
rule: a county or a city on its own rarely identifies anyone, so
`location` is reported but never makes a gap. A personal column the spec
has no rule for becomes a gap in `summary.md`.

The model never writes a rule itself. A person, or an AI agent working with
one, reads the gaps, decides and edits the spec.

## How it saves time {#time}

Without a model, a reviewer starts from the whole schema and has to look at
every column. With one, they start from the model's verdicts: which columns
are personal, of what kind, and how sure the model is. Most of the work is
checking those verdicts.

- Most columns come back `none` with high confidence, and need only a
  glance.
- A sure `none` clears a column that only its name made suspect, such as
  `products.name`, so false alarms don't pile up.
- What is left for a person is short: verdicts below 0.8 confidence,
  columns where the model's calls disagreed, and the choices only a person
  can make, such as whether to fake a value or null it.

The model takes from a few seconds to a minute or two a call, and makes one
call a table, or up to three for a table with long rows. Discover judges as
many tables at once as the model's entry allows with `concurrency`
([Choosing models](choosing-models.md#openai)), so the time is roughly the
number of tables divided by that. A source with a few hundred tables takes
from tens of minutes to a few hours, with nobody watching. After a schema change, run discover again and the new columns are
judged the same way.

## How it keeps copies safer {#safety}

Three points in the pipeline guard against personal data reaching a copy:

1. **Discover**, before the spec is written, finds the columns that need
   rules. A miss is cheapest to fix here, because nothing has been built.
2. **Strict mode**, at every build, refuses to copy a table or column the
   reviewed lock has never listed. A column added after the review can't
   reach a copy without someone deciding about it
   ([excludes and strict mode](../excludes-and-strict-mode.md)).
3. **Verification's PII scan**, before the image leaves production, reads
   every text and JSON column of the image for values with a shape.

Strict mode catches new columns, and the PII scan catches values with a
shape. What neither catches is data with no shape that a reviewer passed
over: a name or an address in a column that seemed harmless. Only a reader
who understands the data finds that, and AI-assisted discovery adds a
second reader for every copied table.

Think of it as a seatbelt. The reviewer still drives, and on most days
nothing goes wrong. The model is there for the column a tired reviewer
skims past.

## What reaches the model, and what comes back {#boundary}

The model reads real values, so where it runs matters as much as where
discover runs.

- **The model runs inside the production boundary.** Each machine that runs
  discover has a model list: a YAML file that the `DATADOUBLE_MODELS`
  environment variable points to. Discover sends values only to a model on
  that list, and checks that the server serves that model before it sends
  anything. Datadouble can't check where the server is. Whoever lists it
  vouches that it runs inside the boundary, on servers your organization
  controls.
- **Each call carries one table.** Discover sends the table's name, its
  columns with their types, its primary key and foreign keys, the JSON
  paths found in its JSON columns, its sampled rows with each value cut to
  500 characters, and more values of any column that was mostly empty in
  the sample.
- **The answer can't carry a value out.** The model must answer in a JSON
  schema where the column names and kinds are fixed lists and the
  confidence is a number. The only free field is a JSON path, and discover
  drops any verdict whose path it didn't find in that column, as well as
  any column or kind outside the lists. It counts what it drops.
- **The output holds no values.** `bundle.json` and `summary.md` record
  kinds and confidences, never the values the model read, so you can share
  them like any other profile-level output.

This model is not the AI agent you may be working with. An agent, such as
Claude Code with [Datadouble's skills](agent-skills.md), reads discover's
bundle, which holds no values. The model discover uses reads real values,
so it has to run where the data is allowed to go. Before you list a hosted
model, also ask whoever runs it what it logs:
[a general-purpose model your organization hosts](choosing-models.md#openai)
has the questions to ask.

## How discover chooses the rows the model sees {#sampling}

The model can judge only what it is shown. A sample of the newest 1,000 rows
misses a column that held email addresses until last year. A column that is
empty in 99 rows out of 100 shows almost nothing in any sample. So discover
spreads its sample across each table and tops up sparse columns:

- **On PostgreSQL**, a table estimated at 100,000 rows or fewer is read
  from every page, and a larger one is sampled by page at random with
  `TABLESAMPLE SYSTEM`. Either way, the rows are picked at random from
  what was read.
- **On MySQL**, a table no bigger than the sample is read whole. A larger
  one with a single-column integer primary key is read as the newest rows
  plus eight runs from random points of the key, each an index seek, so
  old rows count as much as new ones.
- **A mostly-empty column is topped up.** A text or JSON column with fewer
  than 20 non-empty values in the sample gets up to 50 more of its own
  non-empty values, for up to 20 such columns a table, when the sample
  wasn't the whole table.
- **A table read from one end is listed.** Without a single-column integer
  primary key, MySQL reads a table's newest rows by its key, or, without a
  single-column key at all, the first rows the server returns. `summary.md`
  lists those tables under "Sampled from one end", since their older rows
  may hold something the sample missed.

[Load on the source](discover.md#load) gives the exact queries and limits.
Each query is small, read-only and limited in time.

## Without a generative model {#without-a-model}

Discover still runs without a generative model. It uses the detectors, the
name hints and the span model, a small model that runs on the machine by
default when its model list doesn't say otherwise
([choosing models](choosing-models.md)). The span model marks names and
addresses inside free text, but it reads one value at a time and can't tell
what a column is for.

So discover calls its suggestions best effort, and `summary.md` opens by
saying so:

> **Best effort.** No generative model judged these tables, so the
> suggestions come from patterns and column names, which can't tell what a
> column is for. Review every one. With AI-assisted discovery, a generative
> model inside your boundary judges each table whole: see
> `docs/using/ai-assisted-discovery.md`.

When the span model ran, the note names it alongside the patterns and
column names.

Expect gaps that are false alarms, and expect to read the columns with
neutral names yourself. Strict mode and the PII scan still protect the
builds that follow.

## Turning it on {#turning-it-on}

You need a generative model your organization runs inside the production
boundary, behind an OpenAI-compatible API, such as a Llama or Qwen instruct
model served by vLLM or behind LiteLLM. The machine that runs discover
lists it in its model list:

```yaml
- name: corp-llm
  kind: openai
  url: https://llm.internal.example.com/v1
  model: example/Llama-3.3-70B-Instruct
  key:
    env: DATADOUBLE_LLM_KEY
```

The key stays in the machine's secret store. The entry says only where to
read it, from an environment variable or a file. Put the entry first in the
list, or have the spec choose it with `discover.model: corp-llm`. Then run
discover as usual. As the model judges each table, discover's progress
says what it found, with names and kinds but never values:

```text
[datadouble 00:18:40] discover: judged crm.contacts in 12s: email_address looks like email (0.95); address1 looks like address (0.90); 14 columns nothing personal
```

`summary.md` gains a "Judged by the model" section, and `bundle.json`
records each verdict.

[Choosing the models discover and verify use](choosing-models.md) explains
the list, every field of an entry, and the errors you can meet.

## The loop from a schema to a spec {#loop}

Discover is one step in a longer loop. A first spec for a production
database, or a refresh after the schema changes, goes through six steps.
Datadouble runs some of them, a person runs others, and a coding agent can
take one of them on. The person makes every decision about the data:

```mermaid
flowchart TD
    lock["<b>Datadouble</b><br>1. lock: list every table and column"]:::dd
    code["<b>Coding agent or person</b><br>2. read the code: mark the tables it uses"]:::agent
    confirm["<b>Person</b><br>3. confirm the rest, exclude what is unused"]:::person
    discover["<b>Datadouble</b><br>4. discover: profile and judge each table"]:::dd
    evidence[/"bundle.json and summary.md<br>kinds and counts, no values"/]:::file
    suggested[/"suggested.yml<br>a starting point, never a spec"/]:::file
    review["<b>Person</b><br>5. review: decide each gap"]:::person
    spec[("the spec")]:::file
    check["<b>Datadouble</b><br>6. lock, plan, test build"]:::dd
    merge["<b>Person</b><br>merge"]:::person

    lock --> code --> confirm --> discover
    discover --> evidence --> review
    discover --> suggested -. "read, never copied whole" .-> review
    review -- "only what was decided" --> spec --> check --> merge
    check -- "plan refuses, or the PII scan flags a value" --> review
    merge -. "the schema changes: the lock lists what is new" .-> discover

    classDef dd fill:#1b1b1b,stroke:#1b1b1b,color:#ffffff
    classDef person fill:#b3261e,stroke:#b3261e,color:#ffffff
    classDef agent fill:#1f5fa8,stroke:#1f5fa8,color:#ffffff
    classDef file fill:#ffffff,stroke:#6b6b6b,color:#1b1b1b
```

Black steps are Datadouble's, red steps are a person's, and the blue step
is one a coding agent can do for the person. The white shapes are files.

1. **List every table.** Write a spec that names only the source, and run
   `datadouble lock`. The lock lists every table and column in the source.
   A lock that succeeds also proves the machine can reach the source.
2. **Read the code.** A person, or a coding agent working with one, reads
   the application code and marks every table it uses, in SQL or through
   an ORM. Look for table names built at run time, for other programs that
   read the database, and for the parents that copied rows reference. Code
   can prove that a table is used, never that it isn't, so the tables left
   over are only candidates for excluding.
3. **Confirm the candidates.** A person checks each candidate. When the
   code can't settle it, the table's last write time and its row count
   help, and so does asking the table's owners. Exclude what is confirmed
   unused, with a comment in the spec on each exclude saying why.
4. **Run discover** on what is left. It profiles every copied table, the
   model judges each one, and discover writes `bundle.json`, `summary.md`
   and `suggested.yml`. These files hold kinds and counts, never values.
5. **Review the gaps.** A person decides each gap. They can accept the
   suggested rule, keep a value real on purpose (a public fact, for
   example), mark the gap a false alarm, or ask the column's owner. An
   agent can read the bundle and draft rules with them. `suggested.yml` is
   where the review starts: copy into the spec only what you have decided.
6. **Lock, plan and test.** Lock the spec again, check it with
   `datadouble plan`, and run a test build. When plan refuses something or
   the PII scan flags a value, that is a gap to decide, so it goes back to
   the review. When the test build passes, merge the spec.

The loop doesn't end at the merge. When the schema changes, run `lock`
again: its list of changes names the new tables and columns. Strict mode
refuses to copy them until someone decides about them
([excludes and strict mode](../excludes-and-strict-mode.md)). Run discover
again so the model judges the new columns, and review its gaps as before.

### The loop with only the span model {#loop-span-model}

Some sites have no generative model, or none they are allowed to send rows
to. They can still run the loop with the span model alone. Steps 1 to 3 and
step 6 don't change. Step 4 changes: discover labels names and addresses in
free text with the span model and runs its pattern detectors and name
hints, but no model judges whole tables. `summary.md` then opens by saying
its suggestions are best effort, as
[without a generative model](#without-a-model) describes.

So step 5 carries more of the load. Nothing clears a column that only its
name made suspect, such as `products.name`, so expect more false alarms.
Nothing flags a person's name in a column with a neutral name such as
`contact` or `memo` unless the span model found names in its text. Read
those columns yourself, and ask their owners when the column name doesn't
say what they hold.

## What it can't do {#limits}

- **It can't see what the sample missed.** One email address among a
  million notes may not be in any sample. The PII scan, which reads every
  row of the image, catches values with a shape. Names in such a column
  rely on the reviewer knowing what the column is for.
- **It can be wrong.** Each verdict has a confidence and says how many of
  the model's calls agreed. On its own, a personal verdict makes a `high`
  gap only at confidence 0.8 or more with every call agreeing, and a
  `review` gap otherwise. A sure `none` never clears a column whose values
  a detector matched.
- **It can stop partway.** If the model fails on a table, discover stops
  judging, lists it under `skipped`, and the remaining tables get patterns
  and names only. `classifier.judged` in the bundle says how many tables
  the model judged.
- **It doesn't decide.** Every rule is still a person's choice, made in the
  spec and reviewed like any other change.
- **It covers what discover covers.** Discover profiles MySQL and
  PostgreSQL sources today.
- **It takes time and model capacity.** Run it when the schema changes, not
  on every build.
