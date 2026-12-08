# datadouble-kubernetes

Kubernetes adapters for [Datadouble](https://datadouble.tightlinesoftware.com/):

- **`k8s-pv`** (replicate): each copy is a directory and a PersistentVolume
  pointing at it, labelled so consumers select it in a PersistentVolumeClaim.
  A spec with `files` adds a second one, `datadouble-<copy id>-files`,
  labelled `datadouble.dev/engine: files`, for the group's files.
  A bound volume counts as claimed; once its claim is deleted the copy is
  removed and the pool refilled.
- **`k8s-secret`** (announce): a Secret per copy holding where it is and, for
  instance copies, its credentials.
- **`kubernetes`** (container runtime): engine software in pods, sharing the
  work directory through a PersistentVolumeClaim (decision 73).

```yaml
replicate:
  using:
    k8s-pv:
      path: /srv/clones              # where copies are written
      local:                         # a local volume on that node, or
        node: worker-1
      # nfs:
      #   server: nfs.internal
      #   path: /exports/clones
      storage_class: datadouble
announce:
  - k8s-secret: {}                 # Secrets in Datadouble's own namespace
```

Datadouble writes each copy into a directory under `path`, as the job's own
machine sees it. With `local`, the volume points at that same directory on
the node. With `nfs`, `path` must be where the export is mounted on the job's
machine, and `nfs.path` is the export's own path on the NFS server, which the
volumes point at. Datadouble never opens `nfs.path`, so `ci init` mounts only
`path` into the jobs it writes, never `nfs.path`
([which settings become mounts](../../docs/ci-cd.md#which-settings-become-mounts)).
On a Kubernetes agent, only `path` has to be under the runtime's `mount`:

```yaml
runtime:
  kubernetes:
    claim: datadouble
    mount: /srv/datadouble
replicate:
  using:
    k8s-pv:
      path: /srv/datadouble/clones        # the export, mounted from the claim
      nfs:
        server: nfs.example.com
        path: /exports/datadouble/clones  # the same directory on the server
```

Each volume carries `datadouble.dev/` labels: `spec`, `group`, `engine`,
`engine-version`, `server-version`, `generation` and `copy`. `engine-version`
is the engine's compatibility line (`17` for PostgreSQL, `8.4` for MySQL), not
the exact version: select on it, and serve copies with the newest release of
that line (`postgres:17`, `mysql:8.4`), which opens every copy of the line
(Oracle copies need exactly their `server-version`). `server-version` is the
exact version that wrote the copy, for consumers that must match it; for
engines without a server (Salesforce, file trees) it is the image layout's
version. A Helm chart renders its image before any claim
binds, so it cannot read the bound volume's labels; choose the image from the
line, or look up an available volume's `server-version` before rendering.

All three drive `kubectl` (`DATADOUBLE_KUBECTL` names another binary).

## Namespaces

```yaml
runtime:
  kubernetes:
    claim: datadouble          # the PersistentVolumeClaim holding the work directory
    mount: /srv/datadouble     # where Datadouble's own pod mounts it
    # namespace: shop-staging  # optional
```

Leave `namespace` out unless pods must start somewhere else. Then they start
where `kubectl` would put them unasked: inside a cluster (no `kubeconfig` in
the settings, no `KUBECONFIG`, and a service account namespace file in
Datadouble's pod), that pod's own namespace, read from
`/var/run/secrets/kubernetes.io/serviceaccount/namespace`; otherwise the
namespace of the kubeconfig's context (the settings' `context`, or its current
one), or `default` when it names none. So one spec serves CI/CD jobs that run
as pods in each side's own namespace, which `ci init` requires a set
namespace to match (decision 133).

An empty `KUBECONFIG` counts as unset, as it does for `kubectl`. A context
`kubectl` cannot read (a bad kubeconfig, an unknown context) fails, naming
the kubeconfig and context, rather than falling back to `default`.

`k8s-secret` follows the same rule, with its own `kubeconfig` and `context`
(decision 135): left out, its `namespace` is the one `kubectl` would use, so
copies' Secrets go to the namespace Datadouble's pod runs in, where the Helm
chart's Role and the Jenkins `instructions` let it write them. `announce`
reports where each went (`k8s-secret:shop-dev/datadouble-<copy id>`), and
the copy registry records it, so `release` deletes each Secret from the
namespace it was written to, even when the releasing process would resolve
another: a copy claimed from a laptop, whose context names `alice`, gets its
Secret in `alice`, and the scheduled sweep running in `shop-dev` deletes it
there. Two things must hold for that:

- **One cluster.** Every process that announces or releases with the spec
  reaches the same cluster through the `k8s-secret` entry. The registry
  records namespaces, not clusters.
- **Delete rights.** The identity that releases (the sweep's service
  account) may `delete` Secrets in every namespace a copy was announced
  into, `alice` here.

Release tries every Secret, then fails once, naming each one it could not
delete (`k8s-secret:alice/datadouble-<copy id>`). The copy is already gone
from the registry, so delete those by hand. Consumers look for a Secret
where it went, so run `claim` from where consumers expect it, or set
`namespace`. Set `namespace` to write Secrets anywhere else, such as the
namespace consumers run in, and grant Datadouble's service account `get`,
`create`, `patch` and `delete` on Secrets there.

Before decision 135 `k8s-secret` always wrote to `default`, and the
registry did not record it. Releases now look for those Secrets in the newly
resolved namespace, so keep `namespace: default` in the spec until copies
announced before the change are released, or delete their
`datadouble-<copy id>` Secrets in `default` by hand.

## Claims for the CI job's own pod

Every pod the runtime starts mounts one claim, the work claim, so every path
an engine reads or writes is on it. The work claim also holds the work
directory, where a build keeps the data it extracts from the source.

Some directories are never touched by an engine. `promote`'s export directory
is one: Datadouble's own process copies images into it. Often a web server
serves the export to the non-production side, through the read-only `http`
fetch store, so the export has to be on that server's share. If the export
were on the work claim, the web server could reach the work directory too.

`claims` lists more claims for the CI job's own pod, the pod that runs
Datadouble on Jenkins' Kubernetes agents and in the Argo CD chart:

```yaml
runtime:
  kubernetes:
    claim: datadouble
    mount: /srv/datadouble
    claims:
      - claim: shop-export   # a PersistentVolumeClaim in the side's namespace
        mount: /export       # where the job's pod mounts it
promote:
  to:
    - filesystem:
        path: /export/shop
```

- The runtime itself ignores `claims`. Engine pods mount only `claim`.
- A job's pod mounts only the claims its own paths are on, beside the work
  claim, and `ci init` lists in its `instructions` only the claims the
  side's jobs mount. So one spec can name a claim only one side has: here,
  only `promote` and production's `prune` mount `shop-export`, and the
  non-production side never needs it.
- A path on one of these claims need not be under the work claim's `mount`.
  Jobs that start engines (`build`, `provision`, `release`) can't name one, so
  the store, staging and the work directory stay on the work claim.
- The mounts can't overlap each other, the work claim's mount, or a path the
  job's pod already uses: `/etc/datadouble-boundary`, the Jenkins agent's
  `/home/jenkins`, the Argo CD chart's `/workspace`, and a mounted spec
  directory. `claims` can't list the work claim.

## Which nodes pods run on

Many clusters keep workloads apart on separate pools of nodes. Each pool's
nodes carry a taint, such as `pool=batch:NoSchedule`, and Kubernetes
schedules a pod there only if the pod tolerates the taint. Network rules
often differ by pool too: a source database or a model server may accept
connections only from some pools. A pod that tolerates no taint never
starts on such a pool, and a pod on the wrong pool can't reach what it
needs.

Three optional settings of the runtime say which nodes pods run on:

```yaml
runtime:
  kubernetes:
    claim: datadouble
    mount: /srv/datadouble
    node: worker-3             # one host
    node_selector:             # node labels and the values a node must have
      pool: batch
    tolerations:               # taints the pods tolerate
      - key: pool
        operator: Equal
        value: batch
        effect: NoSchedule
      - key: node.kubernetes.io/unreachable
        effect: NoExecute
        tolerationSeconds: 30
```

- `node_selector` picks nodes by their labels. Use it to choose a pool, such
  as the one pool that can reach the source.
- `tolerations` lists the taints the pods tolerate, in Kubernetes' own
  form: `key`, `operator` (`Equal`, Kubernetes' default, or `Exists`),
  `value`, `effect` (`NoSchedule`, `PreferNoSchedule` or `NoExecute`) and
  `tolerationSeconds`. A field you leave out stays out of the pods, so
  Kubernetes' defaults apply.
- `node` is shorthand for one host, the node selector
  `kubernetes.io/hostname: <node>`. Name one node when the work claim is
  ReadWriteOnce, so that every pod can mount it. If `node_selector` also
  names `kubernetes.io/hostname`, both must name the same host.

Every pod Datadouble defines carries these settings: the runtime's engine
pods, and the pods `ci init` writes for the jobs themselves, on Jenkins'
Kubernetes agents and in the Argo CD chart (decision 186). That includes
jobs that start no engines, such as `fetch`, since Datadouble's own pod
connects to stores and model servers itself, and has to tolerate the same
taints.
The settings are the spec's, so both sides' pods use the same ones.

Datadouble checks the settings before any pod starts, and `ci init` checks
them when it writes the jobs. It refuses:

- a field, operator or effect Kubernetes doesn't have;
- a toleration without a `key` that doesn't use `Exists`, since only that
  form tolerates every taint;
- a `value` with `Exists`, which matches any value;
- `tolerationSeconds` with an effect other than `NoExecute`;
- a label key or value Kubernetes would reject.

## Reaching the cluster

Without settings, `kubectl` uses the pod's service account when Datadouble
runs in the cluster, or the ambient configuration (`KUBECONFIG`,
`~/.kube/config`) otherwise. A job in the cluster it drives, such as the Argo
CD jobs, needs nothing more.

To drive a cluster from outside it, give each adapter that talks to it a
`kubeconfig`, a secret reference to a kubeconfig's content, and optionally
the `context` to use:

```yaml
runtime:
  kubernetes:
    claim: datadouble-work
    mount: /work
    kubeconfig:
      env: BUILD_KUBECONFIG
    context: build
replicate:
  using:
    k8s-pv:
      path: /srv/clones
      local:
        node: worker-1
      kubeconfig:
        env: DEV_KUBECONFIG
announce:
  - k8s-secret:
      namespace: dev
      kubeconfig:
        env: DEV_KUBECONFIG
```

- **A secret reference to the content, not the runner's kubeconfig file.**
  `{env: NAME}` holds the kubeconfig itself, not a path to one: in CI jobs
  Datadouble runs in its image, which sees only the paths in the spec,
  and as the engine's user (decision 86), who cannot read the runner user's
  `~/.kube/config`. `{file: /path}` is for a secret file mounted for this
  purpose, such as a Kubernetes Secret volume: `ci init` mounts that path
  into the job, so it must exist on the runner and be readable by the
  engine's user (`999:999` for PostgreSQL). On Argo CD it must also be under
  the claim's directory, so prefer `{env: NAME}` there.
- **Credentials the image can use.** The Datadouble image holds `kubectl`
  and nothing else, so a kubeconfig whose user runs an exec credential
  plugin (`aws eks get-token`, `gke-gcloud-auth-plugin`, `kubelogin`) fails.
  For EKS, GKE or AKS, use a kubeconfig with a service account token or a
  client certificate, embedded in it (`token`, `client-certificate-data`),
  not in files it names (`tokenFile`, `client-certificate`), since those
  paths are not mounted.
- **`ci init` lists the variable** among the secrets of each job whose part
  of the spec references it, and only those: the runtime's for `build`,
  `provision` and `release`; `k8s-pv`'s for `provision`, `release` and the
  non-production `prune`; `k8s-secret`'s for `provision` and `release`.
  Define it in each system's own secret store, as for any other secret
  (repository secrets, CI/CD variables, Jenkins credentials, a Kubernetes
  Secret, or a Vault-backed secret the CI system injects).
- **Defining a multi-line secret.** GitHub Actions and Kubernetes Secrets
  take a kubeconfig as it is. In GitLab, make it a CI/CD variable of type
  "Variable", not "File" (a File variable holds a path, which the job's
  container cannot see), protected, with masking off: GitLab masks only
  single-line values. In Jenkins, a Secret text credential holds one line in
  the web form, so create a multi-line one through the API or Configuration
  as Code.
- **Datadouble writes the kubeconfig to a private temporary file** for each
  `kubectl` call: a file only its user can read (mode 0600), in a directory
  of its own (mode 0700), passed with `--kubeconfig` (and `--context`), both
  removed when the call ends, even after a failure or when the job is
  cancelled (SIGTERM); a `kubernetes` port-forward keeps its file until the
  forward stops. The directory is made in the system's temporary directory
  (`TMPDIR`), or in the home directory when that is under the `kubernetes`
  runtime's `mount`, which pods see; if both are, the call fails, asking for
  `TMPDIR` elsewhere.
- **What is hidden.** Every string value in the kubeconfig at least 16
  characters long (tokens, keys, certificates, server URLs) is replaced with
  `[redacted]` in everything `kubectl` prints that Datadouble passes on, and
  only those values are handed to the CI system's log masking, so lines such
  as `kind: Config` stay readable. A kubeconfig that cannot be resolved
  fails with `unresolved_reference` before any work, including before a
  `kubernetes` runtime starts a pod.
