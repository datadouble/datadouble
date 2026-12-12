---
name: datadouble-pipeline
description: Set up a whole Datadouble pipeline in a team's repositories, from the survey and the spec to the jobs on both sides of the privacy boundary (build, promote and lock inside it; fetch, provision, release, prune and activate outside), try a changed spec under a temporary name, and clean up what a trial leaves. Use when someone wants Datadouble set up end to end, asks where to start, or wants to test a spec change before it merges.
---

# A whole Datadouble pipeline

Follow `../RULES.md` throughout. This skill runs the others in pipeline
order; each also works alone.

## Ask everything up front

Inspect first (rule 3), then ask in one round for what is missing:

- The sources: the engine, and for each server the environment variable its
  connection reads; `ci init` gives the build job every one of them.
- The CI/CD system on each side of the boundary (they can differ): GitHub
  Actions, GitLab CI, Jenkins or Argo CD.
- The runner (label, tags, agent label or namespace) inside the privacy
  boundary, and the one outside it. For Jenkins, whether its agents have
  Docker or are Kubernetes pods (`--agent kubernetes`): then each side's
  runner is its own namespace (never shared, ideally a separate cluster) and
  `--cloud` the plugin's cloud; jobs that start engines need the spec's
  `kubernetes` runtime on the claim `datadouble`, every path the jobs mount
  under its `mount`, and RBAC for engine pods. Ask whether the team may
  create service accounts and RBAC in each namespace; if an administrator
  manages them, pass the side's existing account with `--service-account`
  (Jenkins or Argo CD; the Argo CD chart then creates none). If Jenkins checks the repo
  out over SSH, each namespace also needs the `datadouble-ssh-known-hosts`
  ConfigMap (a `known_hosts` key from `ssh-keyscan`), or the pod's checkout
  fails host key verification. Paths no engine touches,
  such as a filesystem export a web server serves, can live on another
  claim listed in the runtime's `claims`; ask whether the export's share
  is served, and keep it off the work claim if so. A job mounts only the
  claims its paths are on, so one spec can name a claim only one side
  has. Settings that name places off the job's machine are never mounted, so they need not be under it:
  `k8s-pv`'s `nfs.path`, an `s3` `prefix`, `vault`'s `mount` and `path`
  (the CI/CD design doc lists them). Leave the runtime's `namespace` out, so
  one spec serves both sides: engine pods start in the namespace of the
  job's own pod. A namespace that is set must be the side's `--runner`.
  Ask whether the cluster's nodes are tainted or split into pools with
  different network access; if so, the runtime's `node_selector` and
  `tolerations` place every job's pod and every engine pod there (Jenkins
  agents and the Argo CD chart alike, `fetch` included), with no `ci init`
  option. `ci init` refuses a toleration Kubernetes would reject, and a
  `node` that disagrees with `node_selector`'s `kubernetes.io/hostname`.
- The build's work directory in production scratch space.
- For Jenkins or Argo CD, whether the controller can reach github.com. If it
  can't, it loads the library or chart from a mirror of Datadouble's
  repository holding the release's tag: pass `--library-remote <git URL>`,
  and `--image` for a copy of the image in their registry.
- Whether either side's runners run Docker some other way than `docker` with
  its socket at `/var/run/docker.sock` (installed outside `PATH`, or another
  Docker-compatible daemon on another socket). If so, pass `--docker` and
  `--docker-socket` to that side's `ci init`, or tell the operator to set
  `DATADOUBLE_DOCKER` and `DATADOUBLE_DOCKER_SOCKET` on the runners.
