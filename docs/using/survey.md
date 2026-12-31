<!-- Copyright (c) 2026- Tight Line LLC -->
<!-- SPDX-License-Identifier: MIT -->

# Surveying a pipeline's source {#survey}

The hardest spec to write is the first one for a large production database.
Take a CRM database with 400 tables, one declared foreign key and 500 GB on
disk. Before the spec can say anything useful, someone has to answer
questions the schema alone can't:

- Which tables are clutter, such as backups, copies and test tables, that no
  copy needs?
- How big is each table, and how much of it was written in the last week,
  month or year? So how big would a laptop, QA or staging copy be?
- Which columns hold personal data that the spec has no anonymization rule
  for? That includes values inside JSON columns.
- Which references hold even though the schema declares none, as is common
  when IDs come from another system?

`datadouble survey` gathers the evidence for those decisions and makes a
first pass at them. It profiles the spec's sources with small, read-only
queries, and starts the pipeline's [survey](../survey-format.md): the log of
what is known and decided about the source, with no real values in it. It
records what it found as facts, decides what the evidence supports, asks
about what it can't decide, and renders the pipeline's specs from its
decisions. People and agents then check that first pass in a
[refine session](refine.md), where every decision the survey made is listed
as unreviewed until a person accepts it.

The personal-data question is the one that takes longest by hand. With
[AI-assisted surveys](ai-assisted-survey.md), a generative model inside your
privacy boundary judges every copied table and says which columns hold
personal data. Use it if you have such a model. Without one, the survey's
personal-data findings are best effort.

This page covers, in order:

1. what a survey reads, and what it keeps;
2. running it;
3. what it records in the survey, and the specs it renders;
4. how sure its findings are, and how it finds time columns and references;
5. what to do next;
6. the load it puts on the source.

It assumes you know what a spec, a seed and an anonymization rule are. The
[quickstart](quickstart.md) introduces them.

## What a survey reads, and what it keeps {#values}

Some decisions need only aggregates: a table's size, or how many of a
column's values look like email addresses. Others need a look at real
values, such as whether a free-text column holds personal details. Real
values are personal data, so they must not end up anywhere by accident.

A survey reads catalog statistics, counts, and a bounded sample of each
table's rows into memory, and reduces the sample to counts there: "212 of
1,000 sampled values look like email addresses", "the path
`$.contact.phone` holds phone numbers". No value reaches the survey's log,
the specs it renders, or its output. This follows the PII scan's rule that
reports give counts, never values (decision 55). Two details keep values
out of what it records about shapes too:

- A JSON key shows in a path only when it looks like a field name. A key
  that matches a detector becomes a placeholder: a document that maps email
  addresses to settings shows `$.prefs.<email>`. A numeric, date, UUID or
  long hexadecimal key shows as `*`, and so does a key seen in fewer than 10
  sampled documents, or in fewer than 1% of them: the same rule the PII scan
  uses to name a key. So a document keyed by user names shows its shape, not
  the names.
- A column whose name suggests personal data, such as `dob`, is never a time
  column.

A survey reads the source, so it runs only on a machine marked as inside the
privacy boundary (`DATADOUBLE_BOUNDARY=inside`, decision 98).

## Running a survey {#running}

A survey needs a spec with the pipeline's `name` and `sources`. It starts
the pipeline's specs from that spec's text, so the spec holds its sources
itself rather than extending another:

```yaml
# specs/crm.yml
name: crm
sources:
  app:
    engine: postgres
    connection:
      dsn:
        env: CRM_DSN
```

Run it on a machine inside the boundary, with a new state directory for the
survey, and the pipeline's name:

```console
$ datadouble survey --spec specs/crm.yml --state surveys/crm --pipeline crm
survey of crm in surveys/crm: 6214 facts, 512 decisions accepted (unreviewed), 41 questions open, at event 6812
  wrote specs/crm-all.yml
```

The options are:

