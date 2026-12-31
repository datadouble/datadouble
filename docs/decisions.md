# Decision log and open questions

This page records the decisions that shape Datadouble, in the order they were
made. Look here when you want to know why Datadouble works the way it does, or
whether a question has already been settled. Open questions, when there are
any, are listed at the end.

## How to read this log {#how-to-read}

Each decision has a number and a section of its own. The section says two
things:

- **Decided:** what was decided.
- **Why:** the reason for it.

The numbers follow the order the decisions were made in, and they never
change. Other pages cite decisions by number ("decision 131") and link to them
as `decisions.md#decision-131`.

A later decision sometimes changes part of an earlier one. When that happens,
both decisions say so. The earlier one has a note under its title naming the
later decision. The later one ends with a line such as "Amends decision 54."
These notes use a few words with set meanings:

- **Amends:** changes part of the earlier decision. The rest still stands.
- **Refines:** makes the earlier decision more precise without reversing it.
- **Supersedes** (or **replaced by**): the later decision takes the place of
  the earlier one, or of the part the note names.

So to find the current rule on a subject, read the decision and then follow
its notes forward.

## Decided

### 1. Datadouble as the name {#decision-1}

**Decided:** The project is named **Datadouble**.

**Why:** The name describes the job: a realistic stand-in for real data. The
name is also free on PyPI, npm and GitHub.

### 2. Pluggable adapters for every step {#decision-2}

**Decided:** Every step's work that is specific to one system is done by a
pluggable adapter. The core holds the general logic, such as subset planning,
anonymization rules and verification checks. There are six kinds of adapter:

- engine adapters, which extract, load, transform, package and restore for
  one engine;
- storage adapters;
- replicate adapters;
- announce adapters;
- container runtime adapters;
- CI/CD adapters.

**Why:** Breadth of engines is a core goal.

### 3. Minimum set of supported systems {#decision-3}

**Decided:** Datadouble supports at least these systems:

- PostgreSQL
- MySQL
- SQL Server
- Oracle
- Redis
- MongoDB
- Salesforce

**Why:** Production systems use many engines, and a team needs copies
of every engine it runs.

### 4. Subsetting planned up front {#decision-4}

**Decided:** Subsetting is planned up front, and the plan is pushed down into
extract.

**Why:** Sources can be terabytes.

### 5. One consistent snapshot for all reads {#decision-5}

