<!-- Copyright (c) 2026- Tight Line LLC -->
<!-- SPDX-License-Identifier: MIT -->

# Writing a spec with survey and refine {#survey-and-refine}

A spec for a two-table database takes a few minutes to write by hand, as
the [quickstart](quickstart.md) shows. A spec for a production database
with hundreds of tables does not. Before it can say anything useful,
someone has to work out which tables are clutter, which columns hold
personal data and what should replace it, and how many rows each size of
copy should keep. Reading every column cold takes weeks, and the column
nobody noticed is how real data leaks.

Datadouble splits that work between itself and you. `datadouble survey`
reads the source and makes a first pass at every decision. A refine
session then shows you that pass in a web view, where you accept what is
right, change what isn't, and answer what the survey couldn't decide.
`datadouble refine pull` writes the result into your repository as specs.

This page walks through the whole path, from nothing to a built image.
After the example database and what you need, its numbered sections follow
the order you work in:

1. name the source, and survey it (sections 1 and 2);
2. start a refine session, and learn what each region of its web view
   shows (3 and 4);
3. decide the tables, then the columns, with the help of the assistant and
   a preview of the rows (5 to 8);
4. choose the sizes, and check the sources and hooks (9 and 10);
5. bring in an agent, if you want one (11);
6. pull the survey and the specs into your repository, and build the image
   (12 and 13).

It assumes you know what a spec, a seed and an anonymization rule are. The
[concepts](../concepts.md) page introduces them.

## The example {#example}

