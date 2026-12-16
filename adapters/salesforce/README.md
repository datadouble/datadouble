# datadouble-salesforce

The Salesforce engine adapter for [Datadouble](https://datadouble.tightlinesoftware.com/).

It reads an org through its REST, Tooling and Bulk API 2.0 interfaces and
builds everything else locally: working copies are SQLite databases with a
table per object, anonymization runs there, and golden images are logical,
each object's records as JSON lines with a description of its fields.

```yaml
sources:
  app:
    engine: salesforce
    connection:
      instance_url:                               # by reference, like the token
        env: SHOP_SF_INSTANCE_URL
      access_token:
        env: SHOP_SF_ACCESS_TOKEN
      api_version: "62.0"                         # the default
      objects: [Account, Contact, Opportunity, "Acme__*"]   # optional
      hidden: [Contact.Pronouns]                  # optional: fields copies may go without
      package_versions:                           # optional: for a user who can't list
        acme: "1.4.0"                             # the installed packages
subset:
  seeds:
    Account: "Industry = 'Technology' AND CreatedDate <= :as_of"   # SOQL; :as_of is the anchor
  follow:
    down:
      - Account -> Contact
anonymize:
  Contact:
    Email:
      faker: email
      unique: true
    LastName:
      faker: last_name
```

The spec needs no `runtime`: the adapter starts no containers. Give it one
only for a model server, such as the one a `scrub` rule starts.

The token is an OAuth access token for a read-only user. Its profile or
permission sets need:

- API Enabled;
- View Setup and Configuration, which Salesforce grants only with View
  Roles and Role Hierarchy. It lets the user query the Tooling API, which
  says which objects can be created and lists every field of each object;
- read access, and View All, on the objects to copy, and read access to
  their fields.

Listing the installed packages needs more, which the adapter does without:
see [Requirements](#requirements).

To try the adapter with your own login, log in with the Salesforce CLI and
read the token and instance URL from it:

```sh
sf org login web --alias my-org
sf org auth show-access-token --target-org my-org --json   # the token
sf org display --target-org my-org --json                  # the instance URL
```

Recent CLI versions (2.153, for one) mask the token in `sf org display`, so
take it from `sf org auth show-access-token`. A token from a CLI login
expires with the session; a build that runs unattended needs a connected
app's token instead.

## Fields field-level security hides

Salesforce leaves fields that field-level security hides from the user out of
the object's description, so a copy would lack them without any error. The
catalog finds them instead: a field that the Tooling API's `FieldDefinition`
lists, that a profile or permission set grants (`FieldPermissions`), but that
the description leaves out is hidden from this user. Fields granted to no one
are internal, or belong to features the org does not use, and are never
described anywhere, so they do not count. A field a managed package
maintains, such as a rollup's result, is often hidden this way.

`FieldDefinition` answers with at most 2,000 fields and can't be paged, so the
adapter asks about a few objects at a time, as many as their descriptions
suggest will fit. If Salesforce still refuses a group of objects, the adapter
halves it and asks again.

The catalog, and so the plan, fails before anything is extracted, naming each
hidden field. Give the user read access to them, or list them in `hidden`
(as `Object.Field`) to accept that copies go without them.

### Hide a field or clear it

A field whose values must not reach a copy can stay hidden, or it can be
readable and cleared by a `null` rule. They differ in whether Datadouble ever
reads the real values:

| | Hidden from the user, and listed in `hidden` | Readable, with a `null` rule |
|---|---|---|
| Real values | Never read from the org | Read by `extract`, then cleared by `transform` |
| In the copy | The field is missing | The field is there, and empty |

Keep a field hidden when nobody needs it in the copy. This suits secrets, such
as stored passwords, best: the extract never holds them. Make the field
readable when the copy must have it, then give it a rule: `null` to empty it,
or another rule, such as `faker`, to replace its values.

The `hidden` setting hides nothing itself. It only accepts that a field is
missing. A field listed there that the user can read is still copied, with its
real values unless it has a rule. To keep it out, take away the user's read
access to it in Salesforce.

## The catalog

Each object is a table, its fields the columns and `Id` the key. The catalog
lists the objects that the connecting user can query, read and replicate, and
that can be created at all, so that a copy's records could be loaded into an
org. The user needn't be able to create them: the global describe's
`createable` answers for the user, so for a read-only user it is false
everywhere. For an object the user can't create, the adapter asks the Tooling
API's `EntityDefinition`, whose `IsEverCreatable` answers for the org.

The catalog leaves out history, feed, share and change-event objects, custom
metadata types, platform events, and external and big objects. `objects`
narrows it further, with `*`, `?` and `[...]` patterns. Each pattern must
keep at least one object, or the catalog fails, naming what the pattern
matched and why each object was left out. A pattern that matches nothing the
user can see fails too: an object the user can't read isn't in the org's
object list at all.

Fields whose values the org derives are left out of the catalog, and so out of
copies and images. Their values are computed from production's records, so
anonymizing the fields they come from would leave them unchanged. An org
computes them again when records are loaded. The catalog leaves out:

- formula and roll-up summary fields, which the describe marks `calculated`;
- auto-number fields, such as a case's `CaseNumber`;
- compound fields, whose parts are fields too: a contact's or lead's `Name`,
  built from `FirstName` and `LastName`, and address and location fields.
  The parts name the compound field as their `compoundFieldName`;
- fields that show another record's values: a case's `ContactEmail`,
  `ContactPhone`, `ContactMobile` and `ContactFax` hold its contact's. The
  describe doesn't flag them, so the adapter names them.

A compound field that names itself as its own `compoundFieldName` is
stored, and stays. An account's `Name` is one. With Person Accounts on, an
account's `FirstName` and `LastName` name `Name` as their compound, but
business accounts still set it. On person accounts it holds the person's
name, so the catalog records its parts, and a plan that anonymizes
`FirstName` or `LastName` fails unless `Account.Name` has a rule too. The
describe's `createable` can't make this choice: it answers for the
connecting user, so it is false for every field when the user is read-only.

A text field's type carries its length, as `string(80)` or
`textarea(32000)`. Salesforce counts it in UTF-16 code units, so an emoji
takes two. A replacement that would be longer than its field is
[cut to fit, or fails the run](https://github.com/datadouble/datadouble/blob/main/docs/anonymization.md#column-limits),
since an org refuses a record with a longer text.

Base64 fields are left out too, since the Bulk API cannot export them.
Read-only fields the org sets, such as `CreatedDate`, stay: they aren't built
from other fields, and subset seeds use them.

A reference field that points at one object in the catalog is a foreign key
to its `Id`. Polymorphic references, such as a task's `WhoId` and `WhatId`,
can point at several objects and are not; declare them as virtual foreign
keys, with a `when` on the type where needed, if a subset must follow them.

## Consistency

An org has no snapshots. Each query and export sees the records as they are
when it runs, so a record changed during the extract may appear before or
after the change, and a child created mid-way may name a parent the extract
did not see. Extract outside busy hours, and check references with the
`references` verification. The extract fails if an object's fields changed
since the plan.

## Subsets

Seeds and `when` clauses are SOQL conditions. `:as_of` in them is the plan's
anchor time, and `:as_of - 30 days` the time 30 days before it: the adapter
replaces both with datetime literals, since SOQL has no date arithmetic.

SOQL has no condition that is only a boolean either: Salesforce refuses
`WHERE TRUE`. A seed or `when` that is exactly `TRUE` or `FALSE`, in any case,
means every record or none, so a spec can seed `"*": "TRUE"` as on the SQL
engines, and the specs a survey writes do. When Salesforce refuses a query
because of a seed or a `when`, the error names the object, the setting and
Salesforce's error code. It leaves out Salesforce's message, which can quote
the condition's values. A refusal for any other reason, such as an expired
session or a spent API allowance, keeps its own error and blames no setting.

Subsets use the keys strategy:
Salesforce's semi-joins go only one level deep and cannot be combined with
`OR`, so nested selections are not offered. Long `IN` lists are split across
queries, and records chosen twice are written once.

Anonymization takes the faker, hash, format-preserving, scrub, paths and null
rules;
expression rules and hooks are not offered. Assertions are SOQL, run against
a restored copy: one object, plain fields, comparisons, `LIKE`, `IN`, `AND`,
`OR`, `NOT`, `ORDER BY` and `LIMIT`. As in Salesforce, comparing text
ignores case.

## Survey

`datadouble survey` profiles an org through the REST API. Each request, or
query with all its pages, is limited to `--timeout` seconds in all, however
slowly the org answers:

- Record counts come from the org's stored counts (`/limits/recordCount`),
  which lag by up to a day. Salesforce gives no sizes.
- An object no bigger than the sample is read whole. A bigger one is read as
  its newest records by `CreatedDate`, or its first by `Id` without it.
  When an object has more fields than fit in one query, the first query
  chooses the records and the rest read them by `Id`. A record deleted in
  between is left out of the sample.
- Time windows are counted on `CreatedDate` and `SystemModstamp`, which
  Salesforce indexes on every object, with `COUNT()` queries. Their seeds
  read `CreatedDate >= :as_of - 30 days`.
- Each field's label, help text and active picklist values go to the model
  that judges the object. A field whose API name suggests nothing takes the
  name hints of its label, so `Partner__c` labelled "Spouse Name" is flagged
  as a name. A restricted picklist takes no name hints, since it holds only
  its values. An unrestricted picklist accepts any text through the API, so
  it keeps them.
- The parents each window's records reference are counted with
  `COUNT_DISTINCT()`, one query per window.
- A refine session's inquiries aren't supported for Salesforce yet: they fail
  saying so, and the survey's own facts stand.

## Requirements

The adapter reports each installed package as a `package` requirement, by
namespace, at its version. Copies are local databases that hold a package's
objects and fields as ordinary tables and columns, so they need none of them.
The build doesn't check them. The lock records them, so strict mode notices a
package installed, removed or upgraded.

The list comes from the Tooling API's `InstalledSubscriberPackage`, which only
a user with View All Data or Download AppExchange Packages can query. Both
bring many other permissions with them, which a read-only user shouldn't
have. For a user without them, Salesforce refuses the query (`INVALID_TYPE`),
and the adapter reports instead the namespace prefixes it finds on the
catalog's objects and fields, such as `acme` in `acme__Score__c`. It can't
read their versions, and the lock says so: each one's `version_from` is
`unknown`. Packages without a namespace don't show this way.

The spec can give the versions, by namespace:

```yaml
sources:
  app:
    engine: salesforce
    connection:
      package_versions:
        acme: "1.4.0"
```

The lock then records them with `version_from: spec`. A namespace listed
there counts as an installed package even if no object or field in the
catalog shows it. For a user who can list the packages, `package_versions`
must match the list, or the catalog fails.

So lock with the same user that runs the builds. An admin sees every installed
package at its version, including packages without a namespace and packages
whose objects the catalog leaves out. A read-only user sees only the
namespaces in its catalog, with no versions unless `package_versions` gives
them. A lock written by one user and checked by the other fails strict mode
with `requirement-removed` or `requirement-changed` until the user who runs
the builds writes it again.

## Images

Each image's `objects.json` lists the record types of its objects, as
`record_types`: each one's Id in the source org, its object, its developer
name, and the namespace of the managed package it comes from (`namespace`,
null for the org's own). Records keep the source's `RecordTypeId`, which
means nothing in another org, so a loader maps each Id to the target org's
record type of the same object, namespace and developer name. A package's
record type and the org's own can share a developer name, so the namespace
is needed to tell them apart. Record types are configuration, read once
during the extract and never anonymized or subset.

Images are `logical` only. `fetch` stages them on the non-production side, with
the same signature and hash checks as other engines' images: `fetch.format`
defaults to `logical` for Salesforce. There is no server to start, so they
cannot be replicated as running databases. Loading a staged image's records
into an org (a sandbox or scratch org) is planned.

## The fake org

`datadouble_salesforce.fake` serves a SQLite file over the same APIs, so the
whole adapter runs without an org:

```yaml
sources:
  app:
    engine: salesforce
    connection:
      fake: /path/to/org.sqlite
```

`FakeOrg` builds the file (objects, fields, records and packages) and
`sample_org(path)` writes a small one with made-up records. The fake answers
the SOQL assertions use, and has no snapshots either.

## Recorded cassettes

`datadouble_salesforce.cassettes` records the adapter's HTTP interactions,
scrubs them and replays them. The scrubber keeps only the headers replay
needs and replaces access tokens, session IDs, the instance URL and other
Salesforce hosts, and org IDs. To re-record the committed cassette against a
development org:

```sh
sf org login web --alias datadouble-dev
make record-salesforce ORG=datadouble-dev
```
