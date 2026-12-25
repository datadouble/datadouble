# Architecture

This page explains how Datadouble turns a production system into safe copies,
and how its code is put together to do that. It covers, in order:

1. [The problem](#the-problem): the four facts that shape the design, and
   the principles that follow from them.
2. [The pipeline](#pipeline): the stages a run goes through, and where each
   one runs.
3. [What a build reads](#sources): sources, their add-ons and their database
   objects, and specs that read several servers.
4. [What a build makes](#golden-images): golden images, their formats, how
   one build makes several images, and how an image can work on its own.
5. [How a run is carried out](#running): artifacts and resuming, working
   space, the containers engine software runs in, and how errors stay free
   of data.
6. [The pieces](#pieces): adapters, interfaces, the repository's layout,
   typing and credentials.

## The problem {#the-problem}

Datadouble copies part of a production system, makes it safe, and hands out
copies of the result. Four facts about that job shape everything on this
page:

- **Sources are large.** A source may hold terabytes. Datadouble cannot copy
  it all first and cut it down later, so it filters while it reads, and reads
  each source from one consistent point in time.
- **Real personal data must stay in production.** The raw data is only safe
  inside production. So the work splits in two: everything that touches real
  data runs inside production, and only a verified, anonymized result
  crosses out.
- **Teams run many engines.** The same ideas must work for PostgreSQL,
  MongoDB, Elasticsearch, Salesforce and a directory of files. So a small core
  holds the general logic, and adapters hold everything specific to one
  engine or one tool.
- **Builds are long, and they fail.** A build can take hours. So it runs as a
  series of stages, and each stage saves its output. Resuming a failed or
  changed run starts again from the first stage that needs to run, not from
  the beginning.

### Design principles {#principles}

When a design choice looks odd, one of these principles is usually the
reason.

- **Engine breadth is a core goal.** Nothing is designed for one engine
  without saying how the others fit.
- **Assume terabyte-scale sources.** Subsetting is pushed into extract and
  reads one consistent snapshot.
- **The core contains no engine-specific logic.** Engine quirks stay inside
  adapters behind narrow interfaces.
- **Fail loudly.** No silent configuration merges, and no warn-and-continue for
  anything that could put real personal data into a copy.
- **Real personal data stays in production.** Only a verified golden image
  crosses out, through `promote`.
- **Wrap mature tools** rather than reimplementing them: native dump tools
  such as `pg_dump` and `mongodump`, and Jailer extraction models.

## The pipeline {#pipeline}

A run moves data through a fixed series of **stages**. Each stage takes the
previous stage's output and writes its own. The full series is:

```
plan → extract → load → transform → package → verify → store → promote → fetch → replicate → announce
```

A few more **operations** act on images and copies that already exist:
`claim`, `release`, `prune` and `activate`.

### Terms used on this page {#terms}

- A **spec** is the YAML file that describes a build: what to read, which
  rows to keep, how to anonymize them, and what images to make. A spec can
  extend other spec files with `extends`, so that several sizes of one copy
  share their settings (see [spec sizes](using/spec-sizes.md)).
- A **source** is a system the spec reads, such as one PostgreSQL server.
- The **catalog** is what Datadouble learns about a source when it plans:
  its tables, columns and keys, and its other objects. The **catalog lock**
  is a reviewed copy of the catalog, committed next to the spec and named
  after it: `shop.lock` for `shop.yml`. Strict mode compares the live catalog
  against it.
- An **image group** is a named part of the output. Each group becomes its
  own golden image. A spec with no groups has one group holding everything.
- A **working database** is a throwaway server, started in production scratch
  space, where the extracted data is loaded and anonymized.
- A **golden image** is the anonymized, verified result for one group, ready
  to copy.
- A **generation** is the unique ID a build gets. Every image from one build
  shares it.
- A **channel** is a named pointer, such as `latest`, to one generation. It
  can be moved forward, or back to roll back.
- A **copy** is what consumers use: a volume, or a running server, made from
  a golden image.

### Stages {#stages}

| Stage | Input | Output |
|---|---|---|
| plan | Subset spec (native or Jailer `.jm`), live catalog, catalog lock | Plan: each table's rule and edges, resolved excludes, strict-mode report, the image groups and their closures |
| extract | Plan | Raw extract artifacts, each source's read from one consistent snapshot of its own |
| load | Extract artifacts | One working database per image group (scratch space, never shared storage); `before_load` hooks run first |
| transform | Working database | Anonymized copy of the working database, updated in [chunks](anonymization.md#large-tables) with no stage-wide transaction; `after_transform` hooks run after the rules |
| package | Anonymized working databases | One golden image per group and engine, in each requested format, plus manifests |
| verify | Golden image, restored to scratch space | Verification report; a failing report stops the pipeline |
| store | Verified golden image | Image and its image summary written to one or more storage backends |
| promote | Stored golden image | The image copied to the export store and a channel advanced; refused unless verification passed and the [signature is trusted](ci-cd.md#signing-and-trust) |
| fetch | Image in the export store | The image unpacked into the non-production staging directory and its staging channel advanced; skipped if that generation is already staged |
| replicate | Staged image | Copies, as volumes or running instances, in pool or on-demand mode; in pool mode, fresh copies replace unclaimed copies of other generations |
| announce | Copy descriptions | Consumers told where each copy can be accessed: a volume, or connection parameters |

The operations work on what earlier runs left behind:

| Operation | Effect |
|---|---|
| claim | Takes an unclaimed copy from the pool for an owner |
| release | Destroys copies by ID, owner or expiry, and any copy that was never finished |
| prune | Applies retention to images in stores and the staging directory, and to old generations' work directories; never removes a channel's target |
| activate | Points the staging channel at a generation already staged (rollback) |

### Jobs and the privacy boundary {#jobs}

Not every run uses every stage. Stages group into **jobs**: build, promote,
fetch, provision, release, prune, activate and lock (which re-locks the
catalog). The jobs run in different
places. Every stage up to and including `promote` runs inside the privacy
boundary, and only a verified golden image leaves it, when `promote` copies it to the
export store. [CI/CD integration](ci-cd.md)
describes each job and the boundary in detail.

## What a build reads: sources {#sources}

A spec lists its sources under `sources`, a map from a name to a source. It does
so even when there is only one:

```yaml
sources:
  app:
    engine: postgres
    connection:
      dsn:
        env: APP_DSN
      databases: [orders, billing]
```

Name sources after what they hold (`app`, `warehouse`, `reporting`). The
names appear in the plan, the manifest and the extract's directories. They
follow the rules for spec names: lowercase letters, digits, `-` and `_`.

When the plan stage reads a source, it learns more than the tables and
columns. A source also depends on add-ons, such as PostgreSQL extensions,
and holds code and other objects, such as functions and triggers. A copy
that lacks either may not load or may not behave like production.

### Source requirements {#source-requirements}

A source often depends on more than its server: PostgreSQL extensions, MySQL
plugins, Redis modules, search plugins, Salesforce managed packages. A
working image that lacks one cannot load the data (decision 107). Datadouble
calls each such add-on a **requirement**, and handles them like this:

- **The engine adapter lists them.** Introspection reports each one as a
  `Requirement` in the catalog. A requirement has a kind (`extension`,
  `plugin`, `module`, `package` or `option`), a name, and the version the
  source runs. When the source won't say the version, `version_from` says
  where it came from instead: `spec`, when the spec gives it, or `unknown`.
  A Salesforce user who can't list the installed packages is one such case.
- **The lock records them.** Strict mode treats a new requirement like a new
  table. It treats a removed requirement, or one at another version, like a
  removed table: the plan fails at every level (see
  [strict mode](excludes-and-strict-mode.md#levels)).
- **The build checks the image first.** Before it opens the snapshot, the
  build asks the working image what it provides (the adapter's
  `available()`). If anything is missing, the build fails with
  `requirement_unmet` and lists every requirement the image lacks, or lacks
  at the source's version. The fix is an image that has them, named in
  `sources.<name>.image`.
- **Some adapters skip the check.** An adapter whose working copies need no
  add-ons to hold the data answers `None` from `available()`, and the build
  skips the check. Salesforce is one: its copies are local databases, which
  keep a managed package's objects and fields as ordinary tables and columns
  (decision 111).
- **The working database runs the source's versions.** PostgreSQL creates
  each extension at the source's version, not the image's default.
- **An add-on's settings tables are tables.** A PostgreSQL extension's
  configuration tables (those in `pg_extension.extconfig`, such as
  `cron.job`) are in the catalog like any other table, read through the
  extension's own `extcondition` so the rows it inserts itself stay out
  (decision 169). `load` copies the rows into the tables `CREATE EXTENSION`
  made. The catalog records the extension that makes each one (a table's
  `made_by`), so excluding the extension without excluding them fails the
  plan. No other engine has an equivalent.
- **Leaving one out is explicit.** `exclude.requirements` names requirements
  the copies go without (decision 409). Nothing else is dropped with one. A
  kept table that the requirement makes fails the plan, and so does a kept
  object that uses it, until the spec excludes them too (decision 408). The
  catalog records what each object uses (`SourceObject.uses`). The PostgreSQL
  adapter fills it in from `pg_depend`, so a function written in an excluded
  extension's language is found at plan time. What the plan can't see fails
  at `load`.
- **The build record lists them.** Each image's manifest holds the
  requirements its copies need and the ones the spec excluded.

Each adapter's README lists what it reports, and the images that provide
common add-ons.

### Source objects {#source-objects}

Tables are not the only thing in a database that matters to a copy.
Functions, procedures, packages, views, materialized views, triggers, types,
sequences and events can change what a copy holds or how it behaves. So the
catalog lists them too (decision 130). Datadouble calls them **source
objects**:

- **The engine adapter lists them.** Each one is a `SourceObject` in the
  catalog, with:

    - its kind;
    - its namespaces and name, like a table's (`shop.public.total` in
      PostgreSQL), plus the argument types of a routine that can be
      overloaded;
    - a fingerprint of its definition;
    - dependency edges to the tables and objects it needs;
    - the requirements it uses, where the adapter reports them (see
      [source requirements](#source-requirements)).

- **Tables list the objects they need.** These are the sequences and
  functions their column defaults and check constraints use, and their
  columns' user-defined types, as far as each engine records them. Each
  adapter's README documents which. Package planning follows these edges (see
  [images that work on their own](#images-that-work-on-their-own)).
- **Edges are exact where the engine records them.** The engines that do
  are PostgreSQL (`pg_depend`), SQL Server
  (`sys.sql_expression_dependencies`), Oracle (`ALL_DEPENDENCIES`) and MySQL
  (its view usage tables). Where the engine does not record an edge, the
  adapter parses the definition for names, as a best effort, with the core's
  `datadouble.objects` helper. It marks those edges `inferred`, so a person
  knows which ones to check. The plan's catalog keeps the marks, and only
  exact edges can fail a plan.
- **The lock records them,** and strict mode compares them kind by kind (see
  [strict mode](excludes-and-strict-mode.md#objects)). A catalog with no
  objects leaves them out of its fingerprint altogether, as one with no
  requirements leaves those out.
- **Engines without such objects report none.** These are MongoDB, Redis,
  Elasticsearch, OpenSearch, Salesforce and file trees.

### Several sources {#several-sources}

Some applications keep related databases on several servers of one engine.
A spec can copy them together by giving each server its own source. They go
into one image per group, built on one working server per group (decision
129):

```yaml
sources:
  app:
    engine: postgres
    connection:
      dsn:
        env: APP_DSN
      databases: [orders, billing]
  warehouse:
    engine: postgres
    connection:
      dsn:
        env: WAREHOUSE_DSN
      databases: [warehouse]
images:
  everything:
    include:
      namespaces: ["*"]
```

Putting several servers into one working server follows these rules:

1. **One engine, one working server.** Every source has the same engine.
   Every source also gives the same `image` and `server` settings, or none
   (these choose the working server's container image and settings; see
   [engine software](#engine-software-runs-in-the-vendors-images)).

    - The sources must run the same **compatibility line**: the part of the
      version that the engine says names a line, as an image's identity names
      it. That is `17` for PostgreSQL and `8.4` for MySQL (decision 120). If
      the lines differ, the plan fails.
    - Otherwise the working server runs the newest of the sources' versions.
    - An engine whose working server can hold several sources' extracts says
      so with the `several_sources` capability. PostgreSQL and MySQL do. For
      other engines, a second source fails the plan.

2. **Names do not collide.** Every source's databases go into the one working
   server under their own names. So a database that more than one source
   reads fails the plan, naming it. Here "database" means an outermost
   namespace, or a table for engines that have none. This holds even for a
   database without tables: each session reports the databases it reads
   (`SourceSession.namespaces`). Because names never collide, specs name
   tables exactly as they would with one source.
3. **Requirements agree.** One working server provides every source's
   [requirements](#source-requirements) once.

    - A requirement that two sources use at different versions fails the
      plan, naming both.
    - An `exclude.requirements` entry leaves a requirement out of every
      source that uses it.
    - Each source's kept requirements are in the plan. A missing one is
      reported against the source that uses it (`sources.<name>.image`).

4. **A snapshot per source, not one point in time.** No snapshot spans
   servers. Each source is read under its own snapshot. The run opens them one
   after another before it reads anything, so they are as close together as
   the sources allow. The image's manifest records each source's snapshot and
   when it was opened (`sources`), so nobody mistakes a multi-server image
   for one point in time.
5. **References between sources are listed.** A virtual reference whose child
   and parent are in different sources is followed like any other. But no
   single query reads two servers, so:

    - the plan uses the keys strategy for it (strategy B in
      [subsetting](subsetting.md#two-execution-strategies)), and asking for
      `nested` fails;
    - the plan lists each such reference in `between_sources`, and so does
      the image's manifest.

    The two snapshots are taken at slightly different times. A child read in
    one snapshot may name a parent that the other snapshot does not hold yet.
    Verification's reference check then fails, which stops the build. The
    exception is a reference with an `on_missing` fallback (`null`, `stub` or
    `drop`), which is applied instead of following it.

    Engines that cannot join databases (PostgreSQL) refuse virtual references
    between databases, and so between their sources. Foreign tables and other
    links between servers are not listed yet. Links to other servers
    ([#80](https://github.com/datadouble/datadouble/issues/80)) will catalog
    them and copy their rows from the source they point at.

6. **Everything else is as for one source.** Images, groups, anonymization
   and verification see one catalog: the sources' catalogs merged. The
   catalog lock records that merged catalog. Anonymization is keyed once per
   run, so equal values get equal replacements in every source. Each
   source's credentials are its own secret references, and CI jobs get all
   of them.
7. **How the core drives it.**

    - The core opens a session per source through the engine adapter's
      `connect`, and plans against the merged catalog.
    - It hands each source's snapshot a view of the plan that holds only that
      source's tables (`Plan.of_source`). That view's catalog fingerprint is
      the source's own.
    - Strategy B reads each table's keys through its own source's snapshot.
    - Each source's extract goes to its own directory.
    - `WorkingDatabases.load` takes all the extracts, in the spec's order.
      The adapter puts every source's databases in the one working server,
      and runs hooks in the first source's default database.

## What a build makes: golden images {#golden-images}

The package stage turns each anonymized working database into a **golden
image**: the finished result for one image group, ready to store, promote
and copy. This section covers:

- the formats an image comes in;
- how one build makes several images;
- how an image can include everything it needs to work on its own;
- the login accounts a physical image carries.

### Formats {#formats}

A golden image comes in one or both of two formats:

- **physical:** the engine's own on-disk form. It is the fastest to clone and
  start, but it is tied to the server version.
- **logical:** a portable export, which can be restored into other server
  versions.

The spec chooses with `package.formats`, which must list at least one:

```yaml
package:
  formats: [physical, logical]
```

- When the spec leaves the field out, each engine produces every format it
  supports.
- The CLI can override the field for one run (`--format logical`,
  repeatable). In a JSON request, the `formats` field does the same.
- The field is part of the build's input hash, and the manifest records it.
- Listing a format an engine can't produce fails the plan, and the error
  names the formats that engine supports. There is no silent fallback.

Each engine produces these:

| Engine | physical | logical |
|---|---|---|
| PostgreSQL, MySQL | Data directory | Native dump |
| SQL Server | Detached data and log files | Scripted schema and bulk-load rows |
| Oracle | Unplugged pluggable database | `DBMS_METADATA` schema and bulk-load rows |
| MongoDB | WiredTiger data directory | `mongodump` |
| Redis | RDB file | Not offered |
| Elasticsearch, OpenSearch | Snapshot repository | NDJSON export |
| Salesforce | Not offered | Records and metadata |
| Filesystem | The file tree | Not offered |

### What a physical image holds {#what-a-physical-image-holds}

A database's files hold more than its current rows. Engines keep earlier
versions of data for their own use: undo and redo logs, write-ahead logs,
doublewrite buffers, temporary tablespaces, and pages that rows used to
fill. After `transform`, the working database's files still hold many of the
values anonymization replaced. A copy of those files would carry them into
every copy of the image, where anyone who reads the files directly can find
them.

So a physical image is never a copy of the working database's files. The
package stage dumps the anonymized rows, restores them into a freshly
initialized server, stops it cleanly, and packages that server's files. The
new server never sees a value from before anonymization, so no file in the
image can hold one. The image is also compact: rows a rule shortened or
blanked take no more space than they need.

| Engine | Physical image | Built from |
|---|---|---|
| MySQL | Data directory | A fresh server loaded from `mysqldump` |
| PostgreSQL | Data directory | A fresh cluster loaded with `pg_restore` |
| SQL Server | Detached data and log files | A new database on a fresh instance, loaded from the logical image |
| Oracle | Unplugged pluggable database | A new pluggable database, loaded from the logical image |
| MongoDB | WiredTiger data directory | A fresh server loaded with `mongorestore` |
| Elasticsearch, OpenSearch | Snapshot repository | A fresh node loaded from the logical dump |
| Redis | RDB file | The working server's save |

Redis is the exception: its RDB file is written fresh by each save and holds
only the current keys, so the working server's save is already clean.

A physical image therefore holds what its logical image holds, in the
engine's own format. That includes the schema, views, routines, triggers
(created after the rows, so loading fires none), events, sequences and
auto-increment counters, collations and character sets, generated and
invisible columns, and partitioning. Server state outside the databases
comes along only where the adapter carries it:

- MySQL: the plugins `load` installed, and settings made with `SET PERSIST`
  that are still persisted when `transform` ends. Accounts, components and
  other `mysql` system tables a hook changes don't come along, and neither
  do general tablespaces: tables in one are created in their own file.
- PostgreSQL: settings made with `ALTER SYSTEM`, and each extension at the
  version the working cluster had. Roles, and settings made with
  `ALTER DATABASE ... SET` or `ALTER ROLE ... SET`, don't come along.
- SQL Server and Oracle: the database's own settings that the logical image
  records (compatibility level and snapshot isolation on SQL Server). Logins
  and instance settings don't come along.
- Oracle: the logical image's schema is the one the extract read, so a table
  or other object a hook creates is in neither image.
- MongoDB: users and roles defined in the database don't come along.

Accounts from `package.accounts` are added to the finished image, as before
(see [accounts in physical images](#accounts-in-physical-images)).

Building on a clean server costs one more restore of the whole database per
physical image, about as long as `load` takes for the same rows. On the
test suite's sample databases, a few thousand rows each, it adds about 13
seconds to a MySQL build and 4 to a PostgreSQL one. A build that makes only
logical images doesn't pay it.

### Several images from one build {#several-images-from-one-build}

Different consumers often want different parts of a source. One team needs
only billing, another needs everything. A spec can split its output into
named image groups, and each group becomes its own image:

```yaml
images:
  all:                                         # a combined image
    include:
      namespaces: ["*"]
  billing:
    include:
      tables: ["billing", "billing_audit"]
  content:
    include:
      namespaces: ["cms"]
    requires: [billing]
```

A group's `include` is written like the spec's
[`exclude`](excludes-and-strict-mode.md#excludes): a mapping from a kind to
patterns. `tables` places tables in the group, an object kind such as
`functions` or `views` places objects of that kind, and `namespaces` places
every table and object in a namespace. `include` has no `requirements` kind.

With no `images:` section there is one group containing everything. Several
groups share the expensive work and keep their images consistent with each
other:

1. **One extract.** Every group shares the plan, the snapshot and the
   extract. The source is read once, however many images come out.
2. **One working database per group.** `load` builds each group's working
   database from the shared extract. Then `transform`, `package` and `verify`
   run once per group.
3. **Images that agree.** Anonymization is seeded once per run, so a value
   gets the same replacement in every group. All images from one build share
   a generation. Consumers that need several groups together take the same
   generation of each, or a group that already contains them. Images are
   never merged after the fact.
4. **References between groups are checked at plan time.** A reference from
   one group into another fails the plan, unless:

    - the edge's fallback is `on_missing: null`, or
    - the group declares that it `requires:` the other group. `replicate`
      then provisions the required images alongside it.

    The `stub` and `drop` fallbacks work only within a group. A reference
    that uses one to leave its group fails the plan.

5. **Independent life cycles.** Each image has its own manifest, identity and
   channels. So each can be promoted, fetched, rolled back and pruned on its
   own.

Groups match names on whatever namespace an engine has, like every name in a
spec (see [table names](subsetting.md#table-names)):

| Engine | Groups match on |
|---|---|
| Relational engines, MongoDB | Databases and schemas |
| Redis | Database numbers and key patterns |
| Elasticsearch, OpenSearch | Index patterns |
| Salesforce | Object sets |
| Filesystem adapter | Top-level directories |

A spec's `files` section is built beside its sources (see
[files](files.md)). It produces images of its own, one per group, all
sharing the generation. From `promote` on, a
group's database image and files image travel together: they are fetched and
activated as one, and each copy is the database plus its files ([decision
149](decisions.md#decision-149)).

### Images that work on their own {#images-that-work-on-their-own}

Splitting a source into groups raises a problem. A group's tables rarely work
alone. A trigger on `billing.invoices` may call a function in another schema.
A column default may use a sequence the group doesn't include. A foreign key
may point at a table in another group. If the image leaves those out, it
restores into a database that fails the first time someone inserts a row.

This section explains how Datadouble finds what an image needs, and how a
**standalone** group pulls all of it in.

#### Package planning and the closure {#closure}

[Subset planning](subsetting.md#subset-planning-and-package-planning) decides
which rows the extract reads, for the whole spec. **Package planning** runs
after it, once per group. It works out everything the group's image needs to
work. The set of things it finds is the group's **closure**.

Package planning starts from:

- the group's own tables;
- the objects that come with those tables: triggers on them, views that read
  only them, and triggers on those views;
- the objects the spec and the group declare under `objects:`, because code
  outside Datadouble expects them to be there;
- for a standalone group, the objects its `include` patterns match.

From there it follows dependencies, one after another, across schemas and
databases, until nothing new turns up. It follows:

- **References between tables.** It goes up from a table to its parents
  where the reference is followed, and down to its children where the spec
  follows them (`follow.down`). A fallback such as `on_missing: null` means
  the parent may be missing, so that reference is not followed.
- **What a table's definition uses:** the sequence or function in a column's
  default, a column's user-defined type, a function a check constraint
  calls, and a table a row-level security policy reads (see
  [source objects](#source-objects)).
- **Every object's dependency edges,** both exact and inferred.

Here is a spec that declares objects at both levels and makes one group
standalone:

```yaml
objects:                         # every image: what applications expect
  functions: [public.uuid_generate_v4]
images:
  billing:
    include:
      namespaces: ["billing"]
    standalone: true             # pull in what billing needs from elsewhere
    objects:
      views: [reporting.daily]
```

`objects` is a mapping from an object kind to patterns, like `include`. Every
pattern must match at least one object, since the spec says code needs it. A
pattern that matches several declares each of them.

#### Standalone groups and the others {#standalone-groups}

What a group does with its closure depends on whether it is standalone.

A **standalone** group pulls into its image everything its closure reaches
that the group does not already include. Objects come with their
definitions, and tables come with their rows. A standalone group cannot also
have `requires:`, since its image works alone.

Other groups pull nothing in:

- Their references into other groups need `requires:` or a fallback.
- So do the objects they need that only another group's `include` patterns
  match.
- Objects that come with a group's own tables, such as a trigger on one, are
  always that group's own, whatever the patterns say. So are the objects the
  group declares.
- Since such a group pulls nothing in, a declared object that needs a table
  that neither the group nor a group it requires holds fails the plan. The
  error names the table.

!!! warning "Objects declared at the top of the spec apply to every group"
    A top-level view over one group's tables therefore makes every other
    group that is not standalone include those tables or require that group.
    Declare such an object in the group that holds its tables instead.

#### Choosing the rows of pulled-in tables {#rows}

When a standalone group pulls a table in, it has to decide which of that
table's rows to bring. The group sets this with `rows:`. Each key is one of:

- a table name or glob;
- a reference, written `child.column -> parent`, which sets the rows of the
  table that reference reaches.

If both kinds of key name the same table, the reference key wins. Two keys
of the same kind that disagree about a table fail the plan.

```yaml
images:
  billing:
    include:
      namespaces: ["billing"]
    standalone: true
    rows:
      shop.customers: all                    # every row of the source table
      "invoices.approved_by -> staff": none  # the table this reaches: structure only
```

Each value is one of three settings:

- **`referenced`** is the default for a table a reference reaches. It brings
  the rows the image's rows reference, plus the rows that reference them
  where the spec follows references down, transitively.
- **`all`** brings every row of the source table, and the rows those
  reference in turn. Other groups' images are unaffected.

    - The new rows may reference rows of the group's own tables that the
      group did not have yet. When the group's own tables gain rows this
      way, their references are followed as well, so every reference in the
      image keeps its parent.
    - Tables the subset keeps without rows never gain any. A gained row whose
      `on_missing: drop` reference points at such a table is left out, as
      the shared extract leaves it out. So are rows that reference a row
      left out this way.

- **`none`** brings the table's structure only. References into it are left
  out of the image, as references to another group are.

A table reached only through objects, such as a table a trigger's function
writes to, defaults to `none`, with a warning, since no row of the image
references it.

#### Where the rows come from {#pulled-in-rows}

Pulled-in rows come from the same snapshot as the shared extract. With
several sources, each table's rows and keys come from its own source's
snapshot, as for [references between sources](#several-sources).

The shared extract runs first. After it, each standalone group that pulls
tables in reads those tables again:

- It reads keys first, as the keys strategy does, whichever strategy chose
  the shared rows.
- It writes the rows into an extract of its own per source, beside the
  shared ones (`groups/<group>/<source>`).
- That extract also holds any of the group's own tables that gained rows
  which a pulled-in table references, so every reference in the image has
  its parent.

Under the nested strategy, this first means one keys pass over the whole
subset, since nested selections cannot be read on their own. That is the
cost the nested strategy otherwise avoids, and it is paid only when a
standalone group pulls tables in.

`load` takes the tables listed in the group's own extract from it, and the
group's other tables from the shared extract.

#### What the plan shows, and what fails it {#closure-in-the-plan}

For each group, the plan lists:

- its declared objects;
- every object its image needs, in dependency order;
- for a standalone group, each table (with its rows) and each object pulled
  in, with the path that reached it.

Anything an image cannot have fails the plan. The error names the object and
the path that reached it. Two common cases are:

- an object that needs an excluded table (copies leave such an object out);
- an object the catalog does not list, such as one in a database the spec
  does not read.

When an inferred edge is on the path, the plan warns instead of failing,
since inferred edges never fail a plan on their own. A pulled-in routine
whose edges were inferred warns too, so a person checks it.

#### How the image is built {#building-standalone-images}

`load` builds a standalone image as exactly its closure:

- its own tables and the tables it pulled in;
- its objects, created from their definitions in dependency order;
- none of the source's other objects.

The PostgreSQL, MySQL and SQL Server adapters build standalone images. Other
adapters refuse a standalone group, by name, when it pulls anything in or
the source has objects. That means Oracle, and the engines without
objects (MongoDB, Redis, Elasticsearch, OpenSearch and Salesforce), whose
closures hold tables only.

#### Strict mode and the closure {#closure-and-strict-mode}

Strict mode asks package planning what a difference from the lock breaks
(decision 130). These fail the plan at every strict-mode level:

- a removed object that a packaged table or a declared object still needs;
- a new or changed object on a path to something an image cannot have.

### Accounts in physical images {#accounts-in-physical-images}

A copy is only useful if something can log in to it. A physical image
carries only the accounts the build leaves in it, and the build removes its
own accounts before packaging (decision 74). Now picture a consumer who
serves a volume copy with the engine's official image. That image's
environment variables can't set a password, because they apply only
when a data directory is first created. So nothing could log in over TCP.

`package.accounts` solves this by adding accounts to the image:

```yaml
package:
  accounts:
    - user: app                                                   # privileges: all
      password: app-password
    - user: reporting
      password:
        env: REPORTING_PW
      privileges: read
```

Each account has a `user`, a `password` and `privileges`, which defaults to
`all`.

#### Which copies have them

- **Physical images carry the accounts, and so does every copy of one.**
  Volume copies have them. So do instance copies, which are servers the
  replicate adapter runs on a volume copy (decision 62).
- **Logical images never carry them.** A build that makes no physical image
  refuses the setting. So does an engine adapter that can't create accounts.
- **Instance copies reset one user.** When an instance copy's server starts,
  it sets its generated password on the engine's user for instances. That
  user is `datadouble` on MySQL, which Datadouble therefore reserves, and
  `postgres` on PostgreSQL. A declared `postgres` account keeps its password
  on volume copies only. On an instance copy it has the copy's generated
  password.

#### Passwords

- **Passwords may be plain text,** since copies hold no personal data. A
  secret reference works too.
- **`run` resolves every reference when it starts,** before it reads the
  source. `plan` on its own does not.
- **Passwords are never recorded.** The image summary (`accounts`) and the
  build manifest name the users and privileges, never the passwords.

#### Privileges

| Level | What it grants |
|---|---|
| `all` | Every privilege, with the grant option. On PostgreSQL, a superuser. |
| `read` | `SELECT` on the data in the image. |

!!! warning "An `all` account can reach the consumer's container"
    Anyone who can reach a copy and log in with an `all` account can run
    commands in the consumer's container, for example with PostgreSQL's
    `COPY ... TO PROGRAM`.

In detail, `read` grants:

- on MySQL, `SELECT, SHOW VIEW` on each of the image's databases;
- on PostgreSQL, `CONNECT` on each database, and, in every schema but the
  system ones, `USAGE` and `SELECT` on every table, view and sequence.

Nothing in `read` reaches other accounts' password hashes. But `read` is not
strictly read-only:

- On PostgreSQL it also has whatever the image grants `PUBLIC`, which
  Datadouble leaves as the engine made it. That includes creating temporary
  tables, running functions and, before version 15, creating objects in the
  `public` schema.
- On either engine, it can change its own password.

#### Names that fail the plan

An engine can't use some names, and these fail the plan:

- names that are too long;
- names reserved by the engine;
- Datadouble's own users;
- names that must keep `all`, such as PostgreSQL's `postgres`, its bootstrap
  superuser.

Each adapter declares these in `Capabilities.accounts`. Duplicate names fail
the plan too.

#### Local logins on PostgreSQL

On PostgreSQL, local logins need no password. The image's `pg_hba.conf` keeps
the `trust` lines `initdb` wrote for the Unix socket and the loopback
address, ahead of the password rule the accounts add. So any of these logs in
as `postgres` without a password:

- anything inside the consumer's container;
- a sidecar sharing its network;
- a `kubectl port-forward` to it.

#### How the adapter writes and checks them

1. After packaging the image, the engine adapter writes the accounts into the
   image's own data directory (the `Accounts` protocol). If a user of the
   same name exists, its password and privileges are reset.
2. Before the image is stored, the adapter logs in with each account over
   the network.

    - MySQL also checks that a random wrong password is refused.
    - PostgreSQL checks each role in `pg_authid` instead, since its working
      clusters trust loopback logins.

3. The package stage's inputs hold a keyed digest of each account: an HMAC
   under the run's anonymization key. So a retried or resumed build packages
   again when a password changes.

MySQL and PostgreSQL support accounts. Their adapters' READMEs give the
details.

## How a run is carried out {#running}

### Artifacts, manifests and resumability {#artifacts-manifests-and-resumability}

Every stage writes an **artifact**, its output, plus a **manifest** that
records:

- hashes of the stage's inputs and configuration;
- the files the spec was read from, with their SHA-256 (`spec_layers`, in the
  plan and each image's manifest);
- source server versions and tool versions;
- subset rules, resolved excludes and the strict-mode level;
- anonymization strategy hashes;
- verification results;
- timings, row counts and sizes.

One command can run several stages in order:

```
datadouble run plan,extract,load,transform,package,verify,store --spec prod.yml
```

A run belongs to a generation. It keeps its stages' artifacts and manifests
under `<work>/<spec>/<generation>/`. Resuming a generation re-runs only the
stages whose input hashes changed. It skips the rest and reuses their
artifacts. That gives two things: resuming after a failure, and cheap
partial re-runs. For example, changing only the anonymization strategy
re-runs from `transform`, and changing only `signing` re-runs `store`, which
signs the images the new way:

```
datadouble run plan,extract,load,transform,package,verify,store --spec prod.yml --resume 0193a7c21b4e9f30
```

A run holds a lock on its generation's directory while it works, so a second
run of the same generation, such as a retry started while the first is still
going, fails at once, saying the generation is already running. The same
lock keeps `prune` away from a generation in use
([prune](ci-cd.md#prune)).

The generation also fixes two values, so a resumed run produces the same
values as the first attempt:

- the run's anchor time (`as_of`), when the spec gives none;
- its anonymization key, when the spec sets none in
  `secrets.anonymization_key`.

!!! warning "The work directory holds real personal data"
    From `extract` on, the work directory holds real personal data. It is
    production scratch space, like the working databases.

### Progress while a run works {#progress}

A build of a large source can run for hours, and its response only arrives
when it ends. So while it works, `datadouble run` writes progress lines to
standard error. Standard output carries only the response, so `--json`
output is the same with or without them.

Each line starts with the time since the run started, and says one thing:

```
[datadouble 00:00:00] shop generation 0193a7c21b4e9f30: started, stages plan,extract,load,transform,package,verify,store
[datadouble 00:00:02] plan: started
[datadouble 00:00:04] plan: finished in 2.1s
[datadouble 00:00:04] extract: started
[datadouble 00:00:05] extract: extracting table 1 of 40, shop.customers
[datadouble 00:01:05] extract: still extracting table 1 of 40, shop.customers, for 1m00s, 1,250,000 rows so far (1m01s in this stage)
[datadouble 00:02:10] extract: extracting table 2 of 40, shop.orders
...
[datadouble 03:07:41] verify [orders]: scanning for personal data, table 12 of 40, shop.notes
[datadouble 03:12:02] shop generation 0193a7c21b4e9f30: finished in 3h12m, success
```

Every stage writes a line when it starts and one when it finishes, or fails,
with how long it took. The run's last line adds its outcome: success,
warning or failure. A group's stages name the group, as in
`load [orders]`, and the stages of a spec's `files` name their engine too.
A stage that a resumed run reuses writes one line saying so.

Within a stage, the line says which step it is on, as `n of total` where
there are several:

- Every adapter's `extract` reports each table, collection, index, object or
  directory it reads.
- The PostgreSQL, MySQL, SQL Server, Oracle and Redis adapters' `load`
  reports each table, or key pattern, it loads. PostgreSQL counts the tables
  of each database separately, and names the database. MongoDB's `load` is
  one `mongorestore` and says so. Elasticsearch, Salesforce and files loads
  report no steps.
- `transform` reports each table it anonymizes. MongoDB and Redis count
  rules rather than tables, since each rule there is its own pass.
- The SQL adapters also name the long steps after their loops: applying
  fallbacks, restoring indexes and constraints, creating triggers, running
  `after_transform` hooks and committing.
- `package` reports each format it packages and archives, `verify` each
  restore and check, with the PII scan table by table, and `store` each
  archive it writes.

Some steps take a long time with nothing new to report, such as one large
table's extract or a `LOAD DATA` of millions of rows. When nothing has been
written for a minute, a **heartbeat** line says what the stage is still
doing, for how long, and the latest count where the adapter keeps one:
rows written by the MySQL, SQL Server and Oracle extracts, documents from
MongoDB, keys from Redis, and bytes through PostgreSQL's `COPY` in both
directions. Steps the server carries out in one statement, such as MySQL's
`LOAD DATA`, keep no count, so their heartbeat gives only the time. So the log
of a working run never goes quiet for much more than a minute. A log that
has been silent for several minutes means the process is not running, or is
blocked so badly that its heartbeat thread can't write.

The lines are plain text, one per event, with no carriage returns or
terminal control codes, so a CI log shows exactly what a terminal does. They
name stages, tables, formats and stores, and give counts. Like errors
(see [below](#errors)), they never show a value read from a database.

`datadouble run` writes them unless given `--quiet`. A JSON `run` request
sent to `datadouble api` writes them only with `"progress": true`. A program
that sets it must read standard error as the run goes, or the run stalls
once the pipe's buffer fills. Other commands write no progress lines.

### Working space and storage {#working-space-and-storage}

Datadouble keeps two kinds of space apart:

- **Scratch space** holds live database files. They are only ever written
  to scratch space suited to them: local disk or strongly consistent
  volumes.
- **Storage** holds finished, immutable artifacts. Storage adapters handle
  nothing else.

In storage, and in the staging directory laid out the same way, each image
group's images sit under `<spec>/<group>/<engine>-<line>/`, one directory per
compatibility line, and each generation has a directory of its own inside
it, by default named for its build's start in UTC and the exact server
version that built it, such as `20261204T151100Z-8.4.11`. That directory
holds one `<format>.tar.gz` archive per format, the image summary
(`summary.json`), the verification report (`verify.json`) and the signature
(`sigstore.json`). The spec's `layout` can name the directory differently and
put a prefix before each file's name; the summary records both names, and
every reader takes them from there. Staging keeps the directory's name and
the fixed file names. The
line is the working server's version, not the source's: a spec whose working
`image` is MySQL 8.5 makes `mysql-8.5` images from an 8.4 source, and the
build manifest records the source's own version. The
generation ID stays the image's identity, and channels, the index and copies
name it. [Image summaries](ci-cd.md#image-summaries) gives the naming rule,
and [naming generations your own way](ci-cd.md#layout) the `layout` section.

Working databases are throwaway servers the engine adapter starts in scratch
space, one per image group. An adapter may keep one server for a whole run
and serve each stage's database on it in turn. Oracle does this, since its
server takes most of a minute to start. The run closes its working databases
when its builds end, even after a failure (decision 110).

### How stages copy databases {#stage-copies}

A group's working database passes through several stages, and some of them
need a copy of it. For a database of tens of gigabytes, each copy can take
minutes and needs that much free space in the work directory. So Datadouble
copies only where a stage writes files that must stay intact somewhere else.
Otherwise it links or moves them (decision 154).

A full copy is made the cheapest way the filesystem allows. Datadouble first
tries a **clone**: a new file that shares the source's data blocks until one
side writes. That is the `FICLONE` ioctl on Linux (btrfs, XFS, bcachefs and
OpenZFS 2.2 or later) and `clonefile` on macOS (APFS). A clone takes no time
and no space up front. Where the filesystem can't clone, Linux's
`copy_file_range` copies inside the kernel, and lets NFS 4.2 and SMB servers
copy on the server. Otherwise the bytes are copied.

A **hard link** costs even less: it is a second name for the same file. But
a write through either name changes both, and database servers write their
files in place. So Datadouble links only files that nothing writes while the
source still matters. Where linking fails, such as across two filesystems,
it copies instead.

For a physical image, the stages handle the working database like this:

| Stage | What happens to the files | Why |
| --- | --- | --- |
| `transform` | Copies the loaded database | It anonymizes the copy, and the loaded database stays intact so a changed rule re-runs from `transform` |
| `package` | Dumps the transformed database and restores the dump into a fresh server, whose files become the image; SQL Server and Oracle move them in | The transformed database's files still hold replaced values ([what a physical image holds](#what-a-physical-image-holds)), and the fresh server is removed straight afterwards |
| `verify` | Unpacks the archive, then moves the files into the restored database | The unpacked archive is removed straight afterwards |

The filesystem adapter's physical image is a file tree, not a server's
files, so its `package` hard-links the transformed tree into the image and
removes the links after archiving: archiving only reads them.

For a logical image, `package` runs a server on the transformed database and
dumps it, and `verify` loads the dump into an empty server. Oracle and SQL
Server copy the transformed database for that server first, because
attaching the files writes them. `replicate` makes its copies the same cheapest way, but never links
or moves: a copy's server writes its files, and the staged image must stay
intact for the next copy.

So the work directory's filesystem decides how much disk a group's physical
image needs at its peak:

- **With clones** (btrfs, XFS, APFS, recent OpenZFS), the transformed
  database shares blocks with the loaded one until anonymization rewrites
  them. A run needs about one database's size, plus the blocks
  anonymization changed, plus the archive.
- **Without clones** (ext4 and most others), `transform` makes a second full
  copy. A run needs about two databases' size plus the archive, and room for
  one more copy while `verify` unpacks the archive.

On either kind, building a physical image needs room for one more copy
while `package` runs: the dump, and the fresh server it is restored into,
which is compact because it holds only the anonymized rows.

Each stage's output stays in the work directory so a run can resume, so
every group of a spec needs this space until `prune --target work` removes
the generation's directory ([prune](ci-cd.md#prune)).

### Engine software runs in the vendor's images {#engine-software-runs-in-the-vendors-images}

Datadouble installs no engine software (decision 72). Instead, these run in
containers from the engine vendor's official image:

- working databases;
- restores for verification;
- tools such as `pg_dump` or `mongorestore`.

#### Which image

By default, Datadouble uses the image of exactly the source's version. A
PostgreSQL 16.4 source is built with `postgres:16.4-trixie`. The exact
version matters, because a dump from a newer minor release can hold what an
older server rejects.

`sources.<name>.image` names a different image. Use it for:

- an image with the extensions the source uses;
- a copy of the image in a private registry;
- a source running a release whose image is not published yet. Without a
  named image, pulling fails.

A spec with several sources gives every source the same `image` and
`server`, since one working server holds them all. By default that server
runs the newest of their versions.

SQL Server images are tagged by release and cumulative update rather than
by build (`mcr.microsoft.com/mssql/server:2022-CU27-ubuntu-22.04`).
Microsoft also withdraws cumulative-update images from its registry. A
source on a withdrawn update then needs `sources.<name>.image`, naming a
copy of that update's image in a private registry. Microsoft
ships no schema tool in an image, so the adapter scripts the schema from the
catalog views (decision 85).

#### Server settings

`sources.<name>.server` holds settings for the working servers, and the
engine adapter checks them:

- SQL Server's needs `accept_eula: true`, the operator's acceptance of
  Microsoft's licence, and takes an `edition` (decision 83).
- PostgreSQL's takes `shared_preload_libraries`, for extensions that must
  load at server start.

#### Which user Datadouble runs as

Datadouble runs as the `uid:gid` the engine's copies are served as (decision
86):

| Engine | `uid:gid` |
|---|---|
| PostgreSQL, MySQL, MongoDB, Redis (official images) | 999:999 |
| Elasticsearch | 1000:0 |
| OpenSearch | 1000:1000 |
| SQL Server | 10001:10001 |
| Oracle | 54321:54321 |
| Salesforce, files | Whoever runs Datadouble, since no server opens their copies |

This way a physical image's files belong to the server that will open them,
on every replicate adapter. It also means the engine's containers and
Datadouble can each read what the other writes. Datadouble's image runs
under any uid (`docker run --user 999:999`, or a pod's `runAsUser` and
`runAsGroup`). Building, fetching or replicating as anyone else fails, and
the error names the user to run as.

### Container runtimes {#container-runtimes}

A **container runtime** adapter starts the containers engine software runs
in. The spec chooses one with `runtime:` (decision 73).

The `docker` runtime drives any Docker-compatible daemon through the
`docker` command:

```yaml
runtime:
  docker: {}
```

The `kubernetes` runtime starts pods through `kubectl`:

```yaml
runtime:
  kubernetes:
    claim: datadouble-work       # the work PVC: the PersistentVolumeClaim holding the work directory
    mount: /work                 # where that claim is mounted in Datadouble's own pod
    kubeconfig:                  # optional: another cluster, by secret reference
      env: BUILD_KUBECONFIG
    context: build               # optional: the kubeconfig's context
    namespace: datadouble        # optional
```

Without `namespace`, pods start where `kubectl` would put them if not told
otherwise:

- Inside a cluster, the namespace of Datadouble's own pod. "Inside a
  cluster" means no `kubeconfig` in the settings, no `KUBECONFIG`, and the
  pod's service account namespace file present.
- Otherwise, the kubeconfig context's namespace, or `default`.

So one spec serves jobs that run as pods in each side's own namespace
(decision 133).

Both runtimes follow the same rules:

- **Shared paths.** Every container sees the paths it works on at the same
  absolute path as Datadouble does.

    - With Docker, those paths are bind-mounted, so the work directory must
      exist at the same path on the daemon's host.
    - On Kubernetes, Datadouble runs as a pod with the work directory on the
      work PVC, and every engine pod mounts the same PVC at the same path.

- **One user.** Containers run as Datadouble's own user and group, so either
  side can read and remove the other's files.
- **Which cluster.** The `kubernetes` runtime, like the `k8s-pv` and
  `k8s-secret` adapters, uses the in-cluster service account or the ambient
  configuration. Its `kubeconfig` setting, a secret reference to a
  kubeconfig's content, names another cluster instead. Datadouble writes
  that content to a private temporary file for each `kubectl` call, and
  removes it afterwards (decision 124).
- **Credentials.** A working server accepts a password generated for that
  start. The password goes through the runtime's secret channel (the
  `docker` command's environment, or a Secret object), never a command line.
  Tools that need the server run inside its container. Credentials made for
  the build are removed before an image is packaged (decision 74).
- **Leftovers.** Containers are labelled with the stage directory they
  serve. Before a stage runs again, the core removes whatever an interrupted
  attempt left behind (decision 75). A killed attempt's last `docker run` or
  `kubectl create` can outlive it, though, and start a server after the
  resumed run has cleared and remade the stage directory. That server would
  share the stage's data path with the resumed run's. So each server's
  container or pod is named after the stage directory and the paths it
  mounts, and every attempt gives it the same name. Starting a server first
  removes whatever already has its name, so the late server and the resumed
  run's never run together (decision 187). Docker reserves the name before
  it has made the late container, so the Docker runtime keeps removing and
  retrying for up to a minute. A resumed run also removes any
  containers left under its generation when it ends.
- **Why a server stopped.** When a server stops while starting, or exits
  with an error status when stopped, the error quotes one line of its log:
  the first line that names an exception, such as Java's
  `IllegalStateException`, or else the last line. A wrapper script's last
  words, such as Elasticsearch's `died while starting up`, would hide the
  reason. A structured record in Elastic Common Schema, as Elasticsearch
  writes, is shortened to its message, error type and error message.

### Errors never show data values {#errors}

Engine error messages often quote the data that caused them. Those values
come from production, so Datadouble must not show them. Errors from engines
name the objects involved, but never data values (decisions 54 and 139).

- **Known message shapes.** Each engine adapter lists the message shapes its
  engine uses to report data values, such as PostgreSQL's
  `Key (email)=(…) already exists` or MySQL's
  `Duplicate entry '…' for key`. Those values show as `…`.
- **Unknown messages.** A quoted string after a word that names an object
  (`table "orders"`, `constraint 'pk_orders'`) is kept. Any other quoted
  string is hidden. So a message no adapter has classified stays safe.
- **Messages a user raised.** A trigger's `RAISE EXCEPTION`, MySQL's
  `SIGNAL`, SQL Server's `THROW` and Oracle's `RAISE_APPLICATION_ERROR` can
  put any value anywhere. So every quoted string in such a message is
  hidden.
- **MySQL error numbers.** MySQL lets a trigger raise any error number. So on
  MySQL, a message keeps names only when it is the server's own text for its
  number. The one exception is a statement in which no user code can run:
  transform's `UPDATE` for a table whose rules are all `null`, `faker`,
  `hash` or `format_preserving`, since triggers are set aside then. Its
  message keeps the names that kind words introduce, and still hides every
  other quoted string (decision 158).

#### Reading an engine error {#reading-errors}

An error code such as `[3105]` means nothing to most readers. So for the codes
they see most, the SQL engine adapters say what the code means. The message
then has four parts:

```text
an after_transform hook failed: [3105 ER_NON_DEFAULT_VALUE_FOR_GENERATED_COLUMN] The value specified for generated column 'full_name' in table 'users' is not allowed. (a statement gave a value to a generated column, which the server computes from other columns; an anonymization rule cannot name one, so anonymize the columns it is computed from)
```

- **What Datadouble was doing,** here running a hook. A transform error
  names the table and the columns whose rules ran in the failing `UPDATE`,
  as in `anonymizing shop.users with the rules for email, phone failed:`.
- **The code,** with the engine's symbolic name where it has one: MySQL's
  `ER_...` names and PostgreSQL's condition names, such as
  `[23505 unique_violation]`. SQL Server and Oracle have no such names, so
  their codes stand alone (`[2627]`, `ORA-00001`).
- **The engine's message,** with data values hidden as described above.
- **An explanation** in plain words, in parentheses at the end. For a
  message a user raised, it says so, since such a message's code is whatever
  the trigger or procedure chose. The explanations are fixed text in each
  adapter, so they never carry data.

A failed `mysql`, `mysqldump` or `sqlcmd` ends its summary with the
explanation of the last error code in its output, where the adapter knows
one. PostgreSQL's tools don't print the SQLSTATE, so their summaries carry
none.

Errors from the container runtime are the one exception. When a tool exits
with status 125, 126 or 127, its output is shown whole:

- `docker run` and `podman run` exit with 125 when they fail before the tool
  starts;
- 126 means the command could not be run, and 127 means it was not found.

That output comes from the container runtime and holds no data, so image
names stay visible:

```text
pg_dump exited with status 125: Unable to find image "postgres:18.7-trixie" locally; docker: Error response from daemon: ...
```

## The pieces {#pieces}

### Adapters {#adapters}

Everything that depends on one engine, one storage system or one CI/CD
system lives in an **adapter**: a plugin with a narrow interface. The core
holds only the general logic.

| Adapter type | Responsibility | Adapters |
|---|---|---|
| Engine (dump/load) | Introspect the catalog, open a consistent snapshot, extract, load, package | postgres, mysql, mssql, oracle, mongodb, redis, elasticsearch, opensearch, salesforce, files |
| Storage | Read and write immutable artifacts; a store that cannot list keys is read through the index `promote` writes | filesystem, s3, http (read-only, for `fetch`) |
| Replicate | Turn a staged image into copies (volumes or instances), and destroy them | filesystem, docker-volume, btrfs, k8s-pv |
| Announce | Let consumers know where copies can be accessed, as volumes or connection parameters; never writes data | k8s-secret, ci-outputs, vault, dotenv (a `k8s-pv` copy announces itself) |
| Container runtime | Start the containers engine software runs in ([described above](#container-runtimes)) | docker, kubernetes |
| CI/CD | Package, generate and bridge jobs for a CI/CD system; no pipeline logic | github-actions, gitlab, jenkins, argocd |

Adapters are discovered through standard Python plugin entry points, one
group per type (`datadouble.engines`, `datadouble.stores`,
`datadouble.replicators`, `datadouble.announcers`, `datadouble.runtimes` and
`datadouble.ci`). So any installed package can add an adapter.

An adapter checks its own settings, so only it knows what they mean. One
thing the core needs to know is which settings name paths that are not on
the machine running a job, because `ci init` mounts every other absolute path
into the job's container. An adapter declares those by wrapping its entry
point in `datadouble.settings.remote`, with each setting as a dotted key:

```python
@remote("nfs.path")
def pv_replicator(settings: Mapping[str, JsonValue]) -> Replicator:
    return PvReplicator(parse_settings(PvSettings, settings, "k8s-pv replicate"))
```

An engine's keys are inside the source, such as `connection.patterns`. See
[which settings become mounts](ci-cd.md#which-settings-become-mounts) and
decision 140.

Three concerns work the same way for every engine, so they live in the core
rather than in adapters:

- **Subsetting:** the planner that turns a subset spec into per-table
  extraction queries, and its Jailer `.jm` front end.
- **Anonymization:** the strategies that rewrite values column by column:
  faker, hash, null, format-preserving and expression (an engine-native
  language such as SQL). See [anonymization](anonymization.md).
- **Verification:** the checks run on a restored golden image: restore, row
  counts, references, PII scan and assertions.

An engine adapter declares its **capabilities**, and the planner adapts to
them. Capabilities include the formats the adapter produces, whether the
engine can evaluate nested selections (strategy A), whether it has an
expression language, how much of a version names a compatibility line,
whether it can give images accounts, build standalone images, or hold
several sources on one working server.

An engine adapter can also let `datadouble survey` profile its sources.
Its source sessions then have a `profile` method (the `Profiling`
protocol), which opens bounded, read-only queries for statistics, samples,
counts and reference checks. A profile can also give each column's label,
help text and allowed values, and whether it holds only values from that
list (the `Described` protocol), for engines that record them. The core
turns their results into evidence for writing a spec. PostgreSQL, MySQL and
Salesforce do this; for other engines, a survey fails saying it is not
supported (see [surveying a pipeline's source](using/survey.md) and
decisions 163, 343 and 344).

Where a mature tool already exists, an adapter wraps it rather than
reimplementing it. For most engines that tool is the native dump tool.
Salesforce has no tool that fits a subset of one consistent read, so its
adapter calls the org's own APIs (decision 111).

### Interfaces {#interfaces}

Every operation is a JSON request with a JSON response:

```json
{"command": "run", "stages": ["plan", "extract"], "spec": "prod.yml", "strict": {"data": "columns"}}
```

The CLI is a thin layer that builds those requests:

```
datadouble run plan,extract --spec prod.yml --strict data=columns
datadouble --dry-run run plan,extract --spec prod.yml   # print the request only
datadouble --json plan --spec prod.yml                  # the whole plan, as JSON
```

`--dry-run` and `--json` are global options, so they come before the
command.

Because the CLI only builds requests, every CLI command is also a JSON
request, with the same options and the same behavior.

### Repository layout {#repository-layout}

Everything lives in one repository. Each adapter is published as its own
package, so users install only the drivers they need:

```
datadouble/
  core/            # planner, manifest, JSON API, CLI → package "datadouble"
  adapters/
    postgres/      # → "datadouble-postgres", with its own dependencies
    mysql/
    mssql/
    oracle/
    mongodb/
    redis/
    elasticsearch/
    opensearch/
    salesforce/
    files/
    s3/            # store
    http/          # store, read-only
    btrfs/         # replicate
    docker/        # replicate and container runtime
    kubernetes/    # replicate, announce and container runtime
    vault/         # announce
  ci/
    github-actions/  # composite action, and the package that writes workflows
    gitlab/          # job template, and the package that writes jobs
    jenkins/         # shared library, and the package that writes Jenkinsfiles
    kubernetes/      # Argo CD adapter and Helm chart
  .claude-plugin/  # Claude Code marketplace and plugin manifests
  skills/          # agent skills, one directory per skill
  conformance/     # shared test suites (engine, CI/CD)
  evals/           # evaluations of the agent skills
  dev/             # container images and sample data per engine and CI system
  docs/
```

A user installs `datadouble` and then the adapter packages they need, such
as `datadouble-postgres`. Once the adapter interface is stable, adapters can
move to their own repositories without users noticing.

### Typing {#typing}

Datadouble is written in Python with strict static typing. CI enforces it
with `mypy --strict`, `pyright` in strict mode, and `ruff` with its
annotation rules. The aim is that no value is "stringly typed": a value's
type, not a string's contents, says what it is.

- **Parse at the boundary.** Specs, manifests and JSON requests are parsed
  once into typed, immutable models (Pydantic in strict mode). The same
  models generate the published JSON Schemas. Raw dicts never travel past
  the parser, except adapter settings, which each adapter parses itself.
- **Closed sets are enums.** Stage names, strict-mode levels, outcomes, copy
  kinds and replicate modes are `StrEnum`s, not string literals.
- **Identifiers have types.** Table names, column paths, generations and
  channel names are distinct types (`NewType` or small value classes), so
  one can't be passed where another is expected.
- **A table name is a namespace path plus a name.** The path lists the
  namespaces outermost first. Each engine's path has a fixed length, and the
  core matches spec names against it from the right, without knowing what
  each part means:

    | Engine | Path | Name |
    |---|---|---|
    | PostgreSQL | `(shop, public)` | `users` |
    | MySQL | `(shop,)` | `users` |
    | Salesforce | nothing | `Account` |

- **Adapter interfaces are typed `Protocol`s,** and every package ships
  `py.typed`, so third-party adapters are checked against them too.
- **Escape hatches are counted.** `Any`, `cast` and `# type: ignore` need a
  comment explaining why, and CI counts them.

### Credentials {#credentials}

Configuration refers to secrets indirectly, by environment variable
(`env: NAME`) or by file (`file: PATH`). The one exception is the passwords
in `package.accounts`, which may also be plain text, since copies hold no
personal data. Resolved secrets are never written to manifests, artifacts
or logs.
