---
name: datadouble-discover
description: Work out what a Datadouble spec should say about a large or unfamiliar database - which tables to exclude or keep structure-only, how big each size (laptop, QA, staging) should be, which columns hold personal data the spec doesn't cover (JSON and free text included, judged by a generative model inside the boundary when one is listed: AI-assisted discovery), and which undeclared references hold - by running datadouble discover and reading its value-free bundle with the person. Use for a first spec on a production database, a spec that copies far too much, "what personal data are we missing?", or questions about AI-assisted discovery.
---

# Discovering what to copy

Follow `../RULES.md` throughout.

`datadouble discover` profiles a spec's sources with small, read-only
queries and writes evidence: counts, classes and shapes, plus suggested spec
changes. You read the evidence, ask the person what only they know, propose
changes, and check them. Datadouble gathers the evidence and guards the
values; you never query the source yourself (rule 6).

## AI-assisted discovery, and why it matters

Finding every column that holds personal data is the slow, error-prone part
of a first spec. Detectors and name hints find shapes (emails, card numbers)
and suspicious names, but not a person's name in a column called `contact`,
and they flag `products.name` as a person. Verify's PII scan, later, finds
shapes too, so a name in a column without a rule reaches the copies.

With **AI-assisted discovery**, discover shows each copied table (schema
and a sample spread across it) to a generative model inside the privacy
boundary (one the organization runs, or a hosted platform its data
agreements cover), listed with kind `openai` in the machine's
`DATADOUBLE_MODELS` file. The model returns a kind and a confidence per
column and JSON path, never text. The person then checks a judged list
instead of reading every column, and the model catches what they'd skim
past. Read `docs/using/ai-assisted-discovery.md` for the whole picture. Its
section "From an empty spec to a reviewed one" (`#loop`) explains the
report, the gaps and the draft rules, draws the steps from `datadouble
lock` to a merged spec, says who does each (Datadouble, the person, or you
reading the code), and how it changes with only the span model
(`#loop-span-model`).

- While discover judges, it prints a line per table naming each column
  the model found personal, with its kind and confidence, and counting
  the rest: `discover: judged crm.contacts in 12s: email_address looks
  like email (0.95); 14 columns nothing personal`. Use these lines to tell
  the person how a long run is going; they hold names and kinds, never
  values.
- After a run, compare `classifier.judged` with the number of copied
  tables. Equal means the model judged them all: say so, and lead with its
  verdicts when you go through gaps. Fewer means it stopped partway: a
  `skipped` entry starting "judging with model" says where, and the
  tables after it have patterns and names only. Tell the person which.
- `summary.md` opening with "**Best effort.**" means no generative model
  judged them. Tell the person, plainly: the personal-data findings come
  from patterns and names only, so expect false alarms, and columns with
  neutral names (`memo`, `data`, `contact`) need their own look. Then
  mention that AI-assisted discovery exists, what it needs (a model inside
  their boundary, listed by whoever runs the machine) and point to
  `docs/using/ai-assisted-discovery.md`. Mention it once, not on every turn.
- Never list a model, suggest a hosted service outside the boundary, or ask
  for its key. The machine's owner lists models; the key stays in their
  secret store (rule 6).
- The model inside the boundary is not you. It reads real values where
  they're allowed to go; you read the value-free bundle. Using it never
  makes the sample level appropriate here.

## 1. Get a bundle, at the profile level

Discover needs a spec with `name` and `sources`; if there is none, write that
much (with the `datadouble-spec` skill) first. Discover reads the source, so
it runs only where the operator marked the machine inside the privacy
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
- **`classifier`** and **`tables[].columns[].labels`**: a model inside the
  boundary labelled names (`person`), street addresses (`address`) and places
  (`location`) in free text and JSON strings, as counts and scores, never
  text. A label makes a `high` gap only with `max_score` at least 0.8 and
  `hits` at least 20% of `checked`; over one bar it is `review`, under both
  no gap. `location` never makes a gap, and short repeated values (state or
  county names, the usual false `person`) are `review` at most. Treat a
  `review` label as a question for the person. `classifier` says
  which model, from the machine's list (`DATADOUBLE_MODELS`), and is `null`
  when none ran; then a `skipped` entry says why, and names and addresses in
  free text went unchecked. A labelled free-text column's suggestion is a
  `scrub` rule listing `person` or `address`, which runs the same span
  model over every value in each build (about 6,000 characters a second);
  say so to the person. A spec can choose a listed model with
  `discover.model`, never add one: if the person's text isn't English, or
  they ask which model ran or how to change it, point them to
  `docs/using/choosing-models.md` rather than editing the list yourself.
  A `classifier.kind` of `openai` is a generative model the organization
  hosts; its key lives in the machine's secret store, never in the list or
  the spec, so never ask the person for it.
