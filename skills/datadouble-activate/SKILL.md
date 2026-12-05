---
name: datadouble-activate
description: Roll Datadouble's staging back to an earlier golden image, so new copies come from it, and set up the manual job that does it. Use when a new image turns out to be bad, or someone asks how to roll back.
---

# The activate job

Follow `../RULES.md` throughout. `activate` runs outside the production
boundary, by hand.

## Rolling back

It points the staging channel at a generation still in staging (`fetch`
keeps the last `keep`); new copies then come from it, and pool copies of
other generations are replaced as `provision` runs. A later `fetch` does not
undo it: only a newer promoted image moves the channel on (decision 59).
With `files`, it moves the database's and the files' channels together, and
refuses a generation that is not staged on both.

Name the generation by its ID or by its directory's name in staging, such as
`20261204T151100Z-8.4.11`: by default the build's start in UTC and the server
version that built it. A spec's `layout` section can name directories
differently, such as `shop-qa-20261205T190134Z-8.4.11`; the name recorded in
each generation's summary is the one to use, even if the spec's `layout` has
changed since. Each image line in staging holds one directory per generation,
so `ls` on the line shows what can be activated. With `files`, use the
database line's directory name (or the ID): the files line's directory
usually differs, as it carries the files layout's version.

- GitHub Actions: run the workflow with the `generation` input.
- GitLab CI: run a pipeline with `DATADOUBLE_JOB` and `DATADOUBLE_GENERATION`.
- Jenkins: build the job with the `GENERATION` parameter.
- Argo CD: set `generation` in the Application's values, then create a job
  from its CronJob.

Generate it with the other non-production jobs (`datadouble-fetch`).
