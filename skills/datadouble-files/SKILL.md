---
name: datadouble-files
description: Set up a Datadouble spec's files section, which copies file trees (uploads, attachments) alongside a database - choosing files with find tests, following the paths the copied rows name, and cleanup commands. Use when someone needs files copied with their data, or asks what a find expression selects.
---

# File trees

Follow `../RULES.md` throughout.

A spec's `files` section treats each top-level directory under
`connection.root` as a table of files keyed by path (decision 97):

- `select` gives a directory GNU `find` tests (`-mtime -30`, `-name '*.pdf'`),
  or `-false` to take only the files rows name.
- `paths_from` follows the database subset: a template over a table's columns
  (`documents/{customer_id}/{file_name}`), with an optional `match` pattern
  whose first group is the path, for values such as URLs.
- `exclude` names directories to leave out; every other directory must be
  selected, or the plan fails.
- `cleanup` commands run on the copy only, in `image` (for example exiftool
  to strip photo metadata). The PII scan still reads every file afterwards.
- The scan reads text as bytes and UTF-16, and opens zip and tar archives
  (Office, OpenDocument), three deep. XML and HTML are read with tags
  removed, one paragraph per run. Files it recognizes but can't read (gzip,
  bzip2, xz, zstd, lz4, 7z, RAR, most PDFs, PNG compressed text, encrypted,
  corrupt or oversized members) only warn: `value(s) in a format the scan
  cannot read`, counting files. Tell the person which directory warns, and
  suggest a cleanup command that removes or converts those files, or
  excluding the directory. Formats it doesn't recognize (raw zlib, iWork,
  OLE objects) pass with no warning; ask what file types
  the directory holds.
- `verify` applies to the files too. Allow keys under `files.` name the
  report's checks (`files.documents.content`). For `content` a pattern
  matches a whole run of text, so it needs `%` at both ends and excuses its
  kinds anywhere in that run; use per-kind entries. An assertion with
  `files: true` holds find tests in `sql` (`-name '*.log'`) and fails on any
  file they choose; it runs after the build, refuses `:as_of`, and fails
  only then on tests find rejects, so try them on a sample first. Other
  assertions and allow keys apply to the database.
- A copy of a live tree is inconsistent unless it is snapshotted; the spec
  must say `accept_inconsistent: true`.
- A files image is always physical. `package.formats` and `--format` choose
  only the database's formats, so `formats: [logical]` still gives physical
  files images.
- The files travel with the database from `promote` on: `fetch` stages
  both, and every copy is the database plus a files volume, announced with
  a `files_` prefix (`DATADOUBLE_FILES_PATH`). See `datadouble-provision`.

## Explain, then try

For each `select` expression, say in plain words what it chooses before
writing it ("files changed in the last 30 days, except logs"). Then try it
against a sample directory the person names, with the same GNU find the
image uses: `find <sample>/<directory> -type f <tests> -print`. Show what it
picked, and only then write it into the spec. Expressions that act on files
(`-delete`, `-exec`) are refused; they belong in `cleanup`.
