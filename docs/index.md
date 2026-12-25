---
hide:
  - navigation
  - toc
---

# Datadouble

**Realistic, safe copies of production data for development and testing.**

## The problem {#the-problem}

Developers and test systems work best with data that behaves like
production. It should have realistic volumes, the odd cases real users
create, and intact relationships between records. But it must not hold real
people's data. Without a tool built for that, teams settle for one of three
poor answers:

- **Fixtures that rot.** A set of records written by hand and checked in
  beside the code is quick to start with. Then the schema changes and the
  fixtures don't. Every commit that changes the schema has to change the
  fixtures to match, and over time they fall behind. Fixtures also miss
  the sharp edges. It is very hard to invent data that hits every odd
  boundary case a system has. Customers and users produce those cases
  without trying, and with some enthusiasm. That is why most teams end up
  wanting production data.
- **Copies that leak.** A copy of production, cleaned by a script someone
  wrote once. The script covers the columns that existed when it was
  written. The next column of email addresses goes out untouched, and real
  people's data ends up on a laptop.
- **Subsets that break.** Production holds terabytes, so someone copies a
  slice. Take some orders without their customers, and the copy fails the
  first time an application reads it.

A typical estate makes all of this harder, since it mixes relational
databases, document stores, search indexes, SaaS systems and plain files.

## What Datadouble does {#what-datadouble-does}

Datadouble builds a **golden image**: a small, anonymized, verified copy of
a production system. It builds the image inside production, where it reads
a consistent subset of the source, replaces the personal data, and checks
the result for any that is left. Only then does the image leave production.
Outside, Datadouble stamps out as many disposable copies of it as people
need.

A team describes what it wants in a **spec**, a YAML file. To write the
spec for a large database, Datadouble surveys the source and works through
it with the team, a table and a column at a time, so that nobody has to
read thousands of columns cold.

## A simple spec {#a-simple-spec}

Picture a small online shop on PostgreSQL. Its `customers` place `orders`,
each order has `order_items` that point at `products`, and an `events` table
logs what happens on the site. This spec builds a copy of the shop holding
the last 30 days of customers and everything that goes with them:

```yaml
name: shop
sources:
  app:
    engine: postgres
    connection:
      dsn:
        env: SHOP_DSN
exclude:
  tables:
    - "tmp_*"
subset:
  seeds:
    customers: "created_at >= :as_of - interval '30 days'"
  follow:
    down:
      - customers -> orders
      - orders -> order_items
anonymize:
  customers:
    name:
      faker: name
    email:
      faker: email
      unique: true
    notes:
      scrub: [email, phone_number]
  events:
    ip_address:
      fixed: "0.0.0.0"
runtime:
  docker: {}
store:
  - filesystem:
      path: /srv/datadouble/store
```

Here is what each part says:

| Part | What it says |
|---|---|
| `name` | The spec is called `shop`. Every image it builds is named after it. |
| `sources` | Read one PostgreSQL server, called `app`. Its connection string comes from the environment variable `SHOP_DSN`, so the spec holds no password and is safe to commit. |
| `exclude` | Leave out every table whose name starts with `tmp_`. |
| `subset.seeds` | Start from the customers who signed up in the 30 days before the build. `:as_of` is the moment the build started. |
| `subset.follow` | Follow references down from those customers to their orders, and from the orders to their items. Parents always come along, so the products the items point at are copied too. |
| `anonymize` | Replace each customer's name and email with fakes, and the emails stay unique. In free-text notes, replace any email or phone number and keep the rest of the text. Set every IP address in `events` to `0.0.0.0`. |
| `runtime` | Start the database software the build needs in Docker containers. |
| `store` | Keep the finished image in a directory. |

The build then checks the image for any personal data the rules missed,
and fails if it finds some. The [quickstart](using/quickstart.md) builds a
spec like this one on your own machine, step by step.

## The ideas behind it {#concepts}

Each of these has a section on the [concepts](concepts.md) page, and a page
of its own.