The examples on this page use an online shop on PostgreSQL, the same shop
as the [home page](../index.md#a-simple-spec), with a few more tables:

| Table | Holds |
|---|---|
| `customers` | Customers: name, email, phone, free-text notes, and when they signed up |
| `orders` | Orders, each with its customer and a shipping address |
| `order_items` | The lines of each order, each pointing at a product |
| `products` | The catalog, with names and descriptions |
| `categories` | A short list of product categories |
| `reviews` | Customers' reviews of products, as free text |
| `vendors` | The businesses that sell through the shop, with their office phone numbers |
| `events` | What happens on the site: an IP address, a user agent, and a JSON payload |
| `orders_backup_2023` | A copy of `orders` someone made once |
| `tmp_import_0412` | Left over from a data import |

The screenshots show the web view on a database like this one, filled with
invented data. No screenshot shows a real person's data.

## What you need {#needs}

- **A machine inside the privacy boundary** that can reach the source,
  marked with `DATADOUBLE_BOUNDARY=inside`. The survey and the refine
  session read real data, so both run there. A read replica of production
  is the best source, since the survey's queries, though small, add load.
  Surveys support MySQL and PostgreSQL sources.
- **A judge model, if you can.** A generative model inside the boundary
  reads each table and says which columns hold personal data, and catches
  what patterns can't, such as a name in a column called `contact`. Without
  one, the survey's personal-data findings are best effort.
  [AI-assisted surveys](ai-assisted-survey.md) explains what it does, and
  [choosing the models](choosing-models.md) how to list one.
- **A checkout of the repository** where the pipeline's specs will live.
  This page uses its `specs/` directory.
- **A browser that can reach the machine.** The session serves one port.
  [Reaching a session](refine.md#reach) covers listening beyond loopback,
  TLS and tunnels.

## 1. Name the source {#start}

A survey starts from a spec that names the pipeline and its sources, and
nothing about tables or columns yet. Save it as `specs/shop.yml`:

```yaml
name: shop
sources:
  app:
    engine: postgres
    connection:
      dsn:
        env: SHOP_DSN
survey:
  model: judge
runtime:
  docker: {}
store:
  - filesystem:
      path: /srv/datadouble/store
```

`survey.model` names the judge model in the machine's model list. Leave it
out to use the list's first entry. `runtime` and `store` aren't needed for
the survey, but every spec the survey writes starts from this file's text,
so settings the build needs belong here now.

## 2. Survey the source {#survey}

Run the survey on the machine inside the boundary, with a new state
directory for the survey and the pipeline's name:

```console
$ datadouble survey --spec specs/shop.yml --state surveys/shop --pipeline shop
survey of shop in surveys/shop: 1840 facts, 96 decisions accepted (unreviewed), 7 questions open, at event 2013
  wrote specs/shop-all.yml
  wrote specs/shop-7d.yml
  wrote specs/shop-30d.yml
  wrote specs/shop-90d.yml
  wrote specs/shop-365d.yml
```

The survey profiled every table with small, read-only queries: its size,
its newest rows, and a sample of its values, which the PII detectors and
the judge model read. It recorded what it found as facts in the survey,
which holds counts and kinds, never values. From those facts it decided
what the evidence supports: an `exclude` for `orders_backup_2023`, which
looks like a backup, a fake for `customers.email`, a `scrub` rule for
`customers.notes`, and so on. What it couldn't decide became questions,
such as which sizes the pipeline needs.

The survey accepted its own decisions so that the specs render, but every
one is **unreviewed** until a person accepts it. Each line it wrote in the
specs says so:

```yaml
anonymize:
  shop.public.customers:
    # 212 of 1000 sampled values match the email detector; the judge says email (0.97). (decision 214, unreviewed)
    email:
      faker: email
```

The specs are a first draft. Don't build from them yet.
[Surveying a pipeline's source](survey.md) explains everything the survey
reads, records and renders, and the load it puts on the source.

### If the pipeline already has specs {#existing-specs}

A pipeline whose specs were written by hand doesn't need `datadouble
survey`. Start a refine session from the spec files instead:

```console
$ datadouble refine serve --state surveys/shop --pipeline shop --table-parts 1 \
    --specs specs --spec specs/shop-qa.yml
```

`--table-parts` follows how the specs name tables: 1 here, since they name
them bare, such as `customers`.

The session reads the source's catalog and takes every setting in the
files as a decision, **adopted** from the spec. It then runs a judge pass
in the background over every column the specs give no rule, and proposes a
rule wherever the evidence says one is needed. Everything else on this
page works the same way. [Starting a survey from its
specs](refine.md#start-from-specs) has the details.

## 3. Start a refine session {#serve}

Serve the survey's state directory with a refine session, giving it one of
the specs the survey wrote. The spec's sources answer the questions the
session asks the source, and its judge model answers the questions about
what a column holds:

```console
$ datadouble refine serve --state surveys/shop --spec specs/shop-all.yml
refine: serving the shop survey at http://127.0.0.1:8750, from surveys/shop (event 2014); a person ends the session with POST /close
refine: owner URL, which acts as ana; keep it secret: http://127.0.0.1:8750/?token=ddr_5f0c2a9e41b7d368_...
```

The owner URL carries your token as the session's owner. Treat it like a
password. Open it in a browser, and the browser signs in and shows the web
view. To let someone else review with you, give them a token of their own
([tokens and roles](refine.md#tokens)).

A session runs until a person closes it, and it survives a restart: serve
the same state directory again and it carries on where it stopped. Two
options matter for this walk-through:

- `--restart-help FILE` names a Markdown file with your deployment's own
  steps to restart the session. The session reads its sources' connection
  variables when it starts, so the web view shows these steps wherever a
  missing variable means a restart.
- `--allow-real-preview` lets the owner preview real rows in the browser,
  which is off by default ([real values](#real-values)).

## 4. What you're looking at {#web-view}

The web view shows a lot at once. This section names each region of the
page, what it shows and what you do there, so the rest of this page can
refer to them by name. The page keeps no state of its own: it reads the
survey from the session, and a change anyone makes shows up within a
moment.

![The whole web view with its regions marked: the header, the tabs, the toolbar with the name filter and status toggles, the tree with its row buttons, the detail pane with the assistant panel, and the Changes drawer](../assets/refine/regions.png)

| Region | Where | What it shows | What you do there |
|---|---|---|---|
| [Header](#header) | Top of the page | The pipeline, counts of what waits for a person, and the judge pass's progress | Sign out |
| [Tabs](#tabs) | Under the header | Schema, Sources, Sizes, Table patterns, Code and Hooks, each with a count | Switch between kinds of subject |
| [Toolbar](#toolbar) | Above the tree | The name filter and a toggle per status, in the status colors | Narrow the tree |
| [Tree and row buttons](#rows) | Left | One row per subject, with a status stripe and icon buttons | Accept, reject, change, ask the judge |
| [Detail pane](#detail) | Right | The selected subject's facts, decisions, questions and history | Choose a handling or disposition, confirm |
| [Assistant panel](#assistant-panel) | In the detail pane | Buttons that ask the session about the subject, and their answers | Ask for a proposal, synthetic values, a trial |
| [Preview grid](#preview-grid) | In a table's detail pane | Sampled rows with rules applied | Inspect values, compare rule modes |
| [Changes drawer](#changes-drawer) | Opens from the side | Your changes in this session, newest first | Undo |

### Header {#header}

The header names the pipeline whose survey the session holds, and counts
what waits for a person: proposals, open questions, stale decisions and
decisions no person has reviewed. While a [judge pass](refine.md#judge-pass)
runs, a line under the counts shows how far it has got. **Sign out** ends
the browser's sign-in.

### Tabs {#tabs}

There is a tab for each kind of thing the survey decides. Each tab's count
says how many of its items wait for a person.

| Tab | What it holds |
|---|---|
| Schema | Databases, schemas, tables, columns and JSON paths, with every decision about them |
| Sources | Each source's engine and version, its schemas and character set, and the name of its connection variable, never its value |
| Sizes | Each size of copy, its seeds, and an estimate of its rows |
| Table patterns | Globs such as `tmp_*` that exclude tables or copy them without rows, and the tables each matches |
| Code | The code bases that use the source, and which tables their code reads |
| Hooks | The scripts the specs run during a build, and the columns they rewrite. Read-only |

The rest of this section describes the Schema tab, where most of the work
happens. Sections 5 to 10 cover the other tabs.

### Statuses and the toolbar {#toolbar}

Every row in Schema has a colored stripe for its status, and a row with
several shows its most urgent. In order of urgency:

| Status | Means |
|---|---|
| unresolved | Nothing is decided yet: a table with no disposition, or a column of a kept table with no handling. |
| proposed | A decision waits for someone to accept or reject it. |
| question | A question about it is open. |
| stale | An accepted decision rests on a fact or decision that changed, and its decider should look again. |
| unreviewed | The survey, the session or an agent accepted the decision, and no person has. |
| accepted | A person accepted the decision. |
| adopted | The decision comes from a hand-written spec, and nobody has confirmed it in a session. |
| excluded | The table is excluded or copied without rows, so its columns need no handling. |

The toolbar's status filter has a toggle per status, in the same colors. A
toggle that is on shows the rows with that status, and the rows that lead
to them. The name filter at the left of the toolbar narrows the tree by
name: `customers.*` for one table's columns, `*email*` for every column
with `email` in its name.

![The Schema tab with only the unresolved, proposed and question toggles on, and the name filter set to customers.*, so the tree shows the customers columns that still need a person](../assets/refine/schema-filters.png)

### Tree and row buttons {#rows}

The tree holds each database, its schemas, their tables, each table's
columns, and a JSON column's paths under it. A row's children appear when
it opens, so a survey of thousands of columns opens as fast as a small
one. Each row has icon buttons, with tooltips, for the common actions:
accept, reject, change, and ask the judge. Clicking a row's name selects it
and opens it in the detail pane.

### Detail pane {#detail}

The detail pane shows the selected subject. The breadcrumb at its top
names every namespace the subject sits in: the database, the schema and the
table. A pipeline with more than one source also names the source.

For a column or JSON path, the pane shows its facts as chips, its handling
choices as a grid with the fields of the chosen method, and the judge's
suggestion outlined ([deciding the columns](#columns)). For a table, it
shows the table's facts, its disposition and the preview grid. Below that
come every decision with its reasoning and evidence, the open questions,
and the subject's history: every event about it, in order.

### Assistant panel {#assistant-panel}

The assistant panel, in the detail pane, has buttons that ask the session
something about the subject in view, and shows each answer beside it. It
also takes questions in plain words. [Ask the assistant](#assistant) lists
the buttons.

### Preview grid {#preview-grid}

A table's detail pane has the preview grid: rows sampled from the source,
with rules applied, and every real value replaced by an invented one unless
you choose otherwise. [Preview the rows](#preview) explains its switches
and its inspector.

### Changes drawer {#changes-drawer}

The Changes drawer lists the changes you made in this session, newest
first, each with what it replaced, and an **Undo** button on each that can
still be undone ([undo](#undo)).

### Where to start {#order}

A good order to work in is tables first, then columns, then sizes. A table
you exclude has no columns to decide, and sizes are easier to judge once
you know which tables a copy holds. Nothing enforces the order, though.
Turn on the unresolved, proposed and question toggles, and work down the
tree until it is empty.

## 5. Decide the tables {#tables}

Each table has a **disposition**: keep it, copy its structure without its
rows (`structure_only`), or exclude it. The survey excluded the tables that
look like clutter, such as `orders_backup_2023`, and asked about the tables
nothing has written to for a year. Every other table is unresolved until
someone decides it.

Select a table in Schema to see its facts, such as its row count, size and
newest write, and its disposition. Keep it, or choose another disposition.
Where the survey decided, accept its choice or change it.

### Table patterns {#patterns}

Clutter often follows a naming habit, such as `tmp_` for leftovers from
imports. A **table pattern** decides every table its glob matches, now and
later, so a new `tmp_` table never needs a decision of its own. In the
Table patterns tab, add `tmp_*` with the disposition `exclude`. As you type,
the session lists the tables the glob would match, matching them as a build
does, and warns about any table the survey keeps by name.

![The Table patterns tab while typing tmp_*: the matching tables listed under the field, with their newest writes](../assets/refine/table-patterns.png)

The tab's **Suggest patterns for dead tables** button looks for tables with
no write in a while and no use in any code base, groups them by a common
prefix or suffix, and proposes each group as an `exclude` pattern for you
to accept or reject.

### What the code uses {#code}

The best evidence that a table is needed is code that reads it. In the
Code tab, add the application's code base by its git URL or by a path on
the session's machine, with a branch, tag or commit, and the directories to
scan, such as `app/, lib/, !spec/`. A private repository needs a token: give
the name of the environment variable that holds it, never the token. The
session scans the code, pins the code base to the commit it scanned, and
records each place the code uses a table or column as a fact on it.

![The Code tab with one code base, its pinned commit and scanned paths, and its coverage: kept tables no code reads, and excluded tables some code does](../assets/refine/code-tab.png)

The tab's coverage lists the kept tables no code reads and the excluded
tables some code does, each linking to the table in Schema. Code can prove
a table is used. It can't prove a table is unused, since another program
may read the same database, so treat the first list as candidates and check
them with the people who own the tables.

## 6. Decide the columns {#columns}

Every column of a kept table needs a **handling**: an anonymization rule,
or a decision that its real values stay. Select a column to see its
details.

![The detail pane for customers.email: facts as chips, the handling choices as a grid with fake selected and the faker kind email, the judge's suggestion outlined, and the assistant panel below](../assets/refine/column-detail.png)

The facts at the top are what the survey and later questions found, as
chips: how many sampled values matched which detector, the judge model's
verdict and confidence, the column's type, and where code uses it. Below
them, the handling choices are a grid, one cell per method, with the fields
of the chosen method. The judge's suggestion is outlined.

The row buttons in the tree do the same for the common actions without
opening the pane.

### Accept {#accept}

`customers.email` has the survey's fake email rule, unreviewed. The facts
agree, so accept it. The decision is now reviewed, and the line it renders
loses its "unreviewed" note. You can give a reason. The survey keeps it
with the decision, and rendering writes it as the comment above the rule.

Reject turns down a proposal, and the subject goes back to waiting for a
decision.

### Change {#change}

`customers.notes` is free text. The survey proposed `scrub` for the emails
and phone numbers it found in the sample. Before you accept, try it:
**Try on sample**, in the assistant panel, applies the rule to sampled
values and reports what is left, as counts. Here the judge's verdict says
the notes also name people, which the patterns can't see. So change the
rule: choose `scrub` in the grid, add `person`, and save. A change is
proposed and accepted in one step, and it supersedes the decision before
it.

![The handling grid for customers.notes while it is being changed: scrub selected, with email, phone_number and person ticked, and a field for an optional reason](../assets/refine/column-change.png)

A column with no decision at all, such as one the survey found nothing in,
takes a choice the same way.

### Values that stay real {#keep-real}

Some columns look personal and aren't, and some hold personal-looking
values you keep on purpose. Three choices keep real values, and each says
why:

- **`false_alarm`**: the finding was wrong. `products.name` was flagged
  because its name, `name`, suggests a person's name. When the PII scan's
  detectors found something, the rendered spec also tells the scan to
  accept it.
- **`keep_real`**: the values are real and safe to keep, such as a column
  of notes your own staff write. It changes nothing the scan accepts.
- **`public_data`**: the values are personal data in form, but public.
  `vendors.contact_phone` holds the office numbers of the businesses that
  sell through the shop, which every product page shows. This choice needs
  a reason, and the session refuses it without one. The rendered spec
  carries the reason as a comment, and tells the PII scan to accept the
  kinds of finding the column's evidence showed.

![The handling grid for vendors.contact_phone with public_data selected and its reason being typed: "Office numbers of the businesses we list, shown on every product page."](../assets/refine/column-public-data.png)

### Fixed values and JSON paths {#fixed-and-paths}

`events.ip_address` holds visitors' IP addresses. Nothing in a copy needs
them, so give it `fixed` with the value `0.0.0.0`. Every row gets that
value, and the plan checks that the column can store it.

`events.payload` is JSON. The survey found the paths inside it, and Schema
shows them under the column, such as `$.user.email` and `$.user.ip`. Each
path takes a handling of its own, the same way a column does, and the
rendered spec writes them as one `paths` rule for the column.

### Confirm {#confirm}

A survey started from hand-written specs shows their settings as
**adopted**. They count as accepted, since the specs' owner chose them, but
nobody has looked at them in a session. **Confirm** says "this looks
right", with no reason needed, and the row becomes accepted.

### Undo {#undo}

Every change you make in the session can be undone, newest first. The
Changes drawer shows your changes in this session, each with what it
replaced. **Undo** puts back what was there before:

- an accept or a change brings back the decision it replaced, or leaves the
  subject unresolved if nothing was there;
- a reject returns the decision to proposed;
- a confirmation returns the decision to adopted;
- a change to a size, a pattern, a source or a code base is reversed.

A change can't be undone once a later change touches the same subject.
Undo that one first.

![The Changes drawer, newest first, each with what it replaced and an Undo button; one entry's button is off because a later change touched the same subject](../assets/refine/changes-undo.png)

Undo never removes anything from the survey's log. It writes new events
that put the old state back, so the history shows both the change and its
undoing.

### When someone else got there first {#conflicts}

Several people and agents can work on one survey at once. If someone
changes a subject after your page showed it, the session refuses your
change. The page reads the subject again, shows what changed, and keeps
what you typed. Read the change, then decide again.

## 7. Ask the assistant {#assistant}

The details of a column, table, size, pattern or hook have an assistant
panel: buttons that ask the session something about the subject in view.
The session answers inside the boundary, for you, and the answer appears
beside the subject.

| Where | Button | What you get |
|---|---|---|
| Column, JSON path | Propose a handling | The judge's verdict, then a proposed handling with its reasoning |
| Column, JSON path | Show synthetic values | Several values the judge invents in the shape of the real ones |
| Column, JSON path | Try on sample | What the handling you are editing does to sampled values, before you save it |
| Column, table | How does the code use it? | The places each code base uses the subject, by file |
| Size | Estimate this size | Rows for each seed, and the total |
| Size | Find large tables with no seed | The largest kept tables that no seed cuts |
| Table patterns | Suggest patterns for dead tables | `exclude` patterns for groups of unused tables |
| Hook | Explain this hook | What the hook's SQL does, in plain words |

![The assistant panel for customers.notes after Show synthetic values: invented notes in the same shape as the real ones, each beside its shape](../assets/refine/assistant-synthetic-values.png)

A button shows a spinner while it runs. You can move on and come back: the
answer appears when it is ready. Every answer is recorded in the survey as
facts and proposals, just as an agent's would be, so the people and agents
who come after you see it too.

The assistant also takes questions in plain words, such as "show me an
example of what this column holds" or "fake these the same way as
`customers.email`". It turns each one into the same inquiries and
proposals, acting as you.

![The assistant panel for customers.notes after Try on sample with the scrub rule: values tried, failures, and PII scan findings left, all as counts](../assets/refine/assistant-try-on-sample.png)

## 8. Preview the rows {#preview}

Deciding a table's rules is easier with whole rows in front of you. A
table's details have a row preview: rows sampled from the source, with
rules applied, in a grid. Two switches choose what it shows:

- **Values**: Synthetic or Real. Synthetic is the default.
- **Rules**: With no masking, As the spec stands, or With proposals
  accepted.

In Synthetic, every value that would be real, because its column keeps real
values or has no rule yet, is replaced by an invented value of the same
shape, shown in italic. Values a rule produces, such as fakes, hashes,
nulls and fixed values, are shown as the rule produced them. So the
preview shows what each rule does without showing anything real.

![The row preview for customers in Synthetic, With proposals accepted: a grid with a fixed header and row numbers, each header showing its column's rule, invented values in italic and faked values in plain text](../assets/refine/preview-synthetic.png)

Each cell shows one line, cut with an ellipsis. Long text shows its size,
JSON shows its number of keys and the first few, and null shows as `∅
null`. Click a cell, or press Enter on it, to open the inspector beside the
grid with the whole value: JSON as a tree, text with its length, and, for a
value a proposal changes, the value before and after. Arrow keys move
between cells and Escape closes the inspector. **Only columns that change**
hides the columns the rules leave alone, and **More rows** fetches five
more.

![The row preview for events with the inspector open on a payload cell: the JSON document as a tree, with the value before and after the proposed paths rule](../assets/refine/preview-inspector.png)

### Real values {#real-values}

Sometimes a synthetic value can't settle a question, such as whether a
notes column really holds names. Real values in a browser are an exception
to the rule that people outside the boundary never see real data. So the
Real switch is available only when all of these hold:

- the session was started with `--allow-real-preview`;
- you are the session's owner;
- you have affirmed, the first time in the session, that your browser and
  its machine count as inside the privacy boundary for this data, and that
  you are responsible for what leaks through screen sharing, screenshots,
  caches, extensions or an unlocked machine.

![The dialog that appears the first time the owner switches the preview to Real, asking them to affirm that the browser counts as inside the privacy boundary](../assets/refine/preview-real-consent.png)

The session tells the browser not to cache real rows, and the page keeps
them only in memory and drops them when the switch goes back to Synthetic.
Each real preview writes an event to the survey that records the table,
the rule mode and the number of rows, never the values. Without the
option, the switch isn't shown and the session refuses real previews.

## 9. Choose the sizes {#sizes}

The survey made one size that copies every table whole, `all`, and one
size per time window, such as `7d`, which keeps the rows of each table
written in the last seven days. These show how big a copy is at each
window. It also asked which sizes the pipeline needs and who uses each.

![The Sizes tab: all, 7d, 30d, 90d and 365d, each with the size it extends, its seeds and their estimated rows, and the answer of Estimate this size for 7d](../assets/refine/sizes-tab.png)

The Sizes tab lists each size, the size it extends, what happens to tables
no seed selects, and its seeds with their conditions and estimated rows.
You can add, duplicate and remove sizes, though a size that another
extends can't be removed. The window setting rewrites the interval of
every seed of a size at once, so `7d` can become a 14-day copy in one step.
**Estimate this size** counts each seed's rows, and **Find large tables
with no seed** lists the big tables a size copies whole.

Keep the sizes people will use, such as `7d` for developers and `30d` for
QA, remove the rest, and answer the survey's question. A realistic size
often seeds a few root tables, such as `customers`, and follows references
down from them, rather than cutting every table on its own clock.
[Subsetting](../subsetting.md) explains how. The references a size follows,
under `subset.follow`, are written by hand in the spec file, and the survey
keeps them as they are.

## 10. Sources and hooks {#sources-and-hooks}

The Sources tab shows each source's engine and server version, the image
its working database runs, its schemas, character set and case
sensitivity, and when its catalog was last read. It names the source's
connection variable, such as `SHOP_DSN`, and never shows its value. A
source whose variable isn't set on the session's machine says so, with your
restart steps from `--restart-help`, or else "set the variable and restart
the server".

![The Sources tab for the shop's one source: PostgreSQL 18.4, its schema and character set, the connection variable SHOP_DSN, and when its catalog was read](../assets/refine/sources-tab.png)

The Hooks tab lists the scripts the specs run during a build, by stage, in
the order they run. A survey written from scratch has none, but
hand-written specs often do. For each hook, the session reads its SQL and
says whether the columns it writes match the ones it declares under
`rewrites`, names any it writes undeclared, or says it couldn't analyze the
SQL, in which case the judge model reads it and its answer is only a
suggestion. A column a hook rewrites shows "rewritten by hook N" in Schema
and counts as handled.

A hook statement that sets one column to a constant, such as `UPDATE
events SET ip_address = '0.0.0.0'`, is really a rule. The session proposes
the rule, `fixed` without a condition or `expression` with one, and
accepting it adds the rule and takes the statement out of the hook, in one
change you can undo.

![The Hooks tab with one after_transform hook: its SQL, its check result "writes undeclared columns" naming one column, and a proposal to turn one of its statements into a fixed rule](../assets/refine/hooks-tab.png)

## 11. Bring in an agent {#agents}

You don't have to work alone. A coding agent can read the survey, ask the
source questions, and propose decisions with its reasons, while you accept
or reject them in the web view. The owner gives the agent a token of its
own, and the agent drives the session through the MCP server,
`datadouble refine mcp`. Agents propose and people decide, so whatever an
agent proposes waits for you. While an agent works on a subject, the web
view shows its claim, so you know a proposal may be coming.
[Agents and MCP](refine.md#mcp) shows how to set it up, and the
`datadouble-refine` [agent skill](agent-skills.md) teaches an agent the
loop.

## 12. Pull the survey and the specs {#pull}

The survey's state directory sits on the machine inside the boundary. Its
home is your repository, beside the specs. `datadouble refine pull` fetches
it from the session and renders every spec into your checkout. Run it
where your checkout is, with your token:

```console
$ export DATADOUBLE_REFINE_TOKEN=ddr_5f0c2a9e41b7d368_...
$ datadouble refine pull --url http://127.0.0.1:8750 --to specs
pulled the shop survey at event 2240 into specs/shop.survey
wrote specs/shop-all.yml
wrote specs/shop-7d.yml
wrote specs/shop-30d.yml
```

A session serving a self-signed certificate needs `--fingerprint` too, with
the fingerprint it printed when it started. The pull checks the survey's
hash chain, writes it as `specs/shop.survey/`, and renders each spec into
its file, keeping every line the survey doesn't own. Review the diff and
commit both:

```console
$ git add specs && git commit -m "shop: review the survey's columns"
```

The state directory is the only copy of everything since the last pull, so
pull after each batch of decisions and before a break. A pull changes
nothing in the session. When the work is done, close the session with its
last pull:

```console
$ datadouble refine pull --url http://127.0.0.1:8750 --to specs \
    --close "Reviewed every column and chose the 7d and 30d sizes."
```

Next time, start a new session from the committed survey, on the machine
inside the boundary
([moving a survey in and out](refine.md#open-pull)):

```console
$ datadouble refine open --survey specs/shop.survey --state surveys/shop \
    --spec specs/shop-all.yml
```

## 13. Build the image {#build}

The specs are now ordinary specs, and the build reads them, never the
survey. On a machine inside the boundary, record each size's catalog lock,
check its plan, and run the build:

```console
$ datadouble lock --spec specs/shop-7d.yml
$ datadouble plan --spec specs/shop-7d.yml
$ datadouble run plan,extract,load,transform,package,verify,store --spec specs/shop-7d.yml
```

`plan` fails when the source no longer matches the spec and its lock, and
`verify` fails an image in which the PII scan still finds personal data.
Either sends you back to the refine session: open it, decide what is missing, pull
and build again. The [quickstart](quickstart.md) explains each command and
follows the image the rest of the way, through `promote` to copies a
developer can use, and [CI/CD libraries](ci-cd-libraries.md) turns the
commands into jobs.

When the schema changes later, `datadouble lock` names the new tables and
columns, and strict mode won't copy them until someone decides about them.
Open the survey again, decide the new subjects the same way, and pull.
