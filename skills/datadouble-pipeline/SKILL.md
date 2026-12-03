---
name: datadouble-pipeline
description: Set up a whole Datadouble pipeline in a team's repositories, from the spec to the jobs on both sides of the production boundary (build, promote and lock inside it; fetch, provision, release, prune and activate outside). Use when someone wants Datadouble set up end to end, or asks where to start.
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
- The runner (label, tags, agent label or namespace) inside the production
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
  server serving it (the read-only `http` store; see `datadouble-fetch`).
- Copies: a pool kept ready, or copies made on demand per pull request, and
  where they live.
- Notifications: who hears when a job fails, warns or recovers, through a webhook
  (the environment variable holding its URL) or email. They go in the
  spec's `notify` section (see `datadouble-spec`), so later `ci init` runs
  keep them.

## Then, in order

1. **The spec** with `datadouble-spec` (and `datadouble-files` if file trees
   come along). It must plan cleanly before anything else.
2. **Production:** `datadouble-build`, then `datadouble-promote`, generated
   together: `datadouble ci init --system <s> --job build,promote,prune,lock
   ...`. Without a shell inside the boundary, the first lock comes from the
   manual `lock` job, reviewed and committed by the person before `build`
   runs (`datadouble-spec`).
3. **Non-production:** `datadouble-fetch`, `datadouble-provision`,
   `datadouble-release`, `datadouble-prune` and `datadouble-activate`,
   generated together in a second `ci init`.

`ci init` pins the jobs to the installed release: its action, template,
library or chart at the release's tag, and its image. A `datadouble` built
from a commit no release tag names reports a development version, such as
`0.0.5.dev3+gabc1234`, and `ci init` refuses it unless `--release` names a
published release whose action, templates, library and chart match the
installed ones. On GitLab, jobs generated that way pin the template by the
installed copy's hash, so regenerate them with that release before use. The
version check in the shared rules stops before that happens; never pass
`--release` yourself to get past it.

## Trying a branch first

To run a branch's jobs beside the real ones before it merges (a separate
Jenkins folder, GitLab project or namespace), generate them with
`--manual`: no schedules and no follow-on triggers, so they never run
unasked beside the real jobs. Everything else matches the real jobs,
names included, so on Jenkins keep each branch's jobs in a folder of their
own and remove it when the branch merges. Generate without `--manual` for
the real jobs.

Tell the person plainly that the branch's jobs use the spec's real store,
work directory and export: its `promote` publishes to the real export, its
`prune` removes real images, and its `build` can run beside the real build on
the same work directory. Unless that is what they want, give the branch a
spec that extends the real one with its own `name` and paths, and its own
`--work`. On Kubernetes that `name` also names the pods' service account,
`datadouble-<name>-<side>`, which Jenkins would need created with RBAC and
removed afterwards; pass `--service-account` with the side's existing
account so the trial's jobs run as it instead. On Jenkins, build each
manual job once to register its parameters; a manual `prune` is a dry run
by default.

## Finish with one summary

- Every file `ci init` wrote, per side.
- Every variable each side must define as a secret, and where (repository or
  environment secrets, masked CI/CD variables, Jenkins credentials, a
  Kubernetes Secret), from the `environment` each `ci init` returned.
- The setup steps each `ci init` listed (`instructions`), such as GitLab's
  pipeline schedules and its emails for `notify`.
- The schedules, in UTC, and what triggers what; `lock` runs only by hand.
- The operator's own step: marking the production runner inside the boundary.
