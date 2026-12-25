# datadouble-mysql

The MySQL engine adapter for [Datadouble](https://datadouble.tightlinesoftware.com/).

It reads one consistent snapshot of one or more databases (`START TRANSACTION
WITH CONSISTENT SNAPSHOT`), writes the chosen rows as bulk-load files and the
schema with `mysqldump`, builds working databases as throwaway MySQL servers,
and packages golden images as a data directory (`physical`) or a `mysqldump`
script (`logical`). Servers, restores and `mysqldump` run in the official MySQL
image of exactly the source's version, through the spec's container runtime.

A physical image is the data directory of a fresh server loaded from the
anonymized dump, never the working server's own files, whose undo and redo
logs, doublewrite file and freed pages still hold replaced values. The fresh
server gets the working server's plugins and its `SET PERSIST` settings
(`mysqld-auto.cnf`); accounts, components and other `mysql` system tables
don't come along, and tables in a general tablespace get their own file. See [what a physical image holds](https://datadouble.tightlinesoftware.com/architecture/#what-a-physical-image-holds).

The adapter needs MySQL 8.0.13 or later, the first release that lists the
tables a view reads; reading an older server's catalog fails, naming its
version.

```yaml
sources:
  app:
    engine: mysql
    connection:
      url:                         # mysql://user:password@host:3306/database, by reference
        env: SHOP_MYSQL_URL
```

The URL's password can't hold a line break (`%0A` or `%0D`): `mysqldump`
reads it from an option file, one option a line, so the connection is
refused with an error that names the URL and never the password.

Error messages keep quoted object names only when the message is the
server's own text for its error number (`Duplicate entry '…' for key
'users.email'`). A trigger can `SIGNAL` with any number and text, so any
other message has every quoted string shown as `…`.

## Accounts

A physical image carries no account that logs in over the network, so a
server started on a copy with the official image accepts only local
connections. `package.accounts` adds some:

```yaml
package:
  accounts:
    - user: app                                    # privileges: all
      password: app-password
    - user: reporting
      password:
        env: REPORTING_PW
      privileges: read
```

Each becomes `'user'@'%'`. `all` grants `ALL ON *.*` with the grant option.
`read` grants `SELECT, SHOW VIEW` on each of the image's databases at
packaging time, not on `*.*`, so it can't read the `mysql` schema's password
hashes; it can still change its own password. An existing user of that name,
such as `root`, gets the password and exactly the declared privileges, and
`root@localhost` keeps logging in over the socket without one. MySQL rewrites
the passwords out of the statements it logs. The build logs in with each
account over TCP, and checks that a wrong password is refused, before storing
the image.

Names longer than 32 characters fail the plan, as do `datadouble-build` (the
build user) and `datadouble` (the user instance copies reset).

## Databases

The URL's database is the one read, unless `connection.databases` lists
others. Each table is named `database.table`, and a spec may leave the
database out wherever only one table fits (`orders` for `shop.orders`).

```yaml
sources:
  app:
    engine: mysql
    connection:
      url:                           # the database in it is optional with databases
        env: SHOP_MYSQL_URL
      databases: [shop, "billing_*"] # names or globs; ["*"] for every database
```

- **Choosing databases.** Each entry is a name or a glob. A name must exist
  and a glob must match at least one database the URL's user can see, so a
  typing mistake fails instead of quietly reading less. `["*"]` reads every
  database except MySQL's own (`mysql`, `information_schema`,
  `performance_schema`, `sys`), which cannot be named either. With a glob, a
  database created later is read too, and strict mode stops the build at its
  tables until they are locked.
- **One snapshot.** MySQL's consistent snapshot covers every InnoDB table on
  the server, so every database is read at the same point in time, and
  foreign keys, views, triggers and routines across databases are copied as
  they are. A foreign key into a database that is not read keeps its target,
  so the plan asks for a fallback, and the copies drop it. A view over a
  database that is not read could not be created in a copy, so it is left out,
  as a view over an excluded table is; the extract's `index.json` lists every
  view left out (`omitted_views`).
- **The copies hold every database,** under its own name, in one server:
  working databases, both image formats and every copy.
- **The default database.** Spec SQL that names no table (hooks and
  assertions) runs with a default database: the URL's, when it is read, or
  else the first database read in name order. `before_load` hooks run in it
  too: it is created, with the source's character set, before them. Copies
  announce it as their `database`. Qualify names in such SQL
  (`billing.invoices`) to reach the others. Seeds, `when` clauses and
  expression rules run against their own table, so unqualified column names
  in them need nothing.

## Several servers

A spec can read databases from several MySQL servers, one source per server,
into one image (see
[several sources](../../docs/architecture.md#several-sources)):

```yaml
sources:
  app:
    engine: mysql
    connection:
      url:
        env: APP_MYSQL_URL
      databases: [shop, billing]
  warehouse:
    engine: mysql
    connection:
      url:
        env: WAREHOUSE_MYSQL_URL
      databases: [warehouse]
```

- **Every database once.** A database name read from two servers fails the
  plan, naming it; the working server holds every source's databases under
  their own names, and loads each source's schema, then every source's rows,
  then every source's triggers.
- **One version line.** The servers must share a compatibility line, the
  major and minor version (`8.4`; 8.0 and 8.4 are separate lines); the working
  server runs the newest of their versions. Every source gives the same
  `image` and `server` settings, or none.
- **A snapshot per server.** Each server's consistent snapshot covers only
  its own databases, so the image is not one point in time; its manifest
  records each source's GTID set and when its snapshot was opened. A virtual
  reference between sources is read with strategy B, its keys through each
  server's own snapshot, and the plan lists it under `between_sources`.
- **The default database** for hooks and assertions is the first source's.

## Plugins

Plugins the data needs, storage engines and full-text parsers installed from
a library, are requirements named by their library, such as
`plugin mypluglib.so`. Other plugins (authentication, password policy,
audit, replication) change how a server behaves, not what it can load, and
are not. Before reading the source, a build lists the libraries in the
working image's plugin directory and fails with `requirement_unmet` if one
is missing; the version is the server's, so it is not compared. `load`
installs each plugin in the working server, and the data directory keeps it.
`package` installs the same plugins in the fresh server it builds a physical
image on, so copies of the image load them too. A plugin from
another distribution, such as Percona's MyRocks, needs that distribution's
image in `sources.<name>.image`.

## Anonymizing

`transform` runs each table's rules as one `UPDATE`, in
[chunks](https://datadouble.tightlinesoftware.com/anonymization/#large-tables)
of `transform.chunk_rows` rows when the table's primary key is a single
integer column that no rule changes. Every statement commits on its own, so
the undo log holds at most one chunk, or one table that is not split.
Temporary tables of replacements for value rules last across a table's chunks
and are dropped when it is done.

## Objects

The catalog lists the views, stored functions and procedures, triggers and
events of every database read, named `database.object`, all under the one
snapshot. A view's tables, views and functions come from
`information_schema.VIEW_TABLE_USAGE` and `VIEW_ROUTINE_USAGE`, and a
trigger's table from `information_schema.TRIGGERS`: those edges are exact,
and may cross databases. MySQL counts the tables that a view's stored
functions read as the view's own, so a view calling a function that reads
`rental` has an exact edge to `rental` though its text never names it, and
removing `rental` fails the plan naming the view. A view that reads a
database not read, directly, through other views or through the functions
it calls, is left out of the catalog as it is left out of the copies. MySQL records nothing else, so what routine, trigger and event
bodies use is parsed from their text, matching names in any database read
(an unqualified name means the object's own database first), and those
edges are marked inferred. Reading a routine's body needs the `SHOW_ROUTINE` privilege, or
owning the routine; without it the body reads as empty, so the routine's
fingerprint cannot change and its edges are missing.

The schema dump asks `mysqldump` for routines and events only when
`information_schema` shows the account some in the databases read. Dumping
events runs `SHOW EVENTS`, which needs the `EVENT` privilege, so a read-only
export account without it dumps no events rather than failing. What the
account can't see, the catalog and strict mode can't see either.

Every server Datadouble starts, for building and for serving a copy, runs
MySQL's default `sql_mode` without `NO_ZERO_DATE` and `NO_ZERO_IN_DATE`;
strict mode stays on. A source that allows zero dates can hold values
such as `0000-00-00`, and its copy must load, anonymize and serve them.

Tables need no objects in MySQL: it has no sequences or user-defined types,
and column defaults and generated columns cannot call stored functions. A
table's triggers depend on it, so package planning brings them, and the
routines they call, along with the table.

An object that `exclude` names is dropped from every group's database after
the schema loads. MySQL drops a routine, trigger, event or view whatever
still names it, and the plan has checked that nothing kept does.

A standalone group's database holds exactly its closure: the pulled-in
tables with the rows of the group's own extract, and none of the routines,
triggers, events and views the closure lacks. Foreign keys into a pulled-in
table without rows are dropped. MySQL does not check what a routine body
calls, so one the catalog only inferred is not stopped from being dropped;
the plan warns about those.

## Survey

`datadouble survey` profiles a MySQL source with read-only queries, each
limited by `max_execution_time`, in a session whose time zone is UTC. Row
and size estimates and the last write time come from `information_schema`,
read fresh from the storage engine (`information_schema_stats_expiry = 0`).
InnoDB keeps the last write time in memory only, so it is missing for a
table not written since the server started. MySQL has no page sampling, so
a sample reads the newest rows by a single-column primary key, or the first
rows of a table without one; estimates from such a sample lean towards
recent rows. Window counts and newest values are read only for columns
that lead a B-tree index. See
[surveying a pipeline's source](https://datadouble.tightlinesoftware.com/using/survey/).