| Option | Default | What it does |
|---|---|---|
| `--spec` | required | One of the pipeline's specs. Its sources are profiled, and a new size that extends no other starts from its text |
| `--state` | required | The new survey's state directory, which must hold no survey yet |
| `--pipeline` | required | The pipeline's name. Its specs are named `<pipeline>-<size>.yml` |
| `--specs` | the spec's directory | Where the pipeline's spec files are, and where the rendered specs go |
| `--owner` | the operating-system user | The person running the survey: a login or address in lowercase letters, digits and `. _ @ + -`. The survey checks it before it profiles anything, so a container running as a user with no login name, such as a bare uid, fails at once and needs `--owner` |
| `--sample-rows` | 1000 | Rows sampled per table, and values checked per inferred reference |
| `--timeout` | 30 | Seconds each query may run |
| `--windows` | `7,30,90,365` | Time windows, in days. Profiling counts each time column's rows over each window, and estimates each proposed size at each window |

The same request in JSON is `{"command": "survey", "spec": ..., "state": ...,
"pipeline": ...}`, with the options as `specs`, `owner`, `sample_rows`,
`timeout` and `windows`. The response gives the survey's last event and how
many facts, decisions and questions it recorded, the spec files it wrote,
and the queries it skipped. Its outcome is `warning` when a query was
skipped because it failed or ran past the time limit (see [load](#load)),
and `success` otherwise. The command line prints each skipped query as a
warning.

Surveys support MySQL, PostgreSQL and Salesforce sources. Salesforce
sources don't take a refine session's inquiries yet. Other engines fail with
`survey_failed`, saying the survey is not supported for them yet.

### A pipeline that already has specs {#existing-specs}

A survey runs once for a pipeline, at its start. When the pipeline already
has hand-written specs, the survey reads every `<pipeline>-*.yml`, `.yaml`
and `.json` file in the specs directory first, and
[drift](../survey-rendering.md#drift) proposes what they say as decisions by
the `unknown` actor, as a refine session does. Where a proposal makes the
same choice the survey would, the survey accepts it, unreviewed like its own
decisions. Where they differ, the survey proposes its own choice without
accepting it, and asks you, as the survey's owner, which it should be. The
question names both choices, their reasoning, and the facts each rests on.
Rendering keeps what the files say about each open subject until someone
decides, and renders the survey's accepted decisions around it.

The survey does the same whenever it can't accept what it found: when it
infers two parents for one column, the second is a proposal and a question,
and when a file has a rule for a whole column and the survey finds rules for
JSON paths inside it, or the other way round, the survey proposes its rules
and asks, since a column can't take both.

So a pipeline can start from a short hand-written spec, such as
`crm-all.yml` with the sources, the tables you already know to leave out,
and `'*': 'TRUE'` as its only seed. The survey accepts each exclusion its
evidence agrees with, and proposes smaller sizes seeded from the core table
beside the `all` size.

The survey refuses three kinds of spec file that would lose settings:

- A `--spec` that `extends` another spec. New specs start from its text, so
  it has to hold its sources itself.
- A `--spec` outside the pipeline's spec files that sets `exclude.tables`,
  `structure_only`, `anonymize`, `subset.seeds`, `subset.virtual_fks` or
  `verify.pii_scan.allow`.
  Drift reads only the pipeline's files, so those settings would be lost.
  Rename it to `<pipeline>-<size>.yml` beside the others, or take them out.
- A `--spec`, or the file `<pipeline>-all.yml`, whose `name` isn't the spec
  its file name gives, such as `crm-all.yml` with `name: patest`. Drift
  can't tell which size such a file is, so it reads none of its settings.
  Profiling would still count the `--spec`'s rules as covered and suggest
  none of its own for those columns, and rendering would write
  `crm-all.yml` without them. Rename the file, or set its `name` to the
  size it holds.

It also refuses a state directory that already holds a survey, even when two
surveys start at once. A survey that stopped before it finished, for example
on Ctrl-C, leaves its state directory with an open survey session that a
refine session can't carry on. When a survey fails after it has started, its
error says so: delete that directory and run the survey again. A spec file
is written whole or not at all: every spec renders before any is written,
and each goes to a temporary file that then replaces the old one.

## What it records {#records}

A survey runs the same code as a [refine session](refine.md), opened in
`survey` mode with no drivers attached. The session writes every event as
the actor `session/survey`, accepts its own decisions, renders the specs,
and closes itself. Each finding becomes survey events this way:

| Finding | Survey events |
|---|---|
| A table's size and last write | A `volume` fact on the table |
| A table's time column, and why it was picked | A `time` fact on the table |
| A time window's row count | A `count` fact on the table, whose condition is the window's seed |
| A column's type in the catalog | A `structure` fact on every column of every table |
| A sampled column's value classes, detector matches and prose, and each JSON path's | A `shape` fact on the column, and one on each path |
| A noted column's distinct values | A `distinct` fact |
| What the span model labelled, or the judge model judged | `label` and `verdict` facts on the column or JSON path |
| A declared foreign key | A `reference` fact on the child column, marked `declared`, with nothing checked; a key of several columns on its first column, marked `composite` |
| An inferred reference | A `reference` fact on the child column, and a `relations` decision when at least 95% of sampled values matched, which renders as an entry in `subset.virtual_fks` |
| A clutter table, such as a backup | An `exclude` decision on the table |
| A rule that fits a column that looks personal | A `handling` decision on the column, or on each JSON path of a `paths` rule |
| A column that looks personal with no rule that fits | A question about the column |
| A table nothing is known to have written to for a year | A question about the table |
| A table that [looks like a log](#logs) its long text fills | A `log` fact on the table, and a proposal to shorten each long column, or a question about its rows |
| The core-table ranking | A `core` fact on each ranked table and each lookup |
| A seeded size's estimate at each window | A `seed` fact on the core table |
| The sizes | An accepted `sizes` decision for `all`, a proposed one for each way to seed from each core table, and a question about them |

The [survey format](../survey-format.md#facts) describes each fact, and
[rendering](../survey-rendering.md) how each decision becomes spec settings.
A handling decision rests on the column's `shape`, `label` and `verdict`
facts. A generated column takes no rule, so the survey puts its rule on the
column it is generated from, and that decision rests on the generated
column's facts too. So when an [inquiry](../inquiries.md) later finds something
different, the decision is flagged stale and its decider asked about it.

The session accepts each decision it proposes, so the specs render with
them. Two kinds wait for a person instead: the seeded sizes, and proposals to
shorten text. Every accepted one stays **unreviewed** until a person accepts it again, and a
refine session lists them that way. The survey's own decisions are a first
pass, not a review.

### Sizes {#sizes}

A pipeline needs at least one size that copies everything, and usually a
smaller one that people build every day. The survey writes the first and
proposes the second.

`all` seeds `"*": "TRUE"`, so every table is copied whole. The survey
accepts it and renders it to `<pipeline>-all.yml`. It is the only new spec
file a survey writes.

A smaller size works best when it starts from the table most other tables
hang off, such as `contacts` in a CRM or `customers` in a shop. It takes the
recent rows of that table, and follows its references down to everything
that belongs to those rows (see [subsetting](../subsetting.md)). That table
is the **core table**. The survey ranks the candidates from what it found:

- The references between tables, declared and inferred, and any relations
  decision a person made.
- Each table's size, last write and time column.

Some small tables would rank first, since almost everything descends from
them, but no copy should start there. A **lookup** is one of those, such as
`countries`: two or more tables refer to it, and it is small next to each of
them. Small means at most 1,000 rows and ten times fewer than each table
that refers to it, or, for a table nobody has written to for a year, fewer
rows than each. Most engines don't say when a table was last written, and
the survey never takes an unknown last write as a year-old one. A lookup is
never a core table, and every size copies it whole.

A table is a candidate when rows descend from it, and every table it refers
to descends from it too, except tables small next to it in the same sense.
So a small `plans` table that `accounts` refers to doesn't stop `accounts`
from being a candidate, and when `plans` has nothing below it but
`accounts`'s tree, `accounts` is the better start and `plans` counts as a
lookup. The survey ranks candidates by how many rows descend from them
through child edges, then by how many tables do. The first is a core table,
and so is a later one whose own descendants that no earlier core table
covers hold at least a tenth of the rows.

For each core table the survey proposes two ways to seed a size:

1. Seed the core table on its own time column: its rows written in the last
   `n` days, and every row that descends from them.
2. Seed its busiest child that has a time column, such as `orders`, by
   time, and follow the core table's child edges down. The parents of those
   orders come along, and with them everything else that belongs to them.

Each way carries the `subset.follow.down` edges it needs. It seeds every
other table below the core table with `FALSE`, so only the rows reached
through those edges are copied. Tables outside the core table's tree are
copied whole, as `all` copies them, with one exception. A foreign key of
several columns can't be followed down, yet a copy still brings the parents
of every row it copies through it. A table that refers into the tree that
way, or descends from one that does, is **attached** to it. Copied whole,
it would bring back much of the tree, so the size seeds it with `FALSE`
too, and the proposal says so. A proposed size looks like this:

```yaml
extends: crm-all.yml
name: crm-contacts-30d
subset:
  seeds:
    crm.public.contacts: '"created_at" >= :as_of - interval ''30 days'''
    crm.public.activities: 'FALSE'
  follow:
    down:
      - crm.public.contacts -> crm.public.activities.contact_id
```

Not every table that refers to a core table belongs to it. An audit log only
records what happened to it, and a column such as `approved_by_id` only names a
person. `datadouble survey` knows these by plain names only: a table called
`audit_log`, or a column called `created_by`. It follows every other reference
down. A [refine session](refine.md#finding-references) asks the judge model too, so
its sizes leave out records and mentions whatever they are called.

The survey estimates each way at each `--windows` window: how many rows of
the core table it selects, and the rows and bytes of the copy its seeds
make, with the tree copied in proportion and attached tables empty. For the
first way the selected rows are the core table's own window count. For the
second they are the distinct core-table rows that the child's window refers
to. While the source is open, profiling counts those exactly for each
candidate's three largest children whose time column leads an index. Where
the survey's own ranking picks a child profiling didn't count, the number
is estimated from the window's child rows. These estimates are `seed`
facts, taken from the same ranking the `core` facts record. The survey
proposes one size per way at its default window, the shortest of 30 days or
more, named `<core>-<n>d` or `<core>-by-<child>-<n>d`, such as
`contacts-30d`.

The survey accepts none of them. Which table a copy starts from, and how
far back, is for the people who use it. So the survey asks one question
about the core tables, with each proposal and its estimate. The Sizes area
of a [refine session](survey-and-refine.md#sizes) shows the ranking and
every way at every window, ready to accept, move to another window, or add
for another core table.

A refine session ranks the tables again whenever a fact or decision the
ranking reads changes, such as a new relations decision or a renamed table.
When the shape of the answer changes, the `core` facts change, and the
proposals and sizes that rest on them are flagged stale like any other
decision. The shape is each table's role and rank, the edges its sizes
follow, its busiest child and its attached tables. New row counts alone,
such as those a judge pass reads, change none of it.

When the pipeline's own specs already have a size named `all` that seeds
anything other than `'*': 'TRUE'`, the survey proposes its own beside it
and asks which it should be. Until someone decides, `<pipeline>-all.yml`
keeps its own seeds, and the decisions the survey accepted, such as its
rules and exclusions, render into it.

### The rendered specs {#specs}

Last, the survey renders every spec from its accepted decisions and writes
each to `<pipeline>-<size>.yml` in the specs directory, as
[rendering](../survey-rendering.md) describes. A spec file that exists keeps
every line the survey doesn't own. A new `all` spec starts from `--spec`'s
text, so it keeps the sources and everything else the survey doesn't own.

The survey also renders into each existing spec file whose size is still
open: one with a proposal or question about the size and no accepted
decision. That is a size drift proposed from its file, which the survey
doesn't accept, or a size whose seeds differ from the survey's. Such a file
keeps its own `extends`, seeds and `subset.follow`, and takes the
dispositions, rules and references the survey accepted (see
[while a decision is open](../survey-rendering.md#open)).
Each rendered line has a comment with its
decision's reasoning, so a reviewer reading the specs sees why each setting
is there.

## How sure the findings are {#findings}

A survey finds personal data two ways. Sampled values are checked by the
same detectors as the PII scan (emails, card numbers, US Social Security
numbers and phone numbers outside the reserved ranges the anonymizer uses),
plus IPv4 addresses outside the documentation ranges. Column names are
checked for hints, such as `first_name`, `dob` or `password`. Hints apply
to text and other non-numeric columns. Booleans and numbers take none, so
`email_verified` is not an email column, and dates and times take only
birth-date hints. A `greeting` or a `formal_salutation` is taken for people's
names, but a plain `salutation` isn't, since it usually holds a title. On engines that record a label for each column, such as
Salesforce, a column whose name suggests nothing takes the hints of its
label: a field `DOB__c` labelled "Date of Birth" is a birth date. A column
that holds only values chosen from a list, such as a restricted Salesforce
picklist, takes no hints: an opportunity's `StageName` holds a stage, not a
name. An unrestricted picklist accepts any text, so it keeps its hints.

A finding is `high` when sampled values matched a detector: any card or
Social Security number, or detector matches of any kind in at least 1% of
the column's sampled values. It is `review` when only the name, or the
classes inside a JSON column, suggest personal data. A `review` finding is
often a false alarm, such as `products.name`. Free text is the opposite
case: a `notes` column can hold anything and still match nothing in a
sample. Neither kind proves anything, so each handling decision's reasoning
says what was found and how sure it is, and a person reviews it.

Each kind of finding suggests one rule:

- a faker kind for an email, phone, name, address, card number or national
  ID, `format_preserving` for a card or national ID number stored in an
  integer column, `hash` for passwords and tokens, and `null` as the last
  resort for a nullable column;
- a [`paths` rule](../anonymization.md#json-paths) for a JSON column, or a
  text column holding JSON, with each named path whose values are emails,
  phones, IPv4 addresses, card or Social Security numbers given the matching
  rule. Paths whose keys are hidden (`*`, `<email>`) are left out, since a
  wildcard there would rewrite every member;
- a [`scrub` rule](../anonymization.md#scrub) for free text, when most
  sampled values read as prose (over 32 characters, with spaces) and its
  only detector matches are emails, phone numbers, card numbers and Social
  Security numbers. It lists `person` and `address` only when the span model
  labelled names or addresses in the column, since those kinds make every
  build run the model over the whole column.

A rule on a primary key or a column a reference uses is refused
(decision 52), and a generated column takes none either (decision 153).
When a generated column is computed from one column, the rule goes on that
source column instead. Where no rule fits, as for a key column, a JSON
column whose personal values sit under hidden keys, or free text with
nothing a pattern finds, the survey asks a question about the column, with
what it found and what a person could do.

Detectors and names can't tell what a column is for: `accounts.name` may be
a company, and `notes` may hold anything. What else a survey does depends on
the model the machine lists. [AI-assisted surveys](ai-assisted-survey.md)
explains why a generative model is worth listing, and [Choosing the models
survey and verify use](choosing-models.md) how to list one.

**With a generative model** (kind `openai` or `anthropic`), the survey judges each copied
table whole. After the last query, it sends the model the table's schema
(column names, types, keys and references, and, where the engine records
them, each column's label, help text and allowed values), its sampled rows, with each
value cut to 500 characters, and more values of its sparse columns (see
[Load on the source](#load)). The model answers for each column, and each
JSON path in one, with a kind (`person`, `email`, `phone_number`, `address`,
`location`, `national_id`, `payment_card`, `date_of_birth`, `ip_address`,
`credential`, `free_text`, `public_text`, `user_text`, `generated`,
`unclear` or `none`; [what each means](ai-assisted-survey.md#kinds)), a
confidence and a reason, a sentence or two in its own words that quotes no value (the survey drops one that
does; see [verdict](../inquiries.md#verdict)). A table whose rows
run past about 100,000 characters is judged in up to three calls, each with
different rows, and the answers are merged: if any call says a column is
personal, it is, and `agreed` says how many calls gave that kind.

- A personal verdict makes a column without a rule a `high` finding when
  its confidence is at least 0.8 and every call agreed, and a `review`
  finding otherwise. Its rule follows from the kind, as a name's would:
  `person` suggests `faker: name`, `credential` a `hash` rule, and so on.
  `free_text` suggests `scrub` for the patterns found in it, and for
  `person` and `address` when the span model found names or addresses in
  it. When neither found anything, the survey asks whether to scrub names
  and addresses, or to null or rewrite the column.
- A `none`, `public_text` or `generated` verdict with confidence of at least
  0.8 that every call agreed on clears a column flagged only by its name.
  Values the detectors matched still make the column a finding, whatever the
  model says, but the survey then asks about it and suggests no rule.
- `user_text` and `unclear` make a column a `review` finding, and the survey
  asks a person what to do. It suggests a rule only when the detectors matched
  values too.
- `public_text` and `generated` become `unclear` when the model isn't at least
  0.8 confident, or a call didn't clear the column.
- What the model says of a whole JSON document doesn't change the rules for the
  paths inside it.
- A column with no values, in the whole table or after the survey looked for
  more, isn't sent to the model. If its name suggests personal data, the survey
  asks about it and suggests no rule.
- `location` never makes a finding on its own.

**Without one**, the findings are best effort. If the machine has the span
model, the survey sends it sampled free text and JSON strings, and it labels
names and addresses inside them. Only positions, kinds (`person`, `address`
or `location`) and scores come back, and the survey keeps counts and scores,
never text. A `person` or `address` label makes a column a `high` finding
when its best score is at least 0.8 and it was found in at least 20% of the
values the model read, and a `review` finding when it clears only one of
those bars. A column of short, repeated values, such as state names, is at
most `review`. [When a label makes a finding](choosing-models.md#gaps) has
the details.

Either way, the model gets values only inside the boundary and returns only
kinds and scores. If it can't start, or fails partway, the survey warns,
lists it among the skipped queries, and carries on with the detectors.

### Logs and long text {#logs}

A few tables often take most of a copy's space: request logs, audit trails,
message bodies, old versions of a page. Their size is in a few columns of long
text. The survey looks for them and suggests keeping only the start of that
text, with a [`shorten` rule](../anonymization.md#shorten).

It measures the lengths of the values it sampled anyway, so nothing extra is
read. No single sign is enough. Long text has to fill the table:

- columns of long text hold at least half of the table's bytes;
- keeping the first 500 characters of each value would save at least 100 MB.

And at least two of these have to hold:

- the table's name says so, such as `request_log`, `billing_events`,
  `page_versions`, `audits` or `order_history`;
- its [time column](#windows) leads an index;
- no table is known to refer to it;
- the judge read it as a log.

A judge that read the table as something else has the last word, and the survey
then suggests nothing.

What it found becomes a `log` fact on the table, which holds sizes, counts and
names, and never a value. Then each long column gets a proposal to keep its
first 500 characters. Its reason gives the signs, the estimated saving, and any
tables that refer to this one, since people may look a row up from there. It
also names what would save more: keeping only recent rows, with a
[size](#sizes), or copying the table empty.

<figure markdown="span">
  ![A review card for import_log.contents that suggests Real, shortened to the first 500 characters: the reason names the signs of a log, says long text is most of the table and gives the space it saves](../assets/refine/shorten-suggestion.png)
  <figcaption>The suggestion in the refine web view, on a log of the price lists a shop's suppliers sent.</figcaption>
</figure>

**The survey never accepts these proposals itself.** It accepts its other
decisions, unreviewed, because they protect people. This one loses text, and
only the people who use the copy know whether they need it.

**Shortening protects nothing,** and the survey keeps the two questions apart:

- A column that looks personal gets no proposal to shorten it alone. When its
  rule is a `scrub`, the proposal is that rule with a `shorten` in it, which
  cleans the whole text before cutting it.
- A column with an open question, on it or on a path inside it, gets no
  proposal to shorten it alone until somebody answers.
- A column a spec or a policy already shortens is still judged, still counts as one that
  keeps real values, and still gets a suggestion if it holds personal data.
- **Accept all** skips a proposal to shorten a column unless the judge cleared
  it, as `none`, `public_text` or `generated`. It skips one too if a path inside
  the column has a rule, a proposal of one, or a verdict that may need one.

A JSON column can't be cut short and stay JSON, and the members of a Redis set
can't be cut without losing some. When a log's long text is all in
columns that can't be cut, the survey asks a question about the table's rows
instead.

The 500 characters hold an error's message and the first frames of its trace, or
the start of a request. They are also what a judge reads of a value. A person can
choose another number.

### Time columns and windows {#windows}

Each table's time column is the survey's best guess at when a row was
written. An indexed date or timestamp column comes first, then names:
`created`, `inserted` and `added` before `date`, `time`, `_at` and `_on`,
and those before `updated` and `modified`. The survey records its pick as
a `time` fact: the column, whether it is indexed, whether its name says it
is a time, and its newest value. The table's settings show it. When the
pick is wrong, such as an import date that says nothing about when a row
was made, a person changes it with a `time` decision on the table. Seeded
sizes and their estimates use the decision from then on.

For an indexed time column, each window's rows are counted exactly. For any
other, they are estimated from the sample, and the `count` fact is marked as
an estimate. An estimate is only as good as the sample, so a table sampled
from one end (see [Load on the source](#load)) leans towards its newest
rows. Times are compared in UTC: the session's time zone is set to UTC
first, and a time without a zone is taken as UTC.

### Inferred references {#references}

A column whose name ends in `id` is matched against tables named after it,
and against tables whose key has the same name. `customer_id` and
`customerId` may refer to `customer`, `customers` or `customeres`,
`category_id` to `categories`, and `customer_id` also to any table whose
single-column primary key is called `customer_id`. The key must be of the
same kind as the column.

The survey then checks the sample: of up to `--sample-rows` distinct values
of the column, how many the parent holds. It records a `reference` fact for
every candidate it could check, with both numbers, and decides the
reference holds when at least 95% matched. Subsetting follows such a
reference like a declared foreign key. PostgreSQL can't check a pair in two
different databases, so those aren't recorded.

## What to do next {#next}

The survey is a first pass. Serve the same state directory with
[`datadouble refine serve`](refine.md) to review it with people and agents:

```console
$ datadouble refine serve --state surveys/crm --spec specs/crm-all.yml
```

The session prints an owner URL that carries the owner's token, as
[starting a session](refine.md#start) shows. When the review has made
progress, [`datadouble refine pull`](refine.md#pull) writes the survey, as
`crm.survey/` beside the specs, and the specs it renders into your
checkout, for you to commit.

The work in that session runs in this order:

1. Answer the core-table question in the Sizes area: accept a proposed size,
   change its window, or pick another core table.
2. Read the application's code for the tables it queries, and decide what
   to do with tables nothing reads. Code can prove a table is used, but not
   that it is unused.
3. Review each unreviewed handling decision, and answer each question about
   a column. Accept a decision to mark it reviewed, or supersede it with
   another rule, `keep_real`, `public_data` or `false_alarm`. Choose
   `public_data`, with a reason saying why, for real values that are public on
   purpose, such as the names and office numbers of the businesses a product
   lists: unlike `keep_real`, it tells the PII scan to accept what it finds
   there.
4. Ask [inquiries](../inquiries.md) where the evidence isn't enough, such as
   `try_rule` on a proposed rule, or `verdict` on a column the survey's
   model didn't judge.

Whatever you choose, keep the fake values consistent across tables. Faker
rules are deterministic per input value (see [faker values are
deterministic](../anonymization.md#faker-values-are-deterministic)), so the
same email becomes the same fake email in every table, and joins on it still
work. A constant, such as `expression: "'redacted'"`, breaks those joins.

Datadouble's `datadouble-survey` [agent skill](agent-skills.md) teaches an
AI agent to run a survey and work through the refine session with a person.
The agent reads the survey, which holds no values, so it needs no access to
the data.

## Load on the source {#load}

A survey is meant to run against a production replica, so every query is
small, read-only and limited in time:

- Every connection is set read-only before the first query.
- Each query may run `--timeout` seconds (30 by default). PostgreSQL enforces
  it with `statement_timeout`, MySQL with `max_execution_time`, and
  Salesforce as a time limit on each REST query, all its pages included. A query that
  runs past it, or fails, for example on a table the account can't read, is
  skipped. The survey lists it among the skipped queries with the reason and
  carries on, and the outcome is `warning`.
- A Salesforce GET that times out, such as describing an object, is sent
  again up to twice more, while its time limit allows. A stalled request is
  often answered at once when sent again. Requests that change something,
  such as starting a Bulk API job, are never sent again.
- Table sizes and row estimates come from the engine's statistics, without
  reading rows. On MySQL, `information_schema` is read fresh from the
  storage engine, rather than from its cache.
- Each sample returns at most `--sample-rows` rows. On PostgreSQL, a table
  estimated at over 100,000 rows is sampled by page with `TABLESAMPLE
  SYSTEM`, reading about four times as many rows as the sample needs, spread
  over the table. A smaller table is read whole. Either way, the rows are
  picked from what was read at random. On MySQL, a table no bigger than the
  sample is read whole. A bigger one with a single-column integer primary
  key is read as the newest run of rows and eight runs from random points of
  the key, each an index seek, so old rows are sampled as much as new ones.
  Without an integer key the sample is the newest rows by the key, and
  without a key the first rows the server returns, so the older rows of
  those tables may hold what the sample missed. Salesforce has no random
  sampling, so an object no bigger than the sample is read whole, and a
  bigger one as its newest records by `CreatedDate`, or its first by `Id`
  without it.
- A text or JSON column with fewer than 20 non-empty values in the sample is
  topped up with up to 50 of its own non-empty values, read from a random
  point of the key (MySQL) or a larger page sample (PostgreSQL), for up to
  20 such columns a table. A column that is empty in 99 rows of 100 then
  still shows what it holds. A top-up isn't read when the sample was the
  whole table.
- Window counts and newest values are read only for time columns that lead a
  B-tree index (valid and not partial, on PostgreSQL), as index range scans.
  One query counts every window, in a single range scan from the widest.
- For each candidate core table's three largest children whose time column
  leads an index, one query counts the distinct parents each window refers
  to, in a single range scan from the widest.
- Each inferred reference reads at most ten times `--sample-rows` rows of the
  child table, keeps up to `--sample-rows` non-null values of the column, and
  looks each up by the parent's primary key.
- A query that finds its connection dropped, which a server or a firewall
  does to a connection left idle, reconnects, sets the new connection up as
  the first, and runs once more. The survey prints a line when it does. A
  second failure skips the query as above. MySQL and PostgreSQL sources do
  this.

Excluded and structure-only tables are read from the statistics only.
