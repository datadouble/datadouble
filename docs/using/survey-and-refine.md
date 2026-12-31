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
3. decide the tables, then the columns, with a preview of the rows (5 to 7);
4. choose the sizes, and check the sources and hooks (8 and 9);
5. bring in an agent, if you want one (10);
6. pull the survey and the specs into your repository, and build the image
   (11 and 12).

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
**From the settings file**. It then runs a judge pass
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

The web view shows a table at a time, with everything around it that helps
you decide. This section names each region of the page, so the rest of this
page can refer to them by name. The page keeps no state of the survey's own:
it reads the survey from the session, and a change anyone makes shows up
within a moment. Every button calls the same API an agent calls, as you, so
your role applies to what the page does.

<figure markdown="span">
  ![The whole web view with seven numbered regions outlined: 1 the areas, 2 the tree, 3 the path and tabs, 4 the table's rules, 5 the side panel, 6 the tools, 7 the status bar](../assets/refine/regions.png)
  <figcaption>The regions of the page, numbered as in the table below. The table <code>customers</code> is open and its column <code>notes</code> is selected, so the Review panel shows that column's card.</figcaption>
</figure>

| # | Region | What it shows |
|---|---|---|
| 1 | [Areas](#areas) | Schemas, where most of the work is, and the other areas, each with a count of what waits for a person |
| 2 | [Tree](#tree) | Every schema, table, column and JSON path, with what waits or what the copy will hold |
| 3 | Path and tabs | Where the open table is, and its three tabs: Rules, [Preview](#preview) and [Connections](#connections) |
| 4 | [Rules](#rules) | A row for each column: what the copy will hold, and who decided it |
| 5 | [Side panel](#panels) | One tool at a time for the table or column you selected |
| 6 | Tools | The buttons that open Review, Questions, History and Settings |
| 7 | Status bar | Whether the page is live, when the session opened, how far a [judge pass](refine.md#judge-pass) has got, and when the survey was last pulled, or that it changed since |

The page uses plainer words than the spec does. It says **Don't copy** for
`exclude`, **Clean text** for `scrub` and **the settings file** for the spec.
[The design page](../refine-ui.md#words) lists every word beside the spec's.

### Areas {#areas}

| Area | What it holds | Its count |
|---|---|---|
| Schemas | Databases, schemas, tables, columns and JSON paths | Those that wait for a person |
| Table patterns | Globs such as `tmp_*` that leave tables out or copy them empty | Patterns that wait |
| Sizes | Each size of copy, what it is built on, its window and where it starts | Sizes that wait, plus open questions about the whole survey |
| Sources | Each source and the names of its connection variables, never their values | Sources with a variable that isn't set |
| Hooks | The scripts the specs run during a build. Read-only | Hooks that write undeclared columns, or whose statements could be rules |
| Access | Claims, budgets, roles, agents' grants, locks and policies | None |
| My changes | Every change you made in this session | Those you can still undo |

**Hooks** appears when the specs have hooks. **Sign out** is behind your name at the bottom. The rest of this
section describes Schemas. Sections 5 to 9 cover the other areas.

### Tree and statuses {#tree}

The right side of a table's row says how many wait in it, counting the table
itself, its columns and their JSON paths, such as **7 to review**, or **Done**,
**Not copied** or **Public data**. The right side of a column's row says what
the copy will hold, such as **Fake** or **Real**. An arrow, as in **Real →
Fake**, shows what an open suggestion would change. A closed row counts what is
below it.

Every table, column and JSON path has exactly one **status**, shown as a word,
most with an icon. When more than one applies, the first in this list wins:

| Status | Means |
|---|---|
| Not copied | It, or its table, is left out of the copy. Whatever waits there counts here |
| Question | A question about it is open |
| Outdated | A decision rests on a fact or decision that has changed |
| Suggested | A suggestion waits for a person |
| Unresolved | The session counts it unresolved for a reason none of the statuses above names |
| Not reviewed | Only the survey, the session or an agent accepted its decision, or nobody decided it |
| Reviewed | A person decided it, a policy a person accepted did, a table pattern covers it, or a hook rewrites it |
| From the settings file | Its decision came from a hand-written spec, and nobody has confirmed it yet |

Question, Outdated, Suggested, Unresolved and Not reviewed wait for a person.
**To review** above the tree keeps those five, **Done** keeps the other three,
and **All** keeps everything. The funnel opens the eight statuses as tick
boxes, and **Changed since**, which keeps what changed since the session
opened or since the last pull.

<figure markdown="span">
  ![The tree's search box with customers.* in it, the To review choice on, and the funnel's list of eight statuses open with a count beside each](../assets/refine/tree-filters.png)
  <figcaption>The search <code>customers.*</code> with the funnel open. The counts follow the search: one question, two suggestions and three decisions nobody reviewed.</figcaption>
</figure>

The search box takes a plain word, which matches anywhere in a name, or a glob
such as `customers.*` or `*email*`. The count beside Schemas ignores the
search and the filters, so it is the work left.

The address keeps the area, the subject, the tab, the panel and the filters,
such as `#s=shop.public.customers.email&panel=review`. Send someone the address
and they see the same view. It never holds a token.

### Rules {#rules}

<figure markdown="span">
  ![The Rules tab of customers: a row for each column with its type, what the judge read, what the copy will hold, an example, who decided it and its status](../assets/refine/rules.png)
  <figcaption>The rules of <code>customers</code>. An example in italic is synthetic. <code>notes</code> is in the warning color, because it would be copied as it is although the judge read free text in it.</figcaption>
</figure>

A column nobody decided blocks nothing, since a build already copies it as it
is. When the judge read such a column as something personal, the row says so,
as in **Real, judge read free text**. So a column that may hold personal data
never looks settled.

Point at a row that waits, and its status gives way to buttons. The tick
accepts the suggestion, or confirms a decision nobody reviewed. The cross
rejects a suggestion, and asks for the reason. A column nobody
decided gets no tick when the judge read it as personal or never read it, so
nobody waves it through. The menu
under **In the copy** lists every method, and picking one opens the column's
settings with it chosen.

With the keyboard, `j` and `k` move between rows, `a` does what the tick does
and `r` what the cross does. Where a row has no tick, `a` opens its Settings or
Questions.

### Side panel {#panels}

- **Review** walks through what waits in the table, a card at a time. It opens
  by itself when you open a table where something waits, if the window is wide
  enough.
- **Questions** lists the open and answered questions, and asks new ones. When a
  question offers choices, pressing one decides the column and answers it.
- **History** lists everything that happened to the column or table.
- **Settings** changes what the copy holds.

What you may do there depends on your [role](refine.md#roles). Someone who
decides there accepts, rejects and saves. A contributor sees **Suggest** in
place of **Save**, and what they choose waits for someone who decides.

<figure markdown="span">
  ![The Review card for customers.email: what the copy holds now, an example, the reason under Why, and the buttons Change and Confirm](../assets/refine/review-card.png)
  <figcaption>The card for <code>customers.email</code>. <b>Why</b> says what the judge read and why that leads to this rule. Point at it for the judge's confidence.</figcaption>
</figure>

<figure markdown="span">
  ![The History panel for customers.email with scans and suggestions shown: the survey's decision, what the judge read and what profiling counted](../assets/refine/column-history.png)
  <figcaption>The history of <code>customers.email</code>, newest first. <b>Show scans and suggestions</b> adds what the survey and the judge did.</figcaption>
</figure>

### Connections {#connections}

The Connections tab draws the tables one reference away: those this table
refers to on the left, and those that refer to it on the right. It says which
rows a copy brings along. A solid line is a reference the database declares or
a person decided. A dashed line is one the survey worked out from the values.
Click a table to put it in the middle.

A session started from spec files knows the references the database declares
and those the specs add. An application often makes more, such as a Rails `belongs_to` with no
foreign key. The tab says when nobody has searched for those.

<figure markdown="span">
  ![Connections for orders: customers on the left, orders in the middle and order_items on the right, joined by lines between the columns](../assets/refine/connections.png)
  <figcaption><code>orders</code> refers to <code>customers</code>, and <code>order_items</code> refers to <code>orders</code>.</figcaption>
</figure>

### Where to start {#order}

A good order to work in is tables first, then columns, then sizes. A table
you leave out has no columns to decide, and sizes are easier to judge once
you know which tables a copy holds. Nothing enforces the order. Choose **To
review** and work down the tree until the count beside Schemas is gone.

## 5. Decide the tables {#tables}

Each table has a **disposition**: copy it with its rows (`keep`), copy it
empty (`structure_only`), or don't copy it (`exclude`). The survey left out the
tables that look like clutter, such as `orders_backup_2023`, and asked about
the tables nothing has written to for a year. A build copies every other table
with its rows until someone decides otherwise.

Press the table's name above the tabs, then **Settings**, to see its
disposition and change it. When other tables refer to the one you leave out,
the panel names the references: the copy fails unless the spec gives each a
[fallback](../excludes-and-strict-mode.md).

<figure markdown="span">
  ![The settings of the table vendors: Copy with rows, Copy empty or Don't copy, then Public data chosen for the whole table with the reason typed](../assets/refine/table-settings.png)
  <figcaption>One reason for a whole table. <code>vendors</code> holds the businesses that sell through the shop, which the site lists.</figcaption>
</figure>

**Personal data in this table** settles every column at once, when all of it
is public or none of it is personal. The page says how many columns that
decides and which it leaves alone, because a person or the spec already
decided them, and asks you to confirm. It is a [policy](#policies), so it also
decides columns added later.

### Table patterns {#patterns}

Clutter often follows a naming habit, such as `tmp_` for leftovers from
imports. A **table pattern** decides every table its glob matches, now and
later, so a new `tmp_` table never needs a decision of its own. In Table
patterns, type `tmp_*` and choose **Don't copy**. As you type, the page lists
the tables the glob would match, exactly as a build matches them, and warns
about any table a spec keeps by name.

<figure markdown="span">
  ![Table patterns with tmp_* typed under New pattern and Don't copy chosen: the matching table tmp_import_0412 is listed, under a warning that the settings file or a person keeps it by name](../assets/refine/table-patterns.png)
  <figcaption>Typing <code>tmp_*</code> lists the tables it would leave out before you add it, and warns about one that is kept by name.</figcaption>
</figure>

A pattern can't take out a table a person decided to keep. The session
refuses such a pattern and names the kept tables it matches, and it refuses
keeping a table a pattern covers, naming the pattern. Narrow the pattern or
change those decisions first. Removing a pattern asks a question on each table
it covered that has no disposition of its own, so none is left undecided.

Under **Unused tables**, **Look for them** finds groups of tables with no write
in a number of days, and **Suggest** suggests a pattern for each. Check first
that the application no longer uses them.

### What the code uses {#code}

The best evidence that a table is needed is code that reads it, and some
references between tables are written only in code. Give a coding agent the
application's repository and [connect it to the session](refine.md#mcp). Ask it
to look for the tables the code uses and for references the database doesn't
declare. It suggests decisions that cite the file, line and commit it read, and
you review them like any other suggestion.
[What the application's code says](refine.md#code) has the details.

Code can prove a table is used. It can't prove a table is unused, since
another program may read the same database. Check those with the people who own
the tables.

## 6. Decide the columns {#columns}

Every column of a table that is copied with rows has a **handling**: an
anonymization rule, or a decision that its real values stay. Open a table and
let Review take you through the columns that wait, or select a column and open
Settings.

<figure markdown="span">
  ![Column settings for customers.email: Fake chosen with its kind and language, the other methods in three groups with a hint each, the reason under Why, and the code that uses it](../assets/refine/column-settings.png)
  <figcaption>The settings of <code>customers.email</code>. The methods are in three groups: replace the values, remove them, or keep the real ones. The chosen one shows its settings under it.</figcaption>
</figure>

### Confirm {#confirm}

`customers.email` has the survey's rule, a fake email address, which nobody
has reviewed. The reason holds up, so press **Confirm** on its card. The
decision is now yours, the status becomes Reviewed, and the line the spec
renders loses its "unreviewed" note.

A column the judge found nothing personal in, which nobody decided, has
Confirm too. It records a `keep_real` as your own decision. A
decision from a hand-written spec waits for nobody, but you can confirm it in
its settings. A suggestion has **Accept** and **Reject**. Rejecting needs a
reason, which whoever suggested it reads.

When a decision is Outdated, its card says what changed since. **Accept
again** keeps it.

### Change {#change}

To change a decision, press **Change…** on the card, or open Settings, and
pick another method. A card with a question has **Open the question** instead.

`customers.notes` has no rule. The judge read it as free text, and the survey
asked what to do with it. Pick **Clean text**, which removes the personal data
it finds and leaves the rest. **Email address** and **Phone number** come
ticked. Staff notes name people too, and only **Person** removes names. It
needs the span model, so tick it when your session has one. Without it, names
stay in the text, and a trial that finds no personal data left doesn't mean
they are gone. **Try on sample** then runs the rule on sampled values and
says how many it changed, how many it failed on and why, and what the personal
data scan still finds. It reports counts, never a value.

<figure markdown="span">
  ![An animation of the settings of customers.notes, step by step: nothing is picked; Clean text is picked with email address and phone number ticked; Try on sample reports what the rule changed](../assets/refine/column-change.gif)
  <figcaption>Each step of the change. The last one shows what the rule did to the sample, before anything is saved.</figcaption>
</figure>

Give a reason if you like, and press **Save**, or **Save and next** to go on
to the next column that waits. When a person had asked a question about the
column, the page offers to answer it with what you decided.

On a column the judge hasn't read, **Ask the judge** in Settings asks for its
verdict and suggests what that verdict leads to. It suggests nothing when the
judge finds nothing personal. It spends your
[budget](refine.md#budgets), if the owner set one.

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
  sell through the shop, which every product page shows. The reason is
  required: it says why the values are public. The rendered spec carries it
  as a comment beside the column, and tells the PII scan to accept the kinds
  of finding the column's evidence showed.

<figure markdown="span">
  ![Column settings for vendors.contact_phone with Public data chosen and its reason typed: "Office numbers, shown on every product page"](../assets/refine/column-public-data.png)
  <figcaption>Public data needs a reason. It ends up in the spec, so write it for the next reader of the spec.</figcaption>
</figure>

### Fixed values and JSON paths {#fixed-and-paths}

`events.ip_address` holds visitors' IP addresses. Nothing in a copy needs
them, so pick **Same value** with `0.0.0.0`. Every row gets that value. It
works on text, integer, decimal, float, boolean, date and timestamp columns,
and the plan checks that the value fits the column's type before anything is
copied ([one value in every row](../anonymization.md#fixed)).

`events.payload` is JSON. The survey found the paths inside it, and Rules
shows them under the column, such as `$.user.email` and `$.action`. Each path
takes a rule of its own, the same way a column does, and the rendered spec
writes them as one `paths` rule for the column.

### Many at once {#accept-all}

**Accept all…** settles what waits in a table, a schema or a database in one
step. It is at the foot of Review, above the rows of a table with more than 12
columns, and on a tree row when you point at it. The dialog counts how
many suggestions it would accept, how many decisions it would confirm, and how
many of those keep real values. It names what it leaves for you, such as a
column with an open question. The tree's search and filters narrow what it
covers, and the dialog says so. A whole database asks you to type its name
first.

<figure markdown="span">
  ![The Accept all dialog for customers: accept 3 suggestions, confirm 3 decisions nobody reviewed, two of them keep real values, and notes is left because it has an open question](../assets/refine/accept-all.png)
  <figcaption>Both boxes are ticked to start with. Clear one to leave those for later.</figcaption>
</figure>

The batch is one entry in My changes, and its Undo takes all of it back.
[Accepting what waits in bulk](refine.md#batch) has the details.

### Policies {#policies}

Some reasons settle many columns at once. "Vendors' contact details stay
real, because we publish them" covers every contact column of `vendors`
today, and the next one someone adds. A **policy** states that once: a
statement, a selector over subject keys, column names and judge verdicts,
and the handling it decides. A table's settings write one for the whole table
([above](#tables)). An agent can suggest one with any selector.

Only a person accepts a policy. Accepting it decides every subject it selects
that no person decided, and it goes on deciding new subjects that come to
match. Access lists each policy with how many subjects it decides. A decision a
policy made counts as reviewed and names the policy, and replacing the policy
flags every decision it made for review. [Policies](refine.md#policies) has
the details.

### Undo {#undo}

After each change, a message says what it did, with **Undo**. My changes lists
them all, newest first. **Undo** puts back what was there before:

- a change brings back the decision it replaced, exactly as it was;
- an acceptance leaves the subject as it was before, without a decision;
- a rejection returns the decision to a suggestion;
- a confirmation is taken back;
- an accepted policy is taken back, and what it decided stays, marked Outdated.

Accepting an Outdated decision again can't be undone. Change the decision
instead.

A later change on the same subject blocks an undo until that change is
undone itself.

<figure markdown="span">
  ![An animation of My changes: the second change to products.description is undone first, which frees the Undo on the first change to it](../assets/refine/changes-undo.gif)
  <figcaption>The older change to <code>products.description</code> says why it can't be undone yet. Undoing the newest change frees it.</figcaption>
</figure>

Undo never removes anything from the survey's log. It writes new events
that put the old state back, so the history shows both the change and its
undoing.

### When someone else got there first {#conflicts}

Several people and agents can work on one survey at once. If someone decides
or suggests something on a column while you have its settings open, the panel
says what stands now, and saves nothing until you choose. **Keep my choices**
keeps what you typed, and **Start from the change** opens the settings again
with what stands.

When two people or agents suggest the same thing, the second joins the open
suggestion as a supporter, with its own reasoning. The card names them all, so
there is still one suggestion to decide.

## 7. Preview the rows {#preview}

Deciding a table's rules is easier with whole rows in front of you. The
Preview tab starts empty, since sampling reads the source. Press **Sample rows**
and it shows five rows, sampled by the session inside the boundary, with five
more on each request. Two switches choose what it shows:

- **Rules**: No masking, As decided so far, or With suggestions accepted,
  which puts every open suggestion on top of the decisions.
- **Values**: Synthetic, the default, or Real. Only the owner of a session
  started with `--allow-real-preview` sees this switch. Everyone else always
  sees synthetic values.

The rules run as a build runs them, so a preview shows what a copy of the table
would hold. The one exception is an SQL expression, which runs in the source's
engine: its cells say **runs in the source**, and Try on sample shows what it
makes. In Synthetic, every value that would be real is an invented value in the
same shape, in italic: an email is a fake email, a date a valid date, and other
text the same characters with each letter and digit replaced. A value a rule
makes, such as a fake, a hash or a null, shows as the rule makes it.

<figure markdown="span">
  ![The preview of customers with synthetic values and suggestions accepted: a grid whose headers show each column's rule, stand-in values in italic and faked values in plain text](../assets/refine/preview-synthetic.png)
  <figcaption>Italic cells stand in for values a build would copy as they are, such as <code>notes</code>, which has no rule. Plain cells are what a rule makes. Each header names its column's rule, and "(suggested)" marks one that is only suggested.</figcaption>
</figure>

A header's edge drags to widen its column. **Only columns that change** hides
the columns the rules leave alone, and **Full width** hides the tree and the
panel. Clicking a cell, or pressing Enter on it, shows its whole value beside
the grid: a JSON document as a tree, and, with suggestions accepted, a cell a
suggestion changes with its value before and after. The arrow keys move between
cells and Escape closes the value.

<figure markdown="span">
  ![The preview of events with the whole value of a payload cell open: the JSON document as a tree before and after the suggested rule on $.user.email](../assets/refine/preview-inspector.png)
  <figcaption>One <code>payload</code> document. Compare the two trees: the suggested rule fakes <code>$.user.email</code> and leaves <code>action</code> as it was.</figcaption>
</figure>

### Real values {#real-values}

Sometimes a synthetic value can't settle a question, such as whether a
notes column really holds names. Real values in a browser are an exception
to the rule that people outside the boundary never see real data. So the
Real switch works only when all of these hold:

- the session was started with `--allow-real-preview`, or else the page
  shows no switch and the session refuses a real preview;
- you are the session's owner, never a contributor or an agent;
- you have ticked both statements in the dialog, once each time the page
  loads: that your browser and its computer may show personal data from this
  source, and that you will keep it from leaking, through a shared screen, a
  screenshot, an extension or an unlocked computer.

<figure markdown="span">
  ![An animation of switching the customers preview to Real: a dialog asks the owner to tick two statements, and after they do, the real rows appear under a red bar](../assets/refine/preview-real-consent.gif)
  <figcaption>Switching to Real asks you first. While real values show, the red bar above the grid says so. The rows here are the demo's invented data.</figcaption>
</figure>

The session tells the browser and any proxy not to keep a real response,
and the page holds real rows in memory only and drops them when the switch
goes back to Synthetic. Each real preview writes a `preview.viewed` event
to the survey: the table, the rules and how many rows, never a value. So
the committed survey records who saw which table's real rows, and when.

## 8. Choose the sizes {#sizes}

The survey wrote one size, `all`, which copies every table whole. A copy
people build every day is usually smaller: the recent rows of one table
that most others hang off, the **core table**, and every row that belongs to
them. The survey ranked the tables by how many rows descend from each
through their references, found `customers` as the shop's core table, and
suggested sizes that start from it. It accepted none, and asked you which to
keep. [Sizes](survey.md#sizes) explains how it ranks and what each suggestion
copies.

<figure markdown="span">
  ![The Sizes area: the survey's question at the top, the sizes all, customers-30d and customers-by-orders-30d, the last two with estimates, the largest tables of customers-30d below, and its settings open on the right](../assets/refine/sizes.png)
  <figcaption>The survey suggested two sizes that hold the last 30 days, each with its estimate. Below them are the tables that take the most space in the size whose settings are open.</figcaption>
</figure>

**Accept** takes a size the survey suggested. It shows while no size's settings
are open. **Change** opens its settings:
the size it is built on, its time window, and the tables it starts from, each
with a condition. The window box rewrites every condition's window at once, so
`customers-30d` can become a 14-day copy in one step. The name stays the same.
To keep both, press **Duplicate** first.

**Largest tables** shows where a size's bytes go, largest table first, and why
each table has rows. It follows a size's settings as you edit them, so you see
"About 4.1 GB, was 11.8 GB" before you save. Start with the top rows. A log that
nobody needs can be copied empty from its row's menu, and a big table can get a
condition there. The numbers are estimates from what the survey counted, and a
**Guess** mark shows where it had no count.
[Largest tables](refine.md#largest-tables) says how they are worked out.

<figure markdown="span">
  ![Largest tables with Compare sizes chosen: a row for each table and a column for each of the sizes all, customers-30d and customers-by-orders-30d, with the totals on top and each table's size on the source last](../assets/refine/largest-tables.png)
  <figcaption>Compare sizes puts every size side by side. Here import_log is as large in the 30-day sizes as in the full one, and takes nearly all of each, so it is the table to cut.</figcaption>
</figure>

**Tables that set the size** lists each ranked table: the core tables first,
then other candidates, then lookups, small tables many others refer to, which
every size copies whole. **Start a size here** offers the ways to start from
that table, with the rows each copies for each window that profiling counted.
There are two ways:

- Start from the core table on its own time column, such as `customers` by
  `created_at`.
- Start from its busiest child by time, such as `orders` by `created_at`, and
  follow the core table's references down from the customers those orders
  belong to.

The estimates use each table's time column, which the survey picked. When the
pick is wrong, change it under **Time column** in the table's settings. The ways
to start a size use the new column from then on. Their estimates drop until a
new survey counts them, since profiling counted the old column.

**Rows that come along**, under a size's conditions, lists the references it
follows. Each has a tick box, the reason, and about how much it adds: a log that
only records what happened to an order is left unticked, and you can see what
ticking it would cost. A second list has the columns the copy clears where it
lacks the row they name, such as who approved an order.
[References and sizes](refine.md#finding-references) says how the session works
these out.

<figure markdown="span">
  ![Rows that come along, in the settings of customers-30d: orders and order_items are ticked as part of their parents, and reviews isn't, since a review only names its customer; each says about how many rows it adds or would add](../assets/refine/size-references.png)
  <figcaption>The judge says why each reference is followed or left out, and the estimate what that adds.</figcaption>
</figure>

A size another size is built on can't be removed until that one changes.
**Estimate this size** counts each starting table's rows under its condition,
and **Find large tables with no seed** lists the tables a size copies whole,
largest first. Both read the conditions as the size's spec file merges them,
its own over those of the sizes it is built on.

Keep the sizes people will use, such as `customers-30d` for developers and
`all` for QA. The survey's question stands at the top of the page. Answer it
once you have decided.
[Subsetting](../subsetting.md) explains seeds and edges in full. Edges
written by hand under `subset.follow` stay in the spec file as they are.

## 9. Sources and hooks {#sources-and-hooks}

Sources lists each source with the names of its connection variables, such as
`SHOP_DSN`, and whether each is set on the session's server, never a value.
When one isn't, the page says how to restart the session with it set: your
deployment's own steps from `--restart-help`, or the general ones.

<figure markdown="span">
  ![Sources: the source app with its connection variable SHOP_DSN marked set](../assets/refine/sources.png)
  <figcaption><code>SHOP_DSN</code> appears by name and is marked set. Its value never reaches the page.</figcaption>
</figure>

Hooks lists the specs' hooks in the order a build runs them, read-only: each
one's SQL, the columns it says it rewrites under `rewrites`, and whether a SQL
parser found it writes exactly those. A survey written from scratch has none,
but hand-written specs often do. A column a hook rewrites names the hook in
Rules. Edit hooks in the spec.

A hook statement that sets one column to a constant, such as `UPDATE
events SET ip_address = '0.0.0.0'`, is really a rule. The session suggests
the rule on the column. Accepting it there adds the rule and takes the statement
out of the hook, in one change you can undo. If somebody rejects the
suggestion, the statement stays in the hook, and **Replace with a rule** beside
it does the same later.

<figure markdown="span">
  ![Hooks with one after_transform hook: a warning that it writes the undeclared column ip_address, and two statements suggested as rules](../assets/refine/hooks.png)
  <figcaption>The warning names <code>events.ip_address</code>, which the hook writes but doesn't declare in <code>rewrites</code>. Each constant <code>UPDATE</code> is suggested as a rule.</figcaption>
</figure>

## 10. Bring in an agent {#agents}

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

## 11. Pull the survey and the specs {#pull}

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

## 12. Build the image {#build}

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