*Amended by [decision 129](#decision-129).*

**Decided:** All reads in a run share one consistent snapshot, where the
engine allows it.

**Why:** It keeps the integrity of filtered tables.

### 6. JSON interface first, CLI as a thin layer {#decision-6}

**Decided:** The primary interface is JSON in and JSON out. The CLI is a thin
layer over it.

**Why:** The two interfaces cannot drift apart.

### 7. Resumable, chainable stages with manifests {#decision-7}

**Decided:** Stages write artifacts with manifests. Runs are resumable and
chainable.

### 8. Jailer `.jm` support {#decision-8}

*Refined by [decision 81](#decision-81).*

**Decided:** Datadouble supports Jailer's `.jm` files natively. It also has a
converter, which fails on a schema mismatch.

**Why:** You design the subset in Jailer and run it repeatedly in Datadouble.

### 9. Excludes by glob {#decision-9}

*How globs match names is amended by [decision 128](#decision-128). The shape of `exclude` is amended by [decision 409](#decision-409).*

**Decided:** Objects can be excluded by schema or table glob.

### 10. Strict mode {#decision-10}

*Amended by [decision 130](#decision-130). Refined by
[decision 123](#decision-123).*

**Decided:**

- The `strict` setting takes `off`, `tables` or `columns`. The default is
  `columns`.
- Removed or changed objects always fail, whatever the setting.

**Why:** Unknown tables and columns are the usual way personal data (PII)
leaks.

### 11. Containers and sample data for every engine {#decision-11}

**Decided:** Every engine has containers and sample data. Salesforce uses
recorded interactions plus a fake org.

**Why:** Local development needs them.

### 12. One repository, separately published adapters {#decision-12}

**Decided:** All the code lives in one repository. Each adapter is published as
a separate package.

**Why:** The adapter interface will change heavily before 1.0.

### 13. Repository private during planning {#decision-13}

*Superseded by [decision 31](#decision-31).*

**Decided:** The repository stays private during planning.

### 14. MIT licence {#decision-14}

**Decided:** The licence is MIT.

**Why:** Maximum ease of adoption.

### 15. Tier 1 CI/CD adapters {#decision-15}

**Decided:** The Tier 1 CI/CD adapters are GitHub Actions, GitLab CI, Jenkins
and Argo CD. Each one is tested end to end.

**Why:** Datadouble mostly runs inside other teams' pipelines.

### 16. Lifecycle split into jobs {#decision-16}

*The `announce` stage's name is set by [decision 44](#decision-44). The
`lock` job is added by [decision 123](#decision-123).*

**Decided:** The lifecycle is split into jobs, and the jobs use new stages and
operations:

- jobs: `build`, `promote`, `fetch`, `provision`, `release`, `prune`,
  `activate`;
- stages: `promote`, `fetch` and `announce`;
- operations: `release`, `prune` and `activate`.

**Why:** Jobs run in different environments, on different schedules, with
different credentials.

### 17. The single production crossing {#decision-17}

**Decided:**

- Everything up to `verify` runs where `extract` runs.
- `promote` into an export store is the only step that crosses out of
  production. It refuses unverified images.
- Non-production pulls from the export store only.

**Why:** Raw extracts and working databases contain real personal data.

### 18. CI/CD adapters stay thin {#decision-18}

*Refined by [decision 123](#decision-123).*

**Decided:** CI/CD adapters contain no pipeline logic. They never put data
artifacts in CI artifact storage.

**Why:** The first part has the same reason as the thin CLI
([decision 6](#decision-6)). The second is because CI storage is often outside
production.

### 19. No builds on vendor-hosted runners {#decision-19}

*Refined by [decision 98](#decision-98).*

**Decided:** `build` refuses to generate or run on vendor-hosted runners.

**Why:** This keeps production data from being pulled onto a vendor's
machines.

### 20. Verify after package, against a scratch restore {#decision-20}

**Decided:** `verify` runs after `package`, against a scratch restore of the
image.

**Why:** It verifies the artifact that ships, including that it restores.

### 21. Run outcomes {#decision-21}

**Decided:**

- A run ends in success, warning or failure.
- Anything that could leak personal data is a failure.
- There is no continue-on-error switch.

**Why:** Operators need a way to say "fix this soon" without weakening the rule
that Datadouble fails loudly.

### 22. Image identity, channels and summaries {#decision-22}

*Its "target engine version" is amended by [decision 120](#decision-120). The
image summary's name is set by [decision 45](#decision-45).*

**Decided:**

- An image is identified by spec, engine, target engine version and
  generation.
- Images are addressed through channels.
- Image summaries can be read without downloading the image.

**Why:** This gives cheap change detection, rollback, and test channels that
can't replace live images.

### 23. Pool and on-demand replication {#decision-23}

**Decided:** `replicate` supports two modes:

- pool mode, which keeps N unclaimed copies and recycles them by generation;
- on-demand mode.

A copy is either a volume or an instance.

**Why:** Large images copy more slowly than people will wait. Small ones suit
per-request copies.

### 24. Agent skills {#decision-24}

**Decided:** Datadouble has agent skills, in the Agent Skills format, for each
job, for the spec, and for a whole pipeline. They ship in this repository, both
as a Claude Code plugin and as plain skill directories.

**Why:** Agents increasingly do pipeline setup. Skills make that setup
repeatable.

### 25. Skills contain no logic {#decision-25}

*Refined by [decision 105](#decision-105).*

**Decided:**

- Skills contain no logic. All files come from `datadouble` commands.
- Skills never weaken safety settings.
- Skills never handle secrets.

**Why:** The no-logic rule has the same reason as the thin CLI
([decision 6](#decision-6)). The safety rule is because an agent must not trade
safety for a passing run.

### 26. This repository is the marketplace and the plugin {#decision-26}

**Decided:** This repository is both the Claude Code marketplace and the
plugin. There is no separate marketplace repository and no packaging step.

**Why:** Skills stay versioned with the CLI and cannot drift. An org-wide
marketplace can later reference this repository by tag.

### 27. Python as the implementation language {#decision-27}

**Decided:** Datadouble is written in Python.

**Why:** Python has mature drivers for every target engine, and the Faker
ecosystem. Because the interface is JSON, callers in other languages are
unaffected.

### 28. Strict static typing {#decision-28}

**Decided:**

- CI runs `mypy --strict` and `pyright` in strict mode.
- `ruff` runs with annotation rules.
- There are no stringly-typed values.

**Why:** Untyped dicts and magic strings make adapters hard to extend. Types
catch interface breaks before runtime.

### 29. Engine-native expressions and declared hook columns {#decision-29}

**Decided:**

- Anonymization strategies include engine-native expressions as column rules:
  SQL, MongoDB aggregation, Painless and Lua.
- `after_transform` hooks that rewrite personal data declare the columns they
  rewrite.

**Why:** An expression is often the simplest rule. Declaring the columns keeps
per-column hashes, reports and strict-mode resolution working.

### 30. Version 1 scope {#decision-30}

**Decided:** The scope of version 1 is [the v1 plan](v1-plan.md).

**Why:** Prove the core on one engine, then go wide in one long run.

### 31. Everything public {#decision-31}

**Decided:** Everything is public: this repository, the documentation site and
the example repository. The trademark and domain check is not a gate.

**Why:** Openness over caution, for an MIT project.

Supersedes [decision 13](#decision-13).

### 32. Copyright and licence on every file {#decision-32}

**Decided:** The copyright is "(c) 2026- Tight Line LLC", under the MIT
licence. Every source file carries a copyright line and
`SPDX-License-Identifier: MIT`.

**Why:** Ownership and licence are clear on every file.

### 33. Signed golden images {#decision-33}

**Decided:** `build` signs golden images with cosign. `promote` and `fetch`
verify the signature. [Decision 58](#decision-58) says how.

**Why:** Non-production can check that an image came from the production
pipeline.

### 34. Elasticsearch and OpenSearch {#decision-34}

*Refined by [decision 96](#decision-96).*

**Decided:** The supported engines add Elasticsearch and OpenSearch, as
separate adapters.

**Why:** Their APIs and clients have diverged since the fork.

### 35. Filesystem engine adapter {#decision-35}

*Refined by [decision 97](#decision-97).*

**Decided:** There is a filesystem engine adapter:

- `find` expressions select the files;
- shell commands do the cleanup;
- a files PII scan is mandatory.

**Why:** Rows often refer to file trees. Those files are needed alongside the
databases, and they may hold personal data.

### 36. Salesforce tests against the fake org {#decision-36}

**Decided:** Datadouble's tests run the Salesforce adapter against a fake org
and recorded cassettes. Cassettes are recorded separately, outside the test
run, against a development org.

**Why:** The test run never holds org credentials.

### 37. The changelog {#decision-37}

**Decided:**

- `CHANGELOG.md` uses the Keep a Changelog format, with an `[Unreleased]`
  section.
- Every user-visible change and every security fix gets an entry.
- The release script refuses to tag while `[Unreleased]` is empty.

**Why:** Users learn what an upgrade changes. Security-only releases are
possible, and explained.

### 38. Packages released together until 1.0 {#decision-38}

**Decided:** Until 1.0, all packages are versioned and released together, with
one changelog.

**Why:** There is one release gate and one changelog while the adapter
interface is still changing. Independent versions can follow once it is
stable.

### 39. YAML or JSON specs, one schema {#decision-39}

*(Refined by [decision 143](#decision-143).)*

**Decided:** Specs are accepted as YAML or JSON. Both are validated against one
JSON Schema, generated from the typed models.

**Why:** YAML suits people editing by hand, and JSON suits programs. One schema
keeps the two identical.

### 40. Golden image formats {#decision-40}

**Decided:**

- The spec chooses the golden image formats, `physical` and `logical`, in
  `package.formats`. The CLI can override the choice.
- If the spec leaves it out, Datadouble builds every format the engine
  supports.
- An unsupported format fails the plan.

**Why:** Builds stay reproducible from the spec and manifest, and no engine
silently falls back to another format.

### 41. Several images from one build {#decision-41}

*Amended by [decision 129](#decision-129). Refined by
[decision 131](#decision-131).*

**Decided:** One build can produce several images, through named groups in
the spec:

- the extract is shared;
- each group gets its own working database;
- all images from a build share a generation;
- image identity includes the group.

**Why:** A build can make small images that are easy to reason about, plus
combined ones. They all come from one snapshot, without merging images later.

### 42. Jenkins shared library {#decision-42}

**Decided:** In v1, the Jenkins integration is a shared library. A Jenkins
plugin is a possible later addition.

**Why:** This avoids a Java plugin build and hosting process until users ask
for it.

### 43. Documentation site generated from the docs {#decision-43}

**Decided:** The documentation site is generated from `docs/*.md`. The Design
and Project sections are live from M0. The Using Datadouble section is added in
M10.

**Why:** The docs stay the single source of truth, and the public site shows
the design before there is software to document.

### 44. The `announce` stage name {#decision-44}

**Decided:** The stage that tells consumers where clones can be accessed, as
volumes or connection parameters, is named `announce`. Its adapters are announce
adapters.

**Why:** The stage never writes data. The name "publish" was rejected because
it read as writing database dumps into targets such as Secrets or Vault.

Amends [decision 16](#decision-16).

### 45. The image summary name {#decision-45}

**Decided:** The small file stored next to each image, which `fetch` reads
without downloading the image, is called the **image summary**.

**Why:** The name "sidecar manifest" was rejected because "sidecar" suggested a
Kubernetes sidecar container.

Amends [decision 22](#decision-22).

### 46. Zensical for the documentation site {#decision-46}

*Amended by [decision 136](#decision-136).*

**Decided:** The documentation site is built with Zensical, pinned to an exact
version.

**Why:** Material for MkDocs reached end of life on 5 November 2026. Zensical
is its successor from the same team. It is MIT-licensed, Python-based and
actively maintained, but still before 1.0.

### 47. `make`, `uv` and the root `pyproject.toml` {#decision-47}

**Decided:**

- Development tasks run through `make`.
- Python tooling runs through `uv`.
- Tests and lint configuration live in the root `pyproject.toml`.

**Why:** CI and people share one entry point.

### 48. Supported Python versions {#decision-48}

**Decided:**

- Python 3.13 is the minimum supported version and the type-checking target.
- CI runs the unit tests on every later release: 3.14 and 3.15 now, with new
  ones added as they come out.
- The container images run 3.15. Moving them to a new release is a deliberate
  change, not a Dependabot update.

**Why:**

- Installs from PyPI work on older CI runners and workstations.
- The images get the newest interpreter.
- The test matrix shows which dependencies lag a new release.

### 49. Working databases as throwaway servers {#decision-49}

*The binaries requirement is superseded by [decision 72](#decision-72). How
working servers are reached is set by [decision 74](#decision-74).*

**Decided:**

- Working databases are throwaway database servers. The engine adapter starts
  them in scratch space, one per image group.
- For PostgreSQL, a working database is a cluster of its own in scratch
  space.
- The machine that builds images needs the server binaries of the version the
  images are built for, and the source's extensions.

**Why:** Nothing shared holds personal data, and there is no server to
provision. A physical image is the stopped server's files.

### 50. Image archives and store layout {#decision-50}

*Amended by [decision 175](#decision-175).*

**Decided:**

- Each format of an image is its own gzip tar archive. It holds the engine's
  files and the build manifest.
- For each generation, a store holds a directory named as decision 175
  describes, with `<format>.tar.gz` for each format, `summary.json` and
  `verify.json`.

**Why:**

- Consumers download only the format they use.
- gzip is in every supported Python.
- Verification runs after packaging, so its report sits beside the archives
  rather than in them.

### 51. Nested strategy and followed child edges {#decision-51}

**Decided:** The nested strategy (A) treats rows reached through a followed
child edge as already having their parent, when the reference targets a key.
True recursions run with the keys strategy (B). A true recursion is a cycle, a
self-reference, or children that pull in further parents.

**Why:** Otherwise every followed child edge would make strategy A cyclic. Both
strategies still choose the same rows.

### 52. What version 1 refuses to anonymize {#decision-52}

**Decided:** Version 1 refuses to:

- anonymize primary key or foreign key columns;
- `drop` on a virtual reference with `when`;
- `stub` or `drop` on a reference that leaves its image group (use `null` or
  `requires:` instead).

**Why:** Each of these needs integrity handling that cannot be verified yet.
Failing the plan is safer than guessing.

### 53. Runs, generations and the work directory {#decision-53}

**Decided:**

- A run belongs to a generation.
- The run's work directory (`--work`, default `.datadouble`) holds every
  stage's artifacts and manifests.
- `--resume GENERATION` continues the run, skipping stages whose input hashes
  match.

**Why:** Resume needs a stable anchor time and anonymization key. The work
directory is production scratch space and never leaves production.

### 54. No data values in messages {#decision-54}

*Amended by [decisions 121](#decision-121), [139](#decision-139) and [158](#decision-158).*

**Decided:** Messages from engines and stores name objects, codes and states,
but never data values. PostgreSQL messages have quoted strings redacted. S3
errors give only the error code.

**Why:** Error messages reach CI logs, which are outside production.

### 55. The PII scan {#decision-55}

**Decided:**

- The PII scan flags emails, card numbers, US SSNs and formatted phone
  numbers.
- It does not flag reserved example domains and documentation ranges. The
  anonymizer uses these for every contact value it generates.
- Reports carry counts per column, never values.

**Why:** A report must not repeat the personal data it found. Generated values
must not fail their own verification.

### 56. S3 test service and sample datasets {#decision-56}

*Fixture storage is amended by [decision 78](#decision-78).*

**Decided:**

- The S3 test service is SeaweedFS, in the Compose default group.
- Sample datasets are not committed. They are fetched at image build, at a
  pinned commit and SHA-256. The dataset is Pagila v4.1.2, under the
  PostgreSQL License.

**Why:**

- MinIO no longer publishes community images.
- Every integration run covers the S3 adapter.
- The repository stays small while the data stays pinned.

### 57. Non-production settings in the same spec {#decision-57}

**Decided:** The non-production side is configured in the same spec as the
build, under `signing`, `trust`, `promote`, `fetch`, `replicate`, `announce`
and `prune`. Each adapter is given as a one-key mapping, like `store`.

**Why:** One file describes an image's whole life. The spec holds no secrets,
so non-production can read it.

### 58. How images are signed {#decision-58}

*Amended by [decisions 148](#decision-148) and [175](#decision-175).*

**Decided:**

- cosign signs the image's summary, without its signature field. The summary
  names every archive's SHA-256.
- The Sigstore bundle is stored as `sigstore.json` in the generation's directory.
- The spec gives a key as a secret reference (`{env: NAME}` or `{file: PATH}`), and
  cosign gets it as `env://NAME` or a path.
- Keyless signing works through the CI system's identity.
- The transparency log is on unless it is turned off.

**Why:** The signature covers the image's contents without signing gigabytes.
Datadouble never holds key material.

### 59. `fetch` skips staged generations {#decision-59}

**Decided:** `fetch` skips a generation that is already staged, whether it is
active or not.

**Why:** A rollback with `activate` then holds until a newer generation is
promoted. The next scheduled fetch does not undo it.

### 60. Claiming pool copies {#decision-60}

**Decided:**

- Outside Kubernetes, consumers take a pool copy with
  `datadouble claim --owner`.
- Replicate adapters that can see claims themselves report them. For example,
  a bound PersistentVolume is claimed, and a released one is returned and
  removed.

**Why:** Pool mode needs a claim step everywhere. Kubernetes already has one.

### 61. The `k8s-pv` replicate adapter {#decision-61}

*Amended by [decisions 124](#decision-124) and [149](#decision-149).*

**Decided:** `k8s-pv` is a replicate adapter. Each copy is a directory and a
PersistentVolume. The volume, with its labels, is also the announcement, so
there is no separate `k8s-pv` announce adapter.

**Why:** Creating the volume is what makes the copy usable on Kubernetes, and
the volume's phase is how claims are seen.

### 62. Instance copies {#decision-62}

*Amended by [decision 121](#decision-121).*

**Decided:**

- An instance copy runs the engine's server in a container, on a volume copy,
  as the engine adapter describes it (`ServerPlan`).
- Each copy gets a generated password. The password is passed through the
  environment, not a command line.
- Only `dotenv`, `k8s-secret` and `vault` receive credentials.

**Why:** Any engine can be served without the replicate adapter knowing about
it. Copy credentials stay out of job outputs and process lists.

### 63. btrfs copies {#decision-63}

**Decided:** btrfs copies are subvolumes filled with reflinked copies of the
staged image. They are not snapshots of a base subvolume.

**Why:** Copies are as cheap as snapshots, the adapter keeps no state, and
staging stays plain directories.

### 64. Test services and pinned tools {#decision-64}

*The Compose default group and Docker-in-Docker in CI are amended by
[decision 88](#decision-88).*

**Decided:**

- Docker-in-Docker and OpenBao join the Compose default group.
- k3s (`k8s`) and a loop-mounted btrfs (`btrfs`) are opt-in groups. They need
  privileged containers, and each has its own CI job.
- cosign, kubectl and the Docker CLI are pinned in the test image.
- Stand-in scripts let unit tests cover the code that drives those tools.

**Why:** Real tools prove the behavior. The stand-ins keep coverage complete on
any machine.

### 65. MongoDB tables and columns {#decision-65}

**Decided:**

- A MongoDB collection is a table, and a dotted field path is a column.
- Columns come from a sample of documents (`sample`, default 1000), merged with
  any `$jsonSchema` validator.
- Sampled fields are nullable, except `_id`.
- A field seen with several BSON types has kind `other`.

**Why:** MongoDB has no schema to read. A validator is the closest thing to
one, and sampling finds what the validator leaves out. So strict mode still
sees every field in use.

### 66. MongoDB snapshot reads {#decision-66}

**Decided:**

- MongoDB extract reads inside one snapshot session (`snapshot: true`). It
  needs a replica set or a sharded cluster.
- Collection and index listings run outside the session, because sessions do
  not support them.
- Once the session is open, extract lists the collections again and compares
  the catalog's fingerprint with the plan's.

**Why:** A snapshot session is MongoDB's consistent point-in-time read.
Checking the fingerprint catches a schema change between the listing and the
reads.

### 67. MongoDB query language in the spec {#decision-67}

**Decided:**

- For MongoDB, seeds, `when` clauses and `where` conditions are query filters
  in Extended JSON. `":as_of"` stands for the plan's anchor time.
- An `expression` rule is an aggregation expression.
- An assertion is `{"collection": ..., "pipeline": [...]}`. Its result
  documents are failures.

**Why:** Each piece is MongoDB's own language, as SQL is for the relational
engines. The anchor time keeps seeds stable across resumes.

### 68. No hooks or nested strategy on MongoDB {#decision-68}

**Decided:** Engines declare in their capabilities whether they run hooks.
MongoDB runs neither hooks nor the nested strategy (A). So MongoDB builds with
the keys strategy (B), and plans with hooks fail.

**Why:** MongoDB cannot evaluate another collection's selection inside a
query. A script language for hooks would be a second, unverified anonymizer.

### 69. MongoDB in the test image {#decision-69}

*Where MongoDB's server and tools run is set by
[decision 72](#decision-72).*

**Decided:**

- The test image holds no MongoDB software. The server and its tools run in
  the official `mongo` image.
- The Compose `mongodb` service runs that image, pinned by digest, as a
  one-member replica set. It is seeded with a generated cinema database.

**Why:**

- Snapshot reads need a replica set ([decision 66](#decision-66)).
- Generating the data keeps its licence clear.

### 70. Hash replacements the PII scan would flag {#decision-70}

**Decided:** If the PII scan would flag a hash replacement, the replacement is
retried with the next attempt. This can happen because a hex digest can hold a
Luhn-valid digit run.

**Why:** A hash must never fail its own image's verification.

### 71. SonarCloud quality gate blocks merges {#decision-71}

*(Where its coverage comes from is amended by [decision 88](#decision-88).)*

**Decided:** The required `sonar` job enforces the SonarCloud quality gate. The scan waits for the gate (`sonar.qualitygate.wait`) and fails the job when the gate fails.

Coverage roots are `src` directories. `scripts/check_coverage.py` fails the job if the coverage report names any analysed file more than once, or not at all.

**Why:** A red gate must block a merge. Dependabot pull requests run without the Sonar token, so requiring the SonarCloud app's own check would block them.

A report keyed by package-relative names (`__init__.py`) silently merged files and scored them as uncovered.

### 72. Engine software runs in vendor images {#decision-72}

*(Amended by [decision 129](#decision-129).)*

**Decided:** Engine software runs in the engine vendor's container images, never beside Datadouble. This covers working databases, restores for verification, and tools such as `pg_dump` and `mongorestore`.

- The default image is the vendor's official image of exactly the source's version (`postgres:<version>-trixie`, `mongo:<version>`). A dump from a newer minor release can hold what an older server rejects.
- A source's `image` (`sources.<name>.image`) overrides the default.
- The published `datadouble` image contains Datadouble, its adapters, the `docker` command, `kubectl` and cosign. It contains no engine software.

**Why:** Engine binaries tied Datadouble to one host's packages and versions. SQL Server and Oracle ship only as images in practice. The vendor's image matches the source's version and carries its own tools.

This supersedes [decision 49](#decision-49)'s requirement that the build machine hold server binaries. It also amends [decision 69](#decision-69): the test image carries no MongoDB server or tools.

### 73. Container runtimes are adapters {#decision-73}

*(Amended by [decisions 86](#decision-86), [124](#decision-124), [126](#decision-126), [133](#decision-133) and [186](#decision-186).)*

**Decided:** Container runtimes are adapters (`datadouble.runtimes`). The spec's `runtime:` chooses one:

- `docker` drives any Docker-compatible daemon with the `docker` command.
- `kubernetes` runs pods with `kubectl`.

Containers see their paths at the same absolute path as Datadouble does. That is a bind mount, or the work claim mounted at the same path in every pod. Containers run as Datadouble's user and group.

**Why:** Builds must run on Kubernetes as well as on a host with Docker. Identical paths and one user let both sides share files without copying them or fixing ownership.

### 74. Working server credentials and network access {#decision-74}

*(Amended by [decision 121](#decision-121).)*

**Decided:**

- Working servers accept a password generated for each start. It is passed through the runtime's secret channel: the `docker` command's environment, or a Secret object made for the pod.
- Tools that need a working server run inside its container.
- Docker publishes server ports on `127.0.0.1` by default.
- Kubernetes connects to the pod's address, or through `kubectl port-forward` when Datadouble runs outside the cluster.
- Build-only credentials are removed before packaging.

**Why:** Working databases hold real personal data, so they are never open without authentication. Passwords never reach a command line or a pod spec.

Amends [decision 49](#decision-49): PostgreSQL's working clusters listen on the network, with a password, and have no Unix socket.

### 75. Cleaning up leftover containers {#decision-75}

*(Amended by [decision 187](#decision-187).)*

**Decided:** Containers are labelled with the stage directory they serve. Before a stage runs again, the core removes labelled leftovers through the runtime.

**Why:** With servers in containers, cleaning up after an interruption no longer depends on the engine.

### 76. Milestone 4 in two pull requests {#decision-76}

*(Amended by [decision 80](#decision-80).)*

**Decided:** Milestone 4 is split into two pull requests:

1. The container runtimes, with PostgreSQL and MongoDB moved onto them.
2. MySQL, SQL Server and Oracle.

**Why:** Each is reviewable and green on its own, and the new engines are built only on the container model.

### 77. One place runs external programs {#decision-77}

**Decided:** External programs run only through `datadouble.programs`. It uses no shell and passes arguments as a list. It holds the repository's only subprocess suppressions: one for a program that runs to the end, and one for a program that keeps running.

The number of checker suppressions must equal a budget in `pyproject.toml`. Adding a suppression raises the budget in review, and removing one lowers it.

**Why:** Suppressions had grown with every adapter that wraps a tool, mostly the same subprocess rule repeated. A budget makes each new one a visible decision, and otherwise lets the count only go down.

### 78. Constant Sakila test fixtures {#decision-78}

**Decided:** Test fixtures are committed and constant.

- Sakila is the sample data for MySQL, SQL Server and Oracle. It comes from jOOQ's collection (commit `e089a5b1`), which has it for every relational engine.
- `scripts/sakila_bulk.py` converted its rows once into per-table bulk-load files in `dev/sakila/`, with every contributor's BSD notice.
- A Compose `fixtures` service puts those files in a volume. The database containers mount it read-only and bulk-load it at start.
- Each engine's schema comes from the same collection at that commit.

**Why:** Tests need data that never changes. One dataset across the relational engines makes their results comparable, and it matches Jailer's Demo-Sakila model.

Sakila's insert scripts took 13 minutes to load, where the bulk files take seconds. Keeping the data out of images keeps it out of everything that is built and published.

Amends [decision 56](#decision-56).

### 79. The MySQL adapter {#decision-79}

*(The catalog is amended by [decision 128](#decision-128).)*

**Decided:** The MySQL adapter's catalog is the URL's database.

- **Extract.** Keys and rows are read in one `START TRANSACTION WITH CONSISTENT SNAPSHOT` connection. Rows are read unconverted, in `LOAD DATA`'s text format. `mysqldump` writes the schema and, separately, the triggers, with `DEFINER` clauses removed. The catalog fingerprint is checked inside the snapshot.
- **Load.** Load runs the schema, then `LOAD DATA` with foreign-key checks off, then the fallbacks, then the triggers.
- **Transform.** Transform sets triggers aside and keeps `ON UPDATE` columns, since MySQL can switch neither off per session.
- **Users.** Tools in a working server's container connect as `root` over its socket. A build user with a per-start password serves Datadouble, and it is dropped before the server stops.
- **SQL.** One helper composes all SQL from quoted identifiers, placeholders and spec SQL.

**Why:** MySQL has no exported snapshots, no versioned catalog and no session switch for triggers, so each is handled where it comes up. The vendor's own text format round-trips every type without conversion in Python.

### 80. Milestone 4 in five pull requests {#decision-80}

**Decided:** Milestone 4 is five pull requests:

1. Container runtimes (done).
2. MySQL.
3. The Jailer front end, with its Sakila key-set comparison.
4. SQL Server.
5. Oracle.

**Why:** Each engine and the Jailer front end are large enough to review on their own, and each stays green.

Amends [decision 76](#decision-76).

### 81. Jailer subsets {#decision-81}

**Decided:** A Jailer subset is a spec's `subset.jailer` (model and data model). It is translated against the live catalog at plan time. Alternatively, `import-jailer` imports it once as native settings.

The translation works like this:

- Unrestricted child directions become followed edges.
- `ignore` on a parent direction becomes `on_missing: null`.
- Equality associations become declared or virtual references.

In version 1, these features fail the plan by name: restriction conditions, non-equality joins, subject limits, parameters and column filters.

**Why:** Running a different subset from the one designed would be worse than refusing. The translated features cover the Sakila model the milestone compares, and each missing feature needs a native equivalent first.

Refines [decision 8](#decision-8).

### 82. Timeouts for CI jobs and tests {#decision-82}

**Decided:** Every CI job sets `timeout-minutes`, a few times its normal run. `scripts/check_workflows.py` enforces this in `make lint-workflows`. Every test fails after 10 minutes and shows its stack (`pytest-timeout`).

**Why:** A runner that stopped responding held a pull request's checks pending for over two hours under GitHub's six-hour default, with no log to show why.

### 83. SQL Server images, user and licence {#decision-83}

*(Amended by [decisions 86](#decision-86) and [107](#decision-107).)*

**Decided:** SQL Server working databases run in Microsoft's `mcr.microsoft.com/mssql/server` image.

- **Image.** The image matches the source's release and cumulative update, for example `2022-CU28-ubuntu-22.04`, read from `SERVERPROPERTY`. The build must match the source's build. A source on a security update (GDR) names its image in `sources.<name>.image`.
- **User.** SQL Server in that image runs only as its own uid and gid, 10001. So Datadouble must run as 10001:10001 (its image and the test runner do), and the adapter refuses otherwise.
- **`server`.** A source's `server` (`sources.<name>.server`) is a generic setting for working servers, and each engine adapter checks it. For SQL Server it carries `accept_eula: true`, without which the adapter refuses, and the edition (`Developer` by default). Other engines define their own `server` settings ([decision 107](#decision-107)).

**Why:** Microsoft tags images by update, not by build. The server will not start as another user, and running Datadouble as that user is simpler than changing ownership both ways. Accepting a licence is the operator's act, never Datadouble's.

### 84. SQL Server extract and load {#decision-84}

**Decided:**

- The SQL Server source must allow snapshot isolation.
- Extract reads keys, the schema and rows in one `SNAPSHOT` transaction, and runs nothing in a container.
- The server converts every value to text in a form it reads back exactly: hexadecimal binary, ISO 8601 times to 100 ns, and floats to 17 digits.
- Values are written as length-prefixed UTF-16 fields, with -1 for NULL. `BULK INSERT` loads them with a format file.
- Tables with types or features the adapter cannot copy exactly are refused by name until excluded. These are `sql_variant`, CLR and alias types, FILESTREAM, memory-optimized, temporal, partitioned and graph tables, and columnstore, XML, spatial or full-text indexes.

**Why:** Snapshot isolation is SQL Server's consistent read without locks. SQL Server's CSV reader cannot tell empty strings from NULL, and its Linux build accepts no code page. Length-prefixed Unicode text round-trips every supported type.

### 85. SQL Server schema scripting and images {#decision-85}

**Decided:** The SQL Server adapter scripts the schema from the catalog views, in phases:

1. Schemas and sequences.
2. Tables with keys, defaults and identity.
3. Indexes and checks, foreign keys, modules in dependency order, and triggers.

Each statement records the table and objects it needs. So a group's database leaves out whatever refers to tables the group lacks.

Modules keep their `ANSI_NULLS` and `QUOTED_IDENTIFIER` settings, and they are created as a user whose default schema is theirs.

Each working-database start is a new instance, whose system databases sit in a private directory. The database's files are attached and detached. So:

- a physical image is the database's data and log files, and carries no logins or server settings;
- a logical image is the schema and rows in extract's format.

**Why:** Microsoft publishes no image with a schema tool (`sqlpackage`), and [decision 72](#decision-72) keeps engine software out of Datadouble's image. Scripting the catalog is what such tools do. Refusing what is not scripted keeps a copy from silently differing.

### 86. Each engine's image owner {#decision-86}

*(Amended by [decision 121](#decision-121).)*

**Decided:** Each engine adapter declares `owner`: the `uid:gid` that serves a copy of its images in its vendor's image.

| Engine | `owner` |
|---|---|
| Official PostgreSQL, MySQL, MongoDB and Redis images | 999:999 |
| Elasticsearch | 1000:0 |
| OpenSearch | 1000:1000 |
| SQL Server | 10001:10001 |
| Oracle | 54321:54321 |

Datadouble runs as exactly that user and group to build, fetch and replicate the engine's images, and refuses otherwise. So a physical image's files belong from the start to the server that will open them, and no copy needs its ownership changed.

Datadouble's image works under any uid. The integration suite runs each engine's tests as its owner and combines their coverage.

**Why:** The engine and Datadouble share every file they hand each other, and the engines create their files readable only by their owner. SQL Server and Oracle run only as their own users. A `btrfs` or `k8s-pv` copy keeps the owner it was built with, so a physical image built as anyone else could not be served.

Amends [decisions 73](#decision-73) and [83](#decision-83).

### 87. The Oracle adapter {#decision-87}

**Decided:**

- **Catalog.** The catalog is the connection's `schemas`, by default the connecting user's own.
- **Extract.** `DBMS_METADATA` scripts the schemas just before a `READ ONLY` transaction reads keys and rows. The catalog is checked inside that transaction. The server converts values to text it reads back exactly.
- **Working databases.** Each working database is a pluggable database (PDB) whose datafiles live in the stage directory. For each stage it is plugged into a throwaway Oracle Database Free container, and unplugged before the container stops.
- **Images.** A physical image is the PDB's datafiles and manifest. A logical image is the scripted schema and the rows.
- **Server image.** Working databases and the test source use the full Oracle Database Free image of exactly the source's version. The `-lite` image decompresses its pre-built database on every start (78 s against 38 s), and it leaves out XML DB, which `DBMS_METADATA` needs.
- **Users.** Each schema becomes a user without a password in the copy. Grants and other users are not copied.

**Why:** `DBMS_METADATA` is Oracle's own schema tool and needs no server-side files, while Data Pump writes on the source's server. A read-only transaction is consistent without flashback privileges.

Plugging moves only the PDB, a few hundred megabytes, where the container database is 4 GB. A start costs about 35 s of Oracle's own startup.

### 88. Integration tests run in groups {#decision-88}

*(Amended by [decisions 89](#decision-89) and [189](#decision-189).)*

**Decided:** The integration suite runs in groups, listed in `tests/integration-groups.txt`. Each group has its own user, Compose services and test paths, and each is its own CI job, run in parallel.

- `make test-group` runs one group, and `make test-integration` runs all of them.
- In CI, the tests drive the runner's own Docker daemon (`compose.host.yaml`). Developers' machines keep Docker-in-Docker by default.
- Each group keeps its coverage data. A job with the required name `Integration coverage` combines it and applies the 100% gate.
- `sonar` scans that combined report instead of running the suite again.
- The test image is built with GitHub's build cache. Engine images are pulled from their registries.

**Why:** One job ran every engine's tests in sequence and Sonar ran them all again, so a pull request took 27 minutes, and that grew with every engine. A throwaway runner needs no isolation from itself, and one daemon holds one copy of each image. Engine images are too large for the cache to beat the registry.

Amends [decisions 64](#decision-64) and [71](#decision-71).

### 89. Sharding slow integration groups {#decision-89}

*(Amended by [decision 90](#decision-90).)*

**Decided:** A slow integration group is split into shards, and each shard is its own CI job. `tests/integration-groups.txt` sets how many shards a group has, and CI's job matrix is read from that table.

- Shard K of N runs every Nth test in collection order, starting with the Kth (`pytest --shard K/N`, `scripts/shard.py`).
- pytest keeps only failed tests' temporary directories.
- `DOCKER=host` runs keep theirs in `/var/tmp/datadouble-work`, which `make clean-work` and the next run empty.
- Locally, groups run whole. Before a push, only the groups of the engines that changed need running.

**Why:** Sharding divides a slow group's time without changing what the tests run or how Datadouble starts engines, which reusing engine containers would change. Each shard pays the job's two minutes of setup again, so only groups whose tests take several minutes get more than one shard. Interleaving spreads a file's slow tests across shards, with no recorded timings to maintain.

Working databases' files filled a 12 GB `/tmp` tmpfs in one Oracle run, and they would fill a CI runner's disk.

Amends [decision 88](#decision-88).

### 90. Balancing shards by recorded durations {#decision-90}

**Decided:** Shards are balanced by the seconds each test took in CI, recorded in `tests/integration-durations.json`. Tests are placed longest first, each to the shard with the least time so far. Unlisted tests count as the average.

Every integration job records its tests' durations, and the coverage job merges them into an artifact. Someone commits that artifact by hand when the shards drift apart.

**Why:** Round-robin put Oracle's longest tests (whole builds, the two-strategy comparison) in the same two of six shards. Those took 26 minutes, against 8 to 13 for the rest. Durations change only when tests do, so a committed file is enough. A stale one only unbalances the shards. It never skips or repeats a test.

Amends [decision 89](#decision-89).

### 91. Working databases keep default sizes {#decision-91}

**Decided:** Working databases keep each engine's default sizes. So physical images carry the engine's fixed overhead:

- 73 to 211 MB unpacked for PostgreSQL, SQL Server, MySQL and MongoDB;
- 873 MB for Oracle's pluggable database.

`TESTING.md` records these sizes from every CI run's `image-sizes` artifact. Oracle's is the case to revisit if copies of real Oracle images prove costly.

**Why:** Measured in M4.5, stored images compress the empty space to a few MB, except Oracle's (88 MB). The overhead is small beside a real subset's size. Shrinking engine files (redo logs, undo, temporary tablespaces) would trade away settings that consumers' servers expect, for no observed problem.

### 92. M5 in three pull requests {#decision-92}

**Decided:** M5 is three pull requests: Redis, then Elasticsearch, then OpenSearch.

**Why:** One engine per pull request kept M4's reviews and CI runs small ([decision 80](#decision-80)).

### 93. The Redis adapter {#decision-93}

**Decided:**

- **Tables.** The Redis adapter's tables are key patterns in each database (`db0`, `db1`…). ID-like key segments are written `{}` (`user:{}:sessions`), and patterns can be declared for the rest.
- **Columns.** `_key` holds the values the placeholders stand for, and it is the key. The other columns are what the keys hold: `value`, hash and stream fields, `members`, `scores`.
- **Extract.** Extract reads only the selected keys: `SCAN` by pattern, then `TYPE` and `DUMP`. So each key is as it was when read. There is no point-in-time snapshot across keys, and the manifest records how long the extract took.
- **Subsets.** Seeds and `when` clauses are globs over `_key`. Datadouble evaluates conditions itself. Only strategy B is available.
- **Images.** A physical image is the RDB file the working server saves. There is no logical format. Copies keep no expiry.
- **Catalog rules.** A segment is literal only if it is name-shaped and not ID-like. The catalog fails, naming no values, when a prefix has more than 64 distinct first segments, or 16 at a later position. A declared pattern is a table even before any key matches it.

**Why:** Redis has no transactions to read under, and no query language. Streaming a whole RDB through replication would be point-in-time, but it copies the whole dataset first, which the subset-at-the-source principle rules out.

`{}` reads as a placeholder and means nothing to the glob matching that excludes use, where `*` would. Key-encoded references (the case [decision 3](#decision-3)'s requirements name) become ordinary declared references.

### 94. The Elasticsearch adapter {#decision-94}

**Decided:**

- **Tables.** The adapter's tables are the open indices that the connection's `indices` patterns match, keyed by `_id`. Columns are the field paths their mappings declare. Objects and nested fields are flattened. Multi-fields and aliases are left out.
- **Undeclared fields.** Indices whose mappings allow undeclared fields (`dynamic: false` or `runtime`) are sampled for more. The extract fails on a copied document that holds a field the catalog does not list.
- **Consistency.** Every read goes through one point in time over all of the source's indices.
- **Subsets.** Seeds and `when` are Query DSL. Value sets become `ids` and `terms` queries, so references must be `keyword`, numeric or `_id` fields. Only strategy B is available.
- **Index copies.** Copies keep mappings, aliases and the settings that describe the index. They drop allocation, lifecycle, ingest pipelines, write blocks and replicas.
- **Images.** A physical image is a snapshot repository, restored into a copy's data directory on its first start. A logical image is the same NDJSON dump the extract writes.
- **Rules.** Expression rules are Painless scripts run by `_update_by_query`.
- **Refused.** Data streams, and indices without a whole `_source`, are refused.

**Why:**

- Mappings are Elasticsearch's own schema. But `dynamic: false` lets `_source` carry fields no mapping lists, so only checking what the extract copies makes strict mode complete.
- A point in time is the one consistent view across indices.
- A snapshot repository is the format any cluster of the same or a later version restores. A copied data directory is unsupported.
- A `terms` query on a `text` field matches tokens, not values, so it would silently drop rows.

### 95. Elasticsearch client and working nodes {#decision-95}

*(The per-start password is amended by [decision 96](#decision-96).)*

**Decided:**

- The Elasticsearch adapter speaks the REST API through Elastic's `elastic-transport`, not the official client.
- Its errors name the server's error type and HTTP status, never the reason.
- Working nodes run with security on, over plain HTTP. The `elastic` user's password is generated for each start, as the container's bootstrap password.
- A shell around the node reports its normal stop (exit status 143) as success.

**Why:** Each major version of the official client talks only to servers of its own major version, and sources run 7.17, 8 and 9. A reason can quote the document that caused it. The bootstrap password lives in the container's keystore, not the data directory, so no image carries it.

### 96. The OpenSearch adapter {#decision-96}

**Decided:** The OpenSearch adapter is the Elasticsearch adapter's package with OpenSearch's product description. That description covers:

- its image;
- its security plugin: the demonstration configuration over plain HTTP, with the `admin` user's password set at a node's first start;
- its point-in-time API (`_search/point_in_time`).

Everything else, from the catalog to images and rules, is the same code. Further:

- Working nodes of both products keep one password per working database, beside its data directory.
- Sources are OpenSearch 2.4 or later.
- For both products, indices whose names start with a dot are never tables.

**Why:** Decision 34 keeps the adapters separate because the products' APIs diverged. The part this adapter uses (mappings, searches, bulk, snapshots, Painless) did not diverge, and two copies of it would drift.

OpenSearch keeps its users in the data directory, so a node cannot take a new password at each start. Its image refuses passwords without capitals and symbols, which the replicate adapters do not make, and the installer's test mode accepts them. OpenSearch's security index is an ordinary dot-named index.

Refines [decision 34](#decision-34), and amends [decision 95](#decision-95).

### 97. Files as a second source {#decision-97}

*Amended by [decision 149](#decision-149).*

**Decided:** A spec's `files` section is a second source. The core builds it in the same generation, through the `files` engine adapter.

- **Tables.** Each top-level directory of `connection.root` is a table. Its rows are the directory's regular files, keyed by `path` from the root, with `size` and `content` columns.
- **`select`.** It gives each top-level directory `find` tests, run with GNU find: `-mtime -30`, for example, or `-false` to select none of its own files. Tests that act or follow links are refused.
- **`paths_from`.** It adds files by path, from values in the chosen rows of a table. It gives a table and either:
    - a template over its columns (`documents/{customer_id}/{file_name}`), optionally with a regular expression whose first group is the path (for URLs and prefixed keys); or
    - `table.column`, for a column that holds the path.

    The values are read inside the source's snapshot, through strategy B's conditions, which stand alone. Paths that leave the tree or are missing are skipped. Values the pattern does not match are counted in a warning.
- **Coverage.** Every top-level directory must be selected or excluded (the planner's `complete` capability). Strict mode is otherwise off for files.
- **`cleanup`.** Its commands are `after_transform` hooks. They run with `sh` in the copy's root, in a container (`files.image`, Debian by default).
- **Images.** Images are the tree (physical), one per group, sharing the spec's groups and stores.
- **PII scan.** The scan reads `path` and the printable text runs in every file, including binary files' metadata.
- **Consistency.** Version 1 takes no filesystem snapshot, so extract runs only with `accept_inconsistent: true`.

**Why:** The plan's single list of `find` commands would make the core parse `find` to learn which directory each one covers. Tests per directory make every directory a seed like any table's, and leave `find` to the adapter.

Rows rarely hold the bare path. They hold URLs, keys with prefixes, or the pieces of a path in separate columns. A template with a pattern covers these in every engine, where an expression in the source's language would need support in each adapter. Reading `paths_from` through the source's snapshot needs no new interface, since `project` already reads columns' values for chosen rows.

Text runs find EXIF and similar metadata, which the plan's example cleans with exiftool, without format-specific parsers.

Refines [decision 35](#decision-35).

### 98. The privacy boundary mark {#decision-98}

*(Refined by [decision 123](#decision-123). Amended by [decision 190](#decision-190).)*

**Decided:** Some commands run only on machines marked as inside the privacy boundary, by `DATADOUBLE_BOUNDARY=inside` in their environment. These are:

- commands that read a spec's source: `lock`, `plan`, `import-jailer`, and `run` whenever it plans or extracts;
- `promote`.

On any other machine they fail with `outside_boundary` before connecting.

- The operator sets the mark where each runner is configured.
- Development and test environments mark themselves, since they read only their own fixtures.
- The CI/CD adapters' check for vendor-hosted runners stays as a second guard.

**Why:** Detecting vendor-hosted runners only catches the vendors an adapter knows, and the variables they happen to set. Requiring a positive mark refuses every machine nobody vouched for, including unfamiliar CI systems, at the cost of one setting per runner.

Refines [decision 19](#decision-19).

### 99. M8 in five pull requests {#decision-99}

**Decided:** M8 is five pull requests:

1. GitHub Actions, with the shared CI/CD core and conformance suite.
2. GitLab CI.
3. Jenkins.
4. Argo CD.
5. The nightly runs on hosted services.

The first four are the Tier 1 systems, one per pull request. The nightly hosted GitLab run waits until a GitLab.com project exists, as Salesforce's cassettes wait for an org ([decision 36](#decision-36)). M7 waits for that org, and comes after M8 to M10.

**Why:** Each system is large enough to review on its own, as engines were in M4 and M5 ([decisions 80](#decision-80) and [92](#decision-92)).

### 100. How `ci init` writes jobs {#decision-100}

*(Refined by [decisions 123](#decision-123) and [140](#decision-140). Amended by [decisions 126](#decision-126), [127](#decision-127), [144](#decision-144), [146](#decision-146) and [147](#decision-147).)*

**Decided:** `ci init` (`ci.init`) writes one side of the boundary per call.

**The core decides, and adapters only write.** The core decides every job's command lines, triggers, parameters, secrets and host paths. Triggers are UTC schedules, `promote` after `build`, a pool's `provision` after `fetch`, and pull or merge requests for on-demand copies. Adapters only write that in their system's form.

**Each job gets only what it needs.** A job gets the secrets and absolute paths its own spec sections name. It also gets `COSIGN_PASSWORD` for a key-signed build, and any `--env NAME`.

**Native steps run the pinned image.** They run the pinned Datadouble image with `docker run`:

- as the engine's user;
- on the host's network;
- with the runner's Docker socket, and those paths at the same path.

**Retries resume.** `build` passes the CI run's ID as `--retry-key`. A run with a key resumes the generation that an earlier attempt with that key started.

**Requests that name their system.** A request can name its system (`--ci`, or `ci` in JSON). Then its resolved secrets are masked, and its response is reported as native outputs, summary and state. Every installed CI/CD adapter is asked whether the machine is its vendor's hosted runner.

**GitHub Actions.** One action (`ci/github-actions`) serves every job. A warning is a passing step with a warning annotation.

**Why:** Jobs stay identical across systems and cannot drift from the CLI. The image is the one signed artifact, and running it lets jobs run as the engine's user ([decision 86](#decision-86)) on any runner with Docker.

A job holding only its own credentials keeps production secrets out of non-production jobs, and out of jobs that don't need them. A retried CI run gets the same ID, so retries resume without anyone naming a generation.

### 101. On-demand copies and GitLab jobs {#decision-101}

**Decided:**

- On-demand `replicate` makes copies up to the spec's `size` per owner. So asking again (a retried job, or a merge request's pipeline on every push) makes none.
- GitLab jobs include their job template from this repository at the release's tag, pinned by SHA-256 (`include: remote` with `integrity`). This lasts until a GitLab mirror can publish CI/CD Catalog components.
- A GitLab job runs when the pipeline's `DATADOUBLE_JOB` names it, since schedules live outside GitLab's configuration.
- `ci init` returns the setup a system's configuration cannot hold (`instructions`).
- On-demand copies belong to a merge request's environment, whose `on_stop` job releases them.

**Why:** Copies per request must not pile up when a system repeats a request. Remote includes with integrity give a versioned, verified step without a GitLab project, and GitLab 19.5 checks the hash. Schedules and merge request pipelines must be set up in GitLab itself, so the person running `ci init` is told what to do.

### 102. Jenkins jobs {#decision-102}

*(Amended by [decision 127](#decision-127).)*

**Decided:**

- Each Jenkins job is a declarative Jenkinsfile. It loads the shared library (`ci/jenkins`) from this repository at the release's tag, with `library` and `libraryPath`, so no global library needs setting up. The library has one `datadouble` step.
- Jenkins has no request events that every installation shares. So on-demand `provision` and `release` take an `OWNER` parameter, for a request's own pipeline to pass.
- A retried Jenkins build is a new build. So `build` takes a `RETRY_KEY` parameter naming the failed build's `BUILD_TAG`.
- `promote` follows `build` through an `upstream` trigger that accepts an unstable build.
- The conformance suite tests the shared library, rather than JenkinsPipelineUnit.

**Why:** Loading the library by tag pins it the way the GitHub action and GitLab template are pinned. Parameters are the one request and retry mechanism that every Jenkins has.

An unstable build is a warning: its image is built and verified, so it must still be promoted. The suite runs the step in real Jenkins, which a unit-test harness for Groovy would only imitate.

### 103. Argo CD on Kubernetes {#decision-103}

*(Amended by [decisions 133](#decision-133), [143](#decision-143), [144](#decision-144), [145](#decision-145), [147](#decision-147) and [186](#decision-186).)*

**Decided:** On Kubernetes, `ci init --system argocd` writes an Argo CD Application per side. The Application installs this repository's Helm chart (`ci/kubernetes/chart`) at the release's tag, with the jobs, the spec and its catalog lock as values. `--runner` sets the namespace.

- **Pods.** Pods run the Datadouble image itself, as the engine's user. Every path in the spec must share one PersistentVolumeClaim, mounted at the same path.
- **Jobs.** Each job is a CronJob, suspended when it has no schedule. A following job also runs as a later step of its leader's pod.
- **Boundary mark.** The mark is a `datadouble-boundary` ConfigMap that the operator creates in production namespaces.
- **On-demand copies.** These are Argo CD hooks on an Application that sets `owner`, one per request, from an ApplicationSet. That Application renders only those hooks, which use its side's service account and spec. PreSync hooks run before an Application's own resources exist, and PostDelete hooks run after they are gone.
- **Outcomes.** A Job has no warning state, so a warning succeeds and says so. Outputs are the termination message.

**Why:** Argo CD renders the chart from this repository, so the spec travels in the values. CronJobs cannot follow one another, so a leader's pod runs its follower. A ConfigMap that the generated configuration never creates keeps the mark the operator's, as [decision 98](#decision-98) requires. Hooks are Argo CD's way to act when an Application comes and goes.

### 104. The nightly hosted run on GitHub {#decision-104}

**Decided:**

- The nightly hosted run on GitHub runs committed workflows that `ci init` writes for `tests/nightly/nightly.yml`. `scripts/nightly.py` writes them, and `make lint-workflows` checks them.
- The workflows use the checkout's action and have no schedules.
- They run on a self-hosted runner. A GitHub-hosted job starts that runner on its own machine for the night, and removes it afterwards.
- The job runs the workflows in order, follows the `workflow_run` chains, and checks that its own hosted machine is refused.
- The build signs keyless, through GitHub's identity token.

**Why:** GitHub runs only workflows in the repository, and a job's own token cannot push workflow files. So they are committed and kept current by a check. A runner on the hosted machine needs no infrastructure of ours. Starting each workflow from the job means none waits for a runner that is not there.

### 105. Skills rules and skill evals {#decision-105}

**Decided:**

- Skills follow one shared rule file, `skills/RULES.md`.
- CI/CD configuration comes only from `ci init`.
- Spec content has no generator. So an agent may change a spec for a person, and checks the change with `datadouble plan`.
- The skill scenarios live in `evals/` as `claude plugin eval` cases. They use deterministic graders where possible (the command used, files written or not, secret values absent), and judged ones for explanations.
- A maintainer runs them with `make test-skills`, against a copy of the plugin's files, before a release and after changing skills.
- They are outside the standard CI pipeline, which runs only `claude plugin validate --strict`.

**Why:** No command writes a spec, and refusing every spec edit would leave the spec skill nothing to do. Deterministic graders keep the safety cases (hosted runners, strict mode, secrets) from depending on a judge. Each scenario runs Claude several times, which costs a few dollars a pass. That is too much for every pull request.

Refines the "never by hand" rule of [decision 25](#decision-25).

### 106. Generated references and the example repository {#decision-106}

*(Amended by [decision 143](#decision-143).)*

**Decided:**

- The documentation's references are generated and checked by `scripts/reference.py`. The spec reference comes from the JSON Schema, whose fields carry their docstrings. The CLI reference comes from the parser. `make lint` fails when either is stale.
- The example repository, datadouble/example-pipeline, holds a spec, its lock, and the workflows `ci init` wrote for both sides. The workflows are disabled on GitHub, since the repository has no runners.
- `make demo` runs them all with act on one machine. It builds the Datadouble image from a checkout, and tags it as the release the workflows pin until a release exists.
- The example repository's own CI runs the demo on every push and nightly.

**Why:** Generated pages cannot drift from the code. The example shows exactly what a team commits, unchanged, and still runs green from a fresh clone without anyone's runners.

### 107. Source add-ons are requirements {#decision-107}

*Amended by [decisions 408](#decision-408) and [409](#decision-409): `exclude.requirements` takes the place of a source's `omit`.*

**Decided:** A source's add-ons are requirements.

- Each engine adapter reports, in the catalog, the extensions, plugins, modules or packages a source uses, with versions.
- The lock records them, and strict mode treats them like tables.
- Before it opens the snapshot, the build checks that the working image provides each one, at the source's version. Otherwise it fails with `requirement_unmet`, listing every gap.
- A source's `omit` (`sources.<name>.omit`) leaves named add-ons out. Anything that uses them must be excluded.
- A source's `server` takes the settings add-ons need, such as PostgreSQL's `shared_preload_libraries`.
- Requirements are part of a catalog's hash only when the catalog has some, so a lock of a catalog without requirements stays valid.

PostgreSQL ships first. Redis, Elasticsearch, OpenSearch and MySQL follow, then SQL Server, Oracle and MongoDB. Salesforce's managed packages are part of M7.

**Why:** A missing extension failed mid-build in a raw restore error, after the snapshot had been read. A change in a source's add-ons went unnoticed. And copies could run other versions than the source. Every engine has the same problem in its own terms, so the shape is shared and the details stay in adapters.

Amends [decision 83](#decision-83).

### 108. Requirements for MySQL, Redis and search engines {#decision-108}

**Decided:** This is the second set of requirements per engine.

- **MySQL** reports only storage engine and full-text parser plugins, by library. `load` installs them in the working server, whose data directory keeps them.
- **Redis** reports modules from `MODULE LIST`. Every server Datadouble starts loads every module in the image's module directory. A key of a module's type gets a `value` column of kind `other`.
- **Elasticsearch and OpenSearch** report `_nodes/plugins`, and list the image's plugins with the plugin tool, so the check starts no node.

**Why:** Authentication, password-policy and audit plugins change the server's behaviour, not what it can load, and they would break the working server's own build user. Redis working servers skipped the image's entrypoint, and so its modules. Once modules load, a module's values must not reach a copy without strict mode seeing them.

### 109. Requirements for Oracle, SQL Server and MongoDB {#decision-109}

**Decided:** This is the last set of requirements per engine.

- **Oracle** reports each index type that its schemas' domain indexes use from outside those schemas (`CTXSYS.CONTEXT`, `MDSYS.SPATIAL_INDEX_V2`), as an `option`. It is checked against the image's `DBA_INDEXTYPES`. Omitting one leaves its indexes out of the copies and the image's schema.
- A domain index's own tables (Oracle Text's `DR$...$`) are left out of the catalog, since the index remakes them. Each copied schema's user gets `CREATE TABLE` so that it can.
- **SQL Server** reports none. It already refuses CLR-typed columns and full-text indexes.
- **MongoDB** reports none. It loads nothing into its server, and copies no Atlas Search indexes.

**Why:** Domain indexes are the only thing Oracle copies that an image may lack (the `-lite` image leaves components out). They need no privilege beyond `ALL_INDEXES`. Dropping an index never changes rows, so omitting one is safe. Reporting add-ons for SQL Server tables the adapter refuses anyway would only add a second thing to switch off.

### 110. Oracle keeps one container per run {#decision-110}

**Decided:** Working databases have a `close()`. A run calls it once its builds end, even after a failure, and after the requirements check.

The Oracle adapter keeps one container for its working databases' lifetime, mounting the run's directory. It plugs each stage's pluggable database in and out of that container in turn: for load, transform, logical packaging, restores and the image probe.

- A call whose paths lie outside the run's directory gets a container of its own.
- A failure stops the shared container, so the next call starts a fresh one.
- Starting the shared container first removes any that a killed run left behind.

Every other adapter's `close()` does nothing.

**Why:** An Oracle start takes about 35 seconds, before any work. A build started one container per stage: seven in one integration test, whose time was most of its limit. The stages run one after another on one image with the same settings, so they never need two servers at once. Plugging and unplugging is how the adapter already moved databases between containers.

### 111. The Salesforce adapter {#decision-111}

**Decided:**

- **Client.** The Salesforce adapter talks to the org only through a narrow client (`httpx`) of its REST, Tooling and Bulk API 2.0 interfaces.
- **Local copies.** It builds working copies, anonymization and images locally in SQLite. An object is a table, and `Id` is its key. The image is `logical`: JSON lines per object, with `objects.json`. There is no server, so images are not replicated as running databases.
- **The fake org.** The fake org ([decision 11](#decision-11)) is a SQLite file served over the same HTTP APIs, chosen by `connection: {fake: path}`. Tests, the conformance suite (including its CLI subprocess) and demonstrations run the whole adapter offline with it. A `fake` connection is accepted in any spec.
- **Cassettes.** Cassettes record that client's interactions. They are scrubbed of credentials, cookies, tokens, session IDs, instance URLs and other Salesforce hosts, and org IDs. They replay interactions in order, repeating the last response.
- **Recording.** `make record-salesforce ORG=<alias>` records a cassette from an org logged in with `sf org login web`. The committed cassette was first recorded from the fake.
- **Limits.** Polymorphic references are not foreign keys, so declare them as virtual ones. Compound and base64 fields are left out ([decision 338](#decision-338) adds the other fields the org derives). Subsets use only the keys strategy, with long `IN` lists split across queries. Hooks and expression rules are not offered.
- **Packages.** Installed packages are `package` requirements, by namespace and version. `WorkingDatabases.available()` may answer None, meaning the working copies need no add-ons, so the build skips the check. Local copies hold a package's objects as ordinary tables.
- **Loading.** Loading records into an org (`bulk_load`) waits until seeding an org is designed.

**Why:** The run never holds org credentials ([decision 36](#decision-36)), so everything but re-recording must work without an org. Serving the fake over HTTP tests the real client too. Local copies avoid needing an org per build. A None answer keeps the requirement check meaningful for engines whose images run add-ons, instead of having Salesforce claim to provide every package.

### 112. Realistic data in the recording org {#decision-112}

**Decided:** The Salesforce org that cassettes are recorded from stands in for a source, so its data looks like production data.

- `make seed-salesforce` loads invented records whose emails, phones and websites look real, as Salesforce's own sample records do. The PII scan flags them.
- The recorder scrubs only credentials and the org's identity: tokens, session IDs, the instance URL and other Salesforce hosts, and org IDs. It keeps records as they are.
- The repository rule against real hostnames covers hosts that something connects to, not domains in invented sample records.

**Why:** Data in reserved example domains and fictional number ranges is exactly what the PII scan ignores, so a source holding it would test nothing. The records are invented. The org's own identity is what could reach a real system.

### 113. Salesforce fields hidden by field-level security {#decision-113}

**Decided:** The Salesforce catalog fails, before anything is extracted, on fields that field-level security hides from the connecting user. It names each one. The exception is a field listed in the connection's `hidden` setting (as `Object.Field`). Listed fields are left out of copies.

A field is hidden when all of these hold:

- the Tooling API's `FieldDefinition` lists it;
- some profile or permission set grants it (`FieldPermissions`);
- the object's description leaves it out.

Permissions are asked only about the fields the descriptions leave out, and the query is not grouped. Salesforce's `GROUP BY` on `FieldPermissions` left out fields that permission sets grant.

The org that cassettes are recorded from keeps a user who can read every field. A second cassette, recorded with that access removed, holds the failing catalog.

**Why:** A hidden field is missing from the description, so copies lacked it with no error, and strict mode never saw it. `FieldDefinition` also lists internal fields, and fields of features the org does not use, which no description includes. They are granted to no one, so `FieldPermissions` separates them from hidden fields. Both queries need the "View Setup and Configuration" permission, which the installed packages already need.

### 114. Codecov upload never blocks merges {#decision-114}

**Decided:** The coverage gate is CI's own `Integration coverage` job, which fails under 100% combined coverage. Uploading that report to Codecov is `continue-on-error`, with `fail_ci_if_error: false`.

**Why:** An outage or rate limit at Codecov, a third party, should not block merges. The gate it would report on has already passed or failed in our own job.

### 115. Search engines need the `monitor` privilege {#decision-115}

**Decided:** The Elasticsearch and OpenSearch adapters list the source's plugins to report them as requirements. That needs the `monitor` cluster privilege, on top of read access to the indices. The Elasticsearch README says so, and OpenSearch's points to it.

Without the privilege, the catalog fails with "listing the plugins failed", naming the cluster's error type and HTTP status.

**Why:** Plugins are what a working cluster must provide, and the nodes API is the only place they are listed. Asking for a broader privilege beats guessing plugins from mappings.

### 116. One token for the nightly runs {#decision-116}

**Decided:** `RUNNER_ADMIN_TOKEN` serves the nightly hosted runs twice:

- it registers the night's self-hosted runner;
- it starts the generated workflows.

The second use is needed because GitHub starts no `workflow_run` follow-on (promote after build, provision after fetch) for a run that the job's own `GITHUB_TOKEN` started.

**Why:** The night must test the follow-ons as a consumer's pipeline runs them. A second secret with the same reach would add a credential to rotate, without narrowing anything.

### 117. Salesforce's SQL suppression {#decision-117}

**Decided:** The Salesforce adapter's source has a per-file ignore of ruff's `S608` (SQL built from strings), with its reason, in the root `pyproject.toml`. The suppression budget ([decision 77](#decision-77)) counts only comments in Python files, so it does not count this ignore.

The adapter builds SOQL and SQLite statements whose object and field names come from the org's own descriptions, quoted. Every value is escaped (`soql.literal`) or bound as a parameter.

**Why:** Neither SOQL nor SQLite can bind identifiers, so statements must name objects and fields in text. A per-line `noqa` on every such statement would hide the reason in many places instead of stating it once.

### 118. Running the skill scenarios {#decision-118}

**Decided:**

- The skill scenarios (`make test-skills`) run on a copy of the plugin's files, with `datadouble` and its own Python installed inside that copy, under the copy's resolved path.
- They pin the judge model (`claude-haiku-4-5`).
- The shared skills rule forbids repeating a secret someone gives. The spec skill's description says so too, since a description is all an agent reads before calling a skill.

**Why:** Claude Code's evaluation sandbox reads only the plugin copy and the directories on `PATH`, and it matches paths literally (macOS's `/tmp` is a symlink). With the default model, its judge used an expired claude.ai login, although `ANTHROPIC_API_KEY` was set.

### 119. Tables that nothing selects {#decision-119}

**Decided:** A kept table that gets rows from no seed, `follow: all` or followed edge fails the plan by default (`subset.unselected: fail`). Two other values change that:

- `none`: the table is copied without rows, with a warning.
- `all`: every row is copied.

Seed keys take the same globs as excludes. A table's own name wins over a glob, and a table that two globs match fails the plan.

Jailer subsets behave as `none`. `import-jailer` writes that, and a spec cannot override it beside `subset.jailer`.

**Why:** A spec without seeds built empty images that passed verification. A table added to the lock later came out empty without anyone noticing. Failing loudly is [decision 10](#decision-10)'s rule.

Seeds are conditions in the source's own language, so `all` is the one way to copy whole tables in every engine. Jailer exports only what its subjects and associations reach, and [decision 81](#decision-81) runs a Jailer subset unchanged.

### 120. Engine compatibility lines {#decision-120}

**Decided:** An image's identity, its store path and its copies' `engine-version` label carry the engine's compatibility line. Each engine adapter declares the line's length (`Capabilities.version_line`):

| Line | Engines |
|---|---|
| Major version | PostgreSQL, SQL Server, Oracle |
| Major and minor version | MySQL, MongoDB, Redis, Elasticsearch, OpenSearch |

The image summary records the working server's exact version, and `k8s-pv` copies carry it as `server-version`.

**Why:** The first number of the version told MySQL 8.0 from 8.4 no better than nothing. Yet 8.0 cannot open a data directory that 8.4 wrote. So both ended up on one line, which `fetch`, `activate` and consumers treated as one series. Search snapshots likewise restore only on the same or a later minor version.

Within a line, the newest release opens what older ones wrote. Oracle is the exception: its pluggable databases plug cleanly only into the release update that wrote them.

A Helm chart renders before a claim binds, so the exact version is a label, for consumers that look it up first.

Amends [decision 22](#decision-22)'s "target engine version".

### 121. Accounts in physical images {#decision-121}

**Decided:** `package.accounts` lists the accounts that physical images, and so every copy of them, carry. Each account has a user, a password (plain text or a secret reference) and `privileges`.

**Privileges.**

- `all`, the default, is every privilege with the grant option (a PostgreSQL superuser).
- `read` is `SELECT` on the image's data:
    - MySQL: `SELECT, SHOW VIEW` on each of the image's databases.
    - PostgreSQL: `CONNECT` on each database, and `USAGE` plus `SELECT` on every table, view and sequence of each non-system schema. Never `pg_read_all_data` or `*.*`, which reach password hashes.
- `read` keeps what `PUBLIC` has. The image's `PUBLIC` privileges are left alone.

**Writing and checking accounts.** The engine adapter writes the accounts into the packaged data directory (`Capabilities.accounts`, the `Accounts` protocol). It resets an existing user's password and privileges. Before the image is stored, it logs in with each account over the network.

- MySQL also checks that a random wrong password is refused.
- PostgreSQL checks each role in `pg_authid`, and gets only a SCRAM verifier computed client-side.

**Refused names.** Adapters declare the names they can't use: length limits, reserved names and prefixes, Datadouble's own users, and names that must keep `all`, such as PostgreSQL's `postgres`. The planner refuses those names, duplicates, engines without accounts, and builds with no physical image.

**Passwords.**

- `run` resolves every password reference when it starts, before reading the source. `plan` alone resolves none.
- The package stage's inputs hold an HMAC of each account, under the run's anonymization key.
- `ci init` gives the build job the references. Plain-text passwords never become mounts.
- The image summary and build manifest name users and privileges, never passwords.

MySQL and PostgreSQL support accounts first. Amends [decisions 54](#decision-54), [62](#decision-62), [74](#decision-74) and [86](#decision-86).

**Why:** Consumers that serve a volume copy with the engine's official image can't set a password, since those images apply theirs only when they create a data directory. So nothing can connect over TCP. Instance copies carry the accounts too, but their start resets the engine's instance user: `datadouble` on MySQL, reserved for that reason, and `postgres` on PostgreSQL, documented.

Applications often also want a read-only account for reporting tools, and such an account shouldn't read other accounts' password hashes. A copy holds no personal data, so its passwords need not be secret. Teams that want a secret password keep it in a secret.

- Refusing names and unresolvable secrets before extract fails a build before hours of work, not at packaging.
- The keyed digest makes a changed password re-package, without the stage's inputs revealing it.
- A password in plain SQL could reach PostgreSQL's server log in a failing statement ([decision 54](#decision-54)).
- The build can't know an old password, so it checks that a wrong one is refused instead.
- PostgreSQL's working clusters trust the loopback address, where a port-forward arrives, so a login alone does not prove the password is checked there. The images keep `initdb`'s local and loopback `trust` lines, which are documented.

### 122. A read-only HTTP store {#decision-122}

*Amended by [decision 175](#decision-175).*

**Decided:** A read-only `http` store (`datadouble-http`, its own package like `s3`) lets `fetch` read an export store that a web server serves.

**Reading.**

- Keys are URLs under `url`.
- A 404 means "not there". Any other error status fails, naming the URL path and status.
- Writes and deletes fail, naming the store.
- Archives are downloaded with `Accept-Encoding: identity` and written raw, so a server's compression cannot change what is hashed.

**Credentials and trust.**

- Credentials (`basic` or `bearer`) are secret references.
- `auth` requires an `https://` URL, so credentials never cross the network in clear text.
- `ca_bundle` replaces the default trust. The default is httpx's (certifi's bundle, or `SSL_CERT_FILE` and `SSL_CERT_DIR`), not the operating system's store.

**The index.** Stores that cannot list keys raise `ListingUnsupportedError` from `list`. `image_lines`, `generations` and `read_summary` then read `<spec>/<group>/index.json`, which lists each line's generations by ID with their directories.

- `promote` rewrites each export store's index from a listing of that store, after each image's summary and channel.
- `prune --target export` rewrites it after pruning, and removes it when a group has nothing left.
- Because `promote` lists every export store, an S3 export store needs `s3:ListBucket` for `promote`'s credentials.
- The index is written to export stores only. Build stores have none.

**Why:** Web servers have no standard listing. Parsing Apache or nginx index pages depends on server configuration, and fetching without listing would lose newest-version selection.

Rebuilding the index from a listing, rather than editing it, means any later promote or prune repairs an index that is stale or missing. Concurrent promotes, or a promote that overlaps a prune, can each write a listing that misses the other's change, such as a new line. The next promote or prune corrects it.

### 123. A CI job to re-lock the source {#decision-123}

*(Amended by [decision 143](#decision-143).)*

**Decided:** `ci init --job lock` writes a manual `lock` job on the production side. It uses the `build` runner, gets only the `sources` and `notify` sections' secrets, and has no schedule.

**What the job does.**

1. It runs `datadouble lock --output datadouble-lock`. That writes the new lock and `changes.txt` into that directory, and leaves the committed lock as it is.
2. It publishes the directory as the CI system's job artifact. Argo CD keeps no artifacts, so there the job prints both files to its log, and the termination message carries the outputs.
3. It never commits. A person checks the changes for personal data and commits the lock.

**The `lock` command.**

- `datadouble lock`'s response lists `changes` against the lock it replaces (`null` without a readable one), and the CLI prints them.
- `--output` naming the committed lock's own directory is refused, so the job can never overwrite it.
- An earlier lock that cannot be read is reported as such (`unreadable`), not as no lock.

**Why publishing a lock is safe.** A lock contains table, column and key names, engine type names and requirement versions, never data values. So publishing it as a CI artifact is consistent with [decision 18](#decision-18). Type names can carry schema literals, such as a MySQL `enum` or `set` column's labels. Those are part of the schema and already in the committed lock, so publishing adds no exposure.

The skills ([decision 105](#decision-105)) re-lock through this job where the person has no shell inside the boundary.

**Why:** Strict mode needs a lock, and locking reads the source. Where the only machine inside the boundary is a CI runner, re-locking needed a shell there, which pushed teams toward turning strict mode off. Reviewing the diff before committing is the check strict mode exists for, so the job publishes the diff rather than committing it.

Refines [decisions 10](#decision-10), [16](#decision-16), [18](#decision-18), [98](#decision-98) and [100](#decision-100).

### 124. Kubeconfig as a secret reference {#decision-124}

**Decided:** `k8s-pv`, `k8s-secret` and the `kubernetes` runtime take two optional settings:

- `kubeconfig`: a secret reference to a kubeconfig's content. It is `{env: NAME}`, or `{file: /path}` for a mounted secret file, which `ci init` mounts and the engine's user must be able to read.
- `context`.

**How Datadouble uses it.**

- Datadouble resolves the kubeconfig once.
- For each `kubectl` call, it writes the kubeconfig to a file (0600) in a new private directory (0700). The directory goes in `TMPDIR`, or in the home directory when `TMPDIR` is under the runtime's `mount`.
- It passes `--kubeconfig` and `--context`, and removes the file and directory when the call ends, even after a failure. A port-forward keeps its file while it runs.
- The CLI turns SIGTERM into `SystemExit`, so a cancelled job's cleanup runs too.

**Secret values.** The kubeconfig's string values of 16 characters or more are its secret values. `kubectl`'s output and errors have them replaced with `[redacted]`, and only they go to CI log masking.

**Failures and defaults.**

- An unresolvable kubeconfig fails with `unresolved_reference` before any work.
- `ci init` lists its variable like any secret reference, so only jobs whose spec sections name it receive it.
- Without it, `kubectl` uses the in-cluster service account or the ambient configuration.
- Exec credential plugins are not in the image.

**Why:** A CI job runs Datadouble in its image with only the paths in the spec, as the engine's user ([decision 86](#decision-86)). So a kubeconfig on the runner is neither visible nor readable. A secret reference travels like every other credential, from each system's own secret store.

A file per call, in its own directory, outside the paths pods mount, is never left behind by a failed or cancelled run. Masking a kubeconfig's structural lines would hide ordinary log text without protecting anything.

Amends [decisions 61](#decision-61) and [73](#decision-73).

### 125. Notifications in the spec {#decision-125}

*(Amended by [decisions 141](#decision-141) and [142](#decision-142).)*

**Decided:** Notifications are a spec section, `notify`, not a `ci init` option.

- `when` is `failure` or `warning`. The default is failures only.
- `to` lists `webhook` or `email` targets.

**Webhooks.** Datadouble posts webhooks itself, after the command of each generated job. The job names itself to the native step (`--ci-job`, or `ci.job` in JSON). Every job gets the webhook URL's secret.

The JSON body holds:

- the spec's name;
- the job;
- the outcome;
- the generation;
- the error code;
- the run's page (`run_url`, from each CI/CD adapter; null on Argo CD);
- a line for people (`text`, from [decision 141](#decision-141)).

One webhook serves both sides of the boundary. A `{file:}` webhook becomes a mounted path in every job. Posts use the environment's proxy settings, verify TLS, follow no redirects, and send URL credentials only over https.

**Email.** Email is the CI system's own:

- Jenkins: `mail` in `post`, with `failure` and `aborted` for failures and `unstable` for warnings.
- GitLab: Pipeline status emails, listed in `instructions`.
- GitHub: its own run notifications, listed in `instructions`.
- Argo CD: refused by name.

**Failures.** A notification that fails to post is a warning line naming the target by position, never its URL, and it never changes the outcome. A missing webhook secret is a missing secret, like any other. A job that fails before Datadouble starts posts no webhook. The system's own failure notifications cover it, and on Argo CD `ci init` asks for an alert on failed Jobs.

**Why:** `ci init` is re-run whenever the spec, version or options change, and options live only in the generated files. So an option left off would drop notifications silently. The spec already describes an image's whole life ([decision 57](#decision-57)).

Posting from Datadouble works the same on every system, Kubernetes included. It knows the outcome, generation and error code, which a CI system's own step does not. Payloads follow [decisions 18](#decision-18) and [54](#decision-54).

### 126. Choosing the Docker command and socket {#decision-126}

**Decided:** The CI steps that run the Datadouble image (the GitHub action, the GitLab job template, the Jenkins step) find Docker like this:

- The Docker command comes from `DATADOUBLE_DOCKER`. The default is `docker`, and it must be one program without arguments.
- The daemon's socket comes from `DATADOUBLE_DOCKER_SOCKET`, else a `unix://` `DOCKER_HOST`, else `/var/run/docker.sock`.

An operator sets these in a runner's environment. `ci init --docker` and `--docker-socket` (an absolute path without `:`) write them into the generated configuration, which then takes precedence.

A step reads the socket's group from that path. When a socket is named, the step starts the image on that daemon (`DOCKER_HOST`, and podman's `CONTAINER_HOST`). It mounts the socket at `/var/run/docker.sock` inside the container, where `DOCKER_HOST` always points, so the `docker` runtime inside needs no setting of its own.

Rootless Docker is not supported. Argo CD's jobs are pods, and refuse both options.

**Why:** Runners with Docker installed outside `PATH`, or with another Docker-compatible daemon, could not run the jobs without editing generated files. Environment variables let an operator configure a runner once for every job on it. The options keep the configuration in `ci init`, as skills require.

Starting the image on the daemon it drives keeps one daemon, and one set of paths, for the image and the engines' containers. Rootless Docker's user namespace maps the engine's user to another host user. That breaks the socket's group, and the shared user that [decision 73](#decision-73) relies on.

Amends [decisions 73](#decision-73) and [100](#decision-100).

### 127. Jenkins jobs on Kubernetes agents {#decision-127}

*(Amended by [decisions 133](#decision-133), [144](#decision-144), [145](#decision-145), [172](#decision-172) and [186](#decision-186). Refined by [decision 140](#decision-140).)*

**Decided:** `ci init --agent kubernetes` runs a system's jobs as Kubernetes pods, instead of `docker run` on an agent with Docker. Docker stays the default.

**Which systems support it.**

- Each CI/CD adapter declares the agents it supports (`agents`, its default first). `ci init` refuses any other, and refuses `--cloud` for Docker agents.
- Jenkins supports it through the Kubernetes plugin.
- Argo CD's jobs are always pods.
- GitHub Actions and GitLab run only on Docker.

**Jenkins options.** They are named as for Argo CD ([decision 103](#decision-103)):

- `--runner` is the side's namespace.
- `--cloud` is the plugin's cloud. Without it, the plugin's default is used.

Each Jenkinsfile has an `agent { kubernetes { cloud; namespace; yaml } }` pod. The pod mounts that namespace's `datadouble` claim, and runs as the service account `datadouble-<spec>-<side>`. The two sides need separate namespaces, ideally separate clusters.

**Mounting the claim.**

- Jobs that start engine software need the spec's `kubernetes` runtime to name that namespace and claim. Every path in the spec must be under the runtime's `mount`, where the pod mounts the claim.
- Other jobs mount the claim at their paths' common directory.

**Users in the pod.**

- Only the pinned image's container runs as the engine's user.
- The plugin's agent container keeps its image's user, and starts with umask `0000`, so both can write the pod's workspace.
- The step runs `datadouble` in the Datadouble container.

**Boundary mark.** The mark is only the namespace's `datadouble-boundary` ConfigMap, mounted as an optional volume and read from the file.

**`instructions`** list:

- the namespaces;
- the plugin's cloud, and its credentials' rights;
- the claim (`ReadWriteMany`, or `ReadWriteOnce` with the runtime's `node`);
- the service account's RBAC.

**Helm chart.** The chart's `fsGroup` changes ownership only on a root mismatch.

**Why:** Installations whose Jenkins agents are pods often have no Docker. The `kubernetes` runtime ([decision 73](#decision-73)) needs Datadouble in a pod that shares the engine pods' claim at the same path, which `docker run` cannot give. Taking the namespace and claim from the side's own `--runner`, as Argo CD does, keeps a non-production pod off production's claim and boundary mark.

- The agent container's SCM checkout over SSH needs its own account and home. So only Datadouble's container takes the engine's user ([decision 86](#decision-86)).
- The umask is what lets two users share the workspace, whose `sh` control directories the agent creates.
- Jenkins lays its own environment over a container's, so an environment variable could mark a pod. A mounted ConfigMap keeps the mark the namespace operator's.
- A recursive `fsGroup` change would walk a terabyte-scale claim on every start.

Amends [decisions 100](#decision-100) and [102](#decision-102).

### 128. Several databases from one server {#decision-128}

**Decided:** One source may read several databases from one server.

**Choosing databases.** MySQL's and PostgreSQL's `connection.databases` lists names or globs. `["*"]` means all but the server's own databases and templates. Each entry must match. The default is the URL's or DSN's database.

**Table names.** A table name is its namespace path, outermost first, plus its name. `TableName.namespace` is a tuple, fixed in length per engine:

- MySQL: `database.table`.
- PostgreSQL: `database.schema.table`, even with one database.
- Other engines keep their own table names.

**Matching names.** Spec names and globs match from the right, part by part. `*` stays within a part, and a table's own dotted name matches whole too. A name that fits several tables fails, naming them.

**Snapshots.**

- MySQL reads every database under its one consistent snapshot.
- PostgreSQL reads each database under its own exported snapshot, opened together, and records them in the manifest's `snapshots`. It refuses virtual references between databases (the planner's `joins_outermost` capability).

**Copies.** Working databases, images and copies hold every database under its own name. That includes a database whose every table is excluded, which is empty.

- MySQL views over a database that was not read are left out of the copies, as are views over excluded tables and foreign keys into such a database.
- Hooks and assertions run in a default database: the connection's own when it was read, else the first one read. Copies announce it. MySQL's `before_load` hooks run in the default database, which is created first.

**Why:** Applications spread over many databases on one server need one snapshot, one image and checked references between them, which a spec per database cannot give.

A typed path keeps the core free of what each level means, and fits SQL Server's and Oracle's databases later. Matching from the right keeps short names working. Failing on ambiguity follows the fail-loudly principle, rather than guessing which table was meant.

PostgreSQL cannot share snapshots or join across databases, so each database is consistent on its own and no reference may cross. MySQL's snapshot spans the server, so it keeps [decision 5](#decision-5) whole.

Amends [decisions 9](#decision-9) and [79](#decision-79).

### 129. Several sources in one spec {#decision-129}

*How `exclude` is written is amended by [decision 409](#decision-409).*

**Decided:** A spec lists its sources under `sources`, a map from a name to a source, even with one server.

**What the sources share.**

- Every source has one engine, and all give the same `image` and `server`, since one working server holds them all.
- The working server runs the newest of the sources' versions.

**Snapshots.** Each source is read under its own snapshot. The snapshots are opened one after another, before anything is read. The manifest records each source's snapshot and when it was opened.

**One merged catalog.** The sources' catalogs merge into one, for planning and the lock. The plan fails when:

- a database (outermost namespace) is in two sources. Each session reports the databases it reads (`SourceSession.namespaces`), so empty ones collide too;
- sources are on different compatibility lines (`Capabilities.version_line`, [decision 120](#decision-120)). For example, 8.0 and 8.4 are separate MySQL lines;
- a second source is given for an engine without the planner's `several_sources` capability. PostgreSQL and MySQL have it;
- two sources use a requirement at different versions;
- some sources omit a requirement that others use.

Messages about requirements name the source that uses them.

**References between sources.** A virtual reference between sources is followed with the keys strategy. Its keys are read through each side's snapshot. It is listed in the plan's and manifest's `between_sources`.

**Extract and load.** Each source's snapshot gets the plan restricted to its tables (`Plan.of_source`), and writes its own extract directory. `WorkingDatabases.load` takes every source's extract, in the spec's order, and runs hooks in the first source's default database.

**Why:** Applications keep related databases on several servers of one engine, and need them in one image and one development server. No snapshot spans servers, so recording each one keeps anybody from taking the image for one point in time.

Merging catalogs keeps names, groups, strict mode and anonymization exactly as for one source, and one key per run keeps equal values equal across sources. A per-source view of the plan lets adapters extract unchanged. Only loading had to learn several extracts, so engines can add the capability one at a time.

Amends [decisions 5](#decision-5), [41](#decision-41) and [72](#decision-72).

### 130. Strict mode levels per kind {#decision-130}

**Decided:** `strict` is a mapping with a level per kind:

| Kind | Covers | Levels | Default |
|---|---|---|---|
| `data` | tables, columns and requirements | `off`, `tables`, `columns` | `columns` |
| `functions`, `views`, `triggers`, `types`, `sequences`, `events` | that kind of object | `off`, `warn`, `fail` | `warn` |

**Setting it.**

- Kinds left out take their defaults. A bare level is refused.
- On the command line, `--strict KIND=LEVEL` sets one kind, and can be repeated.
- `promote.strict` takes the same mapping, compared kind by kind.

**What breaks fails.** A difference that breaks something fails at every level, whichever kind it is. Strict mode takes a hook from planning that says what a difference breaks.

**Tables and columns.**

- Changed known columns ([decision 10](#decision-10)) fail at `data: columns`, and warn at `tables` and `off`, unless they break their anonymization rule.
- Removed tables and columns, and changed keys, always fail.

**Objects.** Engine adapters report a source's objects (functions, procedures, views, triggers, types, sequences, events). Each comes with a fingerprint of its definition, and with dependency edges. Edges that come from parsing bodies are marked `inferred`.

- The lock records objects. Objects are part of a catalog's hash only when the catalog has some.
- Definitions are fingerprinted as written, apart from line endings and trailing spaces.
- A removed object breaks a remaining object that depends on it by an exact edge (one that does not need an excluded table).
- A removal that only inferred edges point at warns, even at `off`, and fails at `fail`. Inferred edges match by kind, namespace and name, not signature.
- Objects whose exact edges name only excluded tables are ignored, as those tables are.

The MySQL adapter needs MySQL 8.0.13 or later.

**Why:** Planning reads the live catalog, so a widened column breaks nothing. Failing on it everywhere taught people to turn strict mode off. What matters is whether a change breaks something.

A changed trigger or function can change what a copy holds. But most object changes are routine, so they warn by default, and each kind can be made to fail. Only package planning ([decision 131](#decision-131)) knows everything an image needs, so the check is a hook it fills in.

Amends [decision 10](#decision-10).

### 131. Package planning and standalone groups {#decision-131}

*How `objects` and `include` are written is amended by [decision 409](#decision-409).*

**Decided:** Package planning runs after the subset plan, once per image group. It works out each group's **closure**: everything the group's image needs.

**Where the closure starts.**

- The group's tables.
- The objects that come with them: triggers on them, views and other objects whose exact table edges are all in the image, and triggers on such views.
- The objects `objects:` declares at the spec and group level. They are written `{kind: name}`, matched from the right like tables' names, with optional argument types.
- For a standalone group, the objects its `include` patterns match.

**What the closure follows.**

- References whose parents are followed. Fallback edges are not followed.
- `follow.down` edges, from the group's own tables too.
- Tables' edges to objects.
- Objects' exact and inferred edges.

It follows all of these across namespaces.

**Table dependencies.** Catalog tables list what they need besides foreign keys (`Table.depends_on`). That is objects, and tables such as those a row-level security policy reads, a typed table's type, or an inheriting table's parent. It is hashed only when present.

**Placing objects in groups.**

- Spec-level `objects` are roots of every group. So in a group that is not standalone, they need their tables there too.
- `include` patterns place objects as they place tables.
- A non-standalone group that needs an object only groups it does not require include fails the plan. The exceptions are the objects that come with its own tables, and its declared objects.
- A declared object of a non-standalone group, or one it needs, that needs a table neither the group nor a group it requires holds also fails the plan.

**Standalone groups.** A `standalone: true` group cannot have `requires:`. It pulls what its closure reaches into its image, and holds exactly that closure. A group that is not standalone pulls nothing in.

**Rows of pulled-in tables.** A standalone group's `rows:` mapping sets a pulled-in table's rows. It is keyed by a table name or glob, or by a reference `child.column -> parent`, which wins. The values are:

- `referenced`: the default for tables a reference reaches. These are the rows the image's rows reference, and those referencing them along followed down edges, transitively.
- `all`: every source row, and what those rows reference.
- `none`: structure only. References into the table are left out.

A table reached only through objects defaults to `none`, with a warning. Structure-only tables take no rows.

**Reading pulled-in rows.**

- Pulled-in rows are read by keys in the same snapshot, from the extract's conditions taken stand-alone.
- They go into an extract per group (`groups/<group>`). That extract also holds the group's own tables that gained rows.
- Their own references (followed, `drop` and followed-down ones, among own tables too) are followed until nothing changes.
- Tables the subset keeps without rows never gain any.
- A gained row whose `drop` reference points at a parent without rows is dropped. So are rows whose parents were dropped that way, until nothing changes. Under the nested strategy this costs one keys pass over the whole subset.
- `load` takes those tables from the group's extract, and others from the shared extract, so other groups are unaffected.

**Failures.** An object that needs an excluded table, or one the catalog lacks, fails the plan, naming the path. It warns instead when an inferred edge is on the path.

**Strict mode.** Strict mode's `Breaks` hook fails:

- a removed object that a packaged table (by its locked exact edges) or a declared root needs;
- a new or changed object on a failing closure path.

**Engine support.** The capability `standalone` marks adapters that build standalone images: PostgreSQL, MySQL and SQL Server. Other adapters refuse a standalone group that pulls anything in, or whose source has objects.

**Why:** Each image should work when served alone, and only per-group dependency resolution can tell what that needs.

- Reading pulled-in rows into a per-group extract keeps the shared extract and the other groups exactly as they were. It works under either strategy, and needs no engine to filter rows in place. Reading by keys is what strategy B already does.
- Not following fallback edges keeps the subset model's meaning: the parent may be missing.
- Placing objects with the same patterns as tables keeps one model of what a group holds.
- Dropping objects without `CASCADE` makes a dependency the catalog missed fail loudly, naming what blocked it. PostgreSQL's aggregates, operators and casts are not in the catalog. Tables' index expressions and row-level security policies are.
- Inferred edges stay warnings ([decision 130](#decision-130)).

Refines [decision 41](#decision-41).

### 132. Not used {#decision-132}

No decision has this number.

### 133. Default namespace for the Kubernetes runtime {#decision-133}

**Decided:** The `kubernetes` runtime's `namespace` is optional. Left out, pods start where `kubectl` would put them unasked:

- **Inside a cluster** (no kubeconfig in the runtime's settings, `KUBECONFIG` unset or empty, and a service account namespace file in Datadouble's pod): the namespace of Datadouble's own pod, read from `/var/run/secrets/kubernetes.io/serviceaccount/namespace`.
- **Outside a cluster:** the kubeconfig context's namespace, or `default`.

When a spec sets a namespace, `ci init` for Jenkins Kubernetes agents and Argo CD refuses a side whose `--runner` differs, for jobs that start engines (`runtime_namespace` in the core).

`instructions` give a Jenkins Kubernetes cloud's credentials the Role that the Kubernetes plugin documents: pods with `patch` and `update`, `pods/exec`, `pods/log`, and watching events. These rules are held as data, with the service account's rules (`CLOUD_RULES`, `ACCOUNT_RULES`, `VOLUME_RULES`).

**Why:** Each side runs in its own namespace, named by `--runner`, and one spec serves both sides. So the spec cannot name a namespace that is right for both. The pod running Datadouble already knows its own namespace, as `kubectl` does. Following `kubectl` outside a cluster is the least surprising fallback. The CI/CD conformance suite grants exactly the Roles that `instructions` list, so they must be what the plugin needs.

Amends [decisions 73](#decision-73), [103](#decision-103) and [127](#decision-127).

### 134. File mode for the filesystem store {#decision-134}

**Decided:** The filesystem store takes `mode`, an octal string of three digits with an optional leading `0`. The default is `"0640"`.

- **Files.** Every file the store writes gets that mode with `chmod`, after it is written and before it is renamed into place. So the umask does not apply.
- **Directories.** Every directory the store creates, including its root, gets the mode plus the search bit wherever the mode has the read bit. For example, `0640` gives `0750`. Directories that already exist are left alone.
- **Refused modes.** Modes that give the group or others write access, or leave the owner without read and write, are refused when the store's settings are parsed, naming `mode`.
- Only the filesystem store has `mode`.
- `fetch`'s staging store is fixed at `0600`, so the channel files `fetch` writes through it stay `0600`. The rest of staging follows the umask.

**Why:** Files written through `mkstemp` were `0600`, so a web server serving an export store as its own user could read nothing `promote` wrote. Group read by default covers the usual setup (the server in `promote`'s user's group) without making images world-readable, and `"0644"` is one setting away.

Search follows read on directories, so whoever can read a file can reach it. Changing directories the store did not create would override an operator's choice. A mode that others can write would let another user change or remove what the store holds.

### 135. Where `k8s-secret` announces and withdraws {#decision-135}

**Decided:**

**Default namespace.** The `k8s-secret` announce adapter's `namespace` is optional. Left out, it resolves as the `kubernetes` runtime's does ([decision 133](#decision-133)), with the same helper and the adapter's own `kubeconfig` and `context`:

- **Inside a cluster** (no kubeconfig in the settings, `KUBECONFIG` unset or empty, and a service account namespace file): Datadouble's own pod's namespace.
- **Outside a cluster:** the kubeconfig context's namespace, or `default` when the context names none.

A context that `kubectl` cannot read (a bad kubeconfig, an unknown context) fails, naming the kubeconfig and context. This applies to the runtime too.

**Recording what was announced.** The copy registry records, for each `announce` entry, the targets the entry reported for a copy (`Copy.announced`).

- Entries are keyed by the adapter's name, with `name#2` for its second entry, and so on.
- One announcement may cover several copies, so each copy records all of the entry's targets.
- An adapter that fails part way reports what it wrote before failing (`AnnounceError.written`). That is recorded too, as is what earlier entries wrote.
- A failure to record is added to the adapter's error, rather than replacing it. After a successful announcement, it fails the command, naming every target announced but not recorded.

**Withdrawing.** `withdraw` gives each entry only its own recorded targets. `k8s-secret` deletes each Secret from the namespace recorded for it. It resolves its own namespace only for copies with nothing recorded.

Withdrawing is best effort and complete:

- Every adapter tries every target.
- The core makes and withdraws each entry on its own. So an entry that cannot be made (a missing token, an adapter no longer installed), or that fails with an `OSError` or `ValueError`, does not stop the others.
- Then it raises one error naming each announcement left behind. The error gives an entry's recorded targets when the adapter could not name them, and every target recorded under a key that no current entry has.
- The copies are already gone from the registry, so a person removes those leftovers by hand.

**Limits.**

- Entry keys are positional per adapter. Reordering or removing entries of the same adapter while copies are live leaves their announcements to be removed by hand.
- Every process that announces or releases with one spec must reach the same cluster through that entry.
- The releasing identity needs `delete` on Secrets in every namespace a copy was announced into.
- Known gap: a copy released between its announcement and the recording is withdrawn without the record, so in the resolved namespace.

**Why:** One spec serves both sides of the boundary, each in its own namespace. So an announce adapter that defaults to a fixed namespace forces every spec to name one. And `default` is a namespace that neither the Helm chart's Role nor the Jenkins `instructions` grant. Following the runtime keeps one rule for where Datadouble's Kubernetes objects go.

- A resolved default differs between processes (a laptop's context, a pod's own namespace). So withdrawing must use where the Secret went, not where the sweep would put it, or a copy's credentials would outlive the copy.
- Recording per entry keeps one entry from deleting by another's names. Targets do not name clusters, so the same-cluster rule is documented rather than checked.
- One unreachable namespace must not strand every other copy's credentials. Since released copies leave the registry, the error is the only place left to say what remains.
- Quietly falling back to `default` when a context cannot be read would write or look for Secrets in the wrong place.
- The release race is narrow, and left documented.

### 136. Dependency ranges, exact versions in the lock {#decision-136}

**Decided:** Requirements in `pyproject.toml` are ranges, normally a lower bound only. Exact versions live in `uv.lock`.

- Zensical's requirement is `>=0.1.1`.
- Dependabot's uv updates raise lower bounds, whatever `versioning-strategy` says. So when their changes are applied by hand, only `uv.lock` moves.

**Why:** Exact pins in `pyproject.toml` duplicate the lock and turn every release into a pull request. The lock already makes builds reproducible. A release that breaks the site fails `make docs` in CI before it can merge.

Amends [decision 46](#decision-46).

### 137. YAML is always block style {#decision-137}

**Decided:** YAML mappings are always written in block style, one key per line, never as flow mappings (`{path: /srv, local: {node: a}}`). This applies everywhere:

- specs;
- docs and skill examples;
- test fixtures;
- Helm values and templates;
- everything `ci init` generates.

A sequence item that is a mapping is written `- key: value`. Empty `{}` and `[]` stay. So does a short flow sequence of plain scalars (`include: [billing.*]`). A flow sequence holding a mapping does not.

`scripts/format_yaml.py` rewrites flow mappings in YAML files, Markdown `yaml` fences and Python triple-quoted strings. `make lint` runs it with `--check`.

**Why:** Block style reads the same in a diff, a review and a terminal. It takes a comment on any key, and never needs its braces counted.

### 138. CI pulls Docker Hub images through a mirror {#decision-138}

**Decided:** CI pulls Docker Hub images through Google's mirror, `mirror.gcr.io`, in every job that pulls images. These are the integration groups, the CI/CD conformance suites, the privileged k3s and btrfs jobs, the nightly hosted run, and the PR and release image builds.

**How each piece gets the mirror.**

- **The runner's Docker daemon.** A composite action (`.github/actions/docker-mirror`) adds the mirror (`registry-mirrors`, merged into `/etc/docker/daemon.json`) and restarts the daemon right after the checkout.
- **Buildx builders** get it from `.github/buildkitd.toml`.
- **k3s**, whose containerd pulls its own images, gets it from `compose.mirror.yaml`.
- **Kind's node** needs no mirror. The suites load every Docker Hub image its pods run from the runner's daemon, and Argo CD's images come from other registries.
- **Docker-in-Docker** gets none, because CI never starts it (`DOCKER=host`).

**Egress.** Each job's egress list adds `mirror.gcr.io:443`. That host serves its tokens, manifests and blobs itself, and a blob's redirect stays on that host. The list keeps Docker Hub's endpoints, since Docker, BuildKit and k3s fall back to Docker Hub when the mirror fails or lacks an image.

Images are pinned by digest, so the mirror cannot change what a job runs.

**Why:** Anonymous Docker Hub pulls share a rate limit per IP address across hosted runners. A run that hits it (`429 Too Many Requests`) fails every test that needed an image it hadn't pulled yet. Google's mirror needs no account or secret, and is a public pull-through cache of Docker Hub. Logging in to Docker Hub would need a secret that fork pull requests don't get.

### 139. Engine messages hide only data values {#decision-139}

*Amended by [decision 158](#decision-158).*

**Decided:** Engine messages hide only data values, not every quoted string.

**Data-bearing message shapes.** Each SQL engine adapter lists, in one place, the message shapes its engine uses to report data values:

- PostgreSQL: `invalid input syntax for type integer: "…"`, `Key (email)=(…) already exists`, `Failing row contains (…)`.
- MySQL: `Duplicate entry '…' for key`, `Incorrect integer value: '…' for column`, `near '…' at line 1`.
- SQL Server: `The duplicate key value is (…)`, `converting the varchar value '…'`, `Truncated value: '…'`, `character string '…'`.
- Oracle: ORA-01722, ORA-01438, and the ORA-03301/03302 details.

**Object names.** Each adapter also lists the words after which a quoted string names an object: `table`, `column`, `constraint`, `role`, `file` and the like, plus MySQL's `'user'@'host'` and `in 'field list'`.

**What the `Redactor` does.** The core's `Redactor`:

- hides those data values, each within its line. A value running over a line break is hidden too, up to its last closing text;
- keeps those object names;
- hides every other quoted string, including introducers such as `N'`, `E'` and `_utf8mb4'`.

**Messages a user raised.** A message a user raised hides every quoted string, names included. Datadouble recognizes one from the driver's code or, in a tool's output, from the code in its text:

- PostgreSQL: SQLSTATE P0001, or a context naming a procedural language (`PL/pgSQL`, `PL/Python`, `PL/Perl`, `PL/Tcl`).
- SQL Server: error numbers from 50000.
- Oracle: ORA-20000 to ORA-20999.

**MySQL.** MySQL keeps names only in a message that matches, whole, the server's own text for its error number. The adapter holds a table of those texts. Every quoted string is hidden in:

- a message with another number, or other text;
- error 1644 or a SQLSTATE of class 45 in the client's output.

A trigger can SIGNAL with any number, a real one included, and pymysql drops the SQLSTATE. In the client's output, an `ERROR n (state)` line followed by another line before the next error also counts as raised.

A trigger that reproduces a server message word for word keeps its names. That residual is accepted, since it can only put a value where that message puts a name.

**Container runtime failures.** When a failed tool's exit status is 125, 126 or 127 (`runtime_failure` in the core), its output is not redacted. It is trimmed and summarized like any other tool output.

**MySQL passwords with line breaks.** A MySQL connection URL whose password holds a line break is refused, naming the URL and not the value. `mysqldump` reads the password from an option file that holds one option per line.

**Why:**

- Database messages quote object names far more often than data values. An error is only useful when it says which table or constraint failed, which [decision 54](#decision-54) wants.
- Listing the data-bearing shapes per engine, from each engine's own message texts, makes a newly found shape a one-line addition. Hiding anything unclassified keeps a message nobody has looked at safe.
- A trigger or procedure can put any value in its own message, quoted after any word, so only hiding everything there is safe.
- A line break in a MySQL password would split it into a second option line, which `mysqldump` then reports, value and all, as an unknown option.
- `docker run` and `podman run` exit with 125 when they fail before the program starts (an image that cannot be pulled, an option the daemon refuses). They exit with 126 or 127 when the command cannot be run or is not found, as `docker exec` and a shell do. That covers the `kubernetes` runtime's `sh` wrapper too. That output is the container runtime's and holds no data. Hiding it hid the image's name in `Unable to find image "postgres:18.7-trixie" locally`.
- The engines' own tools exit with small statuses, so a program's own failure is not mistaken for the runtime's.

Amends [decision 54](#decision-54).

### 140. Adapters declare their remote settings {#decision-140}

**Decided:** An adapter declares the settings that name paths not on the machine running the job. `ci init` never mounts them.

**Declaring.** The adapter wraps its entry point in `datadouble.settings.remote`, giving each setting as a dotted key inside its settings, such as `@remote("nfs.path")`. An engine's keys are inside the source, such as `connection.patterns`. A key covers its whole value, list or mapping included. The wrapped entry point still builds the adapter as before.

**Using it.** `ci init` asks every installed adapter for its declared settings. Where an adapter is named in the spec (a source's engine, `files`, each store, `replicate.using`, each announcer, `runtime`), its declared settings are left out before the job's sections are searched for absolute paths. Secrets are still found in them.

**The declared settings:**

- `k8s-pv`: `nfs.path`, the export's path on the NFS server.
- `s3`: `prefix`, a key prefix in the bucket.
- `vault`: `mount` and `path`, inside Vault.
- `redis`: `connection.patterns`, key patterns on the source.

**The `files` section.** The core searches only its `connection`. The `select` tests, `exclude` names and `paths_from` paths are relative to the tree, and the `cleanup` commands run in the cleanup image.

**Why:** `ci init` mounts every absolute path a job's sections name, since only the adapter knows what its settings mean. A path on another machine then became a mount. On a Docker agent the job refused to start, or mounted an unrelated directory. On a Kubernetes agent `ci init` refused the spec, because the path was not on the work claim.

- Only the adapter knows which of its settings are elsewhere. A declaration on its entry point lets an adapter from outside this repository say so too, without the core knowing its name.
- Declaring the few remote settings keeps every existing local path mounted. Declaring the local ones instead would have every adapter list them, and a forgotten one would break a job at run time.
- Settings that are URLs (`s3://`, `https://`) never looked like paths, so they need no declaration.

Refines [decisions 100](#decision-100) and [127](#decision-127).

### 141. A text line in webhook notifications {#decision-141}

*(Amended by [decision 142](#decision-142).)*

**Decided:** A webhook notification's body has a `text` field. It is one line built only from the body's other fields:

```text
Datadouble shop: build failed (store_failed), generation 0193a7c21b4e9f30 - https://ci.example.com/job/datadouble-shop-build/42/
```

- The outcome reads `failed`, `passed with warnings` or `succeeded`.
- The error code, the generation and the run's page follow when they are set, and are left out when they are null.
- Whitespace in a field, such as a line break in a run's URL, becomes one space, so the line stays one line.

The other fields stay as they are. Datadouble builds `text` when it posts, so nothing can set it apart from them.

**Format.** A webhook target has a `format`:

- `json`, the default, posts every field and `text`.
- `chat` posts only `{"text": ...}`.

**Why:** Teams want job failures in a chat room, and each needed a service in between to reshape a small JSON body. Slack, Mattermost and Rocket.Chat incoming webhooks show `text` and ignore other keys. Google Chat answers `400` to any key it doesn't know ("Unknown name ... Cannot find field"), so `text` alone can't reach it. `chat` reaches all four. Keeping `json` as the default keeps the structured body for receivers written for it. Building the line only from the other fields keeps it within [decisions 18](#decision-18) and [54](#decision-54).

Amends [decision 125](#decision-125).

### 142. Recovery notifications {#decision-142}

**Decided:** `notify.when` takes `recovery`: the job succeeded, and its previous run did not (it failed, warned or was aborted).

**Email.** Each system's own mechanism, as for failures:

- Jenkins: `post { fixed { ... } }`, with a subject that says the job recovered. Jenkins judges `fixed` from the previous build: a success after a failed or unstable build, not an aborted one.
- GitLab: its Pipeline status emails never mail a recovery. `instructions` points to GitLab's Fixed pipeline notification, which mails only the pipeline's author (for a schedule, its owner), and to a webhook for the listed addresses.
- GitHub: none. `instructions` says so.
- Argo CD: email is refused, as before.

**Webhooks.** Datadouble posts them itself, so each generated job keeps a record of its last outcome:

- `ci init` names the record on each command line with `--ci-record FILE` (`ci.record` in JSON), only when `when` lists `recovery` and `to` lists a webhook.
- The production side records in the work directory (`ci init --work`), and the other side in staging (`fetch.staging`), both under `.datadouble-notify/`, as `<spec>.<job>.json`. A job with several command lines keeps one record per line (`<spec>.<job>.<n>.json`), since each line notifies on its own.
- Production jobs other than `build` don't otherwise use the work directory. With a recovery webhook, every production job mounts it, and `ci init` refuses production jobs without `--work`. Every non-production job already needs the `fetch` section, and `ci init` refuses a spec without it.
- Before its command, the job reads the record and marks it `running`. After the command, it writes the outcome. A success when the record held anything but `success`, `running` included, is a recovery. No record, as on the first run, is no recovery.
- The record holds only the outcome. A record that can't be read or written is a warning line, and never changes the job's outcome.
- The body gains `recovered`, true for a recovery and false otherwise. `outcome` is `success`, and `text` says `recovered`, in both `json` and `chat` formats.

A run that never reaches Datadouble, such as one stopped while its image is pulled, can't be recorded. The record keeps the run before it.

**Why:** Teams that get failure alerts want to know when a job is healthy again, without opening the CI system. CI systems know the previous run, but Datadouble's webhooks don't ask them, so the job keeps its own record on its own side, where the job already writes and which lasts between runs. The work directory and staging are those places. A separate record per command line keeps a job's lines from reading each other's outcomes. Marking the record `running` first counts a run stopped part-way, such as at its time limit, as one that did not succeed. Naming the record in the generated command line, rather than deriving it, gives `promote`, `lock` and `prune`, whose requests name no directory, a place too. Payloads stay within [decisions 18](#decision-18) and [54](#decision-54).

Amends [decisions 125](#decision-125) and [141](#decision-141).

### 143. Specs extend other specs, and each spec has its own lock {#decision-143}

*Amended by [decision 164](#decision-164).*

**Decided:** A spec file can extend other spec files, so that one copy comes in several sizes, and each spec's catalog lock is named after the spec.

**`extends`.** A top-level `extends` names a file or a list of files.

- Paths are relative to the directory of the file that names them. An absolute path fails, and so does a path outside the directory of the spec given to the command. Subdirectories are fine.
- Paths are lexical: symbolic links are never followed to name a file. The spec's directory is the directory of the `--spec` path as given, made absolute and normalized. A parent's path is the naming file's lexical directory joined with the name, normalized. The directory check is made on these paths, and they are what the layers record. A file's identity, for cycles and for placing it once, is its real path. So a link keeps its name, a relative path in a linked file starts from the link's directory, and a ConfigMap mounted as a directory (whose files are links into `..data`) reads like any directory.
- The files merge in one linear order: a depth-first post-order over `extends`, parents left to right, placing each file once, at its first appearance. Each file's own settings, without `extends`, then merge in that order. So each file applies exactly once, after all of its parents. A mapping merges key by key, at every depth. Any other value (a scalar, a list, `null`) replaces the earlier one. There is no syntax to remove a key.
- A parent need not be a valid spec. Only the merged spec is validated, once, against the usual schema, so an unknown option in any file fails.
- The merged `name` must differ from the `name` written in every file it extends.
- A file met again along one chain of `extends` fails, naming the chain (`a.yml -> b.yml -> a.yml`). A file that two branches extend merges once, before both: `combo.yml` extending `few.yml` and `nostore.yml`, which both extend `shop.yml`, merges `shop.yml`, `few.yml`, `nostore.yml`, `combo.yml`, so `shop.yml` doesn't undo `few.yml`.
- Parsing spec text without a file (`parse_spec`) refuses `extends`, since there is no directory to resolve from.
- `extends` is in the published JSON Schema and the spec reference, although the spec model never holds it.

**Provenance.** The plan and each image's manifest record `spec_layers`: each file's lexical path from the spec's directory and the SHA-256 of its bytes, in the merge order above, the spec's own file last.

**The `spec` command.** `datadouble spec --spec FILE` (`{"command": "spec"}`) returns the merged spec as written, without defaults or `extends`, and its layers. The CLI prints it as block-style YAML after a comment listing the layers.

**Locks.** The default lock is the spec's path with the suffix `.lock` (`shop-micro.yml` uses `shop-micro.lock`). Every spec that is run has its own. `--lock` still names any file. `lock --output DIR` writes the new lock under the current lock's file name: `DIR/<spec stem>.lock`, or the `--lock` file's name when given. When the default is missing and `catalog.lock` sits beside the spec, every command that uses the default fails and says to rename it.

**CI.** `ci init` reads the spec's own lock. On Argo CD, the values carry every layer, keyed by its path from the spec's directory, and the lock. The chart mounts each file at that path beside the spec, and the lock beside the spec under the spec's lock name.

**Example repository.** The example repository adds a micro size, `shop-micro.yml`, which extends `shop.yml`. Each spec has its own lock.

**Why:** Teams want a micro copy for laptops, a larger one for QA and a full anonymized one for staging. The sizes share their sources, references, anonymization and checks, and differ mostly in seeds. Copies of the spec drift. Image groups split one subset's tables into images that share one set of seeds, so they can't vary the rows. Keeping `extends` in the spec file makes each size one committed file that every command, request and generated job names like any spec. Listing overlays on the command line instead would put the size in every request and pipeline.

- Merging mappings and replacing everything else is predictable without a rule per setting. Validating only the merged spec lets a parent be a small overlay without losing typo checks.
- The directory rule keeps a spec's files together. The spec's directory is what a CI job receives, so parents outside it would be missing there.
- The name rule keeps two different specs from filing images under one identity.
- Merging each file once makes combining two sizes of one base work: re-merging the base for each branch would undo the earlier branch's overrides.
- Lexical paths name files the way the user and the CI system see them. Argo CD mounts each layer at its recorded path, and a ConfigMap's keys are the link names, not the `..data` targets. Rejecting links would refuse mounted ConfigMaps outright.
- A lock per spec is one rule that is right even when a size changes `sources` or `exclude`. Sizes that change only seeds re-lock separately after a schema change, and `ci init` already writes a `lock` job per spec. Reading a leftover `catalog.lock` silently could apply one spec's reviewed lock to another, so it fails loudly ([decision 10](#decision-10)'s rule).

Refines [decision 39](#decision-39). Amends [decisions 103](#decision-103), [106](#decision-106) and [123](#decision-123).

### 144. Where CI jobs find the spec {#decision-144}

**Decided:** `ci init --spec-source` (`spec_source` in the `ci.init` request) says where generated jobs find the spec's directory: the spec, the specs it extends and its lock. `--spec` stays the local path `ci init` reads and checks. The jobs pass `--spec <their spec directory>/<the spec's file name>`, so the parents and the lock are found by the same rules in every source.

- **`checkout`** (the default) is the CI system's checkout of the repository the configuration lives in. Only this source needs the spec inside the repository root.
- **`mounted`** (`{"mounted": {"path": ..., "config_map": ...}}`) is a directory already at an absolute path in the job. On Docker agents it is a path on the runner, mounted like the spec's other host paths. On Kubernetes agents (Jenkins with `--agent kubernetes`, and Argo CD) it is a ConfigMap someone else manages, named in `config_map` (checked as a Kubernetes object name), which the pod mounts read-only at the path and which never joins the work claim's paths. `ci init` fails when a Kubernetes agent has no ConfigMap, when a Docker agent names one, and when the spec reads a file from a subdirectory, which a ConfigMap can't hold. On Argo CD the chart mounts the named ConfigMap instead of rendering its own.
- **`git`** (`{"git": {"url": ..., "ref": ..., "path": ..., "credential": ...}}`) is a directory in another repository. Each job clones `ref` into `.datadouble-spec` in its workspace before Datadouble runs, and reads the spec from `path` in the clone. `ref` is a branch by its name, a tag as `refs/tags/<tag>` (Jenkins' Git plugin doesn't recognize a bare tag) or a commit by its full SHA, and can't start with `-`. `credential` names the system's secret (a GitHub secret, a GitLab CI/CD variable, a Jenkins credential ID), which the response lists among its `environment`. The URL never holds a password. GitHub Actions adds a second `actions/checkout` step at the pinned version. GitLab adds a `before_script` to each generated job, outside the integrity-pinned template. It fetches with the runner host's `git`, through a credential helper that is scoped to the repository's host and reads the masked variable. The URL and ref are written into the script, not into variables a pipeline run could override. Jenkins adds a `spec` stage with `checkout scmGit` inside `dir('.datadouble-spec')`. Argo CD refuses `git`, naming `checkout` and `mounted`.

**Why:** Some teams keep pipeline configuration apart from specs: a platform team that installs jobs for many teams, jobs run against a branch or an uncommitted directory, runners that shouldn't hold credentials for the specs' repository. The spec's directory is the unit because the lock and the specs a spec extends live there ([decision 143](#decision-143)), so every source delivers them together. Each CI system already checks out code with its own credential store and shows the checkout as its own step, so the CI system clones rather than Datadouble. Having the core accept a remote spec would put a git client and git credentials in the image and the core. Argo CD's chart has nothing that clones, and its values or a ConfigMap already deliver the directory.

Amends [decisions 100](#decision-100), [103](#decision-103) and [127](#decision-127).

### 145. Other claims for the CI job's own pod {#decision-145}

**Decided:** The `kubernetes` runtime's settings take `claims`, a list of more PersistentVolumeClaims (`claim`, a Kubernetes object name, and `mount`, an absolute path). They are for `ci init`. Jenkins' Kubernetes agents and the Argo CD chart mount each one, beside the `datadouble` work claim, in the pod of each job with a path on it; an Argo CD pod that runs a follower after its leader mounts both jobs' claims. `instructions` list each claim the side's jobs mount. A job mounts only the claims its paths are on, so one spec can name a claim only one side has, such as production's export. The runtime ignores them: engine pods mount only `claim`.

- A path a job mounts may be on one of these claims instead of under the work claim's mount. `ci init` leaves those paths out when it checks the work claim, or works out its directory.
- A job that starts engines (`build`, `provision`, `release`) may not name a path on one. Engine pods can't see these claims, so the store, staging and the work directory stay on the work claim.
- `ci init` refuses a list entry that isn't exactly a claim and a mount, the work claim's name, a name listed twice, a mount that isn't an absolute directory other than `/` without `..`, and mounts inside each other or overlapping the work claim's mount or a path the pod already uses (`/etc/datadouble-boundary`, `/home/jenkins`, `/workspace`, a mounted spec directory). It normalises each mount first, so `//export` and `/export/.` are `/export`.
- The `claims` setting never becomes a host path itself.

**Why:** On Kubernetes, every path the spec names lived on one claim, which also holds the production work directory and the source data extracted into it. A filesystem export is often a directory a web server serves to the other side, through the read-only `http` fetch store. Putting the export there meant putting the whole claim on the web server's share, so keeping the work directory private depended on the web server's configuration, outside the boundary Datadouble draws. A second claim for the export keeps the share to the export alone. Only Datadouble's own process reads and writes the export, so engine pods need not mount it, and the rule that every engine path is on the work claim still holds.

Amends [decisions 103](#decision-103) and [127](#decision-127).

### 146. Jobs without triggers, for trying a branch {#decision-146}

**Decided:** `ci init --manual` (`manual` in the `ci.init` request) generates the usual jobs without their schedules and follow-on triggers (`promote` after `build`, a pool's `provision` after `fetch`), so only a person starts them. Request triggers stay, since a request asks for its on-demand copies. The on-demand `release` keeps its sweep of expired copies for a person to start. Everything else is unchanged: commands, secrets, mounts, pods and names, so a branch's jobs share the spec's store, work directory, export and outcome records with the real ones unless the branch's spec gives its own. Argo CD is the exception for names: a `--manual` Application, its Helm release and what it creates are `datadouble-<spec>-<side>-manual`, since applying one under the real name would replace the real jobs. Each generated file's header says it was generated with `--manual` and why it has no triggers. Each system renders the jobs as it renders any job without those triggers: Jenkinsfiles without a `triggers` block whose `prune` is a dry run unless `DRY_RUN` is unticked (so the build that registers its parameters removes nothing), GitHub workflows with `workflow_dispatch` and pull request events only, GitLab rules for pipelines run by hand or through the API, and suspended Argo CD CronJobs with no followers.

**Why:** Testing a change to a spec or its jobs means running the branch's jobs beside the real ones, with the same runners and secrets. Generated as usual, those jobs keep their schedules, so a branch's `fetch` would poll every 15 minutes beside the real one, and Jenkins applies a Jenkinsfile's triggers after its first run, even a run by hand. Leaving the triggers out, rather than adding a switch the jobs check at run time, keeps the jobs identical in what they run and needs nothing from the CI system.

Amends [decision 100](#decision-100).

### 147. Loading Datadouble's CI code from a mirror {#decision-147}

**Decided:** `ci init --library-remote URL` (`library_remote` in the `ci.init` request) names a Git mirror of this repository. Jenkinsfiles load the shared library from it, in `library(... modernSCM(... remote: ...))`, and Argo CD Applications install the chart from it (`repoURL`), at the release's tag as before. Left out, both use the public repository. The URL is checked only so it fits a quoted string: non-empty, without spaces, quotes or backslashes. GitHub Actions and GitLab refuse it. GitHub resolves an action by owner and repository on its own instance, not by URL, and GitLab includes the job template as a file pinned by SHA-256, not from a repository.

**Why:** A Jenkins controller clones the library before any agent starts, and Argo CD clones the chart when it syncs. Many can reach only a Git server inside their network. The image already had `--image` for the same problem, but the library's URL could only be changed by editing the generated files, which the next `ci init` undoes. One option for both systems, rather than one each, since both clone the same repository at the same tag.

Amends [decisions 100](#decision-100) and [103](#decision-103).

### 148. Keyless signing only where jobs get an identity token {#decision-148}

**Decided:** Each CI/CD adapter declares whether its `build` jobs get the system's identity token (`identity_token`). `ci init` refuses a keyless `build` job (`signing.cosign.keyless: true`) for a system whose jobs don't, and asks for a key pair. Of the shipped systems, GitHub Actions and GitLab declare it: the GitHub `build` workflow requests the token with `id-token: write`, and the GitLab `build` job with `id_tokens:` and `aud: sigstore`. Jenkins and Argo CD don't. Other jobs are unaffected, since only `build` signs.

**Why:** cosign signs keyless by trading an OpenID Connect token from the CI system for a short-lived certificate. Without the token, the generated job ran a whole build and failed at the last step, when `store` tried to sign. Refusing at `ci init` reports the problem before anything runs. A capability on the adapter, like its `agents`, keeps the core free of system names, and a system that learns to request the token only changes its own adapter.

Amends [decision 58](#decision-58).

### 149. A group's image lines travel together {#decision-149}

**Decided:** A spec with `files` gives each group two image lines in the same generation: the database's and the files'. Non-production treats them as one.

- **`fetch`** stages every line of the group. `fetch.engine_version` chooses among the database's lines, and the files line is its newest. Every line's export channel must name the same generation, or `fetch` fails and the next run tries again (a `promote` still copying leaves them apart). It checks every line's signature and hash before it stages any, then stages the generation on all of them or none. The files line is always fetched physical, the only format files images have, whatever `fetch.format` says.
- **Staging** keeps each line in its own directory, with its own `active` channel, as before. `activate` moves every line's channel to a generation staged on all of them.
- **A copy is the database plus its files.** One copy record, in the database line's `copies.json`, has a `files` location beside its own. The replicate adapter makes the files as a volume named `<copy id>-files`, whatever kind of copy it makes: a sibling directory (`filesystem`), a sibling subvolume (`btrfs`), a Docker volume `datadouble-<copy id>-files` (`docker-volume`, also for instance copies), or a directory and a PersistentVolume `datadouble-<copy id>-files` labelled with the same copy and `engine: files` (`k8s-pv`). On Kubernetes the database's volume decides whether the copy is claimed. `release` and pool recycling remove both.
- **`announce`** adds the files' location to the copy's with a `files_` prefix: `files_path`, `files_volume` or `files_persistent_volume`, so dotenv has `DATADOUBLE_FILES_PATH`.
- **Locks.** `fetch`, `replicate`, `claim` and `release` hold every line's lock, in a fixed order.
- **`prune`** applies `keep_versions` to each engine's lines separately, so the files line never counts as an old version of the database's.

A spec without `files` has one line per group and works as before.

**Why:** `promote` copied both lines, but `fetch`, `replicate` and `activate` each chose one line per group, in practice the database's. Copies had the database without the files its rows name. Staging both lines all or nothing keeps a copy's database and files from the same build, and one copy record keeps claiming, pool sizes and release as simple as for a database alone. Separate copy records for the files would leave consumers pairing them up, and one volume holding both would change the layout servers start on. Files have no server, so even instance copies hold them as a volume.

Amends [decisions 61](#decision-61) and [97](#decision-97).

### 150. Faker inputs are normalized per kind, and fakes take their shape {#decision-150}

**Decided:** A `faker` value is seeded from the input normalized for its kind. Emails are trimmed and case-folded. Phone numbers keep their digits, less the leading `1` of an 11-digit number. Names, addresses, postcodes and companies are trimmed, case-folded and have their spacing collapsed. URLs, IP addresses, text and dates of birth are used as they are. The fake then follows the input's case (all upper, all lower, or as generated), and a phone number of ten digits, or eleven starting with `1`, keeps its layout with the fake's digits in place of its own. This is always on. `hash` and `format_preserving` stay exact.

**Why:** Deterministic fakes exist so the same person looks the same in every table, but sources rarely store a value byte for byte the same way twice, so equal people got unrelated fakes. No one wants `Alice@Example.com` and `alice@example.com` to be two people, so there is no switch to turn it off. Shaping keeps fakes inside the column's width and format: a fixed `+1-NXX-555-01NN` did not fit a `VARCHAR(10)` of digits. Hash and format-preserving rules serve keys, where a difference in case can be a different key.

### 151. Rules for values inside JSON, computed in Datadouble {#decision-151}

**Decided:** A `paths` rule maps JSON paths in a column to rules for the values they find. Paths are a subset of JSONPath: `$`, `.name`, `["name"]`, `[n]`, `[*]` and `.*`. A path's rule is `faker`, `hash`, `format_preserving`, `null` or `paths`, never `expression` or `unique`. The rule runs value by value in the Datadouble process, like `faker`: each distinct document is parsed, rewritten and applied through the adapter's existing mapping. Only values that exist change. Text that is not JSON stays as it is, and an object or array under a value rule fails the run. Adapters declare whether value rules read their JSON columns as text (`json_text`); PostgreSQL, MySQL and SQL Server do. Elsewhere `paths` applies to text columns only.

**Why:** Personal data inside JSON was handled with hooks or expressions of `JSON_SET` and constants. Those gave the same person a deterministic fake in one table and a constant inside JSON, added members that weren't there, and differ on every engine. Rewriting in Python reuses the generator, normalization and per-table update every engine already has, so every adapter with value rules supports it without engine-specific JSON functions. Reading every distinct document costs what `faker` on a large text column costs. Document stores hold objects, not JSON text, and their nested fields already have field paths. Oracle reads JSON columns as `CLOB`, which its value rules cannot compare, so it doesn't declare `json_text`. Failing on an object under a value rule follows the fail-loudly principle: replacing an object with a string is almost always a mistake in the path.

### 152. Scrubbing free text in Datadouble, with the deterministic fakes {#decision-152}

*Amended by [decision 177](#decision-177).*

**Decided:** A `scrub` rule lists `email`, `phone_number` or both. It finds emails with `(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+[.][A-Za-z]{2,}` and North American ten-digit phone numbers, with an optional `1` or `+1` in front, with `(?<![0-9])(?:[+]?1[-. ]?)?[(]?[2-9][0-9]{2}[)]?[-. ]?[0-9]{3}[-. ]?[0-9]{4}(?![0-9])`, and replaces each match with the `faker` value of the same kind, normalized and shaped as for a whole column. The rest of the text stays. It runs value by value in the Datadouble process, like `faker`, and can be the rule at a JSON path.

**Why:** Free text is worth keeping in copies, but holds whatever people typed. Running the patterns in each engine's SQL with constant replacements would avoid reading every distinct text through Datadouble. It would also lose consistency, since an address in a note would no longer match the same customer's fake email, and regular expression support differs: MySQL before 8.0 has no `REGEXP_REPLACE`, and SQL Server only gained it in 2025. Reading distinct values is what `faker` already does. The patterns are narrow on purpose: requiring that a phone number not touch other digits leaves order numbers and dates alone. Other countries' formats and other kinds of personal data are not attempted. A strategy that claimed to find names in text would invite trust it cannot earn.

### 153. Generated columns are anonymized through their sources {#decision-153}

**Decided:** The catalog records, for each generated or computed column, the columns its expression reads (`generated_from`). PostgreSQL reads them from `pg_depend`. MySQL, SQL Server and Oracle find the table's quoted column names in the stored expression. The plan refuses every anonymization rule on a generated column and names its sources. A change to a column's sources is a column change for strict mode.

**Why:** Engines refuse to update generated columns, so such a rule failed in `transform`, hours into a build. Even where it could run, it would leave the real value in the source column. Recording the sources in the lock lets the plan say which column to anonymize without reading the source again. Matching quoted names, rather than parsing each engine's expression language, is enough to point at the right column; a quoted name inside a string literal can add a false source, which only widens the advice.

### 154. Stages link or move a database's files where nothing writes them {#decision-154}

**Decided:** Every copy of a directory tree tries the cheapest method first: a clone that shares data blocks (`FICLONE` on Linux, `clonefile` on macOS), then Linux's `copy_file_range`, then an ordinary copy. Where a stage's copy is never written while its source still matters, the stage makes hard links or moves the files instead:

- **`package`** may hard-link a physical image's files to the transformed database's (`link_tree`), as the filesystem adapter does with its file tree. Archiving only reads them, and the links are removed afterwards. Before adding `package.accounts`, the run gives the image files of its own (`detach_tree`), because adding accounts starts a server on the image. The database engines build their physical images on a fresh server instead ([decision 157](#decision-157)); SQL Server and Oracle move that server's files into the image (`move_tree`), since the fresh server is removed straight afterwards.
- **`restore`** may move a physical image's files out of the unpacked archive (`move_tree`). The `WorkingDatabases.restore` contract says the caller passes an unpacked archive it removes afterwards, which holds for `verify` and the conformance suite.
- **`transform`** and `replicate` keep full copies, cloned where possible. `transform` writes its copy, and the loaded database must stay intact so a run can resume from `transform`. A copy's server writes its files, and the staged image must stay intact for the next copy.

A link or move falls back to a copy where it fails, such as across two filesystems.

**Why:** On filesystems without block sharing, such as ext4, every stage copy was a full copy, so a run of a large database needed several times its size in scratch space and spent minutes per copy. Hard links take no space, but a write through either name changes both, and database servers write their files in place. Linking only where nothing writes, and detaching before the one step that does, keeps the transformed database unchanged. A contract on `restore`, rather than a new parameter, keeps the adapter interface as it was; an adapter that still copies stays correct.

### 155. The PII scan reads JSON documents {#decision-155}

**Decided:**

- The scan reads JSON columns as well as text columns. A value that is a JSON object or array is parsed, and so is a JSON string inside it that holds an object or array. Each value inside is checked on its own and reported under its column and JSON path, such as `events.payload$.user.email`.
- A path names a key only when it repeats: it appears in at least 10 of the column's documents and in at least 1% of them. Any other key is `.*`, as is a key that is not a plain identifier or that a detector flags. `[*]` is any array element.
- New kinds that fail: public IPv4 and IPv6 addresses (`ip-address`), and phone numbers written as a whole E.164 value (a `+1` number must be valid NANP). Addresses that are not public (private, loopback, link-local, shared, multicast, unspecified, documentation) pass, and a dotted quad right after `word/` is a version. A whole-value unformatted NANP number fails in a column or key named for a phone, and warns (`possible-phone`) anywhere else.
- Key-based kinds inside JSON documents: `personal-name`, `street-address`, `postcode` and `date-of-birth`, for non-placeholder values. Name keys such as `first_name` or `customer_name` always count; a bare `name` counts only when the table, the column, the parent key or a sibling key points to a person. They are warnings until fakes have their own vocabulary ([#186](https://github.com/datadouble/datadouble/issues/186)).
- An adapter that cannot read a whole value yields it as unscanned, and the report warns, naming the column. Oracle reads LOBs whole up to 16 MB.
- `verify.pii_scan.allow` takes `table.column$.path` keys. Paths use the `paths` rule syntax ([decision 151](#decision-151)), and the paths reports name are in that syntax, so they can be copied into an allow entry. Path patterns match the value at the path. An entry's patterns are a list, for every kind, or a mapping from kinds to patterns, so an allowance for one kind can't hide another.
- A card number is 15 or 16 digits with a brand's prefix and a length that brand issues, as well as a Luhn check digit, and must not be part of a longer alphanumeric token. Other lengths a brand issues (13, 14, 17 to 19 digits) are left to locale packs.

**Why:** Personal data in JSON was invisible: JSON columns were not read, and a document in a text column was one string. A path says where to look without repeating the value, which keeps decision 55, and naming only repeating keys keeps data used as a key, such as a user name, out of it. Ten bare digits are as often an identifier, so outside a phone field they warn rather than break the build. Non-public addresses identify no one. One random digit string in ten passes the Luhn check, so long identifiers failed as cards until the prefix and length had to match a brand. Even then, an ID family that shares a brand's prefix fails at the Luhn rate, about one value in ten; counting only 15 and 16 digits, the lengths nearly every card has, keeps 17- to 19-digit IDs out entirely, at the cost of missing rarer and regional card lengths. A key-based finding can't yet tell a real name from one the anonymizer generated, so failing on it would fail most anonymized images. Names and street addresses in free text have no shape to check, and stay out of scope.

Amends [decision 55](#decision-55).

### 156. Transform commits as it goes, in chunks of an integer key {#decision-156}

**Decided:** No transaction spans the `transform` stage. The SQL engines run each table's rules as one `UPDATE` per chunk, and every chunk commits on its own. A table is split when its primary key is a single integer column that is not nullable and that no rule changes; the core works this out from the plan's catalog and passes it to the adapter (`Transformation.keys`). Chunks are ranges `(low, high]` of that column, each `transform.chunk_rows` rows long (10,000 by default), and each range's upper end is found by reading the key in order from the last one. Every other table is updated in one statement. An expression that reads other rows of its own table sees the rows earlier chunks changed. The tables of replacements that value rules join against last for the session, not the transaction: plain temporary tables on MySQL, PostgreSQL and SQL Server, and a global temporary table `ON COMMIT PRESERVE ROWS` on Oracle. `after_transform` hooks run after the rules, each committing on its own.

**Why:** On a large table, one transaction meant an undo log as large as the change, locks held for hours, no progress, and a rollback of everything when the last statement failed. The atomicity bought nothing: the working copy is private, and a failed `transform` writes no stage manifest, so `package` refuses it and a resumed build discards it and copies the loaded database again. Only integer keys are used because a range bound read back from the server and sent again must compare exactly as the stored value does. A timestamp with more precision than Python's, a decimal, a float or a string with a collation could put a row in two ranges, and a value rule applied twice turns an already replaced value into `NULL`. A key of several columns can repeat its first column across many rows, which would make a range far longer than a chunk, and a nullable key (an Oracle key that isn't enforced) has rows no range holds. Keyset ranges keep each statement to `chunk_rows` rows however sparse the keys are.

### 157. Physical images are built on a clean server {#decision-157}

**Decided:** A physical image is never a copy of the working database's files. The package stage restores the anonymized data into a freshly initialized server and packages that server's files instead:

- **MySQL** dumps with `mysqldump` and loads the dump into a fresh data directory, after installing the plugins the working server had and copying `mysqld-auto.cnf`, which holds the settings made with `SET PERSIST`.
- **PostgreSQL** dumps each database with `pg_dump` and restores it with `pg_restore` into a fresh cluster, copying `postgresql.auto.conf`, which holds the settings made with `ALTER SYSTEM`.
- **SQL Server** writes the logical image and loads it into a new database on a fresh instance, then detaches it.
- **Oracle** writes the logical image and loads it into a new pluggable database, then unplugs it.
- **MongoDB** dumps with `mongodump` and restores with `mongorestore` into a fresh server.
- **Elasticsearch and OpenSearch** export the logical dump and load it into a fresh node, then take the snapshot there.
- **Redis** is unchanged: each save writes its RDB file afresh, holding the current keys only.

The integration tests of MySQL, PostgreSQL, SQL Server, Oracle, MongoDB, Elasticsearch and OpenSearch plant values that a rule replaces and fail if any file of the physical image holds one, as UTF-8 or UTF-16 in either byte order. The values are random strings with no shared prefix, so engines that compress their files store them as written.

**Why:** The working database's files keep values anonymization replaced. On MySQL the test found them in an undo tablespace, the redo log, the doublewrite file and the table's own files; on PostgreSQL in the heap and the write-ahead log; on SQL Server in the data and log files; on Oracle in the pluggable database's undo tablespace and data file; on MongoDB in the collection's own file. Elasticsearch's test found none in the working node's snapshot at its small size, but Lucene keeps a rewritten document's old version until a merge, and a retention lease can keep it through one, so the snapshot is taken on a fresh node too. Anyone with a copy of a physical image could read them. Scrubbing each engine's logs, temporary files and free space in place depends on server internals that differ by version, and every missed corner leaks. A server that never saw the old values can't hold them anywhere, and the same step makes the image compact, so rules that blank large columns shrink it. The cost is one restore of the whole database per physical image, about as long as `load`; logical-only builds don't pay it. A physical image now holds what the logical image holds, which `verify` already checks restores and passes; server state outside the databases that the logical image doesn't carry is listed in the architecture page, under what a physical image holds.

Amends [decision 154](#decision-154).

### 158. Engine errors explain their codes, and trust statements that run no user code {#decision-158}

**Decided:** Engine errors say what their codes mean, name the rules a failing transform ran, and keep schema names in more messages:

- **Meanings.** Each SQL engine adapter keeps a table of meanings for the codes it sees most: the engine's symbolic name, where it has one (MySQL's `ER_...`, PostgreSQL's condition names), and a one-line plain explanation. The message becomes `[code NAME] <redacted message> (<explanation>)`; Oracle's codes lead the message already, so only the explanation is added. A message a user raised says so instead, since its code is whatever its author chose. A failed tool gets the explanation of the last code in its output. The core holds the `Meaning` type and the formatting; the tables stay in the adapters.
- **Rules.** Transform's per-table `UPDATE` reports `anonymizing <table> with the rules for <columns>`.
- **More MySQL templates.** The table of the server's own texts covers the common schema errors that name objects and never quote data: generated columns, non-updatable targets, views, foreign keys, duplicate and missing columns and keys, lock waits and deadlocks, full tables and lost connections. Each has a test with the server's text.
- **Statements that run no user code.** MySQL's transform `UPDATE` for a table whose rules include no `expression` rule is passed to the redactor as not raised, whatever its number and text. Its message keeps the names kind words introduce and still hides data-bearing shapes and every unclassified quoted string. Hooks, expression rules and every other statement keep the template check.

**Why:** `[3105]` with its names hidden told the reader neither what failed nor where. A plain explanation of the code costs nothing, since it is fixed text and carries no data. The template check exists because a trigger or routine can SIGNAL any number with any text ([decision 139](#decision-139)). In transform, triggers are set aside while the rules run, and a `null`, `faker`, `hash` or `format_preserving` rule compiles to an `UPDATE` that calls no stored function: the replacements come from a temporary table Datadouble fills. So no user code runs in that statement and no message in it can be a user's own. An `expression` rule can call a stored function that SIGNALs, and a hook is user SQL, so neither is trusted. PostgreSQL, SQL Server and Oracle tell user-raised errors from the code and context the driver reports, so they need no such exception.

Amends [decisions 54](#decision-54) and [139](#decision-139).

### 159. Progress lines on standard error while a run works {#decision-159}

**Decided:** `datadouble run` writes progress to standard error as it works. Each stage writes a line when it starts and one when it finishes or fails, with its time, and the run's last line adds its outcome. The core and the adapters write a line for each step, such as `extracting table 3 of 40, shop.orders`. After a minute without other lines, a heartbeat says what the stage is still doing and the latest running count. Lines are plain text with an elapsed-time stamp, never carriage returns or terminal codes, whether or not standard error is a terminal. They name objects and give counts, never data values. The core marks stages. Adapters call `progress.each`, `progress.item`, `progress.step` and `progress.count`, which do nothing when no reporter is open. The run request's `progress` turns it on. It is `false` by default, and the CLI's `run` sets it to `true` unless given `--quiet`.

**Why:** A build runs for hours and its response arrives at the end, so a CI log showed nothing for hours and an operator couldn't tell a slow stage from a hung one. Standard error keeps standard output, and so `--json`, unchanged. One format for terminals and CI logs keeps the output simple and readable in logs that don't interpret carriage returns. A field on the request rather than a CLI-only flag keeps the JSON API and the CLI equal. It is off by default in JSON, because a program that pipes standard error without reading it would stall the run once the pipe filled. A context-local reporter, rather than a parameter on every adapter interface, lets adapters report progress without changing their protocols, and an adapter that reports nothing still gets stage lines and heartbeats.

### 160. `discover` gathers evidence; the spec stays the person's {#decision-160}

*Amended by [decisions 177](#decision-177) and [182](#decision-182).*

**Decided:** `datadouble discover --spec SPEC --output DIR` (the `discover` request) profiles a spec's sources and writes evidence for writing the spec. It never edits the spec.

- It writes `bundle.json`, the whole result, which is also the response's `bundle`; `summary.md`, the same for people; `suggested.yml`, an overlay of suggested `exclude`, `virtual_fks` and `anonymize` entries; and `sizes/<window>.yml`, the seeds behind each size estimate.
- The bundle has a versioned schema (`version: 1`), documented on the discover page. It is the input contract for tools and AI agents. The version changes when a field changes meaning or is removed.
- Suggestions are heuristics, labelled as such in every file: clutter names become excludes (a glob only when it matches nothing but clutter), inferred references matched at 95% or more become virtual foreign keys, and each personal-looking column without a rule gets the first rule that fits it: a `paths` rule for named JSON paths that hold personal values, `scrub` for free text whose only matches are emails and phone numbers, and otherwise a faker, `format_preserving`, `hash` or `null` rule. A key column gets none. A generated column gets none either (decision 153); its rule goes on its source when it has exactly one.
- It takes the spec's `exclude`, `structure_only` and `anonymize` into account, so running it again shows what is left.
- Its core is deterministic and calls no AI model. The outcome is `warning` when a query was skipped, `success` otherwise; findings don't change it.

**Why:** Writing the first spec for a large database means decisions only people can make: which tables an application reads, how big each copy should be, what to fake. They need evidence that is too slow to gather by hand. Editing the spec would make those decisions for them, and a heuristic that guesses wrong would quietly copy or drop data. A stable bundle lets any tool or agent build on the evidence without parsing prose.

### 161. Discover's two levels, enforced by Datadouble {#decision-161}

**Decided:** `discover` runs at one of two levels.

- **`profile`**, the default, reads a bounded sample of rows into memory and reduces it there to counts, classes and shapes. No file and no response holds a data value. A JSON key appears in a path only when it looks like a field name and appears in at least 10 sampled documents and 1% of them, the PII scan's rule for naming a key; otherwise it shows as `<kind>` for a detector match or `*`. A time column's newest value is reported to the day, and a column whose name suggests personal data is never the time column. Every file discover writes is readable by its owner only, and each run removes the `samples.json` and `sizes/` files an earlier run left.
- **`sample`** also writes up to `sample_values` rows per table (5 by default, at most 50), each value cut to 500 characters, to `samples.json`, and only there. It needs `acknowledge_destination`, free text naming where the values will go. Datadouble records it with the operating-system user and the time in the bundle, the summary and `samples.json`. The option is refused at the `profile` level, and no setting or environment variable supplies it.
- Both levels read the source, so both need the privacy boundary mark (decision 98).

**Why:** Some decisions need only aggregates, which decision 55 already says are safe to report. Others, such as what a free-text or JSON column holds, need someone to read values. Putting the gate in Datadouble, not in an agent's instructions, makes it hold for every caller. The acknowledgment can't check that a destination is allowed, but it makes sending values a deliberate, recorded act, per run. Keeping values in their own file leaves the profile shareable, and the bundle carries no values even at the `sample` level.

### 162. AI assistance is a skill, not a client {#decision-162}

*Amended by [decision 181](#decision-181).*

**Decided:** Datadouble supports AI-assisted spec writing through the `datadouble-discover` agent skill, not an embedded model client.

- The skill runs `discover` at the `profile` level, or asks the person to run it inside the boundary and share the bundle. It asks the person about sizes and which tables to keep, empty or fake, and searches the application's code for table names. It proposes rules that keep fake values consistent across tables, shows the person only aggregates and made-up examples, and checks its changes with `spec` and `plan`.
- It moves to the `sample` level only when the person asks and names the destination. Rule 6 of the skills' rules gains one carve-out for `samples.json`: read it as the skill says, and never repeat its values.
- An optional hook that hands the bundle to an operator's own analysis program is a separate question ([#177](https://github.com/datadouble/datadouble/issues/177)).

**Why:** Agents already run where people work. Each organization has its own approved model endpoints and providers, and a client in Datadouble would have to pick some and keep up with them all. What Datadouble must own is the boundary around values (decision 161), and that is the same for every agent. The carve-out to rule 6 is what makes the `sample` level useful to an agent at all; its conditions match the gate's.

### 163. Profiling through an optional engine interface {#decision-163}

**Decided:** An engine adapter supports `discover` by giving its source sessions a `profile(timeout)` method (the `Profiling` protocol), which opens a `Profile`: table statistics, bounded samples as text, counts since a time, a column's newest value, reference match counts, and a seed condition for a window in the engine's language. The core holds every heuristic. PostgreSQL and MySQL implement it; for other engines `discover` fails with `discover_failed`.

Every query is meant for a production replica:

- Connections are set read-only and to UTC first. Each query is limited to `timeout` seconds (30 by default): `statement_timeout` on PostgreSQL, `max_execution_time` on MySQL. A query past the limit raises `ProfileTimeoutError`. That, or any other engine error, is recorded under `skipped` with its reason, and discover carries on, with an estimate from the sample where it can.
- Statistics come from the engine's catalog (`pg_class`; `information_schema` read fresh on MySQL), without reading rows.
- Samples return at most `sample_rows` rows. PostgreSQL samples tables estimated at over 100,000 rows by page with `TABLESAMPLE SYSTEM`, reads smaller ones whole, and picks the rows at random from what it read. MySQL has no page sampling, so it reads the newest rows by a single-column primary key, through its index.
- Exact window counts and newest values are read only for columns that lead a B-tree index (valid and not partial, on PostgreSQL). One query counts every window, in a single range scan from the widest. Other tables' windows are estimated from the sample.
- A reference check reads at most ten times `sample_rows` child rows, keeps up to `sample_rows` non-null values, and looks each up by the parent's primary key. PostgreSQL can't join across databases, so it doesn't check pairs that span two.

**Why:** Profiling queries are engine-specific, and the core holds no engine logic. An optional protocol, checked at run time as `Accounts` is, lets other engines add support without changing the core, and lets discover fail clearly where they haven't. The source is often a production replica of hundreds of gigabytes, so every query is bounded in rows and time rather than trusted to be cheap.

### 164. The directory rule for `extends` follows symbolic links {#decision-164}

**Decided:** The path to each file a spec extends must stay inside the spec's directory as written, and so must every symbolic link on the way to it. Datadouble follows each link inside the directory one step at a time. A link fails when its target is absolute, or when its relative target climbs out of the directory at any step, even to come back in. The error names the file as written and the link, with its target. Paths are still recorded as written, in the layers and the lock name, and a relative path in a linked file still starts from the link's directory.

**Why:** The directory rule exists because the spec's directory is what a CI job gets, often under another path. Checking only the path as written let a link inside the directory point at a file outside it, so the spec read fine locally and the job got a link to a file it doesn't have. An absolute link, or one that leaves and comes back through the directory's own name, breaks the same way once the directory moves. Checking each link's target as written, rather than where it finally resolves, catches all three. A ConfigMap mounted as a directory keeps working: its keys are relative links into `..data`, and `..data` is a relative link to a directory beside it. The spec given to `--spec` is not checked: its directory is the one that travels, whatever it is named through.

Amends [decision 143](#decision-143).

### 165. The release tag is the version {#decision-165}

**Decided:** The `v<version>` tag is the only place a release's version lives in the repository's code. Every package declares `dynamic = ["version"]` and reads it from Git when it is built (`hatch-vcs`), so a build of a tagged commit is at the tag's version and a build of any other commit is a development version such as `0.0.5.dev3+gabc1234`. A build without Git history, such as a Docker build, is `0.0.0.dev0` unless it is given the version: the release workflow passes the tag's to the image build. `uv.lock` records no workspace member's version. The Helm chart in the repository says `0.0.0`, and the release workflow packages it with the tag's version and attaches the package to the GitHub release, whose `image` defaults to that release's. `ci init` pins jobs to the running version only when it is a release, and otherwise needs `--release` to name one. The nightly run's generated workflows name no version. The release pull request still dates the changelog section, and it sets the Claude Code plugin's version in `.claude-plugin/plugin.json`, the one copy of the version the repository keeps.

**Why:** A release pull request that set the version touched 33 files, every one repeating what the tag already says. A development build that claimed the last release's version was wrong: it carried features that release lacked. A development version is honest, PyPI refuses it, and `ci init` refusing to pin it stops jobs that would fail on their first run, since no tag publishes that version's action, templates, library or chart. The plugin is the exception because Claude Code reads it from the repository, not from anything the release workflow builds, and its skills compare its version with the installed `datadouble`.

Refines [decision 38](#decision-38).

### 166. The files scan opens zip and tar archives and reports what it can't read {#decision-166}

**Decided:**

- The files PII scan reads printable ASCII runs stored as UTF-16, in either byte order, as well as one byte each. A file with a UTF-16 byte order mark is decoded first.
- It opens zip archives, and so the formats built on them (Office Open XML, OpenDocument), and tar archives. A zip archive after other data, which the end marker in the file's last 64 KB shows, is opened too; data that holds the marker but opens as no archive is read as bytes and not reported. It reads each member's name and contents, and archives inside archives up to three deep counting the file.
- An XML or HTML document is read with its tags removed and its entities decoded. Tags that end a paragraph, a cell or a line end a run of text. Each attribute value is a run of its own.
- Files in formats the scan recognizes by their first bytes but can't read are reported as unscanned, and their bytes are still read. These are other compressed formats, PDFs with filtered streams, PNG images with compressed text, and archives with a member that is encrypted, corrupt, compressed in an unknown way or larger than `SCAN_LIMIT`. So are archives nested too deep, and files whose archives unpack to more than 16 times `SCAN_LIMIT`.
- An unscanned value carries a reason. The report warns once per column and reason, as it does for values too long to scan ([decision 155](#decision-155)): `N value(s) in a format the scan cannot read`. It does not fail the image.
- A format the scan doesn't recognize is read as bytes, without a warning.

**Why:** Personal data in documents was invisible. An Office or OpenDocument file's text is deflated, and UTF-16 text has a zero byte between ASCII characters, so no run of printable bytes held it. Zip is what most document formats are built on, and Python reads zip and tar without new dependencies. Word processors split text across elements, often inside a word, so the tags must go. A run per paragraph keeps an allow pattern from excusing a whole document because it matches one address in it. A PDF's page text is compressed and drawn through font encodings, so unpacking its streams still would not give text reliably. Failing every image with a PDF in it would make the files section unusable for most upload trees. So files the scan can't read warn, naming the column, and the person decides whether to clean, convert or exclude them. Recognizing every format is impossible, so formats the scan doesn't know pass as before, and the documentation lists the common ones. The size and depth limits bound what one hostile archive can make the scan unpack.

### 167. Locale packs hold what depends on the country {#decision-167}

*Amended by [decision 177](#decision-177).*

**Decided:** Everything about personal data that depends on the country moves into named locale packs (`datadouble.locales`). A pack holds a phone numbering plan (country code, trunk prefix, national number length, valid and fictional ranges, the formats found in text and scrubbed, and the fake), finders for national identifiers and account numbers, the card brands and lengths counted, the words field names use, the Faker locale, and the `national_id` and `iban` fakes. `us` holds what the scan and fakers did before, unchanged. `gb` adds UK numbers with Ofcom's drama ranges, National Insurance numbers (`gb-nino`), IBANs of every country (`iban`) and fakes in ranges those detectors accept: `+44 7700 900NNN`, the never-issued prefix `QQ`, and UK IBANs with wrong check digits.

- `verify.pii_scan.locales` names the packs, `[us]` by default. The scan runs all of them. Fakes come from the first, unless a `faker` rule names another with `locale`, which must also be listed. `scrub` finds every listed pack's phone formats, and each match gets a fake from its own pack; overlapping matches go to the one that starts first, then the longer.
- Emails and IP addresses stay outside packs. A whole E.164 value, or a formatted number with a country code, is judged by the pack for its country code; with no such pack, an E.164 value always fails.
- Packs share the international card brands at 15 and 16 digits. Other lengths a brand issues belong to the pack of a region where they are common, as brands of its own, not to a global switch.
- The verification report and the image summary record the packs that ran (`locales`), and the run's output and the `pii scan` check name them.
- New faker kinds `national_id` and `iban`. The plan refuses `iban` from a pack without IBANs.

**Why:** The scan and the fakers assumed American data without saying so. A UK mobile number, a German IBAN or a National Insurance number passed verification untouched, and the report gave no hint that it had only checked US formats. Naming the packs in the spec and the report makes "passed" mean "passed these countries' checks". Keeping a pack to data and small functions means adding a country doesn't change the scan. A rule's pack must be listed because the scan only accepts the fictional ranges of the packs it runs. Judging a number by its country code stops one pack's broad format from failing another country's fictional number, such as `+44 207 946 0958`. Wrong IBAN check digits are the only way to make a fake IBAN the scan can tell from a real one. Postcodes stay key-based warnings: no pack has a fictional postcode range.

Amends [decision 152](#decision-152) and [decision 155](#decision-155).

### 168. Fake names and streets come from a fictional vocabulary {#decision-168}

**Decided:** The `first_name`, `last_name`, `name`, `user_name` and `street_address` fakers, and the part of an `email` fake before the domain, draw from a vocabulary each locale pack names. The `us` and `gb` packs share one, shipped with Datadouble: 4,000 first names, 6,000 surnames and 2,000 street names, generated from syllables by `scripts/vocabulary.py` with a fixed seed. No word is on the 2000 US Census surname list, the 1990 US Census surname and first-name lists, the first-name and surname lists of any Faker locale, or Faker's list of common English words. The script and its output are committed, with the SHA-256 digest of each download and Faker's version in `sources.txt`; the downloaded lists are not. A street address is a house number, a street name and a suffix from the fake's locale pack. Under JSON keys that name a person's name or a street address, the scan passes a value only when every word is a vocabulary word, a title, suffix or connector, a street or unit word of a pack in use, or a word with a digit, or when the whole value is an email or URL in a reserved domain. Any other value fails: `personal-name` and `street-address` are no longer warnings. `postcode` and `date-of-birth` stay warnings. A `hash` rule's hex text that holds no digit gets another attempt, as a hash that looks like a card number does.

**Why:** Emails and phone numbers have reserved ranges, so the scan fails a real one. Names and streets drawn from real-name lists had none, so a real name the rules missed, or one a hook wrote back, could only warn, and warnings are easy to ignore. A generated vocabulary is a reserved range for names. Words with digits pass because house numbers and hashes hold them, and no real name does; retrying digitless hashes makes `hash` a safe rule for name keys. Mail libraries store a recipient's email under `address`, so a fake email there must pass. The Social Security Administration's first-name lists refuse automated downloads, so they can't be part of a reproducible build; Faker's lists from many countries cover much of what the Census first-name lists miss, and a generated word can still match a rare name on none of them. Postcodes and dates of birth have no range that is safe to fake into, so they stay warnings. Names in free text, and in columns without JSON keys, remain out of scope: they have no shape to check.

Amends [decision 155](#decision-155).

### 169. PostgreSQL extensions' configuration tables are catalog tables {#decision-169}

**Decided:** The PostgreSQL adapter catalogs the tables an extension lists in `pg_extension.extconfig` as ordinary tables, and leaves out every other table an extension owns. It reads each one through the extension's `extcondition`, as `pg_dump` does, so the rows the extension inserts itself are never extracted, and conditions from the spec still name the table as usual. `load` creates the extensions before copying rows, copies into the tables `CREATE EXTENSION` made, and never drops one, so an excluded configuration table or another group's keeps the extension's own rows. A sequence in `extconfig` that a column default uses is moved past that column's largest value, as column-owned sequences are. Each such table records the extension that makes it (`made_by`), so a plan that omits the extension fails unless it excludes the table. No other engine has an equivalent.

**Why:** These tables hold the database's own settings, such as `pg_cron`'s jobs, and a copy without them behaves differently from production. As catalog tables, they get seeds, excludes, strict mode and anonymization like any other, and their contents, which can include SQL with credentials, face the same review. The extension recreates its own rows in every working database, so copying them too would collide with them. Dropping a configuration table would need dropping the extension, which is the `omit` decision, not an exclude's.

### 170. The PII scan runs once per image {#decision-170}

**Decided:** Verify restores every format of an image and checks each one's row counts, references and assertions, but runs the PII scan only on the first format that restores. If that format fails to restore, the next one is scanned.

**Why:** Every format is built from one dump of the anonymized working database: a logical image is the dump, and a physical image is the dump loaded into a fresh server (decision 157). Their rows are identical by construction, and the scan reads rows through the engine, never its files, so scanning a second format finds the same values again at the cost of reading every text and JSON column twice. What can differ between formats is whether they restore and arrive whole, and the per-format restore, counts, references and assertions catch that.

### 171. Docker agents can bind a spec's directory from another host path {#decision-171}

**Decided:** `ci init --host-path PATH=HOST`, repeatable and only for Docker agents, maps a directory the spec names to another directory on the runner. The core works out each job's mounts as before, then writes each one under a mapping as `HOST:PATH` for the native step, which binds `HOST` on the runner at `PATH` in the container and checks that `HOST` exists. Mounts outside every mapping stay plain paths, bound at the same path. Each mapping joins two absolute directories other than `/`, without `:`, spaces, quotes or backslashes; mapped directories may not overlap, and each must cover a path the generated jobs mount. A job that starts engines on the `docker` runtime refuses a mapping over its paths. Kubernetes agents refuse the option.

**Why:** One spec's jobs can run on runners that see the same storage at different paths, such as Kubernetes pods that mount a share at the spec's path and a Docker VM, shared by other pipelines, that mounts it elsewhere. Changing the spec would break the pods, and a symlink on a shared VM can serve only one pipeline. Binding from the host path keeps the spec, and every path Datadouble reports, the same on both runners. The engines that the `docker` runtime starts bind paths from the daemon's host by the paths Datadouble gives them, which are the spec's, so a job that starts them must run where those paths are real. Refusing a mapping that covers nothing catches a mistyped path at generation instead of at the first failed run.

Amends [decision 100](#decision-100).

### 172. Kubernetes pods can run as an existing service account {#decision-172}

**Decided:** `ci init --service-account NAME` makes Kubernetes pods run as an existing service account in the side's namespace, instead of `datadouble-<spec>-<side>`. It applies to Jenkins' Kubernetes agents and to Argo CD.

- The name must be a Kubernetes object name: lower-case letters, digits, `-` and `.`, at most 253 characters.
- `ci init` refuses it for Docker agents, as it refuses `--cloud`.
- On Jenkins, each pod's `serviceAccountName` is that account. The `instructions` ask you to make sure it has the Role engine pods need, and on the non-production side the ClusterRole for `k8s-pv`, instead of asking you to create an account.
- On Argo CD, the values' `serviceAccount` names it. The chart's pods and request hooks run as it, and the chart renders no ServiceAccount, Role, ClusterRole or binding, so `persistentVolumes` has no effect. The `instructions` list the rights the account needs.
- Without it, nothing changes.

**Why:** Some clusters keep service accounts and RBAC under an administrator's control, and the team running Datadouble can't create them. The default name also follows the spec's `name`, so a spec tried under a temporary name, one that extends the real spec with its own `name`, needed a new account with its RBAC for every trial, created by someone with the rights and removed afterwards. Its images, staging, copies and job names are rightly separate from the real spec's, but the account is the side's identity in the namespace, not the spec's, so running the trial as the side's existing account loses no separation. Argo CD's chart would otherwise create an account and RBAC that the cluster may forbid, so it creates none when the account is named.

Amends [decision 127](#decision-127).

### 173. Skills read real values only on an approved model endpoint, and trials leave nothing behind {#decision-173}

*(Amended by [decision 174](#decision-174). Its rule on reading values is superseded by [decision 181](#decision-181).)*

**Decided:** Before a skill reads any real value, whether from discover's `samples.json`, an image's values that a PII scan flagged, or a column's contents, it follows `datadouble-sensitive-data`. That skill names what the values may hold (personal data, health data, data under GDPR, CCPA or similar laws), finds which provider, endpoint and region the conversation runs on without printing a credential, and asks the person whether their organization approved that endpoint for the data. It lists what such an approval usually rests on (no training, limited retention, a HIPAA business associate agreement, a data processing agreement and region, localization) but never rules on it. Without a yes, the skill reads no values: it works from the plan, the lock, discover's bundle and the verification report, and writes scripts the person runs and reads inside the boundary. With a yes, it reads the minimum, aggregates next to the data, and never copies a value into anything that leaves the conversation. `RULES.md` rule 6 points its production-data carve-out at this skill.

Rule 8 of `RULES.md` says a changed spec is tried under a temporary name, a thin spec that `extends` the real one with its own `name`, with its own `--manual` jobs. Only a spec's current images, what its prune settings keep, their staged and database copies, and trials in progress may exist. When a trial ends, the skills have its copies, images, staging, work directory, spec, lock and jobs removed. The production `prune` job removes the real spec's old work directories (decision 174).

**Why:** Datadouble keeps values out of every file it writes for review, but an agent's commands and reads go to its model, and running a command inside the boundary does not keep its output there. Whether a given endpoint may see personal or health data depends on contracts and settings the agent cannot see, and the answer differs between a consumer plan, a business API, a cloud provider's region and a model the organization runs itself. Asking the person, after saying which endpoint it found, puts the decision with the people accountable for it, and a value-free route means the work still gets done when the answer is no. `--acknowledge-destination` (decision 162) records where samples go, but says nothing about whether that place is allowed; this rule asks that question first.

Trial images, staging and copies sit beside the real ones and cost storage, and a trial's work directory holds raw production data that nothing reads again. A name per trial keeps every artifact under one prefix, so removing it is complete and cannot touch the real spec's images.

Amends [decision 162](#decision-162).

### 174. `prune --target work` removes old generations' work directories {#decision-174}

**Decided:** `prune` has a fourth target, `work`, which removes old generation directories (`<work>/<spec>/<generation>/`) from the build's work directory given with `--work`. It applies the spec's `prune` settings: the spec's newest `keep` generations stay, and so does any started within `keep_days`, by the `created_at` in its `run.json`. A failed generation counts like any other, newest first, so the newest failures stay to be resumed with `--retry-key` or read. `keep_versions` does not apply, since a generation directory holds every engine line of the build.

- `prune` removes only directories it can identify: a directory, not a link, named by a generation ID, whose `run.json` names that generation and the spec. Anything else stays.
- A run holds an exclusive, non-blocking `flock` on `run.lock` in its generation's directory while it executes. `prune` takes the same lock before removing a directory and skips the directory if it can't. Under the lock it renames the directory to `<generation>.pruning-<random>`, which no retry resumes, then measures and removes it outside the lock. A run that finds its directory gone fails, saying `prune` removed it, unless it found the generation by its retry key: then it starts a new generation, as if there had been none to retry.
- A run also touches `heartbeat` in its generation's directory as it starts and every 5 minutes, from a daemon thread, and `prune` skips any directory whose heartbeat is less than an hour old. Locks alone are not enough where the work volume's locks are local to each machine, such as NFS mounted with `nolock` or `local_lock=flock|all`: a `prune` pod on another node would take a running generation's lock. An hour is twelve missed beats, far more than any pause in a healthy run, and a crashed run's generation waits only that long.
- A filesystem without lock support (`ENOLCK`, `EOPNOTSUPP`) stops both: the run fails naming it, and `prune` fails before removing anything. The work volume should support NFS locking.
- A dry run writes nothing. It opens an existing `run.lock` read-only, probes it with a non-blocking exclusive `flock` and releases it at once; a directory without one is unlocked.
- Files that vanish while `prune` counts or removes them, because another `prune` got there first, are no failure. `--work` is refused with any target but `work`.
- `prune` removes only files. Engine containers or pods that a killed run left behind are labelled with the generation's directory, and removing the directory does not stop them; resuming the generation does, or the runtime's own tools.
- `prune` removes files as the user it runs as. A build's files belong to the user the build runs as (the engine's image owner, decision 86), and every generated job on a side runs as the same user, so the production `prune` job can remove them. A file it can't remove doesn't stop the rest: `prune` then fails, naming the file and the generations it did remove, and the next `prune` finishes the renamed directory.
- `ci init` adds `prune --target work --work <work>` to the production `prune` job, and mounts the work directory into it, when it is given an absolute `--work`. Without one it has no work directory to prune.

**Why:** Every run leaves its whole working set behind, raw source data and the engines' data directories included, and nothing removed it, so the work volume grew by every build. A separate target fits how `prune` already works: one target per place, each its own command line in the job, with the same dry run and report. Running it as part of `store` would tie two unrelated places together, and a store prune can run where the work directory isn't mounted. Counting failed generations against `keep` keeps the rule simple and the same as the stores', while still keeping the failures someone is most likely to resume. A lock tells a running generation apart from an abandoned one, since a build can run for hours and `keep_days` may be 0, and the heartbeat backs it up where locks don't reach across machines. `flock` already guards staging lines on shared volumes. Removing as the job's own user, rather than through the container runtime, keeps `prune` free of engines: the builds already run as the engine's image owner (decision 86), so the files are the job's own.

Amends [decision 173](#decision-173).

### 175. Each generation has a directory people can read {#decision-175}

**Decided:** In every store, export store and staging directory, each generation of an image line has a directory of its own, `<spec>/<group>/<engine>-<line>/<directory>/`, holding `<format>.tar.gz` for each format, `summary.json`, `verify.json` and, when signed, `sigstore.json`. Channels stay at `<line>/channels/<name>.json`.

- The directory's name is the build's start time in UTC to the second (`YYYYMMDDTHHMMSSZ`), taken from the millisecond part of the generation ID, then a dash and the exact server version that built the image, the summary's `server_version`, such as `20261204T151100Z-8.4.11`. Characters a store key can't hold become `_`.
- If another generation in the line already has that name, which needs the same second and the same server version, the name gets a dash and the ID's last four hex digits; if that is taken too, a dash and the whole ID. The build chooses the name when it packages the group's image, from the generations already in the spec's stores, and records it in the summary's identity (`identity.directory`). It never changes afterwards: `promote`, `fetch` and staging use the recorded name.
- `store` checks every store again just before writing. If the directory already holds another generation's summary, as when a build on another machine started in the same second on the same server version and stored first, `store` writes nothing and fails; that generation starts again as a new one.
- A resumed generation that is already stored, but whose working server now reports another version, would need a second directory. `run` refuses it, naming the stored directory, so one generation never has two.
- The line is the working server's version, not the source's: a source whose `image` runs MySQL 8.5 against an 8.4 source makes `mysql-8.5` images, in directories named for 8.5's exact version. The source's own version is recorded in the build manifest (`sources.<name>.server_version`).
- The generation ID stays the identity. The summary, channels (current and previous targets), copies, announcements and PV labels name generations by ID. `index.json` lists each line's generations by ID with their directories, and is the only way a store that cannot list keys finds a directory. A store that can list finds a generation's directory by listing the names that start with its start time, and accepts a summary only in the directory its identity names. `promote --generation` and `activate` take an ID or a directory's name. Each resolves a name once per group, on the database's lines, since the files line's directory carries the files layout's version; the ID it finds then names the generation on every line. With `files`, both refuse a generation that is not on the files line too, so a group's lines never move apart.
- `promote` writes the index before it moves the channel, so a `fetch` through the index never finds a channel naming a generation the index lacks.
- The index's directory names must be one path segment of the characters store keys allow, never `.` or `..`, and a summary counts only in the directory its identity names, whether found by listing or through the index. `fetch` also refuses a summary whose identity names another line.
- A staged directory counts only if its `summary.json` names it, so a partial download or a directory being deleted is never staged.
- A summary that can't be read or parsed, such as one an older version wrote, is skipped with a warning on standard error, in stores and in staging, so it never hides the line's other generations.
- `prune` deletes a generation's other files before its `summary.json`, so a prune that stops part way leaves a generation the next prune still finds and finishes.
- The summary's format is 2 and the index's format is 2, and `server_version` is required. Nothing reads the earlier flat layout: stores, export stores and staging made before are rebuilt, or promoted and fetched again.

**`prune.keep_older_servers`** (default `true`). When `false`, `prune` removes from each image line every generation whose server version is older than that of the line's newest generation by build time, even within `keep` and `keep_days`. A channel's target still stays. Versions compare by their numbers, so 8.4.9 is older than 8.4.13. It applies to `--target store`, `export` and `staging`, not to `work` or to `fetch`'s trimming by `fetch.keep`. It works within a line, while `keep_versions` chooses whole lines, so the two don't interact: a line beyond `keep_versions` keeps only its channels' targets either way.

**Why:** A directory listing of opaque hex IDs told nobody which build was which, and finding one generation's files meant matching a prefix across a flat directory. A name built from the start time and server version says when and on what each image was built, sorts by time like the ID, and fits store keys. The suffix keeps names unique without making every name long, and recording the name in the summary means no reader has to recompute it or know what else was stored when it was built. Keeping the ID as identity leaves channels, copies and labels stable and short. The newest generation by build time is the reference for `keep_older_servers`, not the highest version stored, because after a server downgrade the highest version would make `prune` delete the newest image.

Amends [decisions 50](#decision-50), [58](#decision-58) and [122](#decision-122).

### 176. The spec's `layout` names each generation's directory and files {#decision-176}

**Decided:** A top-level `layout` section holds two templates, `directory` and `file`, written with variables such as `%{spec}`. The defaults, `%{time}-%{version}` and `%{file}`, give the names of [decision 175](#decision-175).

- The variables are `%{spec}`, `%{group}`, `%{engine}`, `%{line}` (the image line's version, such as `8.4`), `%{version}` (the exact server version, such as `8.4.11`), `%{time}` (the build's start in UTC, such as `20261205T190134Z`) and `%{id}` (the generation ID). `file` also takes `%{directory}`, the directory's final name after any collision suffix.
- `file` must end with `%{file}`, the fixed part of each name: `<format>.tar.gz`, `summary.json`, `verify.json` or `sigstore.json`. What comes before it is the generation's **file prefix**, shared by all its files. So `directory: "%{spec}-%{time}-%{version}"` with `file: "%{directory}-%{file}"` stores `shop-qa/omnibus/mysql-8.4/shop-qa-20261205T190134Z-8.4.11/shop-qa-20261205T190134Z-8.4.11-logical.tar.gz`.
- `directory` must use `%{time}` or `%{id}`. The build checks for a taken name only in the spec's own stores, so a name without either could be free there while an export store or staging still holds an older generation under it. With either variable, two generations share a name only if they start in the same second, and `promote` refuses to copy a generation into a directory where an export store holds another one.
- An unknown variable, a `file` that doesn't end with `%{file}` or uses it twice, and literal text with anything but letters, digits, `.`, `_` and `-` are spec errors. In a variable's value, other characters become `_`. A directory template that is `.`, `..` or empty is refused.
- Each variable has one value per generation. `%{time}` comes from the generation ID's milliseconds, as the default name's time does, never from the clock when a file is written.
- The build renders both templates once, when it packages the group's image, and records the directory and the file prefix in the summary's signed identity (`identity.directory`, `identity.file_prefix`). Collision handling applies to the directory as before, and the file prefix is rendered after it. Every later write, `store` and `promote`'s copies into the export stores included, and every reader (`fetch`, staging, `prune`, signature checks, `activate`, the index) uses the recorded names and never renders the templates again. A spec whose `layout` changes therefore still reads, promotes and prunes generations named before, and one line may hold generations named both ways. A resumed generation keeps the names it was packaged with.
- A store that can list keys finds generations by listing the line for keys ending in `summary.json` one directory down, and accepts a summary only at the key its identity names. To find one generation it tries keys showing the generation's start time or ID first. The index lists each generation's file prefix beside its directory.
- Staging keeps each generation in a directory of the recorded name, but its files keep their fixed names (`image/`, `manifest.json`, `summary.json`): staging is a working copy for `replicate`, not something people download.
- `prune` reports each store or staging generation as `<directory> (<id>)`, and `fetch` and `promote` print the directory with the ID as before. `prune` reads each line's summaries once, whatever the layout.
- A summary's `signature` must be its identity's bundle key, so the signature is read from the same recorded name it was written to.
- The summary's format is 3 and the index's format is 3. Nothing reads format 2: images stored before are rebuilt, or promoted and fetched again.

**Why:** A file downloaded from an export store loses the path that said which spec and build it came from, and two specs' `logical.tar.gz` collide in one downloads folder. Templates let a team put the context into the names without Datadouble guessing a naming scheme for everyone. The section is top-level, beside `store`, because it names keys in every store and export store rather than configuring one stage. Keeping a fixed tail on every file means a store can still be listed for summaries whatever the layout, and recording the rendered names in the signed identity, rather than the templates, means no reader needs the spec that built an image or a clock that agrees with it.

Amends [decision 175](#decision-175).

### 177. `scrub` finds card numbers and national IDs with the scan's own detectors {#decision-177}

**Decided:** `scrub` takes two more kinds, `credit_card` and `national_id`, beside `email` and `phone_number`. They are found with the PII scan's detectors for the packs in `verify.pii_scan.locales`, not with patterns of `scrub`'s own.

- A pack's finders return where each value is in the text, not only whether there is one. The scan asks whether any is found, and `scrub` replaces each one. A pack's national identifier is one `NationalId`: the kind the report names, its finder and its fake. A pack may have none.
- A new faker kind, `credit_card`, makes the card fakes. A fake starts with a brand's prefix and has the input's length when a brand issues that length, and its Luhn check digit is always wrong. It keeps the input's groups when only spaces and dashes sit between the digits. Inputs are normalized to their digits.
- Each national identifier gets the `national_id` fake of the pack whose finder found it.
- `scrub` replaces emails first, as before, so the digits inside an address go with it. It then finds phone numbers, card numbers and national IDs in one pass. Where those overlap, the one that starts first wins, then the longer.
- The plan fails when a rule lists `credit_card` or `national_id` and no listed pack has a detector for it.
- `discover` suggests `scrub` for free text whose only matches are emails, phone numbers, card numbers and Social Security numbers.

**Why:** Free text holds card numbers and Social Security numbers that people type, and the scan already looks for both, so a scrubbed column could still fail verification on them. With the scan's own detectors, what `scrub` replaces is exactly what the scan would flag, and the two can't drift apart. A test card number such as `4111 1111 1111 1111` passes the Luhn check and starts with a brand's prefix, so the scan flags it. A wrong check digit is the only thing that tells a fake card from a real one, as wrong check digits do for IBANs ([decision 167](#decision-167)). An `expression` with nested regular expressions could do the same job only by copying the scan's patterns by hand, without deterministic fakes, and within the engine's regular expression limits.

Amends [decisions 152](#decision-152), [160](#decision-160) and [167](#decision-167).

### 178. A release pull request skips the integration jobs {#decision-178}

**Decided:** On a pull request whose only changed files are `CHANGELOG.md` and `.claude-plugin/plugin.json`, the files `scripts/make_tag.py prepare` writes, CI skips the integration shards, the CI/CD conformance jobs, the privileged adapter jobs, Integration coverage and sonar. Every other check runs. A push to `main` always runs everything.

**Why:** The release pull request's code is `main`'s, which passed every group when it merged, and no test reads the changelog or the plugin's version. Waiting for them only delayed the release. GitHub counts a skipped required check as passed, so the ruleset needs no change. A pull request that adds anything else to a release, such as a last fix, runs the whole suite, because its file list no longer matches. The release workflow checks the changelog and the plugin against the tag again when it runs.

### 179. Value rules cut replacements to fit their column {#decision-179}

**Decided:** Each SQL adapter's capabilities list the text column types that have a limit, as patterns over the type the catalog records, and the unit the engine counts in: characters, UTF-8 bytes or UTF-16 code units. The plan gives each rule on a text column its limit, and the transform keeps every value rule's replacement within it.

- MySQL counts `VARCHAR(n)` and `CHAR(n)` in characters and `TINYTEXT`, `TEXT` and `MEDIUMTEXT` in bytes. PostgreSQL counts `varchar(n)` and `char(n)` in characters. SQL Server counts `varchar(n)` and `char(n)` in bytes, and `nvarchar(n)` and `nchar(n)` in UTF-16 code units. Oracle counts `VARCHAR2` and `CHAR` in the semantics their type names, and `NVARCHAR2` and `NCHAR` in UTF-16 code units. `LONGTEXT`, `text`, `(max)` and `CLOB` have no limit. Bytes are counted in UTF-8, which a single-byte character set never exceeds.
- A `faker`, `hash`, `format_preserving` or `scrub` replacement that doesn't fit is cut to its longest start that does, on a whole character. A value its rule leaves unchanged is never cut. A `unique` faker checks uniqueness after the cut, and a `hash` is checked for text the scan would flag after the cut.
- A `paths` document that doesn't fit fails the run, naming the column, its limit and the document's length.
- The transform stage's manifest records how many replacements it cut in each column, and the run reports each count as a warning, also when it reuses the stage.

**Why:** A fake can be longer than what it replaces, so a column the real values only just fit can't hold the anonymized ones, and the engine refuses the update. The plan can't catch this, since it depends on the data. Cutting the end off free text that already fills its column loses little, and a cut keeps only replaced text, so it never brings back any of the original. A JSON document cut short is not JSON, so there failing is the only safe answer. Patterns in the capabilities keep engine knowledge in the adapters and the cutting in the core, and the limit in the plan shows which rules have one. The same value still gets the same fake wherever it isn't cut, so joins keep matching.

### 180. `scrub` finds emails as the scan does, and a cut never splits a fake {#decision-180}

**Decided:** `scrub` finds emails with the PII scan's own pattern: a local part, `@`, and any dotted domain whose labels hold letters, digits and hyphens. A cut to fit a column ([decision 179](#decision-179)) never keeps part of a fake.

- `scrub` finds every kind in one pass over the original text, emails first, so a match that overlaps an email is dropped and the digits of an address go with it. It records where each fake sits in the text it returns.
- Scrubbed text that doesn't fit is cut to its longest start that does, then back to before the fake that start would split.
- A `faker` email that doesn't fit keeps its domain and loses the end of its name, down to one character. When even that doesn't fit, it is cut at its end like any other fake.
- A cut `faker` fake that the scan would flag fails the run, naming the column and its limit.

**Why:** `scrub` had a pattern of its own that wanted a top-level domain of two or more letters, so in `x@host.com-2` it replaced `x@host.com` and left `-2` on the fake. The scan then read the fake's domain as `example.com-2`, which isn't reserved, and failed the build. With one pattern, whatever the scan calls an email, `scrub` replaces. A cut through a fake can leave `someone@example.c`, which the scan flags for the same reason, so cutting before the fake keeps only whole fakes. Cutting the end off an email's name keeps it an email in a reserved domain, which is what an application reading the column expects. A fake no cut can make safe would fail verification anyway, and failing in the transform names the column and says what to change.

Amends [decisions 177](#decision-177) and [179](#decision-179).

### 181. Real values go only to models the machine lists, and only labels come back {#decision-181}

*Built in [#248](https://github.com/datadouble/datadouble/issues/248), except `verify`'s use of a model ([decision 183](#decision-183)).*

*Amended by [decisions 185](#decision-185), [188](#decision-188) and [428](#decision-428).*

**Decided:** Finding personal data with a model happens in two lanes, and Datadouble enforces the line between them.

- **The outer lane is an agent skill, on any model.** It sees the schema, discover's profile, application code, query digests and labels, never a value. It works out what tables are for and how they relate, and writes the spec.
- **The inner lane is the `datadouble` binary, inside the boundary.** It reads candidate values and sends them only to a model the machine lists. What comes back, and what leaves the binary, is labels: the column or JSON path, the kind, a confidence and a suggested treatment.
- `DATADOUBLE_MODELS` names a file listing the models the machine may send values to, whether they classify values or write replacement text. It sits beside the boundary mark (decision 98), never in the spec: whoever configures the laptop, runner or namespace sets both, and on Kubernetes the namespace's `datadouble-boundary` ConfigMap supplies them.
- Classifiers are plugins, through an entry point. `builtin` is a span model in a container that Datadouble starts with its runtime adapters, on a CPU by default, and pulls on first use. The model is [`knowledgator/gliner-pii-base-v1.0`](https://huggingface.co/knowledgator/gliner-pii-base-v1.0), with only its weights and tokenizer pulled (about 680 MB). Its weights are Apache-2.0, but its training data isn't disclosed, so the docs and the governance report say so. [`urchade/gliner_multi_pii-v1`](https://huggingface.co/urchade/gliner_multi_pii-v1), trained on documented Apache-2.0 synthetic data, is the alternative for anyone who needs that lineage. Knowledgator's model reads English only. urchade's reads English, French, German, Spanish, Portuguese and Italian, and [`E3-JSI/gliner-multi-pii-domains-v1`](https://huggingface.co/E3-JSI/gliner-multi-pii-domains-v1), built on it, adds Dutch, Slovenian and Greek. A machine whose free text is in those languages lists one of them. `openai` is a generative model behind an OpenAI-compatible endpoint the operator runs inside the boundary. In `discover` it judges whole tables rather than marking spans ([decision 185](#decision-185)). The regex and locale detectors (decision 167) always run underneath.
- Inside the boundary with no list, the built-in model classifies. If it can't start, the detectors run alone and the run warns that free text wasn't classified. A list with no entries means the detectors alone. Outside the boundary nothing classifies, and `discover` only profiles. A remote endpoint is never a default.
- Each entry in the list has a `name`, a `kind`, the `model` it runs (for `builtin`, a Hugging Face model; the default is the one above) and the `languages` it reads. Specs and reports refer to models only by these names, and the machine decides what each name means. With no list, there is one entry, `builtin`, running the default model.
- `discover`, its audits and `verify` classify with the first entry that classifies, unless the spec's `discover.model` names another. A `scrub` rule that lists a model kind, and every `rewrite` rule, can name its own entry with `model:`. A name the machine doesn't list fails the run. Datadouble never falls back to another model, so a spec can't send values anywhere the machine's operator didn't list.
- The docs explain choosing and overriding models for people, with worked examples: the default on a laptop, free text in another language, an organization's own endpoint, and how to see which model labelled a column.
- A generative model's answer must match a JSON schema whose kinds are an enum. The binary validates every answer and drops anything outside the vocabulary, so a label can't carry a value out. Each label records the model that made it.

**Why:** A rule that lives in the binary holds whatever the skill or its model does, so the conversation can run on any model, public ones included. The spec is checked in and copied everywhere, and a model URL in it would follow it to machines that must never send production values. Knowledgator's model was the most accurate on names and addresses in synthetic tests, and the undisclosed training data is a question of provenance, not of leaks: the model only marks spans in the text it is given, so nothing it learned can come out through Datadouble. The list doesn't make a laptop safe: if it can reach production, the values already reach it. It decides only whether they go further, and with the built-in model they don't. Datadouble can't tell whether a listed endpoint is really inside the boundary, so listing one is a deliberate act, and the labels show where values went.

Amends [decision 162](#decision-162) and supersedes [decision 173](#decision-173)'s rule that a skill reads values only on an approved endpoint. Decision 161's `sample` level stays for people who want to read values themselves.

### 182. `discover` proposes a spec, or audits one, and a compliance pack decides each treatment {#decision-182}

*Not built yet: audits, compliance packs and the governance report, in later issues. `discover` gathers what a proposed spec needs ([#248](https://github.com/datadouble/datadouble/issues/248)).*

**Decided:** `discover` stays one command whose work depends on the spec it is given.

- Given a spec with no rules, it gathers what's needed for a proposed spec: meaning, usage and labels. The skill writes the spec from them, and the person approves it.
- Given a spec with rules, it reports what has changed since: new tables and columns nobody has decided on, unruled columns a classifier labels as personal, rules whose column is gone, and drift such as a JSON key that has started holding emails. An audit is a scheduled job that runs `discover` against the current spec and fails when new unruled personal data appears.
- Compliance packs, such as `hipaa`, `gdpr`, `ccpa` and `pci`, map each kind to the treatments that satisfy it, as locale packs (decision 167) map detectors to countries. A spec lists the packs that apply, beside its locale packs. When packs disagree, the stricter treatment wins.
- Locale packs find values and make their fakes, compliance packs decide treatments, and the model's languages decide what free text it can read. They meet at one vocabulary of kinds, such as `national_id`, `phone_number`, `person` and `date_of_birth`. `discover` warns when sampled text is in a language the configured model doesn't list.
- Each run writes a governance report beside the spec: for each column, the label, the evidence, the model that made it, the treatment and the clause of the pack it satisfies. A reviewer signs it off.

**Why:** A spec written once falls behind its database, and one code path for writing and checking keeps the two from disagreeing. The law follows the people and the company while formats follow the country, so the two kinds of pack have to be separate lists. A compliance team reads the report, not the spec.

Amends [decision 160](#decision-160): the skill writes the spec or a diff of it, and the person approves it.

### 183. `verify` checks a sample with the model that found the personal data {#decision-183}

*Not built yet: a later issue after [#248](https://github.com/datadouble/datadouble/issues/248).*

**Decided:** After the build anonymizes, `verify` runs the classifier that `discover` used over a sample of each free-text column in the image, as well as its usual PII scan over everything. Anything the classifier still finds fails the build. Columns a `rewrite` or `synthesize` rule writes, and columns whose `scrub` rule lists a model kind, are checked in full. The verification report records which classifier ran and how much it read.

**Why:** Then a clean image means the model that found the personal data can no longer find it, not only that each column has a rule. A rule can miss values its patterns never matched, and `rewrite` (decision 184) can copy a real name into its output. A span model reads about 6,000 characters a second in a Linux container, so reading every value of every column would add hours to a build. A sample catches a rule that misses a kind, and the columns a model wrote or scrubbed are worth the full cost.

### 184. Free text is scrubbed, and model kinds and rewrites are opt-in {#decision-184}

*Not built yet: `rewrite` and `synthesize`, in later issues. `scrub`'s `person` and `address` kinds are built ([#248](https://github.com/datadouble/datadouble/issues/248)).*

*Amended by [decision 188](#decision-188).*

**Decided:** Free text takes one of four treatments, from cheapest to most thorough.

- `drop` or `blank` keeps nothing.
- `scrub` is the usual treatment, and grows by adding kinds, not new treatments. Patterns find emails, phone numbers, card numbers and national IDs (decision 177). The span model finds kinds patterns can't, such as `person` and `address`, and runs only when a rule lists one of them. Each span gets a fake of its kind from the locale pack that found it, with fictional names and streets (decision 168), and the same real value gets the same fake everywhere.
- `rewrite` sends each value to a generative model from the machine's list, with a prompt from the spec. The prompt is one of three forms, each adding to the one before: a prompt alone, the same for every row; a prompt whose placeholders are filled from the row's own columns; or a prompt whose placeholders are filled from a `context` query. The query takes the row's columns as parameters and returns one row, whose columns may hold lists such as a JSON array. No rows gives empty values, and more than one fails the build. The query runs on the working database after every other rule, so it reads values that are already anonymized.
- `synthesize` asks a generative model once per column for a pool of texts and assigns them to rows.

**Why:** Span replacement keeps the text's structure, length and meaning, runs on a CPU, and catches names that regular expressions can't. It is also slow: about 6,000 characters a second in a Linux container, or some 20 hours for 100,000 rows of 2 KB in one process. So the model kinds are opt-in, and `discover` suggests them only for columns where its labels found names or addresses. It misses identifying context that isn't a span, such as "the only orthodontist in a town of 1,200 people", which only a rewrite fixes, at one model call per row. Three prompt forms cover a fixed instruction, the row's own facts and facts from related rows. A query that returns one row of lists is the most general of them, and it can pass the row's own columns through. Reading after the other rules means the model never sees a real value from a related row, so it can't copy one into the rewrite.

### 185. With a generative model, `discover` judges whole tables from a spread sample {#decision-185}

*Amended by [decision 427](#decision-427): new kinds, and what they lead to.*

**Decided:** `discover` works in one of two ways, depending on the model the machine lists and the spec chooses.

- **Without a generative model, its suggestions are best effort.** The detectors and column-name hints run, and the span model labels free text if the machine has it. None of them can tell what a column is for, so a person has to check every suggestion they make, and `summary.md` opens by saying that no language model judged the columns and how to list one.
- **With a generative model (kind `openai`), it judges each copied table.** The model gets the table's schema (column names, types, primary key and foreign keys, and the JSON paths found inside JSON columns) and its sampled rows, and answers for each column, or each JSON path inside one, whether it holds personal data, of what kind and how sure it is. The kinds are an enum: `person`, `email`, `phone_number`, `address`, `location`, `national_id`, `payment_card`, `date_of_birth`, `ip_address`, `credential`, `free_text` (prose with personal data inside) and `none`. The only free field in the answer is the JSON path, and the binary drops any verdict for a column or path the table doesn't have, and counts it, so the answer can't carry a value out.
- **The model names a kind, and `discover` chooses the rule.** The kind maps to a treatment as the detectors' classes do, and compliance packs will decide it later (decision 182), so the model never writes a spec rule. A personal verdict on a column without a rule is a `high` gap when its confidence is at least 0.8 and every call agreed, and a `review` gap otherwise. A `none` that sure clears a column flagged only by its name, but never one whose values a detector matched.
- **The sample is spread across the table.** An engine samples at random where it can (`TABLESAMPLE` on PostgreSQL). Otherwise it reads short runs from random points across a single-column integer key, plus the newest run, so old rows count as much as new ones. A table with no such key is read as the engine returns it, and the bundle says so.
- **Sparse columns are topped up.** A text or JSON column with fewer than 20 non-empty values in the sample gets a second sample of its own non-empty values, spread the same way, when the table holds more rows than were sampled.
- **Calls are sized by length, not rows.** Each value is cut to 500 characters, and rows go into calls of up to about 100,000 characters, up to three calls a table, each with different rows. A column is personal if any call says so. Calls that disagree on the kind make it a question for review.
- **The bundle says how each table was sampled**: the method (`whole`, `random`, `spread`, `newest` or `first`), the rows read, and for each column how many values came from a top-up.

**Why:** A model that sees a column's name, its neighbours and many of its values can tell a law firm from a person and a county from a surname, which a span model reading one value at a time can't. One call per table also costs far less than one per batch of values. The biggest risk to that judgement is a sample that misses what the table holds: the newest thousand rows miss a column that held emails until last year, and a column that is empty in 99 rows of 100 shows nothing at all. Spreading the reads and topping up sparse columns fixes both cheaply, with index seeks rather than scans. Rare values a sample can't find, such as one email in a million notes, are `verify`'s to catch, since it scans every row of the image (decision 183), and an audit's when they appear later. A best-effort run says so, so nobody mistakes guesses for a judgement.

Amends [decision 181](#decision-181).

### 186. Every pod Datadouble defines runs where the `kubernetes` runtime places pods {#decision-186}

**Decided:** The `kubernetes` runtime takes `node_selector` and `tolerations` beside `node`, and every pod Datadouble defines carries all three: the runtime's engine pods, Jenkins' Kubernetes agent pods, and the Argo CD chart's CronJob and request hook pods.

- `node_selector` maps node labels to values. `node` stays as shorthand for `kubernetes.io/hostname: <node>`, and if both name a host it must be the same one.
- `tolerations` take Kubernetes' own form: `key`, `operator` (`Equal` or `Exists`), `value`, `effect` (`NoSchedule`, `PreferNoSchedule` or `NoExecute`) and `tolerationSeconds`. Datadouble refuses unknown fields, operators and effects, a toleration without a key that doesn't use `Exists`, a value with `Exists`, and `tolerationSeconds` without `NoExecute`. A field left out of a toleration is left out of the pods, so Kubernetes' defaults apply.
- `ci init` adds no options for them. Jobs' pods take the runtime's settings whether or not the job starts engines, so `fetch`'s pod runs on the same nodes as `provision`'s. The chart takes them as its `nodeSelector` and `tolerations` values.
- The work claim may be ReadWriteOnce when the pods all run on one named node, through `node` or `kubernetes.io/hostname` in `node_selector`. Jenkins' `instructions` then say ReadWriteOnce is enough.
- Node selectors and tolerations never become secrets or host paths, so a label named `env` is not read as a secret reference.

**Why:** Many clusters keep workloads apart with tainted node pools, and network rules often differ by pool: a source database or a model server may accept connections only from some pools. A pod that tolerates no taint never starts there, and one on the wrong pool can't reach what it needs. That holds for Datadouble's own pod as much as for engine pods, since it connects to stores and model servers itself, and for jobs that start no engines, such as `fetch`. One setting in the spec places every pod of a side the same way, so nobody has to edit a generated Jenkinsfile by hand. Kubernetes' own form needs no translation, and checking it when `ci init` runs catches a mistake before a pod sits unscheduled.

Amends [decisions 73](#decision-73), [103](#decision-103) and [127](#decision-127).

### 187. A server has the same name in every attempt {#decision-187}

**Decided:** The container runtimes name each server's container (Docker) or pod and Secret (Kubernetes) from the stage directory it serves and the paths it mounts, with the claim on Kubernetes: `datadouble-<16 hex digits>-<n>`. Every attempt of a run gives a server the same name. `n` is 0 unless the same process runs more than one server on those paths at once. Starting a server first removes anything already under its name, waiting on Kubernetes until the pod has gone, and tries once more if something appears in between. Docker reserves a name before it has made the container, so for a while there is nothing to remove; the Docker runtime keeps removing and retrying for up to 60 seconds before it fails. Jobs, which run to completion, keep random names.

When a server stops while starting, or exits with an error status, the error quotes the first of its last 50 log lines that names an exception (a word ending in `Exception` or `Error`), or else the last line. A record in Elastic Common Schema, which Elasticsearch writes, is shortened to its `message`, `error.type` and `error.message`. The line is cut to 300 characters.

**Why:** A run killed while it starts a server leaves its `docker run` or `kubectl create` behind, and that command starts the server a moment later. If the resumed run has cleared and remade the stage directory by then, the late server mounts the new directory, and two servers share one data path. The second can't take the engine's lock and exits, the likely cause of the Elasticsearch resume test's occasional failures ([#239](https://github.com/datadouble/datadouble/issues/239)). Removing leftovers before a stage runs can't catch a container that doesn't exist yet. With one name per server, the late server and the resumed run's can't both exist: whichever comes second either fails on the name or removes the first. Checking for other servers after starting would leave a window after the check. The name leaves out the command and environment, because some engines put values made for each start there, such as a private directory's name. Elasticsearch's last line, `died while starting up`, hid the lock failure that explained it, and its record of the failure is a JSON line whose stack trace would fill the cut, so the error looks for the exception and keeps the record's message and error. One line, as before, is all it shows, since the runtime can't tell a data value from other text.

Amends [decision 75](#decision-75).

### 188. `scrub` finds names with the model the spec chose, and a model that fails fails the build {#decision-188}

**Decided:** A `scrub` rule that lists `person` or `address` uses one entry of the machine's model list, chosen by the plan.

- The entry is the one the rule names with `model`, or else the one `discover.model` names, or else the list's first. The plan writes the chosen name into the rule and lists the chosen entries in `plan.json`, and the transform's inputs include each entry's name, kind and model, so a changed model transforms again.
- The plan fails when the list has no entries, when the chosen name isn't listed, and when the entry is of a kind that judges whole tables (`openai`). `model` is refused on a rule that lists neither kind.
- The transform starts each entry's server once per build, on first use, through the spec's runtime, and stops it after the last image group. It sends every distinct value of a column, in batches of about 50,000 characters or 256 values, asking for `person`, `address` and `location` as `discover` does, and uses only the kinds the rule lists. Progress lines and the heartbeat count values and characters, never show them.
- A model that won't start, fails partway, or gives an answer outside its text fails the build. `discover`'s rule of warning and going on (decision 181) doesn't apply.
- A `person` span gets the `name` fake of its text and an `address` span the `street_address` fake, from the first locale pack, after the spaces at its ends are trimmed. Model spans join the pattern finds of decision 180: emails first, then the one that starts first, then the longer.
- `discover` suggests `person` or `address` in a `scrub` rule only for free text where its span model's labels found them.

**Why:** The model that labelled a column should be the one that scrubs it, so a spec that chose a multilingual model for `discover` doesn't scrub with an English one by default; a rule can still choose. A generative model can't say where in a value a name sits, and finding that out after hours of extract would waste the run, so the plan refuses it. Discover can go on without its model because a person reviews its output; a build that went on would ship the names its rule listed. Starting the server once and batching keeps the cost to the model's own reading time. Using the `name` and `street_address` fakes gives a name in a note the same fake as the same name in its own column, which keeps a copy consistent. The street fake replaces a whole address span, city and postcode included, since the model marks them as one.

Amends [decisions 181](#decision-181) and [184](#decision-184).

### 189. Discover judges as many tables at once as the model's entry allows {#decision-189}

**Decided:** A model list entry may set `concurrency`, from 1 (the default) to 32, and discover judges that many tables at once.

- Each table's calls still go one after another, as [decision 185](#decision-185) describes; only different tables overlap.
- The bundle, summary and suggestions keep the order of the tables, whatever order the answers come in. Progress lines appear as each table finishes.
- The first call that fails stops judging as before: it is recorded once, no new call starts, and the tables not yet judged keep only their profile.

**Why:** A judge call spends nearly all its time waiting for the model's server, so judging one table at a time made a source of a hundred and fifty tables take most of a working day. How many calls a server can take depends on the server and its other users, not on the source, so the limit belongs in the machine's model list, beside the server's address, and not in the spec.

Amends [decision 185](#decision-185).

### 190. The boundary is a privacy boundary, drawn by the organization {#decision-190}

**Decided:** The boundary that `DATADOUBLE_BOUNDARY=inside` marks is called the **privacy boundary**, in the docs, the skills, docstrings and every message, including the `outside_boundary` error. It was called the production boundary.

- The privacy boundary is the set of machines and services an organization lets real personal data reach. Its privacy and security people decide what is in it.
- It usually holds the production network, the CI runners that read it, model servers the organization runs, and hosted model platforms its data agreements cover. It usually leaves out laptops, shared development clusters and ordinary SaaS.
- A model may be sent real values when it is inside the boundary, whether the organization runs it or a hosted platform its agreements cover serves it. The model list stays the record of that decision (decision 181).
- Datadouble can't check where the line is. The mark, like a model list entry, records an operator's decision.
- `DATADOUBLE_BOUNDARY`, its value `inside`, the `datadouble-boundary` ConfigMap and the `outside_boundary` error code keep their names.

**Why:** What the mark protects is where real personal data may go, which is a privacy question. An organization's production network and its privacy boundary differ in both directions: a model platform outside production can be covered by a data agreement, and a vendor-operated production machine may be outside what personal data may touch. The old name led readers to treat any hosted model as outside it and any production machine as inside. The variable and its value still read correctly, so renaming them would break every marked runner for no gain.

Amends [decision 98](#decision-98).

### 191. Model calls that fail in transit are tried again {#decision-191}

**Decided:** A model client tries a call again when it fails in transit: a connection error, a timeout, or status 408, 429, 500, 502, 503 or 504. Each model list entry says how: `retries` (default 5), `retry_wait` (default 5 seconds) and `retry_wait_max` (default 120 seconds). Waits double from `retry_wait` up to `retry_wait_max`; a `Retry-After` in seconds on a 429 or 503 replaces the doubling, within the cap.

- A response body that isn't JSON is retried: it comes from something in the path, such as a proxy's HTML error page sent with status 200, or an answer cut short. A model reply that arrives intact but isn't the JSON asked for is an unreadable answer, counted and not retried.
- Any other status, such as a refused key or a bad request, fails at once: it would fail the same way again.
- The settings live in the model list, beside `concurrency`, because how a server behaves under load belongs to the server and the machine that reaches it, not to a spec.
- A retry's progress line names the table and the try, never the request or the answer.
- A call that fails after its last try ends the model's use for the run, as before.

**Why:** A run that judges a few hundred tables makes hundreds of calls over an hour or more, often through a proxy. One reset used to stop judging for every table left. The defaults ride out about two and a half minutes of trouble, which covers a proxy or server restart, and are permissive because a wasted wait costs far less than a wasted run.

### 192. CI builds the test image once per run {#decision-192}

**Decided:** One CI job, **Test image**, builds the test image with GitHub's build cache and keeps it as an artifact for a day. Every integration job and both privileged jobs load it and run `make ... BUILD=no`, which skips building it.

- The build and the engines' wrapper images use the runner's own Docker daemon, whose containerd image store takes the build cache. CI's integration jobs no longer set up a Buildx `docker-container` builder.
- The CI/CD conformance jobs still build the Datadouble image themselves.
- The engines' image builds now go through the integration jobs' egress list, which names the hosts they download from.

**Why:** Each of about 30 jobs rebuilt the same image, restoring its cache and reinstalling the workspace, then exported it from the builder as a tarball and loaded it into the daemon; the engines' images took the same tarball round trip. About a quarter of the integration and conformance jobs' runner time went before their first test, and CI runs at most about 20 jobs at once, so a minute saved in each job shortens the whole run. Built once, the image cut the integration jobs' time to their first test by about a third, a minute each and two for Oracle's. On a slow runner each of those steps took four to five times longer. An artifact needs no registry write, so pull requests from forks work too, and it expires by itself. The Datadouble image builds in about 30 s, less than waiting for a shared build would add to the run's longest jobs.

### 193. An integration group runs its tests on several workers at once {#decision-193}

**Decided:** `tests/integration-groups.txt` gives each group a number of pytest-xdist workers beside its number of shards. A shard runs its tests that many at a time, every worker against the group's one set of Compose services.

- Tests already keep to their own databases on a shared server (named with a random suffix) and their own temporary directories, which hold every working database's files, and servers get their own names (decision 187) and ports.
- A test that changes what every test on a server sees, such as installing a MySQL plugin, which every catalog lists, is marked `server_wide`. It runs while no other integration test does: it holds an exclusive lock on a file the workers share, and every other integration test holds it shared.
- The controller records every worker's durations and pytest-cov combines their coverage, so the reports are the same as a serial run's.
- A group keeps one worker until its tests have been run in parallel and pass.

**Why:** Most of a group's time is spent waiting on containers, not on the runner's four CPUs. Workers inside a job use that time without paying a job's setup again, and without another job, which would wait for a free runner when the workflow already starts more jobs than run at once.

Amends [decision 88](#decision-88).

### 194. A wide table is judged in parts, and a failed table loses only itself {#decision-194}

**Decided:** One call to a generative model asks about at most 40 columns and JSON paths. Discover splits a wider table into parts and sends each with only its own columns' values, in up to three calls a part as before, and caps each answer from the number of entries a call asks about. A call that still fails after its retries loses its table; after three tables in a row fail, discover stops using the model for the run.

- A column with more paths than fit goes on into the next part, named again with the rest of its paths. Only the first part's verdict on the column itself is kept, so each verdict counts the calls that were asked about it.
- The cap goes as `max_completion_tokens`, which OpenAI's newer models require and vLLM and LiteLLM accept. It allows about twice what a verdict takes, so a full answer is never cut short. A model list entry can turn it off with `cap_answers: false`, for a model that reasons before it answers and would spend the cap on its reasoning.
- A success resets the count of tables failed in a row.

**Why:** A table whose two JSON columns held 154 distinct paths made each answer about 156 verdicts long. One call took about five minutes on its own, and under load the gateway in front of the model reset it, on the same table in every run. Retries can't help a call that fails the same way each time, and under decisions 189 and 191 that one table stopped judging for every table after it. Short answers keep each call quick, and losing one table keeps the rest of the run useful, while three failures in a row still mean the server is down.

Amends [decision 189](#decision-189) and [decision 191](#decision-191).

### 195. CI runs the longest CI/CD conformance suite as two shards {#decision-195}

**Decided:** CI runs the CI/CD conformance suite for Jenkins with Kubernetes agents as two jobs, each running half its tests (`make test-ci SHARD=K/N`, the same `--shard` as the integration groups'). The CI/CD conformance jobs record their tests' durations like the integration jobs, the **Integration coverage** job merges them into the same artifact, and committed to `tests/integration-durations.json` they balance the two shards.

- Each shard starts its own kind cluster and Jenkins. The other systems' suites run whole, since each finishes before the integration jobs do.
- Until the file lists the suite's tests, the shards take every other test in collection order.
- The workflow doesn't order its jobs by duration: GitHub starts queued jobs in no fixed order, whatever their order in the workflow or the matrix.

**Why:** On the runs after decisions 192 and 193, the conformance jobs start at once, since they don't wait for the test image, and the `jenkins-kubernetes` job ran 21 to 23 minutes, the longest in the run. **Integration coverage** waits for it, so it set the run's length, about 26 minutes, while the integration jobs ended by 17 to 22. Starting it earlier wasn't possible, so it had to get shorter. On those runs GitHub started the integration jobs in an order unrelated to the matrix's, so ordering jobs by duration would not have helped either.

### 196. A survey is a hash-chained event log, replayed into memory {#decision-196}

**Decided:** A pipeline's survey (what is known and decided about its source) is one append-only file, `events.jsonl`: a header with a `format_version`, then one JSON event a line, each carrying the SHA-256 of the line before it. The log is the only durable store; the current state is built in memory by replaying it and kept current by applying each event after it is written. The [survey format](survey-format.md) documents it, and the core library's `datadouble.survey` package reads and writes it.

- **One survey per pipeline.** Sizes are one channel of it, beside table dispositions, column and JSON path handling, and relations. Policies, locks and work claims will be new event types and channels in a later format version.
- **Facts, decisions and questions are named by the sequence number of the event that created them.** A decision's `rests_on` lists the facts and decisions it depends on; when one changes, a `decision.flagged_stale` event flags it, and the decision itself doesn't change.
- **Subject keys are written as people read them**, such as `crm.contacts.email`. The header records how many parts a table's name has for the engine, which says whether a key names a table or a column. A rename makes the old key an alias, and history moves with it.
- **Agents propose; people decide.** An agent can't accept, reject or supersede a decision. A session can accept, and its acceptance shows as unreviewed until a person accepts the decision too.
- **An append is synced to disk before it returns.** A last line without its newline was never acknowledged, so replay drops it with a message. Any other break, including an event the rules refuse, stops the survey loading and names the event.
- **No field can hold a real value.** Facts are counts, classes from fixed lists, scores, keys and code locations. A test lists every free-text field and fails when one is added.

**Why:** Discovery takes many rounds, and the state that should carry from one round to the next lived in spec comments, chat logs and people's heads. An append-only log keeps who did what and why, which a table of current values would overwrite, and a survey that holds no values can leave the boundary and be reviewed beside the specs. Replaying 30,000 events takes about a second, so a database file beside the log would add a second store to keep consistent for no gain. The hash chain makes a hand edit or a lost line visible instead of silently changing a decision.

### 197. A refine session is one process per survey, with versioned writes over HTTP {#decision-197}

*(Amended by [decision 199](#decision-199).)*

**Decided:** `datadouble refine serve` holds one survey in a state directory and serves an HTTP API on it, built on Starlette and run by uvicorn. An operating-system lock on `session.lock` lets one session run on a directory at a time. Every write names the version of its subject it read, and a stale one gets `409` with the events it missed. The [refine session](using/refine.md) and [API](using/refine-api.md) pages document it.

- **Versions are per subject.** A subject's version is the sequence number of its last event, so writes to different subjects never conflict. Questions about the survey as a whole and closing the session use the sequence number of the last event with no subject.
- **Inquiries are events.** `inquiry.asked` starts one and `inquiry.ended` ends it, answered with its facts, failed with a message that quotes no value, or interrupted. Each inquiry opens its own connection to the source. A restart ends the inquiries that were running as `interrupted` and runs nothing again on its own.
- **A newer answer contradicts an older one.** Two facts answer the same question when they are the same kind about the same subject with the same parameters, such as a count under the same condition. When they differ, the older is contradicted. Examples never contradict each other.
- **Stale flags ask the decider.** When a fact is contradicted or a decision superseded, the session flags each live decision resting on it and asks the person who decided it, or for a proposal its proposer. The session's owner gets the questions meant for the session or the `unknown` actor. A restart writes the flags and questions a crash left unwritten, and a new decision can't rest on a contradicted fact or a superseded decision, so the two never disagree.
- **Drift runs each time a session opens with the pipeline's spec files.** It starts a survey from hand-written specs, and turns a hand edit made between sessions into a proposal by the `unknown` actor. Rendering keeps the file's entry while that proposal is open, so no edit is undone without a person deciding, and drift doesn't propose a difference that already has an open proposal with the same choice. Nor does it propose again a value a person turned down while the file still says it: what drift last proposed for a subject's channel stands for what the file said then, so the same value rejected or superseded since means the file hasn't changed.
- **Inquiries wait in a bounded queue.** A fixed pool of `--workers` threads runs them, up to `--queue` more wait, and asking past that gets `429` without writing anything. A burst of requests can't start a thread each.
- **A restart mends an answer cut short.** An inquiry's facts and the contradictions they cause are separate appends, so a crash between them can leave two disagreeing facts. The restart runs the contradiction step for the facts that cite the interrupted inquiry as evidence before ending it.
- **The lock comes before the model.** `refine serve` takes the directory's lock before it starts the judge model, so a second session on a busy directory fails without starting one.
- **Every request passes through an authorization step.** [Decision 199](#decision-199) fills it in with tokens and request checks.
- **Closing stops the process.** Only a person closes a session, and closing ends the inquiries still running as `interrupted`. A stop by signal or crash leaves the session open, and serving the directory again carries it on.

**Why:** Refining a survey is many people and agents working at once, and each of them writes after reading and thinking. A version per subject lets them work on different tables without waiting, and refuses a write built on something that changed, handing back exactly what changed. A file lock is released by the operating system when its process dies, so a crashed session never blocks the next one, and the lock file can name who holds it. Starlette and uvicorn are small, pure-Python and maintained; their own dependencies, anyio and h11, were already in the lock file, and Starlette's server-sent events need no extra package. Recording inquiries as events keeps the log the only store, so a restart knows which inquiries never finished.

### 198. A survey moves between a session and its repository by open and pull {#decision-198}

**Decided:** A committed survey is a directory beside the pipeline's specs, `<pipeline>.survey/`, holding `events.jsonl` and `state.json`. `datadouble refine open --survey DIR` starts a session from it and then serves as `refine serve` does, and `datadouble refine pull` fetches a running session's log over its API and writes it, `state.json` and the rendered specs into the driver's checkout. The [refine session](using/refine.md#open-pull) page documents both.

- **`open` is its own command.** It takes every option `serve` takes, plus a required `--survey`. Seeding a state directory has refusals of its own, and `serve` keeps meaning "carry on with what the state directory holds".
- **A log replaces only a log it continues.** `open` copies the committed log into an empty state directory, or over a log the committed one continues, and keeps a state directory whose log continues the committed one. `pull` writes over a log only when the session's log continues it. Logs that disagree are refused, so neither command throws events away.
- **The pull checks and renders locally.** The session sends its log as written, `GET /survey/events.jsonl`; the client checks the hash chain, builds the state and renders the specs from that state, so the log, `state.json` and the specs always describe the same event.
- **`state.json` is a view, never read back.** It holds what holds now, sorted, so that a pull request shows the change in decisions as a readable diff. The log stays the only store.
- **Pulls aren't events.** A pull changes nothing in the survey, so pulling again gives the same bytes, and the session keeps the time of the last pull in memory for `GET /survey`.
- **Closing is the last pull.** A closed session's process exits, so `POST /close?pull=true` returns the closed log in the same answer, and `refine pull --close` uses it.
- **Every file is written whole.** Each goes to a temporary file, is synced, and is renamed into place.
- **A pull pins a self-signed certificate by its fingerprint.** `--fingerprint` trusts exactly the certificate the session printed, and nothing turns certificate checking off.

**Why:** The state directory sits wherever the session runs, often inside the privacy boundary, and the survey's home is the repository where its reasoning is reviewed beside the specs. The session must never hold git credentials, so the driver moves the survey and commits it. Checking the chain on both ends means a damaged copy is noticed before it is committed or served. A pull that wrote an event would make every pull a change to commit; keeping the last pull in memory gives the UI its warning without that.

### 199. A refine session needs a token on every address, checks where each request comes from, and encrypts beyond loopback {#decision-199}

**Decided:** A refine session listens on any address, on one port, and every request carries a token, on loopback too. The [refine session](using/refine.md#reach) and [API](using/refine-api.md#auth) pages document it.

- **No unauthenticated mode.** Every way of serving a session checks tokens, and no option turns that off. The library's app factory takes its authorizer as a required argument; only tests pass one that lets everyone in.
- **Every request passes a guard first, whatever the authorizer.** Its `Host` must name the session: the loopback names, the listen host and any `--allow-host`, and beyond loopback also this machine's names and any IP address. A present `Origin` must be the session's own, or `https://` and a name given with `--allow-host`, which a TLS proxy in front of the session may serve. A `POST` must have `Content-Type: application/json`. The port in `Host` isn't checked, since tunnels and proxies change it and a rebinding page can't choose it differently from a real client.
- **Tokens are random secrets kept as digests.** The session stores each token's SHA-256 in `tokens.json` in the state directory, mode 0600, so tokens survive a restart and a copy of the directory gives none away. It compares digests in constant time, and no message quotes a token.
- **The owner's token is printed once.** The first serve of a state directory prints an owner URL with the owner's token. A restart can't print it again and says so; `--new-owner-token` revokes it and prints a new one. A new owner gets their own token.
- **Roles.** An owner may do everything; a contributor may read, propose, ask, answer, run inquiries, rescan code bases and record code uses, but not add or remove a code base, accept, reject, supersede, close or touch tokens. Only owners issue tokens. Decision 250 adds deciders, roles within part of a survey, and sign-in through a provider.
- **An agent's token is a contributor's, and lives on its sponsor's.** An agent acts for a person who holds a live token, and stops working when that person holds none. An agent accepts decisions only through an owner's grant (decision 250).
- **The actor comes from the token.** No request body names its actor, so every event names who really wrote it.
- **Browsers use a cookie.** Opening a URL with `?token=` sets an `HttpOnly`, `SameSite=Strict` cookie and redirects to the URL without the token, which also lets `EventSource` follow the stream. A write carrying only the cookie must carry a matching `Origin`.
- **The cookie holds a sign-in, not the token.** Browsers don't keep cookies apart by port, so every server on the session's host name receives it. The cookie is named for the port, so two sessions on one machine don't overwrite each other, and it holds a sign-in made from the token: kept in memory, at most 12 hours, ended by revoking the token or by `POST /sign-out`. Another server on the same host can still read it while it lasts, and the docs say so.
- **A stream re-checks its token.** `GET /events/stream` checks the grant on every wake and every second, and ends when the token is revoked or expired, the agent's sponsor has none, or the browser's sign-in has ended.
- **TLS beyond loopback.** A given certificate, or else a self-signed one the session makes in its state directory and keeps, printing its fingerprint. `--no-tls` serves plain HTTP with a warning, for a tunnel or proxy that encrypts. Loopback serves plain HTTP unless given a certificate.

**Why:** Some networks give the people and agents driving a session one open port on a machine and nothing else, so that port must be safe to expose. A loopback port isn't private either: any local program can reach it, and so can any web page the person visits. A page can send a `no-cors` fetch with a `text/plain` body, which needs no preflight, so a session that read any body would take its writes. A page can also have its own name resolve to `127.0.0.1` (DNS rebinding) and read the answers, and an inquiry's counts would then leak facts about real values. Tokens stop both, and the guard stops them again without relying on the token, because a rebinding page names its own host and a cross-site page sends its own origin. An IP address in `Host` is safe to accept beyond loopback, since no page can rebind a name it doesn't control. Digests keep the state directory free of secrets, and printing the owner URL once keeps it out of every later log. A self-signed certificate whose fingerprint people can check is safer than plain HTTP and needs no certificate authority, and `cryptography`, already in the lock file through the Oracle adapter, makes one in a few lines.

### 200. `survey` replaces `discover`, and records its findings in the survey {#decision-200}

**Decided:** `datadouble survey --spec SPEC --state DIR --pipeline NAME` starts a pipeline's survey from what profiling its source finds, and `discover` is removed, with its bundle, summary, suggested spec and sample level. The [survey](using/survey.md) page maps each finding to the events it becomes.

- **A survey is a refine session with no drivers.** It runs the session code once, in `survey` mode, as the actor `session/survey`, and closes itself when it has rendered the specs. It is the only session that closes itself. A survey session that stopped before it finished can't be carried on by a refine session, so it runs again on a new state directory.
- **Its decisions are accepted and unreviewed.** The survey accepts each decision it makes, so the specs render, and each stays unreviewed until a person accepts it. What it can't decide, such as a column no rule fits or which sizes a pipeline needs, becomes a question.
- **Hand-written specs come first.** Drift reads the pipeline's spec files before the survey records anything. Where a drift proposal makes the survey's own choice, the survey accepts it; where they differ, the survey decides nothing there.
- **No values, at any level.** The sample level is gone. Inquiries answer questions about values in fixed shapes, and a person who must read values follows the `datadouble-sensitive-data` skill. The spec's `discover.model` becomes `survey.model`.
- **A survey runs once.** It refuses a state directory that holds a survey. Later rounds are refine sessions, whose inquiries look at what a schema change added.

**Why:** Discover's output was a report for a person to copy from, and nothing carried its findings into the next round. Writing them into the survey makes them facts that decisions rest on, so a later inquiry that finds otherwise flags the decisions it undermines, and every first-pass rule is visibly unreviewed until someone owns it.

### 202. Agents drive a refine session through an MCP server that is a client of its API {#decision-202}

**Decided:** `datadouble refine mcp` is a stdio MCP server, run where the agent runs, that calls a session's HTTP API with one token. The [refine session](using/refine.md#mcp) page documents it.

- **A client, not part of the session.** It reaches the session through the same client code as `refine pull`, with the same options, environment variables and certificate checks, so the session keeps one port and one way in.
- **One tool per agent action, and none for people's.** There is no tool to reject, supersede or close, whatever token it holds. Accepting and locking have tools, which work only where an owner's grant lets the agent (decision 250). A tool reading the events since a sequence number stands in for the event stream, which a tool call can't hold open.
- **Tools return the API's JSON.** Refusals become tool errors that say what to do: a stale version lists the missed events and the new version, and a full inquiry queue says to wait.
- **The token never reaches the model.** No output, error or description quotes it, and a URL carrying a token is refused.
- **The official `mcp` SDK, as an optional extra.** `datadouble[mcp]` installs it; only `refine mcp` imports it, and without it the command says how to install it.

**Why:** An agent outside the boundary should need no glue code to take part, and it should have no more power than a contributor's token gives it. Wrapping the API keeps every rule in the session, where people's tools meet the same checks. A session with tools for accepting would let an agent decide; leaving them out keeps "agents propose, people decide" true even when someone gives the server an owner's token. The SDK and its dependencies matter only to people running an agent, so the core library doesn't carry them.

### 203. A new survey adopts the spec files it starts from {#decision-203}

**Decided:** A refine session that starts a new survey with `--spec` and the pipeline's spec files takes the files as its owner's accepted decisions, and then judges, in the background, the columns they give no rule. The [refine session](using/refine.md#start-from-specs) page documents it.

- **The catalog first.** Before it writes anything, the session reads the live catalog of the spec's sources and records the structure of every column of every table, with catalog queries only, so the survey names the whole database.
- **Proposed by `unknown`, accepted by the owner.** Drift proposes what the files say, as it always does, and the owner accepts each proposal with the reason "in the spec the survey started from". The proposals keep the `unknown` actor because nobody knows who wrote the specs; the owner's acceptance makes them current, and they read as adopted until a person confirms them (decision 230). A `spec.adopted` event per file records its name and hash, and every acceptance cites those events.
- **The specs' silence is adopted too.** Every table no spec excludes or copies without rows is kept, and every column of a kept table that no spec names keeps real values. Rendering writes no line for either, so the survey renders the files back byte for byte.
- **What drift can't settle stays open.** Drift's questions stay questions, and nothing is adopted for a subject one is about. Rules for a column and a path inside it, and a size that extends one not adopted, stay proposals.
- **No flag.** A new survey with spec files always adopts them. Later opens run drift alone, as before.
- **A pattern is one decision.** A glob in `exclude` or `structure_only` is a subject of its own, `pattern/<glob>`, adopted like any other setting. Each table it matches takes its disposition, derived when read, with no decision per table, so the specs still render byte for byte, a new table that matches is covered as soon as it appears, and changing the pattern is one drift proposal, not hundreds. The web view and `GET /subjects` show such a table as decided by the pattern.
- **The first open is all or nothing.** A new survey's log is held in memory until its first open is complete, then written as a new file renamed into place. A process that fails or is killed partway leaves no log, so the next start begins again; a half-adopted survey, which later opens would take for a finished one, can't happen.
- **A judge pass over the rest.** Right after serving starts, the session, as `session/survey`, does what `datadouble survey` does for each kept table with columns that keep real values by default. It writes facts as a `survey` inquiry and proposes rules on top of `keep_real`, never accepting them. It judges one table fewer at once than the judge model allows, leaving room for people's inquiries. A restarted session carries it on from the tables not yet answered, and `GET /survey` reports its progress.
- **An outage is waited out.** Unlike `datadouble survey`, which stops using a model after three tables in a row fail, the pass backs off, from a minute up to ten, and carries on when the model answers. A table whose own calls fail three times while the model answers others ends as failed, for the next start.

**Why:** A pipeline's hand-written specs are decisions its owner already made. Making the owner accept hundreds of them one by one buys no review, and leaving them as proposals hides the few things that do need a person among many that don't. But the specs say nothing about most columns, and "nobody wrote a rule" is not evidence that a column holds nothing personal. The judge pass gathers that evidence without blocking the session, and its proposals sit beside the adopted default, so the difference between what the specs say and what the data shows is plain to see. Asking for a flag would only make people choose between two ways of doing the same thing.

### 204. A judge's example is checked against the sampled values before it leaves {#decision-204}

**Decided:** Before an `example` fact is written, the session compares the example with each value sampled from the subject, by a rule for the kind of value: no exact match for any kind, edit distance for names, the same domain for emails (reserved example domains aside), and shared runs of digits for phone numbers, national IDs and payment cards. An example too close is dropped and the judge asked again, up to three calls; when all three are too close, the inquiry fails. The [inquiries](inquiries.md#example) page documents the rules.

- **Counts only.** The fact records how many values the example was checked against and how many examples were rejected first. Nothing logs a compared value.
- **Inside the inquiry.** The comparison uses the rows the inquiry already sampled, in the same process, so it reads nothing more from the source.

**Why:** The judge is told to invent everything, but a model that has just read two hundred names can echo one, and an echoed name in a fact leaves the boundary for good once the survey is pulled. A check by kind catches the likely failures, a copy or a near copy, without a second model. It is deliberately narrow: it can't tell whether a fragment of an example came from a row, so the judge's instructions still carry the rest.

### 205. Work claims are advisory and live in the session's memory {#decision-205}

**Decided:** A driver can claim a subject in a refine session, so others leave it and everything around it alone. The [refine session](using/refine.md#claims) page documents claims.

- **Advisory.** A claim refuses only an overlapping claim by another actor, which gets `409 claimed` naming the claimant and the expiry. It refuses no write.
- **A subject and what is inside it.** A claim on a table covers its columns and paths, and a claim on a column keeps others off its table.
- **Thirty minutes, renewed by work.** Claiming again renews a claim, and so does every event its claimant writes about the subject or anything inside it. The claimant or the owner can release it early.
- **Not events.** Claims are kept in memory, shown in `GET /survey`, `GET /claims`, `GET /subjects/{key}` and on the event stream, and forgotten on restart.

**Why:** A claim answers "who is on this right now", which is worth nothing to the next session and would only clutter the survey a pull commits. Refusing writes would let a crashed agent lock people out of their own survey; refusing only claims keeps drivers from doubling up without taking any decision away from a person. Renewing on writes means a working driver never has to remember to, and an abandoned claim lapses by itself.

### 206. Inquiry budgets are events; what each actor spent is not {#decision-206}

**Decided:** The owner sets per-actor inquiry budgets, limits on inquiries asked, rows read and judge calls in any hour, as `budget.set` events. The [refine session](using/refine.md#budgets) page documents them.

- **Events, so they persist.** A budget outlasts a restart and travels with the survey into `refine open`, and the log records who set it and why. Only a person sets one, through an owner's endpoint.
- **Spending is in memory.** What each actor used is counted in the session only, over a sliding hour, so a restart starts every actor's hour again.
- **Refused, not queued.** An inquiry asked while any limit is used up gets `429 over_budget`, naming the limit and when it frees up. Rows and judge calls are charged as the inquiry runs, so the inquiry that crosses a limit finishes and the next is refused.
- **A default and the session's own.** A budget with no holder applies to every person and agent without one of their own. The judge pass spends `session/survey`'s budget, which the default never touches, and waits rather than fails when it runs out.
- **No budget, no limit.** A new session limits nothing until the owner sets a budget.

**Why:** Budgets are policy about production data, so losing them on a crash would quietly lift every limit, and the owner would have to remember to set them again. The log is the survey's only durable store, so a budget belongs there, with its reasoning. Usage is different: writing a charge per inquiry would bloat the log with bookkeeping, and an hour of usage forgotten in a restart costs at most an hour's extra reads. Queuing an over-budget inquiry would hide the limit from the driver and run it later with nobody watching, so the session refuses it and says when to come back. Charging rows and calls as they happen, rather than estimating them up front, keeps the counts true at the price of one inquiry's overshoot.

### 210. `fixed` is a value rule, and `public_data` keeps its reasoning in the spec {#decision-210}

**Decided:** The anonymization strategy `fixed` writes one value in every row, and the survey's handling method `public_data` keeps real values that are public, with reasoning the spec carries. The [anonymization](anonymization.md#fixed) and [rendering](survey-rendering.md#handling) pages document them.

- **`fixed` runs value by value.** Datadouble maps every distinct value to the fixed one, as it maps fakes, so `fixed` works on every engine with column rules and at JSON paths, with no engine language. Like the other value rules, it leaves nulls null. `fixed: null` is the `null` rule.
- **The plan checks the value against the column.** A text column takes any value as its text; an integer, decimal, float, boolean, date or timestamp column a value of its kind, which Datadouble hands every engine in one text form per kind (a decimal in full, a boolean as `1` or `0`, a timestamp as `2001-02-03 04:05:06`), and document stores as a value of the field's own type. The value must fit the column's length, precision and character set, and a column in a unique index takes none, since two rows would share it. The catalog records each column's unique indexes and narrow character set (`unique`, `charset`) where the adapter reads them: PostgreSQL and MySQL so far.
- **The reasoning is the reason.** A `public_data` decision's reasoning says why its values are public; there is no separate field for it. The survey refuses a `public_data` proposal, change or amendment whose reasoning is missing or blank, and it is a method that needs a reason whatever the request ([decision 230](#decision-230)), so accepting one needs a reason too. Rendering writes the reasoning, on one line and whole, where the rule would be and above the decision's `verify.pii_scan.allow` entry, as `# public data: <reasoning>`.
- **The reason is part of the decision.** Two `public_data` decisions with different reasoning differ: a person can change only the reason, and drift proposes again when a spec's comment gives another.
- **The comment is the marker.** Drift reads an allow entry whose comment starts `public data:` back as `public_data`, and any other as `false_alarm`. A person who writes the comment by hand gets the same decision.
- **Evidence can name any scan detector.** A scan finding in a decision's evidence is one of the survey's signals or any kind the PII scan reports, such as `personal-name`, so a decision can allow names under JSON keys.

**Why:** An expression or hook that sets a constant hides the change from the build or ties it to one engine, while a value rule needs nothing from the engine but the mapping it already applies. Checking the value at plan time turns a failure hours into a build into a message before it starts. Public values that look personal are kept on purpose, unlike a false alarm, and unlike `keep_real` they must pass the scan; a reason in the spec tells the next reader why they are real, and carrying it in a comment keeps the spec format unchanged. The reasoning already says why a decision is right, so it is the reason; a field beside it would ask for the same thing twice.

### 220. A refine session reads hooks with sqlglot, and proposes constant updates as rules {#decision-220}

*Amended by [decision 426](#decision-426): the parser reads only hooks.*

**Decided:** A refine session parses the spec files' hooks with [sqlglot](https://github.com/tobymao/sqlglot) in the source engine's dialect, checks each `after_transform` hook against its `rewrites`, and proposes a column rule for each statement that sets one column of one table to one constant. The [refine session](using/refine.md#hooks) page documents it.

- **sqlglot, a pure Python parser.** It reads the dialects Datadouble's SQL engines speak (PostgreSQL, MySQL, SQL Server and Oracle), has no native code and no dependencies of its own, and gives a syntax tree to walk for the tables and columns a statement writes and uses. Each engine names its dialect as a capability, `sql_dialect`.
- **Three checks, and unread means unread.** `matches`, `writes_undeclared` or `unanalyzed`. A statement the parser reads only as a command, one with a function it doesn't know, a `MERGE`, an upsert or an `UPDATE` it can't tie to a table is `unanalyzed`, never guessed at. A hook with an unread statement doesn't say which declared columns it leaves alone.
- **A declared column is the hook's.** The judge pass doesn't judge a column a hook declares it rewrites, and the column's subject says which hook rewrites it. The hook is the handling a person chose for it; the check above is what keeps that honest.
- **The judge model may read what the parser can't, as a suggestion.** It sees the script and the columns of the tables the script names, and its answer is kept in memory, never written as a fact.
- **The link to the hook lives in evidence.** A proposed rule cites `{"hook": STATEMENT}`, so its choice is an ordinary choice, and drift compares it as one. Rendering takes the accepted statements out of their hooks by their text, and drops a hook with nothing left. The session proposes a statement once, whatever became of the proposal.
- **The same parser reads code bases.** It finds the SQL's table and column uses in a code base's files (decision 221).
- **Results at start.** The session checks hooks when it reads the spec files, at start.

**Why:** A hook is SQL Datadouble runs without seeing into, and its `rewrites` list is taken on trust. A parser that knows the dialects can check that list cheaply and point people at what it can't read, instead of at every hook. A constant update in a hook is a column rule written where `verify` and the survey can't see it; proposing the rule moves it into the open without anyone rewriting the spec by hand. Writing the parser ourselves would mean a grammar per dialect; sqlglot is maintained, pure Python and covers them.

### 221. A code base is added by location, and the session scans it {#decision-221}

*Superseded by [decision 426](#decision-426).*

**Decided:** An owner adds a code base to a refine session by git URL or by a directory on the session's server, with an optional ref, paths and the name of an environment variable holding a token. The session clones or reads it, finds the SQL in it, and records each table and column use as a `code_use` fact. The [refine session](using/refine.md#code) page documents it.

- **Owners add and remove; contributors rescan and record.** Adding reads the server's files and its credentials, so it is an owner's call. An agent records the uses a scan missed, at the code base's current revision.
- **The token stays in the environment.** The survey records the variable's name; the session reads the token when git asks for a password, through an askpass helper, so it is never on a command line, in the clone's configuration, in the survey or in an answer. A URL with credentials in it is refused.
- **Pinned by commit or by hash.** A git URL or checkout is read at a commit, from git, so uncommitted edits aren't read. A directory that isn't a checkout is pinned by a hash of its files.
- **`code.added` carries the location, and `code.removed` ends it.** A rescan that finds a new revision writes `code.updated`, records the new uses and contradicts the ones gone, which flags what rests on them stale.
- **Coverage is a hint.** `GET /code` lists kept tables no code uses and excluded tables some code uses, for a person to look at.

**Why:** What the application reads is the best evidence for what a copy needs, and an agent reading a repository by hand misses things and can't be checked. A scan the session runs is repeatable and cites file and line. Keeping the token out of the survey keeps the survey safe to commit.

### 230. People change, confirm and undo decisions, and undo writes new events {#decision-230}

**Decided:** A person with the owner's role can change any decision in one request, confirm a decision adopted from a starting spec, and undo what they did in the session. Decision 250 lets a decider do the same where they decide. The [refine session](using/refine.md#change) page and the [API](using/refine-api.md#changes) document it.

- **A change is one request.** `POST /changes` writes a proposal, the current decision's supersession and the proposal's acceptance together, under the session's lock and synced once, so no reader sees a subject without a decision between them. Adding a size or a table pattern is a change on its subject, and removing one supersedes its decision.
- **Reasons are optional for people's decisions.** A change, an acceptance, a supersession and a confirmation may leave `reasoning` out. A proposal sent on its own still needs one, and a handling method can require one whatever the request, for a method that is only safe for a stated reason.
- **Adopted is its own standing.** An acceptance that cites a `spec.adopted` event reads as `adopted`, not reviewed, until a person writes `decision.confirmed`. Accepting it again is refused unless it is stale, so there is one way to say "I looked at this".
- **Undo appends, never removes.** Undoing writes new events carrying `undoes`, the change's first sequence number: the new decision superseded and the old one accepted again, a supersession for an acceptance, `decision.reopened` for a rejection, and `decision.unconfirmed` for a confirmation. The log stays append-only and hash-chained, replays to the same state, and shows both the change and its undo.
- **A superseded decision comes back only by undo, as it was.** Only an acceptance carrying `undoes` makes a superseded decision current again, and it keeps the decider and standing it had. Without that rule, accepting an old decision again would be a second way to change a subject, with no proposal in the log.
- **Changes are read from the log.** The session finds each person's changes in its log since the session opened, so a restart keeps them. A change is blocked while a later change on its subject and channel stands, since undoing out of order would put back something the later change relied on. Only the person who made a change, or the session's owner, may undo it.
- **Reaffirming can't be undone.** Accepting an accepted decision again, when it is stale or to review a session's acceptance, has nothing to put back, so it is listed as a change that can't be undone.

**Why:** People refine a survey by changing their minds, and a log that only lets them accept or reject what someone else proposed makes them write a proposal just to accept it. Taking a decision back by deleting events would break the hash chain and the audit trail it protects, so undo has to be new events that a reader can follow. Treating adopted decisions as reviewed hid the difference between "the owner wrote this in a spec once" and "someone looked at it in this survey", which is the difference a reviewer of the specs' pull request needs to see.

### 240. A row preview shows stand-ins by default, and real values only to a consenting owner, on record {#decision-240}

*Amended by [decision 428](#decision-428): an agent may read real rows through an endpoint of its own.*

**Decided:** A refine session previews a table's rows, sampled inside the boundary, under no rules, the spec's rules, or the spec's rules with open proposals on top. By default every value that would be real is a stand-in. Real values are an exception to "drivers never see real values", off unless the session is started with `--allow-real-preview`. The [refine session](using/refine.md#web-preview) page documents it, and the [API](using/refine-api.md#get-preview) the endpoint.

- **Stand-ins, not masking.** A synthetic preview replaces each value no rule replaces whole with a made-up value of the same shape, chosen from its class as the survey's profiling classes it: a locale pack's fake where one fits, a valid date for a date, and otherwise the same characters with each letter and digit replaced, in any script. Rules that leave part of what they read, `scrub` and `paths`, run on the stand-in. `faker`, `hash` and `null` read the real value, as a build does, since nothing of it survives. A stand-in keeps what `format_preserving` keeps, a value's length and where its letters, digits and punctuation fall, and a value has one stand-in throughout a sample: that much shape is what makes the rows worth looking at.
- **The build's code.** Rules run through the anonymizer as the `try_rule` inquiry runs them, with a key made for the sample, so a preview shows what a build makes without matching any build's output. An `expression` runs in the engine, against rows a preview can't name, so its cells are withheld.
- **Real values have four guards.** The flag, the session's owner and no one else, the owner's consent in the browser that the machine counts as inside the boundary, and a `preview.viewed` event for every real response, written before it is sent, with the table, rule mode and row count and never a value. Real responses tell browsers and proxies not to keep them.
- **No cut values, a capped response.** A value is sent whole, since a cut value hides exactly what a person is checking. One response holds at most 4 MiB of rows instead, and a row too large for that is marked omitted.

**Why:** Deciding a table's rules one column at a time misses what whole rows show, such as a free-text column that repeats a name from another column, or a JSON document whose structure only makes sense in context. Stand-ins give that view to everyone, agents included, without a real value leaving the boundary. Sometimes the owner needs the real thing, for example to see whether a column called `notes` holds anything personal at all, and refusing that pushes people to query production by hand, with no record. Making it an exception the owner turns on, agrees to, and leaves a trace of keeps it rare and visible.

### 250. Who decides what is recorded in the survey: deciders, scoped roles, agents' grants and locks {#decision-250}

**Decided:** A refine session has three roles, and the survey's own events say who holds which role where, which agents may accept what, and which decisions are settled. People may also sign in through their organization's OpenID Connect provider. The [refine session](using/refine.md#roles), [API](using/refine-api.md#access) and [survey format](survey-format.md#access) pages document it.

- **Three roles.** A contributor proposes, asks, answers and runs inquiries. A decider also accepts, rejects, supersedes, changes and confirms decisions, adds and removes sizes and table patterns, undoes their own changes, answers questions addressed to `role/decider`, and places locks, all at the subjects where they decide. The session's owner still undoes anyone's change. An owner does everything, including changing what a lock holds, granting, closing and issuing tokens.
- **Grants are events, and only add.** `role.granted` gives a person a role within some subjects, each a subject key or a glob that covers what it matches and everything inside; none means the whole survey. A person's role at a subject is the strongest of their token's or sign-in's role and every live grant there. A grant never takes a role away, so there is no way to make someone less than their token says. Grants name an actor id, so they follow the person however they sign in, and they travel with the survey to every later session.
- **Agents accept named kinds, and stay unreviewed.** `agent.granted` lets an agent accept decision kinds, a channel or a channel with a method or disposition such as `handling/false_alarm`, and perhaps place locks, within some subjects. Its acceptances name the agent as the decider, so they count as unreviewed by a human until a person accepts them again. An agent never rejects, supersedes or closes, and never holds a role grant.
- **Locks settle a decision, a subject, or a policy.** A lock on an accepted decision holds its channel while the decision is accepted; a lock on a subject holds every channel of it and everything inside; a lock on a policy names the policy by its id. Only the locker and owners change what a lock holds. Anyone else's proposal there becomes a question to the locker, and amending, accepting or superseding answers `423`. An agent's lock is marked as one, and any person who decides where it holds may lift it.
- **The log checks what it can tell alone.** Replay refuses a grant not written by a person, an agent's acceptance or lock no grant allows, an agent lifting another's lock, and a lock on a decision that isn't accepted. A caller's token or sign-in isn't in the log, so the session checks roles and locks against it before writing.
- **Sign-in through a provider, configured in a file.** `refine serve --oidc FILE` names the issuer, the client id, the environment variable that holds the client secret, and each person who may sign in, by subject or verified email, with their actor and role. The browser signs in with the authorization-code flow and PKCE; the session checks the ID token's signature against the provider's keys with PyJWT, and its issuer, audience, expiry and nonce. A person the file doesn't list is refused. The sign-in is the same short-lived browser sign-in a token's URL makes, and holds no token. Agents keep tokens.

**Why:** Large surveys have many owners of their parts, and one owner deciding everything doesn't scale. Making roles and grants events, rather than token settings, keeps who may decide what next to the decisions it governs: it is committed with the survey, reviewed in the same pull request, and holds again when the survey is opened elsewhere. Additive grants keep the rule simple to reason about. Letting agents accept routine kinds saves people hundreds of clicks, and keeping those acceptances unreviewed keeps the count of what no person has looked at honest. Locks protect conclusions people reached in discussion without freezing the survey: a proposal against one still reaches the person who can answer it. A provider's sign-in spares the owner from handing out tokens to every person, and PyJWT, already in the lock file through the MCP SDK, checks signatures so the session doesn't have to.
### 260. A policy decides many subjects, and only a person accepts one {#decision-260}

**Decided:** A policy is a subject, `policy/<name>`, whose decision on the `policy` channel holds a statement, a selector over subject keys, column names and judge verdicts, and the handling or disposition it decides. The [survey format](survey-format.md#policies) and the [refine session](using/refine.md#policies) pages document it.

- **Only a person accepts a policy.** Anyone may propose one; the log refuses any other acceptance.
- **The policy decides as itself.** Accepting a policy makes the session write, for each subject it selects, a proposal and an acceptance by a new actor kind, `policy`, whose id is the policy's key. Each rests on the policy's decision and on the verdict it matched, and counts as reviewed. The log refuses a policy's actor anything but the decisions its current policy makes.
- **A person's decision stands.** A subject with a live decision a person proposed or accepted on the channel is left alone, except a `keep_real` or `keep` that drift or adoption proposed for a spec's silence. A subject another current policy decided stays with that policy.
- **It keeps deciding.** Each new fact about a subject lets every current policy that now selects it decide it, so a new column or a new verdict is covered as it appears.
- **Changing a policy flags its work.** An accepted policy is replaced by superseding it. Its decisions are flagged stale, with one question on the policy rather than one per decision, and accepting the replacement decides again what it selects.
- **Rendering names the policy** in the comment above each entry a policy decided.

**Why:** Many decisions share one reason, and deciding them one by one buys no review: a person checks the rule once, with the list of what it selects in front of them. Writing each decision into the log, rather than deriving it when read as table patterns are, keeps rendering, stale flags and audit trails working as they do for every other decision, and lets a person take any one subject back. Letting only a person accept keeps the rule that agents propose and people decide, at the scale where it matters most.

### 261. A table kept with rows and a pattern that takes it out can't both stand {#decision-261}

**Decided:** In a refine session, accepting an `exclude` or `structure_only` table pattern that matches a table a person or a granted agent decided to keep with rows is refused, naming those tables. So is keeping, with rows, a table such a pattern covers, naming the pattern; and so is an undo that would bring the two together. A keep adopted from a spec, or one the session accepted itself, doesn't count. The [refine session](using/refine.md#change) page documents it.

**Why:** A build excludes every table a pattern matches, whatever the table's own decision says, and the spec has no way to say "but not this one". Letting a person's keep stand under such a pattern would show a decision the build ignores. Adding that exception to the spec format was the alternative, at the cost of a new syntax every reader of a spec must learn; refusing the conflict keeps the spec as it is and makes the person settle it while the reason is in front of them. With no table kept with rows ever under such a pattern, the judge pass can skip every table a pattern covers without missing one whose rows are copied.

### 307. The assistant plans in the session, and the browser acts {#decision-307}

*Amended by [decision 420](#decision-420): the web view has no assistant panel.*

**Decided:** A refine session has an assistant. A person types a request in plain words, and the session's judge model turns it into a plan of the API's ordinary writes. The session only plans, and the browser sends each write once the person confirms the plan. The [API](using/refine-api.md#post-assistant) documents it.

- **The judge model plans, inside the boundary.** Only a generative `openai` judge plans, the model the session already runs for verdicts and examples. A session without one answers `503`, and no model outside the boundary is asked.
- **The model reads state, never values.** Its question is built from the survey's state alone: keys, decisions, open questions, and facts, which hold counts, shapes, verdicts and invented examples.
- **The plan is the API, checked.** A step is one of a fixed list of the web view's own writes, and its body is checked against that endpoint's request model before the person sees it. Anything else is dropped and counted.
- **The browser acts, as the person.** The steps go out with the person's own sign-in, so roles, locks, agents' grants and budgets apply to each one as if the person had clicked the button. A plan needs no rights of its own, and any role may ask for one.
- **A plan costs a judge call.** Each request spends one of the caller's judge calls, so the owner's budgets bound it like any other use of the model.

**Why:** Refining a large survey takes many small, similar writes, and finding the right button and rule for each is slow for someone new to the survey. A model can turn "fake these like `customers.email`" into those writes, but a model that wrote by itself would need rights no person granted it, and would skip the checks every write passes. Planning in the session and acting in the browser keeps the model's part a suggestion, keeps every write the act of the person who confirmed it, and needs no new rules about what the assistant may do.

### 336. A survey finds the core table and proposes sizes seeded from it {#decision-336}

*Amended by [decision 429](#decision-429): a session's sizes follow down only the rows that belong to the core table.*

**Decided:** A survey ranks candidate core tables from its facts and decisions, writes only the size `all`, and proposes smaller sizes seeded from each core table for a person to accept. [Sizes](using/survey.md#sizes) documents it.

- **One ranking, run twice.** A pure function ranks tables by the rows, then the tables, that descend from them through child edges, over declared references, inferred references that hold, and accepted relations decisions. More than one table can be a core table. Tables small next to every table that refers to them are lookups, copied whole; a small parent never stops its child from being a candidate. An unknown last write is not a year-old one, since most engines don't keep one. Profiling ranks to know which children to count parents for. The survey ranks again on its state, records `core` facts, and estimates every way from that same ranking. A refine session ranks again whenever a fact, decision or name it reads changes. A changed shape (roles, ranks, edges, busiest child, attached tables) contradicts the old `core` facts, so what rests on them is flagged stale the usual way; new row counts alone change nothing.
- **Two ways per core table.** Seed the core table on its own time column, or seed its busiest time-stamped child and follow the core table's child edges down. Each way extends `all`, seeds the rest of the core table's tree with `FALSE`, and carries its `subset.follow.down` edges in a new, optional `follow` field of the sizes decision. Tables that refer into the tree through a key a copy can't follow down, such as one of several columns, are seeded `FALSE` too, since copying them whole would bring the tree back through their parents.
- **Estimates are facts, sizes are proposals.** Profiling counts each way at each `--windows` window, while it has the source open, and records `seed` facts. The survey proposes one size per way at its default window and accepts none.
- **The time column is visible and decidable.** Each table's chosen time column is a `time` fact with why it was chosen, and a `time` decision on the table overrides it for the ways and their conditions.
- **Additive format.** The new facts, the `time` channel and the `follow` field have defaults, so a survey written before them loads, replays and renders the same specs. A size whose decision has no edges leaves `subset.follow` to the spec file.

**Why:** A size per time window cut every table on its own clock. Its copies broke references, and its numbers said little about the copy people wanted, so the survey asked people to replace them anyway. Real sizes start from the table the data hangs off and follow references down, which needs the reference graph the survey already has. Ranking from the graph finds that table without a person naming it, and counting while profiling gives the estimate a person needs to pick a window. Which table and how far back depends on who uses the copy, so the survey proposes and a person decides. Running the same function in the refine session keeps the answer current as people fix references and time columns, without a new survey.

### 337. A person accepts what waits in a table, schema or database at once, as one batch {#decision-337}

**Decided:** A refine session accepts a batch over a scope: a database, schema or table key, or a glob of keys, narrowed as the web view narrows the Schema tree: its name filter, the statuses it shows and its "changed since" filter (`POST /accept`, the web view's **Accept…**). The [refine session](using/refine.md#batch) and [API](using/refine-api.md#post-accept) pages document it.

- **Two actions, either or both.** Accepting proposals accepts each subject's open proposal, whoever made it. Confirming unreviewed decisions confirms each decision a session or an agent accepted, and keeps each undecided table, and each column the judge found nothing personal in, as a build would.
- **Confirming is a review, not a change.** `decision.confirmed`, which confirmed only adopted decisions, also confirms a session's or an agent's acceptance. The decision keeps its decider, reads as reviewed, and counts as a person's for policies, except a `keep` or `keep_real` a batch kept or confirmed, which stays silence a policy may decide; `decision.unconfirmed` takes it back.
- **One event per subject, naming the batch.** Each is the person's, as a single acceptance or confirmation would be, with an optional `batch` field: its first event, scope and filter. A survey without the field reads as before.
- **What it skips, it names.** Subjects with an open question or a stale decision, subjects the person doesn't decide or a lock holds, competing proposals, proposals that would replace a decision, `public_data` with no reason, keeps a pattern overrides, and columns that need a handling chosen.
- **A keep rests on its verdict.** A column kept because the judge found nothing personal in it rests on that verdict, so a newer verdict flags it stale.
- **The write is the preview.** The preview returns a digest of every subject, action and decision it would write; a write that sends it is refused when the batch planned again differs, even if no subject in it changed version.
- **A database takes its name.** A database scope, or a glob that reaches more than one schema, needs the database's name typed (`confirm`); a glob over more than one database is refused.
- **One change, undone whole.** Changes lists the batch as one change; its undo takes back every part of it, or is refused while anything in it moved on. An acceptance's undo, in a batch or alone, is `decision.reopened`, which returns the proposal to proposed rather than superseding it.
- **Only a person accepts one.** Anyone, agents included, may preview a batch with `dry_run`.

**Why:** After a survey of a large database most subjects wait for a click, and a click per row buys no more review than one over a table the person has read. Writing one event per subject keeps history, locks, stale flags and rendering working as they do, and naming the batch keeps "a person read this column" apart from "a person accepted the pass over this schema". Confirming rather than accepting again keeps the decider on record and gives the confirmation an undo, which an acceptance of an accepted decision has never had. Typing the name for a whole database adds a pause where one click would decide the most.

### 338. The Salesforce catalog leaves out fields the org derives {#decision-338}

**Decided:** The Salesforce catalog, and so every copy and image, leaves out the fields whose values the org derives:

- fields the describe marks `calculated`: formulas and roll-up summaries, which carry no `calculatedFormula`;
- fields it marks `autoNumber`;
- compound fields, which carry no flag of their own: a field is compound when another field of its object names it as its `compoundFieldName`. It is derived only when the describe says it isn't `createable`. A field that names itself, as `Account.Name` does, is stored and stays;
- fields that mirror another record's values, which the describe doesn't flag: a short list in the adapter (`MIRRORS`). So far that is a case's `ContactEmail`, `ContactPhone`, `ContactMobile` and `ContactFax`, which show its contact's.

Read-only fields the org sets, such as `CreatedDate`, stay.

Mirror fields are left out rather than pointed out by a survey. They hold another record's real values, a rule on that record can't reach them, and they can't be set, so a loader couldn't use them anyway; a warning would leave them in every copy of a spec that ignored it. The describe offers no flag to find them by: they are read-only like `CreatedDate`, which must stay. So the adapter names them, and the list grows as more are found.

A compound field that can be set stays, with its parts recorded in the catalog (`Column.derived_from`). With Person Accounts on, `Account.FirstName`, `LastName` and `Salutation` name `Name` as their compound, but `Name` is `createable`: business accounts set it, and person accounts build it from the person's name. Leaving it out would drop a stored, required field from every business account. Keeping it unruled would copy person accounts' real names. So a plan that anonymizes any of a column's parts fails unless the column has a rule of its own. The check is engine-neutral: any adapter can record a stored column that some rows build from others.

**Why:** The adapter copied derived fields as stored values. Their values are computed from production's records, so anonymizing their source fields left them unchanged: in a test against a development org, every contact kept its real `Name` after `FirstName` and `LastName` were anonymized, and verify passed. Leaving them out is how compound address fields were already handled. An org recomputes them when records are loaded, and auto-numbers can't be loaded at all. System fields such as `CreatedDate` aren't built from personal data, and subset seeds use them.

Amends [decision 111](#decision-111).

*Amended by [decision 347](#decision-347).*

### 339. `fetch` takes the format an engine makes when the spec names none {#decision-339}

**Decided:** `fetch.format` has no fixed default. When the spec leaves it out, `fetch` takes `physical` if the engine makes physical images (`Capabilities.formats`), and `logical` otherwise. A format the spec names must be in the image, as before, or `fetch` fails. Signature, hash and channel handling are the same for both formats.

**Why:** The default was `physical`, so `fetch` failed on every Salesforce image with "has no physical archive": the adapter makes only logical images. Nothing on the non-production side could take a promoted Salesforce image in, and reading the export store directly skips fetch's checks. Choosing from the engine, not from each image, keeps the choice fixed for a spec: an image that lacks the format its engine's default names still fails loudly.

### 340. An engine that runs no containers needs no runtime {#decision-340}

**Decided:** An engine adapter's capabilities say whether it runs software in containers (`containers`, true by default). For one that doesn't, such as Salesforce, a spec may leave out `runtime`. The build then gets a runtime that starts nothing: anything that still needs a container, such as a model server, fails saying the spec has no runtime. Releasing it does nothing, so the build never touches a Docker socket.

**Why:** A Salesforce spec had to declare `runtime: {docker: {}}`, and the run needed the Docker socket, although nothing was started. That's a needless requirement on whoever runs the build, and a needless privilege on the machine. Failing when something does need a container keeps the error as clear as before.

### 341. Salesforce images name their record types {#decision-341}

**Decided:** A Salesforce extract reads the record types of the objects it extracts (`RecordType`: `Id`, `SobjectType`, `DeveloperName`), and `objects.json` carries them, in the extract and in each image, as `record_types`. Each group's working copy and image keep only their own objects' record types. Records keep the source's `RecordTypeId`. The list is metadata, outside the catalog: no rules, strict mode or subsets apply to it, and an image without it still reads.

**Why:** Record type Ids are per org, so a loader putting an image's records into a sandbox or scratch org couldn't map `RecordTypeId` to anything, and every record would get the default record type. Page layouts, picklists and automation often depend on record types, so the copy would behave differently from production. The object and developer name identify a record type across orgs. Record types are configuration, not records, so they belong beside the records rather than among them.

*Amended by [decision 348](#decision-348).*

### 342. A container without a command runs its image's entrypoint {#decision-342}

**Decided:** A `Container` with an empty `command` runs its image's own entrypoint and arguments. Docker leaves out `--entrypoint`; Kubernetes already leaves the pod's `command` empty, which means the same. The default span-model image, `ghcr.io/datadouble/span-model:latest`, is not published yet: the docs say to build it from `images/span-model`. Publishing it is a release task, outside this change.

**Why:** The built-in classifier's container names no command, because the image's entrypoint starts the server. The Docker runtime took the command's first word as the entrypoint, so a survey with the built-in model failed before starting it, whatever image it named.

### 343. A survey profiles Salesforce, and reads labels where engines record them {#decision-343}

**Decided:** The Salesforce adapter implements the survey's profiling over the REST API.

- Each request is limited to the survey's per-query time, and one that runs past it is skipped. The limit covers the whole request, and a query with all its pages, not each read from the network: httpx's timeout limits only each read, so an answer that kept sending could run far past it. The adapter reads the answer in chunks and checks the time between them.
- Record counts come from `/limits/recordCount`. Samples are the newest records by `CreatedDate`, or the first by `Id`, since Salesforce has no random sampling. A sample with more fields than fit in one query is read in parts: the first part's order and limit choose the records, and the others read those records by `Id` (`WHERE Id IN (...)`), so every part reads the same ones. A record deleted between parts is dropped. Each part repeating the order and limit, as the first version did, could read different records if any were added or deleted in between, joining values that belonged to no record.
- `CreatedDate` and `SystemModstamp` are the indexed time fields, counted with `COUNT()` queries. The parents each window references are counted with `COUNT_DISTINCT()`, one query per window.
- Seeds and `when` clauses take `:as_of - N days`, which the adapter replaces with a datetime literal, since SOQL has no date arithmetic. The survey's proposed sizes use it.
- The profile doesn't answer a refine session's inquiries (`Inquiring`) yet: they take conditions in the engine's own language, run against a sample, and SOQL's subset needs its own design.

An engine's profile may also give column notes (`Described`): a label, help text and allowed values per column. The survey sends them to the judging model with the table's schema. A column whose name gives no hints takes the hints of its label. Salesforce gives each field's label, help text and active picklist values. Notes are metadata, not records: they go only where the schema goes.

**Why:** Without a survey, a Salesforce spec's rules were written by hand from the field list, and verify's pattern scan finds phones and emails, not names, addresses, birthdates or free text. A field's API name, such as `Partner__c`, often says less than its label, so labels make the name hints and the model's judgement useful on custom fields. This was first written for `discover`, which 0.2.0 replaced with `survey`.

### 344. A column chosen from a list takes no name hints {#decision-344}

**Decided:** Column notes say whether a column holds only values chosen from a list the engine keeps (`ColumnNotes.listed`). A survey gives such a column no name hints, from its name or its label. Its values are still checked by the detectors, and a judging model still sees it. Salesforce sets `listed` for `picklist` and `multipicklist` fields whose describe says `restrictedPicklist`, not for an unrestricted picklist or a `combobox`, which take free text too.

**Why:** Name hints read words such as `name` in a column's name, and Salesforce's standard picklists `Opportunity.StageName` and `ForecastCategoryName` end in `Name`, so a survey would suggest a fake name for each. The values are the org's own stages and categories, not anything about a person. The engine knows which fields are picklists; the core doesn't read engine types, so the engine says so in the notes. Allowed values alone don't say it, since a combobox lists values but accepts others. So does an unrestricted picklist, the default for many custom ones: the API and data loads write any text into it, such as a referring doctor's name, so it keeps its hints.

### 345. The Salesforce catalog keeps objects anyone can create, and each `objects` pattern must keep one {#decision-345}

**Decided:** The Salesforce catalog keeps an object that the connecting user can query, read and replicate, that isn't of a kind it skips (history, feed, share and change-event objects, custom metadata types, platform events, external and big objects), and that can be created at all. Whether the connecting user may create its records doesn't matter. An object the user can create can be created, so the adapter asks only about the others, in the Tooling API's `EntityDefinition`: its `IsEverCreatable` answers for the org. An object `EntityDefinition` doesn't list counts as one that can't be created.

Each pattern in the connection's `objects` must keep at least one object. A pattern that keeps none fails the catalog, naming the objects it matched (up to ten) and why each was left out. A pattern that matches no object the user can see fails too. A pattern that keeps one object may leave out others: `Acme__*` also matches `Acme__Thing__History`.

**Why:** The catalog kept an object only when the global describe said it was `createable`. That flag answers for the user who asks. A read-only user, as the adapter's README asks for, got `createable: false` for every object, so the catalog was empty, and `lock` and `survey` carried on without a message. `IsEverCreatable` is the org's answer, and the read-only user can read it with View Setup, which the adapter already needs. On a scratch org it kept 99 objects for a read-only user, against 34 before. Dropping the check altogether would let in objects that can't be loaded into any org, such as `FlowRecord` and `ManagedContent`. Asking only about objects the user can't create keeps an administrator's catalog to the requests it made before. A spec's `objects` names what its author means to copy, so a pattern that keeps nothing is a mistake or a missing permission, and failing says which.

### 346. A Salesforce user who can't list packages gets their namespaces, and a requirement can say its version is unknown {#decision-346}

**Decided:** When Salesforce refuses the Tooling API query of `InstalledSubscriberPackage` with `INVALID_TYPE`, the Salesforce catalog's packages are the namespace prefixes of its objects and fields (the `acme` of `acme__Score__c`). Any other refusal still fails. The connection's `package_versions` gives versions by namespace; a namespace listed there is a package even if nothing in the catalog shows it. For a user who can list the packages, `package_versions` must match the list, or the catalog fails. The adapter README says which permissions the full list needs: View All Data or Download AppExchange Packages.

A `Requirement` has an optional `version_from`, for when the source won't say the version: `spec` when the spec gave it, `unknown` when nothing did. The lock records it. A requirement without it is written and hashed as before, so existing locks stay valid. Strict mode compares versions as before, and lock changes say where a version came from.

**Why:** A read-only user can't see `InstalledSubscriberPackage`, so `lock` and `survey` stopped. The two permissions that show it each pull in dozens of others (Download AppExchange Packages depends on Customize Application, Manage Users and more), which a read-only user for a copying tool shouldn't hold. Modify Metadata doesn't help. Namespaces are what the catalog's tables and columns actually depend on, and a read-only user can see them. Packages without a namespace don't show this way; their objects and fields are ordinary custom ones in the catalog. Copies don't need packages (decision 111), so a lock that records them without versions still notices one appearing or going. Saying the version is unknown, rather than leaving it empty, keeps a reader of the lock from taking an empty version as the source's answer. `package_versions` lets a team that knows the versions keep strict mode's check on upgrades. The lock therefore depends on who connects: an admin's lists packages a read-only user can't see, so the README tells teams to lock with the user that runs the builds.

### 347. A Salesforce compound field that names itself is stored, whoever asks {#decision-347}

**Decided:** A compound field, one that other fields of its object name as their `compoundFieldName`, is derived and left out of the catalog unless it names itself as its own `compoundFieldName`. The describe's `createable` no longer takes part. With Person Accounts on, `Account.Name` names itself, so it stays, with its parts recorded and the rule check of [decision 338](#decision-338) on it. A contact's or lead's `Name` names nothing and is left out.

**Why:** Decision 338 kept a compound field when the describe called it `createable`. That flag answers for the connecting user, and a read-only user gets false for every field, so `Account.Name` was dropped from every account again, business accounts included. On a scratch org with Person Accounts on, the describe gave `compoundFieldName: "Name"` for `Account.Name` and none for `Contact.Name`, for an administrator and for a read-only user alike. The Tooling API's `FieldDefinition.IsCompound`, which a read-only user can read, can't tell them apart: it is true for both. The object's `nameField` can't either, since both are their objects' name fields.

Amends [decision 338](#decision-338).

### 348. Salesforce images name a record type's namespace too {#decision-348}

**Decided:** A Salesforce extract reads each record type's `NamespacePrefix` with its `Id`, `SobjectType` and `DeveloperName`, and `objects.json`'s `record_types` carry it as `namespace`: the managed package's prefix, or null for the org's own. A loader maps a `RecordTypeId` to the target org's record type of the same object, namespace and developer name. An image without `namespace` still reads, its record types taken as the org's own.

**Why:** A managed package's record type and one the org defines can have the same developer name on the same object, so object and developer name alone could map a record to the wrong record type.

Amends [decision 341](#decision-341).

### 371. Nothing renders over a spec file that drift can't read {#decision-371}

**Decided:** A pipeline's spec file whose `name` isn't the spec its file name gives, such as `crm-all.yml` with `name: patest`, is one drift can't read. Rendering never writes over it, and a survey refuses it before it profiles. [Rendering](survey-rendering.md#writing) and [the survey](using/survey.md#existing-specs) document it.

- **Rendering fails and names the file.** A size's own file must hold the spec by name, or be empty, wherever the specs render: a survey, a refine session and a pull. Nothing is written, and the error says to rename the file or set its `name`. The text a survey starts a new size from, the `--spec`'s, is another spec's and isn't checked.
- **A survey refuses before profiling.** It refuses a `--spec` among the pipeline's files whose `name` doesn't match, and a `<pipeline>-all.yml` whose `name` doesn't match, since it always renders the size `all`. Other misnamed files stay a question from drift, as in a refine session.
- **Covered means drift read it.** Profiling counts the `--spec`'s rules as covering their columns, and suggests no rules there. That holds only because drift proposes those rules, so a `--spec` drift can't read never reaches profiling.

**Why:** A survey of a Salesforce org lost hand-written `faker` rules on name columns. The `--spec` passed the check for owned settings because it was named like one of the pipeline's files. Drift only asked whether to rename it, profiling took its rules as covered, and rendering wrote size `all` over it without them. Verify's pattern scan doesn't catch names, so a build would have copied real ones. Drift can't tell which size such a file is, so no rendering can merge into it safely. Failing keeps the rule that a hand edit is never undone without a person deciding to, as rendering already does for a subject with [an open proposal](survey-rendering.md#open).

### 372. A size waiting for a decision renders into its file, keeping its own seeds {#decision-372}

**Decided:** A size with an open proposal or question and no accepted decision renders into its existing file. The file keeps its `extends`, seeds and `subset.follow` as written, and takes the accepted dispositions, handling, `allow` entries and references as any size does. [While a decision is open](survey-rendering.md#open) documents it.

- **Only into a file.** Such a size has no seeds of its own to write, so with no file it renders nothing. A survey, a refine session and a pull all skip it.
- **The file says whether it narrows another.** A file that `extends` another size keeps its own settings, as a narrower size with an open question already does.
- **An old survey renders more.** A survey whose size drift proposed and nobody accepted now renders the accepted rules into that size's file too. That is the same gap.
- **A pull refuses to take out what the survey has never seen.** In a file that extends no other size, a column's rule under `anonymize`, or a table in `exclude` or `structure_only`, whose subject has no decision or question in the survey, fails the pull. The error names each entry and nothing is written. Drift proposes every entry of a file it reads, so such an entry is a hand edit made after the session opened. A proposal for it in the session keeps it while the proposal is open. [Drift](survey-rendering.md#drift) and [pulling](using/refine.md#pull) document it.

**Why:** A survey of a Salesforce org accepted rules for name columns, but its own size `all` differed from the seeds in `<pipeline>-all.yml`, so it accepted neither and asked. Rendering ran only on sizes with an accepted decision, so the file came back byte for byte, with no `anonymize` at all, and a build from it would copy real names. Rendering already holds only the open subject and renders accepted decisions around it. The size is the open subject here, not the rules.

Rendering into an open size's file ended a side effect: the file used to come back byte for byte, so a rule added by hand during a session survived a pull. Now it would go, as it already did from a size with an accepted decision, since drift reads the files only when a session opens. Its column has no record in the survey, so nobody decided to drop it, and a build would copy real values. Failing names the entry and leaves the file alone. Keeping the entry silently would be a merge nobody sees, and the survey would never learn of it until a session opened again. A refine session and a survey render only files drift has just read, so only a pull checks.

### 376. A Salesforce catalog groups its field queries by the fields described {#decision-376}

**Decided:** To find the fields field-level security hides, the Salesforce catalog asks `FieldDefinition` about groups of objects. A group holds at most 100 objects and at most 1,000 described fields, or a single wider object. Salesforce answers in one batch of 2,000 rows or refuses with `EXCEEDED_ID_LIMIT`. When it refuses a group, the adapter halves the group and asks again. When it refuses a single object, the catalog fails.

`EntityDefinition` has the same limit. A query of it names at most 100 objects and gets one row for each, so it always fits. `FieldPermissions` is queried through the REST API, which pages.

**Why:** Groups of 100 objects, whatever their width, made `lock` and `survey` fail once the chosen objects had over 2,000 fields. One object per query is simpler, but the catalog of a whole org would then need a hundred or more extra requests each time it is read. The descriptions leave out hidden and internal fields, so a group can define more fields than its descriptions say. Half the batch is kept for those, and halving covers an org where that isn't enough.

### 377. The Salesforce adapter reads `TRUE` and `FALSE` as every record and none {#decision-377}

**Decided:** A seed or `when` that is exactly `TRUE` or `FALSE`, in any case and ignoring the space around it, means every record or no record to the Salesforce adapter. The adapter works these out before it writes a query, also where they are combined with value sets and other conditions. An object that comes to no records is never queried. Anything longer, such as `TRUE AND Name != null`, goes to Salesforce as the spec wrote it.

When Salesforce refuses a query, the adapter asks for each seed and `when` in it alone, and the error names the object, the setting and the error code of each one refused. Only the codes that say a query is malformed (`MALFORMED_QUERY`, `INVALID_FIELD`, `INVALID_QUERY_FILTER_OPERATOR`) blame a setting. Any other code, such as an expired session or a spent API allowance, is about the request, so the original error stands. The core gives each predicate its setting's name (`Predicate.setting`), so any adapter can do this.

**Why:** The survey seeds every size with `TRUE` and `FALSE`, which SOQL refuses as a condition, so no spec it wrote for Salesforce could be built. Having the core write another seed per engine would make the survey, the refine session and hand-written specs each need to know the engine. These two words already mean every row and no row wherever the documentation shows them. Salesforce's refusal doesn't say which setting is wrong, and its message quotes the query around the error, which can hold real values. The Bulk API accepts a query with an unknown field and then fails the job without a code, so asking through the REST API also gives that failure a reason.

### 378. Salesforce text fields have their length as a limit, and a fake date is never cut {#decision-378}

**Decided:** The Salesforce catalog spells a text field's type with the length its description gives, such as `string(8)` or `textarea(32000)`. The adapter's capabilities list that pattern as a limit in UTF-16 code units, so [decision 179](#decision-179) applies to Salesforce as to the SQL engines. Other types, references and Ids among them, keep their plain names. Columns in an image's `objects.json` carry the type as the catalog spells it.

A `date_of_birth` fake, on every engine, takes the layout of the date it replaces when that date is in a text column:

- It keeps the order of year, month and day, the separator and each part's number of digits, so it is as long as the original. Eight digits without separators count, and so does a year alone.
- When day and month could be either way round, the fake's day is at most 12, so it is a date both ways.
- A month or day of `00` stays `00`.
- A value in no such layout gets an ISO date. One that doesn't fit its column fails the run, naming the column and its limit.

**Why:** A target org refuses a record whose text is longer than its field (`STRING_TOO_LONG`), and verify passed such images, since the catalog knew no lengths. A scratch org counts an emoji as two, so four of them fill a field of eight, and five are refused: UTF-16 code units. Putting the length in the type uses the mechanism the SQL adapters have, and shows it in the lock, where a field that gets shorter is a difference worth seeing. It costs one re-lock, since every text field's type differs from a lock written before.

Cutting a date to fit leaves `1957-08-`, which is neither a date nor personal data, so applications fail on it and nothing reports it. Failing the plan for every `date_of_birth` rule on a short column would refuse columns that hold `ddmmyyyy`, where a fake fits well. Following the layout is what fakes do for phone and card numbers already ([decision 150](#decision-150)), and it keeps the column readable by code that expects its layout. Whether the values have a layout depends on the data, so a value without one fails in the transform, as an uncuttable `paths` document does.

Amends [decisions 150](#decision-150) and [179](#decision-179).

### 408. The catalog records the requirements an object uses, and a kept object can't use an excluded one {#decision-408}

**Decided:** A catalog object lists the names of the requirements it cannot exist without (`SourceObject.uses`). The PostgreSQL adapter reads them from `pg_depend`: an object uses an extension when it depends on something the extension owns, such as a function's language, a type it names or a function it calls. The list is part of the catalog's hash only when it is not empty, so a lock written before stays valid.

The plan fails when an object the copies keep uses a requirement that `exclude.requirements` leaves out. The message names the object, the requirement and the `exclude` entry that leaves the object out. An object that needs an excluded table is left out of copies already, so it is not checked.

When `pg_restore` fails, the error gives the archive entry and PostgreSQL's message. The statement `pg_restore` quotes after them is dropped.

Other adapters fill `uses` in when their engine has objects that need an add-on. Until an adapter does, its objects use nothing as far as the plan can tell, and a missing add-on fails at `load`.

**Why:** A source whose only users of PL/Python were monitoring functions could not be copied without it. The plan passed, the build read every table, and `load` failed with three lines from a function's body. The catalog already knew every function, and PostgreSQL already knew which extension each one depends on, so the plan can say so before the snapshot opens. [Decision 409](#decision-409) gives the spec the way to leave such a function out.

A table that uses an excluded extension's type still fails at `load`. A table can't be left out of a copy without excluding it, and the restore error now names it.

Amends [decision 107](#decision-107).

### 409. A spec selects tables, objects, namespaces and requirements one way, by kind {#decision-409}

**Decided:** `exclude`, an image group's `include`, and `objects` are each a mapping from a kind to a list of patterns:

```yaml
exclude:
  namespaces: [audit]
  tables: ["*.dsops_*"]
  functions: [get_load_average]
  requirements: [plpython3u]
```

The kinds are:

| Kind | What a pattern matches |
|---|---|
| `namespaces` | Every table and object in a namespace, such as a schema or a database |
| `tables` | Tables |
| `functions` | Functions, procedures and Oracle packages |
| `views` | Views and materialized views |
| `triggers`, `types`, `sequences`, `events` | Objects of that kind |
| `requirements` | Requirements, by name |

The object kinds are the ones `strict` has ([decision 130](#decision-130)). `exclude` takes every kind. `include` takes all but `requirements`, and `objects` takes the object kinds. `structure_only` stays a list of table patterns, since only a table has rows.

The rules are the same wherever a pattern appears:

- A pattern is a glob, matched from the right like a table's name ([decision 128](#decision-128)). A routine's pattern may end with its argument types.
- A `namespaces` pattern matches the namespace's path from the right, so `audit` is the schema `audit` in any database. It never selects a requirement. The namespace itself stays in a PostgreSQL copy, empty.
- An engine whose tables have no namespaces, such as Redis, Salesforce or a file tree, fails the plan when a spec uses `namespaces`.

**Excluding.** What `exclude` matches is absent from every copy. Strict mode does not compare it, in the source or in the lock.

- A kept table or object that needs an excluded object by an exact edge fails the plan, naming both. An inferred edge warns.
- A kept table that an excluded requirement makes fails the plan, and so does a kept object that uses one ([decision 408](#decision-408)).
- Nothing is excluded because something else was, with two exceptions the plan lists: a view over an excluded table is left out with it, and so is a foreign key into it.
- An `exclude` entry that matches nothing is not an error. The plan records what each entry matched.
- An `objects` entry that matches nothing fails the plan, since the spec says code needs it. An entry may match several objects, and declares each.

`exclude.requirements` takes the place of a source's `omit`. One entry leaves a requirement out of every source that uses it, so sources can't disagree.

**Groups.** A group's `include` places what it matches: `tables` places tables, an object kind places objects, and `namespaces` places both. A spec without `images` has one group whose `include` matches every table and every object.

**Extending.** `exclude`, `include` and `objects` are mappings, so a spec that extends another merges them key by key ([decision 143](#decision-143)). A kind's list replaces the earlier list as a whole, and a kind the later file does not name keeps its list.

**Other inputs.** A Jailer model's `exclude-tables.csv` adds to `exclude.tables`. A spec in an earlier shape fails to load, and the error shows the shape to use.

**How engines leave objects out.** PostgreSQL removes the object's entry from the `pg_restore` listing, with its comment, privileges and a sequence's owner. It finds the entry by OID, which `extract` records. SQL Server and Oracle skip the object's statements. MySQL drops the object after it loads the schema.

**Why:** `exclude` matched only tables, a source's `omit` named requirements, and `objects` named one object per entry as `{kind: name}`. A spec had no way to leave out a function, so a function that needed an excluded extension stopped the build ([decision 408](#decision-408)). Three settings with three shapes also had three sets of rules for what a name matches and what happens when it matches nothing.

Leaving a function out because its extension is excluded was considered and rejected. A function missing from a copy is a difference from production that someone should have chosen. So the plan stops and names it, and the spec says so in its own words, usually with one pattern.

An `exclude` entry that matches nothing passes because sources change under a spec. A team that drops its old tables should not break the build of everyone whose spec excluded them. The same reasoning costs one check: a misspelt requirement in `exclude` now passes, and the build then fails on `requirement_unmet`, which names the requirement.

Bare strings and second names for a kind (`schemas` for `namespaces`) were both left out. With one shape and one name, a spec reads the same way everywhere and an error can show the exact entry to add.

Amends [decisions 9](#decision-9), [107](#decision-107), [129](#decision-129) and [131](#decision-131).

### 420. The refine web view is a React page built on Ant Design {#decision-420}

**Decided:** The refine session's web view is rewritten as React components on Ant Design, in strict TypeScript, with a build step. [The refine web view's design](refine-ui.md) holds the whole design: its words, layout, screens, flows, visual values and build.

- **The design lives in the repository.** That page and its pictures are the record. Nobody needs the drawing file they came from.
- **The page is all that changes.** The API, the spec, the event log and the command line keep their behaviour and their terms. The session only learns to serve font files. The page has plainer words of its own, and the design maps each to the spec's.
- **The security policy stays.** The page still loads only the session's own files, with no inline script or style. Ant Design's styles are extracted to a file when the page is built, and a browser test fails on any style the policy blocks.
- **Vite builds the page into the wheel.** Building the Python package builds the page. The output is not committed. `make check` lints, type-checks and tests it, so developing the page needs Node and npm. Installing Datadouble from a package needs neither.
- **The status and count rules stay plain modules,** with no React in them and their own tests.
- **The assistant panel leaves the page.** `POST /assistant` stays for other clients.

**Why:** The page had grown to about 6,000 lines of hand-written modules, and the redesign replaces almost all of its views. Ant Design supplies the tables, trees, forms and dialogs, with keyboard and screen reader support that would otherwise be written by hand. Components keep each part of the page small enough to change alone.

Hand-written components with the new look were the alternative. They would have kept the page free of npm packages and a build, at the cost of writing and maintaining every control. A nonce in the policy was the fallback for Ant Design's styles. A trial showed it isn't needed.

After a judge pass, every column has a verdict and a suggestion, so the assistant panel had little left to do.

Amends [decision 307](#decision-307).

### 426. Agents read the application's code, and sessions don't {#decision-426}

**Decided:** A refine session no longer adds, scans or lists code bases. A coding agent reads the application's code where it is checked out, and proposes what it finds through the MCP server or the API. [What the application's code says](using/refine.md#code) documents it.

- **A citation needs no registration.** Evidence names a repository, a commit, a path and a line. The session records it and can't check it, and a reviewer can open it.
- **A `relations` choice can hold several parents.** Each has the `when` condition that picks its rows, so one decision holds a whole polymorphic reference. Two proposals on one column would compete, since a subject has one decision a channel. A single parent keeps its old form.
- **Older surveys still open.** `code.*` events and `code_use` facts stay valid in a log and replay as before. A session writes no new ones, and they aren't changes anyone can undo.
- **The skill carries the method.** `datadouble-refine` tells an agent how to find references in code, check them with an inquiry, and say which code it read.

**Why:** The scan read only plain SQL, so it missed what an ORM does, which is most of what an application does. No model read the code. A polymorphic reference is declared in a model class, and the scan could never find one. A coding agent already has the repository, its history and the tools to search it, and the person's leave to read it. The session would need its own clone, its own credentials and a model able to read code, all inside the privacy boundary.

What is lost is a repeatable scan. An agent may miss things, so it says which code it covered, and a person still decides.

Supersedes [decision 221](#decision-221). Amends [decision 220](#decision-220), whose parser now reads only hooks, and the roles of [decision 199](#decision-199).

### 431. The session estimates each table of a size from what the survey counted {#decision-431}

**Decided:** `POST /sizes/estimate` says about how many rows and bytes of each table a size would copy, and why, for rules that are saved or still being typed. The Sizes area shows it as [Largest tables](using/refine.md#largest-tables), and agents have it as `estimate_size`.

- **It asks the source nothing and writes nothing.** It uses the row counts, table sizes and window counts the survey holds, so it can follow each keystroke. **Estimate this size** still counts on the source.
- **It follows a build's rules.** Followed references bring children, every other reference brings parents, and a row that a table's own condition leaves out counts when a reference brings it back. `on_missing`, `follow: all` and `unselected` count too.
- **It never passes off a guess as a count.** Each number is counted, estimated, a guess or unknown. A condition nobody counted is judged by the nearest counted window, or else taken as every row. A column nobody sampled makes a guess too, unless the schema says it can't be null. A table the survey has no size for has no bytes, and the answer names it.
- **Rows that hang from the same row are taken to refer to each other.** An order's items name the order's own customer, so they bring in no more customers. This holds for one reference between two tables only: a message's sender and recipient are two people. A number that rests on it is an estimate, never a count.
- **Dropped rows bring nothing.** The arithmetic starts from no rows and grows, as a build's selection does, so `on_missing: drop` also takes out what the dropped rows would have brought. The answer names the reference that dropped them.
- **What a build refuses is a problem, not a silent choice.** Two spellings of one table, a reference that fits two columns and an extended spec that can't be read are each listed.
- **The arithmetic is a plain function** of tables, references and rules (`datadouble.survey.estimating`), with no survey in it. Comparing two sets of rules is calling it twice.

**Why:** People found out what filled a copy by building it. The total alone, which the survey already gave, doesn't say which table to change. The surprise is usually a table whose condition is `FALSE` and that a reference fills again.

Counting every table on the source was the alternative. It is exact, but it costs a query with joins for each table on each edit, against production. Taking every reference as random was tried in the arithmetic: in a schema whose tables repeat their customer's key, each step brought in strangers, and the estimate grew to the whole database. The rule about rows that hang together prevents that. The cost is an estimate that is too low where rows do refer outside their own tree.

Taking a column of the same name on a parent and its child as the same key was tried as well. It is right for an item's `customer_id` and wrong for a comment's `user_id`, which names somebody other than the post's author. A name can't tell the two apart, so the estimate doesn't use it.

Amends [decision 420](#decision-420), whose page added no endpoint.

### 432. A Claude model can judge through the Claude API {#decision-432}

**Decided:** The models file takes `kind: anthropic`, a judge that calls the Claude API's `POST /v1/messages`. [Choosing the models](using/choosing-models.md#anthropic) documents it.

- **One set of questions.** The prompts, schemas and reading of answers are in one module that both generative judges use, so a verdict means the same from either.
- **Refused or cut off is unreadable.** Neither counts as a verdict of `none`. The survey doesn't fall back to another model by itself, since a verdict records which model gave it.
- **An answer with no verdict in it is unreadable too**, whichever judge gave it, and a progress line counts the columns an answer left out.
- **Checked before any row leaves.** The judge asks the API for the model first, so a wrong key or model id fails with nothing sent.
- **Streamed.** A long answer keeps the connection busy, so no network drops it as idle, and a lost call is noticed in two minutes.
- **The same HTTP client as every model.** It uses the retries, waits and value-free errors the other clients have. Anthropic's SDK would add a dependency, and a second set of retries, to the process that reads production.

**Why:** An organization whose agreements cover the Claude API had to run a translating proxy to use it. The `openai` client can't call it directly, since current Claude models refuse the `temperature` it sends.

Amends [decision 181](#decision-181), and [decision 307](#decision-307): an `anthropic` judge plans too.

### 427. The judge says what a column is for before it names its kind {#decision-427}

**Decided:** A generative judge describes the table, then says of each column what it holds, who writes it and who can read it, and only then gives a kind. [The kinds](using/ai-assisted-survey.md#kinds) tell prose apart by those answers.

- **New kinds.** `public_text` and `generated` clear a column as `none` does. `user_text` and `unclear` ask a person, and suggest no rule unless detectors matched values or the judge is sure of a JSON path inside. `free_text` now means private prose with personal data in it.
- **The new kinds that clear must be earned.** `public_text` counts only when the same answer says the organization writes the text and anyone can open it, and `generated` only when it says software writes the values. Both need every call to agree and be sure. Otherwise they become `unclear`. Text about particular people, and a slug or file name built from a person's name, is neither.
- **Calls that disagree settle on the costliest kind to miss:** personal, then `unclear`, `user_text`, `location`, and the kinds that clear a column.
- **An empty column isn't judged,** and gets no rule. One whose name suggests personal data is asked about, since it may be filled in later. A column counts as empty only when the sample was the whole table or a second sample looked for values and found none.
- **Every verdict is recorded,** those that clear a column too, so a person can read why.
- **A detector that disagrees with a sure judge raises a question,** not a rule.
- **The judge sees counts:** rows read, empty values, different values and a typical length.
- **A driver can say how the application uses a column** (`usage` on a `verdict` inquiry). It is recorded, the verdict says one was given, and the judge is told it can't make personal data in the rows harmless.
- **`dev/judging/measure.py` measures a judge** on invented tables: personal columns it missed, and rules it would propose for nothing. Run it before and after changing the prompt.

**Why:** Every kind of prose became `free_text`, so a published disclaimer got the same rule as a support note, and so did a column with no values. People had to check every suggestion, which is the work the judge should save.

Amends [decision 185](#decision-185).

### 430. Long text can be shortened, and shortening is never anonymization {#decision-430}

**Decided:** A `shorten` rule keeps the first `characters` characters of a text column. The survey suggests it for tables that look like logs. [Shortening long text](anonymization.md#shorten) and [logs and long text](using/survey.md#logs) document both.

- **It isn't privacy.** The text it keeps is real. Strict mode, verify's scan, the survey's findings, **Accept all**, the page's counts and a build's manifest treat a shortened column as one with no rule. Code asks whether a rule anonymizes, never whether a column has one.
- **Text that needs both** takes `scrub` with `shorten` beside it, in one rule. The whole text is scrubbed first: cutting first could leave half an email, which no pattern finds. No other strategy takes a cut, since what they write is short already.
- **It runs in `transform`, in the engine.** Fetching every distinct value of a huge column into the Datadouble process, only to cut it, would cost more than anything else in the stage. Each SQL engine and MongoDB cuts in the update it already runs. Elasticsearch and OpenSearch cut documents as they stream, Redis cuts values it has read already, and Salesforce's working copy cuts in SQLite. Files take no column rules.
- **`extract` still reads the whole text.** Cutting in its `SELECT` would save that, but `scrub`, `expression` rules, hooks and references to the text need the whole value, and a changed rule would mean extracting again. Fewer rows save more: a size that seeds recent rows, or `structure_only`.
- **Characters, not bytes,** and never part of one, on every engine. A character is a Unicode code point, which every engine can count. What a reader sees as one can be several, and a cut can separate them.
- **Refused** on JSON columns and paths, on columns in a unique index, on keys and on generated columns. Also on the members of a Redis `set` or `zset`, where two cut to the same text would become one.
- **The cut comes last on its table.** An `expression` whose `where` looks for something past the cut would otherwise miss the row and leave its real values. Engines whose rules see what earlier ones wrote cut in a second step, only on a table that has both a cut and an `expression`. The others read the original values in one `UPDATE`.
- **A cut beside `scrub` splits nothing the scan would find.** Twelve digits of a card number are still personal and look like nothing. So it ends before a finding of any kind, and one that stays whole still fails `verify`.
- **A cut never outranks privacy in a survey.** A `shorten` that came from a spec or a batch says how much text to keep, not that the text is safe, so a policy that anonymizes decides over it, and carries it into a `scrub`. A path's rule, proposal or uncleared verdict goes before a cut on its column.
- **The survey needs several signs.** Long text fills the table and is worth at least 100 MB, and two of these agree: the name, an indexed time column, no table that refers to it, and the judge. The judge answers in the call it already makes, and its "no" stops the suggestion.
- **The survey proposes 500 characters and never accepts it.** That is an error and its first frames, and as much as a judge reads of a value. Losing text is a choice for the people who use the copy.
- **A `log` fact holds the evidence:** names, counts, and lengths rounded to two digits.
<<<<<<< HEAD
- **A size's estimate counts the cut.** It takes off what the `log` fact says a cut saves, and never more than the real saving: a shorter cut counts as the measured one, and a longer one by what it takes off the average value. A shortened column whose saving the survey can't tell counts at full length, and the estimate names it, since a size that looks too large is safer than one that looks too small.
=======
>>>>>>> follow-references

**Why:** Logs often take most of a copy's space for text few people read. An `expression` could cut it, in each engine's own SQL, but an `expression` counts as anonymization, so a column cut that way looked safe while it held real text.

Amends [decision 181](#decision-181) and [decision 185](#decision-185).

### 428. An agent may read real rows, where the operator and an owner allow it {#decision-428}

**Decided:** A refine session can send real rows to an agent, for an organization that counts the agent's model as inside its boundary. It is off by default. The session enforces two controls: whoever runs it starts it with `--allow-agent-rows`, and an owner grants one agent some tables until a time. The agent's client is also meant to ask the person using it. The [refine session](using/refine.md#agent-rows) page documents it.

- **The client's approval is a report, not a control.** `refine mcp` asks the person through MCP's elicitation, one question at a time, and a yes holds until they answer no or the server stops. A client that can't ask needs `--allow-rows`, which the person sets when starting the server. The question holds none of the model's words. This binds only an agent that can't use the session's token itself. An agent that can read the token, or start programs, can call `POST /rows` directly and report whatever it likes. So the log's field is `client_reported`, and nothing says that a person approved.
- **A grant ends within 7 days, or when the session is closed.** It is an `agent.granted` event with `rows_until`, listed and revoked like any other. Replaying a log caps the time at 7 days from the grant and ends it at the next `session.closed`. A restart without a close keeps it. A session without the option refuses it.
- **A separate endpoint and tool,** `POST /rows` and `read_rows`. Inquiries and synthetic previews still never return a value, so an agent can't get one by mistake.
- **Some values are withheld whatever anyone grants:** binary columns, columns whose name, or a key inside whose values, is on a [list](using/refine.md#agent-rows-withheld) of names for credentials, payment details and national IDs, columns with such a verdict, and single values that look like a card or social security number. This is a backstop, not a guarantee: a secret under a name the list doesn't know is sent.
- **Every read is recorded before it is answered,** as `rows.read`, with columns and counts and no value.
- **The session refuses an agent's text that quotes a value directly.** It remembers in memory what it sent: emails, long numbers and codes, full names, runs of five words, and whole values of personal columns. It checks what the agent submits, the name of a new subject included, and not what the session writes itself, such as an inquiry's answer. Common words, dates, short categories and names from the catalog pass, since refusing them would stop ordinary work. It doesn't catch a paraphrase, and the page lists its other gaps.

**Why:** Judging what a column is for sometimes takes its values and the application's code together, and only the agent has the code. Pointing it at production directly would give it everything, with no record. Datadouble can't tell where a client's model runs, or who answered for it, so the rule rests on the two people the session can hold to their word: one who runs it and one who owns the survey. Asking an owner to confirm each read would add no information the grant lacks. The survey is committed and shared, which is why the check on quotes is worth having although it catches only direct ones.

Amends [decision 181](#decision-181) and [decision 240](#decision-240).

### 429. Every refine session looks for undeclared references, and follows down only what belongs {#decision-429}

**Decided:** The judge pass looks for undeclared references in every table the survey keeps, however the session started. It proposes [references and then sizes](using/refine.md#finding-references), each with a reason, and accepts none.

- **A name first, then the values.** A name suggests a parent, or the judge does, and sampled values confirm it. Values alone suggest nothing, since keys that count up from 1 match each other in any two tables.
- **The type column's values name the parents** of a polymorphic pair. The pass reads the different values, and each proposal's `when` quotes only those that are a class or table name from end to end. A module in front, such as `Shop::`, counts only when the schema or database is called that, web frameworks use it (`App\Models`), or two different tables are named with it. When a type names a table and can't be quoted, the session asks which tables the column refers to, since a reference without a condition would point rows of other types at the wrong table. Two rows with one value prove nothing, since a person can have two rows. Any other value is counted and never written, since a type column can hold anything.
- **Four ties.** A child row is `part` of its parent, a `record` about it, a `mention` of it, or `none`. The judge says which from names, types and counts, and sees no value. Without its word, only plain names settle one, in `datadouble survey` too. A reference accepted later, even during the first run, is weighed before the tables are ranked. The pass doesn't measure it again, since new counts would mark the decisions that rest on the old ones as stale.
- **Sizes follow down only parts.** Following a log down brings in most of the database. A mention that can be null is cleared where the copy lacks the row, since bringing the row in would bring back the people a smaller size left out.
- **The judge can doubt the survey, not a person.** It never overrules a reference the schema declares, or one that a person, their spec or policy, or an agent allowed to decide accepted, even if it said otherwise first. It can call one that only `datadouble survey` accepted a coincidence. No size follows that one down, and the session asks the owner.
- **What an agent found in the code outranks a name.** The judge reads an agent's proposal as evidence, and the pass never proposes over it.
- **Rankings wait for quiet.** The pass ranks tables again 20 seconds after the last change, so a person who accepts ten references doesn't get ten sets of sizes. They wait five minutes at most, then go by what is decided and are replaced later. A column that needs judging goes first. It replaces only proposals of its own that nobody decided.
- **Each setting shows its effect.** An estimate can say what each reference adds or saves, by estimating the size with that one setting the other way.
- **A size owns its fallbacks** (`on_missing`), as it owns the edges it follows. They render as `subset.edges`, and drift reads them back. An empty one says there are none, and a size without the field leaves the file's alone. The same goes for `follow`.

**Why:** Applications often keep their references in code. Without them, a size either copies whole tables or misses rows that belong, and a session started from specs proposed no sizes at all. Following every reference down is no better: one audit log refers to everything.

A proposal says when some values name a row that is gone, and leaves what to do to a person. Clearing them in every size was considered. A size that clears a reference no longer brings in the rows it names, so a size that starts from orders would lose its customers.

Showing the judge sampled keys was considered. They say nothing that the count of matches doesn't, and they are real values.

Amends [decision 336](#decision-336), whose sizes followed every reference down, and [decision 431](#decision-431), whose estimate gains the effects.

## Open

No questions are open at present.
