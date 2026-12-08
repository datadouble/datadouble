<img src="docs/assets/logo.png" alt="" width="96" align="right">

# Datadouble

**Realistic, safe copies of production data for development and testing.**

Datadouble extracts data from production systems, cuts it down to a relationally
consistent subset, anonymizes it, verifies the result, and publishes it as a
"golden image" that can be stamped out into as many disposable copies as you need.

It is built around pluggable adapters, so the same pipeline works across very
different systems:

| Kind | Initial targets |
|---|---|
| Relational | PostgreSQL, MySQL, Microsoft SQL Server, Oracle |
| Document / key-value | MongoDB, Redis |
| Search | Elasticsearch, OpenSearch |
| Files | Filesystem trees |
| SaaS | Salesforce |

> **Status: early releases.** Version 1 is built to [the v1 plan](docs/v1-plan.md)
> and still in review. Each [release](https://github.com/datadouble/datadouble/releases)
> publishes the packages to PyPI and a signed image to
> `ghcr.io/datadouble/datadouble`. Until 1.0, a release may change the spec
> format or the commands; the [changelog](CHANGELOG.md) says how.

## Why

Developers and test systems need data that behaves like production: realistic
volumes, real edge cases, intact relationships. They must not get real people's
data. Existing tools tend to cover one engine well (usually PostgreSQL), or are
commercial platforms. Datadouble aims to be the open, pluggable toolkit that
covers the whole estate.

## AI-assisted discovery

Every column that holds personal data needs an anonymization rule before a
copy leaves production, and the column nobody noticed is how real data leaks.
Pattern detectors find emails and card numbers, but not a person's name in a
column called `contact`, and they can't tell a `name` column that holds
companies from one that holds people.

`datadouble discover` can hand that search to a generative model your
organization runs inside the production boundary, such as a Llama or Qwen
model behind an OpenAI-compatible API. Discover shows it each table's schema
and a sample spread across the table, and the model says which columns hold
personal data, of what kind, and how sure it is. Discover turns that into
suggested rules. A reviewer checks a judged list instead of reading thousands
of columns cold, and a second reader catches the column they would have
skimmed past.

The model answers with a kind from a fixed list and a confidence for each
column. Discover drops anything else in the answer, so no value comes back
out, and discover's output holds no values. Without a model,
discover still runs on patterns and names, and says its suggestions are best
effort. Read [AI-assisted discovery](docs/using/ai-assisted-discovery.md).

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
- **AI-assisted discovery** has a generative model inside the boundary judge
  every table for personal data before the spec is written (above).

Documentation: <https://datadouble.tightlinesoftware.com/> (published with
version 1).

## Design documents

- [Requirements](docs/requirements.md)
- [Architecture](docs/architecture.md)
- [Subsetting](docs/subsetting.md)
- [Anonymization](docs/anonymization.md)
- [Excludes and strict mode](docs/excludes-and-strict-mode.md)
- [Jailer compatibility](docs/jailer.md)
- [CI/CD integration](docs/ci-cd.md)
- [Agent skills](docs/agent-skills.md)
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
