<img src="docs/assets/logo.png" alt="" width="96" align="right">

# Datadouble

**Realistic, safe copies of production data for development and testing.**

Documentation: <https://datadouble.tightlinesoftware.com/>

## The problem

Developers and test systems need data that behaves like production:
realistic volumes, real edge cases, intact relationships. They must not get
real people's data. Without a tool built for that, teams end up with
fixtures that rot as the schema moves on, copies of production that leak
the one column the cleaning script didn't know about, or slices of
production that break the first time an order is missing its customer.

Datadouble extracts data from production, cuts it down to a relationally
consistent subset, anonymizes it, verifies the result, and publishes it as
a **golden image** that can be stamped out into as many disposable copies
as you need. Only the verified image leaves production.

## A simple spec

A team describes what it wants in a **spec**. This one copies the last 30
days of customers of an online shop, with their orders and the items in
them, and replaces the personal data:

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

The source's connection string comes from an environment variable, so the
spec is safe to commit. The seed picks the starting rows, and Datadouble
follows references from them, always pulling in parents so that no
reference points at nothing. The rules give each customer a fake name and
email, replace emails and phone numbers inside free-text notes, and set
every IP address to one value. Before it stores the image, the build scans
it for personal data the rules missed and fails if it finds any. The
[home page](docs/index.md#a-simple-spec) explains each line.

## The ideas

The [concepts](docs/concepts.md) page explains each of these in a few
paragraphs:

- **[Sources](docs/concepts.md#sources)**: the systems a spec reads, through
  one adapter per engine, and the catalog lock that stops a build from
  copying a column nobody has reviewed.
- **[Sizes and subsets](docs/concepts.md#sizes-and-subsets)**: seeds and the
  references followed from them, filtered at the source, with one spec per
  size of copy.
- **[Anonymization rules](docs/concepts.md#anonymization)**: fakes, hashes,
  fixed values, nulls, expressions and scrubbing inside text, applied per
  column and per JSON path.
- **[Verify and the PII scan](docs/concepts.md#verify)**: every image is
  restored and checked, and the scan fails the build on personal data that
  no rule replaced.
- **[The privacy boundary](docs/concepts.md#boundary)**: real data stays on
  the machines allowed to hold it, and only a verified image or a survey
  crosses out.
- **[The build](docs/concepts.md#build)**: the stages from `plan` to
  `promote` inside the boundary, and `fetch`, `replicate` and `announce`
  outside.
- **[Surveys](docs/concepts.md#surveys)** and
  **[refine sessions](docs/concepts.md#refine)**: what is known and decided
  about a source, kept in a log with no real values, and the session where
  people and agents work through it.

## Writing a spec with survey and refine

The spec above is easy to write by hand. One for a production database
with hundreds of tables is not. `datadouble survey` profiles the source
inside your privacy boundary and makes a first pass at every decision,
with a generative model judging which columns hold personal data. A refine
session shows that pass in a web view, where you accept, change or ask
about each table and column, and agents can propose with you. Neither the
people nor the agents see a real value. `datadouble refine pull` writes
the reviewed survey and specs into your repository.
[Writing a spec with survey and refine](docs/using/survey-and-refine.md)
walks through it from nothing to a built image.

![The refine web view on an invented online shop, its regions numbered: the areas, the tree of tables and columns, the tabs, a table's rules, the review panel, the tools and the status bar](docs/assets/refine/regions.png)

## AI-assisted surveys

Every column that holds personal data needs an anonymization rule before a
copy leaves production, and the column nobody noticed is how real data leaks.
Pattern detectors find emails and card numbers, but not a person's name in a
column called `contact`, and they can't tell a `name` column that holds
companies from one that holds people.

`datadouble survey` can hand that search to a generative model inside your
privacy boundary, such as a Llama or Qwen model behind an OpenAI-compatible
API, or a Claude model your data agreements cover. The survey shows it each table's schema and a sample spread across the
table, and the model says which columns hold personal data, of what kind,
and how sure it is. The survey turns that into first decisions, each one
unreviewed until a person accepts it. A reviewer checks a judged list
instead of reading thousands of columns cold, and a second reader catches
the column they would have skimmed past.

The model answers with a kind from a fixed list and a confidence for each
column. The survey drops anything else in the answer, so no value comes back
out, and the survey holds no values. Without a model, the survey still runs
on patterns and names, and its findings are best effort. Read
[AI-assisted surveys](docs/using/ai-assisted-survey.md).

## Engines

Datadouble is built around pluggable adapters, so the same pipeline works
across very different systems:

| Kind | Initial targets |
|---|---|
| Relational | PostgreSQL, MySQL, Microsoft SQL Server, Oracle |
| Document / key-value | MongoDB, Redis |
| Search | Elasticsearch, OpenSearch |
| Files | Filesystem trees |
| SaaS | Salesforce |

Existing tools tend to cover one engine well, usually PostgreSQL, or are
commercial platforms. Datadouble aims to be the open, pluggable toolkit
that covers the whole estate.

## Shape of the tool

```
plan → extract → load → transform → package → verify → store → promote → fetch → replicate → announce
```

- **Subsetting happens during extract**, pushed down to the source, so multi-terabyte
  databases never have to be copied in full.
- **Every stage writes an artifact with a manifest**, so runs are resumable and
  stages can be chained in a single command.
- **JSON in, JSON out** is the primary interface; the CLI is a thin layer over it.
- **Jailer extraction models (`.jm`) are supported natively**, so subsets can be
  designed in Jailer's GUI and run repeatedly by Datadouble.
- **Ready-made CI/CD integrations** for GitHub Actions, GitLab CI, Jenkins and
  Argo CD. Golden images are built inside production, and only a verified,
  anonymized image ever leaves it.
- **Agent skills** let a coding agent set up any part of a pipeline, or a whole
  pipeline at once, in a team's own repositories. They ship as a Claude Code
  plugin: `/plugin marketplace add datadouble/datadouble`, then
  `/plugin install datadouble@datadouble`.
- **Strict mode** refuses to copy tables or columns that the reviewed catalog
  lock has never listed, the usual way unmasked personal data leaks into test
  copies.
- **AI-assisted surveys** have a generative model inside the boundary judge
  every table for personal data before the spec is written (above).

## Documentation

Start with these:

- [Concepts](docs/concepts.md)
- [Writing a spec with survey and refine](docs/using/survey-and-refine.md)
- [Quickstart](docs/using/quickstart.md)
- [Guides](docs/using/index.md)
- [`llms.txt`](docs/llms.txt), the key pages with a line about each, for
  coding agents and other tools

Design documents:

- [Requirements](docs/requirements.md)
- [Architecture](docs/architecture.md)
- [Subsetting](docs/subsetting.md)
- [Anonymization](docs/anonymization.md)
- [Excludes and strict mode](docs/excludes-and-strict-mode.md)
- [Jailer compatibility](docs/jailer.md)
- [CI/CD integration](docs/ci-cd.md)
- [Agent skills](docs/agent-skills.md)
- [Survey format](docs/survey-format.md)
- [Local development and testing](docs/local-development.md)
- [Prior art](docs/prior-art.md)
- [Version 1 plan](docs/v1-plan.md)
- [External services](docs/external-services.md) (maintainers)
- [Decision log and open questions](docs/decisions.md)

## Development

Requires uv, Docker with Compose, GNU make and actionlint.

```
uv sync            # Python and every development tool
make check         # lint, types and unit tests
make test-integration
make docs
```

See [TESTING.md](TESTING.md).

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Changes are recorded in
[CHANGELOG.md](CHANGELOG.md).

## Licence

[MIT](LICENSE)
