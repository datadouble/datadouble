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
  Surveys support MySQL, PostgreSQL and Salesforce sources.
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
```

The survey profiled every table with small, read-only queries: its size,
its newest rows, and a sample of its values, which the PII detectors and
the judge model read. It recorded what it found as facts in the survey,
which holds counts and kinds, never values. From those facts it decided
what the evidence supports: an `exclude` for `orders_backup_2023`, which
looks like a backup, fakes for `customers.name` and `customers.email`,
and so on. What it couldn't decide became questions,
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
files as a decision adopted from the spec, which the web view shows as
**From spec**. It then runs a judge pass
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
refer to them by name. The page keeps no state of the survey's own: it
reads the survey from the session, and a change anyone makes shows up
within a moment. Every button calls the same API an agent calls, as you, so
your role applies to what the page does.

<figure markdown="span">
  ![The whole web view with eight numbered regions outlined: 1 the header, 2 the tabs, 3 the toolbar, 4 the tree, 5 a row's buttons, 6 the detail pane, 7 the assistant, 8 the Changes button](../assets/refine/regions.png)
  <figcaption>The eight regions of the page, numbered as in the table below. Here <code>customers.notes</code> is selected: its row in the tree (4) is highlighted, and the detail pane (6) shows its facts and handling.</figcaption>
</figure>

| # | Region | What it shows | What you do there |
|---|---|---|---|
| 1 | [Header](#header) | The pipeline, whether the page is live, when the session opened and was last pulled | Open Access, sign out |
| 2 | [Tabs](#tabs) | Schema, Sources, Sizes, Table patterns, Code and Hooks, each with a count of what waits for a person | Switch between kinds of subject |
| 3 | [Toolbar](#toolbar) | The name filter, a toggle per status with how many rows the filters let through, and a "changed since" choice | Narrow the tree |
| 4 | [Tree](#tree) | One row per database, schema, table, column and JSON path: what a build does with it, and who said so | Pick a subject |
| 5 | [Row buttons](#row-buttons) | Icon buttons on each row | Confirm, accept, reject, answer, ask the judge, change |
| 6 | [Detail pane](#detail) | The selected subject's facts, handling, questions, decisions and history | Decide |
| 7 | [Assistant](#assistant-panel) | Buttons and a box that ask the judge model about the subject | Get a proposal, synthetic values, code uses |
| 8 | [Changes](#changes-drawer) | A button with the number of changes you can still undo, which opens the Changes drawer | Undo |

### Header {#header}

The header names the pipeline and says whether the page is live, when the
session opened and by whom, and when the survey was last pulled. While a
[judge pass](refine.md#judge-pass) runs, it shows how far the pass has got.
On the right are **Access**, which opens a drawer of claims, budgets, roles
granted within parts of the survey, agents' grants, locks and policies,
**Changes**, your name and role, and **Sign out**.

### Tabs {#tabs}

There is a tab for each kind of thing the survey decides. **Code** and
**Hooks** appear when the session has code bases or the specs have hooks.

| Tab | What it holds | Its count |
|---|---|---|
| Schema | Databases, schemas, tables, columns and JSON paths | Rows whose status waits for a person |
| Sources | Each source and the names of its connection variables, never their values | Sources with a variable that isn't set |
| Sizes | Each size of copy, what it extends, its window and its seeds | Sizes with a proposal, a stale decision, a question or an unreviewed acceptance |
| Table patterns | Globs such as `tmp_*` that exclude tables or copy them without rows | The same, for patterns |
| Code | The code bases that use the source, and what their code reads | Code bases waiting for a person, plus excluded tables some code uses |
| Hooks | The scripts the specs run during a build. Read-only | Hooks that write undeclared columns, or whose statements could be rules |

A tab's tooltip says what its count means there. The rest of this section
describes the Schema tab, where most of the work happens. Sections 5 to 10
cover the other tabs.

### Toolbar and statuses {#toolbar}

Every table, column and JSON path has exactly one **status**, shown as a
colored stripe, an icon and a word, so color is never the only sign of it.
When more than one applies, the first in this list wins:

| Status | Icon | Means |
|---|---|---|
| Question | ? | A question about it is open. |
| Stale | ⟳ | An accepted decision rests on a fact or decision that has changed. |
| Proposed | ◐ | A proposal waits for a person. |
| Unresolved | ⨯ | The session counts it unresolved for a reason none of the statuses above names. |
| Unreviewed | ◇ | Only the survey, the session or an agent accepted its decision, or nobody decided and the row says what a build does instead. |
| Accepted | ✓ | A person decided it, or a policy a person accepted did. |
| From spec | ≡ | Its decision came from a hand-written spec, and nobody has confirmed it yet. |
| Excluded | ⊘ | It, or its table, is excluded, so no build copies it. Whatever waits there counts here. |

An excluded table, and everything in it, is Excluded whatever else is
open there, so unchecking Excluded hides it. Its questions and proposals
stay open, and its rows and details still show them.

The first five wait for a person, and their toggles are on by default.
The toolbar has a toggle per status.

The name filter at the left narrows the tree: a plain word matches anywhere
in a name, and a glob such as `customers.*` or `*email*` matches as a
table pattern does. The choice under it keeps only what changed since the
session opened or since the last pull.

Each toggle's count is how many rows with that status the name filter and
the "changed since" choice let through, so it says what the tree would show
with that toggle on. With no filter, the five waiting counts add up to the
Schema tab's count. The tab's count ignores the filters. Accepted, From spec
and Excluded rows need nobody, so the tab leaves them out.

<figure markdown="span">
  ![The toolbar with the name filter set to customers.* and the Question, Stale, Proposed, Unresolved and Unreviewed toggles on, above the customers rows, each with a colored stripe](../assets/refine/schema-filters.png)
  <figcaption>The name filter <code>customers.*</code> and the five status toggles that wait for a person. The counts follow the filter: one question, two proposals and three unreviewed rows among the <code>customers</code> rows. Each row's stripe has its status's color.</figcaption>
</figure>

The address keeps the tab, the subject in view and the filters, such as
`#tab=schema&show=unresolved,proposed&s=shop.public.customers.email`, so
sending someone the address sends them the same view. It never holds a
token.

