# Files

Many applications keep files beside their database. A customer's row names an
avatar, an order names an uploaded invoice, a ticket names its attachments.
A copy of the rows without those files has broken images and downloads that
fail. Copying the whole upload tree instead brings every customer's files, far
more than the subset needs, and every one of them is personal data that no
anonymization rule has touched.

A spec's `files` section solves this. It copies the files that belong to the
rows in the subset, cleans the copies, and checks them for personal data
before they are packaged. Datadouble treats the tree as a second source,
built by the `files` engine adapter (the `datadouble-files` package) in the
same run and the same generation as the database (decision 97).

This page starts with a complete example. It then covers how Datadouble sees
a tree, how a spec chooses files, how the copies are cleaned and checked, why
the copy is not consistent and what the spec must say about that, how the
files are packaged, and what the `files` section can't do yet. The
[spec reference](using/spec-reference.md#files) documents every field.

## An example {#example}

The online shop from [subsetting](subsetting.md) keeps its uploads under
`/srv/uploads`. Each customer has an avatar, and the documents they upload
sit in a directory named after their ID:

```
/srv/uploads/
    avatars/1.jpg
    avatars/2.jpg
    documents/1/lease.pdf
    documents/1/render.log
    documents/2/lease.pdf
    tmp/upload.part
    cache/...
```

A table `customer_documents` records each upload, with the columns
`customer_id` and `file_name`. Its rows reference `customers`. This spec
copies recent customers, their document rows, and the files those rows name:

```yaml
name: shop
sources:
  app:
    engine: postgres
    connection:
      dsn:
        env: SHOP_DSN
runtime:
  docker:
    network: shop
subset:
  seeds:
    customers: "created_at >= :as_of - interval '10 days'"
  follow:
    down:
      - customers -> customer_documents
files:
  connection:
    root: /srv/uploads
    accept_inconsistent: true
  select:
    avatars: -mtime -30
    documents: -false
  exclude:
    - tmp
    - cache
  paths_from:
    table: customer_documents
    path: documents/{customer_id}/{file_name}
  cleanup:
    - find . -name '*.log' -delete
    - exiftool -all= -overwrite_original -r ./avatars
  image: vendor/exiftool:13
store:
  - filesystem:
      path: /srv/datadouble/images
```

When this spec runs, the database's extract reads the chosen
`customer_documents` rows and builds a path from each one, such as
`documents/1/lease.pdf`. The files build then copies those documents, plus
every avatar changed in the last 30 days. It leaves out `tmp` and `cache`. In
each copy, the cleanup commands delete log files and strip the avatars'
photo metadata. Verification then scans every copied file for personal data,
and the files are stored as an image of their own, beside the database's.

## The tree as tables {#tree-as-tables}

Datadouble's planner works with tables and rows, so the `files` adapter
presents the tree that way. Each top-level directory under `connection.root`
is a table in the namespace `files`: `avatars` is `files.avatars`. Its rows are
the regular files anywhere below it, each keyed by `path`, its path from the
root (`documents/1/lease.pdf`). Each row also has `size` and `content`
columns, which the [PII scan](#pii-scan) reads.

Two rules follow from this:

- The root may hold only directories. A file directly in the root belongs to
  no table, so the plan fails.
- Only regular files are rows. Symbolic links are never followed or copied,
  so nothing outside the tree is read.

Every top-level directory must be either selected or excluded. A directory
that appears after the spec was written fails the plan, with a message such
as `files.cache is neither selected nor excluded`. So a new upload directory
is never copied without anyone looking at it, and never left out without
anyone noticing. This takes the place of
[strict mode](excludes-and-strict-mode.md#strict-mode) for files: the files
build uses no catalog lock, and strict mode is otherwise off. If the
top-level directories change between the plan and the extract, the extract
fails and asks for a new plan.

## Choosing files {#choosing-files}

Two settings decide which files are copied. `select` chooses files by their
own properties, such as age or name. `paths_from` chooses the files that the
database rows in the subset name. A directory's copy holds the files either
one chooses.

### `select` {#select}

`select` gives each top-level directory a list of GNU `find` tests. They
work like the seeds in [subsetting](subsetting.md#declare-starting-filters-derive-the-rest),
written in `find`'s language instead of SQL:

| Tests | Chooses |
|---|---|
| `-mtime -30` | Files modified in the last 30 days |
| `-name '*.pdf' -mtime -7` | PDF files modified in the last 7 days |
| `-true` | Every file |
| `-false` | None of the directory's files, so only the files `paths_from` names are copied |

Datadouble runs `find` on the directory with the tests in parentheses,
followed by `-type f`, so only regular files are ever chosen. The word
`:as_of` stands for the run's anchor time, as it does in seeds:
`-newermt :as_of`.

Tests that act on files (`-exec`, `-delete`), print (`-print`, `-ls`,
`-fprint`) or follow symbolic links (`-follow`) are refused. Changing files
is the job of [cleanup](#cleanup).

The tests need GNU find. Datadouble runs the `find` on its `PATH`, or the
program the `DATADOUBLE_FIND` environment variable names. On macOS, where
`find` is BSD's, set `DATADOUBLE_FIND` to GNU find's path (`gfind` from
Homebrew's `findutils`). The `datadouble-files` [agent skill](using/agent-skills.md)
explains a `select` expression in plain words and tries it on a sample
directory before writing it into a spec.

### `paths_from` {#paths-from}

Most uploaded files belong to a row. A customer's documents should be copied
when the customer is, and not otherwise. `paths_from` ties files to the
subset: it names a table, and a template that builds a path from each chosen
row's columns.

```yaml
paths_from:
  table: customer_documents
  path: documents/{customer_id}/{file_name}
```

Each `{column}` is replaced by that column's value. The result is a path
relative to the tree's root, and its first part names the top-level
directory the file is in.

Rows rarely hold a bare path. When they hold a URL or a key with a prefix,
add `match`, a regular expression applied to the built value. Its first group
is the path:

```yaml
paths_from:
  table: customer_documents
  path: '{url}'
  match: '^https://cdn[.]example[.]com/uploads/([^?]+)'
```

When one column already holds the path, `paths_from` can name it directly:
`paths_from: customer_documents.path` is short for a template of just that
column.

The database's extract reads these values for the chosen rows, inside the
database's snapshot, and the files build copies the files they name. The plan
checks that the table exists and is not excluded, that every placeholder
names one of its columns, and that `match` compiles and has a group. At run
time, some values name no file to copy:

- A row with a null in any column the template uses names no file.
- A value that `match` does not match names no file. The run counts these
  and warns with the count, since a count above zero usually means the
  pattern is wrong.
- A path that leaves the tree (`..`), names a missing file or a symbolic
  link, or falls in an excluded directory is skipped without a warning. A
  leading `/` is ignored.

## Cleaning files {#cleanup}

Anonymization rules rewrite columns, and a file has no columns a rule could
rewrite, so files take no column rules. They are cleaned with shell commands
instead, listed under `cleanup`:

```yaml
cleanup:
  - find . -name '*.log' -delete
  - exiftool -all= -overwrite_original -r ./avatars
image: vendor/exiftool:13
```

The commands are the files build's `after_transform`
[hooks](anonymization.md#hooks). In the `transform` stage, each image group's
working copy is copied again, and each command runs with `sh` in the root of
that copy, inside a container. The container runs `image`, or a pinned Debian
image when the spec names none. The plain Debian image has no tools such as
exiftool, so name an image that has what the commands use. The extract and
the loaded working copy are never changed, so an interrupted transform can
start again from them.

A command that exits with an error fails `transform`. The error gives only the
command's number and its exit status, because a command's output can name
files, and file names can hold personal data.

## The files PII scan {#pii-scan}

A cleanup command says what it means to remove, which is not proof that
nothing personal is left. So `verify` scans every files image, whatever the
cleanup did. For each file, the scan reads:

- its path;
- every run of six or more printable ASCII characters in its bytes, stored
  one byte each or as UTF-16. This finds personal data in text files, in the
  metadata that binary files carry, such as a photo's EXIF fields, and in
  formats that store text as UTF-16, such as older Word documents.

Many document formats are zip archives: Office documents (`.docx`, `.xlsx`,
`.pptx`), OpenDocument files and others. Their text is compressed, so their
bytes hold none of it. The scan opens zip and tar archives and reads each
member's name and its text in the same way. A zip archive that follows
other data, as in a self-extracting archive, is opened too. The scan opens
archives inside archives, up to three archives deep counting the file
itself.

An XML or HTML document, such as the parts inside an Office document, is
read with its tags removed. Word processors split text across elements,
sometimes in the middle of a word, so this reads an email address split
that way whole. The end of a paragraph, a table cell or a line ends a run
of text, so a run is about one paragraph. Each attribute value, such as a
link's target, is a run of its own.

Some files hold text the scan can't reach:

- compressed formats it doesn't open: gzip, bzip2, xz, zstd, lz4,
  `compress`, 7z and RAR;
- PDFs with filtered streams, which is most PDFs, since the text of their
  pages is compressed;
- PNG images with compressed text chunks;
- archive members that are encrypted, corrupt, compressed in a way Python
  can't read, or larger than 16 MB;
- archives more than three deep, and a file whose archives unpack to more
  than 256 MB in all.

The scan still reads such a file's bytes, which finds personal data in its
metadata. Then it reports the file as one the scan can't read, with a
warning such as `files.documents.content: 2 value(s) in a format the scan
cannot read`. The count is of files. The image still passes, as it does for
a database value too long to scan, so read the warning. Clean those files
with a cleanup command that removes or converts them, or exclude their
directory.

The scan recognizes these formats by their first bytes. A format it doesn't
recognize is read as bytes, with no warning, as [limits](#limits) lists.

It looks for the same kinds of personal data as the database's scan
(see [values kept on purpose](anonymization.md#values-kept-on-purpose)), and
reports counts per directory and kind, never the values. A document that
still holds a real email address fails the image with a check named
`files.documents.content`.

A file can keep a value on purpose, such as the company's own support
address in a template. The spec's `verify.pii_scan.allow` excuses it, as it
does for a column (see [values kept on purpose](anonymization.md#values-kept-on-purpose)).
A key under `files.` applies to the files, and is named as the report names
the check:

```yaml
verify:
  pii_scan:
    allow:
      files.documents.content:
        email: ["%support@example.com%"]
```

For `content`, a pattern matches a whole run of text, not a single value. A
run can be a whole line or more, so the pattern needs `%` at both ends. It
excuses its kinds anywhere in a run it matches, so the entry above also
excuses any other email in the same run. Keep allowed runs short, and prefer
an entry for one kind, as above.

The spec's `verify.assertions` can check the files too. An assertion with
`files: true` holds GNU `find` tests instead of a query, and fails if they
choose any file anywhere in the tree:

```yaml
verify:
  assertions:
    - name: no logs left
      files: true
      sql: -name '*.log'
```

Assertions run on the stored image, after the build, so `:as_of` has no
value in them and is refused. Write the time itself, as in `-newermt
2026-01-01`. Find tests that GNU find rejects also fail only then, so try
them on a sample directory first.

The other assertions, and allow keys outside `files.`, apply to the
database's images only. In a spec with `files`, every key that starts with
`files.`, in any case, goes to the files build. So a database table in a
namespace named `files` can't be given an allow entry.

The files image and the database's image are verified and stored separately.
If the files image fails, the database's image of the same group can still
pass and be stored, and the run reports the failure.

## Consistency {#consistency}

A database's extract reads every row under one snapshot, so the rows agree
with each other. A file tree has no transactions. A consistent copy would need
a filesystem snapshot (btrfs, ZFS or LVM), and Datadouble does not take one.
So the files build copies each file as it is when it reads it, after the
database's extract has finished. In between, the application keeps running:

- a file can change while it is copied;
- a file a chosen row names can be deleted before it is copied, and is then
  skipped;
- a file can be replaced, so its copy is newer than the row that names it.

The extract refuses to copy a tree on these terms unless the spec says it
accepts them:

```yaml
files:
  connection:
    root: /srv/uploads
    accept_inconsistent: true
```

Without `accept_inconsistent: true`, every run with `files` fails at the
files extract. The setting makes the spec's author decide, in the spec, that
an inconsistent copy is good enough. Each files image's build manifest
records the choice: its source's `snapshot` reads `none: each file as it was
when copied`.

## Images {#images}

The files build shares the spec's generation, image groups, stores and
signing. Its image groups are the spec's `images`, and their `include`
patterns match top-level directory names, as they match tables (see
[several images from one build](architecture.md#several-images-from-one-build)).
With the default single group `all`, every directory is in it. A directory
that no group includes is extracted but packaged nowhere, and the plan warns
about it.

Each group gets one files image beside its database image. A files image is
the cleaned tree itself, so it is always a physical image. `package.formats`
and the `--format` option choose the database's formats only, so a spec that
asks for logical images gets logical database images and physical files
images. A files image's engine is `files`, and its
[compatibility line](ci-cd.md#compatibility-lines) is `1`, the version of
the tree's layout. So the shop's image line is `shop/all/files-1`,
and an archive is stored as `shop/all/files-1/<directory>/physical.tar.gz`,
where the directory is named for the build's start and the layout's version,
such as `20261204T151100Z-1`. A spec's [`layout`](ci-cd.md#layout) names the
files line's generations too: there `%{engine}` is `files` and `%{version}`
and `%{line}` are `1`. `promote --generation` and `activate` still look a
directory's name up on the database's line.
The database's groups are built first, then the files' groups. From `promote`
on, a group's two images travel together: `promote` copies both, `fetch`
stages both and `activate` moves both. Each copy that `replicate` makes is
the database plus its files, in a volume or directory named
`<copy id>-files`, and `announce` gives its location with a `files_` prefix,
such as `DATADOUBLE_FILES_PATH` in a dotenv file (see
[decision 149](decisions.md#decision-149)).

`ci init` mounts `connection.root` into the build job, like any absolute path
in a source's connection (see
[which settings become mounts](ci-cd.md#which-settings-become-mounts)). The
other settings are relative to the tree, or run in the cleanup image.

## Limits {#limits}

- The spec has one `paths_from`, which reads one table.
- The scan reports the files it can't read, such as most PDFs, but does
  not fail the image for them.
- Some formats hide text from the scan without a warning, because it
  doesn't recognize them: compressed data with no header of its own, such
  as a zlib stream, formats built on compression the scan doesn't know,
  such as Apple iWork documents, and other programs' containers, such as
  the OLE objects an Office document can embed.
- Letters outside ASCII end a run of text, so the scan never sees a value
  that holds one whole.
- There is no consistent copy, as [consistency](#consistency) explains.
