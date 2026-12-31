---
name: datadouble-spec
description: Write or change a Datadouble spec, the YAML that says what to copy from a source and how to make it safe - source, subset, excludes, anonymization, hooks, verification and image groups - and check it with datadouble plan. Use for a new spec, a strict-mode failure, re-locking the catalog after a schema change, a Jailer model to import, putting a connection's password, key or other credential into a spec (never pass the secret itself, not even to this skill), or questions about what a spec does.
---

# The Datadouble spec

Follow `../RULES.md` throughout.

## Start from what exists

- **A first spec for a large or unfamiliar database** starts with the
  `datadouble-survey` skill: `datadouble survey` profiles the source, makes
  a first, unreviewed pass at excludes, sizes and anonymization rules
  without values, and renders the specs for the person to review. In an
  AI-assisted survey, a model inside the boundary also judges which columns
  hold personal data.
- `datadouble schema` prints the JSON Schema every spec is checked against;
  read it rather than guessing field names.
- A Jailer extraction model translates with `datadouble import-jailer --spec
  <spec> --model <model.jm> --datamodel <dir> --output <file>`; it writes the
  native settings and the catalog lock, and lists what it could not carry
  over. A subject's limit or limit order fails the import, naming the
  subject: ask the person for a condition that picks the rows instead.
- Secrets are references: `{env: NAME}` or `{file: /path}`. Never write a
  value into the spec. That includes a Kubernetes adapter's `kubeconfig`
  (`k8s-pv`, `k8s-secret`, the `kubernetes` runtime), whose `{env: NAME}`
  holds the kubeconfig's content, never the runner's own kubeconfig file;
  jobs running in the cluster they drive need none. The one exception is a
  copy account's password, below.
- **Leave Kubernetes namespaces out for CI/CD jobs.** The `kubernetes`
  runtime's and `k8s-secret`'s `namespace` default to the one `kubectl`
  would use: in a cluster, the namespace of Datadouble's own pod; outside
  one (an empty `KUBECONFIG` counts as unset), the kubeconfig context's (the
  adapter's own `kubeconfig` and `context`), or `default` when the context
  names none. A context `kubectl` cannot read fails rather than falling back.
  Each side's jobs run in its own namespace, so a spec without one serves
  both. Name one when the person wants pods or Secrets somewhere else, or
  when people also run `claim` from their own machines and consumers must
  find every copy's Secret in one namespace: a laptop's copies otherwise go
  to its context's namespace. `release` deletes each Secret where it was
  written, provided every machine using the spec reaches the same cluster
  and the releasing identity may delete Secrets in each of those
  namespaces. `ci init` refuses a runtime namespace that is not the side's
  `--runner`.
- **Ask which nodes pods may run on, if the cluster has node pools.** When
  its nodes carry taints (such as `pool=batch:NoSchedule`) or only some
  pools can reach the source, a store or a model server, set the
  `kubernetes` runtime's `node_selector` (node labels and values) and
  `tolerations` (Kubernetes' own form: `key`, `operator` `Equal` or
  `Exists`, `value`, `effect`, and `tolerationSeconds` only with
  `NoExecute`). `node` is shorthand for one host, needed with a
  ReadWriteOnce work claim, and must agree with any
  `kubernetes.io/hostname` in `node_selector`. Every pod Datadouble defines
  carries them: engine pods and the CI jobs' own pods, even jobs that start
  no engines such as `fetch`. Never tell the person to edit a generated
  Jenkinsfile or chart values for placement; change the spec and generate
  again.

- **Leave `subset.as_of` out.** A seed on the last ten days then counts
  back from the generation's start time, so the window moves forward with
  each build. A pinned `as_of` copies the same ten days
  every time; suggest it only for a reproducible test or demo copy.

## Check it, without production data

`datadouble plan --spec <spec>` reads only the catalog and checks the spec
against it and its lock (beside the spec, named after it: `shop.lock` for
`shop.yml`). Planning reads the source, so it runs only where the operator
marked the machine inside the privacy boundary. Outside it, generate the
`build` job (with `datadouble-build`) and let its first run plan on the
production runner; the person can share the plan's output, which names tables
and columns but never values. The first lock comes the same way, from the
`lock` job (see re-locking below).

## Table names and databases

- **Names match from the right.** A table's full name is its parts joined
  with dots (`shop.public.users` in PostgreSQL: database, schema, table;
  `shop.users` in MySQL). A spec may leave out leading parts (`users`,
  `public.users`) wherever only one table fits. When a plan fails with
  "is ambiguous: it matches ...", write enough of the name to pick one of
  the tables it lists; do not guess which one the person meant.
- **Globs stay within a part.** `audit.*` is every table in namespaces called
  `audit`; `shop.*.*` is every table in PostgreSQL's database `shop`.
- **A MySQL connection URL's password can't hold a line break** (`%0A`,
  `%0D`); the connection is refused naming the URL, never the value. Tell
  the person to choose another password; never ask to see it.
- **Several databases from one server** go in one spec with
  `sources.<name>.connection.databases`, names or globs, for MySQL and PostgreSQL
  (`["*"]` for all). The copies then hold every database. Read the adapter's
  README before choosing: MySQL reads them all under one snapshot, references
  between them included, and leaves out views over databases it does not
  read; PostgreSQL reads each under its own and refuses virtual references
  between them. Excluding every table of a database still leaves it, empty,
  in the copies; to drop it, leave it out of `databases`. Hooks and
  assertions run in the default database (the connection's own when it is
  read, otherwise the first in name order); in MySQL, qualify table names in
  them to reach the others, while PostgreSQL's cannot reach other databases
  at all.
