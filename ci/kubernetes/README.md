# datadouble-argocd

The Argo CD CI/CD adapter for
[Datadouble](https://datadouble.tightlinesoftware.com/), and the Helm chart
(`chart/`) that runs Datadouble's jobs on Kubernetes.

## Writing Applications

```
datadouble ci init --system argocd --job build,promote,prune,lock \
    --spec datadouble/shop.yml --runner datadouble-prod --work /srv/datadouble/work
datadouble ci init --system argocd --job fetch,provision,release,prune,activate \
    --spec datadouble/shop.yml --runner datadouble-dev
```

`--runner` sets the namespace the jobs run in. Each call writes one Argo CD
Application, `argocd/datadouble-<spec>-<side>.yaml`, which installs the chart
from this repository at the release's tag, and names the release's image in
its values. Its values hold the jobs and a
copy of the spec, every spec file it extends, and its catalog lock, so
generate it again after changing any of them. The response lists what to set
up:

- **A PersistentVolumeClaim** named `datadouble` in the namespace. Every path
  in the spec (stores, staging, copies, the work directory) lives on it,
  mounted at the same path in every pod, as the `kubernetes` runtime needs,
  so they must share one directory, which `ci init` checks. Leave the spec's
  `runtime.kubernetes.namespace` out: the engine pods then start in the
  namespace of the job's pod, each side's own, so one spec serves both
  sides. A namespace that is set must be `--runner` for jobs that start
  engines, or `ci init` refuses. Its storage must support file locks, since
  a build locks its generation's work directory and `prune` respects the
  lock; on NFS, mount without `nolock` so pods on different nodes see each
  other's locks ([prune](https://datadouble.tightlinesoftware.com/ci-cd/#prune)).
- **Each claim the runtime's `claims` lists that this side's jobs use,** if
  any. A job's pod mounts each claim its paths are on, at its own `mount`; a
  pod that runs a follower after its leader (`promote` after `build`) mounts
  both jobs' claims. Engine pods never mount them, so only paths no
  engine touches belong there, such as `promote`'s export directory. A path
  on one of them need not be under the `datadouble` claim's directory.
- **Which nodes the pods run on,** when the side's nodes carry a taint or
  only some of them can reach the source, a store or a model server. The
  runtime's `node`, `node_selector` and `tolerations` become every pod's
  `nodeSelector` and `tolerations`, CronJobs' and request hooks' alike, as
  they do for the engine pods (decision 186). The values carry them as
  `nodeSelector` and `tolerations`. The Kubernetes adapter's README explains
  the settings.
- **A Secret,** `datadouble-<spec>`, holding the environment variables the
  jobs read secrets from, one key each. Each job reads only its own.
- **The boundary mark,** in production namespaces only: a ConfigMap named
  `datadouble-boundary` with `DATADOUBLE_BOUNDARY=inside` (decision 98).

The chart creates the side's service account, `datadouble-<spec>-<side>`,
with a Role for engine pods and, on the non-production side, a ClusterRole
for `k8s-pv`'s PersistentVolumes. Where an administrator manages service
accounts and RBAC instead, `--service-account NAME` makes the pods run as an
existing account in the namespace (the values' `serviceAccount`). The chart
then creates no account, Role or binding, and the response lists the rights
that account needs (decision 172). This also suits a spec tried under
another name, whose jobs can run as the side's usual account.

With `--manual`, for trying a branch's jobs, every CronJob is suspended and
no job runs as a later step of another, so each runs only when someone
starts it with `kubectl create job --from`. Request hooks still make and
release on-demand copies. The Application, its Helm release, CronJobs,
service account and spec ConfigMap are named
`datadouble-<spec>-<side>-manual`, so they sit beside the real jobs'
Application rather than replacing it. Keep one branch's manual Application
per namespace at a time.

`--library-remote URL` makes the Application install the chart from a mirror
of this repository instead, for an Argo CD that can't reach GitHub. The
mirror must hold the release's tag, with `ci/kubernetes/chart` in it, and
Argo CD must have the repository's credentials if it needs them.

The chart in the repository has no version of its own: its `Chart.yaml` says
`0.0.0`, since only the release tag holds the version (decision 165). The
Applications don't depend on it, because their values name the image. Each
GitHub release also has the chart packaged with its version,
`datadouble-<version>.tgz`, for installing with Helm directly; its `image`
defaults to that release's image. Installing the chart from the repository
with Helm needs `image` set, or Helm refuses to render it.

### Where jobs find the spec

By default the Application's values carry the spec, the specs it extends
and its lock, and the chart mounts them from a ConfigMap of its own. To
keep the spec's directory in a ConfigMap you manage instead, so that a
changed spec needs no new Application (see [where jobs find the spec](https://datadouble.tightlinesoftware.com/ci-cd/#where-jobs-find-the-spec)):

```
datadouble ci init --system argocd --job fetch,provision \
    --spec datadouble/shop.yml --runner datadouble-dev \
    --spec-source mounted --spec-dir /etc/datadouble-spec --spec-config-map shop-spec
```

The ConfigMap, in the side's namespace, has one key per file name: the
spec, the specs it extends and its lock, all directly in one directory. The
chart mounts it read-only at `--spec-dir` (the values' `spec.configMap`)
and renders no spec ConfigMap of its own. `--spec-source git` fails: nothing
in the chart clones a repository.

## Jobs

Each job is a CronJob, `datadouble-<spec>-<side>-<job>`, scheduled in UTC, or
suspended when it has none. Start one by hand with `kubectl create job
--from=cronjob/...`. A job that follows another runs as a later step of that
job's pod, so `promote` runs after a successful `build`, and a pool's
`provision` after `fetch`; each also has its own CronJob for running alone.
A Job runs a failed pod once more (`backoffLimit: 1`), which resumes a
failed build's generation, but a failed follower fails the Job at once
(`podFailurePolicy`): running the pod again would run its leader again, so
a build whose `promote` was refused would build, and notify, twice. Run the
follower's own CronJob once its problem is fixed.
`activate` reads its generation, and `prune` its dry run, from the values
(`generation`, `dryRun`).

A retried pod keeps its Job's name, which is the run's retry key, so a build
that fails part way resumes on Kubernetes' own retry.

## Re-locking the catalog

The `lock` job (`--job lock`, on the production side with `build`) has no
schedule; start it with `kubectl create job
--from=cronjob/datadouble-<spec>-production-lock`. It runs `datadouble lock
--output datadouble-lock`, into an `emptyDir`, against the lock in the
Application's values. Kubernetes keeps no job artifacts, so the job prints the
new lock (named after the spec, such as `shop.lock`) and `changes.txt` to its
log (`kubectl logs`), each after a `==> <path> <==` line, and its termination
message carries `fingerprint` and `changes`, their number. It never commits:
check every new or changed column for personal data, commit the lock beside
the spec, and generate the Application again so its values carry the new lock.
A lock contains names, types and versions, never values (decision 123).

## On-demand copies

A request's copies are Argo CD hooks. An Application whose values set
`owner` renders only those: a PreSync Job that makes the owner's copies, and
a PostDelete Job that releases them when the Application is deleted. The
hooks use the non-production Application's service account and spec, so a
request's Application goes in the same namespace, with the same `name`
value. Make one per pull request with an ApplicationSet:

```yaml
apiVersion: argoproj.io/v1alpha1
kind: ApplicationSet
metadata:
  name: datadouble-shop-requests
  namespace: argocd
spec:
  generators:
    - pullRequest:
        github:                                # or your source host's generator
          owner: example
          repo: shop
  template:
    metadata:
      name: 'datadouble-shop-pr-{{number}}'
      finalizers: [resources-finalizer.argocd.argoproj.io]
    spec:
      # The non-production Application's spec, with:
      #   source.helm.releaseName: 'shop-pr-{{number}}'
      #   source.helm.valuesObject.owner: 'pr-{{number}}'
```

## Outcomes

A Kubernetes Job succeeds or fails; it has no warning state. A warning
succeeds and says so in the log and in the container's termination message,
which holds the outputs (`outcome`, `generation`, `error`; `fingerprint` and
`changes` for `lock`). Nothing is kept anywhere else.

## Notifications

The spec's `notify` section configures notifications for jobs that fail,
warn or recover. Each step names its job (`--ci-job`), so Datadouble posts the spec's webhooks
itself after each step's command; a Job has no web page, so `run_url` is
null. A Job runs a failed pod once more (`backoffLimit: 1`), and each attempt
posts, so a failure usually notifies twice; a failed follower is not run
again (see [Jobs](#jobs)), so it, and the leader before it, notify once. Put
the webhook's variable in the side's Secret like the others. For a recovery
webhook, each step records its last outcome on the claim, in the work
directory on the production side and in staging on the other, so an attempt
that succeeds after a failed attempt of the same Job posts a recovery. A webhook that cannot be reached is a warning line in the log; the Job's
result is unchanged.

Kubernetes Jobs have no mail mechanism, so `ci init` fails for `notify`'s
email, by name; list a webhook to a service that mails the team instead. A
Job that fails before Datadouble starts (an image that cannot be pulled, a
missing claim or Secret, a pod stopped at its deadline) posts nothing, so
`ci init` asks you to alert on failed Jobs in the namespace with the
cluster's monitoring, such as kube-state-metrics' `kube_job_status_failed`.