**[Sources](concepts.md#sources).** A source is a system the spec reads,
such as one PostgreSQL server. Datadouble reaches each engine through an
adapter, and covers PostgreSQL, MySQL, SQL Server, Oracle, MongoDB, Redis,
Elasticsearch, OpenSearch, Salesforce and file trees. A reviewed record of
the source's tables and columns, the catalog lock, stops a build from
copying a column nobody has looked at.

**[Sizes and subsets](concepts.md#sizes-and-subsets).** Seeds choose the
starting rows, and Datadouble follows references from them so the copy
holds together. A pipeline has one spec per size, such as a small copy for
a laptop and a larger one for QA, and the smaller extends the larger.

**[Anonymization rules](concepts.md#anonymization).** Each column that
holds personal data gets a rule: a fake, a hash, a fixed value, a null, an
expression, or a scrub that replaces what it finds inside text. Fakes are
deterministic, so joins on a faked column still match.

**[Verify and the PII scan](concepts.md#verify).** Before an image is
stored, the build restores it and checks it. The PII scan reads every value
and fails the build on personal data that no rule replaced and no one
allowed.

**[The privacy boundary](concepts.md#boundary).** Real personal data stays
on the machines your organization lets it reach. Datadouble reads sources
only there, and only a verified image or a survey, which holds no real
values, crosses out.

**[The build](concepts.md#build).** A build runs in stages, from `plan` to
`store` inside the boundary, then `promote` to cross it, then `fetch`,
`replicate` and `announce` outside. Each build makes a new generation of
the golden image, and copies are made from it.

**[Surveys](concepts.md#surveys).** A survey holds what is known and
decided about a pipeline's source: facts, decisions, open questions, and
who did what and why, in a log that holds no real values. The pipeline's
specs are rendered from it.

**[Refine sessions](concepts.md#refine).** A refine session holds a survey
inside the boundary while people and agents work on it, through a web view,
an API and an MCP server. Agents propose, people decide, and every answer
about the data comes back as counts, kinds and synthetic examples.

## Writing a spec for your own database {#your-own-database}

A spec for a two-table database is easy to write by hand. A spec for a
production database with hundreds of tables is not. Datadouble writes the
first draft for you and helps you review it:

1. `datadouble survey` reads the source inside your privacy boundary, has a
   judge model say which columns hold personal data, and makes a first,
   unreviewed pass at every decision.
2. `datadouble refine serve` shows that pass in a web view. Each table and
   column says what a build will do with it and who said so, and the ones
   that wait for a person are marked.
3. You confirm what is right, change what isn't, and answer what the
   survey couldn't decide, with an assistant that proposes rules and a
   preview of the rows that shows no real values.
4. `datadouble refine pull` writes the reviewed specs, and the survey
   behind them, into your repository.

<figure markdown="span">
  ![The refine web view on an invented online shop: the tabs along the top, the tree of tables and columns on the left with a status on each row, and a column's handling and the assistant on the right](assets/refine/regions.png)
  <figcaption>The refine web view, its regions numbered. The tree on the left says what a build does with each table and column; the pane on the right is where you decide.</figcaption>
</figure>

<figure markdown="span">
  ![The handling form for customers.email: facts as chips, the survey's fake email rule with a Confirm button, and the ten handling methods as cards with Fake outlined as the judge's suggestion](assets/refine/column-detail.png)
  <figcaption>Deciding one column: the facts the survey found, its first-pass rule with Confirm, and the judge's suggestion outlined among the choices.</figcaption>
</figure>

[Writing a spec with survey and refine](using/survey-and-refine.md) walks
through it from nothing to a built image, and names every part of the web
view.

## Where to go next {#next}

- To see a build end to end, follow the [quickstart](using/quickstart.md).
- To write the specs for a real database, read
  [writing a spec with survey and refine](using/survey-and-refine.md).
  For the detail behind each step, read
  [surveying a pipeline's source](using/survey.md) and
  [AI-assisted surveys](using/ai-assisted-survey.md).
- To look something up, use the [spec reference](using/spec-reference.md),
  the [CLI reference](using/cli-reference.md), and the reference pages on
  [the survey format](survey-format.md), [inquiries](inquiries.md),
  [rendering](survey-rendering.md), the
  [refine session API](using/refine-api.md),
  [anonymization](anonymization.md) and [subsetting](subsetting.md).
- To understand the design, read the [requirements](requirements.md), then
  the [architecture](architecture.md).
- To see why things are the way they are, read the
  [decision log](decisions.md).
- For coding agents and other tools, [`llms.txt`](llms.txt) lists the key
  pages with a line about each.