- **`tables[].columns[].verdicts`** (only with an `openai` model): the
  model read each copied table's schema and sampled rows and judged each
  column and JSON path: `kind` (`person`, `email`, `credential`,
  `free_text`, `none`, ...), `confidence`, and `agreed` of `calls`. A
  personal verdict is `high` at confidence 0.8 or more with every call
  agreeing, `review` otherwise; a sure `none` clears a column flagged only
  by its name, never one whose values matched a detector. This is the
  strongest evidence discover has, but still a model's guess: say which
  findings rest on a verdict alone. When `summary.md` opens with
  "**Best effort.**", no generative model ran; tell the person the
  suggestions come from patterns and names only, and lean on them to
  confirm `review` gaps.
- **`tables[].sampling`**: `spread`, `random` and `whole` cover the table;
  `newest` and `first` read one end only, and `summary.md` lists those
  tables under "Sampled from one end". Their older rows may hold what the
  sample missed, so say so before calling such a table clean.
  `columns[].topped_up` counts extra values read for a mostly-empty column.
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
  holds, from `email`, `phone_number`, `credit_card` and `national_id`, and
  `person` and `address` where the model labelled names or addresses; it
  keeps the rest of the text. `person` and `address` make every build run
  the span model over the column, so list them only where the labels found
  them. It doesn't find IBANs, so text that may hold those needs `null`,
  `faker: text` or an expression, unless the person says it holds no
  personal data.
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

## Survey logs

Datadouble also has a format for keeping discovery's facts and decisions
across rounds: a survey, the hash-chained event log `events.jsonl`
(`docs/survey-format.md`). `datadouble refine serve --state DIR` holds one
and serves an HTTP API on it (`docs/using/refine.md`), but the steps above
don't use it yet. If a pipeline's repository holds an `events.jsonl`, never
edit it by hand: any change breaks its hash chain, and Datadouble then refuses to
load it and names the event where the chain breaks. Only a last line cut
short, a write that was never acknowledged, is dropped with a message.
Only one refine session runs on a state directory at a time; a second one
fails and names the first one's owner, start time and address. Don't start
or stop someone else's session: tell the person it is running.
Every request to a session needs a token (`docs/using/refine.md#reach`).
Never print, log, commit or paste a token or an owner URL: the owner URL
acts as the session's owner. If the user gives you a token, send it only in
the `Authorization: Bearer` header. Ask the owner for an agent token of your
own rather than using theirs, so events name you; it can't accept, reject
or supersede decisions or close the session, so leave those to a person.
Send every `POST` as JSON with `Content-Type: application/json`, `{}` when
it has no body, and reach the session by the address it printed: a request
naming another host gets `421`, and the session's owner adds names with
`--allow-host`. An event stream ends when your token stops working, by
revocation or expiry; ask the owner for a new token rather than retrying.

A committed survey is a directory beside the specs, `<pipeline>.survey/`,
with `events.jsonl` and `state.json`. `datadouble refine open --survey
specs/crm.survey --state DIR` starts a session from it, and refuses a state
directory whose log disagrees with it rather than overwrite either.
`datadouble refine pull --url URL --pipeline crm --to specs` writes the session's survey
and the specs it renders into the checkout, keeping hand-written lines; the
URL and token can also come from `DATADOUBLE_REFINE_URL` and
`DATADOUBLE_REFINE_TOKEN`; every pull needs a token. For a session serving a
self-signed certificate, pass the fingerprint it printed with
`--fingerprint` (or `DATADOUBLE_REFINE_FINGERPRINT`); never look for a way
to turn certificate checking off. Everything since the last pull exists only in the
state directory, so pull after each batch of decisions and tell the person
to commit what it wrote. `state.json` is a view for reading and diffs;
nothing reads it back, so never edit it. A pull refuses a checkout whose
log the session's doesn't continue; don't delete that log to get past it,
ask the person. A session's process exits when it closes, so close with
`refine pull --close REASONING`, which takes the closed log in the same
step, and only when the person asks to close.

The core library also has inquiries (`docs/inquiries.md`): questions about
the data answered only in fixed shapes, including `try_rule`, which tries an
anonymization rule on sampled values without a build. A refine session
started with `--spec` runs them through `POST /inquiries`; the steps above
don't use them yet.

A survey renders its pipeline's specs (`docs/survey-rendering.md`), and
owns only some of their settings: `extends`, `name`, `subset.seeds`,
`exclude`, `structure_only`, `anonymize` and `verify.pii_scan.allow`. The
rest, such as `sources`, `hooks` and `subset.follow`, stays hand-written,
and rendering leaves those lines and their comments as they are. A hand
edit to an owned setting isn't lost: when a refine session opens with the
spec files (`--specs DIR`, or the files beside `--spec`), drift proposes it
as a decision by the actor `unknown`, for a person to accept. Until
someone accepts or rejects it, rendering keeps the hand-written entry and
holds back the survey's own entry for that subject, so a render never
removes protection nobody decided to remove. Once the proposal is
rejected, the next render does undo the edit, so tell the user what
rejecting means. A size that extends another renders only its seeds; drift
asks about its own `exclude` or `anonymize`, which stay while the question
is open and go once it is answered. A survey's log is open in one process
at a time; a second gets an error saying another process has it.
