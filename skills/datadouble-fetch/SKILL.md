---
name: datadouble-fetch
description: Set up Datadouble's fetch job outside the privacy boundary - it brings newly promoted golden images from the export store into staging, checking signatures and hashes, and skips work when nothing is newer. Use when setting up non-production staging.
---

# The fetch job

Follow `../RULES.md` throughout. `fetch` runs outside the privacy
boundary, with read-only credentials for the export store alone.

## The spec's side of it

- `fetch.from`: the export store. `fetch.staging`: a directory on the
  non-production runner, kept between runs, holding the last `keep` images so
  `activate` can roll back.
- When production publishes the export store through a web server that
  non-production reaches only over HTTPS, `fetch.from` is the `http` store
  (`datadouble-http`): `{http: {url: ..., auth: ..., ca_bundle: ...}}`.
  Setting up that web server, its credentials and its address rule is
  `datadouble-export-gateway`.
    - It is read-only. Never put it in `store` or `promote.to`; `promote`
      still writes with `filesystem` or `s3` into the directory the server
      serves.
    - It finds each group's engine versions through the `index.json` that
      `promote` writes under each `<spec>/<group>/`, not through the
      server's directory listing. If `fetch` says there are no images, the
      index is missing: the export store was not filled by `promote`, so
      promote again rather than writing an index by hand.
    - `HTTP 403` usually means the web server cannot read the files
      `promote` wrote. The filesystem store's `mode` (`"0640"` by default)
      lets only `promote`'s user and group read them, and directories it
      creates get the mode plus search (`0750`); directories that already
      existed keep theirs. Put the server in that group, or set
      `mode: "0644"` on `promote.to`'s filesystem store. `HTTP 401` means
      wrong credentials; "certificate verification failed", a `ca_bundle`
      that does not trust the server.
    - `auth` is `basic: {username: ..., password: ...}` or `bearer: ...`,
      each a secret reference like `{env: EXPORT_TOKEN}`, never a value.
      `ca_bundle` is a file path for an internal CA.
- `trust`: the same signature settings `promote` uses.

## Generate it

```
datadouble ci init --system <s> --job fetch,provision,release,prune,activate \
    --spec <spec> --runner <non-production runner>
```

It runs every 15 minutes, which is cheap: it reads the channel and a small
image summary, and downloads only when there is something newer. A pool's
`provision` follows it. On runners whose Docker is not `docker` at
`/var/run/docker.sock`, add `--docker` and `--docker-socket`, as for build.

Sometimes `fetch` must run on a Docker host apart from the other jobs, such
as the one machine the export store's server accepts, while the rest run as
Kubernetes pods. Generate it alone with `--job fetch --agent docker`. If that
host mounts the spec's storage at another path, such as `/mnt/nfs/dd` for
the spec's `/srv/datadouble`, add `--host-path /srv/datadouble=/mnt/nfs/dd`.
The job then binds each path from the host's place while still seeing the
spec's paths, so the spec stays the same for every runner. Don't map paths
for a job that starts engines on the `docker` runtime (`provision`,
`release`): `ci init` refuses, since the engines bind the spec's paths from
the host as they are.

Tell the person which variables to define as secrets on this side only; they
must never be the source's or the production stores' credentials (rule 5).

## Engine versions

`fetch` takes the newest compatibility line in the export store unless
`fetch.engine_version` names one (`8.4`, not `8.4.13`). The line is the
working server's, so it moves when the source moves to a new line, or when
the spec's working `image` is of a newer line than the source. When it moves,
say so: consumers serving copies need a server of that line.

`fetch.format` defaults to `physical`, or to `logical` for an engine that
makes only logical images, such as Salesforce. Set it only to fetch logical
images of an engine that makes both.

With a `files` section, each group also has a files line (`files-1`) in the
same generation. `fetch` stages both or neither: it fails if their export
channels name different generations (a `promote` still copying; the next
run catches up) or if either fails its signature or hash check. The files
are always fetched physical, even with `fetch.format: logical`.
