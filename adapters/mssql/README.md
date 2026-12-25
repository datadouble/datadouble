# datadouble-mssql

The SQL Server engine adapter for [Datadouble](https://datadouble.tightlinesoftware.com/).

It reads one consistent snapshot of a database (snapshot isolation), scripts
the schema from the catalog views, writes the chosen rows as bulk-load files,
builds working databases as throwaway SQL Server instances, and packages golden
images as the database's data and log files (`physical`) or its schema and rows
(`logical`). Instances run in Microsoft's SQL Server image of the source's
version, through the spec's container runtime.

A physical image is a new database on a fresh instance, loaded from the
logical image and detached, never the working database's own files, whose
transaction log and freed pages still hold replaced values. See
[what a physical image holds](https://datadouble.tightlinesoftware.com/architecture/#what-a-physical-image-holds).

```yaml
sources:
  app:
    engine: mssql
    connection:
      url:                         # mssql://user:password@host:1433/database, by reference
        env: SHOP_MSSQL_URL
      accept_eula: true            # you accept the SQL Server licence for working databases
```

## Anonymizing

`transform` runs each table's rules as one `UPDATE`, in
[chunks](https://datadouble.tightlinesoftware.com/anonymization/#large-tables)
of `transform.chunk_rows` rows when the table's primary key is a single
integer column that no rule changes. Every statement commits on its own, so
the transaction log can be reused between chunks. Temporary tables of
replacements for value rules last across a table's chunks and are dropped when
it is done.

## Objects

The catalog lists views, procedures, functions, DML triggers and sequences
from `sys.objects`, and user-defined alias and table types from
`sys.types`. Dependencies come from `sys.sql_expression_dependencies`, which
SQL Server keeps for every module, and are exact. A name SQL Server could
not bind when the module was created (deferred name resolution) is matched
to a table or object of that schema and name, and that edge is marked
inferred; an exact edge to the same target wins. Three-part names in the
source's own database count.

Tables list what they need too: the functions and sequences their default
and check constraints and computed columns use, from the same view, and the
alias and table types of their columns. Package planning follows these
edges to work out what an image needs.

An object that `exclude` names is left out of every group's database: its
statement in the scripted schema is skipped. User-defined types are not
scripted as objects, so excluding one changes nothing in the copy.

A standalone group's database holds exactly its closure: the scripted
schema runs as for any group, with the pulled-in tables, the rows of the
group's own extract, and only the closure's sequences, modules and triggers,
in the same dependency order. Foreign keys into a pulled-in table without
rows are left out.

Reading the catalog needs SQL Server 2017 or later, and the `VIEW
DEFINITION` permission on the database (or on each schema): SQL Server's
metadata visibility shows a user only the objects it has some permission
on, and module text only with `VIEW DEFINITION`. Without it, an object
looks empty (its definition reads as nothing) or missing (strict mode
reports it removed), so grant it before locking.

## Requirements

The adapter reports none. The add-ons a SQL Server database could need in its
copies are CLR assemblies and Full-Text Search, which Microsoft's Linux image
leaves out, and the adapter refuses the tables that use them (columns of a CLR
type, full-text indexes) as not supported yet. Exclude those tables to build.
