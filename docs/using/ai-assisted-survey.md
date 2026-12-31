<!-- Copyright (c) 2026- Tight Line LLC -->
<!-- SPDX-License-Identifier: MIT -->

# AI-assisted surveys {#ai-assisted-survey}

Datadouble builds a [golden image](../index.md#what-datadouble-does): a
small, anonymized copy of a production system, built inside the privacy
boundary and copied out for developers and tests. Before the image can
leave, every column that holds personal data needs an anonymization rule.
Finding those columns is the slowest part of writing a first spec. It is
also where a mistake costs the most: one column nobody noticed puts real
people's details into every copy made from the image.

An AI-assisted survey hands that search to a generative model, a large
language model such as Llama or Qwen, inside your
[privacy boundary](../ci-cd.md#drawing-the-boundary): the machines and
services your organization lets real personal data reach. The model can be
one your organization runs, or one on a hosted model platform that your
data agreements cover. `datadouble survey` shows the model each table, and
the model says which columns hold personal data and what kind. A person
still reviews every rule, but they start from the model's verdicts instead
of a blank schema.

This page covers, in order:

1. why finding personal data by hand is slow and easy to get wrong;
2. what the model does, with an example;
3. how that saves time, and how it keeps copies safer;
4. what reaches the model, and what comes back;
5. how the survey chooses the rows the model sees;
6. what the survey does when no generative model is listed;
7. turning it on;
8. the whole process, from an empty spec to a reviewed one, and who does what;
9. what it can't do.

[Surveying a pipeline's source](survey.md) explains the survey as a whole.
This page is about the model's part in it.

## Why finding personal data is hard {#problem}

A production database with 400 tables can easily have 6,000 columns.
Someone has to decide, for each one, whether it holds anything about a
person. Without a generative model, a survey gives them two kinds of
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

For each copied table, the survey sends the model the table's schema and its
sampled rows. The model answers for each column, and for each path inside a
JSON column, with a kind of personal data and a confidence from 0 to 1.
A wide table, with more than 40 columns and JSON paths between them, is
judged in several calls, so each answer stays short.
Here is a made-up `suppliers` table, with what each method finds:

| Column | Typical values | Detectors and name hints | The model |
|---|---|---|---|
| `name` | Brightwater Supply Co. | `review`: the name suggests a person | `none`, 0.93 |
| `contact` | Dana Whitfield | nothing | `person`, 0.95 |
| `county` | Franklin | nothing | `location`, 0.88 |
| `memo` | "invoices to d.whitfield@example.com" | emails in 3 of 1,000 values | `free_text`, 0.86 |
| `api_token` | 64 hexadecimal characters | `review`: the name suggests a secret | `credential`, 0.97 |

Without the model, the reviewer gets a false lead on `name` and nothing at
all on `contact`. With it, `name` is cleared and `contact` is a `high`
finding.

The survey turns each personal kind into a handling decision, as it does for
a name hint. `person` suggests `faker: name`, so the same person gets the same
fake name in every table, unless the column's name or a JSON path's last key
says more: `last_name` judged `person` gets `faker: last_name`, `zip` judged
`address` gets `faker: postcode`, and `client_ip` judged `ip_address` gets
`faker: ipv4`. When the survey gives a column's JSON paths a rule each, each
path's decision gives only what was found at that path as its reason. A
column that holds JSON documents, because its type is JSON or because more
than half of its sampled values are documents, only ever gets rules for its
paths: a
verdict on the whole document would replace every document with one fake,
so the survey leaves it out, and asks a person to name the paths when the
model judged no path. A rule that rests on a verdict for a whole column
gives that verdict as its reason, such as `the judge model called the whole
column person (confidence 0.90, 2 of 3 calls)`. `credential` suggests a `hash` rule, and
`free_text` suggests `scrub` for the patterns found in it, adding `person`
and `address` when the span model also labelled names or addresses there.
When nothing in it has a pattern or a label, the survey asks whether to
scrub names and addresses, if that is what the text holds, or to null it.
Scrubbing names and addresses runs the span model during every build
([scrubbing names and addresses](choosing-models.md#scrub)), since a
generative model judges tables and can't mark where in a value a name sits. `location` and `none` suggest no
rule: a county or a city on its own rarely identifies anyone, so
`location` is recorded but never makes a finding on its own.

In the same answer, the judge says whether the table is a log: rows the
software adds to record what happened. That is about size, not privacy, and the
survey uses it when it [suggests shortening long text](survey.md#logs). A judge
that reads the table as something else stops the suggestion. Calls that disagree
count as no answer.

A wide or long table is judged in several calls, each with different rows,
and the survey proposes a rule only from a verdict most of those calls
gave: 2 of 3, or the only call when there is one. A kind fewer calls gave
still makes the column a finding, so a person looks at it, but the survey
suggests no rule from it.

### The kinds a judge can give {#kinds}

The judge says what each column holds, who writes it and who can read it, and
only then names its kind. That order matters: a disclaimer and a support note
are both prose, and only the second is private.

| Kind | Holds | What the survey does |
|---|---|---|
| `person`, `email`, `phone_number`, `address`, `national_id`, `payment_card`, `date_of_birth`, `ip_address`, `credential` | That kind of personal data or secret | Suggests a rule for it |
| `free_text` | Private prose with personal data in it | Suggests `scrub` where something was found, or asks |
| `user_text` | Prose users write for anyone to read, such as reviews | Asks a person |
| `unclear` | The judge can't tell | Asks a person |
| `public_text` | Prose the organization writes for anyone to read, such as disclaimers and help text | Nothing: real values can stay |
| `generated` | Values the software makes, such as slugs and checksums | Nothing |
| `location`, `none` | A place on its own, or nothing personal | Nothing |

`public_text` counts only when the judge also said that the organization
writes the text and everyone can read it. Otherwise the survey records
`unclear`. When calls with different rows disagree, a personal kind wins, then
`unclear`, then `user_text`.

A column with no values in it gets no verdict, since there is nothing to
judge. The judge never sees it.

An agent that has read the application's code can ask for a new verdict and say
how the application uses the column
([`usage`](../inquiries.md#verdict)). The judge weighs that with the rows.

The model never decides. The survey's decisions stay unreviewed until a
person accepts each one in a [refine session](refine.md).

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
call a table, or up to three for a table with long rows. The survey judges as
many tables at once as the model's entry allows with `concurrency`
([Choosing models](choosing-models.md#openai)), so the time is roughly the
number of tables divided by that. A source with a few hundred tables takes
from tens of minutes to a few hours, with nobody watching. After a schema
change, a refine session's [`verdict` inquiry](../inquiries.md#verdict)
judges the new columns the same way.

## How it keeps copies safer {#safety}

Three points in the pipeline guard against personal data reaching a copy:

1. **The survey**, before the spec is written, finds the columns that need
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
who understands the data finds that, and an AI-assisted survey adds a
second reader for every copied table.

Think of it as a seatbelt. The reviewer still drives, and on most days
nothing goes wrong. The model is there for the column a tired reviewer
skims past.

## What reaches the model, and what comes back {#boundary}

The model reads real values, so where it runs matters as much as where the
survey runs.

- **The model runs inside the privacy boundary.** Each machine that runs a
  survey has a model list: a YAML file that the `DATADOUBLE_MODELS`
  environment variable points to. The survey sends values only to a model on
  that list, and checks that the server serves that model before it sends
  anything. Datadouble can't check where the server is. Whoever lists it
  vouches that it runs inside the boundary: on servers your organization
  controls, or on a hosted model platform your data agreements put inside
  it ([drawing the boundary](../ci-cd.md#drawing-the-boundary)).
- **Each call carries one table.** The survey sends the table's name, its
  columns with their types, its primary key and foreign keys, the JSON
  paths found in its JSON columns, its sampled rows with each value cut to
  500 characters, and more values of any column that was mostly empty in
  the sample.
- **The answer can't carry a value out.** The model must answer in a JSON
  schema where the column names and kinds are fixed lists and the
  confidence is a number. The only free field is a JSON path, and the survey
  drops any verdict whose path it didn't find in that column, as well as
  any column or kind outside the lists. It counts what it drops.
- **The survey holds no values.** Its `verdict` facts record kinds and
  confidences, never the values the model read, so the survey can be shared
  like any other.

This model is not the AI agent you may be working with. An agent, such as
Claude Code with [Datadouble's skills](agent-skills.md), reads the survey,
which holds no values. The model a survey uses reads real values,
so it has to run where the data is allowed to go. Before you list a hosted
model, also ask whoever runs it what it logs:
[a general-purpose model your organization hosts](choosing-models.md#openai)
has the questions to ask.

## How the survey chooses the rows the model sees {#sampling}

The model can judge only what it is shown. A sample of the newest 1,000 rows
misses a column that held email addresses until last year. A column that is
empty in 99 rows out of 100 shows almost nothing in any sample. So the
survey spreads its sample across each table and tops up sparse columns:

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
- **A table read from one end can miss old rows.** Without a single-column
  integer primary key, MySQL reads a table's newest rows by its key, or,
  without a single-column key at all, the first rows the server returns.
  Those tables' older rows may hold something the sample missed.

[Load on the source](survey.md#load) gives the exact queries and limits.
Each query is small, read-only and limited in time.

## Without a generative model {#without-a-model}

A survey still runs without a generative model. It uses the detectors, the
name hints and the span model, a small model that runs on the machine by
default when its model list doesn't say otherwise
([choosing models](choosing-models.md)). The span model marks names and
addresses inside free text, but it reads one value at a time and can't tell
what a column is for.

So its findings are best effort, and a survey without `verdict` facts is
one no generative model judged. Expect findings that are false alarms, and expect to read the columns with
neutral names yourself. Strict mode and the PII scan still protect the
builds that follow.

## Turning it on {#turning-it-on}

You need a generative model inside your privacy boundary. It can be one you
host behind an OpenAI-compatible API, such as a Llama or Qwen instruct model
served by vLLM or behind LiteLLM. A hosted model platform your data agreements
cover counts too: [the Claude API](choosing-models.md#anthropic) directly, or
another through a proxy such as LiteLLM when its own API is different. The
machine that runs the survey lists it in its model list:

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
list, or have the spec choose it with `survey.model: corp-llm`. Then run
the survey as usual. As the model judges each table, the survey's progress
says what it found, with names and kinds but never values:

```text
[datadouble 00:18:40] survey: judged crm.contacts in 12s: email_address looks like email (0.95); address1 looks like address (0.90); 14 columns nothing personal
```

The survey records each verdict as a `verdict` fact.

[Choosing the models survey and verify use](choosing-models.md) explains
the list, every field of an entry, and the errors you can meet.

## From an empty spec to a reviewed one {#loop}

The survey is one step in a longer process. It helps to know where it fits
before you start a pipeline.

### What you're trying to end up with

A spec answers two questions about the source. Which tables should a copy
hold? And for each column that holds personal data, what should replace
it? Datadouble can gather evidence for both answers and make a first pass
at them, but it can't settle them. Only someone who knows the application
and the organization's rules can say that a table is dead, or that an
attorney's name is a public fact and can stay real. So the process
alternates: Datadouble looks and proposes, you decide, Datadouble checks.

### What the survey gives you

The survey reads a sample of every table the spec copies and writes the
pipeline's survey and its first specs. Neither holds a value from your
database.

- **Facts**, such as each table's size, and what each column seems to hold
  (an email address, a person's name, free text that mentions people, and
  so on), with how sure the survey is and how many sampled rows showed it.
- **Decisions**, for each column that looks personal and has a rule that
  fits, such as a fake email address for an email column, and for clutter,
  references and sizes. The survey accepts them so the specs render, but
  each stays unreviewed. Treat them like a colleague's first pass: some are
  right, some columns turn out to hold nothing personal, and some you'll
  want to keep real on purpose.
- **Questions**, for what the survey can't decide: a column that looks
  personal with no rule that fits, an old table, and which sizes the
  pipeline needs.
- **Specs**, rendered from the decisions, with each setting's reasoning in a
  comment beside it.

### The steps

```mermaid
%%{init: {"flowchart": {"wrappingWidth": 300}}}%%
flowchart TD
    lock["<b>Datadouble</b> lists every table and column in the database"]:::dd
    code["<b>You, or a coding agent,</b> read the application's code and mark the tables it uses"]:::you
    confirm["<b>You</b> decide which unused tables to leave out of the copy"]:::you
    survey["<b>Datadouble</b> surveys each remaining table, and a model says which columns seem to hold personal data"]:::dd
    log("<b>The survey:</b> what each column seems to hold, a first decision for each, and questions about the rest"):::file
    review["<b>You</b>, in a refine session, review each decision and answer each question: replace the value with a realistic fake, keep the real value on purpose (a public fact, for example), or decide the column isn't personal after all"]:::you
    spec("<b>The specs,</b> rendered from the decisions you reviewed"):::file
    check["<b>Datadouble</b> checks that the spec decides every column, then makes a test copy for you to look at"]:::dd
    merge["<b>You</b> merge the specs"]:::you

    lock --> code --> confirm --> survey --> log
    log -- "one decision or question at a time" --> review
    review --> spec --> check
    check -- "the copy looks right" --> merge
    check -- "a column is undecided, or still looks personal" --> review
    merge -. "later, the schema changes" .-> review

    classDef dd stroke:#5b6b7f,stroke-width:2px
    classDef you stroke:#c2410c,stroke-width:3px
    classDef file stroke:#9aa3ad,stroke-width:1px,stroke-dasharray:4 3
```

Boxes with an orange border are your steps, boxes with a grey border are
Datadouble's, and the rounded, dashed boxes are files.

1. **List every table.** Write a spec that names only the source, and run
   `datadouble lock`. The lock file it writes lists every table and column
   the source has. If the lock succeeds, you also know this machine can
   reach the source.
2. **Find the tables the application uses.** Read the application's code,
   or have a coding agent read it, and mark every table it queries,
   whether in SQL or through an ORM. Watch for table names the code builds
   while it runs, for other programs that read the same database, and for
   tables that copied rows point at through foreign keys. Code can prove a
   table is used. It can't prove a table is unused, so the tables nobody
   marked are only candidates for leaving out.
3. **Decide what to leave out.** Go through the candidates. When the code
   can't settle it, a table's last write time and its row count help, and
   so does asking the people who own it. Exclude the ones you're sure
   about in the pipeline's first spec file, such as `crm-all.yml`, with a
   comment saying why
   ([a pipeline that already has specs](survey.md#existing-specs)). Every
   table you leave out is one the survey doesn't have to read and you
   don't have to review.
4. **Run the survey** on the tables that are left. It reads a sample of
   each, a model judges what each column holds, and it writes the survey
   and the specs described above. Your exclusions become proposals, and
   the survey accepts the ones its evidence agrees with.
5. **Review every decision and answer every question**, in a
   [refine session](refine.md). You can accept a decision as it stands,
   supersede it with a different rule, keep the value real on purpose, mark
   it public data with the reason it is public (the names of the firms a
   product lists, for example), decide it's a false alarm, or ask the
   column's owner. A coding agent can read the survey with you and write up
   the decisions you choose, with the reason for each.
6. **Check and test.** Run `datadouble lock` again and then `datadouble
   plan`, which refuses a spec that leaves a known column undecided. Then
   make a test copy. If plan refuses something, or the copy still holds
   something that looks personal, go back to step 5. When the copy looks
   right, merge the specs.

The process doesn't end with the merge. When the schema changes, run
`lock` again: it names the new tables and columns, and strict mode won't
copy them until someone decides about them
([excludes and strict mode](../excludes-and-strict-mode.md)). In a refine
session, ask the [inquiries](../inquiries.md) that look at the new columns,
such as `shape` and `verdict`, and decide them the same way.

### With only the span model {#loop-span-model}

Some sites have no generative model, or none they're allowed to send rows
to. The process still works with the span model alone, and steps 1 to 3
and step 6 don't change. Step 4 does: the survey still finds names and
addresses inside free text with the span model, and its pattern detectors
still recognize things like email addresses and card numbers, but no model
looks at a table as a whole. Its findings are best effort, as
[without a generative model](#without-a-model) describes.

That puts more of the work in step 5. Without a model to vouch for it, a
column can look personal only because of its name, such as
`products.name`, so expect more false alarms. And a column with a bland
name, such as `contact` or `memo`, shows up only if the span model found
names in its text. Read those columns yourself, and ask their owners when
a column's name doesn't tell you what it holds.

## What it can't do {#limits}

- **It can't see what the sample missed.** One email address among a
  million notes may not be in any sample. The PII scan, which reads every
  row of the image, catches values with a shape. Names in such a column
  rely on the reviewer knowing what the column is for.
- **It can be wrong.** Each verdict has a confidence and says how many of
  the model's calls agreed. On its own, a personal verdict makes a `high`
  finding only at confidence 0.8 or more with every call agreeing, and a
  `review` finding otherwise. A sure `none` never clears a column whose values
  a detector matched.
- **It can stop partway.** If the model fails on a table, the survey stops
  judging, lists it among its skipped queries, and the remaining tables get
  patterns and names only. A table with no `verdict` facts is one the model
  didn't judge.
- **It doesn't decide.** Every rule the survey accepts stays unreviewed
  until a person accepts it.
- **It covers what a survey covers.** Surveys profile MySQL, PostgreSQL and
  Salesforce sources today.
- **It takes time and model capacity.** A survey runs once, when a pipeline
  starts. After that, `verdict` inquiries judge the columns a schema change
  adds.
