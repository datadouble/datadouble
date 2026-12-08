---
name: datadouble-discover
description: Work out what a Datadouble spec should say about a large or unfamiliar database - which tables to exclude or keep structure-only, how big each size (laptop, QA, staging) should be, which columns hold personal data the spec doesn't cover (JSON and free text included), and which undeclared references hold - by running datadouble discover and reading its value-free bundle with the person. Use for a first spec on a production database, a spec that copies far too much, or "what personal data are we missing?".
---

# Discovering what to copy

Follow `../RULES.md` throughout.

`datadouble discover` profiles a spec's sources with small, read-only
queries and writes evidence: counts, classes and shapes, plus suggested spec
changes. You read the evidence, ask the person what only they know, propose
changes, and check them. Datadouble gathers the evidence and guards the
values; you never query the source yourself (rule 6).

## 1. Get a bundle, at the profile level

Discover needs a spec with `name` and `sources`; if there is none, write that
much (with the `datadouble-spec` skill) first. Discover reads the source, so
it runs only where the operator marked the machine inside the production
boundary (`DATADOUBLE_BOUNDARY=inside`); never set the mark yourself
(rule 5).

- **Inside the boundary:** run
  `datadouble discover --spec <spec> --output <dir>`. It writes
  `bundle.json`, `summary.md`, `suggested.yml` and `sizes/*.yml`.
- **Outside it:** ask the person to run that command on a machine inside the
  boundary and share `bundle.json` (or the whole output directory). At the
  profile level nothing it writes holds a data value, so they may share it
  with you.

Discover supports MySQL and PostgreSQL. For any other engine it fails with
`discover_failed`; say so and fall back to `datadouble lock` and the lock's
table and column names.

A run with `outcome: warning` skipped queries that failed or ran past
`--timeout` (listed in `skipped`, each with its reason); the affected numbers
are estimates or missing. A permission failure names what the account can't
read; suggest a longer `--timeout` only if timed-out numbers matter.

`samples.json` from an earlier sample-level run is removed by every run, so
an output directory from a `profile` run holds no values.

## 2. Read the bundle

`bundle.json` is your input. Read `docs/using/discover.md#bundle` for every
field rather than guessing. The parts that drive decisions:

- **`gaps`**: columns that look personal, are copied with their rows, and
  have no rule. `high` means sampled values matched a detector; `review`
  means only the name, or the classes inside a JSON column, suggest it. Treat
  `review` as a question, not a finding: `products.name` is not personal,
  `contacts.name` is.
- **`tables[].columns[].json_paths`**: key paths inside JSON columns with the
  classes of their values (`email`, `phone`, `ipv4`, `ip-address`, ...). A key shown as
  `<email>` or `*` looks like data, or is in fewer than 10 sampled documents
  (or 1% of them): the document may use names or IDs as keys. Don't guess
  what they are.
- **`sizes`**: rows and bytes per time window, cutting every copied table
  with a time column to the window and copying the rest whole. They count
  each table's own rows only; parents of copied rows add more.
- **`references`**: undeclared references with `checked` and `matched`
  counts. Only those at 95% or more are in `suggestions.virtual_fks`.
- **`tables[].clutter`** and **`stale`**: names that look like backups or
  tests, and tables not written for a year. Lookup tables, such as
  `countries`, are often stale and still needed.

## 3. Ask the person what only they know

Ask these, in this order, and wait for answers:

1. **Sizes.** Which copies do they want, for whom, and how small: a laptop
   copy, a QA copy, a staging copy with every row? Show the `sizes` table so
   they can pick windows with the bytes in front of them.
2. **Which tables the application reads.** Search the application's
   repositories for each large, clutter or stale table's name (and its
   model or class name) before asking; report which ones nothing seems to
   read. Never exclude a table on the bundle alone: excluding is the
   person's call (rule 4).
3. **Keep, empty or fake.** For each large table: keep its rows (cut by the
   seeds), keep it structure-only, or exclude it. For each gap: anonymize
   (which kind of fake value), null it, or keep it real because it isn't
   personal (then it needs no rule; say so in your summary).
