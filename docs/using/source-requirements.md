# Extensions, plugins and modules

Most production databases use something beyond the bare server: a PostgreSQL
extension, a MySQL plugin, a Redis module, a search plugin. A golden image has
to include these too, or it won't work.

This page covers, in order:

1. what Datadouble counts as an add-on, engine by engine;
2. what Datadouble does with them during a build;
3. how to fix a build that fails with `requirement_unmet`;
4. two things to watch for afterwards: columns of an add-on's type, and
   add-ons that keep settings in tables.

## Why add-ons matter

Datadouble builds a golden image inside a **working database**: a throwaway
server it starts from the engine vendor's container image. It loads the
copied rows into that server, anonymizes them there, and packages the result.

So the working database must support everything the copied data uses.
If the source has a `geometry` column from PostGIS, the working server needs
PostGIS too. And it needs the version the source runs, since a different
version can store or behave differently.

Datadouble calls the add-ons a source uses its **requirements**. The rule is:
the image the working database runs must have every requirement the source
uses, at the version the source runs.

## What counts as a requirement

Each engine has its own kind of add-on. This table shows what Datadouble
records for each engine, and how it lists what the working image has:

| Engine | Requirements | Listed in the working image by |
|---|---|---|
| PostgreSQL | Extensions, at the source's version | `pg_available_extension_versions` |
| MySQL | Storage engine and full-text parser plugins, by library | The plugin directory |
| Redis | Modules, at the source's version | `MODULE LIST` on a server that loads the image's modules |
| Elasticsearch, OpenSearch | Plugins, at the source's version | `elasticsearch-plugin list` or `opensearch-plugin list` |
| Oracle | Options: the index types of domain indexes, such as Oracle Text's `CTXSYS.CONTEXT` | `DBA_INDEXTYPES` |
| Salesforce | Installed packages, by namespace, at the installed version | Not checked: copies are local databases that need none |
| SQL Server, MongoDB | None: nothing they copy needs an add-on | |

Three engines work differently:

- **SQL Server** doesn't copy tables that would need an add-on, such as
  tables with CLR types or full-text indexes. Extract refuses them and names
  each one, and you exclude them from the spec.
- **MongoDB** servers load no add-ons, so MongoDB has no requirements.
- **Salesforce** copies hold a package's objects and fields as ordinary
  tables and columns. So Datadouble records the installed packages in the
  lock, where strict mode notices one installed, removed or upgraded. But the
  build does not check them.

Each adapter's README documents what it reports, and which images provide common
add-ons.

## What Datadouble does

Datadouble tracks requirements the same way it tracks tables:

1. **`datadouble lock` records them.** The catalog lock lists each
   requirement with its version, next to the tables.
2. **Strict mode watches them.** Suppose someone installs, removes or upgrades
   an extension on the source. The next build stops until you check the image
   and re-lock, just as it would for a new table.
3. **The build checks the image before reading the source.** If the working
   image lacks a requirement, the build fails at once with
   `requirement_unmet`. The error names each missing requirement, and the
   build stops before it opens the snapshot.
4. **The copies run the source's versions.** A source on `hstore` 1.4 gets
   `hstore` 1.4 in its copies, even if the image's default is newer.

## When a build fails with `requirement_unmet`

A failed check looks like this:

```json
{
  "outcome": "failure",
  "error": "requirement_unmet",
  "message": "the working image lacks 1 requirement(s) of the sources; name an image that has them in sources.<name>.image, or leave them out with exclude.requirements",
  "details": [
    {"location": "sources.app.image", "problem": "extension postgis is not in the working image"}
  ]
}
```

Each entry in `details` names one missing requirement. Its `location` is
`sources.<name>.image` for the source that uses it, such as
`sources.app.image`.

Two settings fix it: an image that has the requirement, or leaving the
requirement out. A third, server settings, goes with the image for add-ons
that must load when the server starts. Work through them in this order.

### 1. Use an image that has it

Set `sources.<name>.image` to an image built on the source's server release
with the add-on installed, such as `postgis/postgis:18-3.6`. The adapter's
README lists images for common add-ons.

If your source runs a release that no public image matches, build your own
image from the vendor's.

### 2. Set the server settings it needs

Some add-ons must be loaded when the server starts. For PostgreSQL, list them
in `sources.<name>.server.shared_preload_libraries`. The check asks only
whether the image has the add-on, so these settings don't clear
`requirement_unmet` on their own.

### 3. Leave it out, if your copies don't need it

`exclude.requirements` names requirements to leave out of the copies. The
usual case is a managed service's own extensions, such as `aws_s3` on Amazon
RDS, which mean nothing outside that service. Another is a procedural
language that only the database's operators use, such as PL/Python for
monitoring functions.

Three rules apply:

- Datadouble never leaves a requirement out on its own. You have to name it.
  An entry is a pattern, so `aws_*` names both RDS extensions.
- Anything that uses an excluded requirement must be excluded too. Datadouble
  doesn't leave it out for you.
