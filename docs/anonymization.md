# Anonymization

The rows `extract` copies are real production data, personal data included.
Before anything leaves production, Datadouble rewrites that data so it no
longer describes real people. This is **anonymization**.

It runs in the `transform` stage, against the working database: the
throwaway database that `load` filled with the extracted rows. It comes before
`package` and `verify`, so the image is built from anonymized data, and
verification checks the result.

You declare rules per column in the spec. Engines without columns use a field
path or a key pattern instead. This page covers, in order:

1. the strategies a rule can use, and how they run;
2. expressions, the strategy that runs inside the engine, and how each engine
   supports it;
3. hooks, for changes that don't fit one column;
4. values you keep real on purpose, and how verification's personal data scan
   treats them.

The examples use the online shop from
[subsetting](subsetting.md#an-example-database).

## Strategies

Each rule picks one strategy:

| Strategy | Effect | Example |
|---|---|---|
| faker | Replace with a generated value of a given kind | `first_name`, `email`, `phone_number` |
| hash | Replace with a keyed hash, so equal inputs stay equal | Join keys held in non-key columns |
| null | Set to `NULL` | Free-text notes |
| format-preserving | Replace with a value of the same shape | Card numbers, national IDs |
| expression | Replace with an engine-native expression over the row, optionally only where a condition holds | `CONCAT('user-', id, '@example.com')` |
| scrub | Replace the emails and phone numbers found inside text, and keep the rest | Support notes, survey answers |
| paths | Apply a rule to each value a JSON path finds inside a JSON document | `$.Email`, `$.Contacts[*].Phone` |

Here are rules for the shop's `customers` table:

```yaml
anonymize:
  customers:
    email:
      faker: email
      unique: true
    last_name:
      faker: last_name
    password:                               # hex, or a 32-bit integer in integer columns
      hash:
        length: 40
    card_number:
      format_preserving:
        luhn: true
    notes:
      null: {}
secrets:
  anonymization_key:                            # optional; a random key per generation otherwise
    env: ANONYMIZATION_KEY
```

The plan checks that each rule fits its column:

- `faker` needs a text column, except `date_of_birth`, which also takes date
  and timestamp columns;
- `hash` and `format_preserving` need a text or integer column;
- `null` needs a column that can be null;
- `scrub` needs a text column;
- `paths` needs a text column, or a JSON column on the SQL engines that
  support it (see [values inside JSON documents](#json-paths)).

Rules on primary key columns, or on columns a reference uses (declared or
virtual), are refused, whatever the strategy (decision 52). Where a key
holds personal data, the tables that hold it can be excluded or kept
structure-only. Or an `after_transform` [hook](#hooks) can rewrite the key in
every one of those tables, and keeping the references matching is then up to
the hook.

Rules on generated columns are refused too. A generated column (MySQL's
`VIRTUAL` and `STORED GENERATED`, PostgreSQL's `GENERATED ALWAYS AS`, SQL
Server's computed columns and Oracle's virtual columns) holds no value of
its own: the engine computes it from other columns, and refuses to update
it. Personal data in a generated column is anonymized through the columns it
is computed from. Take a `leads` table whose `email_upper` column is
`UPPER(JSON_UNQUOTE(JSON_EXTRACT(payload, '$.Email')))`. A rule on
`email_upper` fails the plan, naming `payload`. A `paths` rule on `payload`
for `$.Email` anonymizes both, because the copy computes `email_upper` from
the anonymized document. The catalog lock records each generated column's
sources (`generated_from`), and the plan finds them there.

### Faker values are deterministic

A naive faker would give `alice@example.com` a different fake address every
time it appears. Then a join on email between two tables would stop matching.

So Datadouble seeds each generated value from two things:

- the input value;
- a secret key: `secrets.anonymization_key` when the spec gives one, or else a
  random key per generation. A generation is one build of the spec, kept
  across resumes (see
  [architecture](architecture.md#artifacts-manifests-and-resumability)).

The same input therefore gets the same fake value of a given kind in every
table, and joins on columns such as email still match. Without
`secrets.anonymization_key`, though, each build's fake values differ from the
last build's, so test data someone noted down from one image won't be in the
next. Set the key if fake values must stay the same from build to build.

A rule can require uniqueness (`unique: true`). The generator then retries
until it finds a unique value, or fails the run.

### Values written differently {#normalization}

Deterministic fakes only help when the inputs match exactly, and real tables
often don't. One table stores `Alice@Example.com` and another
`alice@example.com`. A support tool stores `(217) 555-1234` where the orders
table stores `2175551234`. Each pair is one person.

So before seeding, Datadouble normalizes the input for its faker kind.
Inputs that normalize to the same text get the same fake:

| Kinds | Normalization |
|---|---|
| `email` | Trim surrounding whitespace and case-fold |
| `phone_number` | Keep only the digits, and drop the leading `1` of an 11-digit number (the North American country code) |
| `first_name`, `last_name`, `name`, `user_name`, `street_address`, `city`, `postcode`, `company` | Trim, collapse runs of whitespace, and case-fold |
| `url`, `ipv4`, `text`, `date_of_birth` | None: the exact value |

The `hash` and `format_preserving` strategies don't normalize. They are used
for keys, where every character counts.

The fake then takes the input's shape, so it fits where the input was:

- For emails, names, addresses and companies, an input whose letters are all
  upper case gets an upper-case fake. An input whose letters are all lower
  case gets a lower-case fake. Mixed case keeps the generated fake's case.
- A phone number with ten digits, or eleven starting with `1`, keeps its
  layout when nothing but `+`, parentheses, `-`, `.` and spaces sits
  between the digits. The fake's digits take the places of the input's, so
  `(217) 555-1234` becomes something like `(468) 555-0142`, and `2175551234`
  becomes `4685550142`. Any other value, such as a number with a name or
  note beside it, becomes a generated `+1-468-555-0142` whole.

With `unique: true`, two inputs that normalize alike start from the same
fake. The second one is retried until it gets a fake of its own. That fake
differs from the one the same input gets in columns without `unique`, so a
join on that value between the two columns no longer matches. Only values
that collide this way are affected.

### Faker kinds

The faker kinds are:

- `first_name`, `last_name`, `name`, `user_name`;
- `email`, `phone_number`;
- `street_address`, `city`, `postcode`;
- `company`, `ipv4`, `url`;
- `text`, `date_of_birth`.

Generated values stay out of real ranges, so verification's personal data scan
does not mistake them for real data:

- emails and URLs use the reserved `example.com`, `example.net` and
  `example.org` domains;
- phone numbers use the fictional `555-01xx` range;
- IP addresses use the `192.0.2.0/24` documentation range.

### How value-by-value strategies run

The faker, hash, format-preserving, scrub and paths strategies work value by
value.
Each distinct value of the column is read once and mapped in the Datadouble
process. The engine then applies the mapping.

### Values inside JSON documents {#json-paths}

Many tables keep personal data inside JSON documents. A `leads` table might
have a `payload` column holding documents like this one:

```json
{"FirstName": "Alice", "Email": "alice@example.net", "Phone": "(217) 555-1234",
 "Address": {"Street": "12 Main St", "City": "Springfield"},
 "Contacts": [{"Email": "bob@example.net"}],
 "Extra": "{\"referrer\": \"carol@example.net\"}"}
```

A rule on the whole column could only replace or null the whole document.
The `paths` strategy gives each JSON path in the document its own rule
instead:

```yaml
anonymize:
  leads:
    payload:
      paths:
        $.FirstName:
          faker: first_name
        $.Email:
          faker: email
        $.Phone:
          faker: phone_number
        $.Address.Street:
          faker: street_address
        $.Contacts[*].Email:
          faker: email
        $.Extra:
          paths:
            $.referrer:
              faker: email
```

A path starts with `$`, the whole document, and continues with steps:

- `.name` or `["name"]` for an object's member. Use the bracket form for
  names with spaces, dots or other punctuation.
- `[0]` for an array's element. A negative position counts from the end, so
  `[-1]` is the last element.
- `[*]` or `.*` for every element of an array or every member of an object.

A bad path fails when the spec is read.

The rule at a path can be `faker`, `hash`, `format_preserving`, `scrub` or
`null`. It can also be `paths` again, for a string that holds JSON of its own (`$.Extra`
above), or to group rules under an object. `expression` is not allowed,
because it runs in the engine, and neither is `unique`, which applies to
whole columns.

The rules use the same deterministic generator as rules on whole columns.
So `alice@example.net` inside the document gets the same fake as
`alice@example.net` in `customers.email`, and the same
[normalization](#normalization) applies.

Only the values a path finds change:

- A path that finds nothing, because a member or element is missing, changes
  nothing. No member is ever added.
- A JSON `null` or a boolean at a path stays as it is.
- A number is read as its JSON text. When the replacement reads as a number,
  it stays a number. Otherwise it becomes a string. A `hash` of an integer
  is always a number. A `format_preserving` replacement keeps digits as
  digits, but turns the `e` of an exponent into another letter and can start
  a decimal with `0`, so `1.5e10` or `10.5` may become strings.
- An object or array at a path fails the run under any rule except `null` and
  `paths`. Replacing a whole object with a string is almost never what was
  meant. Give a path to the values inside it.
- A value that is not valid JSON stays as it is. Verification's
  [personal data scan](#values-kept-on-purpose) still reads it.
- A document whose object names the same member twice fails the run. A
  JSON parser keeps only one of the two values, so a rule would never see
  the other.

A document that no rule changes keeps its exact text. A document that
changes is written back with standard spacing (`", "` and `": "`), and its
numbers keep their exact text. Engines that store JSON in their own form,
such as PostgreSQL's `jsonb` and MySQL's `JSON`, normalize it again when
they store it.

Each distinct document is read through the Datadouble process, like any
value-by-value strategy, so a large JSON column takes time and memory in
proportion to its distinct documents.

Which columns take `paths` depends on how the engine holds JSON:

| Engine | Columns `paths` applies to |
|---|---|
| PostgreSQL | `json`, `jsonb` and text columns |
| MySQL | `JSON` and text columns |
| SQL Server | `json` and text columns |
| Oracle | Text columns up to 4,000 bytes, the limit of every value-by-value rule on Oracle. Not `JSON` or `CLOB` columns. |
| MongoDB, Elasticsearch, OpenSearch, Redis, Salesforce | Text fields holding JSON. A field holding an object is not JSON text: give its nested fields their own rules by field path, such as `address.city`. |
| Files (`files:`) | None |

### Emails and phone numbers in free text {#scrub}

Free-text columns are worth keeping in copies. Support notes, survey answers
and email bodies are what developers test search, layout and reports
against. They also hold whatever people typed, including email addresses
and phone numbers: "call me at (217) 555-1234 or alice@example.net".

A `null` rule throws the text away, and `faker: text` replaces it with
nonsense. The `scrub` strategy replaces only the emails and phone numbers it
finds, and keeps the rest of the text:

```yaml
anonymize:
  support_tickets:
    body:
      scrub: [email, phone_number]
```

A rule lists one or both kinds, named after the faker kinds that replace
them. Each match gets the fake that the same value would get in a column of
its own, with the same [normalization](#normalization). So
`Alice@Example.com` in a note gets the same fake as `alice@example.com` in
`customers.email`, and `(217) 555-1234` keeps its layout with fictional
`555-01xx` digits. The replacements pass verification's
[personal data scan](#values-kept-on-purpose).

The patterns are deliberately plain:

- An email is `[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+[.][A-Za-z]{2,}`, starting
  where a run of those local-part characters starts.
- A phone number is a North American ten-digit number, with an optional
  `1` or `+1` in front, optional parentheses around the area code and an
  optional `-`, `.` or space between the groups:
  `(?<![0-9])(?:[+]?1[-. ]?)?[(]?[2-9][0-9]{2}[)]?[-. ]?[0-9]{3}[-. ]?[0-9]{4}(?![0-9])`.
  The number may not touch other digits, so longer runs such as twelve-digit
  order numbers, and dates such as `2024-05-01`, are left alone. A leading
  `1` or `+1` stays as written, in front of the fake's ten digits.

Phone numbers in other countries' formats are not found. Neither are names,
addresses or anything else a person might type. Use `null` for text that
may hold those, or check it with verification's assertions.

Emails are replaced first, so digits inside an address go with it. Like the
other value-by-value strategies, `scrub` reads each distinct value through
the Datadouble process, so a large free-text column takes time and memory in
proportion to its distinct text. It works on the text columns of every
engine with value rules, and on text values inside JSON as the rule at a
path. On Oracle, the 4,000-byte limit of value rules applies.

## Expressions

Many anonymization needs are easiest to state as an expression over the row
itself, in the engine's own language. Here, each customer's email becomes one
built from their ID, except for staff addresses, and the last login IP is
cleared:

```yaml
anonymize:
  customers:
    email:
      expression: "CONCAT('user-', id, '@example.com')"
      where: "email NOT LIKE '%@company.com'"
    last_login_ip:
      null: {}
```

### How rules become updates {#how-rules-become-updates}

On the SQL engines, Datadouble turns each table's rules into one `UPDATE`
statement in the working database. Other engines use their own bulk updates
(see [engines without SQL](#engines-without-sql)). So expressions run inside
the database, with no round trip per row.

An update changes only the columns its rules name. On MySQL, some details
differ:

- `ON UPDATE CURRENT_TIMESTAMP` columns keep their values.
- Triggers are set aside while the rules and hooks run.
- Hooks (below) are SQL as written. So a hook's `UPDATE` on MySQL stamps such
  columns unless it assigns them itself:
  `SET label = 'done', changed = changed`.
- MySQL applies a table's assignments in order. So an expression that reads
  another rule's column sees that column's new value. On PostgreSQL, it sees
  the original.

The plan refuses rules on generated columns (see
[strategies](#strategies)), but a hook is SQL as written. A hook that assigns a
generated column fails in `transform`, and the error explains why (see
[reading an engine error](architecture.md#reading-errors)). Assign the
columns it is computed from instead, and the server recomputes it.

### Large tables {#large-tables}

One `UPDATE` over a table of millions of rows is one long transaction. The
server keeps undo records for every row it changes, holds its locks until
the end and reports no progress. A failure near the end throws away hours of
work, and the rollback can take as long again.

So the SQL engines split large tables into chunks, and each chunk's `UPDATE`
commits on its own. A table is split when its primary key is a single integer
column that no rule changes. Each chunk covers a range of that column,
`chunk_rows` rows long, and the next range is found by reading the key in
order. The default is 10,000 rows. Tables with wide rows, such as
large text or JSON columns, may want fewer:

```yaml
transform:
  chunk_rows: 2000
```

Every other table is updated in one statement. That covers tables without a
primary key, keys of several columns, keys of other types, and keys a rule
rewrites. Keys of other types are left out because timestamps, decimals and
text can come back from the server with less precision or in a different
form. A range built from such a value could hold a row twice, and a value
rule would then replace an already replaced value. A key of several columns
can repeat its first column across many rows, so a range of it could hold far
more than a chunk.

Chunks change one thing an expression can see. An expression that reads
other rows of its own table, such as
`(SELECT name FROM users u WHERE u.id = manager_id)`, sees the rows earlier
chunks have already anonymized. In one statement it would see every row as it
was. If an expression depends on other rows of its table, read them from a
table no rule changes, or make the change in an `after_transform` hook.

No transaction spans the whole stage, so a failed `transform` leaves a copy
in which some tables, or part of one, are anonymized. That copy is never
packaged. The stage writes its manifest only after every rule and hook has
run, and `package` refuses to start without it. A resumed build discards the
half-done copy and copies the loaded database again, so the rules always start
from the original rows.

### Why expressions are column rules

Expressions could have been free-form scripts. They are column rules instead,
because then Datadouble knows which columns each rule rewrites. That matters
in two places:

- The `transform` stage's manifest records each covered column with a
  fingerprint of its rule. Changing a rule redoes `transform` and the stages
  after it, and reuses the extract and load.
- Resolving a strict-mode failure by adding an anonymization rule works the
  same way for expressions as for any other strategy (see
  [strict mode](excludes-and-strict-mode.md#failure-output)).

### Engines without SQL {#engines-without-sql}

The expression strategy uses whatever server-side expression language the
engine has. An adapter that has none doesn't offer the strategy, and the plan
fails if a spec uses it there.

| Engine | Expression language | Applied with |
|---|---|---|
| PostgreSQL, MySQL, SQL Server, Oracle | SQL, in the engine's dialect | `UPDATE … SET … WHERE …` |
| MongoDB | Aggregation expressions (`$concat`, `$toString`, …) | `updateMany` with an update pipeline |
| Elasticsearch, OpenSearch | Painless | `_update_by_query` |
| Redis | Lua | A script run per matching key |
| Salesforce | None (the working copy is not a server Datadouble can run code in) | Not offered; use the other strategies |
| Files (`files:`) | None | Not offered; `files.cleanup` runs shell commands in the copy instead |

For MongoDB, a rule's `expression` is an aggregation expression, and its
`where` is a query filter. Both are written in Extended JSON:

```yaml
anonymize:
  comments:
    text:
      expression: '{"$concat": ["comment ", {"$toString": "$_id"}]}'
      where: '{"flagged": {"$ne": true}}'
```

## Hooks {#hooks}

Column rules cover most needs. Some changes aren't column-shaped, though:

- updates that span several tables;
- deleting rows;
- inserting seed data, such as test accounts.

Those go in hooks. There are two hook points:

- `before_load`: for server settings and extensions;
- `after_transform`: runs after all column rules, and before `package` and
  `verify`, so its effects are verified too.

### Declaring what a hook rewrites

Datadouble cannot see inside a hook's SQL. So an `after_transform` hook that
rewrites personal data declares which columns it rewrites, under `rewrites`.
The plan checks that each one is a column in the catalog, and the `transform`
stage's manifest records them beside the columns the rules cover:

```yaml
hooks:
  after_transform:
    - sql: |
        UPDATE orders o SET shipping_address = a.anonymized
        FROM address_map a WHERE a.id = o.address_id
      rewrites: [orders.shipping_address]
```

A hook's declared columns are taken on trust. `verify` is what checks the
result.

### Engines that don't run hooks

Engines say whether they run hooks, and the plan fails if a spec gives hooks
to one that doesn't. MongoDB, Elasticsearch, OpenSearch, Redis and Salesforce
don't. For MongoDB, decision 68 gives the reason: its column rules cover what
hooks would, and a script language there would be a second anonymizer that
Datadouble cannot see into.

## Values kept on purpose

Rules can miss a column, and some values stay real on purpose. So
verification's `pii-scan` check reads every text and JSON column of the
restored image and looks for:

- emails outside reserved domains such as `example.com` and `.test`;
- card numbers: a brand's prefix and length, and a valid Luhn check digit
  (below);
- US Social Security numbers in their valid ranges;
- phone numbers outside the fictional range: formatted ones such as
  `(617) 222-3344` anywhere, and E.164 numbers such as `+16172223344` as a
  whole value. A `+1` number must also be a valid NANP number;
- unformatted NANP numbers such as `6172223344`, as a whole value (see
  below);
- public IPv4 and IPv6 addresses.

The anonymizer writes its fakes in ranges the scan accepts. The
`phone_number` faker uses the fictional range, `555-0100` to `555-0199` in
any area code. The `ipv4` faker uses `192.0.2.0/24`, a documentation range.

An address that is not public identifies no one, so the scan accepts private,
loopback, link-local, shared, multicast and unspecified addresses
(`0.0.0.0`), the documentation ranges (`192.0.2.0/24`, `198.51.100.0/24`,
`203.0.113.0/24`, `2001:db8::/32`) and their IPv6 equivalents. A dotted quad
right after a word and a slash, such as `Chrome/120.0.0.0` in a user agent,
is a version number, not an address.

Ten bare digits are as often an order number or an identifier as a phone
number. So the scan fails such a value only in a column or JSON key whose name
says phone (`phone`, `telephone`, `tel`, `mobile`, `cellphone`, `fax`, `sms`
or `msisdn`, in any case style). In any other column or key it reports a
`possible-phone` warning, which does not fail verification.

About one in ten random digit strings passes the Luhn check, so long
identifiers such as site, ad or certificate IDs would often look like cards.
The scan counts a run of 15 or 16 digits (or the usual groups of four, or
Amex's 4-6-5) as a card only when it also starts with a brand's prefix and
has a length that brand issues, and when it stands alone: digits that are part
of a longer token, such as `id_4111111111111111` or a hex hash, don't count.

Card brands also issue 13-, 14- and 17- to 19-digit numbers: old Visa and
Diners Club cards, and 19-digit debit, Maestro and UnionPay cards. The scan
doesn't count those lengths. They are rare, or common only in some regions,
and long numeric IDs have the same lengths. Locale packs
([#188](https://github.com/datadouble/datadouble/issues/188)) are where a
region's other card lengths will be added.

| Brand | Prefixes | Lengths |
|---|---|---|
| Visa | 4 | 16 |
| Mastercard | 51 to 55, 2221 to 2720 | 16 |
| American Express | 34, 37 | 15 |
| Discover | 6011, 644 to 649, 65 | 16 |
| JCB | 3528 to 3589 | 16 |
| Diners Club | 36, 38, 300 to 305 | 16 |

The scan finds personal data by its shape. Names and street addresses in free
text have no shape it can check, so it does not look for them there. Rules
must cover such columns.

### Inside JSON documents

A JSON column, or a text column holding JSON, keeps its personal data under
keys. The scan parses any value that is a JSON object or array and checks
each value inside it on its own. A string inside the document that holds
JSON itself, as event payloads often do, is parsed and checked the same way.
A document nested too deeply to walk is checked as one string.

The report names each finding by column and JSON path, such as
`events.payload$.user.email`. A path starts at `$` and adds `.key` for each
object key, and `[*]` for any element of an array. JSON numbers are checked
only as phone numbers and postcodes, since long numbers are usually
identifiers.

Keys can be data too, as in a map keyed by user names, and a path must not
repeat them. So a path names a key only when the key repeats: it appears in
at least 10 of the column's documents, and in at least 1% of them. Field
names repeat across documents; user names, order numbers and email addresses
used as keys do not. Any other key is written `.*`, and so is a key that is
not a plain identifier or that a detector flags. A column with few documents
has few named keys: with fewer than 10, every key is `.*`.

Inside documents, the key also tells the scan what a value is:

- a person's name under `first_name`, `lastName`, `full_name`, `surname`, or
  a person word and `name`, such as `customer_name` or `contact_name`;
- a person's name under a bare `name`, but only with a person in context:
  the table, the column or the parent key names one (`customer`, `contact`,
  `user`, `patient`, `member` and similar words), or a sibling key holds
  personal data (`email`, `phone`, `dob`, `address` and the like);
- a street address under `address`, `street` or `address_line1`;
- a postcode under `zip` or `postcode`;
- a date of birth under `dob` or `birthdate`.

A value under such a key is reported unless it is a placeholder, such as an
empty string, `n/a`, `redacted` or one character repeated. These findings
are warnings: they don't fail verification, and the run lists them with
`warning:`. The anonymizer's fakers write realistic names and addresses, so
the scan cannot yet tell a real one from a generated one
([#186](https://github.com/datadouble/datadouble/issues/186) will give
fakes their own vocabulary, so that these can fail). Look at each warning,
and cover the path with a [`paths` rule](#json-paths) or allow it once you
know the values are safe. A location with any other kind of finding fails as usual.

### Values the scan cannot read

Most engines give the scan every value whole. Oracle reads a `CLOB`, `NCLOB`
or `JSON` value whole up to 16 MB (16,777,216 characters). A longer value is
not scanned, and the report gives a warning naming the column and the number
of such values, so that it never passes unseen.

Engines whose documents are made of fields, MongoDB, Elasticsearch and
OpenSearch, scan each string field as a column of its own, named by its field
path. They don't read an object field as one JSON document, since its fields
are already scanned.

### Allowing values

Every report gives counts per column or path and kind, never the values found
(decision 55).

Sometimes rules leave values real on purpose. The `where` in the expression
example above keeps `@company.com` addresses. The scan would flag those, so
the spec lists them as allowed patterns, per column:

```yaml
verify:
  pii_scan:
    allow:
      customers.email: ["%@company.com"]
```

The patterns are SQL `LIKE` patterns, and each must match the whole value.
The plan records them (`pii_allow`). A value that matches a detector, and
that no allow pattern covers, still fails verification.

For values inside JSON documents, add the path to the column. Paths take
the syntax of [`paths` rules](#json-paths), so the path a report names can be
copied as it is:

```yaml
verify:
  pii_scan:
    allow:
      events.payload$.user.email: ["%@company.com"]
      events.payload$.contacts[*].phone: ["617%"]
```

A path's patterns are matched against the value at that path, not the whole
document, so allowing one key leaves every other key in the document checked.
`.*` and `[*]` match any member or element. So `events.payload$.*.email`
covers `user.email` and `by_user.jsmith.email` alike, even though the report
names the second `$.by_user.*.email`. `["first name"]` names a key that is not
a plain identifier, and `[0]` or `[-1]` one element of an array. For a path
that ends in `.*`, the patterns match the keys there too. A column's own
patterns match its whole values, and the scan does not look inside a value
they match. A path outside that syntax fails the plan. The plan does not
check that a path exists in the data.

A list of patterns excuses every kind of finding. An allowance meant for one
kind should not hide another, so the patterns can be given per kind instead,
as a mapping from the kind's name, as the report spells it, to patterns:

```yaml
verify:
  pii_scan:
    allow:
      sites.config$.SiteId:
        payment-card: ["%"]
      requests.client:
        ip-address: ["8.8.8.8"]
```

Here a long `SiteId` that happens to look like a card number passes, but an
email address or a phone number under `SiteId` still fails. The second entry
accepts the whole value `8.8.8.8` in `requests.client` as an IP address, and
excuses nothing else. A kind the scan does not report fails the plan.
