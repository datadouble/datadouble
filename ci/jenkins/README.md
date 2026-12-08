# datadouble-jenkins

The Jenkins CI/CD adapter for
[Datadouble](https://datadouble.tightlinesoftware.com/). It has two parts:

- **The shared library in this directory** (`vars/datadouble.groovy` and
  the scripts in `resources/datadouble/`), whose `datadouble` step runs one
  `datadouble` command in the Datadouble image: with `docker run` on an agent
  with Docker (`run.sh`), or in the Datadouble container of a Kubernetes
  agent's pod (`pod.sh`).
- **The Python package,** which writes Jenkinsfiles for `datadouble ci init
  --system jenkins` and, at run time, reports a response's outputs and
  outcome to the step.

## Writing Jenkinsfiles

```
datadouble ci init --system jenkins --job build,promote,prune,lock \
    --spec datadouble/shop.yml --runner prod-db --work /srv/datadouble/work
datadouble ci init --system jenkins --job fetch,provision,release,prune,activate \
    --spec datadouble/shop.yml --runner staging
```

Each job gets a declarative Jenkinsfile, `jenkins/datadouble-<spec>-<job>.Jenkinsfile`,
for a Pipeline job of the same name. It loads the shared library from this
repository at the release's tag (`library` with `modernSCM` and
`libraryPath: 'ci/jenkins/'`), so Jenkins needs no global library set up,
only the Pipeline: Groovy Libraries and Git plugins.

The Jenkins controller clones the library before any agent starts, so it
must reach the repository. A controller that can only reach a Git server
inside its network can load the library from a mirror there instead:
`ci init --library-remote https://git.example.com/mirrors/datadouble.git`
writes that URL into every Jenkinsfile. The mirror must hold the release's
tag (`v<version>`), with `ci/jenkins/` in it, and the Git plugin must be able
to clone it, with a credential if it needs one. The URL can't hold spaces,
quotes or backslashes. The response lists:

- **The Pipeline jobs to create,** each running its Jenkinsfile from your
  repository. Build each once: Jenkins reads a Jenkinsfile's triggers and
  parameters when it runs.
- **The credentials** to add as Secret text, with IDs matching the
  environment variables the jobs read. `withCredentials` binds them, and
  Jenkins masks them in logs. The web form takes one line, so create a
  multi-line one, such as a kubeconfig, through the API or Configuration as
  Code.

Schedules are `cron` triggers in UTC. `promote` has an `upstream` trigger on
`build` that accepts an unstable build, and a pool's `provision` one on
`fetch`. Jobs never run two builds at once (`disableConcurrentBuilds`).

With `--manual`, for trying a branch's jobs, the Jenkinsfiles have no
`triggers` block. Build each job once all the same, so Jenkins reads its
parameters. A manual `prune` is a dry run unless `DRY_RUN` is unticked, so
that first build removes nothing. After it, only a person starts the job, or
a request for on-demand copies. The job names are the real jobs' names, so
keep a branch's jobs in a folder of their own.

## On-demand copies and retries

Jenkins has no pull request events that every installation shares, so
`provision` and `release` take an `OWNER` parameter. Start them from a
request's own pipeline:

```groovy
build(job: 'datadouble-shop-provision', parameters: [string(name: 'OWNER', value: "pr-${env.CHANGE_ID}")])
```

`release` without an `OWNER` is the scheduled sweep of expired copies.

A retried Jenkins build is a new build, with a new `BUILD_TAG`. To resume a
`build` that failed part way, start it with `RETRY_KEY` set to the failed
build's `BUILD_TAG`, shown at the top of its log.

## Where jobs find the spec

