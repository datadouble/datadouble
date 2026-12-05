---
name: datadouble-prune
description: Set up retention for Datadouble's golden images in the build store, the export store, staging and the build's work directory - keep the last N generations and anything recent, never what a channel points to. Use when stores grow, or to see what pruning would remove.
---

# The prune job

Follow `../RULES.md` throughout. `prune` runs on both sides: the build and
export stores and the work directory in production, staging outside it.

## Retention

The spec's `prune` section: keep the last generations and anything younger
than a number of days, and, by compatibility line (`8.4` for MySQL, `17` for
PostgreSQL), the most recent lines' images only. An image a channel points to is never removed. Pruning the
export stores also rewrites each group's `index.json` to match what is left
(or removes it when nothing is), so the lines a `fetch` through
the `http` store finds stay current. `--target export`
prunes the stores in `promote.to`, the ones `promote` writes; the read-only
`http` store in `fetch.from` is never pruned.

With `keep_older_servers: false`, each line also loses every generation an
older server built than built its newest generation (versions compare by
number, so 8.4.9 is older than 8.4.13), even inside `keep` and `keep_days`.
The newest generation by build time is the reference, so a downgraded server
never loses the newest image, and a channel's target still stays. Suggest it
when someone patches the source's server and wants the old builds gone at
once. It works inside a line; `keep_versions` still decides which whole lines
keep anything. It applies to `--target staging` too, but not to `fetch`'s
own trimming by `fetch.keep`. The dry run lists each generation as
`<spec>/<group>/<engine>-<line>/<directory> (<generation ID>)`, and each work
directory as `<spec>/<generation ID>`. The directory is named for the build's
start and server version unless the spec's `layout` names it otherwise, so
match generations to channels by the ID in parentheses. Each generation's
directory and file names come from its own summary, never from the current
spec's `layout`, so changing the layout doesn't stop `prune` from finding and
removing generations named the old way.

In staging, an engine line older than `keep_versions` also loses its
unclaimed pool copies, and their announcements are withdrawn as `release`
would. So the staging prune job needs the same rights to the announce
targets (Secrets, vault paths) as `release`. If it fails naming
announcements left behind, the copies and images are already gone: tell the
person to remove those announcements by hand.

## The work directory

Every build leaves its generation's directory in the work directory, with
each stage's output and raw source data. `prune --target work --work <dir>`
keeps the newest `keep` generation directories and any started within
`keep_days`, failed ones included, so a failed build can still be resumed.
It never touches a generation a run is using (its lock is held, or its
heartbeat is under an hour old), or anything that isn't a generation
directory. The work volume must support file locks. On NFS mounted with
`nolock` or `local_lock`, locks stay on one machine, so only the heartbeat
keeps a `prune` on another node away from a running build; suggest mounting
with shared locks. If `prune` fails saying the filesystem has no lock
support, it removed nothing: have the person remount the volume with
locking. `ci init` adds it to the production prune job when given `--work`. It must run as the user the build runs as, since the
build's files are that user's; the generated jobs already do. If it fails
naming a file it could not remove, it has removed the rest: have the person
check who owns that file.

## See before it removes

```
datadouble prune --spec <spec> --target <store|export|staging|work> --dry-run
```

reports what would go and the space recovered. Show the person that before
the first scheduled run. The generated job also takes a dry-run switch
(`dry-run` in GitHub, `DATADOUBLE_DRY_RUN` in GitLab, `DRY_RUN` in Jenkins,
`dryRun` in Argo CD values).

`ci init` generates it with either side's jobs; alone, it needs `--side`.