- Whether a job must run on a Docker host that mounts the spec's storage at
  another path than the spec names (often `fetch`, on the one host the export
  store's server accepts, while the other jobs are pods). If so, generate that
  job alone on `--agent docker` with `--host-path <spec's dir>=<host's dir>`
  (see `datadouble-fetch`).
- Stores: where builds are kept, and the export store non-production reads,
  and how non-production reaches it: the same directory or bucket, or a web
  server serving it (the read-only `http` store; see `datadouble-fetch` and
  `datadouble-export-gateway`).
- Copies: a pool kept ready, or copies made on demand per pull request, and
  where they live.
- Notifications: who hears when a job fails, warns or recovers, through a webhook
  (the environment variable holding its URL) or email. They go in the
  spec's `notify` section (see `datadouble-spec`), so later `ci init` runs
  keep them.

## From scratch, in order

Each step's skill says how; don't start a step until the one before it is
done.

1. **Survey and refine** with `datadouble-survey`, for a large or
   unfamiliar database: the sizes, the tables to exclude or keep
   structure-only, and the personal data the spec misses. If the
   organization runs a generative model inside the boundary, an AI-assisted
   survey has it judge every table (`docs/using/ai-assisted-survey.md`);
   ask the person early whether one exists, since listing it is the machine
   owner's job. `docs/using/survey-and-refine.md` walks the whole path, from
   the starting spec to the build.
2. **The spec** with `datadouble-spec` (and `datadouble-files` if file
   trees come along). It must plan cleanly before anything else.
3. **The lock.** Without a shell inside the boundary, the first lock comes
   from the manual `lock` job, reviewed and committed by the person before
   `build` runs (`datadouble-spec`). Each size has its own lock.
4. **Build until verify passes**, with `datadouble-build` for the jobs,
   generated together: `datadouble ci init --system <s> --job
   build,promote,prune,lock ...`. When a build fails or warns at verify,
   work through it with `datadouble-verify`, and build again at every size.
   Looking at flagged values goes through `datadouble-sensitive-data`.
5. **Promote** with `datadouble-promote`, once an image passes. It follows
   each successful build.
6. **The gateway**, if non-production reads the export store over HTTPS:
   `datadouble-export-gateway`.
7. **Non-production:** `datadouble-fetch`, `datadouble-provision`,
   `datadouble-release`, `datadouble-prune` and `datadouble-activate`,
   generated together in a second `ci init`. Run `fetch` once by hand and
   check that copies appear.

## Repository layout

Keep every spec, its sizes and their locks in one directory, and let
`ci init` write the CI/CD files where its system expects them:

```
datadouble/
  shop.yml           # the base spec, with sources, rules and checks
  shop.lock
  shop-micro.yml     # a size: extends shop.yml, with its own name and seeds
  shop-micro.lock
  shop-qa.yml
  shop-qa.lock
```

Each size is a spec that `extends` the base with its own `name` (see
`datadouble-spec` and `docs/using/spec-sizes.md`), so it gets its own jobs,
images, staging and copies. A size that changes only seeds still needs its
own lock.

`ci init` pins the jobs to the installed release: its action, template,
library or chart at the release's tag, and its image. A `datadouble` built
from a commit no release tag names reports a development version, such as
`0.0.5.dev3+gabc1234`, and `ci init` refuses it unless `--release` names a
published release whose action, templates, library and chart match the
installed ones. On GitLab, jobs generated that way pin the template by the
installed copy's hash, so regenerate them with that release before use. The
version check in the shared rules stops before that happens; never pass
`--release` yourself to get past it.

## Trying a changed spec

Try a change to a spec that already runs (new tables, rules or sizes)
under a temporary name, so its images never mix with the real ones:

1. Write a thin spec beside the real one, named after the change, such as
   `datadouble/shop-proj-123.yml`. A spec name is lowercase letters, digits,
   `-` and `_`, at most 63 characters, so lowercase a ticket key:

    ```yaml
    extends: shop.yml
    name: shop-proj-123
    ```

   Put the change in the real spec on the branch; the thin spec only renames
   it. The name keys everything a run writes: the work directory
   (`<work>/<name>/`), the stores, the export, staging and copies. Copy the
   real spec's lock to `shop-proj-123.lock`, or lock it through the trial's
   own `lock` job if the change touches the catalog. Then the real
   `shop.lock` on the branch needs the same reviewed update before the
   branch merges.
2. Generate the trial's own jobs for that spec with `--manual` on each side:
   no schedules and no follow-on triggers, so they run only when started.
   On Jenkins keep them in a folder of their own; build each manual job once
   to register its parameters. A manual `prune` is a dry run by default.
3. On Kubernetes agents, the pods run as `datadouble-<name>-<side>` unless
   told otherwise, an account someone would have to create with RBAC for
   each trial and remove afterwards. Pass `ci init --service-account
   <account>` with the side's existing account so the trial's jobs run as
   it instead.
4. Run the trial through build, verify (`datadouble-verify`), promote,
   fetch and a copy, then merge the change and remove the trial (below).

## No cruft

This is rule 8 in practice. Only these may exist for a spec: its current
images and the older ones its prune settings keep, their staged copies and
database copies, and trials still in progress. Remove everything else:

- **A finished trial**, merged or abandoned: its copies first (`datadouble
  copies` lists them, `datadouble release` destroys them), then its
  `<name>/` directory or prefix in every store, the export and staging, its
  work directory, its thin spec and lock, and its jobs.
- **Old generations' work directories.** Each holds a build's whole working
  set, raw source data included. The production `prune` job removes the
  real spec's beyond its prune settings (`prune --target work`), as long as
  the production jobs were generated with `--work`. Don't remove a failed
  generation's directory by hand until the person is done with it.

Ask before removing anything. Inside the boundary the person, or a job they
run, does the removing (rule 6). List what was removed in the summary.

## Finish with one summary

- Every file `ci init` wrote, per side.
- Every variable each side must define as a secret, and where (repository or
  environment secrets, masked CI/CD variables, Jenkins credentials, a
  Kubernetes Secret), from the `environment` each `ci init` returned.
- The setup steps each `ci init` listed (`instructions`), such as GitLab's
  pipeline schedules and its emails for `notify`.
- The schedules, in UTC, and what triggers what; `lock` runs only by hand.
- The operator's own step: marking the production runner inside the boundary.
