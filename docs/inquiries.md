# Inquiries {#inquiries}

The people and agents who decide what a pipeline copies, and how it
anonymizes, work outside the privacy boundary. They never see a real value
from the source. Yet every decision they make rests on facts about the data:
how many rows a condition selects, what a JSON column holds, whether a rule
will survive a build. An **inquiry** is how they ask for one of those facts.

An inquiry runs inside the boundary, against the source's read-only
profiling session. Its answer comes back in a fixed shape, and becomes one or
more facts in the pipeline's [survey](survey-format.md). This page covers:

1. the kinds of inquiry and what each answers;
2. why no answer can carry a real value;
3. `try_rule`, which tries an anonymization rule without a build;
4. how an answer becomes facts in the survey.

The `datadouble.survey.inquiries` module of the core library implements
inquiries. No command runs them yet.

## The kinds of inquiry {#kinds}

There are seven kinds. Each takes a subject key, the name a survey files
facts under (see [subject keys](survey-format.md#keys)), and a few
parameters.

| Kind | Asks | Subject | Answer |
| --- | --- | --- | --- |
| `count` | How many rows match a condition | table | A `count` fact: the number, and the condition. |
| `shape` | What a column or JSON path holds | column, JSON path | A `shape` fact for the subject, and one for each JSON path inside it. |
| `distinct` | How many distinct values, and how skewed | column, JSON path | A `distinct` fact: counts only. |
| `verdict` | What the judge model says the subject holds | column, JSON path | A `verdict` fact for the column and each of its paths, or for the one path. |
| `example` | What a verdict is about | column, JSON path | An `example` fact: one value the judge invented. |
| `try_rule` | What a proposed rule does to sampled values | column, JSON path | A `rule_trial` fact: problems, as counts. |
| `references` | Which other columns hold the subject's values | column | A `reference` fact per candidate: values checked and matched. |

The facts are the ones the [survey format](survey-format.md#facts)
describes. The rest of this section explains each kind.

### count {#count}

`count` counts a table's rows, every row or those that match a condition.
The condition is SQL the driver writes in the engine's own language, as a
spec's seeds are, with `:as_of` standing for the time the inquiry runs:

```sql
created_at >= :as_of - INTERVAL 90 DAY
```

The engine runs it in the profiling session, which is read-only and has a
per-query time limit.

### shape {#shape}

`shape` samples a column, as `discover` samples it, and reports what the
sample holds: values read, nulls, counts per value class (such as `email`,
`date` or `short-text`) and per PII detector, the shortest and longest
length, and how many values read as prose.

For a text or JSON column, `shape` also reports every JSON path it finds in
the sampled documents, each with a shape of its own. Paths are named as
`discover` names them, so a key that looks like data, such as an email
address used as a key, shows as `[*]` rather than as itself. A path that
holds a string in some rows and an array in others shows as two paths,
`$.phone` and `$.phone[*]`. That difference is what breaks a `paths` rule at
build time, so `shape` is the first place to see it.

Asked about one JSON path, `shape` reports that path and the paths nested
inside it.

### distinct {#distinct}

`distinct` reports how many distinct non-null values a column or JSON path
holds in a sample, and how often the most common ones occur, most common
first. It never says which values they are. A column where a few values
cover most rows, such as a status or a state, has a steep list of
frequencies; a column of identifiers has a flat one.

### verdict {#verdict}

`verdict` asks the judge model, the generative model the machine's model
list names (see
[choosing the models](using/choosing-models.md)), what the subject holds. The
judge reads the column's schema, the JSON paths found in it, and sampled rows
of its whole table for context, and answers with a kind, such as `person`,
`email` or `none`, and a confidence. Calls are merged as `discover` merges
them, so `agreed` says how many calls gave the kind. Asked about a column,
`verdict` answers for the column and each of its paths. Asked about a path,
it answers for that path only.

### example {#example}

A verdict says what kind of data a column holds, but a driver deciding on a
rule often needs to see what that looks like. `example` asks the judge to
write one invented value in the style of the subject's values: the same
format, length, language and kind of content. The judge is told to invent
every part of it and to copy nothing from the rows it reads, and to use
`example.com` addresses and 555 numbers. The answer is that one value, at
most 2,000 characters.

Nothing checks the example against the sampled rows yet, so the guarantee
for `example` rests on the judge following its instructions.

### try_rule {#try-rule-kind}

`try_rule` applies a proposed anonymization rule to sampled rows and reports
what a build would run into.
[Trying a rule without a build](#try-rule) explains it in full.

### references {#references}

`references` checks how many of a column's sampled distinct values another
column holds. Without parameters, it checks the column's declared foreign
keys and the tables its name suggests, as `discover` does: `customer_id`
suggests `customers.id`. A driver can also name the candidate columns to
check. A candidate the engine can't check, such as a PostgreSQL table in
another database, is counted as unchecked.

## No value can reach an answer {#construction}

The guarantee that no real value leaves the boundary comes from how answers
are built, not from filtering text afterwards. Each kind has an answer type,
and those types have no field that can hold a sampled value. They hold:

- counts, lengths and confidences;
- kinds from fixed lists: value classes, PII detectors, verdict kinds and
  rule errors;
- subject keys, whose JSON paths are named as `discover` names them;
- what the driver wrote: conditions, expressions and rules;
- model names, and the character set names the engine's catalog gives;
- the judge's invented example.

A test lists every text field in the answer types and fails when one is
added that a reviewer hasn't checked. Another runs every kind of inquiry on
a fixture of distinctive names, emails, phone numbers and JSON documents, and
checks that none of them appears anywhere in the answers or in the events
they make.

Errors follow the same rule. An engine's error message can quote a value
from a row, such as a value that failed a cast, so an inquiry that fails
reports only what it was doing, such as "the source refused counting
crm.contacts", or that it ran past the time limit.

A condition in `count` runs as the driver wrote it. A driver who writes
conditions one value at a time could learn something about values from the
counts, as with any count over real data, so a person who lets a driver ask
inquiries should trust that driver with counts.

## Trying a rule without a build {#try-rule}

Some rules fail only at build time, hours into a run: a `paths` rule on a
path that holds an array in some rows, or a rewrite whose output the
column's character set can't store. `try_rule` finds those in seconds.

It takes a subject, a rule written as a [handling decision](survey-format.md#decisions)
gives it (`faker`, `hash`, `null`, `format_preserving`, `expression` or
`scrub`), and optionally a condition that limits the rows tried. It samples
the subject's column and applies the rule to each value:

- A value rule runs in the anonymizer, as a build runs it, with a fresh
  random key, so nothing a trial makes matches a build's output.
- On a JSON path, the rule runs as a `paths` rule on the column, with that
  one path.
- An `expression` rule runs in the engine's read-only session, over the same
  rows, so the engine computes its output as a build would.
- Nulls stay null, except that `null` itself nulls every value.

Then it checks each output and counts the problems. The `rule_trial` fact
holds:

| Field | Counts |
| --- | --- |
| `tried`, `changed` | Values the rule ran on, and values it changed. |
| `errors` | Values the rule failed on, by why: `holds_array` or `holds_object` (a JSON path found an array or object where the rule replaces one value), `duplicate_member`, `no_fakes` (the locale pack has no fakes of the kind), `no_model` (a span model `scrub` needs is missing), `not_unique` (a `unique` rule gave two values one fake), `engine` (the engine refused the expression or condition, or ran past the time limit), or `other`. |
| `left` | What the [PII scan](anonymization.md) still finds in the output, by detector. |
| `limit`, `longest`, `too_long` | The most the column holds, the longest output, and outputs longer than that, which a build cuts, or fails on for a JSON document. |
| `wrong_type` | Outputs the column's type can't hold, such as text in an integer or date column, or null in a column that takes none. |
| `charset`, `unstorable` | The column's character set, when it can't hold every character, and outputs with a character it can't store. |

Character sets are checked when the engine reports one that can't hold every
character: MySQL's `latin1`, `ascii`, `utf8mb3` (and `utf8`, its old name)
and `ucs2`, and PostgreSQL databases encoded `LATIN1`, `LATIN9` or `WIN1252`.
`utf8mb3` holds no character outside the Basic Multilingual Plane, such as
an emoji, and MySQL's `latin1` holds only Windows-1252. For example, trying
this rule on a `utf8mb3` column reports every output as unstorable:

```yaml
expression: CONCAT(CONVERT(nickname USING utf8mb4), '😀')
```

Without the conversion, MySQL refuses to mix the two character sets, and
`try_rule` reports an `engine` error instead.

## From answers to facts {#facts}

Each answer lists its facts and the subject each is about. The `events`
function turns an answer into `fact.observed` events, with the actor who
asked and their reasoning, ready for the survey's log to append. A `shape`
answer on a JSON column, for example, becomes one fact for the column and
one for each of its paths.