- An entry that matches no requirement is not an error, so check the name. A
  misspelt entry leaves the requirement in, and the build fails with
  `requirement_unmet` as before.

For PostgreSQL, the plan finds the objects that use an excluded extension and
fails, naming each one with the entry to add:

```
function shop.public.get_load_average() uses extension plpython3u, which
exclude leaves out, so copies cannot have it; exclude it too, with
'shop.public.get_load_average()' or a pattern that matches it under
`exclude.functions`
```

Add the entry, or one pattern for all of them:

```yaml
exclude:
  requirements: [plpython3u]
  functions: ["get_load_*"]
```

A table is different. For a column of an excluded extension's type, exclude
the column's table under `exclude.tables`. The plan doesn't check this, so a
table you miss fails at `load`, and the error names the table.

### All three together

This spec uses an image with PostGIS, preloads `pg_stat_statements`, and
leaves out the Amazon RDS extensions:

```yaml
sources:
  app:
    engine: postgres
    connection:
      dsn:
        env: SHOP_DSN
    image: postgis/postgis:18-3.6
    server:
      shared_preload_libraries: [pg_stat_statements]
exclude:
  requirements: [aws_s3, aws_commons]
```

After changing any of these, re-lock with `datadouble lock` if the source
changed. Then run `datadouble plan` to check the spec.

### With several sources

A spec can have several sources, but one working server holds them all. So
that one server must provide every source's requirements, and the sources
must agree about them:

- A requirement two sources use must be at the same version in both. If the
  versions differ, the plan fails and names both sources.
- An `exclude.requirements` entry leaves a requirement out of every source
  that uses it.

## Anonymizing columns of an add-on's type

Some columns have a type that comes from an add-on. Examples are PostGIS
`geometry`, pgvector `vector`, `hstore`, and a RedisJSON document. Datadouble
gives these columns the kind `other`.

Strict mode makes you decide what to do with such a column, like any other.
But built-in strategies such as `faker` don't apply to it. Your choices are:

- `null`, if the column allows nulls;
- `expression`;
- an `after_transform` hook;
- keeping it as it is, if it holds no personal data.

## Configuration tables {#configuration-tables}

Some PostgreSQL extensions keep their own settings in tables. For example,
`pg_cron` keeps its jobs in `cron.job`. An extension marks such a table with
`pg_extension_config_dump`, which lists it in `pg_extension.extconfig`.

Datadouble leaves out the other tables an extension owns, but it catalogs
configuration tables like any other table. So a copy of a database that
relies on scheduled jobs can have them:

- **Rules apply as to any table.** Seeds can select a configuration table's
  rows, `unselected` and `structure_only` decide what happens to it when
  nothing selects it, and `anonymize` rules apply to its columns.
- **Only the rows the extension did not insert are copied.** An extension
  can give a condition (`extcondition`) that keeps out the rows it inserts
  itself, such as PostGIS's standard spatial reference systems in
  `spatial_ref_sys`. Datadouble reads the table through that condition. The
  working database's `CREATE EXTENSION` puts the extension's own rows back.
- **The extension makes the table.** `load` creates the extension first and
  then copies the rows into the table it made. An excluded configuration
  table, or one in another image group, keeps only the extension's own
  rows, since only dropping the extension removes the table.
- **The sequences behind it move past the rows.** A sequence the
  extension also lists, such as `cron.jobid_seq`, is set past the largest
  value its column holds, so a job scheduled in a copy gets a new number.
- **Installing or dropping such an extension changes the catalog.** Its
  configuration tables join the lock or leave it like any other table, so
  strict mode reports them. Re-lock after reviewing them.
- **Excluding the extension means excluding its tables.** A working database
  without the extension has no such tables. So when you list the extension
  in `exclude.requirements`, add its configuration tables to `exclude.tables`,
  or the plan fails and names them. The catalog records which extension makes
  each one.

The rows can be sensitive. `cron.job.command` holds arbitrary SQL, which can
carry credentials, and its `database` and `username` columns name the
source's own database and roles. Anonymize or rewrite them as you would any
sensitive column.

The jobs also run. A copy whose server preloads `pg_cron` runs every active
job it holds, against the copy. Turn them off unless the copies should run
them, for example:

```yaml
anonymize:
  cron.job:
    command:
      expression: "'SELECT 1'"
    username:
      expression: "'app'"
    active:
      expression: "false"
```

Two more things to check with `pg_cron`:

- `cron.job` has a row-level security policy that shows each role only its
  own jobs. A source role that is neither a superuser nor `BYPASSRLS` reads
  only its own jobs, and nothing reports the rest as missing.
- Since version 1.3, `pg_cron` also lists `cron.job_run_details`, its run
  history, as configuration. It can be large and holds the output of past
  jobs. Leave it to `unselected`, or exclude it.

Only PostgreSQL marks an add-on's tables as configuration this way. None of
the other engines Datadouble supports has an equivalent, so their add-ons'
tables are not copied.