- **A new database a glob picks up** shows up as new tables in strict mode,
  handled like any other new table below.

## Selecting by kind

`exclude`, an image group's `include`, and `objects` are written one way: a
mapping from a kind to a list of patterns. A list in their place fails to
load, and the error shows the mapping to write.

```yaml
exclude:
  namespaces:
    - audit                # every table and object in the schema
  tables:
    - "tmp_*"
  functions:
    - get_load_average
  requirements:
    - plpython3u
images:
  billing:
    include:
      namespaces:
        - billing
objects:
  functions:
    - public.uuid_generate_v4
```

- **The kinds** are `namespaces`, `tables`, `functions`, `views`,
  `triggers`, `types`, `sequences` and `events`. `exclude` also takes
  `requirements`. `objects` takes only the six object kinds. Procedures and
  Oracle's packages go under `functions`, and materialized views under
  `views`.
- **Every kind takes the same patterns,** matched from the right as table
  names are. Quote a pattern that starts with `*`.
- **`namespaces` selects the tables and the objects** in a schema or a
  database. `tables: ["audit.*"]` selects only the schema's tables. A
  namespace pattern never selects a requirement. An engine without
  namespaces fails the plan, naming the entry.
- **A source has no `omit`.** The requirements that the copies leave out go
  under `exclude.requirements`, at the top of the spec, for every source.
- **Nothing is excluded because something else was.** A kept table or object
  that needs an excluded one fails the plan, naming both. For an object that
  uses an excluded requirement, the failure also gives the `exclude` entry
  that leaves the object out. The two exceptions are the views
  over an excluded table and the foreign keys into it: the copies leave
  them out, and the plan lists them. Adding the entry is the person's
  decision, as any exclude is.
- **PostgreSQL identifies a function by its arguments,** names included:
  `"shout(value text)"` selects one overload, and `shout` selects them all.
  `datadouble plan` prints what each entry matched.
- **An `exclude` entry that matches nothing passes,** so a pattern outlives
  the tables it was written for. An `objects` entry that matches nothing
  fails the plan. Read the plan's output after adding an entry: a misspelt
  one changes nothing.
- **`structure_only` and the `files` section's `exclude`** are lists, of
  table patterns and of directory names.

## Sources and several servers

- **Every spec names its sources.** `sources` is a map from a name to a
  source (`sources: {app: {engine: postgres, connection: ...}}`), even with
  one server; there is no `source` key. Name each source after what it holds
  (`app`, `warehouse`), in lowercase letters, digits, `-` and `_`; the names
  appear in plans and manifests, and in error messages as
  `sources.<name>....`.
- **Several servers of one engine** are several sources, copied into one
  image (PostgreSQL and MySQL; other engines read one source per spec). They
  must share an engine and a compatibility line (`17` for PostgreSQL,
  `8.4` for MySQL, where 8.0 is another line), give the same `image` and
  `server`, hold no database name in common (empty databases count), and
  agree on requirements: the same version everywhere. An
  `exclude.requirements` entry leaves a requirement out of every source that
  uses it. The plan fails naming whichever is not so. Each source has its own credentials, as its own
  secret references.
- **Such an image is not one point in time.** Each server is read under its
  own snapshot; say so when the person asks about consistency. A virtual
  reference between sources is followed with the keys strategy and listed in
  the plan's `between_sources`. A child may name a parent the other
  server's snapshot does not hold yet, and then verification fails and stops
  the build, unless the reference has an `on_missing` fallback; explain that
  trade-off and let the person choose. PostgreSQL refuses such references,
  as it does between its databases. Foreign tables between servers are not
  handled yet.

## Anonymization rules

`docs/anonymization.md` in the Datadouble documentation describes every
strategy. Points people miss:

- **Ask which countries the data comes from, and set `locales`.** Phone
  numbers, national identifiers, card lengths and fakes come from locale
  packs: `us` (the default) and `gb`. Set `verify.pii_scan.locales` to one
  pack per country, such as `[us, gb]`; the scan runs them all, and fakes
  come from the first unless a rule says `locale: gb`. A rule's `locale`
  must be in that list. A country with no pack (France, Canada, Germany's
  national IDs, ...) isn't scanned for its phone numbers or national
  identifiers: tell the person, and cover those columns with rules
  regardless. `faker: iban` needs a pack with IBANs (`gb`); prefer it to
  `format_preserving` for IBANs, which makes about one in 97 valid ones that
  fail verification. Likewise use `faker: credit_card` and `faker:
  national_id` for card numbers and national IDs in text or JSON: their
  fakes fail Luhn or sit in never-issued ranges, so the scan accepts them,
  while `format_preserving` fakes often look real to it (about a quarter of
  cards, most US SSNs). `format_preserving` is scan-safe only where the
  scan doesn't look: identifiers it doesn't judge, and integer columns.

- **Fakes are consistent across tables.** A `faker` value is seeded from the
  input and the anonymization key, so the same customer gets the same fake
  email everywhere. Inputs are normalized per kind first: emails ignore case
  and surrounding spaces, phone numbers compare by digits (less the country
  code or trunk prefix: a leading `1` for `us`, `44` or `0` for `gb`),
  national IDs and IBANs ignore spaces, dashes and case, and names,
  addresses and companies ignore case and spacing. So `Alice@Example.com` and `alice@example.com` share a fake, and
  so do `(217) 555-1234` and `2175551234`. `hash` and `format_preserving`
  compare exact values.