By default each Jenkinsfile reads the spec, the specs it extends and its
lock from the build's checkout of this repository. `--spec-source` changes
that (see [where jobs find the spec](https://datadouble.tightlinesoftware.com/ci-cd/#where-jobs-find-the-spec)):

- `--spec-source mounted --spec-dir DIR`: on an agent with Docker, the
  spec's directory is `DIR` on the agent, mounted into each job at the same
  path. On Kubernetes agents, also name a ConfigMap you manage with
  `--spec-config-map NAME`, keyed by file name. The pod mounts it
  read-only at `DIR` in the Datadouble container.
- `--spec-source git --spec-repository URL --spec-ref REF --spec-dir DIR
  --spec-credential ID`: each Jenkinsfile starts with a `spec` stage that
  runs `checkout scmGit(...)` inside `dir('.datadouble-spec')`, with the
  credential `ID`: Username with password (an access token as the
  password), or SSH Username with private key for an SSH URL. The
  response's instructions name it. `REF` is a branch by its name, a tag as `refs/tags/<tag>`, or a commit
  by its full SHA. The Git plugin
  doesn't recognize a bare tag name.

## Re-locking the catalog

The manual `lock` job (`--job lock`, on the production side with `build`)
re-locks after a schema change. It runs `datadouble lock --output
datadouble-lock` and archives the new lock (named after the spec, such as
`shop.lock`) and `changes.txt` as the build's artifacts. It never commits:
download them from the build's page, check every new or changed column in
`changes.txt` for personal data, then commit the lock beside the spec. A lock
contains names, types and versions, never values (decision 123).

## What a job needs on its agent

- The labels given to `--runner`.
- Docker, with its socket at `/var/run/docker.sock` unless the agent says
  otherwise (below), usable by the agent's user. The step runs the
  Datadouble image as the engine's user on the host's network, with the
  workspace and every absolute path in the spec mounted at the same path.
- Those paths, existing and owned by the engine's user (`999:999` for
  PostgreSQL).
- Where the runner holds a spec directory at another path, such as an NFS
  share mounted elsewhere, `ci init --host-path PATH=HOST` binds every path
  under `PATH` from the same place under `HOST`, and the job still sees the
  spec's paths. A job that starts engines on the `docker` runtime refuses it
  (see [paths that live elsewhere on the runner](https://datadouble.tightlinesoftware.com/ci-cd/#host-paths)).
- On agents inside the production boundary, `DATADOUBLE_BOUNDARY=inside` in
  the agent's environment (decision 98).

### Another Docker command or socket

The step runs the image with `docker` and the daemon at
`/var/run/docker.sock`. Where Docker is installed outside `PATH`, or the
daemon is another Docker-compatible one listening on another socket, set
`DATADOUBLE_DOCKER` (one program, a name or an absolute path) and
`DATADOUBLE_DOCKER_SOCKET` (an absolute path) in the agent's environment,
once for every job on the agent. Or pass `--docker` and `--docker-socket` to
`ci init`, which writes them into the Jenkinsfiles as the step's `docker`
and `dockerSocket`, where they take precedence over the agent's own
(decision 126).

Without `DATADOUBLE_DOCKER_SOCKET`, a `DOCKER_HOST` of the form
`unix://PATH` in the agent's environment names the socket. A socket named
either way is also the daemon the image is started on (`DOCKER_HOST`, and
`CONTAINER_HOST` for podman), so the image and the engines' containers share
one daemon. The socket is mounted at `/var/run/docker.sock` inside the
Datadouble container, and `DOCKER_HOST` there always points at it, even when
a job passes its own `DOCKER_HOST` on.

Rootless Docker is not supported: its user namespace maps the engine's user
to another one on the host, so neither the socket's group nor the files
shared at the same paths (decision 73) line up. The step reads the socket's
group with GNU `stat`, so the agent needs GNU coreutils, as Linux
distributions have.

## Kubernetes agents

Jenkins installations whose agents are pods of the Kubernetes plugin often
have no Docker, and the spec's `kubernetes` runtime needs Datadouble itself
in a pod that shares the engine pods' work claim. With `--agent kubernetes`
each Jenkinsfile declares its own pod instead of a label. As for Argo CD
(decision 103), `--runner` sets the side's namespace; `--cloud` sets the
plugin's cloud, and without it the pods start in the plugin's default cloud.
The pods run as the service account `datadouble-<spec>-<side>`, or as an
existing one that `--service-account` names, such as an account an
administrator manages for the side (decision 172).
Agents with Docker stay the default (`--agent docker`).

```
datadouble ci init --system jenkins --agent kubernetes --job build,promote,prune \
    --spec datadouble/shop.yml --runner shop-production --cloud prod-k8s \
    --work /srv/datadouble/work
```

```groovy
agent {
    kubernetes {
        cloud 'prod-k8s'
        namespace 'shop-production'
        yaml '''
            apiVersion: v1
            kind: Pod
            spec:
              serviceAccountName: datadouble-shop-production
              containers:
              - name: jnlp
                ...
              - name: datadouble
                image: ghcr.io/datadouble/datadouble:v...
                securityContext: {runAsUser: 999, runAsGroup: 999, ...}
              ...
            '''
    }
}
```

- **Each side has its own namespace,** and the two sides must not share one;
  separate clusters are better still. A namespace's `datadouble` claim holds
  its side's files, and production's holds data extracted from the source.
  Generate each side with its own `--runner`.
- **The pod mounts its namespace's `datadouble` claim** where the side's paths
  are. Jobs that start engine software (`build`, `provision`, `release`) need
  the spec's `kubernetes` runtime on the claim `datadouble`, with every path
  in the spec (stores, staging, the work directory) under its `mount`,
  which is where the pod mounts the claim, the same path the engine pods
  use. Other jobs mount the claim at their paths' common directory, as Argo
  CD does. `ci init` refuses anything else. The pod uses the runtime's
  `image_pull_secrets`.
- **The pod runs where the runtime places its pods.** The runtime's `node`,
  `node_selector` and `tolerations` become the pod's `nodeSelector` and
  `tolerations`, for every job, including jobs that start no engines such as
  `fetch` (decision 186). Set them when the side's nodes carry a taint, such
  as a pool's `pool=batch:NoSchedule`, or when only some nodes can reach the
  source, a store or a model server. The Kubernetes adapter's README
  explains the settings.
- **Other claims the runtime lists in `claims`** are the exception. A job's
  pod mounts each one its paths are on, at its own `mount`, and engine pods
  never do, so only jobs that start no engines may name paths on them. A job
  mounts only the claims its paths are on, so one spec can name a claim only
  one side has. That keeps `promote`'s export on
  a share a web server can serve, apart from the work directory. The
  Kubernetes adapter's README explains the setting.
- **Leave the runtime's `namespace` out.** The engine pods then start in the
  namespace of the job's own pod, read from its service account, so one
  spec serves both sides, each in its own namespace. A runtime that names a
  namespace must name this side's `--runner`, so `ci init` refuses a spec
  naming production's namespace for the non-production jobs.
- **Only the Datadouble container runs as the engine's user** (decision 86).
  The plugin's agent container (`jnlp`) keeps its image's user, whose account
  and home an SCM checkout over SSH needs. The two share the workspace, so
  the agent container starts with umask `0000`, which leaves the directories
  it creates, including each `sh` step's control directory, writable by the
  Datadouble container. That workspace is the pod's own and goes with it.
  The override runs `/usr/local/bin/jenkins-agent`, as in the
  `jenkins/inbound-agent` image the plugin uses by default; a cloud with
  another agent image needs that path.
- **The step runs `datadouble` in the Datadouble container** with
  `container`, with secrets bound by `withCredentials` as in Docker mode.
- **The boundary mark is only the namespace's** `datadouble-boundary`
  ConfigMap, which the operator creates in production namespaces, as for the
  Helm chart. The pod mounts it as an optional volume and the step reads the
  file. It ignores every environment variable for the mark, since Jenkins
  lays its own environment (global variables, `withEnv`) over the
  container's, so a pod in an unmarked namespace is refused `build` and
  `promote` whatever Jenkins sets.
- **SSH checkouts verify the Git server from the namespace's**
  `datadouble-ssh-known-hosts` ConfigMap, which the agent container mounts,
  if it exists, as its `~/.ssh`. A fresh pod has no `known_hosts`, so with
  strict host key checking an SSH checkout fails without it.
- **Engine pods see only the claim.** Anything an engine pod reads must be on
  it, not in the workspace.
- **There is no Docker,** so `--docker` and `--docker-socket` are refused.
  The rest is as on Docker agents: each step names its job for `notify`'s
  webhooks, `post` sends its email, and the `lock` job's new lock and changes
  are archived as the build's artifacts.

The response's `instructions` list what to set up:

- Separate namespaces for the two sides.
- The Kubernetes plugin and its cloud, whose credentials need a Role in the
  namespace with the rights the plugin's own documentation lists: `create`,
  `delete`, `get`, `list`, `patch`, `update` and `watch` on pods, `create`
  and `get` on `pods/exec` (the `container` step), `get`, `list` and `watch`
  on `pods/log`, and `watch` on events. `CLOUD_RULES` in the package holds
  them, and `ACCOUNT_RULES` the service account's below.
- The `datadouble` claim: `ReadWriteMany`, or `ReadWriteOnce` with the
  runtime's `node` set, or `kubernetes.io/hostname` in its `node_selector`,
  so every pod runs on that node, owned by the engine's
  user, on storage with file locks (on NFS, without `nolock`), since a build
  locks its generation's work directory against `prune`.
- Each other claim the runtime's `claims` lists, owned by the engine's user.
- The service account the pods run as, `datadouble-<spec>-<side>`, or the
  existing account `--service-account` names, with a Role
  allowing `get`, `list`, `watch`, `create`, `delete` and `patch` on pods,
  `pods/log`, `pods/exec`, `pods/portforward` and Secrets, and `get` and
  `list` on PersistentVolumeClaims; on the non-production side, a
  ClusterRole for PersistentVolumes as well, which the `k8s-pv` replicate
  adapter makes.
- On the production side, the `datadouble-boundary` ConfigMap, inside the
  production boundary only.
- For SSH checkouts, the `datadouble-ssh-known-hosts` ConfigMap with a
  `known_hosts` key holding the Git server's host keys.

The conformance suite runs Kubernetes agents end to end in their own CI job
(`make test-ci SYSTEM=jenkins-kubernetes`): Jenkins with the plugin, whose
cloud has exactly `CLOUD_RULES`, runs every job of both sides as a pod on a
kind cluster, each side in its own namespace from one spec whose runtime
names none, and each build's pod must hold everything its Jenkinsfile
declares; each side's engine pods must start in that side's namespace. A
namespace without the ConfigMap is refused `build`, `promote` and `lock`
while Jenkins' global environment sets `DATADOUBLE_BOUNDARY=inside`.

- **The plugin's agent image** must be one the pods can pull; the suite
  loads `jenkins/inbound-agent` into the cluster and names it to the plugin
  (`PodTemplateStepExecution.defaultImage`).
- **A finished pod's workspace goes with it,** and the step's outputs are
  in the workspace. The step returns them to the Jenkinsfile; to read them
  from outside, as the suite does, keep finished pods (the cloud's pod
  retention) and read `.datadouble-outputs` from the Datadouble container.

## Outcomes

| Outcome | The build | The step returns |
|---|---|---|
| success | succeeds | `outcome`, `generation` for `run` |
| warning | unstable | as above |
| failure | fails | `error`, the error code |

The step sets the build's description to the generation it built. Only the
`lock` job archives build artifacts: its lock and changes, which hold no data
values.

## Notifications

The spec's `notify` section configures notifications for jobs that fail,
warn or recover. Each `datadouble` step names its job (`job: 'build'`), so Datadouble posts the
spec's webhooks itself after the command, with the build's page
(`BUILD_URL`, set when Jenkins knows its own URL) as `run_url`. Add the
webhook's variable as a Secret text credential like the others.

`notify`'s email is Jenkins' own `mail` step (the Mailer plugin, with the
SMTP server set in Manage Jenkins), in the Jenkinsfile's `post` section:
`failure` and `aborted` (a build stopped at its time limit) for failures,
`unstable` for warnings, and `fixed` for recoveries. Its subject names the
build's result (failure, aborted or unstable, or "recovered" for `fixed`),
and its body adds the build's URL when Jenkins knows it. Jenkins judges
`fixed` from the previous build: a success after a failed or unstable one,
not after an aborted one. Because
`post` runs however the build ended, it also reports a build that failed
before Datadouble started, such as an image that cannot be pulled, which
posts no webhook. A notification that cannot be sent, by mail or webhook, is
logged and leaves the build's result alone.

For a recovery webhook, each command line records its last outcome in a
file `ci init` names (`--ci-record`), under `.datadouble-notify/` in the work
directory on the production side and in staging on the other. Every
production Jenkinsfile then mounts the work directory, so it must exist on
the agent, owned by the engine's user, as for `build`.
