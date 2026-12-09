# Discovering what to copy {#discover}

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

`datadouble discover` gathers the evidence for those decisions. It profiles
the spec's sources with small, read-only queries and writes what it finds:
counts, classes and shapes, plus suggested spec changes. It never edits the
spec. A person, or an AI agent working with one, reads the evidence, decides,
and changes the spec.

The personal-data question is the one that takes longest by hand. With
[AI-assisted discovery](ai-assisted-discovery.md), a generative model inside
your privacy boundary judges every copied table
and says which columns hold personal data. Use it if you have such a model.
Without one, discover's personal-data findings are best effort.

Discover is one step in a longer process, from listing the source's tables
to merging a reviewed spec. [From an empty spec to a reviewed
one](ai-assisted-discovery.md#loop) explains what discover gives you, draws
the steps, says who does each, and covers sites with only the span model.

This page covers, in order:

1. what discover reads, and what leaves the database at each of its two
   levels;
2. running it;
3. reading what it writes;
4. turning the suggestions into spec changes and sizes;
5. working through it with an AI agent;
6. the load it puts on the source;
7. the bundle's fields, for tools that read it.

It assumes you know what a spec, a seed and an anonymization rule are. The
[quickstart](quickstart.md) introduces them.

## Two levels of evidence {#levels}

Some decisions need only aggregates: a table's size, or how many of a
column's values look like email addresses. Others need a look at real
values: whether a free-text column holds personal details, or what a JSON
document's fields mean. Real values are personal data, so they must not end
up anywhere by accident.

So discover runs at one of two levels, and Datadouble itself enforces what
each one writes:

| Level | What it reads | What it writes |
|---|---|---|
| `profile` (the default) | Catalog statistics, counts, and a bounded sample of rows, read into memory | Counts, classes and shapes only. No data values, in any file or in the JSON response |
| `sample` | The same | The same, plus a few rows per table in a separate file, `samples.json` |

At the `profile` level, sampled values never leave the Datadouble process.
Discover reduces them to counts there: "212 of 1,000 sampled values look
like email addresses", "the path `$.contact.phone` holds phone numbers".
This follows the PII scan's rule that reports give counts, never values
(decision 55). Two details keep values out of the shapes too:

- A JSON key shows in a path only when it looks like a field name. A key
  that matches a detector becomes a placeholder: a document that maps email
  addresses to settings shows `$.prefs.<email>`. A numeric, date, UUID or
  long hexadecimal key shows as `*`, and so does a key seen in fewer than 10
  sampled documents, or in fewer than 1% of them: the same rule the PII scan
  uses to name a key. So a document keyed by user names shows its shape, not
  the names.
- The newest value of a time column is reported to the day, and a column
  whose name suggests personal data, such as `dob`, is never a time column.

The `sample` level is for when someone has to read values to decide. It
writes up to five rows per table (`--sample-values`, at most 50) to
`samples.json`, with each value cut to 500 characters. Only its owner can
read it. Each run removes the `samples.json` and `sizes/` files an earlier
run left in the output directory, so a `profile` run never sits beside an
older run's values. The profile files stay
value-free, so they can still be shared where the samples can't.

Both levels read the source, so both run only on a machine marked as inside
the privacy boundary (`DATADOUBLE_BOUNDARY=inside`, decision 98).

### The acknowledgment {#acknowledgment}

Values in `samples.json` will go somewhere: a reviewer's screen, a ticket, or
an AI model. Whoever runs discover must say where, before any value is
written:

```
datadouble discover --spec datadouble/crm.yml --output discover \
    --level sample --acknowledge-destination "our approved model endpoint, team account"
```

Without `--acknowledge-destination`, the `sample` level fails. The text is
free-form, and Datadouble doesn't check it. It records it, with the
operating-system user who ran discover and the time, in `bundle.json`,
`summary.md` and `samples.json`. That record is what the operator signed up
to: name only a destination you are entitled to send production data to.
The option is refused at the `profile` level, so a command never looks like
it acknowledged something it didn't.

The flag must be given each time, on the command line or as
`acknowledge_destination` in the JSON request. There is no setting or
environment variable for it, so a CI job can't pick it up by accident.

## Running discover {#running}

Discover needs only a spec's `name` and `sources`. Everything else in the
spec is optional, and discover uses what it finds:

```yaml
# datadouble/crm.yml
name: crm
sources:
  app:
    engine: postgres
    connection:
      dsn:
        env: CRM_DSN
```

Run it on a machine inside the boundary, with a directory for its output:

```
datadouble discover --spec datadouble/crm.yml --output discover
```

```
discover (profile): 412 tables
  37 columns look personal and have no rule (21 high)
  58 inferred references, 23 clutter tables
  wrote discover/bundle.json
  wrote discover/summary.md
  wrote discover/suggested.yml
  wrote discover/sizes/7d.yml
  ...
```

If the spec already has `exclude`, `structure_only` or `anonymize`, discover
takes them into account. It doesn't sample excluded or structure-only
tables, and it doesn't report a column as a gap when a rule covers it. So
you can run it again after each round of changes and watch the gaps shrink.

The options are:

| Option | Default | What it does |
|---|---|---|
| `--level` | `profile` | `profile` or `sample` |
| `--acknowledge-destination` | none | Where sampled values will go; required by `sample` |
| `--sample-rows` | 1000 | Rows sampled per table, and values checked per inferred reference |
| `--sample-values` | 5 | Rows per table written to `samples.json` |
| `--timeout` | 30 | Seconds each query may run |
| `--windows` | `7,30,90,365` | Time windows, in days, for counts and sizes |

The same request in JSON is `{"command": "discover", "spec": ..., "output":
...}`, with the options as `level`, `acknowledge_destination`, `sample_rows`,
`sample_values`, `timeout` and `windows`. The response holds the whole
bundle and the files written. Its outcome is `warning` when a query was
skipped because it failed or ran past the time limit (see [load](#load)),
and `success` otherwise.

Discover supports MySQL and PostgreSQL sources. Other engines fail with
`discover_failed`, saying discover is not supported for them yet.

## Reading the output {#output}

Discover writes these files into the output directory:

| File | For | Holds values? |
|---|---|---|
| `summary.md` | People | No |
| `bundle.json` | Tools and AI agents | No |
| `suggested.yml` | Copying into the spec | No |
| `sizes/<window>.yml` | Copying into a size | No |
| `samples.json` | A reviewer, at the `sample` level only | **Yes** |

Start with `summary.md`. Its sections are:

- **Personal data without a rule:** each column that looks personal, is
  copied with its rows, and has no anonymization rule. Each row says what was
  found, how sure discover is, and what to do.
- **Sizes by time window:** rows and bytes for each window. A size cuts every
  copied table that has a time column to the window, and copies the rest
  whole.
- **Largest tables,** with their treatment in the spec, time column and
  newest row.
- **Clutter, not written for a year, inferred references and skipped
  queries,** when there are any.

### How sure the findings are {#findings}

Discover finds personal data two ways. Sampled values are checked by the
same detectors as the PII scan (emails, card numbers, US Social Security
numbers and phone numbers outside the reserved ranges the anonymizer uses),
plus IPv4 addresses outside the documentation ranges. Column names are
checked for hints, such as `first_name`, `dob` or `password`. Hints apply
to text and other non-numeric columns. Booleans and numbers take none, so
`email_verified` is not an email column, and dates and times take only
birth-date hints.

A gap is `high` when sampled values matched a detector: any card or Social
Security number, or detector matches of any kind in at least 1% of the
column's sampled values. It is `review` when only the name, or the classes inside a
JSON column, suggest personal data. A `review` gap is often a false alarm,
such as `products.name`. Free text is the opposite case: a `notes` column can
hold anything and still match nothing in a sample. Neither kind of finding
proves anything, so a person decides.

Detectors and names can't tell what a column is for: `accounts.name` may
be a company, and `notes` may hold anything. What else discover does
depends on the model the machine lists.
[AI-assisted discovery](ai-assisted-discovery.md) explains why a
generative model is worth listing, and
[Choosing the models discover and verify use](choosing-models.md) how to
list one.

**With a generative model** (kind `openai`), discover judges each copied
table whole. After the last query, it sends the model the table's schema
(column names, types, keys and references), its sampled rows, with each
value cut to 500 characters, and more values of its sparse columns (see
[Load on the source](#load)). The model answers for each column, and each
JSON path in one, with a kind (`person`, `email`, `phone_number`, `address`,
`location`, `national_id`, `payment_card`, `date_of_birth`, `ip_address`,
`credential`, `free_text` or `none`) and a confidence. A table whose rows
run past about 100,000 characters is judged in up to three calls, each
with different rows, and the answers are merged: if any call says a column
is personal, it is, and `agreed` says how many calls gave that kind.

- A personal verdict makes an unruled column a `high` gap when its
  confidence is at least 0.8 and every call agreed, and a `review` gap
  otherwise. Its recommendation follows from the kind, as a name's would:
  `person` suggests `faker: name`, `credential` a `hash` rule, and so on.
  `free_text` suggests `scrub` for the patterns found in it, and for
  `person` and `address` when the span model found names or addresses in
  it. When neither found anything, it suggests scrubbing names and addresses
  only if that is what the text holds, and otherwise nulling or rewriting it.
- A `none` verdict with confidence of at least 0.8 that every call agreed on
  clears a column flagged only by its name. Values the detectors matched
  still make a column a gap, whatever the model says.
- `location` never makes a gap on its own.

**Without one**, the suggestions are best effort, and `summary.md` opens
by saying so. If the machine has the span model, discover sends it sampled
free text and JSON strings, and it labels names and addresses inside them.
Only positions, kinds (`person`, `address` or `location`) and scores come
back, and the bundle keeps counts and scores, never text. A `person` or
`address` label makes a column a `high` gap when its best score is at
least 0.8 and it was found in at least 20% of the values the model read,
and a `review` gap when it clears only one of those bars. A column of
short, repeated values, such as state names, is at most `review`.
[When a label makes a gap](choosing-models.md#gaps) has the details.

Either way, the model gets values only inside the boundary and returns
only kinds and scores. If it can't start, or fails partway, discover
warns, lists it under `skipped`, and carries on with the detectors.

### Time columns and windows {#windows}

Each table's time column is its best guess at when a row was written. An
indexed date or timestamp column comes first, then names: `created`,
`inserted` and `added` before `date`, `time`, `_at` and `_on`, and those
before `updated` and `modified`.

For an indexed time column, each window's rows are counted exactly. For any
other, they are estimated from the sample, and marked `estimated`. An
estimate is only as good as the sample, so a table sampled from one end
(see [Load on the source](#load)) leans towards its newest rows. Times
are compared in UTC: the session's time zone is set to UTC first, and a time
without a zone is taken as UTC.

### Inferred references {#references}

A column whose name ends in `id` is matched against tables named after it,
and against tables whose key has the same name. `customer_id` and
`customerId` may refer to `customer`, `customers` or `customeres`,
`category_id` to `categories`, and `customer_id` also to any table whose
single-column primary key is called `customer_id`. The key must be of the
same kind as the column.

Discover then checks the sample: of up to `--sample-rows` distinct values of
the column, how many the parent holds. It lists every candidate that it
could check, with both numbers. PostgreSQL can't check a pair in two
different databases, so those aren't listed.

## From suggestions to a spec {#suggestions}

`suggested.yml` holds the spec changes that the evidence suggests, in the
spec's own form:

```yaml
# Suggested by datadouble discover on 2026-12-02T14:05:31+00:00. These are heuristics, not decisions:
# review each entry, then copy what you keep into your spec. This file is not a
# spec on its own.
exclude:
  - '*backup*'
  - crm.public.orders_*
virtual_fks:
  - crm.public.tickets.contact_id -> crm.public.contacts
anonymize:
  crm.public.contacts:
    phone:
      faker: phone_number
    first_name:
      faker: first_name
    notes:
      scrub:
        - email
        - phone_number
    profile:
      paths:
        $.contact.email:
          faker: email
```

Each kind of suggestion comes from one rule:

- **`exclude`** lists the clutter tables. A glob such as `*backup*` is used
  when it matches only clutter. Otherwise the table is listed by name.
- **`virtual_fks`** lists the inferred references whose sampled values matched
  in at least 95% of cases. Subsetting follows them like declared foreign keys
  (see [references the schema doesn't
  declare](../subsetting.md#references-the-schema-doesnt-declare)).
- **`anonymize`** has a rule for each gap where one fits the column:
    - a faker kind for an email, phone, name, address, card number or
      national ID, `format_preserving` for a card or national ID number
      stored in an integer column, `hash` for passwords and tokens, and
      `null` as the last resort for a nullable column;
    - a [`paths` rule](../anonymization.md#json-paths) for a JSON column, or
      a text column holding JSON, with each named path whose values are
      emails, phones, IPv4 addresses, card or Social Security numbers given
      the matching rule. Paths whose keys the bundle hides (`*`, `<email>`)
      are left out, since a wildcard there would rewrite every member;
    - a [`scrub` rule](../anonymization.md#scrub) for free text, when most
      sampled values read as prose (over 32 characters, with spaces) and its
      only detector matches are emails, phone numbers, card numbers and
      Social Security numbers. It lists `person` and `address` only when the
      span model labelled names or addresses in the column, since those
      kinds make every build run the model over the whole column.

    Key columns get none (see below). A generated column gets none either,
    since the plan refuses rules on it (decision 153): when it is computed
    from one column, the rule its findings suggest goes on that source
    column instead, and otherwise its gap names the sources to anonymize.

The file is a starting point, not a spec. Copy what you keep, by hand, and
check the result with `datadouble plan`. Lists replace each other when
specs merge, so `suggested.yml` can't simply be listed in `extends`.

Some gaps need more than the suggested rule:

- **JSON paths with hidden keys.** When the bundle shows a personal value
  under `*` or `<email>`, someone has to read the documents to name the path,
  or confirm that a wildcard path is right, before writing the `paths` rule.
  The `sample` level is for that. Null the column only if nothing reads it.
- **Key columns.** A rule on a primary key or a column a reference uses is
  refused (decision 52). Exclude the table, keep it structure-only, or
  rewrite the key in a hook.
- **Free text.** `scrub` finds emails, phone numbers, card numbers and
  national IDs by their patterns, and names and addresses with the span
  model when the rule lists `person` and `address`. Free text that holds
  anything else, such as IP addresses or account numbers, needs `null`,
  `faker: text` or an expression, unless the person decides the column holds
  nothing personal.

Whatever you choose, keep the fake values consistent across tables. Faker
rules are deterministic per input value (see [faker values are
deterministic](../anonymization.md#faker-values-are-deterministic)), so the
same email becomes the same fake email in every table, and joins on it still
work. A constant, such as `expression: "'redacted'"`, breaks those joins.

### Sizes {#sizes}

Each `sizes/<window>.yml` holds the seeds behind one row of the sizes table:
`"*": "TRUE"`, so every table is copied, and a condition for every copied
table with a time column. The conditions are written in the source's own
language:

```yaml
subset:
  seeds:
    '*': 'TRUE'
    crm.public.contacts: '"created_at" >= :as_of - interval ''30 days'''
    crm.public.activities: '"happened_at" >= :as_of - interval ''30 days'''
```

Use these to pick sizes, then decide what each size really needs. A
realistic spec usually seeds a few root tables, such as `contacts`, and
follows references down from them (see [subsetting](../subsetting.md)),
rather than cutting every table on its own clock. The estimates count each
table's own rows only. A real build may hold more, because parents of copied
rows always come along.

When you know the sizes you want, write each one as a spec that extends the
base spec, as [spec sizes](spec-sizes.md) describes.

## Working with an AI agent {#agents}

The judgment in this work suits an AI agent well: reading the evidence,
searching the application's code for the tables it reads, asking the right
questions and drafting rules. Datadouble's `datadouble-discover` [agent
skill](agent-skills.md) teaches an agent to do that:

1. Run discover at the `profile` level, or ask the person to run it inside
   the boundary and share `bundle.json`, which holds no values.
2. Ask the person what only they know: which sizes they want and for whom,
   and which tables to keep, empty or fake.
3. Search the application's code for each large or doubtful table's name,
   to tell tables the application reads from ones nothing reads.
4. Propose spec changes, with fake values that stay consistent across
   tables.
5. Show the person only counts and made-up examples, never values.
6. Move to the `sample` level only when the person asks for it and names
   where the values will go, then read `samples.json` only for the columns
   that need it.
7. Edit the spec, and check it with `datadouble spec` and `datadouble plan`.

`bundle.json` is the agent's input. Its schema is versioned (`version`) and
described [below](#bundle), so an agent, or any other tool, can rely on it.

Datadouble does not call an AI model itself (decision 162). Agents already
run where people work, and each organization has its own approved model
endpoints and providers. What Datadouble must guarantee is the boundary
around values, and it does that the same way for every agent.

## Load on the source {#load}

Discover is meant to run against a production replica, so every query is
small, read-only and limited in time:

- Every connection is set read-only before the first query.
- Each query may run `--timeout` seconds (30 by default). PostgreSQL enforces
  it with `statement_timeout`, MySQL with `max_execution_time`. A query that
  runs past it, or fails, for example on a table the account can't read, is
  skipped. It is listed under `skipped` with the reason, discover carries on,
  and the response's outcome is `warning`.
- Table sizes and row estimates come from the engine's statistics, without
  reading rows. On MySQL, `information_schema` is read fresh from the
  storage engine, rather than from its cache.
- Each sample returns at most `--sample-rows` rows. On PostgreSQL, a table
  estimated at over 100,000 rows is sampled by page with `TABLESAMPLE
  SYSTEM`, reading about four times as many rows as the sample needs, spread
  over the table. A smaller table is read whole. Either way, the rows are
  picked from what was read at random. On MySQL, a table no bigger than the
  sample is read whole. A bigger one with a single-column integer primary
  key is read as the newest run of rows and eight runs from random points
  of the key, each an index seek, so old rows are sampled as much as new
  ones. Without an integer key the sample is the newest rows by the key,
  and without a key the first rows the server returns. `summary.md` lists
  those tables under "Sampled from one end", since their older rows may
  hold what the sample missed. Each table's `sampling` in the bundle says
  how it was read: `whole`, `random`, `spread`, `newest` or `first`.
- A text or JSON column with fewer than 20 non-empty values in the sample
  is topped up with up to 50 of its own non-empty values, read from a
  random point of the key (MySQL) or a larger page sample (PostgreSQL),
  for up to 20 such columns a table. A column that is empty in 99 rows of
  100 then still shows what it holds. A top-up isn't read when the sample
  was the whole table, and its values count in the column's `sampled`
  and `topped_up`. A very sparse column's top-up can run until the time
  limit stops it; it is then skipped like any other query.
- Window counts and newest values are read only for time columns that lead a
  B-tree index (valid and not partial, on PostgreSQL), as index range scans.
  One query counts every window, in a single range scan from the widest.
- Each inferred reference reads at most ten times `--sample-rows` rows of the
  child table, keeps up to `--sample-rows` non-null values of the column, and
  looks each up by the parent's primary key.
- A query that finds its connection dropped, which a server or a firewall
  does to a connection left idle, reconnects, sets the new connection up as
  the first, and runs once more. Discover prints a line when it does. A
  second failure skips the query as above. MySQL and PostgreSQL sources do
  this.

Excluded and structure-only tables are read from the statistics only.

## The bundle {#bundle}

`bundle.json` is the whole result, as JSON. It is also the `bundle` field of
the JSON response. Its top-level fields are:

| Field | Holds |
|---|---|
| `version` | The schema's version, `1`. It changes when a field changes meaning or is removed |
| `spec`, `engine`, `level`, `as_of`, `sample_rows` | What was profiled, how, and when |
| `acknowledgment` | `destination`, `by` and `at`, at the `sample` level; `null` otherwise |
| `tables` | One entry per table |
| `references` | Inferred references: `child`, `column`, `parent`, `key`, `checked`, `matched` |
| `gaps` | Columns that look personal without a rule: `table`, `column`, `found`, `severity`, `recommendation` |
| `sizes` | One entry per window: `days` (`null` for every row), `rows`, `bytes`, `seeds` |
| `suggestions` | `exclude`, `virtual_fks` and `anonymize`, as in `suggested.yml` |
| `classifier` | The model that labelled or judged values: `name`, `kind`, `model`, `languages`, `checked` (values for a span model, rows for a judge), `dropped`, `judged` (tables a generative model judged) and `calls`. `null` when no model ran |
| `skipped` | Queries that failed or ran past the time limit, each with its reason. Their numbers are estimated from the sample or missing |

Each entry of `tables` has:

| Field | Holds |
|---|---|
| `table`, `source` | The table's full name, and the spec source it is in |
| `treatment` | What the spec does with it: `copied`, `structure-only` or `excluded` |
| `rows`, `bytes` | The engine's estimates; `null` when it has none, such as a PostgreSQL table never analyzed |
| `written` | The last write time, on MySQL, which keeps one in memory since the server started |
| `sampled` | Rows sampled |
| `sampling` | How the rows were chosen: `whole`, `random`, `spread`, `newest` or `first`; `null` when nothing was sampled |
| `time` | The time column: `column`, `indexed`, `newest` (to the day) and `windows`, each with `days`, `rows` and `estimated` |
| `columns` | Columns with a finding: `column`, `kind`, `sampled`, `signals` (detector counts), `hints`, `json_paths`, `labels` (what the model found, per path and kind: `path`, `kind`, `checked`, `cut`, `hits`, `max_score`, `mean_score`), `short` and `distinct` (sampled values of 32 characters or fewer, and distinct sampled values), `topped_up` (values read by a sparse column's top-up), `verdicts` (what a generative model judged, per path: `path`, `kind`, `confidence`, `agreed`, `calls`) and `covered` |
| `clutter` | Whether the name looks like a backup, copy, test or temporary table |
| `stale` | Whether nothing is known to have been written for a year |

Each JSON path has its `path`, the number of sampled documents it was `seen`
in, and the count of each value class: `email`, `phone`, `payment-card`,
`us-ssn`, `ipv4`, `ip-address` (a public IPv6 address, given a `hash` rule), `url`, `date`, `number`, `boolean`, `null`, `short-text` (32
characters or fewer) or `long-text`. At most 200 paths are kept per column,
the most often seen first, and paths stop eight levels deep. Keys are shown
or hidden as [described above](#levels).
