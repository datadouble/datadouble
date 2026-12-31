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
4. shortening long text, which saves space and anonymizes nothing;
5. values you keep real on purpose, and how verification's personal data scan
   treats them;
6. locale packs, which hold what the scan and the fakers know about each
   country's data.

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
| fixed | Replace with one value, the same in every row | An IP address set to `0.0.0.0`, a country set to `US` |
| expression | Replace with an engine-native expression over the row, optionally only where a condition holds | `CONCAT('user-', id, '@example.com')` |
| scrub | Replace the emails, phone numbers, card numbers, national IDs, and on request names and addresses, found inside text, and keep the rest | Support notes, survey answers |
| paths | Apply a rule to each value a JSON path finds inside a JSON document | `$.Email`, `$.Contacts[*].Phone` |

One more rule, [`shorten`](#shorten), goes in the same place in the spec, and
is not in this table because it doesn't anonymize.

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
      faker: credit_card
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
- `fixed` needs a text, integer, decimal, float, boolean, date or timestamp
  column, and a value of that kind the column can store (see
  [one value in every row](#fixed));
- `null` needs a column that can be null;
- `scrub` and `shorten` need a text column;
- `paths` needs a text column, or a JSON column on the SQL engines that
  support it (see [values inside JSON documents](#json-paths)).

The plan can't check that a replacement fits the column's length, because
that depends on the data. The transform handles it instead, as
[replacements longer than their column](#column-limits) explains.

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

Some stored columns are the opposite case: they hold their own values, but
the engine builds them from other columns on some rows. With Salesforce's
Person Accounts on, a business account's `Name` is set by hand, while a
person account's `Name` is built from `FirstName` and `LastName`. The copy
never rebuilds it, so on those rows it keeps the real name whatever rules
the parts have. The catalog records such a column's parts (`derived_from`).
A plan that anonymizes any of them fails unless the column has a rule of its
own that anonymizes it too.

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
| `phone_number` | Keep only the digits, and drop the country code or trunk prefix of the pack's numbering plan, such as the leading `1` of an 11-digit North American number |
| `national_id`, `iban` | Remove spaces and dashes, and case-fold |
| `credit_card` | Keep only the digits |
| `first_name`, `last_name`, `name`, `user_name`, `street_address`, `city`, `postcode`, `company` | Trim, collapse runs of whitespace, and case-fold |
| `url`, `ipv4`, `text`, `date_of_birth` | None: the exact value |

The `hash` and `format_preserving` strategies don't normalize. They are used
for keys, where every character counts.

The fake then takes the input's shape, so it fits where the input was:

- For emails, names, addresses, companies, national identifiers and
  International Bank Account Numbers (IBANs), an input whose letters are all upper case gets an upper-case fake. An
  input whose letters are all lower case gets a lower-case fake. Mixed case
  keeps the generated fake's case.
- A national identifier or IBAN written without spaces or dashes gets a fake
  without them too.
- A card number keeps its layout when nothing but spaces and dashes sits
  between its digits. The fake has as many digits as the input when a brand
  issues that length, so `4111-1111-1111-1111` becomes something like
  `4532-0918-2214-7765`. Any other value gets a fake's bare digits.
- A phone number keeps its layout when it is a number of the pack's
  numbering plan and nothing but `+`, parentheses, `-`, `.` and spaces sits
  between the digits. With the `us` pack, that is ten digits, or eleven
  starting with `1`. The fake's digits take the places of the input's, and
  a country code or trunk prefix stays as written. So `(217) 555-1234`
  becomes something like `(468) 555-0142`, and `2175551234` becomes
  `4685550142`. Any other value, such as a number with a name or note beside
  it, becomes a generated `+1-468-555-0142` whole.
- A `date_of_birth` fake in a text column keeps the layout of the date it
  replaces: the order of its parts, the separator and the number of digits. So
  `25/02/1990` becomes something like `14/09/1957`, and `25021990` becomes
  `14091957`. See [dates in text columns](#text-dates).

With `unique: true`, two inputs that normalize alike start from the same
fake. The second one is retried until it gets a fake of its own. That fake
differs from the one the same input gets in columns without `unique`, so a
join on that value between the two columns no longer matches. Only values
that collide this way are affected.

### Dates in text columns {#text-dates}

A text column can hold dates in many layouts. A `date_of_birth` fake follows
these:

| Layout | Examples |
|---|---|
| Year, month, day | `1990-02-25`, `1990/2/25`, `19900225` |
| Day, month, year | `25.02.1990`, `25/2/90`, `25021990` |
| Month, day, year | `02/25/1990`, `2-25-90`, `02251990` |
| Year alone | `1990` |

The separator is `-`, `/`, `.` or a space. A year with four digits is between
1800 and 2199. A month or day of `00`, which some systems store for an unknown
one, stays `00`.

`02/03/1990` doesn't say which part is the day. Its fake has a day of 12 or
less, so it is a date whichever way the application reads it.

A value in no such layout, such as `1 March 1990` or `unknown`, gets an ISO
date, such as `1957-09-14`. Date and timestamp columns always do.

### Faker kinds

The faker kinds are:

- `first_name`, `last_name`, `name`, `user_name`;
- `email`, `phone_number`;
- `street_address`, `city`, `postcode`;
- `company`, `ipv4`, `url`;
- `text`, `date_of_birth`;
- `national_id`, `iban`, `credit_card`.

Generated values stay out of real ranges, so verification's personal data scan
does not mistake them for real data:

- emails and URLs use the reserved `example.com`, `example.net` and
  `example.org` domains;
- phone numbers use a range the country sets aside for fiction, such as
  `555-01xx` in North America;
- national identifiers use a prefix the country never issues, such as area
  number `000` for a US Social Security number;
- IBANs have wrong check digits, so no bank account has them;
- card numbers start with a brand's prefix but have a wrong Luhn check
  digit, so no issued card has them;
- IP addresses use the `192.0.2.0/24` documentation range;
- names, user names and street names come from a
  [fictional vocabulary](#fictional-vocabulary).

Phone numbers, national identifiers, IBANs, street suffixes, cities,
postcodes and companies depend on the country, and so do the words of
`text` fakes and the dates `date_of_birth` writes. They come from a [locale pack](#locale-packs): the
first pack in `verify.pii_scan.locales`, which is `us` unless the spec says
otherwise. A rule can name another pack with `locale`, as long as the spec
lists it there too:

```yaml
verify:
  pii_scan:
    locales: [us, gb]
anonymize:
  uk_customers:
    mobile:
      faker: phone_number
      locale: gb
    nino:
      faker: national_id
      locale: gb
```

The plan fails when a rule names a pack the spec doesn't list, because the
scan would not know that pack's fictional ranges. It also fails for `iban`
from a pack whose country has no IBANs, such as `us`.

Use `faker: iban` for IBAN columns rather than `format_preserving`. A
format-preserving replacement has random check digits, so about one in 97
is a valid IBAN, and verification fails on it.

The same goes for card numbers and national IDs in text and JSON columns.
Use `faker: credit_card`, whose fakes fail the Luhn check, and `faker:
national_id`, whose fakes come from the pack's never-issued range. A
format-preserving card number with `luhn: true` passes Luhn and keeps a real
brand prefix, so the scan flags about one in four, and most
format-preserving US Social Security numbers land in issued ranges. Keep
`format_preserving` for identifiers the scan doesn't judge, such as account
numbers, and for numbers in integer columns, which the scan doesn't read.

### A fictional vocabulary for names and streets {#fictional-vocabulary}

Fake emails and phone numbers sit in reserved ranges, so verification can
tell them from real ones. Names and street addresses have no such range. If
the fakers drew names from lists of real names, a real name the rules
missed would look exactly like a fake one, and the scan could only warn.

So Datadouble makes a range of its own: a vocabulary of generated,
pronounceable words that are not real names. It ships with Datadouble and
holds 4,000 first names, 6,000 surnames and 2,000 street names. A script in
the repository (`scripts/vocabulary.py`) builds it from syllables, drawn
from a fixed seed. It keeps only words that are on none of these lists:

- the 2000 US Census surnames: every surname held by 100 or more people;
- the 1990 US Census surnames, female first names and male first names;
- the first names and surnames of every country Faker has data for;
- Faker's list of common English words, so that a name such as `This`
  never reads as one.

The same lists always give the same words. The script records the SHA-256
digest of each download and Faker's version in `sources.txt` beside the
words, so anyone can rebuild the files and compare. The Social Security
Administration's first-name lists refuse automated downloads, so they are
not among the filters. A generated word can still match a rare name that is
on none of the lists.

The fakers draw from it:

| Kind | Fake |
|---|---|
| `first_name` | A first name, such as `Prousen` |
| `last_name` | A surname, such as `Flostley` |
| `name` | A first name and a surname, such as `Prousen Flostley` |
| `user_name` | The two in lower case, joined by a dot: `prousen.flostley`. The `email` faker uses the same form before its domain. |
| `street_address` | A house number, a street name and the pack's suffix, such as `412 Jilfield Ave` with `us` or `27 Jilfield Close` with `gb` |

Fakes stay deterministic as before: the same input and key give the same
fake. Cities, postcodes and companies still come from Faker's data for the
pack's country, since they don't identify a person on their own.

The scan then uses the vocabulary for values under JSON keys that name a
person's name or a street address (see
[inside JSON documents](#inside-json-documents)). Such a value passes when
every word in it is one of these:

- a vocabulary word, in any case;
- for names, a title, suffix or connector: `Mr`, `Mrs`, `Ms`, `Mx`, `Miss`,
  `Dr`, `Prof`, `Sir`, `Dame`, `Jr`, `Sr`, `II`, `III`, `IV` and `and`;
- for addresses, a street suffix of a pack in use (`St`, `Ave`, `Road`,
  `Close` and the like, short or in full) or a unit word (`Apt`,
  `Apartment`, `Unit`, `Suite`, `Ste`, `Flat`, `Floor`, `Fl`, `No`);
- a word with a digit in it, such as a house number, `4B` or a hash.

A whole value that is an email or URL in a reserved domain, as the fakers
write them, passes too. Mail libraries keep a recipient as a `name` and an
`address`, and the address there is an email.

Punctuation between words doesn't count. So `Dr. Prousen Flostley Jr.` and
`412 Jilfield Ave, Apt 4` pass, and `Mary`, `12 Main St` and `Prousen
O'Brien` fail.

### How value-by-value strategies run

The faker, hash, format-preserving, fixed, scrub and paths strategies work
value by value.
Each distinct value of the column is read once and mapped in the Datadouble
process. The engine then applies the mapping.

### Replacements longer than their column {#column-limits}

A replacement can be longer than the value it replaces. `scrub` turns
`a@b.co` into a full fake address, and a `faker` email can be longer than
the real one. When the original value already fills its column, as free text
at the limit of a MySQL `TEXT` column often does, the longer replacement no
longer fits, and the engine would refuse the update.

So the SQL adapters and Salesforce's tell the transform how much each text
column holds, measured the way the engine measures it:

| Engine | Counted in characters | Counted in bytes | Counted in UTF-16 code units | No limit |
|---|---|---|---|---|
| MySQL | `VARCHAR(n)`, `CHAR(n)` | `TINYTEXT` (255), `TEXT` (65,535), `MEDIUMTEXT` (16,777,215) | | `LONGTEXT` |
| PostgreSQL | `varchar(n)`, `char(n)` | | | `text`, `varchar` |
| SQL Server | | `varchar(n)`, `char(n)` | `nvarchar(n)`, `nchar(n)` | `(max)`, `text`, `ntext` |
| Oracle | `VARCHAR2(n CHAR)`, `CHAR(n CHAR)` | `VARCHAR2(n BYTE)`, `CHAR(n BYTE)` | `NVARCHAR2(n)`, `NCHAR(n)` | `CLOB` |
| Salesforce | | | every text field, such as `string(80)` or `textarea(32000)` | |

Bytes are counted in UTF-8, which is how `utf8mb4` and `AL32UTF8` store text.
A single-byte character set never takes more, so a value that fits in UTF-8
fits there too. MongoDB, Redis, Elasticsearch and OpenSearch values have no
limit here.

A `faker`, `hash`, `format_preserving` or `scrub` replacement that doesn't
fit is cut to the longest start of it that does, ending on a whole
character. The cut keeps only replaced text. It never brings back any of the
original, since the start of a scrubbed note is the scrubbed note, not the
real one. Free text cut at its end loses its tail, which a value at the
column's limit has usually lost at the source already.

The cut never keeps part of a fake, since part of one can look real:
`someone@example.c` is not in a reserved domain, and the scan would flag
it. Scrubbed text is cut before the fake the cut would split, so a note
ends with whole fakes or none. A whole fake email keeps its domain and
loses the end of its name, so `jordan.lee@example.org` fits fourteen
characters as `jo@example.org`. Another fake, or an email whose domain alone
doesn't fit, is cut at its end, and if the scan would flag what's left, the
run fails, naming the column and its limit: widen the column, or use
another rule on it. A `unique` faker
stays unique: when two values cut to the same text, the second gets another
fake. A value the rule leaves as it was is never cut, because the column
already holds it.

A `paths` rule can't be cut: a JSON document missing its end is not JSON.
So a rewritten document that doesn't fit fails the run, naming the column,
its limit and the document's length. Widen the column, or use `null` on it.

A date can't be cut either: `1957-09-` is no date. A `date_of_birth` fake in
the layout of the date it replaces is exactly as long, so it fits. One that
replaces a value [in no layout it can follow](#text-dates) is ten characters
long. In a shorter column it fails the run, naming the column and its limit.
Use `null` or `format_preserving` on such a column, or widen it.

The run reports, as a warning, how many replacements it cut in each column,
so a column too small for its fakes doesn't go unnoticed:

```text
warning: shop.notes.body: 3 replacement(s) did not fit the column's 65535 bytes, so the transform cut them short; widen the column at the source to keep them whole
```

A cut replacement is the one fake whose text depends on the column. The same
value still gets the same fake in every column where it fits, so joins on
values that aren't cut keep matching.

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

The rule at a path can be `faker`, `hash`, `format_preserving`, `fixed`,
`scrub` or `null`. It can also be `paths` again, for a string that holds JSON of its own (`$.Extra`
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
- A JSON `null` at a path stays as it is, and so does a boolean, except
  under `fixed` (see [one value in every row](#fixed)).
- A number is read as its JSON text. When the replacement reads as a number,
  it stays a number. Otherwise it becomes a string. A `hash` of an integer
  is always a number. A `format_preserving` replacement keeps digits as
  digits, but turns the `e` of an exponent into another letter and can start
  a decimal with `0`, so `1.5e10` or `10.5` may become strings.
- An object or array at a path fails the run under any rule except `null`,
  `fixed` and `paths`. Replacing a whole object with a string is almost never what was
  meant. Give a path to the values inside it.
- A value that is not valid JSON stays as it is. Verification's
  [personal data scan](#values-kept-on-purpose) still reads it.
- A document whose object names the same member twice fails the run. A
  JSON parser keeps only one of the two values, so a rule would never see
  the other.

A document that no rule changes keeps its exact text. A document that
changes is written back with standard spacing (`", "` and `": "`), and its
numbers keep their exact text. A document that was all ASCII, because it
escapes every other character as `\uXXXX`, stays all ASCII: the characters
it held and any fakes put in it are escaped too, so a column whose character
set holds only some characters, such as MySQL's latin1, still takes it. A
document with other characters written as they are keeps them that way.
Engines that store JSON in their own form,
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

### Personal data in free text {#scrub}

Free-text columns are worth keeping in copies. Support notes, survey answers
and email bodies are what developers test search, layout and reports
against. They also hold whatever people typed: "call me at (217) 555-1234
or alice@example.net". Sometimes that includes a card number quoted in a
support email, or a Social Security number on a benefits form.

A `null` rule throws the text away, and `faker: text` replaces it with
nonsense. The `scrub` strategy replaces only the values it finds, and keeps
the rest of the text:

```yaml
anonymize:
  support_tickets:
    body:
      scrub: [email, phone_number, credit_card, national_id]
```

A rule lists one or more kinds, named after the faker kinds that replace
them:

| Kind | Finds | Fake |
|---|---|---|
| `email` | Email addresses | An address in a reserved domain |
| `phone_number` | Phone numbers in the formats of the listed packs | A number in the pack's fictional range |
| `credit_card` | Card numbers the PII scan counts | A number with a brand's prefix and a wrong check digit |
| `national_id` | National identifiers the PII scan counts, for each listed pack | The pack's `national_id` fake, such as area `000` for `us` or prefix `QQ` for `gb` |
| `person` | People's names, found by a span model ([below](#scrub-names)) | A `name` fake from the [fictional vocabulary](#fictional-vocabulary) |
| `address` | Street addresses, found by a span model | A `street_address` fake |

Each match gets the fake that the same value would get in a column of its
own whose rule names the pack the match's format comes from, with the same
[normalization](#normalization). With one pack, that is the column's fake.
So `Alice@Example.com` in a note gets the same fake as `alice@example.com`
in `customers.email`. `(217) 555-1234` keeps its layout with fictional
`555-01xx` digits, and `4111 1111 1111 1111` keeps its groups of four. The
replacements pass verification's [personal data scan](#values-kept-on-purpose).

Emails are found as the personal data scan finds them, so `scrub` replaces
every address the scan would flag. Phone numbers are found with patterns of
`scrub`'s own, which are deliberately plain:

- An email is `[A-Za-z0-9._%+-]+@` followed by a dotted domain whose labels
  hold letters, digits and hyphens, starting where a run of those local-part
  characters starts. So `x@host.com-2`, `x@host.c` and `x@10.0.0.1` are
  emails, and each is replaced whole.
- A phone number is one in the format of a [locale pack](#locale-packs) in
  `verify.pii_scan.locales`. Each match gets a fake from the pack whose
  format it has.
- The `us` pack's format is a North American ten-digit number, with an
  optional `1` or `+1` in front, optional parentheses around the area code
  and an optional `-`, `.` or space between the groups:
  `(?<![0-9])(?:[+]?1[-. ]?)?[(]?[2-9][0-9]{2}[)]?[-. ]?[0-9]{3}[-. ]?[0-9]{4}(?![0-9])`.
  The number may not touch other digits, so longer runs such as twelve-digit
  order numbers, and dates such as `2024-05-01`, are left alone. A leading
  `1` or `+1` stays as written, in front of the fake's ten digits.
- The `gb` pack's format is `+44`, `+44 (0)` or `0`, then ten digits, with
  optional spaces, dashes and parentheses between them, such as
  `07911 123456` or `+44 20 7123 4567`.

Card numbers and national identifiers are found with the PII scan's own
detectors for the listed packs, described under
[values kept on purpose](#values-kept-on-purpose) and
[what each pack covers](#what-each-pack-covers). So `scrub` replaces
exactly what the scan would flag, and the scan doesn't flag what `scrub`
leaves. A card number with a wrong check digit, a Social Security number in
area `000`, or a National Insurance number in lower case stays as written.
Each national identifier gets a fake from the pack whose detector found it.

The plan fails when a rule lists `credit_card` or `national_id` and no pack
in `verify.pii_scan.locales` has a detector for it.

Emails are replaced first, so digits inside an address go with it. Where
other matches overlap, the one that starts first wins, then the longer one.

Some personal data in text is not found:

- names and street addresses, unless the rule lists `person` and `address`;
- phone numbers in the formats of countries no listed pack covers;
- national identifiers of countries without a pack;
- account numbers such as IBANs.

Use `null` for text that may hold those, or check it with verification's
assertions.

Like the other value-by-value strategies, `scrub` reads each distinct value
through the Datadouble process, not as SQL in the engine. So no engine's
limits on regular expressions apply, such as MySQL's `regexp_time_limit`. A
large free-text column takes time and memory in proportion to its distinct
text. `scrub` works on the text columns of every engine with value rules,
and on text values inside JSON as the rule at a path. On Oracle, the
4,000-byte limit of value rules applies.

A scrubbed value can come out longer than the original, since a fake can be
longer than what it replaces. Where that no longer fits the column, the
transform cuts the end off, as
[replacements longer than their column](#column-limits) explains.

#### Names and addresses {#scrub-names}

Names and street addresses have no pattern. "Spoke to Maria Gonzalez about
the leak at 4410 Elm Street" holds both, and no regular expression finds
them. A span model can: it reads the text and marks where each name and
address sits. Listing `person` or `address` in a rule has the build run one:

```yaml
anonymize:
  support_tickets:
    body:
      scrub: [email, phone_number, person, address]
```

The model is slow, so these kinds are opt-in, per column. It reads about
6,000 characters a second on a CPU, and some 100,000 notes of 2 KB can take
it 20 hours. List them only on columns that hold names or addresses, such
as the ones a [survey](using/survey.md) labels.

Real values go only to a model the machine's owner listed, inside the
privacy boundary. The list lives on the machine, in the file
`DATADOUBLE_MODELS` names, never in the spec, and on a machine with no list
it is the built-in model, which Datadouble runs in a container through the
spec's `runtime`. A rule can name an entry of that list with `model`; by
default it uses the one `survey.model` names, or else the list's first.
[Choosing the models survey and verify use](using/choosing-models.md#scrub)
explains the list, the order and the errors. The plan fails when:

- the machine's list has no entries;
- the rule, or `survey.model`, names an entry the list doesn't hold.
  Datadouble never falls back to another model;
- the entry is a generative model (kind `openai` or `anthropic`), which can't mark where a
  name sits in the text.

The build starts each model once and sends it every distinct value of the
column, in batches. The model answers with positions and kinds, never text.
Each name it marks gets the `name` fake of the same text, and each address
the `street_address` fake, from the first pack in
`verify.pii_scan.locales`. So "Maria Gonzalez" in a note gets the same fake
as `Maria Gonzalez` in a column whose rule is `faker: name`, and the same in
every table of every image group. The fake follows the name's case. A place
the model calls a location, such as a city or county, stays as it is.

Model finds join the pattern finds. Emails still go first, so a name inside
an email address goes with the address, and where other finds overlap, the
one that starts first wins, then the longer one.

If the model can't start, or fails partway through a column, the build
fails. A copy that kept the names its rule listed would be worse than no
copy. A model finds most names and addresses, not all of them: in tests on
synthetic text the built-in model found every name and about nine addresses
in ten, and missed military addresses (APO and FPO) most. Treat a scrubbed
column as reduced risk, not none, and check it with the spec's assertions
where it matters.

### One value in every row {#fixed}

Some columns can hold one value in every row: an IP address set to
`0.0.0.0`, a status set to `active`, a country set to `US`. The `fixed`
strategy writes that value:

```yaml
anonymize:
  survey_responses:
    ip_address:
      fixed: "0.0.0.0"
  leads:
    payload:
      paths:
        $.consumer.ip:
          fixed: "0.0.0.0"
```

An [expression](#expressions) such as `"'0.0.0.0'"` does the same on a SQL
engine, but it is written in the engine's own language, so it doesn't carry
to MongoDB or Redis, and it can't apply at a JSON path. `fixed` works on
every engine that has column rules, and at JSON paths, because Datadouble
applies it value by value like the other strategies above.

The value is a string, a number, a boolean or `null`, and `fixed: null` is
the same rule as `null: {}`. What else it can be depends on the kind of
column, as the catalog records it:

| Column | Takes | Example |
| --- | --- | --- |
| text | any value, stored as its text, so `true` stores `true` | `fixed: "US"` |
| integer | an integer within 64 bits | `fixed: 0` |
| decimal, float | a number, or a string holding one | `fixed: 9.99`, `fixed: "9.99"` |
| boolean | `true` or `false` | `fixed: false` |
| date | an ISO date, as a string | `fixed: "2001-02-03"` |
| timestamp | an ISO date and time without a time zone, as a string | `fixed: "2001-02-03 04:05:06"` |

A timestamp column also takes a date, which means its midnight, and a
`T` between the date and the time works as well as a space. The copy's
server reads a time without a zone in its session's time zone, and MongoDB
stores it as UTC. Other kinds of column, such as times of
day, UUIDs, binary or JSON, take no fixed value: use an
[expression](#expressions), or a `paths` rule inside a JSON column.

Datadouble hands every engine the value in one form per kind: a decimal
written out in full, a boolean as `1` or `0`, a timestamp as
`2001-02-03 04:05:06`. Each engine converts that form to the column's type,
as it converts any replacement. On MongoDB, Elasticsearch and OpenSearch,
a boolean, number or date field gets the value as a BSON or JSON value of
its own type, not as text, so a date field still holds a date. Elasticsearch
and OpenSearch dates are written as `2001-02-03T04:05:06`, which a date
field's default format reads; a field mapped with a narrower format of its
own may refuse it, and the build then fails naming the index.

The plan refuses a value the column can't store, before anything is copied:

- a value of the wrong kind for the column, such as `"tomorrow"` in a date
  column or `1` in a boolean column;
- a value longer than the column holds, measured as
  [the engine measures it](#column-limits);
- a number with more decimal places or more digits before the point than a
  decimal column's precision and scale allow, such as `1.234` in a
  `numeric(10,2)` column, since the engine would round it or refuse it;
- a time with a fraction of a second in an Oracle `DATE` column, which holds
  whole seconds;
- a value with characters the column's character set can't store, such as
  `€` in a PostgreSQL database encoded `LATIN1` or a MySQL column in
  `latin1`;
- an integer beyond the 64-bit range;
- any value in a column that is part of a unique index or constraint, since
  two rows would then share it. Use a `faker` with `unique: true`, or `hash`,
  there instead. A table with one row could take it, but the plan doesn't
  know how many rows a copy will hold.

PostgreSQL and MySQL record each column's character set and unique indexes
in the catalog, so the last two checks run there. Other engines' catalogs
don't record them yet: a value their columns can't store fails the
transform instead, with the engine's own error.

Like every value-by-value strategy, `fixed` replaces the values a column
holds and leaves its nulls alone, so a row with no IP address keeps none.
At a JSON path it replaces whatever the path finds, a string, number,
boolean, object or array alike, with the value as JSON, and leaves a JSON
`null` and a missing member as they are. The
[personal data scan](#values-kept-on-purpose) reads the result like any
other rule's, so a fixed value that looks personal, such as a real email
address, still fails verification.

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
  the original. A [`shorten`](#shorten) is made in an `UPDATE` of its own, after
  the others, so an expression never sees shortened text.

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
    - name: shipping addresses from the map
      sql: |
        UPDATE orders o SET shipping_address = a.anonymized
        FROM address_map a WHERE a.id = o.address_id
      rewrites: [orders.shipping_address]
```

A hook's declared columns are taken on trust. `verify` is what checks the
result. The optional `name` is for people: a
[refine session](using/refine.md#hooks) shows it wherever it shows the hook.

A refine session doesn't take the list on trust. It parses each hook's SQL
and says which hooks write a column they don't declare, and which it can't
read. It also proposes a column rule for each statement that only sets one
column to one value, such as `UPDATE orders SET gift_message = NULL` (the
`null` rule) or `UPDATE customers SET ip = '0.0.0.0'` (a `fixed` rule). The
rule does the same, and it shows with the spec's other rules, where people
and the PII scan can see it. Accepting the rule replaces the hook's
statement with it.

### Engines that don't run hooks

Engines say whether they run hooks, and the plan fails if a spec gives hooks
to one that doesn't. MongoDB, Elasticsearch, OpenSearch, Redis and Salesforce
don't. For MongoDB, decision 68 gives the reason: its column rules cover what
hooks would, and a script language there would be a second anonymizer that
Datadouble cannot see into.

## Shortening long text {#shorten}

The rules so far protect people. This one saves space. Request bodies, stack
traces, message bodies and old versions of a record often take most of a
copy's size, and few people who use the copy need them whole. A `shorten` rule
keeps the start of each value:

```yaml
anonymize:
  request_log:
    trace:
      shorten:
        characters: 500
```

`characters` counts characters, not bytes, on every engine, and a cut never
splits one. A character here is a Unicode code point, which is not always what
a reader sees as one. An accented letter written as a letter and a combining
mark is two, so a cut can drop the accent. An emoji made of several joined
together, such as a family, can lose some of them. Shorter values and nulls
stay as they are.

The cut comes after every other rule on the table. So an `expression`, and its
`where`, read the text from before the cut, wherever the `shorten` rule stands
in the spec. An `after_transform` hook runs later still, and reads the
shortened text.

### It doesn't anonymize {#shorten-privacy}

The text a `shorten` rule keeps is real. Everything that asks whether a
column's personal data is handled treats the column as one with no rule:

- [strict mode](excludes-and-strict-mode.md) asks about a new or changed column
  that has a `shorten` rule as it does about any other;
- the [personal data scan](#values-kept-on-purpose) reads the shortened text,
  and fails the build if it finds something;
- a [survey](using/survey.md) still reports personal data in the column and
  suggests a rule for it, and counts the column among those that keep real
  values;
- a build's `transform` manifest lists the column under `shortened`, not under
  `rules`.

A cut can leave part of an email address or a phone number at the end of a
value, which the scan may not recognize. So never shorten text to hide
something in it.

### Text that needs both {#shorten-scrub}

When long text can hold personal data, write `shorten` beside `scrub`, in one
rule:

```yaml
anonymize:
  request_log:
    body:
      scrub: [email, phone_number]
      shorten:
        characters: 500
```

`scrub` cleans the whole text first, and the cut comes after. So no personal
data hides from `scrub` by being cut in half. This rule anonymizes, and counts
as a `scrub` rule everywhere.

The cut never splits a fake, or anything the
[personal data scan](#values-kept-on-purpose) finds in the whole text of a kind
the rule doesn't list. It ends before one, so the text can be shorter than
`characters`. Say the rule above meets a card number that starts before
character 500 and ends after it: the text ends where the card number starts.
Twelve of its digits would still be personal, and the scan wouldn't know them.

A finding the cut removes whole is gone, and doesn't fail the build. One that
stays whole is still there for `verify` to find, and fails it. Add its kind to
`scrub`.

`shorten` stands beside no other strategy. The others replace the whole value,
and what they write is short already.

### Columns that can't be shortened {#shorten-refused}

The plan refuses a cut, alone or beside `scrub`, on these columns:

- **A JSON column, or a JSON path.** A document missing its end isn't JSON. Use
  `null`, or keep fewer of the table's rows.
- **A column in a unique index**, where the catalog records them (PostgreSQL and
  MySQL). Two values can start the same.
- **A key or a generated column**, as for every rule.
- **The members of a Redis `set` or `zset`.** Each holds a member once, so two
  members cut to the same text would become one. The build also stops if it
  meets a set that the catalog's sample of keys missed.

A text column that holds JSON or XML takes the rule, since the plan sees only
the column's type. The shortened values won't parse. Leave the column whole if
the application reads it.

### Where the cut is made {#shorten-engines}

The `transform` stage cuts the text, in the working database. On most engines
the engine cuts it itself, so no value travels to the Datadouble process:

| Engine | How it cuts |
|---|---|
| PostgreSQL | `left()`, in the table's `UPDATE` |
| MySQL | `LEFT()`, in the table's `UPDATE`, or in a second one when the table also has an `expression` |
| SQL Server | `LEFT()`, under a collation that counts an emoji as one character |
| Oracle | `SUBSTR4()`. In a `CLOB` or `NCLOB`, `SUBSTR()`, which counts a character outside the Basic Multilingual Plane, such as an emoji, as two. One that the cut would split stays whole |
| MongoDB | `$substrCP`, in an update pipeline, on fields that hold a string |
| Elasticsearch, OpenSearch | In the Datadouble process, as it writes the documents |
| Redis | In the Datadouble process, with the values it reads for every rule |
| Salesforce | `substr()`, in the working copy, which is SQLite |
| Files (`files:`) | Not offered; `files.cleanup` can cut a file with a shell command |

Beside `scrub`, the cut runs in the Datadouble process, as `scrub` does. On
Oracle, `scrub` takes no value over 4,000 bytes, so a long `CLOB` can be
shortened, but not scrubbed and shortened.

A cut makes the image smaller, and every later copy of it. It doesn't make
`extract` faster: the whole text still leaves the source and is loaded once.
Where that is what hurts, keep fewer rows. A [size](using/survey.md#sizes) can
seed a log by its recent rows, and `structure_only` copies the table empty.

## Values kept on purpose

Rules can miss a column, and some values stay real on purpose. So
verification's `pii-scan` check reads every text and JSON column of the
restored image and looks for:

- emails outside reserved domains such as `example.com` and `.test`;
- card numbers: a brand's prefix and length, and a valid Luhn check digit
  (below);
- national identifiers and account numbers in their valid ranges, such as
  US Social Security numbers;
- phone numbers outside the fictional ranges: formatted ones such as
  `(617) 222-3344` anywhere, and E.164 numbers (`+`, the country code and
  the number, with nothing between) such as `+16172223344` as a
  whole value;
- unformatted phone numbers such as `6172223344`, as a whole value (see
  below);
- public IPv4 and IPv6 addresses.

Emails and IP addresses look the same everywhere. Phone numbers, national
identifiers and card lengths depend on the country, so those detectors come
from the [locale packs](#locale-packs) named in `verify.pii_scan.locales`.
The default pack, `us`, finds North American numbers and US Social Security
numbers. The examples in this section use it.

The anonymizer writes its fakes in ranges the scan accepts. The
`phone_number` faker uses its pack's fictional range, such as `555-0100` to
`555-0199` in any North American area code. The `ipv4` faker uses
`192.0.2.0/24`, a documentation range.

An address that is not public identifies no one, so the scan accepts private,
loopback, link-local, shared, multicast and unspecified addresses
(`0.0.0.0`), the documentation ranges (`192.0.2.0/24`, `198.51.100.0/24`,
`203.0.113.0/24`, `2001:db8::/32`) and their IPv6 equivalents. A dotted quad
right after a word and a slash, such as `Chrome/120.0.0.0` in a user agent,
is a version number, not an address.

Bare digits, such as `6172223344` or the UK's `07911123456`, are as often an
order number or an identifier as a phone number. So the scan fails such a
value only in a column or JSON key whose name says phone (`phone`,
`telephone`, `tel`, `mobile`, `cellphone`, `fax`, `sms` or `msisdn`, in any
case style). In any other column or key it reports a `possible-phone`
warning, which does not fail verification. In free text, the scan counts only
formatted numbers, for the same reason.

About one in ten random digit strings passes the Luhn check, so long
identifiers such as site, ad or certificate IDs would often look like cards.
The scan counts a run of 15 or 16 digits (or the usual groups of four, or
Amex's 4-6-5) as a card only when it also starts with a brand's prefix and
has a length that brand issues, and when it stands alone: digits that are part
of a longer token, such as `id_4111111111111111` or a hex hash, don't count.

Card brands also issue 13-, 14- and 17- to 19-digit numbers: old Visa and
Diners Club cards, and 19-digit debit, Maestro and UnionPay cards. The `us`
and `gb` packs don't count those lengths. They are rare, or common only in
some regions, and long numeric IDs have the same lengths. A pack for a
region where they are common adds its brands and lengths to the table
below, which every pack in use then shares (see
[adding a pack](#adding-a-pack)).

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

### Inside JSON documents {#inside-json-documents}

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
empty string, `n/a`, `redacted` or one character repeated.

A name or street address fails verification unless it is made of the
[fictional vocabulary](#fictional-vocabulary) the fakers use. So a real name
left in a document, or written back by a hook, fails as a real email does.
Cover the path with a [`paths` rule](#json-paths) using a name or address
faker, or allow it if the value is kept real on purpose. A `hash` rule
passes too: a hash in hex text always holds a digit, because one without
gets another attempt, as one that looks like a card number does. A
`format_preserving` rule does not, since it keeps letters as letters.

Postcodes and dates of birth have no fictional range, so those findings are
warnings: they don't fail verification, and the run lists them with
`warning:`. Look at each warning, and cover the path with a rule or allow it
once you know the values are safe.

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

## Locale packs {#locale-packs}

Personal data looks different from country to country. A UK mobile number,
a German IBAN and a US Social Security number each have their own shape, and
each country sets aside its own ranges for fiction. A scan that only knows
American shapes passes a UK mobile number untouched, and its report says
"passed".

So everything the scan and the fakers know about one country is grouped in
a **locale pack**. The spec names the packs for the countries its data comes
from:

```yaml
verify:
  pii_scan:
    locales: [us, gb]
```

The default is `[us]`. Each pack holds:

- the country's phone numbering plan, and its ranges set aside for fiction;
- its national identifiers and account numbers, with their checks;
- the card brands and lengths issued there;
- the words its field names use, such as `phone` or `surname`;
- where its fakes come from.

The scan runs every pack listed. The fakers use the first pack, unless a
rule names another with `locale` (see [faker kinds](#faker-kinds)). The plan
fails if `locales` is empty, names a pack twice, or names one that doesn't
exist.

The verification report records the packs that ran, and so does the image
summary (`verification.locales`). The `pii scan` check's detail and the run's
output name them too, as in `verify [all]: passed (locale packs: us, gb)`.
A pass means the image passed those countries' checks, and no others.

### What each pack covers

| | `us` | `gb` |
|---|---|---|
| Country | United States | United Kingdom |
| Phone numbers | North American (NANP): ten digits, after an optional `1` or `+1` | `+44` or a `0` trunk prefix, then ten digits |
| Fictional phone ranges | `555-0100` to `555-0199` in any area code | Ofcom's drama ranges, such as `07700 900000` to `07700 900999` and `020 7946 0000` to `020 7946 0999` |
| National identifier | Social Security number (`us-ssn`), `123-45-6789` | National Insurance number (`gb-nino`), `AB 12 34 56 C` |
| Account numbers | None | IBANs of every country that issues them (`iban`), checked by length and the mod-97 check digits |
| Cards | The international brands at 15 and 16 digits | The same |
| Field names | English | English |
| Names and street names | The [fictional vocabulary](#fictional-vocabulary) | The same |
| Street suffixes | `St`, `Ave`, `Rd`, `Blvd`, `Ln`, `Dr`, `Ct`, `Pl`, `Ter`, `Cir`, `Pkwy`, `Way` | `Road`, `Street`, `Lane`, `Close`, `Avenue`, `Drive`, `Gardens`, `Way`, `Crescent`, `Grove`, `Place`, `Court`, `Mews`, `Terrace`, `Row` |
| Cities, postcodes, companies | Faker's `en_US` data | Faker's `en_GB` data |
| `national_id` fakes | Area number `000`, which is never issued | Prefix `QQ`, which is never issued |
| `iban` fakes | None: the plan refuses them | UK IBANs with wrong check digits |
| `credit_card` fakes | A brand's prefix and a wrong Luhn check digit | The same |
| `phone_number` fakes | `+1-NXX-555-01NN` | `+44 7700 900NNN` |

A Social Security number counts in its issued ranges: not area `000`,
`666` or `900` to `999`, group `00` or serial `0000`. A National Insurance
number counts when it is written in capitals, as HM Revenue & Customs
(HMRC) writes it, and its prefix is one HMRC issues: neither letter is `D`,
`F`, `I`, `Q`, `U` or `V`, the second is not `O`, and the prefix is not
`BG`, `GB`, `KN`, `NK`, `NT`, `TN` or `ZZ`. An IBAN counts when its length
is its country's and its check digits are valid. It may be in one run or in
groups of four split by spaces or dashes, in either case, and words after
it, such as `EUR`, don't hide it.

A UK phone number is `+44`, `0044` or the `0` trunk prefix, then nine or
ten digits. After `+44`, a `0` or `(0)` is allowed, as people often keep
it: `+44 (0)20 7123 4567`. A number doesn't count when it starts right
after a letter, a dot, a dash, or a digit and a space, so the groups of an
IBAN or a run of other numbers don't read as one.

The `gb` pack finds IBANs of every country because UK data often holds
accounts at European banks. Its fictional phone ranges are the ones Ofcom
sets aside for drama: mobiles `07700 900xxx`; London `020 7946 0xxx`;
Leeds, Sheffield, Nottingham, Leicester, Bristol, Reading, Birmingham,
Edinburgh, Glasgow, Liverpool and Manchester `01xx 496 0xxx`; Tyneside
`0191 498 0xxx`; the area with no town `01632 960xxx`; Northern Ireland `028 9649 6xxx`; Cardiff
`029 2018 0xxx`; and the non-geographic `03069 990xxx`, `08081 570xxx`
and `09098 790xxx`.

### How packs combine

Most detectors simply add up: with `[us, gb]`, the scan finds Social
Security numbers and National Insurance numbers alike. Phone numbers need
one more rule, because one pack's format can match another country's
number.

A number written with a country code belongs to that country. A whole value
in E.164 form, such as `+442079460958`, is judged by the pack for its
country code: it fails if the pack says the number is assigned and not
fictional. With no pack for its country code, an E.164 value always fails.
A formatted number with a country code, such as `+44 207 946 0958`, is
judged the same way, whichever pack's format matched it. So with `[us]`
alone, `+44 207 946 0958` fails as a phone number, since its grouping
matches the North American format, and with `[us, gb]` it
passes, because it is in a UK drama range.

### What no pack covers {#what-no-pack-covers}

The packs find personal data by its shape. Some data has no shape to find,
and some countries have no pack yet:

- national identifiers of countries without a pack, such as French INSEE
  numbers or Canadian Social Insurance numbers, and National Insurance
  numbers in lower case;
- phone numbers of countries without a pack, except as whole E.164 values;
- postcodes and dates of birth anywhere but under the JSON keys that name
  them, and then only as warnings;
- names and street addresses in free text, and in columns of their own.
  The scan checks them against the vocabulary only under JSON keys that
  name them.

Rules must cover such columns, and the spec's assertions can check them.

### Adding a pack {#adding-a-pack}

A pack is data and a few small detector functions, in a module under
`core/src/datadouble/locales/`. It needs a member of the `Locale` enum in
`spec.py` and an entry in `PACKS`. The scan and the fakers read everything
else from the pack:

- its numbering plan (`Phones`): country code, trunk prefix, the length of
  a national number, which numbers are valid and which fictional, the
  formats found in text, and the fake;
- its national identifier (`NationalId`), if the country has one: the kind
  the report names, a finder that returns where the text holds one, and the
  fake. The PII scan, `scrub` and the `national_id` faker all use it;
- its other finders: one function per account number, such as IBANs, each
  with the kind the report names. Every kind also goes in the `Detector`
  enum;
- its card brands (`CardBrand`): prefixes, lengths and printed layouts.
  A region where 19-digit UnionPay or Maestro cards are common lists them
  here, such as `CardBrand("UnionPay", (("62", "62"),), frozenset({19}),
  ((4, 4, 4, 4, 3),))`;
- its field-name words (`Hints`), in the country's language as well as
  English;
- its Faker locale and its `iban` fake, drawn from a range its own
  detectors accept;
- its titles and connectors for names, and its street suffixes and unit
  words for addresses, and the vocabulary its fakes come from. The `us` and
  `gb` packs share one, which is English-sounding. A pack for a country
  with other naming patterns can have a vocabulary of its own, a directory
  of word lists built and filtered the same way against that country's
  public name lists.

Every pack needs tests that its detectors catch values in real formats and
that every one of its fakes passes its own scan.
