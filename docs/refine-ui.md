# The refine web view's design {#refine-ui}

A refine session serves a web page where people review what a survey
proposes and decide what each table and column holds in the copy. This page
is the design of that page for version 0.5.0. It is written for whoever
builds or changes the page, and it is complete: every value, screen and rule
the design needs is here, with the reason for it.

The design is being built in steps, which
[issue 420](https://github.com/datadouble/datadouble/issues/420) tracks.
[The web view](using/refine.md#web-view) documents the page a session serves
today.

The page starts with what the design is for and the words it uses. Then it
covers the layout, each part of the page, the flows that connect them, the
visual values, and how the page is built. It ends with what 0.5.0 leaves out.

Letters and numbers in parentheses, such as C2 or E9, name the choices behind
the design, so that a commit or an issue can cite one. Each is stated in full
where it appears here.

Where a picture and the text disagree, the text is right. The pictures are
mockups of a small shop with invented data. They show the look and the
arrangement, and leave out details that the text adds.

## What the design is for {#goals}

A survey of a real source has thousands of columns. Most need one glance and
one key press. A few need someone to look at rows, ask a colleague or write a
reason. The page has to make the first kind fast and give the second kind
room. These rules follow from that:

- **What waits comes to you.** Opening a table that has something waiting
  shows it, with the buttons to settle it.
- **Every row says what the copy will hold,** and who decided that.
- **Nothing unsettled looks settled.** A column that may hold personal data
  and that nobody decided shows in the warning colour.
- **Color is never the only sign.** Each status has an icon and a word too.
- **The page adds no rules of its own.** Every button calls the
  [refine API](using/refine-api.md), as the person who pressed it. The
  redesign added no endpoint and changed none, except to serve font files. The
  largest tables came later, with an endpoint of their own that writes nothing
  ([decision 431](decisions.md#decision-431)).

## Words {#words}

The page uses plainer words than the spec and the API. Only the page uses
them: the API, the spec, the event log and the command line keep their terms
(A4). The [survey format](survey-format.md) defines those terms, such as a
table's disposition, a column's handling method and a policy.

| On the page | In the API and the spec |
| --- | --- |
| Question | an open question |
| Outdated | a `stale` decision |
| Suggested | a `proposed` decision |
| Unresolved | unresolved for a reason no other status names |
| Not reviewed | an `unreviewed` decision, or none |
| Reviewed | an `accepted` decision that a person made or confirmed |
| From the settings file | an `adopted` decision, from the starting spec |
| Not copied | a table whose disposition is `exclude`, and its columns |
| the settings file | the spec |
| Copy with rows | disposition `keep` |
| Copy empty | disposition `structure_only` |
| Don't copy | disposition `exclude` |
| Fake | method `fake` |
| Hash | method `hash` |
| Keep the format | method `format_preserving` |
| Clean text | method `scrub` |
| Same value | method `fixed` |
| SQL expression | method `expression` |
| Empty | method `null` |
| Real, or Keep real as a choice | method `keep_real`, or no decision |
| Public data | method `public_data` |
| False alarm | method `false_alarm` |
| Real, shortened, or Keep real, shortened as a choice | method `shorten` |
| Suggest | propose |
| Synthetic | a stand-in for a value that would be real |

Rules shows **Real**, **Public data** and **False alarm** as three different
words, although all three keep the real values. A reader needs to know which
one somebody chose (C7, E10). **Real, shortened** starts with **Real** because
the text it keeps is real, and nobody should take it for protection (decision
430). Stand-in values are always called synthetic.

## Layout {#layout}

Schemas has these regions, from left to right. Each one narrows what
the next one shows: an area of the product, then a table or column, then what
you do with it.

![Rules with the Review panel open](assets/refine-ui/flow-1-1.png)

The other areas have the sidebar, the main area and the status bar. They have
no tree and no tool rail, and a side panel opens there for settings.

| Region | Size | Holds |
| --- | --- | --- |
| Sidebar | 184 px wide | The areas of the product |
| Schema tree | 264 px wide | Search, filters and the tree |
| Main area | the rest, never under 560 px | The path, the tabs and the open tab |
| Side panel | 360 px wide | One tool at a time, for the subject in view |
| Tool rail | 72 px wide | The buttons that open the tools |
| Status bar | 32 px high, under the main area | The session's state |

### Sidebar {#sidebar}

The mark is the green cube with the name beside it (A5). Below it are the
pipeline's name and, in small text, the names of its sources (B1). The API
doesn't give a source's engine or version, so the page doesn't show them,
although the mockups do. Then come the items:

| Group | Item | Its badge counts |
| --- | --- | --- |
| Data | Schemas | Tables, columns and JSON paths that wait for a person |
| Data | Table patterns | Patterns that wait |
| Data | Sizes | Sizes that wait |
| Setup | Sources | Sources with a connection variable that isn't set |
| Setup | Hooks | Hooks that write columns they don't declare, or could be rules |
| Manage | Access | none |
| At the bottom | My changes | Your changes that can still be undone |
| At the bottom | Your name and role | none, and it opens **Sign out** |

A badge ignores the search box and the filters, so it is the stable count of
work left (B2). An item with nothing waiting has no badge. Hooks
appears only when the specs have some. There is no inbox: the badges carry
the counts, and each area lists its own work (B6, E8).

### Status bar {#status-bar}

The status bar says whether the page is live, when the session opened, how
far a running [judge pass](using/refine.md#judge-pass) has got, and when the
survey was last pulled (D13). It reads **Not pulled yet**, **Pulled just now**
or **Changed since last pull**.

It shows **Source not reachable** in red after a preview can't connect to the
source, until a preview succeeds. The API has no status field for this, so the
page knows only what its own previews met.

### Narrow windows {#narrow}

All the regions together need 1,440 px. As the window narrows, they give way
in this order:

1. Under 1,440 px, the sidebar folds to icons, 48 px wide, with the names as
   tooltips.
2. Under 1,304 px, the side panel opens over the main area. It then opens
   only when someone asks for it, since it would cover the table.
3. Under 944 px, the schema tree becomes a drawer, opened by a button beside
   the path.

The sidebar goes first because its items are used least while reviewing. The
panel stays beside the table as long as it can, since the two are read
together.

People can drag the edge of the tree (200 to 480 px) and of the side panel
(320 to 560 px). The browser remembers both widths. They are the only thing
the page stores in the browser.

### Addresses {#addresses}

The address's fragment keeps the area, the subject, the open tab, the open
panel and the filters, so a link opens the same view (D16). The fragment
never holds a token and never reaches the session. It never turns on real
values.

## The schema tree {#tree}

The tree lists databases, schemas, tables, columns and the paths inside JSON
columns (D3). A level for sources appears above databases only when the spec
has more than one source (B1).

- A level with one child folds into its parent's row, so one database with
  one schema reads `shop / public` on one line (E11).
- A row is 28 px high and indents 16 px a level. A name that doesn't fit is
  cut off, with the full name on hover.
- The right side of a table's row says how many of its rows wait, such as **3
  to review**, or **Done**, **Not copied** or **Public data**.
- The right side of a column's row says what the copy holds, such as
  **Fake**. A suggestion shows as **Real → Fake**. The tree leaves out each
  method's detail, such as which kind of fake, since Rules has it.
- A closed row counts what is below it.
- Children load 100 at a time (D17).
- The arrow keys move. Right opens a row and left closes it.
- Choosing a table opens it. Choosing a column opens its table with that
  column selected.
- Hovering a database, schema or table row shows **Accept all…** when
  anything inside it waits (C5).

### Search and filters {#filters}

![The filters open](assets/refine-ui/state-filters-open.png)

The search box narrows the tree by name, as a plain word or a glob such as
`*email*`. Below it, three chips are the quick choice (B3):

- **All** is every row.
- **To review** is Question, Outdated, Suggested, Unresolved and Not
  reviewed.
- **Done** is Reviewed, From the settings file and Not copied.

The funnel opens the eight statuses as tick boxes, each with its count, and
**Changed since**, which takes the session's start or the last pull. The
mockup lacks Unresolved. The page has it.

The counts on the chips and tick boxes cover what the search box and
**Changed since** let through (B2). They follow the event stream, so a
count moves within a moment of anyone's decision.

A row has one status. When several apply, the first in this order wins: Not
copied for anything in a table that isn't copied, then Question, Outdated,
Suggested, Unresolved, Not reviewed, Reviewed, From the settings file.

## A table {#table}

The main area shows the open table: its path, then three tabs, then its rows,
size and number of columns.

### Rules {#rules}

Rules has a row for each column.

![A wide table](assets/refine-ui/flow-2-1.png)

| Column | Shows |
| --- | --- |
| Column | An icon for the kind of type, and the name |
| Type | The column's type |
| Personal data | What the judge read, such as **Likely name**, **Published text**, **Can't tell** or **No signs**, or **Empty** when every value read was empty |
| In the copy | What the copy holds, with a menu to change it |
| Example | One value the rule makes, in italic when it is synthetic |
| Decided by | A person, the survey, the settings file, or a policy by name |
| Status | The status's icon and word |

- No mockup shows Decided by.
- When the side panel is open, Personal data and Example give up their
  space. Decided by moves into the row's second line.
- An undecided column that the judge read as personal says so in the warning
  colour, such as **Real, judge read a name** (D2).
- On hover or keyboard focus, a waiting row shows its buttons in place of its
  status, for a decider or an owner (D4, E7). The next table says which.
- The menu under In the copy lists the methods. Choosing one opens the
  column's settings with that method picked.
- A JSON column's row expands to its paths, each with its own rule (D3).
- A column that a hook rewrites names the hook, and has no menu.
- A table with more than 12 columns has a toolbar: **Find a column**, **Only
  columns to review** and **Accept all…**. Its rows load 100 at a time (D17).
- An example is a value invented for the page, the same one for each kind of
  fake, or one the judge wrote for that column. It never comes from the
  source.

What a waiting row's buttons do depends on why it waits:

| The row is | The tick, or `a` | The cross, or `r` |
| --- | --- | --- |
| Suggested | Accepts the suggestion | Asks for a reason in a small pop-up, then rejects it |
| Outdated | Accepts the decision again | none |
| Not reviewed, with a decision | Confirms the decision | none |
| Not reviewed, undecided, and the judge found nothing personal | Confirms Keep real | none |
| Not reviewed, undecided, and anything else | none, and `a` opens Settings | none |
| Question, Unresolved | none, and `a` opens Questions or Settings | none |

So nobody can wave through a column that the judge read as personal, or that
it never read. Keys work when no field has the focus. `j` and `k` move to the
next and the previous row (E7).

### Preview {#preview}

Preview shows sampled rows as the copy would hold them.

![A preview with synthetic values](assets/refine-ui/flow-1-2.png)

It starts empty, with a **Sample rows** button, since sampling reads the
source. It then shows five rows, and five more on each request. The toolbar
has:

- **Rules**: No masking (`none` in the API), As decided so far (`spec`), or
  With suggestions accepted (`proposals`);
- **Values**: Synthetic or Real;
- **Only columns that change**.

The page keeps everything else a preview does today (D12). A cell opens an
inspector, JSON shows as a tree, columns resize, and **Full width** hides the
tree and the tool rail. An `expression` rule's cells say **runs in the source**, since it
runs in the source's engine.

**Real values.** The Values switch appears only for the session's owner, and
only in a session started with `--allow-real-preview`. Choosing Real opens a
dialog with two statements to tick, once for each time the page loads.

![The consent dialog](assets/refine-ui/flow-1-3.png)

A red bar stays above the rows while real values are on screen, with **Show
synthetic values** in it. The session records each view as an event with the
table and the row count, and never a value. The page never stores real
values.

![A preview with real values](assets/refine-ui/flow-1-4.png)

### Connections {#connections}

Connections is a diagram of the tables one reference away (C3, E9).

![Connections](assets/refine-ui/state-connections.png)

The table in view is in the middle. The tables it refers to are on the left,
and the tables that refer to it are on the right. Each box lists the columns
the references use. The mockup draws two tables, so it shows one side only.

- A line's ends say **one** and **many**. A solid line is a declared
  reference. A dashed line is one the survey inferred.
- Clicking a neighbour puts it in the middle.
- A table in another schema shows its schema. A table in another database
  shows its full name.
- A side with more than ten tables shows the first ten and a **Show all**
  button, which turns that side into a scrolling list.
- The same references are available as a list, for screen readers.

The mockup's boxes list every column. The page lists only those the
references use, since a real table can have hundreds. The hint above the
diagram, such as **Copying an order also copies its customer**, says what a
copy does with the references shown.

The page draws the diagram as SVG with its own code. It takes the references
from the survey's log, which it reads through `GET /events`, 1,000 events at a
time, when the tab first opens. Then it follows the event stream.

- A `reference` fact that is declared gives a solid line.
- An inferred one gives a dashed line when at least 95% of the values it
  checked matched, which is the survey's own rule. A weaker match draws
  nothing.
- A contradicted fact draws nothing.
- A column's accepted `relations` decision wins over its facts. One with no
  parent removes the line.

`datadouble survey` records both kinds. A session started from spec files
records the declared ones when it starts, and doesn't search for others. The
tab says so in such a session, under the diagram or in place of an empty one,
so that nobody reads it as every link the application makes. When the log
holds no declared one, such as before the session has read the source's
catalog, the tab says that it can't tell.

## The panels {#panels}

The tool rail opens one panel at a time beside the table: Review, Questions,
History or Settings (E12). A panel has a header with its title and the
subject's name, and a footer when there is something to save.

Three things can appear at the top of any panel (D9):

- a banner when someone has claimed the subject, with their name;
- a notice when a lock holds it, with who locked it and why;
- a message when somebody decided or suggested something on the subject while
  its settings were open. It says what stands now. **Save** does nothing until
  you press **Keep my choices**, which keeps what you typed, or **Start from
  the change**.

The page follows every change as it happens, so it always sends the newest
version, and the session would take a save over a decision nobody had read.
That is why the page itself has to stop it. A new fact, such as a count, stops
nothing.

### Review {#review}

Review walks through what waits in the table, one card at a time. It opens by
itself when a table with something waiting opens (E7). Its badge is the
number that waits, open questions included, so it equals the count on the
table's row in the tree (B4).

A card shows the column, what the copy holds now, what is suggested, an
example, and a **Why** section (D8). Why gives the reasoning and the evidence
in plain words. The numbers behind them show on hover. A suggestion that
several people or agents made names them all (D7).

- One button agrees, and is named for its case: **Accept** for a suggestion,
  **Confirm** for a decision nobody has reviewed, **Accept again** for an
  outdated one (D6). An undecided column has Confirm only when the judge found
  nothing personal in it. Otherwise its card has only **Change…**.
- **Reject** needs a reason, which whoever suggested it reads (D7).
- **Change…** opens the settings.

A decision from the settings file waits for nobody, so it has no card. Its
**Confirm** button is in Settings.

Below the card are the progress, such as **1 of 4 decided**, and the decided
rows. **Accept all in the table…** is at the foot. When the table is done,
the card offers the next table with something waiting.

![A finished table](assets/refine-ui/state-table-done.png)

### Questions {#questions}

Questions lists the table's open and answered questions, and is where you ask
one. Its badge counts the open ones (B4). A question goes to Anyone, Whoever
decides here, or An owner.

Some questions offer choices, such as one the session asks when two spec files
give a column different rules. Each choice is a button with an example of its
result. Pressing one decides the column, which also answers the question.

A question that a person types has no choices, so it has a box for a reply in
words and a **Change…** button that opens Settings. Deciding the column
doesn't close such a question. When someone saves a decision on a column with
an open question from a person, the page offers to answer it with the decision
they made. Whoever asked sees
the answer here and in History when they next open the page. The page sends no
messages.

![A question with its choices](assets/refine-ui/flow-5-2.png)

The mockup shows choices on a question that Ana typed. The page has them only
on questions that carry them.

### History {#history}

History lists what happened to the table or column, by day, with who did it
and the reason they gave. **Show scans and suggestions** adds what the survey
and the judge did.

![A column's history](assets/refine-ui/state-column-history.png)

### Column settings {#column-settings}

![Column settings with Public data chosen](assets/refine-ui/flow-1-5.png)

The methods are a list of choices in three groups:

- **Replace the values**: Fake, Hash, Keep the format, Clean text, Same
  value, SQL expression;
- **Remove the values**: Empty;
- **Keep the real values**: Keep real, Public data, False alarm, Keep real,
  shortened.

Each choice has a hint or an example at its right. The chosen one opens its
settings under itself. **Try on sample** sits under them and reports how many
sampled values the rule changed, how many it failed on and why, and what the
personal data scan still finds (D10). A choice the column can't take is
disabled and says why, such as Empty on a required column.

| Choice | Its settings |
| --- | --- |
| Fake | The kind (`faker`), the language (`locale`: the settings file's first, `us` or `gb`), and **Every value is different** (`unique`, columns only) |
| Hash | The length, 8 to 64, 16 by default |
| Keep the format | **Keep card numbers valid** (`luhn`) |
| Clean text | What to remove: email, phone number, credit card, national ID, person, address. At least one. On a column, **Shorten it too, to save space** with the characters to keep |
| Keep real, shortened | A warning that this only saves space and protects no personal data, and the characters to keep, 500 by default. Text columns only |
| Same value | The type (text, number, true or false) and the value |
| SQL expression | The expression in the source's own SQL, and an optional condition (`where`). Columns only |
| Empty, Keep real, False alarm | none |
| Public data | The reason |

The kinds of fake are the spec's `faker` names in plain words, such as **First
name** and **Street address**.

A reason sits under the choice when the choice needs one, which only Public
data does. Any other choice has one optional **Reason** box at the foot of
the panel (C6).

The panel also has **Lock this decision**, the **Why** section, and
**Ask the judge** on a column the judge has not read (E13). The footer has
**Cancel**, **Save** and **Save and next**, which goes to the next waiting
column. A lock placed here holds the decision and nothing else.

A JSON column takes a rule only while no path inside it has one, since the
settings file gives a column one rule or rules for its paths. The choices that
keep whole real values stand beside either. Keep real, shortened is a rule, so
it doesn't.

A suggestion to shorten a column that the judge didn't clear has no one-press
Accept. Neither has one for a column with a path inside it that has a rule, a
suggestion of one, or a verdict that may need one, since the cut would take the
rule's place. The same goes for **Confirm** and **Accept again** on such a cut.
The button opens these settings, where the warning is (decision 430).

### Table settings {#table-settings}

![Table settings with Public data chosen](assets/refine-ui/flow-3-2.png)

- **What should end up in the copy?** Copy with rows, Copy empty or Don't
  copy. The choice is what stands now. A suggestion is named beside its
  choice and never picked, so changing something else here doesn't accept it.
- **Long text.** Only for a table that looks like a log its long text fills:
  why, how much of the table is long text, what keeping the first characters
  saves, and a link to each long column's settings. Under them are the other
  ways to save space: **Copy empty** above, or recent rows only, in Sizes. If
  other tables refer to this one, it names them in the warning colour.
- **Personal data in this table.** Decide column by column, Public data or
  False alarm (C1).
- **Time column.** The column that says when a row was written, for smaller
  copies.
- **About this table.** The source.

Public data or False alarm for a whole table is a
[policy](using/refine.md#policies): one rule that decides every column in the
table, and any column added later. Saving does this:

1. The page proposes a policy whose selector has one condition: `subjects` is
   the table's key followed by `.*`. It decides `public_data` or
   `false_alarm`. The page finds the policy again by that selector, to show the
   right choice. Its name is `table-`, the key in lowercase with every other
   character as `-`, cut to 48 characters, then `-` and the first 8 hex digits
   of the key's SHA-256. For `crm.public.lawyer` that starts
   `policy/table-crm-public-lawyer-`. The digits keep two long or similar keys
   apart, within the 63 characters a name may have.
2. The page reads `GET /policies` and says what the policy will do: how many
   columns it decides, and which it leaves alone. It leaves a column alone
   when a person decided or suggested something for it, when the settings file
   gives it a rule, or when another policy decided it first.
3. The person confirms, and the page accepts the policy. If they cancel, the
   page rejects its own proposal.
4. The page rejects each open suggestion from the survey or an agent on the
   columns the policy decided, with the same reason. A policy doesn't close
   them by itself, and they would keep the columns at Suggested.

The reason the person types is the policy's `statement` as well as its
reasoning. The statement is what each column's decision and the settings file
carry.

A column opts out when someone decides it by itself. Choosing **Decide column
by column** again supersedes the policy. The columns then keep Public data but
become Outdated, and each needs a decision, so the page says how many before
it goes ahead. Undo on the policy does the same.

Accepting a policy takes a decider's role at the policy's own key. Someone who
decides only on this table can't, so the page offers them **Suggest**.

When other tables refer to a table set to Don't copy, the panel warns that
the copy will fail and names the references. It says that each one needs a
[fallback](excludes-and-strict-mode.md) in the settings file (C2). When a
session started from spec files finds no such reference, the panel says that
only declared ones were searched for, or that it can't tell when the log holds
no declared one at all.

![The warning under Don't copy](assets/refine-ui/flow-4-2.png)

A table that a pattern covers shows the pattern's choice, with a link to the
pattern, and can't be changed here.

![A table under a pattern](assets/refine-ui/state-pattern-settings.png)

### Accepting many at once {#accept-all}

**Accept all…** is on a wide table's toolbar, at the foot of Review, and on
tree rows for a table, schema or database (C5). It opens one dialog.

![The dialog](assets/refine-ui/flow-2-2.png)

The dialog has two tick boxes: accept the suggestions, and confirm what
nobody reviewed. It names what it leaves for you, such as columns with an open
question or a lock, and how many columns would keep real values. It has an
optional reason. The page asks for the plan again when the reason changes,
because a suggestion of Public data can't be accepted without one.

The tree's search box, statuses and Changed since all narrow what the batch
covers, and the dialog says which of them apply. A batch over a database asks
the person to type the database's name. The dialog comes from a dry run, and
the write sends back the dry run's `digest`, so the session refuses if
anything changed in between.

One **Undo** puts everything back. It uses `POST /accept`
([decision 337](decisions.md#decision-337)).

### Saving and undoing {#undo}

A message at the bottom of the main area says what a change did, with
**Undo**. It stays for eight seconds, and longer while the pointer or the
focus is on it. My changes lists every change with its own Undo, or says why it can't be undone.
Accept again can't be, since it changes nothing about the decision, so its
message has no Undo.

## Roles {#roles}

The panels are the same for everyone, and their buttons follow the person's
role at the subject (D5):

- An owner or a decider sees Accept, Reject and Save.
- A contributor sees **Suggest** in place of Save, and doesn't see Accept or
  Reject.
- Anyone signed in can ask a question.

The page hides what a role can't do. A lock is the exception: the page shows
the settings as text, with who holds the lock.

![What a contributor sees](assets/refine-ui/state-can-only-suggest.png)

![A locked column](assets/refine-ui/state-locked.png)

A browser that isn't signed in gets a page that says how to sign in. When a
sign-in ends, the page says so and stops. While the session can't be reached,
the page says it is reconnecting and tries again (D17).

## Sizes {#sizes}

![Sizes](assets/refine-ui/flow-7-1.png)

The first table lists the sizes: the size it is built on, its time window,
the tables it starts from, its estimate and its status. A proposed size has
Accept and Change on its row.

The second table ranks the tables that set a copy's size, from `GET /core`
(B5). Its columns are **Table**, **Rank**, **Role**, **Rows below**, **Tables
below** and **Share of all rows**. Role is Core table, Candidate or Lookup. A
lookup says **copied whole**. The mockup leaves out Tables below.

![Size settings](assets/refine-ui/flow-7-2.png)

Size settings opens in a panel. The mockup draws one starting table. The page
lists the starting tables as rows, each with its table and condition (D15). It
also has:

- a button to add a row, and the two ways to seed each core table;
- **Estimate this size**, which counts in the source. The list of sizes shows
  the total, and hovering it shows the count for each table;
- **Find large tables with no seed**.

**Rows that come along** stands under the starting tables, with a tick box for each
reference ([decision 429](decisions.md#decision-429)). The mockups don't draw it.

- **Two groups.** The first lists the tables whose rows refer to a copied row:
  ticked ones are copied, and the ones a size could follow come after them. The
  second lists the columns the copy clears where it lacks the row they name.
- **Each says why and how much,** in that order: "Part of orders." with the judge's
  reason, then "Adds about 1,200 rows, 340 kB." The reason tells a person whether
  the tick is right, and the number whether it matters.
- **The numbers follow the form before Save,** as Largest tables does.
- **A reference set elsewhere can't be changed here.** It is grayed out, and says it
  comes from the size this one is built on or from the settings file.

### Largest tables {#largest-tables}

**Largest tables** stands between the two tables. It answers where a size's
bytes go, from `POST /sizes/estimate`
([decision 431](decisions.md#decision-431)). The mockups don't draw it.

| Column | What it shows | Why |
|---|---|---|
| **Table** | The table, which opens in Schemas | |
| **Size** | Its bytes in the size, largest first, and a mark when they are a guess | People come to make a copy smaller, and bytes are what fill a disk |
| **Share** | Its part of the size's total | It says whether a table is worth the trouble |
| **Rows** | Its rows in the size | |
| **On the source** | Its bytes and rows there | A table that is small already needs no rule |
| **Why** | The reason that gives it the most rows, with the others folded under it | The rule to change is one click away |

- **The first 15 tables show,** with a button for the rest. A few tables hold
  most of a database.
- **Why links to the rule.** A condition opens the size's settings. A reference
  opens its column in Schemas.
- **Rows a reference brings back are said in words:** "Its condition picks no
  rows. Other tables bring in 1,170." A condition of `FALSE` looks as if it
  leaves a table empty, and often doesn't.
- **Rows left out are said too:** "Rows whose customer_id names a row that isn't
  copied are dropped." Otherwise the table looks smaller than its condition for
  no reason.
- **A guess has an icon and the word Guess,** in the warning color, and says
  what it rests on when hovered or focused. A number the survey doesn't have is
  **Not known**, never 0. The total names the tables it leaves out.
- **The table follows the settings while they are open.** It estimates what the
  form says, before anyone saves it, and shows what each number was: "About
  4.1 GB, was 11.8 GB". It asks a quarter of a second after the last
  keystroke, one question at a time.
- **It follows the survey too.** Only changes an estimate reads count, such as a
  count or a table's new disposition. One change shows at once. While many
  arrive, the page asks every five seconds at most, since each question takes
  the session some work.
- **Compare sizes** has a row for each table and a column for each size, by the
  most the table takes in any of them. A size being edited shows as edited.

Each row's menu has **Add a condition** (or **Change its condition**), **Copy
empty** and **Don't copy**. A condition belongs to one size, so it goes into that
size's settings and waits for Save. The page puts the cursor in it. It keeps the
name the size or its base gives the table, since a second spelling would be a
second condition, which a build refuses. The other two hold for every size, so the
page says so and asks first. It also names the references that then need a
fallback in the settings file, since the build fails without one. Both can be
undone. Someone who can't decide suggests them instead, and a lock turns them
off.

A question about the survey as a whole, such as the survey's own question of
which sizes to keep, has no table to show it on. Such questions stand at the top
of Sizes and add to its count, since that is what the survey asks about.

## The other pages {#other-pages}

Table patterns, Sources, Hooks, Access and My changes move into the new
layout, with the same tables, forms and colours as the rest. Their content and
behaviour stay as the reference describes them (A3):
[Sources and Table patterns](using/refine.md#web-tabs),
[Hooks](using/refine.md#web-hooks),
[Access](using/refine.md#web-access) and
[changes](using/refine.md#web-decide).

Access has a section each for claims, budgets, roles, agents' grants, locks
and policies (D14). The list of policies includes those that Table settings
writes.

## Flows {#flows}

These eight flows show how the parts work together. Each has a picture for
its first or its deciding step, and the rest are in `docs/assets/refine-ui/`
as `flow-N-M.png`.

### 1. Keep a suggested column as public data {#flow-1}

1. You open the `lawyer` table. The survey suggests Fake for `name`, and
   Review shows the card.
2. You open Preview. Values that would be real are synthetic, in italic.
3. You choose Real, tick both statements and press **Show real values**.
4. The same rows show real values under a red bar. They are names from a
   public directory.
5. On Rules, you open Settings for `name`, choose Public data and type the
   reason.
6. You save. `name` reads Public data and Reviewed, and the suggestion
   closes.

![Saved](assets/refine-ui/flow-1-6.png)

### 2. Accept a wide table in bulk {#flow-2}

1. `profile` has 40 columns, and 31 wait. You press **Accept all in
   profile…**.
2. The dialog accepts 4 suggestions and confirms 25 columns. It leaves `notes`,
   which has a question, and `ssn`, which Ana locked.
3. The count drops to 2, and Review walks through those.

![Two are left](assets/refine-ui/flow-2-3.png)

### 3. Mark a whole table as public data {#flow-3}

1. You open the settings of `lawyer`.
2. You choose Public data for the table and give the reason once.
3. The page says how many columns this decides, and which it leaves alone
   because a person already decided them. You confirm.
4. The decided columns read Public data and Reviewed, and Decided by names the
   policy.

### 4. Stop copying a table that others refer to {#flow-4}

1. You open the settings of `customer`.
2. You choose Don't copy. The panel names `orders.customer_id`, which refers
   to the table, and says the settings file needs a fallback for it.
3. You save. `customer` and its columns read Not copied.

### 5. Answer a question {#flow-5}

1. The `email` row says **1 question**.
2. Two spec files give `email` different rules, and the session asks which to
   use. Each one is a button with an example.
3. You keep Hash. The question closes, and History records your answer.

When Ana types a question of her own, you reply in words, or decide the column
and let the page send your decision as the answer.

### 6. Check an outdated decision {#flow-6}

1. The source changed `email` after you decided. The row says Outdated, and a
   card in Settings says what changed.
2. You look at the rows in Preview.
3. You press **Accept again**. The decision keeps its first reason.

The mockup's message has an Undo, which the page leaves out.

![An outdated decision](assets/refine-ui/flow-6-1.png)

### 7. Make a smaller copy {#flow-7}

1. Sizes shows a suggested size: customers from the last 90 days, with their
   orders.
2. You press Change and set the window to 30 days. The estimate counts again.
3. You save. Building the size is a job outside this page.

### 8. Finish and pull {#flow-8}

1. Nothing waits. Review shows the `datadouble refine pull` command. Pulling
   writes to a repository, so it is a command and never a button (C4).
2. After the pull, the card and the status bar say so.

![Pulled](assets/refine-ui/flow-8-2.png)

## Visual values {#visual}

The look follows Ant Design's default light theme, with a few values of its
own. There is no dark theme. The page's code uses the names below for its
CSS variables and theme tokens, so the design and the code share one set of
names.

### Colors {#colors}

| Name | Value | Used for |
| --- | --- | --- |
| `bg` | `#f5f5f5` | Behind the main area |
| `panel` | `#ffffff` | Panels, tables, cards, fields |
| `head`, `nav-bg` | `#fafafa` | Table heads, the sidebar |
| `ink`, `nav-ink` | `#1f1f1f` | Text |
| `muted` | `#636363` | Second lines, hints, counts |
| `line` | `#e4e4e4` | Dividers and edges |
| `field-line` | `#d9d9d9` | The edge of a field or a plain button |
| `accent-fill` | `#1677ff` | The one main button |
| `accent` | `#1668dc` | Links, the open tab, selected text |
| `accent-press` | `#0958d9` | A pressed main button, a hovered link |
| `accent-soft`, `nav-on-bg` | `#e6f4ff` | A selected row, tool or item |
| `accent-line` | `#91caff` | The edge of the card in focus |
| `ok` | `#237804` | Reviewed, done, live |
| `warn` | `#ad6800` | Needs attention |
| `warn-strong` | `#874d00` | `warn` on a selected row |
| `risk` | `#cf1322` | Real personal data, removing something |

| Soft fill | Fill | Edge |
| --- | --- | --- |
| Good | `#f6ffed` | `#b7eb8f` |
| Warning | `#fffbe6` | `#ffe58f` |
| Risk, as in the real values bar | `#fff1f0` | `#ffccc7` |

The theme sets these soft fills itself. Ant Design works them out from the
main colour, and the design's darker `ok` and `warn` give muddy ones.

What a column holds in the copy has its own colours, for tags:

| Holds | Text | Fill | Edge |
| --- | --- | --- | --- |
| Real | `#59645e` | `#edf1ee` | `#d3dbd6` |
| Fake | `#1d5fc4` | `#e4edfc` | `#a9c4f2` |
| Hash | `#6b3fc9` | `#efe8fc` | `#cdbcf3` |
| Waiting on an answer | `#a8400a` | `#fdebdd` | `#f2b78f` |

In Rules and the tree, a value the copy replaces is plain text in `ok`, and a
real one is in `ink` or `muted`. The link icon of a foreign key is `#0b7285`,
and the edge of a finished card is `#a6ddbf`.

### States {#states}

| State | Value |
| --- | --- |
| Keyboard focus | A 2 px solid `accent` ring, 2 px outside the control |
| Main button | Hovered `accent`, pressed `accent-press` |
| Row, item or plain button | Hovered black at 4%, pressed black at 15% |
| Selected row, hovered | `#bae0ff` |
| Disabled | Text black at 25%, fill black at 4%, edge `field-line` |
| Field | Fill `panel`, edge `field-line`, and the focus ring |
| Behind a dialog | Black at 45% |

Ant Design's own focus ring is blue at 10%, which is too faint to find by
keyboard. Its main button gets lighter on hover, which drops white text to a
contrast of 3 to 1. Going darker keeps it above 5 to 1.

Menus, pop-ups and dialogs share one shadow:

```css
box-shadow:
  0 6px 16px 0 rgb(0 0 0 / 8%),
  0 3px 6px -4px rgb(0 0 0 / 12%),
  0 9px 28px 8px rgb(0 0 0 / 5%);
```

### Motion {#motion}

A hover takes 0.1 s, a pop-up 0.2 s and a panel 0.3 s. When the system asks
for reduced motion, nothing moves.

### Type {#type}

The page uses Inter. The build writes its `.woff2` files beside the script, and
the session serves them, which means adding `.woff2` to the file types it
knows. Inter's licence goes in the notices file.

| Style | Weight and size | Used for |
| --- | --- | --- |
| Title | Semi Bold 16/24 | Panel titles, the open table's name |
| Body strong | Medium 14/22 | Column names, active items |
| Body | Regular 14/22 | Everything else |
| Synthetic value | Italic 14/22 | A synthetic value |
| Small strong | Medium 12/20 | Group heads |
| Small | Regular 12/20 | Counts, hints |
| Code | 12/20, the system's monospace font | Hashes, SQL, commands |

### Sizes and spacing {#spacing}

Spaces are 4, 6, 8, 12, 16 or 24 px. Corners are 6 px, and dots, avatars and
badges are round.

| Part | Height or size |
| --- | --- |
| Icon | 14 px |
| Tree row | 28 px |
| Control, sidebar item | 32 px |
| Table row, bar of tabs or filters | 40 px |
| Panel header | 48 px |

### Icons {#icons}

Icons are 14 px, in one colour. They come from Ant Design's icon set through
the `@ant-design/icons` package (E6). These are the names in use:

- areas: `table`, `filter`, `database`, `console-sql`, `team`, `undo`;
- the tree: `folder`, `key`, `link`, `number`, `font-size`, `calendar` for
  dates and times, `down`, `right`;
- statuses: `message` for a question, `sync` for outdated, `info-circle` for
  suggested, `exclamation-circle` for unresolved, `check` for reviewed,
  `stop` for not copied, `lock` for locked;
- tools: `check-square` for Review, `message` for Questions, `history` for
  History, `setting` for Settings;
- controls: `search`, `close`, `loading`, `shrink`, `logout`.

Sizes has an icon drawn for this project, three nested squares. It is an SVG
file in the source's `icons/` folder, along with any icon from another set, and
a notices file there gives each one's source and licence (A7). The build turns
these files into components in the script, so the session serves no SVG files:

```svg
<svg width="14" height="14" viewBox="0 0 14 14" xmlns="http://www.w3.org/2000/svg">
  <path fill-rule="evenodd" clip-rule="evenodd" d="M1 1H13V13H1V1ZM2.1 2.1H11.9V11.9H2.1V2.1ZM2.1 5H9V11.9H7.9V6.1H2.1V5ZM2.1 9H5V11.9H3.9V10.1H2.1V9Z"/>
</svg>
```

## How the page is built {#build}

[Decision 420](decisions.md#decision-420) covers the choice of React and Ant
Design. This section has what a builder needs to know.

### Code {#code}

- The page is React components in strict TypeScript, built with Vite (A1, A2,
  E2, E3). Its source is `core/ui`: `src/model` has the rules, `src/api` the
  requests, `src/session` the state the parts of the page share, and
  `src/views` and `src/parts` the components.
- The rules for statuses, counts and the tree are plain TypeScript modules
  with no React in them, with their own tests in `core/ui/test` (E5).
- `make test-js`, which `make check` runs, builds, lints, type-checks and
  tests the page. Dependabot watches the npm packages.
- `make page` builds the page into `core/src/datadouble/survey/page`, which
  git ignores. The release workflow and the image's build run it first, so
  every released package and image has the page. Someone who works from a git
  checkout runs it once (E4). Until then the session answers 404 at `/` with
  that instruction, and the API works.
- A generated notices file beside the built page has the licence of every
  package in the bundle.
- The session serves files by a flat name, `/ui/{name}`, so the build writes
  its output with no folders.

### Styles and the security policy {#csp}

The session's Content-Security-Policy allows the page's own files only, with
no inline script and no inline style (E1). Ant Design writes `<style>`
elements into the page as it runs, and the policy blocks them. A trial page
under the same policy found an arrangement that needs no exception. The trial
used Ant Design 6.7.5, React 19 and Chromium, and covered a menu, tabs, a
tree, a virtual table, forms, pop-ups, messages, dialogs and a drawer. It
ended with no blocked style and the design's theme in place. It has three
parts:

1. **The styles are a file.** A build step runs `extractStyle()` from
   `@ant-design/static-style-extract` with the page's theme and writes one
   stylesheet. The `antd.css` in the package has only the default theme.
2. **What Ant Design still writes goes nowhere.** `zeroRuntime` in the theme
   stops the component styles, but Ant Design still writes a `<style>` element
   for each component's variables. A `StyleProvider` whose `container` is an
   element outside the document catches them. The stylesheet already has those
   variables, so the theme sets a fixed `cssVar.key` that both share.
3. **Dialogs don't lock scrolling.** A dialog or drawer writes one more
   `<style>` element to stop the page behind it from scrolling. The build
   replaces that module, `useScrollLocker` in `@rc-component/portal`, with an
   empty one. The page's regions scroll by themselves and its body never
   does, so nothing is lost. The build fails if the module is not found, so
   an upgrade can't bring the element back.

`@ant-design/cssinjs` has to be the same version Ant Design uses. With two
copies in the bundle, the provider has no effect.

One control doesn't work under the policy. A text area with `autoSize` writes
its height into a `style` attribute, which the policy blocks. The page's text
areas grow with the CSS property `field-sizing: content` instead. A browser
without that property shows a text area of a fixed height that scrolls.

`make test-page` opens every part of the page in a browser under the real
policy, on a session over an invented shop. It opens dialogs, menus and
messages, and fails on anything the policy blocks and on any error. CI runs
it on every pull request.

In the trial, the script was 1.0 MB (316 kB compressed) and the stylesheet
983 kB (108 kB compressed). The session doesn't compress its files today.
Extracting only the components the page uses makes the stylesheet smaller.

## What 0.5.0 leaves out {#left-out}

- **The assistant panel.** After a judge pass, every column already has a
  verdict and a suggestion, and Preview shows synthetic values. Its useful
  action, Try on sample, moves to Settings (D11, E13). `POST /assistant` stays
  in the API.
- **The Code area and Used by code.** The design had both. Coding agents read
  the application's code instead, and a suggestion's Why shows the file, line
  and commit it cites ([decision 426](decisions.md#decision-426)).
- **A control for a reference's fallback.** Only the settings file holds one.
  Setting it from the page needs a decision about where the survey keeps it
  (C2).
- **A pull button** (C4).
- **An inbox** (E8).
- **Messages to people** who aren't on the page.
- **A dark theme.**