- **Fake names and streets are invented words.** `first_name`,
  `last_name`, `name`, `user_name` (and the part of `email` before the
  domain) and `street_address` come from a generated vocabulary that is no
  real name, such as `Prousen Flostley` or `412 Jilfield Ave`. Tell people
  who expect realistic names; it is what lets verification fail on real
  ones.
- **Fakes take the input's shape.** All-upper-case input gives an
  upper-case fake, all-lower-case a lower-case one. A phone number of the
  pack's plan keeps its layout (`(217) 555-1234` becomes `(NXX) 555-01NN`
  with `us`, `07911 123456` becomes `07700 900NNN` with `gb`), so a
  `VARCHAR(10)` of bare digits still fits. Other phone numbers become
  `+1-NXX-555-01NN` or `+44 7700 900NNN`, 15 characters: check the column
  is wide enough. A national ID or IBAN written without spaces gets a fake
  without them.
  With `unique: true`, a value that collides with another after
  normalization gets a different fake there than elsewhere, so joins on it
  break; say so if the person relies on them.
- **Generated columns take no rules.** A generated or computed column
  (`generated_from` in the lock) is computed by the engine, so the plan
  refuses any rule on it and names the columns it is computed from. Put the
  rule on those columns instead: for a column computed from a JSON
  document, a `paths` rule on the document. The copy recomputes the
  generated column from the anonymized values.
- **A rule, not a hook, for one value in one column.** A statement such as
  `UPDATE orders SET gift_message = NULL` is the `null` rule,
  `UPDATE orders SET coupon_code = 'TEST'` a `fixed` rule, and
  `UPDATE contacts SET status = 'active' WHERE status = 'admin'` an
  `expression` with a `where`. Write those as column rules, which `verify`
  and a refine session can see into. Keep hooks for what isn't
  column-shaped, give each an optional `name` people will recognize, and
  list every column it rewrites in `rewrites`: a refine session parses the
  SQL and flags a hook that writes a column it doesn't declare.
- **JSON columns take `paths`, not hooks.** When personal data sits inside
  JSON documents, give each JSON path a rule under `paths:`, one path per
  line, such as `$.Email:` with `faker: email` beneath it. Paths are `$`, `.name`, `["name"]`,
  `[0]`, `[*]` and `.*`; a string holding JSON takes `paths` again. Prefer
  this to an `expression` or hook with `JSON_SET` and constants: those
  break cross-table consistency, and `JSON_SET` adds members that weren't
  there. Only existing values change, invalid JSON is left as it is (the
  PII scan still reads it), and an object or array under a value rule fails
  the run, so point paths at the values inside. A document that names a
  member twice fails the run too. Documents are rewritten
  with standard spacing. On MongoDB, Elasticsearch, OpenSearch, Redis and
  Salesforce, `paths` applies only to text fields holding JSON; an object
  field's nested fields get rules by field path (`address.city`). On
  Oracle, value rules take values up to 4,000 bytes, so not `CLOB` or
  `JSON` columns.
- **Free text takes `scrub`.** For notes, survey answers and email bodies
  worth keeping, suggest `scrub: [email, phone_number, credit_card,
  national_id]` (or the kinds the text holds) rather than `null` or a
  hand-written `REGEXP_REPLACE`. It replaces each email, each phone number
  in the format of a pack in `verify.pii_scan.locales`, and each card
  number and national ID the PII scan would flag, with the fake that pack
  gives the value (a UK number gets a `gb` fake, so it matches a
  `phone_number` column only if that rule uses `gb` too), and keeps the rest
  of the text. Cards and national IDs use the scan's own detectors, so what
  `scrub` leaves (a card with a wrong check digit, an SSN in area `000`, a
  lower-case NINO) the scan doesn't flag either; card fakes keep the
  input's groups and fail the Luhn check. The plan fails if no listed pack
  has a detector for a kind. IBANs, and phone numbers or national IDs of
  countries with no listed pack, stay, so tell the person and suggest `null`
  when the text may hold those. `scrub` runs in the Datadouble process, not
  as SQL, so engine regex limits (MySQL's `regexp_time_limit`) don't apply.
  It also works as the rule at a JSON path.
- **Names and addresses in free text: `person` and `address`.** Adding them
  to a `scrub` list has a span model mark names and street addresses, which
  get `name` and `street_address` fakes (the same fake a `faker: name` rule
  gives the same name). The model reads about 6,000 characters a second on a
  CPU, so suggest them only for columns that hold names or addresses, such
  as ones a survey labelled `person` or `address`, and tell the person the
  build will take longer. The model comes from the machine's model list
  (`DATADOUBLE_MODELS`), never the spec: by default the entry
  `survey.model` names, or the list's first. A rule may name another
  listed entry with `model: <name>`, and only a rule listing `person` or
  `address` may. Never invent a name or add an entry to the list; if the
  text isn't English, or the plan fails with `this machine's model list
  doesn't hold` or `has no entries`, point the person to
  `docs/using/choosing-models.md`. The plan also refuses an `openai` or `anthropic` entry,
  which can't mark spans. A model that won't start fails the build, never
  skips the column. The model misses some addresses, so it lowers the risk
  rather than removing it.
- **Long text that fills a copy takes `shorten`, which is not anonymization.**
  A `shorten` rule with `characters: 500` keeps the first 500 characters of
  each value and drops the rest, for stack traces, request bodies and old versions. The text
  it keeps is real, so strict mode, the PII scan and the survey treat the
  column as one with no rule. If the text can hold personal data, write
  `shorten` beside `scrub` in the same rule: the whole text is scrubbed, then
  cut. The cut ends before personal data of a kind `scrub` doesn't list, and
  whatever stays whole still fails `verify`, so list every kind the text holds.
  The plan refuses it on JSON, unique, key and generated columns, and on the
  members of a Redis `set` or `zset`. A text
  column that holds JSON or XML takes it, but the values won't parse, so ask
  first. It makes the image smaller, not `extract` faster: for that, seed the
  table by its recent rows or list it in `structure_only`.
- **One value in every row takes `fixed`.** For a column that can hold the
  same value in every row, such as an IP address set to `0.0.0.0` or a
  country set to `US`, suggest `fixed: "0.0.0.0"` rather than an
  `expression` or a hook: it works on every engine and at JSON paths, and
  the build knows the column is handled. It takes a string, number, boolean
  or `null` (`fixed: null` is `null: {}`). A text column stores the value's
  text; an integer column takes an integer; a decimal or float column a
  number; a boolean column `true` or `false`; a date column
  `"2001-02-03"`; a timestamp column `"2001-02-03 04:05:06"`, with no time
  zone. Times of day, UUIDs, binary and JSON columns need an `expression`
  (or `paths` inside JSON). Nulls stay null. The plan refuses a value of the
  wrong kind, one with more decimal places or digits than a decimal
  column's precision, one longer than the column, one with characters its
  character set can't store (PostgreSQL
  and MySQL record the set), and any value in a column in a unique index,
  where two rows would share it: suggest a unique `faker` or `hash` there.
  On engines whose catalog doesn't record those, the transform fails
  instead. A fixed value that looks personal, such as a real email, still
  fails the scan.
