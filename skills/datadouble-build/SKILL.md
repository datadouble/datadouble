---
name: datadouble-build
description: Set up Datadouble's build job, which plans, extracts, anonymizes, verifies and stores a golden image on a runner inside the production boundary, in GitHub Actions, GitLab CI, Jenkins or Argo CD. Use when adding or changing the scheduled build of a spec's images.
---

# The build job

Follow `../RULES.md` throughout. `build` reads production data, so everything
here happens inside the production boundary.

## What it needs

- A spec that plans (`datadouble-spec`).
- A runner inside the boundary: a self-hosted runner's label, GitLab runner
  tags, a Jenkins agent label, or a Kubernetes namespace. Refuse a vendor's
  hosted runner (rule 5); `ci init` refuses them too.
- A work directory in production scratch space that outlives each job, so a
  retried run resumes its generation (`--retry-key`, decision 100). A
  resumed run reuses every stage whose inputs are unchanged. A change to
  `signing` re-runs only `store`, which signs the images the new way. A
  `transform` that fails part-way is never packaged: the resumed run copies
  the loaded database again and anonymizes it from the start.
  Size it from its filesystem (architecture, "How stages copy databases").
  One that clones files (btrfs, XFS, APFS, OpenZFS 2.2 or later) needs about
  one copy of each group's database plus its archive. One that doesn't
  (ext4 and most others) needs about two: `transform` keeps a full copy
  beside the loaded database. Unpacking the image in `verify` briefly needs
  one more copy. Suggest XFS or btrfs for large databases. Keep the work
  directory on one filesystem, since the moves between its stages become
  full copies across two. It needs file locks: a run locks its generation's
  directory, so a second run of the same generation fails at once, and a
  filesystem with no lock support fails the run (on NFS, mount without
  `nolock`). Old generations' directories hold raw source data, and the
  production `prune` job removes them (`datadouble-prune`).
- Time and scratch space for packaging. A physical image is built by
  restoring the anonymized data into a fresh server, so `package` takes
  about as long as `load` and needs room for a dump and a second copy of the
  database while it runs.

## Generate it

```
datadouble ci init --system <github-actions|gitlab|jenkins|argocd> \
    --job build,promote,prune,lock --spec <spec> --runner <runner> --work <dir>
```

Generate `promote` with it, so it follows a successful build. `lock` is a
manual job on the same runner, with only the sources' and `notify`'s
secrets: it re-locks
the catalog and publishes the new lock and its changes for review, never
committing them (see `datadouble-spec`). Add `--env
NAME` for credentials an adapter reads from the environment rather than the
spec, such as `AWS_ACCESS_KEY_ID` for an S3 store.

If the team's Jenkins agents are pods of the Kubernetes plugin, often with no
Docker, add `--agent kubernetes`. Then `--runner` names the production
namespace, as for Argo CD, and `--cloud` the plugin's cloud (its default
otherwise). The namespace must be production's alone, never shared with the
non-production side. `build` needs the spec's `runtime: kubernetes` on the
claim `datadouble`, with no `namespace` (engine pods then start in the job's
own namespace, so the same spec serves the non-production side) or this one,
and every path on the job's machine the spec names
(stores, the work directory) under the runtime's `mount`, since the job's pod
mounts that claim there as the engine pods do; `ci init` refuses otherwise.
Settings that name places elsewhere are never mounted and need not be under
it: an `s3` store's `prefix`, a Redis source's `patterns`.
The job's pod and the engine pods run on the nodes the runtime's `node`,
`node_selector` and `tolerations` allow, so a tainted pool or a pool chosen
to reach the source is set in the spec, never by editing the Jenkinsfile.
Change the spec with `datadouble-spec` first if it uses Docker. Without
`--agent`, Jenkins jobs use agents with Docker.

## Tell the person

- The variables to define as secrets on the production side, from the
  response's `environment`, and its `instructions`.
- What the runner's machine needs: Docker, and every path the spec names,
  existing and owned by the engine's user (`999:999` for PostgreSQL); on
  Kubernetes, one PersistentVolumeClaim holding them. With Kubernetes agents,
  the `instructions` also list separate namespaces per side, the Kubernetes
  plugin's cloud with the Role its credentials need (pods, `pods/exec`,
  `pods/log`, events), the `datadouble` claim (`ReadWriteMany`, or
  `ReadWriteOnce` with one node named by the runtime's `node` or by
  `kubernetes.io/hostname` in its `node_selector`) and the RBAC its service
  account needs to run engine pods. That account is
  `datadouble-<spec>-<side>` unless `--service-account` names an existing
  one, for clusters where an administrator manages accounts and RBAC.
