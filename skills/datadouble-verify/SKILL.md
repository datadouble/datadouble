---
name: datadouble-verify
description: Get a Datadouble build to pass verification without leaking personal data - read a failed or warning verify report (restore, row counts, references, PII scan, assertions), find what each PII-scan finding really is, and fix it with an anonymization rule, a hook or a narrow allow entry. Use when a build fails or warns at verify, when someone asks "is this leaking PII?", or when testing a new or changed spec before its images ship.
---

# Passing verification safely

Follow `../RULES.md` throughout. A verify failure is the pipeline working:
the image that failed is never stored, promoted or copied. Your job is to
find out whether each finding is a leak or a false alarm, and fix it the
right way, not to make the check quiet (rule 4).

## 1. Read the report

The build prints the report at the end of its log, and a stored image
carries it as `verify.json` beside its summary, in the generation's
directory (by default named for the build's start and server version, such
as `20261204T151100Z-8.4.11`). If the spec has a `layout` section, the
directory and file names follow it, such as
`shop-qa-20261205T190134Z-8.4.11/shop-qa-20261205T190134Z-8.4.11-verify.json`;
the summary's `identity.directory` and `identity.file_prefix` give the names. A failed
image is not stored, so its report is in the job's log and in the
generation's work directory (`<work>/<spec>/<generation>/verify/`).

Every format of an image (physical, logical) is restored and checked for
row counts, references and the spec's assertions. The PII scan runs once
per image, on the first format that restores, because every format holds
the same rows (decision 170).

| Check | What a failure means |
|---|---|
| `restore` | The archive didn't restore; read the error before anything else |
| `row counts` | A table's rows differ from the transformed database's: a packaging or engine problem, never a reason to loosen anything |
| `references` | Child rows whose parent isn't in the image: the subset or a hook broke a reference |
| `pii-scan` | Values that look like personal data, per column or JSON path |
| assertions | The spec's own SQL found rows it says must not exist |

## 2. Read a PII-scan finding precisely

A line such as

```
pii-scan app.events.payload$.*.*: warning: 1 value(s) look like possible-phone, 2 value(s) look like postcode
```

says:

- **Where**: a column, plus a JSON path for values inside documents. A key
  is named only when it appears in at least 10 scanned documents and 1% of
  them; rarer keys, and keys that look like data themselves, show as `*`.
  So `$.*.*` means "somewhere two levels down", not every key.
- **How many**: distinct values, not rows.
- **What kind**: the detector. `email`, `phone`, `payment-card`, national
  IDs (`us-ssn`, `gb-nino`), `iban`, `ip-address` (public addresses only),
  `personal-name` and `street-address` fail the build. `postcode`,
  `date-of-birth` and `possible-phone` (bare digits in a field not named for
  a phone) only warn, because the anonymizer's own fakes for them look the
  same as real ones.
- The report never holds the values themselves, by design.

## 3. Find out what the values are

Often the column's meaning settles it: an `id` column whose numbers look
like phone numbers, a `Name` key that holds product categories. Ask the
person, and search the application's code for the column or key.

When only the values can settle it, you need them, and that is real data
until proven otherwise. Follow `datadouble-sensitive-data` before reading
any. If you may read them:

- Look in the image that failed: its archives are in the generation's work
  directory (`package/<group>/logical.tar.gz` and `physical.tar.gz`), and the logical archive holds plain SQL or the
  engine's dump. Don't query the production source for this.
- Run Datadouble's own detectors next to the data, so you see exactly what
  the scan saw: `datadouble.pii.Detectors` with the spec's locale packs,
  and `datadouble.pii.ColumnScan` to walk JSON documents the way the scan
  does. Print each hit's row key, concrete
  path, detector and a short excerpt, and nothing else.
- Read the image through a read-only mount or copy, and remove whatever you
  started when you're done.

## 4. Fix each finding the right way

Decide per finding, with the person:

- **A real value no rule covers** (a column or JSON path the spec missed):
  add a rule. Use a `faker` kind that matches, so the value stays
  consistent with the same value elsewhere; a `paths` rule for JSON; `scrub`
  for emails, phone numbers, card numbers (`credit_card`) and national IDs
  (`national_id`) in free text, and `person` and `address` for names and
  street addresses. See `datadouble-spec`.
- **A real value a rule should have covered**: find out why it didn't,
  such as rows a hook's `WHERE` skips, a JSON path spelled differently, or
  a document stored as text inside a string. Fix the rule or hook.
- **Not personal data** (an identifier, a category name, a server's
  address): add an allow entry, as narrow as the evidence:
    - the column or JSON path, never a whole table;
    - only the detector that misfired, with a mapping such as
      `ip-address: ["%"]`, so other kinds in the same column still fail;
    - a `LIKE` pattern rather than `%` when the safe values share a shape;
    - a comment above it saying what the values are.
- **Personal data that is public on purpose** (the names or office numbers
  of the businesses or professionals a product lists): only the person can
  say the values are public. When they do, allow the detector that fired,
  with a comment above the entry that starts `# public data: ` and says why
  they are public. A survey reads that comment back as a `public_data`
  decision with that reason; without it, the entry reads as a false alarm.
- **The anonymizer's own fakes** (a warning on a column the spec already
  fakes with `postcode`): allow that path, with a comment saying the values
  are fakes.

Never null, exclude or empty a column just to pass, and never drop a check;
those are the person's decisions (rule 4). An allow entry is a claim that
the values are safe, so make it only on evidence, and say what the
evidence was.

## 5. Build again, at every size

Run the build again after each round of fixes, and look at warnings as
well as failures. Each size of a spec (see `datadouble-spec`) covers a
different window of data, so a bigger size can turn up values a smaller one
never had: verify every size, not just the first. Changing a rule doesn't
need a new lock; changing the Datadouble release can (strict mode reports
it), and then the `lock` job re-locks and the person reviews the change.

Finish with a summary: each finding, what it turned out to be (in general
terms, never the value), and what you changed.