- **Replacements are cut to fit their column.** A fake can be longer than
  what it replaces, so on MySQL, PostgreSQL, SQL Server and Oracle a
  `faker`, `hash`, `format_preserving` or `scrub` replacement longer than
  its column holds (`VARCHAR(n)`, `TEXT`'s 65,535 bytes, `nvarchar(n)`) is
  cut to its longest start that fits, on a whole character; the cut never
  brings back any of the original, and never keeps part of a fake (scrubbed
  text ends before the fake it would split, a fake email keeps its domain
  and loses the end of its name). A run that fails with `a fake <kind> cut
  to the <limit> the column holds would look like real data` means the
  column is too small for even a cut fake: suggest widening it or `null`. The run warns how many it cut per
  column: when the person asks about that warning, say the tail of those
  values is gone and suggest widening the column at the source if it
  matters. A `paths` document that outgrows its column fails the run
  instead, naming the column, limit and length, since a cut document is
  not JSON: suggest `null` on the column, or widening it.

## When strict mode fails

`strict` is a mapping with a level per kind; `data: columns` is the
default, and kinds left out keep their defaults. Never write a bare level
such as `strict: tables`: the schema refuses it.

A new table or column fails the plan with each object and the ways to
resolve it. A new table can be excluded, listed in `structure_only`, or given
anonymization rules for any personal data it holds. A new column can't be
excluded on its own: give it an anonymization rule if it holds personal data,
or accept it in the lock once someone has checked it holds none. Show the person those options and let
them choose (rule 4). `datadouble lock` records the current catalog after
they have.

A known column whose type, nullability or generated-from columns changed
fails at `data: columns` and warns at `tables` and `off`. If the change means its anonymization rule
no longer fits (a `faker` column that is no longer text, a `null` rule on a
column that can no longer be null), it fails at every level, saying so:
change the rule, not the level. Removed tables and columns and changed keys
always fail; re-lock once the spec suits the new schema.

An `after_transform` hook must not assign a generated (computed, virtual)
column either: the server refuses the update, and `transform` fails with an
error that says so (MySQL 3105, PostgreSQL 428C9, SQL Server 271, Oracle
ORA-54017). Assign the columns it is computed from instead.

## Re-locking

`datadouble lock` reads the source, so it runs only inside the privacy
boundary. It lists what changed since the lock it replaces: tables, columns,
keys, requirements and objects (functions, views, triggers...) added,
removed or changed (`changes` in `--json`; `null` for a first lock, where
everything is new, and when the earlier lock cannot be read, which
`unreadable` explains).

- **No shell inside the boundary?** Re-lock through the CI `lock` job.
  Generate it with the production jobs (`--job lock` in `datadouble-build`'s
  `ci init`), and have the person start it by hand. It publishes the new
  lock (`<spec>.lock`) and `changes.txt` as the job's artifact (on Argo CD, in the
  job's log) and never commits.
- **The person reviews the diff, not you.** Each new or changed column in
  `changes.txt` must be checked for personal data before the lock is
  committed; one that holds any gets an anonymization rule or an exclude in
  the spec first. Committing the lock without that check accepts every new
  column as safe, which is what strict mode exists to prevent (rule 4).
  Offer to walk through the list with them, then let them commit it beside
  the spec.
- A lock holds names, types and versions, never values, so the person may
  share it or its changes with you.

## When functions, views or triggers change

The lock also lists the source's functions, procedures, views, triggers,
types, sequences and events, each with a fingerprint and what it depends
on. A new, changed or removed one warns by default (`strict.functions`,
`views`, `triggers`, `types`, `sequences`, `events`: `off`, `warn` or
`fail`). A warning is for the person to review: a changed trigger or
function can change what the copies hold. Tell them which objects changed;
once they have checked, `datadouble lock` records the new definitions.

A removed object that another one still needs fails at every level, naming
both, such as a function a trigger calls. So does a removed object a
packaged table needs (its default's sequence, a column's type) or `objects:`
declares, and a new or changed object that leads to an excluded table from
an image (a new trigger calling a function that reads one). Edges marked `inferred` were
parsed from a body rather than recorded by the engine; a removal only they
point at warns instead, saying what may still need it. In MySQL a view's
exact edges include the tables its stored functions read, so a failure can
name a view whose text never mentions the removed table; point the person
at the functions it calls. Fix the source or the excludes; never lower a
level to get past it (rule 4).

Old locks have no objects, so every object warns as new until the person
re-locks. Many objects suddenly removed or emptied usually means the
connecting user lost privileges, not that the source changed: SQL Server
needs `VIEW DEFINITION`, and Oracle shows bodies and objects only to their
owner or to users granted them (see the adapters' READMEs). Say so rather
than re-locking.

## Images that must work alone

`datadouble plan` works out, per image group, what the image needs to work:
its closure. It follows followed references up to parents (and down where
`follow.down` says), what tables need (a default's sequence, a column's
type), the triggers on the group's tables and views over them, and every
object's dependencies, across schemas and databases.

- **`standalone: true`** on a group pulls what its closure reaches into its
  image: objects, and tables with the rows the group's rows reference. The
  image then holds exactly its closure. Such a group cannot have
  `requires:`. Suggest it when a person wants one schema or database of a
  larger source as an image of its own. The plan lists what each group
  pulls in (its `pulled` list, each with the path that reached it).
  PostgreSQL, MySQL and SQL Server build standalone images; Oracle and the
  engines without objects refuse them by name.
- **`rows:`** on a standalone group overrides which rows a pulled-in table
  brings: `referenced` (the default), `all` (every source row) or `none`
  (structure only). Keys are a table name or glob, or a reference
  `child.column -> parent`, which wins. A table reached only through
  objects comes without rows and the plan warns: ask the person whether the
  image needs its rows before setting `rows` for it.
- **Groups place objects too.** `include` patterns match functions, views
  and other objects like tables. A group that is not standalone and needs an
  object only another group includes fails the plan; the fix is `requires:`
  for that group, or `standalone: true`. Triggers on a group's own tables,
  views over them and its declared objects are its own. A declared object
  that needs a table the group lacks fails too: include the table, or
  require the group holding it.
- **A standalone PostgreSQL build that fails dropping a function** names
  what uses it, such as an aggregate or operator, which the catalog does not
  list. Suggest declaring the function in the group's `objects`.
- **`objects:`**, at the top of the spec (every group) or in a group,
  declares what code outside Datadouble expects in the images, as a mapping
  from a kind to name patterns. A top-level object needs its tables in every
  group that is not standalone, so put one over a single group's tables in
  that group: `functions: [public.uuid_generate_v4]`,
  `views: [reporting.daily]`. Ask the
  person what their applications call that the tables do not show; add only
  what they name. A name that does not resolve, or fits several objects,
  fails naming them; add argument types (`"public.total(integer)"`) or
  qualify it.
- **A failure names the path**, such as `table billing.invoices -> trigger
  ... -> function audit.write -> table audit.log, which is excluded`. The
  fix is the person's: stop excluding what the image needs, change the
  source, or leave the group out of what needs it. Never add excludes or
  drop objects to make it pass (rule 4). A path through an `inferred` edge
  only warns: tell the person to check it.

## When tables have no rows selected

A kept table that no seed, `follow: all` or followed edge reaches fails the
plan by default (`subset.unselected: fail`). Each one is a choice about what
the copy holds, so show the person the options and let them pick:

- seed it, or seed many at once with a glob (`"*": "TRUE"` in SQL engines);
- follow a reference that reaches it;
- make it `structure_only`, or exclude it;
- `unselected: all` to copy every row of such tables (any engine), or
  `unselected: none` to copy them without rows, with a warning.

A Jailer subset already behaves as `none`; change the Jailer model instead.

A `follow.down` or `edges` entry on a reference from an excluded table fails
with `... is a reference of <table>, which exclude leaves out`. The spelling
is right: drop the entry, or stop excluding the table.

## Several sizes of one copy

When the person wants another size of a copy a spec already makes (a micro
copy for laptops, a larger one for QA, every row for staging), write a new
spec file that extends the existing one rather than a copy of it:

```yaml
extends: shop.yml
name: shop-micro
subset:
  seeds:
    customers: id <= 5
```

- Give it its own `name`; one that matches a parent's fails.
- Write only what differs. Mappings merge key by key; a list, such as
  `exclude.tables`, replaces the parent's whole list, so repeat what it keeps. A
  parent's seed key can be overridden but not removed.
- Parents are paths relative to the file, inside the spec's directory. A
  symbolic link on the way must be relative and stay inside the directory
  at every step; an absolute link, or one that leaves and comes back, fails.
  Copy the file in rather than link it.
- `datadouble spec --spec shop-micro.yml` prints the merged spec; check it
  with the person before planning.
- Each size has its own lock (`shop-micro.lock`), so lock it and generate its
  jobs (`ci init`) separately.

## Large tables

`transform` anonymizes a table in chunks of `transform.chunk_rows` rows
(10,000 by default), each committed on its own, on the SQL engines. Only
tables whose primary key is a single integer column that no rule changes
are split; every other table, including one keyed by a UUID, text or several
columns, gets one `UPDATE`. When a person worries about a long transform on such a table, say
so: chunking can't help it.

- **Wide rows want smaller chunks.** For tables with large text, JSON or
  binary columns, suggest a lower `chunk_rows`, such as 1,000 to 2,000:

    ```yaml
    transform:
      chunk_rows: 2000
    ```

- **Expressions that read their own table see earlier chunks.** An
  expression with a subquery on other rows of its table sees rows earlier
  chunks already changed. Suggest reading from a table no rule changes, or
  an `after_transform` hook.
- **A failed transform starts over.** Earlier chunks are committed, but the
  half-done copy is never packaged: a resumed build copies the loaded
  database again and runs every rule from the start.

## Extensions, plugins and modules

The lock lists the add-ons the source uses beyond its server (its
requirements: PostgreSQL extensions, MySQL plugins, Redis modules, search
plugins, Oracle index types), each at the source's version where it has one.
Strict mode fails the plan when one is new, removed or upgraded, and a build
fails with `requirement_unmet` when the working image lacks one.

- **Look before you ask.** The lock (`<spec>.lock`) lists the requirements;
  the engine adapter's README lists images that provide common ones.
- **Suggest an image first.** Propose a `sources.<name>.image` built on the source's
  server release that has the add-on, such as `postgis/postgis:18-3.6`. Some
  add-ons also need `sources.<name>.server` settings; for PostgreSQL,
  `shared_preload_libraries`.
- **Leaving one out is the person's decision.** `exclude.requirements` drops
  a requirement from the copies, and anything that uses it must be excluded
  too: its tables under `exclude.tables`, and the functions written in its
  language under `exclude.functions`. For PostgreSQL the plan fails naming
  each object that uses it, with the entry to add. Explain that, and add
  entries only when the person asks (rule 4). Managed services' own
  extensions, such as `aws_s3` on Amazon RDS, are the usual case.
- **SQL Server images disappear.** The default image is the source's release
  and cumulative update, such as `2022-CU27-ubuntu-22.04`, and Microsoft
  withdraws old update images from its registry. When pulling it fails with
  "not found", suggest a `sources.<name>.image` naming a private-registry
  copy of that update's image. The working server's build must match the
  source's, so a later update's image is no substitute; the other way out
  is updating the source.
- **Columns of an add-on's type** (`geometry`, `vector`, `hstore`) have the
  kind `other`: `faker` does not apply, so suggest `null`, `expression` or
  keeping the column if it holds no personal data.
- **PostgreSQL extensions' configuration tables are ordinary tables.**
  Tables an extension lists in `pg_extension.extconfig`, such as `pg_cron`'s
  `cron.job` or PostGIS's `spatial_ref_sys`, are in the lock, and seeds,
  `exclude.tables`, `structure_only` and `anonymize` apply to them. Only the rows the
  extension did not insert itself are copied. Point out that
  `cron.job.command` holds SQL that can carry credentials and that its
  `database` and `username` columns name the source's database and roles,
  and suggest `expression` rules for them. Copied jobs run in any copy
  that preloads `pg_cron`, so suggest an `expression` rule that sets
  `active` to `false`. `cron.job`'s row-level security shows a source
  role that is neither superuser nor `BYPASSRLS` only its own jobs, without
  an error. `cron.job_run_details` (run history) is configuration too
  since `pg_cron` 1.3: suggest leaving it to `unselected` or excluding it.
  If the person excludes the extension, its configuration tables must be
  excluded too, or the plan fails naming them. Installing or dropping such
  an extension adds or removes tables in the lock, so strict mode reports
  it, and the person re-locks after reviewing the tables.

## When the PII scan flags values

- **Reports name a place, never a value.** A finding is a column
  (`public.users.phone`) or a column and JSON path
  (`public.events.payload$.user.email`), with counts per kind. Never ask the
  person for the values, and never query them yourself to "check".
- **`.*` in a path is a key the report won't name.** A key is named only if
  it appears in at least 10 of the column's documents and 1% of them, so data
  used as a key (user names, IDs, emails) never shows. A small column can be
  all `.*`; that is expected, not a bug.
- **Fix by rule first.** A column the rules missed gets a rule under
  `anonymize`. For a key inside a JSON column, give that path its own rule
  with a `paths` rule; for emails, phone numbers, card numbers and
  national IDs in free text, `scrub`, adding `person` and `address` for
  names and street addresses.
- **Allow only what is kept on purpose**, such as the company's own
  addresses: `verify.pii_scan.allow`, keyed by the column, or by the column
  and the path as the report names it (`events.payload$.user.email`,
  `events.payload$.items[*].phone`). Allow paths use the `paths` rule syntax:
  `.*` and `[*]` match any member or element, `["first name"]` and `[0]`
  work too.
  A path's patterns match the value at that path, not the whole document.
  Prefer a per-kind entry (`events.payload$.SiteId:` then `payment-card:
  ["%"]`) so the allowance can't hide an email or phone under the same key;
  never allow a whole JSON column to silence one key.
  Patterns are SQL `LIKE` and match the whole value; a path ending `.*` also
  matches the keys there. Keys under `files.` apply to the spec's `files`
  (see `datadouble-files`), as do assertions with `files: true`; with a
  `files` section, a database namespace named `files` can't take an allow
  entry. A malformed path fails the plan, but a path that matches nothing
  does not: check it against the report's wording.
- **Read "passed" with its packs.** The run prints `verify [group]: passed
  (locale packs: us)`, and the image summary records
  `verification.locales`. A pass covers those countries' formats only; if
  the data holds others, add their packs (or say none exists).
- **What fails.** Emails, cards, national IDs (`us-ssn`, `gb-nino` in
  capitals), IBANs (`iban`, with `gb`, grouped or not, either case), phone numbers and public IP addresses. A card is 15
  or 16 digits with a brand prefix, a length that brand issues and a Luhn
  digit, standing alone (not inside a hash or `id_...` token); 13-, 14- and
  17- to 19-digit cards aren't detected by `us` or `gb`. A whole value like
  `+447911123456` is judged by the pack for its country code, and fails
  when no listed pack has that code. Fakes in a country's fictional ranges
  (`555-01NN`, Ofcom's `07700 900NNN`, SSN area `000`, NINO prefix `QQ`)
  pass. Private, loopback, documentation and other non-public addresses
  pass, and so does `Chrome/120.0.0.0`. Bare phone digits (`6172223344`,
  `07911123456`) fail only under a column or key named for a phone
  (`phone`, `telephone`, `tel`, `mobile`, `cellphone`, `fax`, `sms`,
  `msisdn`).
- **Names and addresses under JSON keys fail unless they are fakes.**
  `personal-name` (keys like `first_name`, `customer_name`, a bare `name`
  with a person in context: the table, column or parent key names one, or a
  sibling key is personal) and `street-address` (`address`, `street`,
  `address_line1`) fail when any word isn't from Datadouble's fictional
  vocabulary (a whole fake email or URL passes too), a title or suffix
  (`Dr`, `Jr`, `III`), a street or unit word (`St`, `Road`, `Apt`) or a
  word with a digit. Answer them with a `paths` rule using `faker:
  first_name`, `last_name`, `name` or `street_address` (or `hash`: its hex
  text always holds a digit, which passes), not `format_preserving`, and
  allow only values kept real on purpose. Values that are public, such as
  the names of the professionals a product lists, are kept on purpose:
  allow their kind (`personal-name: ["%"]`) and say why in a comment above
  the entry starting `# public data: `, which a survey reads back as a
  `public_data` decision with that reason. If a hook writes names, it must
  take them from the fakes too.
- **What warns** (`warning:` in the run output, the build still passes):
  `possible-phone`, bare phone digits in any other field; `postcode` and
  `date-of-birth`, from JSON keys only, since they have no fictional range;
  values too long to scan (Oracle LOBs over 16 MB); and files in a format
  the scan can't read (see `datadouble-files`). Tell the person what each
  warning location is and let them decide.
- **Out of scope:** names and street addresses in free text, and in columns
  of their own (only JSON keys are checked). Say so if the person assumes
  the scan covers them; rules must.

## What a physical image holds

A physical image is built on a clean server: `package` restores the
anonymized rows into a fresh server and packages its files, so no engine log
or free space carries a value anonymization replaced (Redis's save is
already clean). When a person asks
whether a physical image is safe to hand out, or why it is smaller than the
source, this is the reason.

- **It holds what the logical image holds.** Schema, views, routines,
  triggers, events, sequences and counters, collations, generated and
  invisible columns and partitioning survive. Server state outside the
  databases mostly doesn't: accounts or roles a hook creates, MySQL
  components and general tablespaces, PostgreSQL's `ALTER DATABASE ... SET`
  and `ALTER ROLE ... SET`, SQL Server logins, MongoDB users. On Oracle, an
  object a hook creates is in neither image.
  MySQL `SET PERSIST` settings and PostgreSQL `ALTER SYSTEM` settings do come
  along. For logins on copies, use `package.accounts`, not a hook.
- **It costs one more restore.** Packaging a physical image takes about as
  long as `load`. If no consumer needs physical copies, suggest
  `package.formats: [logical]`.

## Accounts for copies

`package.accounts` gives physical images accounts that log in over TCP, for
consumers that serve a volume copy with the engine's official image (whose
password variables apply only to a new data directory). Read the engine
adapter's README before adding one.

- **Physical images carry them, and so every copy of one,** volume and
  instance copies alike. Logical images never do. A build that makes only
  logical images refuses `package.accounts`, as does an engine whose adapter
  can't create accounts (MySQL and PostgreSQL can).
- **Passwords may be plain text,** since copies hold no personal data; this
  is the only password a spec may hold as text (rule 6). A team that prefers
  a reference uses `{env: NAME}` or `{file: /path}`, and `ci init` passes it
  to the build job. Every other credential stays a reference.
- **`privileges`:** `all` (the default) is every privilege with the grant
  option, a PostgreSQL superuser. `read` is `SELECT` on the image's data,
  without other accounts' password hashes, but not strictly read-only: it
  can change its own password, and on PostgreSQL it keeps what `PUBLIC` has
  (temporary tables, running functions, and before version 15 creating
  objects in `public`). Suggest `read` for reporting tools and anything that
  only reads, and say what it still allows.
- **Say what `all` means.** An `all` account on a copy others can reach can
  run commands in the consumer's container, for example PostgreSQL's
  `COPY ... TO PROGRAM`. Tell the person before adding one.
- **PostgreSQL images trust local logins.** Anything inside the consumer's
  container, a sidecar or a `kubectl port-forward` logs in as `postgres`
  without a password, accounts or not. An instance copy also resets
  `postgres`'s password to its generated one, so a declared `postgres`
  account's password holds on volume copies only.
- **Names the engine can't use fail the plan:** duplicates; MySQL names over
  32 characters, `datadouble` and `datadouble-build`; PostgreSQL names over
  63 bytes, starting with `pg_`, or reserved (`public`, `none`,
  `current_user`, `session_user`, `current_role`), and `postgres` with
  `privileges: read`. An existing user of the same name, such as `root` or
  `postgres`, gets the declared password.

## Signing

`signing.cosign` signs every image `store` writes, with a key pair (`key`, a
secret reference) or keyless (`keyless: true`). Keyless signing needs the CI
system's identity token, which GitHub Actions and GitLab jobs get. On
Jenkins and Argo CD, `ci init` refuses a keyless `build` job, so give a key
pair there. On GitLab, the public Sigstore instance accepts only GitLab.com's
tokens, so use a key pair on a self-managed GitLab. `trust` on the other side
must match: a `public_key` for a key pair, `identity` and `issuer` for
keyless signatures. On GitLab.com, `issuer` is `https://gitlab.com` and
`identity` is
`https://gitlab.com/<group>/<project>//.gitlab-ci.yml@refs/heads/<branch>`:
the project, its CI configuration file and the branch the build ran from.

## Names in the stores

Each generation's directory is named `%{time}-%{version}` by default, such as
`20261205T190134Z-8.4.11`, and its files keep their fixed names
(`logical.tar.gz`, `summary.json` and so on). When someone wants names that
say more once a file is downloaded, set the spec's `layout`:

```yaml
layout:
  directory: "%{spec}-%{time}-%{version}"
  file: "%{directory}-%{file}"
```

That stores `shop-qa/omnibus/mysql-8.4/shop-qa-20261205T190134Z-8.4.11/shop-qa-20261205T190134Z-8.4.11-logical.tar.gz`.

- **Variables:** `%{spec}`, `%{group}`, `%{engine}`, `%{line}` (such as
  `8.4`), `%{version}` (the exact server version, such as `8.4.11`),
  `%{time}` and `%{id}`; `file` also takes `%{directory}`, the final name.
  Anything else is a spec error, as is text outside the variables other than
  letters, digits, `.`, `_` and `-`.
- **`file` must end with `%{file}`**, the fixed part; what comes before is a
  prefix every file of the generation shares.
- **`%{time}` is the build's start, from the generation ID**, never the clock
  at write time, so the directory and every file show the same time.
- **The names are chosen once, when the image is packaged,** and recorded in
  its summary (`identity.directory`, `identity.file_prefix`). `promote`,
  `fetch`, `prune`, `activate` and the index all use the recorded names, so
  changing `layout` later is safe: older generations keep their names and
  stay readable. A resumed generation that was already packaged keeps its
  names too.
- **`directory` must use `%{time}` or `%{id}`**, so every generation gets a
  directory of its own in every store. A name already taken in the line, as
  when two builds start in the same second, gets a suffix, `-<last four hex
  digits of the ID>` or `-<whole ID>`, as the default names do.
- **Staging ignores the file prefix:** its directories carry the same names,
  but hold `image/` and `summary.json`.

## Notifications

Who hears about a generated CI job that fails, warns or recovers is the spec's
`notify` section, not a `ci init` option: `ci init` is run again whenever
the spec, the version or the options change, and an option left off a later
run would silently drop notifications. Never edit generated files to add
them (rule 2).

```yaml
notify:
  when: [failure, warning, recovery]   # default: [failure]
  to:
    - webhook:
        url:
          env: ALERTS_WEBHOOK
    - email:
        to: [data-team@example.com]
```

- **A webhook's URL is a secret reference** (rule 6): it usually carries a
  token. Datadouble posts to it after each job's command, on every system,
  a JSON body with `spec`, `job`, `outcome`, `recovered`, `generation`,
  `error` (the error code), `run_url` and `text`. It never holds data values or secrets.
  `text` is one readable line built from the other fields, such as
  `Datadouble shop: build failed (store_failed) - <run_url>`.
  Credentials in the URL need https://, and posts use the runner's proxy
  settings (`HTTPS_PROXY`, `NO_PROXY`).
- **A webhook to a chat room takes `format: chat`**, under `webhook:` next
  to `url:`. Datadouble then posts only `{"text": ...}`, which Google Chat,
  Slack, Mattermost and Rocket.Chat incoming webhooks accept with no
  service in between. Google Chat refuses any other key, so a Google Chat
  URL always needs `chat`. Leave the default, `format: json`, for a
  receiver written for Datadouble.
- **`recovery` is a success after a run that failed, warned or was
  stopped.** A webhook gets one post for it (`outcome: success`,
  `recovered: true`, `text` saying the job recovered) and nothing for
  later successes. Each job records its last outcome for this, in the work
  directory on the production side and in `fetch.staging` on the other,
  holding only the outcome. So with `recovery` and a webhook, `ci init`
  needs `--work` for every production job (even `promote` or `lock`
  alone) and the `fetch` section on the other side; every production job
  then mounts the work directory. The first run after adding `recovery`
  has no record and posts no recovery, and a run stopped before
  Datadouble started can't be recorded.
- **Email is the CI system's own:** Jenkins mails from the Jenkinsfile,
  with `fixed` for `recovery` (a success after a failed or unstable build,
  not an aborted one); GitLab and GitHub need the manual setup `ci init`
  lists in `instructions`, and GitHub can only mail whoever started a run
  and never mails a recovery; GitLab's Pipeline status emails never mail a
  recovery either, and its Fixed pipeline notification reaches only the
  pipeline's author; Argo CD refuses email, so suggest a webhook to a
  service that mails the team.
- A failed notification never changes a job's outcome, and a job that fails
  before Datadouble starts (an image that cannot be pulled) posts no
  webhook: the CI system's own failure notifications cover that.
- Each attempt posts, so a job the system runs again after a failure (a
  Kubernetes Job's `backoffLimit`) usually notifies twice. On Argo CD a
  failed follower (`promote` after `build`) fails the Job without running
  the pod again, so its leader is not built, or heard from, twice; tell the
  person to run the follower's own CronJob once its problem is fixed.
- After changing `notify`, run `ci init` again for both sides, so every job
  gets the webhook's variable, and tell the person to define it.