4. **Which countries the data comes from.** Set `verify.pii_scan.locales`
   to one locale pack per country (`us`, the default, and `gb` exist). The
   scan only knows the phone numbers and national IDs of the packs listed,
   and fakes come from the first. Discover's own signals use the `us`
   pack's detectors, so a UK number or a National Insurance number in the
   sample isn't flagged: if the person names a country with no pack, say
   so, and give its phone and ID columns rules regardless.

## 4. Propose rules that keep the copy consistent

Start from `suggested.yml`, but write each change into the spec yourself,
in block style (rule 7), keeping the person's comments and order:

- **Faker rules, not constants, for anything that identifies someone.**
  Faker values are deterministic per input, so the same email becomes the
  same fake email in every table and joins still match. A constant such as
  `'redacted'` breaks joins and uniqueness.
- **The same faker kind for the same data everywhere**, so a value copied
  into several tables stays one value.
- **JSON columns:** use a `paths` rule, with the same faker kinds as whole
  columns, so a person's email inside JSON gets the same fake as in its own
  column. Never use `JSON_SET` expressions or hooks for this. The
  suggestions name only paths the bundle shows; for a path under `*` or
  `<email>`, ask the person to name it, or to confirm a wildcard, before you
  write it. Null the whole column only if nothing reads it.
- **Free text** (`notes`, `comments`): use `scrub` with the kinds the text
  holds, from `email`, `phone_number`, `credit_card` and `national_id`; it
  keeps the rest of the text. It doesn't find names, addresses or IBANs, so
  text that may hold those needs `null`, `faker: text` or an expression,
  unless the person says it holds no personal data.
- **Generated columns** take no rule; the plan refuses one (decision 153).
  Put the rule on the source columns the lock's `generated_from` names; the
  copy recomputes the generated column. The gap names them.
- **Keys** take no rule (decision 52): exclude the table, keep it
  structure-only, or rewrite the key in a hook.
- **Seeds:** a realistic size seeds a few root tables and follows references
  down from them. The `sizes/*.yml` seeds cut every table on its own clock;
  use them to choose windows, not as the final subset.
- **Sizes are specs that extend the base spec** (see the `datadouble-spec`
  skill and `docs/using/spec-sizes.md`), each with its own `name` and lock.

Show the person only aggregates and made-up examples: "412 of 1,000 sampled
values look like phone numbers", "an email such as `ann@example.com` becomes
a fake one". Never quote a value from the source, even one you saw at the
sample level.

## 5. The sample level, only when the person asks for it

Some questions need real values: what a free-text column holds, what a JSON
field means. Then, and only when the person asks for it, the sample level
writes a few rows per table to `samples.json`:

```
datadouble discover --spec <spec> --output <dir> --level sample \
    --acknowledge-destination "<where the values will go>"
```

- Follow `datadouble-sensitive-data` first. It finds which model endpoint
  this conversation runs on and asks the person whether that endpoint is
  approved for the source's data. Without a yes, don't use the sample level
  here: the person runs it and reads `samples.json` themselves, or moves the
  question to an approved endpoint.
- The person names the destination, in their own words: where `samples.json`
  will be read, such as this conversation's model endpoint and account.
  Never fill it in, suggest wording that sounds approved, or run the sample
  level on your own initiative.
- Datadouble refuses the sample level without the acknowledgment, records it
  with the user and time in the bundle, and keeps values out of every file
  but `samples.json`.
- Read only the tables and columns the open question needs. Don't copy
  values into the spec, the summary, commit messages or anything else you
  write; describe what you learned in general terms.
- Tell the person to delete `samples.json` once the questions are answered.

## 6. Check what you changed

Run `datadouble spec --spec <spec>` to see the merged result, then
`datadouble plan --spec <spec>` (rule 2). Plan reads the source too, so the
same boundary applies. A strict-mode failure for a new column means a
decision is still open: show it to the person (see `datadouble-spec`).
Running discover again shows the remaining gaps; the ones the person chose
to keep real will stay listed, and that is expected.

Finish with a short summary: the sizes chosen, the tables excluded or kept
structure-only and why, the rules added, the gaps deliberately left, and any
question still open.