- Where Docker is not `docker` with its socket at `/var/run/docker.sock`
  (installed outside `PATH`, or another Docker-compatible daemon on another
  socket): the operator sets `DATADOUBLE_DOCKER` and
  `DATADOUBLE_DOCKER_SOCKET` in the runner's environment, or you generate
  again with `--docker <command>` and `--docker-socket <absolute path>`.
  Never edit the generated files for it. Rootless Docker is not supported.
  Argo CD's jobs and Jenkins' Kubernetes agents run without Docker and
  take neither.
- With the `kubernetes` runtime driving a cluster the job does not run in,
  the runtime's `kubeconfig` is a secret reference (`{env: NAME}`) to the
  kubeconfig's content, never the runner's own kubeconfig file; `ci init`
  lists `NAME` with the other secrets. It needs a token or client
  certificate, since the image has no exec credential plugins (EKS, GKE and
  AKS logins). Jobs running in that cluster need none.
- That the operator marks the runner inside the boundary
  (`DATADOUBLE_BOUNDARY=inside` in its environment, or the
  `datadouble-boundary` ConfigMap on Kubernetes, which is also the only mark
  a Jenkins Kubernetes agent's pod reads). Until then every run is
  refused with `outside_boundary`; never set it yourself.
- Error messages name tables, columns, constraints and other objects, but
  show data values as `…` (`Key (email)=(…) already exists`, `Duplicate
  entry '…' for key 'users.email'`), and so is any quoted string the engine
  adapter cannot tell is an object's name, or any quoted string at all in a
  message a trigger or procedure raised. A `…` is never something to ask
  the person to reveal. SQL engine errors give the code, the engine's name
  for it where one exists, and a plain explanation at the end
  (`[3105 ER_NON_DEFAULT_VALUE_FOR_GENERATED_COLUMN] ... (a statement gave a
  value to a generated column, ...)`); use the explanation before guessing
  from the number. A transform error names the table and the columns whose
  rules ran: when it is about a generated or computed column, change the
  spec to anonymize the columns that column is computed from
  (`datadouble-spec`). A warning that a column's replacements `did not fit
  the column's <limit>, so the transform cut them short` means fakes longer
  than the originals were cut to the column's size; the image is fine, and
  only the ends of those values are lost (scrubbed text loses whole fakes,
  never part of one). A transform error that `a
  rewritten JSON document is N ... long, more than the <limit> the column
  holds` comes from a `paths` rule: null the column or widen it at the
  source (`datadouble-spec`). A `scrub` rule listing `person` or `address`
  runs the span model in the transform stage, which can take hours on a
  large column; progress lines count the values it has read, never show
  them. A transform error `scrub needs model '<name>', which didn't
  start` or `model '<name>' failed after reading ...` means the model's
  server failed: the build stops rather than leave names in the copy. Point
  the person to `docs/using/choosing-models.md`, and never change the
  machine's model list yourself. When a build fails with `<tool> exited with status
  N: ...` and N is 125, 126 or 127, the message is the container runtime's
  own and is shown whole: 125 means `docker run` failed before the tool
  started (an image that is not published or could not be pulled, a
  registry's rate limit, an option the daemon refused), 126 and 127 that the
  command could not run or was not found in the image. `the server stopped
  while starting: ...` or `the server exited with status N: ...` quotes one
  line of the engine's log: the first that names an exception, or else its
  last line. A resumed run replaces any server a killed run started late,
  so retrying after a kill is safe.
- While `build` runs, its log shows progress lines on standard error,
  `[datadouble HH:MM:SS] <stage> [<group>]: <what it is doing>`: each stage
  starting and finishing with its time (the last line adds the run's
  outcome), most tables as `n of total`, and a
  heartbeat (`still ...`, with rows, documents, keys or bytes so far) after
  a minute without other news. A slow table keeps producing heartbeats, so
  read the counts before calling a build stuck. A log silent for several
  minutes means the process stopped or is blocked: look at the runner. The
  lines never contain data values, so they are safe to paste into a ticket.
  `--quiet` turns them off. The JSON response on standard output is the
  same either way.
- Keyless signing uses the CI system's identity token. GitHub Actions and
  GitLab jobs get one: the `build` workflow asks for `id-token: write`, and
  the GitLab `build` job asks for an ID token with `aud: sigstore`
  (`id_tokens:`, as `SIGSTORE_ID_TOKEN`), which cosign reads. The public
  Sigstore instance accepts GitLab.com's tokens, not a self-managed
  GitLab's, so keyless signing on GitLab means GitLab.com. `ci init`
  refuses a keyless `build` job on Jenkins and Argo CD; sign with a key
  pair there (`key`, a secret reference, with its password in
  `COSIGN_PASSWORD`). In the spec:

    ```yaml
    signing:
      cosign:
        keyless: true
    ```
