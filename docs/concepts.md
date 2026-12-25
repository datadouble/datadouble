<!-- Copyright (c) 2026- Tight Line LLC -->
<!-- SPDX-License-Identifier: MIT -->

# Concepts {#concepts}

Datadouble rests on a small number of ideas, and every other page of this
site uses them. This page explains each one briefly and links to the page
that covers it in full. It follows the order a team meets them in:

1. what a spec says: its sources, the rows it keeps, the rules that
   anonymize them, and the checks the result must pass;
2. what a build does with the spec: the privacy boundary it works across,
   its stages, and the images it makes;
3. how a team writes the spec in the first place: surveys, refine sessions,
   and the specs rendered from a survey.

## Specs {#specs}

A **spec** is a YAML file that describes one build: the sources to read,
which rows to keep, how to anonymize them, what to check, and where to put
the result. Every Datadouble command reads a spec, and nothing else
configures a build. A spec names its secrets by reference, such as an
environment variable, so it is safe to commit beside the code that uses the
data. The [home page](index.md#a-simple-spec) shows a complete one.

A **pipeline** is the set of specs for one source, one per size of copy,
such as `shop-qa.yml` and `shop-dev.yml`. They share most of their settings,
so a smaller size usually extends a larger one and changes only which rows
it keeps ([sizes and subsets](#sizes-and-subsets)).

The [spec reference](using/spec-reference.md) documents every spec
configuration option.

## Sources {#sources}

A **source** is a system the spec reads, such as one PostgreSQL server. A
spec can read several servers of the same engine, each under its own
snapshot. Datadouble reaches every engine through an **adapter**, the code
that knows that one engine. Adapters also do the other work that depends on
one system: storage, replication, announcing copies, container runtimes and
CI/CD. The core contains no engine-specific logic.

| Kind | Engines |
|---|---|
| Relational | PostgreSQL, MySQL, Microsoft SQL Server, Oracle |
| Document and key-value | MongoDB, Redis |
| Search | Elasticsearch, OpenSearch |
| SaaS | Salesforce |
| Files | Filesystem trees |

A source's **catalog** is what Datadouble learns about it: its tables,
columns and keys, and its other objects, such as views and triggers. The
**catalog lock** is a reviewed copy of the catalog, committed beside the
spec. Each plan compares the live catalog with the lock, and by default
refuses to copy a table or column the lock has never listed. That is
**strict mode**. A new column is the usual way unmasked personal data leaks
into a test copy, so a person has to look at it first.

[Architecture](architecture.md#sources) explains sources in full,
[extensions, plugins and modules](using/source-requirements.md) covers
sources that need more than the bare server, and
[excludes and strict mode](excludes-and-strict-mode.md) covers the lock.

## Sizes and subsets {#sizes-and-subsets}

A production database may hold terabytes, and a copy for a laptop or a test
run needs a small part of it. The part must still hold together: if a copy
has an order, it needs the order's customer too.

A spec chooses rows with **seeds**, conditions on one or two tables written
in the source's own language, such as the customers who signed up in the
last 30 days. Datadouble then follows references from those rows. It always
pulls in a row's parents, so no reference points at nothing. It follows
references down to children, such as a customer's orders, only where the
spec asks. References the schema doesn't declare can be added as **virtual
foreign keys**. Datadouble runs the subset at the source, while it reads, so
it never copies the whole database first.

A spec can also leave tables out. `exclude.tables` drops a table from every
image, and `structure_only` copies its structure without its rows. Both take
globs, such as `tmp_*`, called **table patterns**. `exclude` lists patterns
by kind, so it also takes `namespaces`, `functions`, `views` and the other
object kinds, and `requirements`.

A **size** is one spec of a pipeline, with its own seeds. A spec for a
smaller size `extends` a larger one, and its seeds replace the larger
size's seeds for the same tables. So a micro, a QA and a staging copy share
their rules and differ only in how many rows they keep. Each size has its
own catalog lock.

[Subsetting](subsetting.md) explains seeds, references and their policies,
and [spec sizes](using/spec-sizes.md) explains `extends`.

## Anonymization rules {#anonymization}

The rows a build reads are real production data, personal data included.
**Anonymization** rewrites that data so it no longer describes real people.
A spec gives a **rule** per column, and the build applies the rules to its
working copy of the rows before it packages anything. Each rule uses one
method:

| Rule | What it does | Example |
|---|---|---|
| `faker` | Replaces each value with a fake of a kind | `faker: email` |
| `hash` | Replaces each value with a keyed hash, so equal values stay equal | A join key held in a non-key column |
| `null` | Sets the column to null | Free-text notes nobody needs |
| `format_preserving` | Replaces each value with one of the same shape | Card numbers, national IDs |
| `fixed` | Sets one value in every row | `fixed: "0.0.0.0"` for an IP address |
| `expression` | Replaces each value with an engine-native expression over the row, perhaps only where a condition holds | `CONCAT('user-', id, '@example.com')` |
| `scrub` | Replaces the personal data found inside text, and keeps the rest | Support notes, review text |
| `paths` | Applies a rule to each value a JSON path finds inside a JSON document | `$.user.email` |

Fakes are deterministic: the same email becomes the same fake email in every
table, so joins on it still match. A `fixed` value works on every engine
that has column rules, and inside JSON paths, on text, number, boolean,
date and timestamp columns. The plan checks that the value fits its
column's type, length and character set, and refuses it on a column in a
unique index, since two rows would then share it. Datadouble refuses a rule on a primary key or on a column a
reference uses, since changing it would break the reference.

Some changes don't fit one column. A **hook** is a native script the spec
runs before load or after the rules, and it declares the columns it
rewrites under `rewrites`, so the build knows they are handled.

Some columns keep their real values on purpose. A spec says so by giving
them no rule. In a [survey](#surveys), each such column has a decision that
says why:

- `keep_real` keeps real values on purpose, such as staff notes written by
  the organization's own people. It changes nothing the PII scan accepts.
- `false_alarm` says a finding was wrong, such as a product name that looked
  like a person's name. When the [PII scan](#verify) found something, it
  also tells the scan to accept it.
- `public_data` keeps real values that look like personal data but are
  public, such as the names and office phone numbers of the businesses a
  product lists. It needs a reason, and it tells the PII scan to accept the
  kinds of finding its evidence showed.

[Anonymization](anonymization.md) explains every method, hooks, and values
kept on purpose.

## Verify and the PII scan {#verify}

Rules can miss a column, and a hook can write back what a rule replaced. So
the build checks the result before it stores it. The `verify` stage restores
each image into a scratch server and checks that it restores, that its row
counts and references match, and that every assertion the spec lists
returns no rows.

It also runs the **PII scan**. The scan reads every text and JSON value of
the restored image and looks for personal data by its shape: emails outside
reserved domains, card numbers, national identifiers, phone numbers outside
the fictional ranges, and public IP addresses. Inside JSON documents it also
finds names and street addresses under keys that say what they are. The
fakes Datadouble writes fall in ranges the scan accepts. Values kept real on
purpose are listed under `verify.pii_scan.allow`, as `LIKE` patterns per
column or JSON path.

The scan's report gives counts per column and kind, never values
(decision 55). A failing check stops the build, and `promote` refuses any
image that didn't pass.
[Values kept on purpose](anonymization.md#values-kept-on-purpose) describes
the scan.

## The privacy boundary {#boundary}

The **privacy boundary** separates the machines and services your
organization lets real personal data reach from those it doesn't. It starts
with production. Each organization draws its own
([drawing the boundary](ci-cd.md#drawing-the-boundary)).

Datadouble reads a source only on a machine marked as inside the boundary,
with `DATADOUBLE_BOUNDARY=inside` (decision 98). Everything that touches
real data runs there: the build up to `promote`, surveys, and refine
sessions. What crosses out is either a verified golden image, through
`promote`, or a survey, which holds no real values. The people and agents
who write specs usually work outside the boundary, and they never see a
real value from the source.

## The build: stages and images {#build}

A build runs in a series of **stages**. Each stage takes the previous
stage's output, writes its own, and records it in a manifest, so a run that
fails or changes resumes from the first stage that needs to run. The first
half runs inside the boundary. Only a verified image crosses out, through
`promote`. The second half runs outside and turns the image into copies:

<div class="dd-pipeline" role="figure" aria-label="Pipeline stages split across the privacy boundary" markdown>
<div class="dd-zone dd-prod">
<div class="dd-zone-head"><span>Inside the privacy boundary</span><span>real personal data lives here</span></div>
<div class="dd-stages">
<span class="dd-stage">plan</span><span class="dd-arrow">→</span>
<span class="dd-stage">extract</span><span class="dd-arrow">→</span>
<span class="dd-stage">load</span><span class="dd-arrow">→</span>
<span class="dd-stage">transform</span><span class="dd-arrow">→</span>
<span class="dd-stage">package</span><span class="dd-arrow">→</span>
<span class="dd-stage">verify</span><span class="dd-arrow">→</span>
<span class="dd-stage">store</span><span class="dd-arrow">→</span>
<span class="dd-stage dd-gate">promote</span>
</div>
</div>
<div class="dd-crossing">↓ only a <strong>verified golden image</strong> crosses, through the export store ↓</div>
<div class="dd-zone dd-nonprod">
<div class="dd-zone-head"><span>Outside the boundary</span><span>read-only access to the export store only</span></div>
<div class="dd-stages">
<span class="dd-stage">fetch</span><span class="dd-arrow">→</span>
<span class="dd-stage">replicate</span><span class="dd-arrow">→</span>
<span class="dd-stage">announce</span>
</div>
</div>
<div class="dd-ops">Operations on existing images and copies: <span class="dd-stage">claim</span> <span class="dd-stage">release</span> <span class="dd-stage">prune</span> <span class="dd-stage">activate</span></div>
</div>

`plan` works out what to copy, `extract` reads the subset from the source,
`load` puts it into a throwaway **working database**, `transform` applies
the rules, `package` makes the image, `verify` checks it, and `store` keeps
it. `promote` copies the image into an **export store**, the only storage
the non-production side can read, and refuses any image without a signature
the spec trusts. On the other side, `fetch` brings the image in, `replicate`
makes copies of it, and `announce` tells people where those copies are.

The result of a build is a **golden image**: a small, anonymized, verified
copy of the source, ready to copy. A spec can split its tables into **image
groups**, and each group becomes its own image. Every build gets a new
**generation**, a unique ID that all its images share. A **channel**, such
as `latest`, is a named pointer to one generation, which `promote` moves
forward and `activate` can move back. A **copy** is what a developer or a
test uses: a volume or a running server made from the image. In pool mode,
`replicate` keeps copies ready, `claim` takes one for its owner, and
`release` destroys it. `prune` removes old images, and `activate` makes
copies come from another generation that `fetch` already brought in, for
example to roll back.

A few more things hold the build together:

- **The `datadouble` command** runs every stage and operation. JSON in,
  JSON out is its primary interface, and the command line is a thin layer
  over it.
- **CI/CD integrations** for GitHub Actions, GitLab CI, Jenkins and Argo CD
  run the stages as ready-made jobs on both sides of the boundary.
- **Jailer extraction models** are supported natively, so a subset can be
  designed in Jailer's GUI and run repeatedly by Datadouble.
- **Agent skills** let a coding agent set up any part of a pipeline, or a
  whole pipeline at once, in a team's own repositories.

The [quickstart](using/quickstart.md) runs every stage on one machine.
[Architecture](architecture.md#pipeline) describes each stage, and
[CI/CD integration](ci-cd.md) the jobs that run them.

## Surveys {#surveys}

The first spec for a large database is the hardest to write. Someone has to
find out which of hundreds of tables are clutter, how big each copy would
be, which columns hold personal data, and which references the schema
doesn't declare. That takes many rounds of looking and deciding. If what
each round learned lives in spec comments and people's heads, the next round
starts over.

A **survey** keeps all of it in one place, one survey per pipeline. It
holds:

- **facts**: what is known about the source, such as a table's size, what
  a column seems to hold, a judge model's verdict, or a place in the code
  that reads a column;
- **decisions**: what has been chosen, on four channels: each size's seeds,
  each table's or table pattern's **disposition** (keep, copy structure
  only, or exclude), each column's or JSON path's **handling** (a rule, or a
  reason to keep it real), and the references columns make;
- **questions**: what only a person can settle, such as which sizes the
  pipeline needs;
- who did each of these, when, and why.

The survey is one file, `events.jsonl`: an append-only log of events in
which each line holds the hash of the one before. Nothing in it is ever
changed or removed, so it is also the history of every decision. It holds no
real values, only counts, kinds, names and reasoning. So it can leave the
boundary, and a team commits it beside the specs, as `shop.survey/`. A pull
request then shows the spec changes and the reasoning behind them together.

A decision is **proposed**, then **accepted** or **rejected**. An accepted
decision is its channel's current one until another **supersedes** it. When
a fact or decision it rests on changes, it is flagged **stale**, and its
decider is asked to look again. Agents propose, and people decide. A
decision the session accepted itself is **unreviewed** until a person
accepts it, and a decision taken from a hand-written spec is **adopted**,
shown as From spec, until a person confirms it.

`datadouble survey` starts a pipeline's survey. It profiles the source
with small, read-only queries, has a judge model inside the boundary say
which columns hold personal data, makes a first, unreviewed pass at every
decision, and asks about what it can't decide. A pipeline whose specs were
written by hand can start its survey from them instead.

[Surveying a pipeline's source](using/survey.md) explains `datadouble
survey`, [AI-assisted surveys](using/ai-assisted-survey.md) the judge model,
and [the survey format](survey-format.md) every event.

## Refine sessions {#refine}

A survey's first pass is a draft. A **refine session** is where people and
agents work on it until it is right. It is a long-running process inside
the boundary that holds one survey, answers questions about the source's
data as they come, and records every change in the log as it happens. It serves an
HTTP API, a web view and an MCP server on one port, so the people and agents
who drive it can work from outside the boundary.

An **inquiry** is how anyone outside the boundary asks the source for a
fact: how many rows match a condition, what a column holds, what the judge
model says it is, or what a proposed rule would do to sampled values. Its
answer comes back in a fixed shape that has no field a real value could
reach, and becomes facts in the survey.

The person who starts a session is its **owner**. The owner gets a URL that
signs them in, gives other people and agents their own tokens, and is the
one who ends the session. Each person and agent acts with a **role**:

- an **owner** may do everything;
- a **decider** accepts and rejects decisions, answers the questions
  addressed to deciders, and places locks;
- a **contributor** reads, proposes, asks and runs inquiries.

A role can cover the whole survey or part of it, such as decider for
`shop.orders.*` and contributor elsewhere. Where the organization has an
identity provider, people sign in through it with OIDC.

An **agent**, usually a language model, drives a session the way a person
does, through the API or the MCP server `datadouble refine mcp`, with a
token of its own. It acts for a person, its sponsor, and proposes; people
accept. An owner can let an agent accept named kinds of decision, such as a
fake for an email column, and those acceptances show as unreviewed by a
person.

The **web view** is the page a session serves for people. It has a tab for
each kind of thing a survey decides: the schema, sources, sizes, table
patterns, code bases and hooks. Each table and column has one status, such
as Question, Proposed or Unreviewed, and its row says what a build will do
with it and who said so. A person who decides there accepts, rejects,
changes or confirms a decision, and can undo their own changes. A table's
**row preview** shows sampled rows with the rules applied, with every real
value replaced by a made-up one in the same shape unless the owner turns on
real values. [What you're looking at](using/survey-and-refine.md#web-view)
names every part of the page.

The web view's **assistant** answers questions about the subject in view:
it proposes a handling for a column with the judge's one-sentence reason, shows
synthetic values, tries a rule on the sample, or says how the code uses a
column. A person can also ask it in plain words, and it answers with a plan
of the same calls, which runs only when they say so. Each question runs as
an inquiry inside the boundary, for the signed-in person, and its answer
arrives as facts and proposals in the log, like an agent's.

Several people and agents work on one survey at once, so a session keeps
them out of each other's way:

- Every write names the version of the subject it read, and a write to a
  subject that has moved on is refused with what changed.
- A **claim** says a driver is working on a subject, so others don't do it
  twice. Claims are advisory and expire.
- A **lock** says a decision is settled. Changing it needs the person who
  locked it or an owner, and a proposal against it becomes a question to
  them.
- A **policy** is a rule stated once that decides many subjects, such as
  "staff names stay real". Only a person accepts one. It decides every
  subject it selects that no person decided, and new ones as they appear,
  and replacing it flags every decision it made for review.
- A **budget** limits how much each actor may read from the source: scan
  inquiries an hour, rows read and judge calls. An inquiry over budget is
  refused.

[Running a refine session](using/refine.md) explains sessions in full,
[inquiries](inquiries.md) every kind of inquiry, and the
[refine session API](using/refine-api.md) every endpoint.

## Rendering specs from a survey {#rendering}

Builds don't read the survey. They read specs. So a survey's accepted
decisions become spec files, one per size, by **rendering**. The survey owns
the settings that describe the source's shape: each size's `extends`,
`name` and seeds, `exclude.tables` and `structure_only`, `anonymize`,
`verify.pii_scan.allow` and `subset.virtual_fks`. Everything else, such as
the sources, the references to follow, hooks and stores, is written by
hand, and rendering never changes it.

Rendering writes into the existing spec files and keeps every line it
doesn't own, comments included. Each line it writes has a comment with its
decision's reasoning and id, and says "unreviewed" until a person has
accepted the decision. A reader of the spec sees why each setting is there,
and which settings no person has looked at.

Hand edits still work. When someone edits a spec between sessions, the next
session compares the files with what the survey renders, and proposes each
difference for a person to decide. This is called **drift**.
`datadouble refine pull` fetches the survey from a session and renders the
specs into a checkout, for the driver to commit.

[Rendering specs from a survey](survey-rendering.md) explains rendering and
drift.