### Tree {#tree}

Each row in the tree says one thing: what a build will do with its
subject, then who said so. `fake: email · survey` is a rule the survey
chose, `keep · ana` a table a person kept, `exclude · pattern tmp_*` a
table a pattern excludes, and `keep real · default` a column nobody
decided, whose real values a build copies. An arrow appears only when an
open proposal would change what happens, as in `keep → exclude`. A closed
table shows how many rows of each waiting status are below it, such as
`◇ 4`; its question count says the questions are on its columns, as
`? 1 in columns`. A row with an open question shows a `?` pill of its own,
open or closed.

A subject nobody decided blocks nothing, since a build already keeps a
table with no disposition and copies a column with no handling as it is.
When the judge read such a column as something personal, its row says
what the judge read, such as `keep real · judge read free text`, in the
warning color, so a column that may hold personal data never looks
settled.

### Row buttons {#row-buttons}

Each row's buttons do the common things without opening it:

- ✓ confirms what the row says, or accepts the proposal its arrow shows;
- ✕ rejects the newest proposal;
- **? Answer** answers a question, and carries the same `?` as the row's pill;
- ✦ asks the judge to propose a handling, on a column with none;
- ✎ changes it.

A row shows only the buttons your role there allows. Anyone signed in may
ask, answer and propose, so for a contributor ✎ proposes a change instead
of making it. Only someone who decides there, a decider or an owner,
confirms, accepts and rejects.

A database, schema or table row with proposals or unreviewed decisions
inside it also has ✓…, **Accept…**. It previews a batch over everything
inside the row that the tree shows, with its name filter, status toggles
and "changed since" filter, which the dialog names: how many proposals it would
accept and how many unreviewed decisions it would confirm, counted by kind,
how many of them keep real values, and what it skips, such as a column
with an open question. Tick either side or both, add a reason if you like,
and accept; a whole database asks you to type its name first. The batch is
one entry in Changes, and its Undo takes all of it back. [Accepting what
waits in bulk](refine.md#batch) has the details.

### Detail pane {#detail}

Clicking a row opens its subject in the detail pane, under the path to it:
the database, the schema and the table, and first the source when the spec
has more than one. The pane shows the subject's facts as chips, its
handling or disposition with the actions your role allows, its questions,
every decision with its reasoning and evidence, and its history, every
event about it in order. Evidence and history say what each fact or event
was in plain words, such as "judge read it as email, 0.99" or "profile:
240 sampled, 0 null". Their numbers, which the API and the event log use,
show only when you hover over the dotted underline. A banner says when
someone has claimed the subject, so a proposal may be coming, and when a
lock holds it. [Decide the columns](#columns) walks through the pane.

<figure markdown="span">
  ![The bottom of the detail pane for customers.email with All decisions and History open: the accepted fake email decision with its reasoning, then seven events in plain words, such as survey recorded "profile: 240 sampled, 0 null", survey recorded "judge read it as email, 0.99", survey proposed fake: email, and ana recorded a code use in app/store.py](../assets/refine/column-history.png)
  <figcaption>The history of <code>customers.email</code>, oldest first: what the survey found, the rule it proposed and accepted on its own finding, and the code use a person recorded. Hover over an underlined entry for its number.</figcaption>
</figure>

### Assistant {#assistant-panel}

The assistant, beside the detail pane, has buttons that ask the judge
model about the subject in view, and a box that takes a request in plain
words. [Ask the assistant](#assistant) covers both.

### Changes {#changes-drawer}

**Changes** opens a drawer of every change you made in the session,
newest first, with **Undo** on each one that can still be undone, or why
not. After each change, a message at the bottom of the page says what it
did, with its own **Undo**. [Undo](#undo) shows it at work.

### Where to start {#order}

A good order to work in is tables first, then columns, then sizes. A table
you exclude has no columns to decide, and sizes are easier to judge once
you know which tables a copy holds. Nothing enforces the order. Leave the
five waiting toggles on and work down the tree until the Schema tab's
count is zero.

## 5. Decide the tables {#tables}

Each table has a **disposition**: keep it, copy its structure without its
rows (`structure_only`), or exclude it. The survey excluded the tables that
look like clutter, such as `orders_backup_2023`, and asked about the tables
nothing has written to for a year. Every other table reads `keep ·
default`: a build keeps it until someone decides otherwise.

Select a table to see its facts, such as its row count, size and newest
write, and its disposition. **Confirm** makes `keep` your decision, and
**Change** picks another disposition.

### Table patterns {#patterns}

Clutter often follows a naming habit, such as `tmp_` for leftovers from
imports. A **table pattern** decides every table its glob matches, now and
later, so a new `tmp_` table never needs a decision of its own. In the
Table patterns tab, add `tmp_*` with the disposition `exclude`. As you type,
the tab lists the tables the glob would match, exactly as a build matches
them, and warns about any table a spec keeps by name.

<figure markdown="span">
  ![The Table patterns tab after typing tmp_* with the disposition exclude: the matching table tmp_import_0412 listed under the field with its newest write](../assets/refine/table-patterns.png)
  <figcaption>Typing <code>tmp_*</code> lists the tables it would exclude before you save it. Check the list for a table you meant to keep.</figcaption>
</figure>

A pattern can't take out a table a person kept with its rows. The session
refuses such a pattern and names the kept tables it matches, shown under
the glob, and it refuses keeping a table a pattern covers, naming the
pattern. Narrow the pattern or change those decisions first. Removing a
pattern asks a question on each table it covered that has no disposition
of its own, so none is left undecided.

The tab's **Suggest patterns for dead tables** looks for groups of tables
with no write in a number of days and no use in any code base, and offers
to propose a pattern for each.

### What the code uses {#code}

The best evidence that a table is needed is code that reads it. In the
Code tab, an owner adds the application's code base by its git URL or by a
directory on the session's server, with a branch, tag or commit, and the
paths to scan. A private repository needs a token: give the name of the
server variable that holds it, never the token. The session scans the
code, pins the code base to the commit it scanned, and records each place
the code uses a table or column as a fact on it.

<figure markdown="span">
  ![The Code tab with one code base: its location, pinned commit, paths and uses, and below it the coverage lists](../assets/refine/code-tab.png)
  <figcaption>The coverage under the code base is the part to read: kept tables no code reads, and excluded tables some code does.</figcaption>
</figure>

Each table in the coverage opens in the Schema tab. Code can prove a table
is used. It can't prove a table is unused, since another program may read
the same database, so treat the first list as candidates and check them
with the people who own the tables. **Rescan** reads the code base again at
its ref's newest commit. Adding or removing a code base is a change the
owner can undo like any other; a rescan isn't.

## 6. Decide the columns {#columns}

Every column of a kept table has a **handling**: an anonymization rule, or
a decision that its real values stay. Select a column to see it in the
detail pane.

<figure markdown="span">
  ![The detail pane for customers.email: facts as chips across the top, the Handling section with the survey's fake email rule and a Confirm button, the handling cards with Fake outlined as suggested, the faker settings and an optional reason, and the assistant on the right](../assets/refine/column-detail.png)
  <figcaption>Facts first: 240 sampled, 240 distinct, the judge's verdict <code>email 0.99</code>, and one use in the code. Under Handling, the survey's <code>fake: email</code> is Unreviewed, with Confirm to make it yours. The card the judge suggests is outlined.</figcaption>
</figure>

The **facts** at the top are what the survey and later inquiries found, as
chips: the column's type, how many values were sampled and how many were
null or distinct, the judge model's verdict with its confidence and how
many calls agreed, and where code uses it. Below them, **Handling** says
what a build does now and who decided it, with the actions your role
allows. The handling form has the ten methods as cards, the settings of
the one picked, and a reason, which is optional for every method but
`public_data`. The card the judge's verdict suggests is outlined.

### Confirm {#confirm}

`customers.email` has the survey's `fake: email`, unreviewed. The facts
agree, so press **Confirm**. The decision is now yours, the row's status
becomes Accepted, and the line the spec renders loses its "unreviewed"
note. You can give a reason; the survey keeps it with the decision, and
rendering writes it as the comment above the rule.

A column the judge found nothing personal in, which nobody decided, reads
as Unreviewed with what a build does with it. **Confirm** there records a
`keep_real` as your own decision.

<figure markdown="span">
  ![The Handling section of the JSON path events.payload:$.action: Unreviewed, "Kept real: the judge found nothing personal", with Confirm and Change buttons](../assets/refine/column-kept.png)
  <figcaption>The sentence says what a build does now. Confirm makes it your decision; Change picks something else.</figcaption>
</figure>

A decision adopted from a hand-written spec shows as From spec, with
**Looks right** to confirm it. A proposal has **Accept** and **Reject**.
Rejecting needs a reason, which the proposer reads.

### Change {#change}

To change a decision, press **Change** and pick another card. A column
with no handling yet, where the judge read something personal, opens with
the form already showing: nothing is picked, and the card the verdict
suggests is outlined.

`customers.notes` is such a column. The judge read it as free text, and
the survey left it without a rule, so it is still kept real. Pick
**Scrub**, the suggested card. Its Find list comes with `email` and
`phone_number` ticked. Tick
`person` too, since staff notes name people, which only the span model
finds. Give a reason if you like, and press **Save handling**. A change is
proposed, accepted and put in place of any old decision in one step.

<figure markdown="span">
  ![An animation of the handling form for customers.notes, step by step: the form opens with nothing picked and Scrub outlined as suggested; Scrub is picked and its Find list shows email and phone number ticked; person is ticked; the reason "It names people." is typed](../assets/refine/column-change.gif)
  <figcaption>Each step of the change. Watch the Find list: <code>person</code> is ticked last, which makes the build run the span model over the column. Save handling then decides it.</figcaption>
</figure>

Before you save, **Try on sample**, under the form, runs the rule you are
filling in on sampled values and reports what it did, as counts
([ask the assistant](#assistant)). A column with no handling at all takes a
choice the same way. A contributor sees **Propose** in place of Save: what
they pick goes to a decider as a proposal.

### Values that stay real {#keep-real}

Some columns look personal and aren't, and some hold personal-looking
values you keep on purpose. Three choices keep real values, and each says
why:

- **False alarm**: the finding was wrong. `products.name` was flagged
  because its name, `name`, suggests a person's name. When the PII scan's
  detectors found something, the rendered spec also tells the scan to
  accept it.
- **Keep real**: the values are real and safe to keep, such as a column of
  notes your own staff write. It changes nothing the scan accepts.
- **Public data**: the values are personal data in form, but public.
  `vendors.contact_phone` holds the office numbers of the businesses that
  sell through the shop, which every product page shows. The decision's
  reason is required: it says why the values are public. The rendered spec
  carries it as a comment beside the column, and tells the PII scan to
  accept the kinds of finding the column's evidence showed.

<figure markdown="span">
  ![The handling form for vendors.contact_phone with the Public data card chosen and the required Reason box filled in: "Office numbers of the businesses we list, shown on every product page."](../assets/refine/column-public-data.png)
  <figcaption>Public data takes a reason, marked required. The reason ends up in the spec, so write it for the next reader of the spec.</figcaption>
</figure>

### Fixed values and JSON paths {#fixed-and-paths}

`events.ip_address` holds visitors' IP addresses. Nothing in a copy needs
them, so pick **Fixed** with the value `0.0.0.0`. Every row gets that
value. `fixed` works on text, integer, decimal, float, boolean, date and
timestamp columns, and the plan checks that the value fits the column's
type before anything is copied
([one value in every row](../anonymization.md#fixed)).

`events.payload` is JSON. The survey found the paths inside it, and the
tree shows them under the column, such as `$.user.email` and `$.action`.
Each path takes a handling of its own, the same way a column does, and the
rendered spec writes them as one `paths` rule for the column.

### Policies {#policies}

Some reasons settle many columns at once. "Vendors' contact details stay
real, because we publish them" covers every contact column of `vendors`
today, and the next one someone adds. A **policy** states that once: a
statement, a selector over subject keys, column names and judge verdicts,
and the handling it decides. Only a person accepts one. Accepting it
decides every subject it selects that no person decided, and it goes on
deciding new subjects that come to match. The Access drawer lists each
policy with how many subjects it decides. A decision a policy made counts
as reviewed and names the policy, and replacing the policy flags every
decision it made for review. [Policies](refine.md#policies) has the
details.

### Undo {#undo}

Every change you make in the session can be undone, newest first. Open
**Changes** in the header to see them, each with what it replaced.
**Undo** puts back what was there before:

- a change brings back the decision it replaced, exactly as it was;
- an acceptance leaves the subject as it was before, without a decision;
- a rejection returns the decision to proposed;
- a confirmation is taken back.

A later change on the same subject blocks an undo until that change is
undone itself.

<figure markdown="span">
  ![An animation of the Changes drawer: the second change to products.description is undone first, which frees the Undo on the first change to it](../assets/refine/changes-undo.gif)
  <figcaption>The older change to <code>products.description</code> says why it can't be undone yet: who made the later change, and when. Undoing the newest change frees it.</figcaption>
</figure>

Undo never removes anything from the survey's log. It writes new events
that put the old state back, so the history shows both the change and its
undoing.

### When someone else got there first {#conflicts}

Several people and agents can work on one survey at once. If someone
changes a subject after your page showed it, the session refuses your
change. The page reads the subject again, shows what changed, and keeps
what you typed. Read the change, then decide again.

When two people or agents propose the same choice, the second doesn't make
a second proposal. It joins the open one as a supporter, with its own
reasoning, and the detail pane names who supports each proposal, so there
is still one proposal to decide.

## 7. Ask the assistant {#assistant}

The assistant asks the judge model inside the boundary about the subject
in view, through the same inquiries an agent asks, as you. What it sends
and gets back are names, counts, shapes, verdicts and made-up examples,
never a real value. Each request spends your budget, if the owner set one.

- **Propose a handling** asks the judge for a verdict on the column, then
  proposes the handling that verdict suggests, for a person to accept or
  reject. The proposal's **Why** says which model read the column as what
  kind and gives the judge's own one-sentence reason, then why that kind
  gets that handling. A verdict with no reason says instead how sure the
  judge was and how many of its calls agreed. The session drops a reason
  that contains any value the judge read. When the verdict suggests the
  current handling, it says so and proposes nothing.
- **Show synthetic values** asks the judge for a few invented examples of
  what the column holds, checked against the sampled values so none is too
  close to a real one, and marked as made up.
- **How does the code use it?** lists the places each code base reads or
  writes the column, scanning a code base first if it hasn't been.
- **Try on sample**, in the handling form, runs the rule you are filling in
  on the sample and says, as counts, how many values it changed, how many
  it failed on and why, and what the PII scan still finds in what it made.

<figure markdown="span">
  ![The Handling section for customers.notes after Propose a handling: the proposal scrub email, phone_number, person, address by ana, and under it the Why, which says the judge model read the column as free text, quotes its one-sentence reason, and says why free text gets a scrub](../assets/refine/column-why.png)
  <figcaption>The proposal's <b>Why</b> carries the judge's own sentence, "Staff notes that sometimes name people and contacts", then why free text gets a scrub. Read it before you accept.</figcaption>
</figure>

<figure markdown="span">
  ![The assistant for customers.notes after Show synthetic values: several invented notes, each marked as made up, with how many sampled values it was checked against](../assets/refine/assistant-synthetic-values.png)
  <figcaption>Invented notes in the shape of the real ones. Each says how many sampled values it was checked against, so you know none of them is a real note.</figcaption>
</figure>

<figure markdown="span">
  ![The handling form for customers.notes with Scrub picked and email and phone number ticked, and the assistant showing the trial's answer: changed 50 of 200, no errors, the PII scan finds nothing left](../assets/refine/assistant-try-on-sample.png)
  <figcaption>Try on sample with <code>scrub</code> for emails and phone numbers. Its answer appears in the assistant: the rule changed 50 of 200 sampled values, failed on none, and the PII scan finds nothing left in what it made.</figcaption>
</figure>

Every answer is recorded in the survey as facts and proposals, just as an
agent's would be, so the people and agents who come after you see it too.
The Sizes and Table patterns tabs have assistant buttons of their own,
covered in sections 5 and 9.

The box below the buttons takes a request in plain words, such as "fake
these the same way as `customers.email`". The session's judge model turns
it into a plan: what it understood, and the steps it would take, as the
same calls the buttons make. Nothing happens until you press **Do it**.
The page then sends each step as you and stops at the first one the
session refuses. The model reads the survey's names, decisions and facts
to plan, never a value.

## 8. Preview the rows {#preview}

Deciding a table's rules is easier with whole rows in front of you. A
table's details have a row preview: five rows sampled from the source by
the session, inside the boundary, with five more on each request. Two
switches choose what it shows:

- **Rules**: With no masking, As the spec stands, or With proposals
  accepted, which puts every open proposal on top of the accepted rules.
- **Values**: Synthetic, the default, or Real.

The rules run as a build runs them, so a preview shows what a copy of the
table would hold. The one exception is an `expression` rule, which runs in
the source's engine: its cells stay empty, and Try on sample shows what it
makes. In Synthetic, every value that would be real is a made-up value in
the same shape, in italic: an email is a fake email, a date a valid date,
and other text the same characters with each letter and digit replaced. A
value a rule makes, such as a fake, a hash or a null, shows as the rule
makes it.

<figure markdown="span">
  ![The row preview of customers with Values Synthetic and Rules With proposals accepted: a grid whose headers show each column's rule, stand-in values in italic and faked values in plain text](../assets/refine/preview-synthetic.png)
  <figcaption>Italic cells are stand-ins for values a build would copy as they are, such as <code>notes</code>, which has no rule. Plain cells are what a rule makes. Each header names its column's rule, and "(proposal)" marks a rule that is only proposed.</figcaption>
</figure>

The grid scrolls both ways with its header fixed, and a header's edge drags
to widen its column. **Only columns that change** hides the columns the
rules leave alone, and **Full width** gives the grid the whole page.
Clicking a cell, or pressing Enter on it, opens the inspector beside the
grid with the whole value: a JSON document as a tree, and a cell a rule
changes with its value before and after. The arrow keys move between cells
and Escape closes the inspector.

<figure markdown="span">
  ![The row preview of events with the inspector open on a payload cell: the JSON document as a tree before and after the proposed paths rule on $.user.email and $.user.ip](../assets/refine/preview-inspector.png)
  <figcaption>The inspector on one <code>payload</code> document. Compare the two trees: the proposed rule fakes <code>$.user.email</code> and leaves <code>action</code> as it was.</figcaption>
</figure>

### Real values {#real-values}

Sometimes a synthetic value can't settle a question, such as whether a
notes column really holds names. Real values in a browser are an exception
to the rule that people outside the boundary never see real data. So the
Real switch works only when all of these hold:

- the session was started with `--allow-real-preview`, or else the page
  shows no Real switch and the session refuses a real preview;
- you are the session's owner, never a contributor or an agent;
- you have affirmed, the first time each time the page loads, that your
  browser and its machine count as inside the privacy boundary for this
  data, and that you answer for leaks through screen sharing, screenshots,
  caches, browser extensions or an unlocked machine.

<figure markdown="span">
  ![An animation of switching the customers preview to Real: a dialog asks the owner to affirm that the browser is inside the privacy boundary, and after they do, the real rows appear under a red bar](../assets/refine/preview-real-consent.gif)
  <figcaption>Switching to Real asks for your affirmation first. While real values show, the red bar above the grid says so. The rows here are the demo's invented data.</figcaption>
</figure>

The session tells the browser and any proxy not to keep a real response,
and the page holds real rows in memory only and drops them when the switch
goes back to Synthetic. Each real preview writes a `preview.viewed` event
to the survey: the table, the rules and how many rows, never a value. So
the committed survey records who saw which table's real rows, and when.

## 9. Choose the sizes {#sizes}

The survey wrote one size, `all`, which copies every table whole. A copy
people build every day is usually smaller: the recent rows of one table
that most others hang off, the **core table**, and every row that belongs to
them. The survey ranked the tables by how many rows descend from each
through their references, found `customers` as the shop's core table, and
proposed sizes seeded from it. It accepted none, and asked you which to
keep. [Sizes](survey.md#sizes) explains how it ranks and what each proposal
copies.

<figure markdown="span">
  ![The Sizes tab's Core tables card: customers ranked as the core table, the way that seeds it on its own time column with the edges it follows down, and one row per window with its estimate, the 30-day size proposed with an Accept button](../assets/refine/sizes-tab.png)
  <figcaption>The core table and the first way to seed from it, with an estimate per window. The survey proposed <code>customers-30d</code>; the other windows are one click away.</figcaption>
</figure>

The Core tables card at the top of the Sizes tab lists each ranked table:
the core tables first, then other candidates, then lookups, small tables
many others refer to, which every size copies whole. Under each core table are its
two ways to seed a size:

- Seed the core table on its own time column, such as `customers` by
  `created_at`.
- Seed its busiest child by time, such as `orders` by `created_at`, and
  follow the core table's edges down from the customers those orders
  belong to.

Each way shows the `subset.follow.down` edges it follows, and one row per
window that profiling counted, with the rows of the core table it selects
and the rows and bytes of the whole copy. **Accept** accepts the size the
survey proposed. **Add** adds the size at another window as it stands, and
a number of days with **days instead** adds it at a window the survey
didn't count. A candidate that isn't a core table has the same buttons, so
picking another core table is one click too.

The estimates use each table's time column. The survey picked it, and the
table's detail pane shows which column and why: indexed, named like a time,
and its newest value. When the pick is wrong, change it in the pane's Time
column card. The ways to seed and their conditions use the new column from
then on. Its estimates drop until a new survey counts them, since profiling
counted the old column.

The table below the card lists every size with what it extends, its window
and its seed tables. Editing a size changes its seeds' conditions, and the
window box rewrites every seed's window at once, so `customers-30d` can
become a 14-day copy in one step. The edges a size follows show under its
seeds and are kept as they are. A size another size extends can't be
removed until that one changes. **Estimate this size** counts each seed
table's rows under its condition, and **Find large tables with no seed**
lists the kept tables a size copies whole, largest first. Both read the
seeds as the size's spec file merges them, its own over those of the sizes
it extends.

Keep the sizes people will use, such as `customers-30d` for developers and
`all` for QA, and answer the survey's question.
[Subsetting](../subsetting.md) explains seeds and edges in full. Edges
written by hand under `subset.follow` stay in the spec file as they are.

## 10. Sources and hooks {#sources-and-hooks}

The Sources tab lists each source with the names of its connection
variables, such as `SHOP_DSN`, and whether each is set on the session's
server, never a value. When one isn't, the tab says how to restart the
session with it set: your deployment's own steps from `--restart-help`, or
the general ones.

<figure markdown="span">
  ![The Sources tab: the source app with its connection variable SHOP_DSN marked set, and a note that sources come from the spec the session started with](../assets/refine/sources-tab.png)
  <figcaption><code>SHOP_DSN</code> appears by name and is marked set. Its value never reaches the page.</figcaption>
</figure>

The Hooks tab lists the specs' hooks in the order a build runs them,
read-only: each one's SQL, the columns it says it rewrites under
`rewrites`, and whether a SQL parser found it writes exactly those. A
survey written from scratch has none, but hand-written specs often do. A
column a hook rewrites shows as handled by the hook in Schema. Edit hooks
in the spec.

A hook statement that sets one column to a constant, such as `UPDATE
events SET ip_address = '0.0.0.0'`, is really a rule. The session proposes
the rule, and accepting it adds the rule and takes the statement out of the
hook, in one change you can undo.

<figure markdown="span">
  ![The Hooks tab with one after_transform hook: its SQL, its check naming the undeclared column ip_address, and the proposal to turn its constant update into a fixed rule](../assets/refine/hooks-tab.png)
  <figcaption>The check in red names <code>events.ip_address</code>, which the hook writes but doesn't declare in <code>rewrites</code>. Each constant <code>UPDATE</code> is marked "could be a rule", ready to become a <code>fixed</code> rule.</figcaption>
</figure>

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
wrote specs/shop-customers-30d.yml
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
    --close "Reviewed every column and chose the customers-30d size."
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
$ datadouble lock --spec specs/shop-customers-30d.yml
$ datadouble plan --spec specs/shop-customers-30d.yml
$ datadouble run plan,extract,load,transform,package,verify,store --spec specs/shop-customers-30d.yml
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
