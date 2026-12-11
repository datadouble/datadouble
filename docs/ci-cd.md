# CI/CD integration

Most teams will run Datadouble from a CI/CD system they already use, such as
GitHub Actions, GitLab CI, Jenkins or Argo CD. A weekly job builds a new golden
image, another job copies it out of production, and other jobs hand copies to
developers and test pipelines. Datadouble writes those jobs for each supported
system from the spec, and tests every integration as thoroughly as an engine
adapter, because a mistake in one can leak personal data.

The design follows from the **privacy boundary**. Real personal data must
stay on the machines and services your organization lets it reach, but the
copies Datadouble makes are used everywhere else.
This page explains that boundary first, then the design built around it, in
this order:

1. [The privacy boundary](#the-privacy-boundary): what may cross it, and
   why that decides how the work is split.
2. [Jobs](#jobs): the units of work a CI/CD system runs, and which side of the
   boundary each one runs on.
3. [Images, generations and channels](#images-generations-and-channels): how
   an image is named and found, which every later job relies on.
4. [The production side](#the-production-side): building an image, promoting
   it across the boundary, and re-locking the catalog.
5. [The non-production side](#the-non-production-side): fetching an image and
   making copies of it.
6. [Operations on images and copies](#operations-on-images-and-copies):
   release, prune and activate.
7. [CI/CD adapters](#ci-cd-adapters): how Datadouble writes jobs for each
   system and connects to it while they run.
8. [Where jobs run](#where-jobs-run): the machines jobs run on, and how the
   boundary is enforced there.
9. [Testing](#testing): how every adapter is tested.

For step-by-step instructions, see [CI/CD libraries](using/ci-cd-libraries.md).

## The privacy boundary {#the-privacy-boundary}

Building an image means handling real personal data. Extract copies rows out
of the source, and the working database holds them until they are anonymized.
Both the raw extract artifacts and the working database contain real
personal data.

So Datadouble draws a line around the machines and services that may hold
real personal data, called the **privacy boundary**. Your organization
decides where the line goes ([drawing the boundary](#drawing-the-boundary)).
Datadouble keeps to it:

- Every stage up to and including `promote` runs **inside** the boundary.
- The only thing that ever leaves the boundary is a **golden image**: the
  packaged, anonymized and verified result of a build.
- Machines **outside** the boundary (staging, test and developer environments,
  called non-production here) never hold credentials for source systems,
  production scratch space or production storage.

This page calls the two halves the **production side** and the
**non-production side**. The rule has consequences for almost everything that
follows:

- The work splits into jobs that each run on one side only
  ([jobs](#jobs)).
- One stage, `promote`, is the gate an image passes through to leave
  production ([promote](#promote)).
- The non-production side reads images from a single place, the export
  store, with read-only credentials ([export stores](#export-stores)).
- Each side gets its own generated configuration and its own secrets
  ([generation](#generation)).
- A CI system's own artifact storage never receives data
  ([no data in CI storage](#no-data-in-ci-storage)).
- Production jobs refuse to run on a machine nobody has marked as inside the
  boundary ([where jobs run](#where-jobs-run)).

### Drawing the boundary {#drawing-the-boundary}

The privacy boundary is the set of machines and services your organization
lets real personal data reach. Your privacy and security people decide what
is in it. It is a privacy question, so the line often differs from the edge
of your production network.

The boundary usually holds:

- the production network, where the sources run;
- the CI runners that read the sources, build images and promote them;
- model servers your organization runs, such as a generative model served
  by vLLM;
- hosted model platforms that your data agreements cover, such as an
  enterprise model API or a cloud provider's hosted models (Amazon Bedrock,
  for example).

It usually leaves out:

- developers' laptops;
- shared development and test clusters;
- ordinary SaaS tools, such as chat, ticketing and a CI vendor's hosted
  runners.

Production and the boundary can differ in both directions. A model platform
outside your production network is inside the boundary when a data
agreement puts it there, so a survey may send it sampled rows to judge
([choosing models](using/choosing-models.md#openai)). A production
machine that a vendor operates may sit outside the boundary, if your
organization doesn't let personal data reach that vendor.

Datadouble can't check any of this. `DATADOUBLE_BOUNDARY=inside` on a
machine, and a model's entry in a machine's model list, each record an
operator's decision that the machine or the model is inside the boundary
([where jobs run](#where-jobs-run)). Make that decision with your privacy
and security people, and write down what you decided.

## Jobs {#jobs}

The [architecture](architecture.md) describes Datadouble's work as a pipeline
of stages. For CI/CD, the pipeline runs all the way to the copies people use:

```
plan → extract → load → transform → package → verify → store → promote → fetch → replicate → announce
```

Four more **operations** act on images and copies that already exist:
`claim`, `release`, `prune` and `activate`.

A CI/CD system doesn't run that pipeline in one go. Building an image takes
hours and happens weekly, while checking for a new one is cheap and can happen
every few minutes. So the lifecycle splits into **jobs**. Each job is a fixed
group of stages or operations. It runs in a known place, and is usually
started on its own schedule:

| Job | Stages or operation | Runs in | Typical trigger |
|---|---|---|---|
| **build** | plan → extract → load → transform → package → verify → store | Production | Schedule (for example, weekly) |
| **promote** | promote | Production | After a successful build |
| **fetch** | fetch | Non-production | Schedule (cheap: reads the channel, and downloads only a new image) |
| **provision** | replicate → announce | Non-production | Schedule (pool mode), or a request such as a pull request (on-demand mode) |
| **release** | release | Non-production | Pull request closed, environment stopped, or schedule |
| **prune** | prune | Each environment | Schedule |
| **activate** | activate | Non-production | Manual (rollback) |
| **lock** | lock (re-lock the catalog for review) | Production | Manual, after a schema change |

`replicate` and `announce` are separate stages, because where copies are
announced varies independently of how they are made. They normally run as one
job, `provision`.

## Images, generations and channels {#images-generations-and-channels}

Jobs on the two sides never talk to each other directly. A build in production
stores an image. Later, a fetch job outside production asks whether there is a
newer one. For that to work, every image needs a precise identity, a cheap
way to describe it, and a pointer to the one currently in use.

### Image identity {#image-identity}

An image is identified by five things:

- the spec's name;
- the image group (see [golden images](architecture.md#golden-images));
- the engine;
- the engine's **compatibility line**, explained below;
- a **generation**: a unique ID assigned at build time and shared by every
  image from that build.

Consumers usually choose an image by engine and line, because a copy must be
started by a compatible server.

### Compatibility lines {#compatibility-lines}

The **compatibility line** is the part of the server version that decides
which servers can open a copy. Each engine adapter documents how much of the
version that is (decision 120):

| Engine | Line | Example | Why |
|---|---|---|---|
| PostgreSQL | Major version | `17` | |
| SQL Server | Major version | `16` | Its images are tagged by year (`2022`) |
| Oracle | Major version | `23` | |
| MySQL | Major and minor | `8.4` | 8.0 cannot open what 8.4 wrote |
| MongoDB | Major and minor | `8.0` | |
| Redis | Major and minor | `7.4` | Each minor version writes its own RDB version |
| Elasticsearch, OpenSearch | Major and minor | `8.15` | A snapshot restores only on the same or a later minor |

The line comes from the working server that built the image, which by default
runs the source's exact version. When the source is upgraded within a line,
the next image joins that line. An upgrade to a new line starts a new series
of images, and so does a working `image` of a newer line than the source's: a
MySQL 8.4 source built on an 8.5 image makes `mysql-8.5` images. One image group's images for one engine and
compatibility line, such as `postgres-18`, make up an **image line**. The
image summary (below) also records the exact version, as `server_version`.

To serve a copy, a consumer needs a server of the copy's line that is at least
as new as the copy's `server_version`. The newest release of a line opens what
older releases wrote. In practice:

- Where the vendor publishes a tag for the line, use it: `postgres:17`,
  `mysql:8.4`, `redis:7.4`, `mongo:8.0`.
- Elsewhere, use the newest exact release.
- Oracle is the exception. A pluggable database plugs cleanly only into the
  release update that wrote it, so serve Oracle copies with exactly
  `server_version`.

### Image summaries {#image-summaries}

An image can be many gigabytes, and a job that only wants to know "is there
anything new?" shouldn't have to download it. So every store holds, next to
each image, a small **image summary** of a few kilobytes. It is copied from
the image's full manifest, which travels inside the image, and holds:

- the image's identity;
- its build time;
- its content hashes;
- its verification result and strict-mode levels;
- the exact server version it was built from;
- the users of the accounts its physical copies carry (`package.accounts`);
- its signature reference.

Here is one image group's directory in a store:

```
export-store/shop/billing/
  index.json                    # image lines and generations, for stores that cannot list
  postgres-18/
    20241208T193216Z-18.1/      # one generation
      physical.tar.gz           # one archive per format, possibly many GB
      logical.tar.gz
      verify.json               # the full verification report
      sigstore.json             # the signature bundle
      summary.json              # the image summary, written last
    channels/latest.json        # points at generation 0193a7c21b4e9f30
```

Each generation has a directory of its own, named so people can read it: the
time its build started, in UTC to the second, then a dash and the exact
server version that built it. The time comes from the generation's ID, whose
first 12 hex digits are the build's start in milliseconds since 1970, so
`0193a7c21b4e9f30` started at 19:32:16 on 8 December 2024. Characters a store
key can't hold, anything but letters, digits, `.`, `_` and `-`, become `_`.
Two generations of one line get the same name only if their builds started
in the same second on the same server version. Then the later one adds a dash
and the last four hex digits of its ID, such as `20241208T193216Z-18.1-9f30`,
and in the unlikely case that is taken too, a dash and its whole ID. The
build chooses the name when it packages the image, from the generations
already in the spec's stores, and the summary records it, so the name never
changes as the image is promoted, fetched or pruned. `store` checks again
just before writing, and fails without writing anything if another
generation's summary has appeared in that directory meanwhile, as when a
build on another machine started in the same second. A resumed generation
that is already stored is refused if its working server now reports a
different version, since it would need a second directory; start a new
generation instead. A summary that can't be read, such as one an older
version of Datadouble wrote, is skipped with a warning.

The generation ID is still the image's identity. The summary, the channels,
the index, copies and the labels on persistent volumes name it, and
`promote --generation` and `activate` accept either the ID or the
directory's name. With `files`, give the database line's directory (or the
ID): it names the generation on both lines, and a generation missing from
either line is refused. The `index.json` file is explained under
[export stores](#the-index).

#### Naming generations your own way {#layout}

The default names say when and on what a generation was built, but not which
spec or group it belongs to. That is fine inside a store, where the path
says the rest. It is less fine once someone downloads `logical.tar.gz` for
two specs and finds two files of the same name. The spec's `layout` section
names each generation's directory and files from two templates:

```yaml
layout:
  directory: "%{spec}-%{time}-%{version}"
  file: "%{directory}-%{file}"
```

With that layout, spec `shop-qa` stores the logical archive of its
`omnibus` group, built on MySQL 8.4.11, at

```
shop-qa/omnibus/mysql-8.4/shop-qa-20261205T190134Z-8.4.11/shop-qa-20261205T190134Z-8.4.11-logical.tar.gz
```

beside `shop-qa-20261205T190134Z-8.4.11-summary.json` and the rest.

The templates take these variables:

| Variable | Value |
|---|---|
| `%{spec}` | the spec's name |
| `%{group}` | the image group, such as `omnibus` |
| `%{engine}` | the engine, such as `mysql` |
| `%{line}` | the image line's version, such as `8.4` |
| `%{version}` | the exact server version that built the image, such as `8.4.11` |
| `%{time}` | the build's start time in UTC, such as `20261205T190134Z` |
| `%{id}` | the generation ID |
| `%{directory}` | the directory's final name, in `file` only |
| `%{file}` | the fixed part of each file's name, at the end of `file` only |

`directory` defaults to `%{time}-%{version}` and `file` to `%{file}`, which
give the names described above. A few rules keep every name safe and
findable:

- `directory` must use `%{time}` or `%{id}`, so each generation has a
  directory of its own in every store, the export stores and staging
  included.
- `file` must end with `%{file}`, the fixed part: `logical.tar.gz`,
  `physical.tar.gz`, `summary.json`, `verify.json` or `sigstore.json`.
  Everything before it is a prefix that every file of the generation shares.
- Text outside the variables may hold only letters, digits, `.`, `_` and
  `-`. In a variable's value, any other character becomes `_`, as in the
  default names. An unknown variable is a spec error.
- If another generation in the line already has the directory's name, as
  when two builds start in the same second, the name gets the same suffix as
  a default name would: a dash and the ID's last four hex digits, or failing
  that, the whole ID. `%{directory}` in `file` is the name after any suffix.
  `promote` refuses to copy a generation into a directory where an export
  store already holds another one.

Each variable has one value per generation. `%{time}` is the build's start,
taken from the generation ID like the default name's time, never the clock
when a file is written. So the directory and every file in it show the same
time, even though the archives, the report and the summary are written
minutes or hours apart, and copied to the export stores later still.

The build renders both templates once, when it packages the image, and the
summary's identity records the directory and the file prefix (`directory`
and `file_prefix`). Every later step takes the names from that record:
`store`, `promote` when it copies the files to the export stores, `fetch`,
`prune`, signature checks and the index. None of them reads the spec's
`layout`. So a spec whose layout changes keeps reading, promoting and
pruning the generations it named before, and one image line can hold
generations named both ways. Staging keeps each generation in a directory of
the same name, but its files keep their fixed names, `summary.json` and the
unpacked `image/`.

### Channels {#channels}

Images are addressed through **channels**: named, movable pointers such as
`latest`. A channel points at the current generation.

- `promote` advances a channel in the export store.
- `fetch` advances a channel in the non-production staging directory.

Test pipelines use their own channel, or their own store. That way,
experimenting with a spec never replaces the image that live copies are made
from.

## The production side {#the-production-side}

Three jobs run inside the boundary: `build` makes an image, `promote` lets it
out, and `lock` re-locks the catalog when the source's schema changes.

### build {#build}

`build` runs the stages from `plan` to `store`. Two details matter for CI/CD.

First, `verify` runs after `package`, against a scratch restore of the
packaged image. So verification covers the artifact that actually ships,
including whether it restores at all. Its checks include:

- referential integrity;
- row counts;
- PII (personally identifiable information) scans;
- SQL assertions the user supplies.

Second, a spec may declare SQL **hooks**:

- `before_load`, for server settings and extensions;
- `after_transform`, for seed data developers need, such as test accounts.

Hooks run before `verify`, so their effects are verified too. See
[anonymization](anonymization.md#hooks).

While it runs, `build` writes [progress lines](architecture.md#progress) to
standard error: each stage starting and finishing, each table, and a
heartbeat after a minute without other news. They appear in the job's log as
the run goes, so an operator can tell a slow stage from a stuck one without
logging in to the runner.

A run ends in one of three **outcomes**:

| Outcome | Meaning | Example |
|---|---|---|
| success | Image built and verified | |
| warning | Image built and verified, with something an operator should fix | A `files.paths_from` value that matched no pattern, so its file was not copied |
| failure | No image stored | Any verification failure, any strict-mode violation |

Anything that could put real personal data into a copy is always a failure,
never a warning. CI/CD adapters map warnings to each system's own state, as
[runtime bridging](#runtime-bridging) describes.

### Signing and trust {#signing-and-trust}

The last stage of `build`, `store`, writes the image to the build's store.
Before `promote` lets that image out of production, it has to know the image
came from the build. Anything else holding the store's credentials could have
written there too: a test job, a command someone ran by hand, or an attacker.
The export store has the same problem on the other side of the boundary,
where `fetch` reads it. So `store` signs each image, and `promote` and `fetch`
each check the signature before they act on an image
([decision 33](decisions.md#decision-33),
[decision 58](decisions.md#decision-58)).

Two spec sections work as a pair:

- `signing` tells `store` how to sign. Only `build` reads it.
- `trust` tells `promote` and `fetch` which signatures to accept. Jobs on both
  sides read it, and neither stage runs without it.

Both use [cosign](https://docs.sigstore.dev/cosign/), which ships in
Datadouble's container image. Outside the image, Datadouble runs the `cosign`
on `PATH`, or the one `DATADOUBLE_COSIGN` names.

#### What is signed {#what-is-signed}

An image can be many gigabytes, so `store` signs the image summary instead of
the archives. The summary names each archive's SHA-256, so a signature over
the summary covers the image's contents. `store` signs the summary without its
`signature` field, then stores:

- the signature, as a Sigstore bundle beside the summary
  (`sigstore.json` in the generation's directory, shown under
  [image summaries](#image-summaries));
- the summary, with `signature` set to the bundle's key.

`promote` copies the bundle to the export stores with the image, so `fetch`
can check it again outside production. A spec without `signing` stores
unsigned images, which `promote` refuses. If signing fails, for example
because of a wrong key password, `store` fails with the error
`signature_failed` and writes nothing for that image.

#### Key pair or keyless {#key-pair-or-keyless}

cosign signs in one of two ways, and `signing.cosign` takes exactly one of
them: `key` or `keyless: true`.

With a **key pair**, you create the keys once with
`cosign generate-key-pair`. It asks for a password and writes two files:
`cosign.key`, the private key encrypted with that password, and `cosign.pub`,
the public key. `signing.cosign.key` gives the private key as a secret
reference, `{env: NAME}` or `{file: PATH}` (see
[SecretRef](using/spec-reference.md#secretref)). An environment variable
holds the key's contents. Datadouble hands cosign the reference, not the key,
so it never reads key material itself. cosign reads the password from
`COSIGN_PASSWORD`. Generated `build` jobs get `COSIGN_PASSWORD` whenever the
spec signs with a key ([generation](#generation)), so store it in the CI
system as a secret of that name, next to the private key.

**Keyless** signing has no key to keep. cosign asks the CI system for an
OpenID Connect (OIDC) identity token, trades it with Sigstore's certificate
authority for a short-lived certificate that names the job, and signs with
that. On GitHub Actions, the generated `build` workflow gets the
`id-token: write` permission, and the action passes the token into
Datadouble's container. On GitLab, the generated `build` job requests an ID
token for Sigstore (`id_tokens:` with `aud: sigstore`) as
`SIGSTORE_ID_TOKEN`, and passes it into Datadouble's container, where cosign
reads it. The public Sigstore instance accepts tokens from GitLab.com but not
from a self-managed GitLab, so keyless signing on GitLab means GitLab.com.
Jenkins and Argo CD jobs get no token, so `ci init` refuses a keyless `build`
job for them. Use a key pair there.

The two ways also differ in what they need from the network. By default,
cosign records every signature in Sigstore's public **transparency log**, and
`trust` requires the entry. The log is public: an entry holds the summary's
hash and the signature, and for keyless signing the certificate, which names
the repository and workflow that signed. Keyless signing always needs
Sigstore's public services. A key pair works without them if you set
`transparency_log: false` in both `signing.cosign` and `trust.cosign`.

So choose keyless when the build runs on GitHub Actions or GitLab.com and
can reach Sigstore. Choose a key pair on every other system, and for a
production network that can't reach the internet.

#### Trusting signatures {#trusting-signatures}

`trust.cosign` has to describe the same signer that `signing.cosign` sets up:

| `signing.cosign` | `trust.cosign` |
|---|---|
| `key`: the private key | `public_key`: the matching public key, as a secret reference |
| `keyless: true` | `identity` and `issuer`: the build's certificate identity and the issuer of its token |
| `transparency_log: false` | `transparency_log: false` |

Here is a key pair, with both keys in environment variables:

```yaml
signing:
  cosign:
    key:
      env: COSIGN_PRIVATE_KEY
trust:
  cosign:
    public_key:
      env: COSIGN_PUBLIC_KEY
```

The production CI system needs three secrets: `COSIGN_PRIVATE_KEY` and
`COSIGN_PASSWORD` for `build`, and `COSIGN_PUBLIC_KEY` for `promote`. The
non-production CI system needs only `COSIGN_PUBLIC_KEY`, for `fetch`. Each
job gets only the secrets named in the sections it reads, so the private key
and its password never leave production.

For keyless signing on GitHub Actions, `identity` is the URL of the workflow
that signed, with the branch or tag it ran from. Datadouble writes the
`build` workflow as `.github/workflows/datadouble-<spec>-build.yml`, so a spec
named `shop`, in a repository `example-org/data-pipelines`, built from
`main`, looks like this:

```yaml
signing:
  cosign:
    keyless: true
trust:
  cosign:
    identity: https://github.com/example-org/data-pipelines/.github/workflows/datadouble-shop-build.yml@refs/heads/main
    issuer: https://token.actions.githubusercontent.com
```

On GitLab.com, `identity` names the project's CI configuration file and the
branch the build ran from, since the generated jobs are included from
`.gitlab-ci.yml`, and `issuer` is GitLab.com. For a project
`example-org/data-pipelines` whose pipeline schedule runs on `main`:

```yaml
trust:
  cosign:
    identity: https://gitlab.com/example-org/data-pipelines//.gitlab-ci.yml@refs/heads/main
    issuer: https://gitlab.com
```

cosign matches `identity` and `issuer` exactly. An image built by the same
workflow on another branch doesn't match, and is refused. The
[spec reference](using/spec-reference.md#cosignsigning) lists every field of
`signing` and [`trust`](using/spec-reference.md#cosigntrust).

#### Unsigned and untrusted images {#unsigned-and-untrusted-images}

`promote` and `fetch` refuse to start when the spec has no `trust` section.
Otherwise, they read each image's summary and refuse the image if:

- the summary has no `signature`: "the image is not signed". This is what a
  build without `signing` produces;
- the bundle the summary names isn't in the store: "its signature ... is
  missing";
- cosign doesn't accept the bundle: "checking the image signature failed",
  followed by cosign's last line of error output. A different key or
  identity, a summary changed after signing, or a missing transparency log
  entry that `trust` requires all end here.

`promote` checks every image before copying any. A signature problem is one
more reason it refuses an image, alongside the others under
[promote](#promote). If any image is refused, `promote` copies nothing,
advances no channel, and fails with `promote_refused`. The response lists
each problem, prefixed by the image line and generation.

`fetch` checks the signature before it downloads anything. A refused image
fails `fetch` with `staging_failed`, and the staging channel keeps pointing
at the generation already staged, so copies are still made from it. `fetch`
works through image groups in turn, so groups ahead of the refused one may
already have been fetched.

No setting lets an unsigned image through.

#### Verifying Datadouble's image {#verifying-datadoubles-image}

Your jobs run Datadouble's own container image, which is signed the same way.
Each release's workflow signs the image without a key and attaches two
attestations: SLSA build provenance and an SPDX software bill of materials
(SBOM). To check a release before you use it, for example `v0.0.2`:

```sh
cosign verify ghcr.io/datadouble/datadouble:v0.0.2 \
  --certificate-identity https://github.com/datadouble/datadouble/.github/workflows/release.yml@refs/tags/v0.0.2 \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
gh attestation verify oci://ghcr.io/datadouble/datadouble:v0.0.2 \
  --repo datadouble/datadouble
```

cosign resolves the tag to a digest and checks the signature on that digest.
To pin exactly what you checked, use the digest it prints
(`ghcr.io/datadouble/datadouble@sha256:...`) in place of the tag.
`gh attestation verify` checks the build provenance by default. Add
`--predicate-type https://spdx.dev/Document/v2.3` to check the SBOM
instead.

The exact `--certificate-identity` accepts only the release workflow at that
tag. Pull requests also publish images to `ghcr.io/datadouble/datadouble`,
signed by a different workflow. Their verification instructions use
`--certificate-identity-regexp '^https://github.com/datadouble/datadouble/'`,
which accepts any workflow in the repository.

### promote: the gate {#promote}

`promote` is the only way out of production. It runs on the production side
and copies an image into an **export store**, the only storage the
non-production side can read.

It checks every image before copying any, and refuses an image unless it
has all of these:

- a passing `verify` report: at least one check run, and none failed;
- strict-mode levels, for every kind, at least as strict as `promote.strict`
  requires (by default `data: columns`, and `warn` for each kind of object);
- a signature that the spec's `trust` settings accept
  ([signing and trust](#signing-and-trust));
- content hashes that match the stored artifacts.

On the other side, `fetch` pulls from the export store with read-only
credentials for that store alone.

That is a pull model. A push-based variant, where production writes directly
into non-production storage, is a choice of storage adapter. The gate is
the same either way.

### Export stores {#export-stores}

An export store can be any store adapter:

- a directory (`filesystem`);
- a bucket (`s3`);
- for `fetch` only, a web server (`http`).

#### The http store {#the-http-store}

The `http` store suits a production side that already publishes files through
a web server. The non-production side can reach that server over HTTPS, but
can neither mount its storage nor call an S3 API on it.

The `http` store is read-only. `promote` writes with the filesystem or S3
store into the directory the server serves, and `fetch` reads through the
server. Any write through the `http` store fails, naming the store. It
authenticates with basic auth or a bearer token, given as secret references,
and can take its own CA bundle. See the
[adapter's README](https://github.com/datadouble/datadouble/tree/main/adapters/http).

#### File modes in a filesystem store {#file-modes}

When a web server serves a filesystem export store, the server's user must be
able to read what `promote` wrote. The filesystem store's settings control
that:

- `path` is the directory.
- `mode` is an octal string such as `"0640"`, the default.

Every file the store writes gets that mode, whatever the umask. The mode is
set before the file is renamed into place. Every directory the store creates
gets the mode plus the search bit wherever the mode has the read bit, so
whoever can read the files can reach them:

| `mode` | Files | New directories |
|---|---|---|
| `"0640"` (default) | `0640` | `0750` |
| `"0644"` | `0644` | `0755` |

Directories that already exist keep their mode. So a web server can read
`promote`'s files in two ways:

- with the default mode, when the server runs in the group of `promote`'s
  user;
- with `"0644"`, as any user.

A mode must be three octal digits, with an optional leading `0`, that let the
owner read and write and nobody else write. Any other mode is refused when the
store's settings are read, with an error naming `mode`.

```yaml
promote:
  to:
    - filesystem:
        path: /srv/exports/datadouble
        mode: "0644"
```

#### The index {#the-index}

`fetch` lists the store to find each image group's engine versions. Web
servers have no standard way to list a directory. So `promote` writes an
**index**, `index.json`, under each `<spec>/<group>/` directory on every export
store. It names the group's image lines and, in each, the generations that
have a summary, by ID, with each one's directory and file prefix.

- `promote` rewrites the index after each image's summary and channel.
- `prune --target export` rewrites it to match what is left, or removes it
  when nothing is left.

A store that cannot list keys reads the index instead. `fetch` takes the line
names from it, reads the channel, which names a generation by ID, and finds
that generation's directory and file prefix in the index to read its
summary. A store that can list keys finds a generation by listing its line
and reading the summaries there, trying first the names that show the
generation's start time or ID, as the default names do. Either way, a summary
counts only where its own identity says it is. So the `http` store needs
nothing specific to one web server, and everything else in the store's
layout is unchanged.

`promote` rebuilds the index by listing each export store. So an S3 export
store needs `s3:ListBucket` for `promote`'s credentials.

### The lock job {#the-lock-job}

Strict mode refuses to plan without a **catalog lock**: a committed record of
the source's tables and columns, which someone has reviewed for personal
data. When the source's schema changes, the lock has to be renewed.
`datadouble lock` does that, but it reads the source, so it can run only
inside the boundary. Where the only machine there is a CI runner, the manual
`lock` job (`ci init --job lock`) re-locks:

- It runs on the production side, on the same `--runner` as `build`. It gets
  only the secrets that the spec's `sources` and `notify` sections name.
- Like `build`, it is refused on a vendor's hosted runner.
- It has no schedule, because someone always means to re-lock.
- It runs `datadouble lock --spec <spec> --output datadouble-lock`. That
  writes two files into the `datadouble-lock` workspace directory and leaves
  the committed lock as it is:
    - the new lock, named after the spec, such as `shop.lock`;
    - `changes.txt`, its changes against the committed lock (the list the CLI
      prints).
- It publishes that directory as the CI system's job artifact: a GitHub
  artifact, a GitLab job artifact, or a Jenkins archived artifact. Kubernetes
  keeps no job artifacts, so on Argo CD the job prints both files to its log.
  Its termination message carries the outputs: `fingerprint`, and, when
  there was a committed lock, `changes`, the number of changes.
- It never commits. A person reviews the changes, checks every new or changed
  column for personal data, and commits the lock. That review is the point of
  strict mode, so no job does it for them.

Publishing the lock as a CI artifact is safe. A lock contains table, column and
key names, engine type names and requirement versions, never values, so it is
consistent with [no data in CI storage](#no-data-in-ci-storage) (decision
123). Type names can carry schema literals, such as a MySQL `enum` column's
labels. Those are part of the schema, and already in the committed lock.

## The non-production side {#the-non-production-side}

Once an image is in the export store, the non-production side takes over. It
holds read-only credentials for the export store and nothing else from
production. Three stages turn an image into copies people can use: `fetch`
brings the image in, `replicate` makes copies, and `announce` tells consumers
where they are.

### fetch {#fetch}

`fetch` pulls an image from the export store into the non-production
**staging directory** (`fetch.staging`), the local directory copies are made
from. It:

1. reads the export store's channel, and skips all the work below when
   the staging directory already holds the generation it points at;
2. reads the image summary and checks the image's signature
   ([signing and trust](#signing-and-trust));
3. downloads the image's archive in the format `fetch.format` names, and
   checks it against the summary's hash;
4. unpacks it into the form `replicate` copies from, for example a
   ready-to-mount data directory, or a logical export's files;
5. advances the staging channel.

A spec with `files` has two image lines per group, the database's and the
files', built in the same generation. They travel together (decision 149).
`fetch` stages a generation on both lines or neither: both export channels
must name the same generation, and it checks both signatures and hashes
before it unpacks either. If the channels differ, a `promote` is probably
still copying, so `fetch` fails and the next run tries again.
`fetch.engine_version` chooses among the database's lines. The files line is
always fetched physical, the only format files images have, even when
`fetch.format` is `logical`.

`fetch.format` defaults to `physical`. For an engine that makes only logical
images, such as Salesforce, it defaults to `logical`. A format the spec names
must be in the image, or `fetch` fails.

Because the first step reads only a few bytes, running `fetch` every few
minutes is cheap.

Two safeguards protect the staging directory:

- `fetch` unpacks an image under a temporary name, holding the image line's
  lock, and renames it when complete. So `replicate` never copies a partial
  image.
- The staging directory keeps the newest `fetch.keep` generations (3 by
  default), so `activate` can move the channel back to a previous
  generation if a new image turns out to be bad.

### replicate {#replicate}

`replicate` makes copies of the staged image. It has two modes, chosen by how
long a copy takes to make:

| Mode | Behavior | Suits |
|---|---|---|
| **pool** | Keep N unclaimed copies of the active generation ready; consumers claim one | Large images, where copying takes longer than a developer will wait |
| **on-demand** | Make N copies for a named requester (a pipeline, merge request or environment); asking again makes none until some are released | Small images, CI test jobs |

Each copy is recorded before it is made, and marked ready when complete. A
copy that never completed is removed the next time `replicate`, `claim` or
`release` works on its image line.

A copy is one of two kinds, and each replicate adapter declares which kind it
produces:

- **Volume:** a data directory the consumer starts its own server on, such as
  a Docker volume, a Kubernetes PersistentVolume or a btrfs subvolume. Without
  extra setup, a server started on a volume has only its local accounts.
  `package.accounts` gives such copies accounts that log in over the network
  (decision 121, see
  [accounts in physical images](architecture.md#accounts-in-physical-images)).
- **Instance:** a running server with an endpoint: a host, port, database, and
  a reference to credentials.

| Replicate adapter | Copies | How consumers take one |
|---|---|---|
| filesystem | A directory, with shared blocks where the filesystem allows | `datadouble claim` |
| btrfs | A subvolume of reflinked files (decision 63) | `datadouble claim` |
| docker-volume | A Docker volume, or a container running the engine's server on one (decision 62) | `datadouble claim` |
| k8s-pv | A directory and a PersistentVolume for it | A bound PersistentVolumeClaim; a released volume is removed and replaced |

With `files`, a copy is the database plus its files. The adapter makes the
files as a volume beside the database's copy, named `<copy id>-files`, even
for an instance copy, since files have no server:

| Replicate adapter | The files' copy |
|---|---|
| filesystem | A sibling directory, `<path>/<copy id>-files` |
| btrfs | A sibling subvolume, `<path>/<copy id>-files` |
| docker-volume | A Docker volume, `datadouble-<copy id>-files` |
| k8s-pv | A directory and a PersistentVolume `datadouble-<copy id>-files`, labelled with the same copy and `engine: files` |

Claiming, pool size and release treat the two as one copy. On Kubernetes
the database's volume decides whether a copy is claimed, so a consumer binds
both volumes and selects each by `datadouble.dev/engine`; a selector on
spec and group alone can bind either one.

In pool mode, consumers outside Kubernetes take a copy with
`datadouble claim --owner NAME` and give it back with
`datadouble release --owner NAME` (decision 60).

### announce {#announce}

A copy is no use until its consumer knows where it is. `announce` tells
consumers where each copy can be reached, either as a volume or as connection
parameters. It never writes data: `replicate` has already made the copy, and
`announce` only records where it is and how to reach it.

- **Volume copies** are announced as a volume that consumers mount and
  start their own server on.
- **Instance copies** are announced as connection parameters: host, port,
  database, and the copy's own credentials.

Every copy is announced with its copy ID and labels: spec, image group,
engine, compatibility line (`engine-version`), generation, build time
(`built-at`), mode (pool or on-demand) and, when it has one, owner.

A copy with files also announces where they are, as its location keys with a
`files_` prefix: `files_path`, `files_volume` or `files_persistent_volume`.
A dotenv file, for example, has `DATADOUBLE_FILES_PATH` beside
`DATADOUBLE_PATH`.

| Announce adapter | Writes | For |
|---|---|---|
| k8s-secret | A Secret per copy, with its location and, for instances, credentials | Instance copies on Kubernetes |
| ci-outputs | Job outputs of the running CI system: `GITHUB_OUTPUT`, a GitLab dotenv report, or a JSON file | On-demand copies in CI |
| vault | A Vault (or OpenBao) KV v2 secret per copy | Any |
| dotenv | A dotenv file, readable only by its owner | Local and simple CI use |

A copy's credentials go only to targets that can keep a secret: `k8s-secret`,
`vault` and `dotenv`. `ci-outputs` announces the endpoint without them,
because job outputs on most systems are not secret.

A `k8s-pv` copy needs no separate announcement. Its PersistentVolume carries
labels under `datadouble.dev/` for the copy's ID (`copy`), spec, group,
engine, engine line (`engine-version`), exact server version
(`server-version`) and generation. That volume is itself the
announcement: consumers match it with a PersistentVolumeClaim selector
(decision 61).

#### Reaching another cluster {#reaching-another-cluster}

`k8s-pv`, `k8s-secret` and the `kubernetes` runtime use `kubectl`. Without
other settings, it reaches the cluster a pod runs in through its service
account, or the cluster of the ambient kubeconfig elsewhere. A job that drives
a different cluster gives each of them two settings:

- `kubeconfig`: a secret reference to the kubeconfig's content
  (`env: NAME`);
- optionally, `context`.

This is never the runner's own kubeconfig file. The job's container sees only
the paths in the spec, and runs as the engine's user, not the runner's. A
`file: /path` reference suits a secret file mounted for the purpose: `ci init`
mounts it into the job, and the engine's user must be able to read it.

The image has no exec credential plugins, so the kubeconfig must carry a token
or a client certificate. As with any secret reference, `ci init` lists the
variable for the jobs whose part of the spec references it, and each system
binds it from its own secret store (decision 124).

## Operations on images and copies {#operations-on-images-and-copies}

Images and copies pile up. Copies outlive the pull requests they were made
for, old generations fill the stores, and sometimes a new image turns out to
be bad. Three operations deal with what already exists. The fourth,
`claim`, is how a consumer takes a pool copy ([replicate](#replicate)), and
has no job of its own.

### release {#release}

`release` destroys copies. Which copies it releases depends on how they were
made:

- **On-demand copies** are released by copy ID or by owner, which is the
  normal teardown path. A scheduled sweep with `--expired` catches copies
  past `replicate.expires_hours` whose teardown never ran.
- **Unclaimed pool copies** are recycled by `replicate`, not `release`.
  When another generation becomes active (a newer one, or an older one
  after `activate`), unclaimed copies of other generations are removed as
  fresh copies replace them, and any left over once the pool is full. So
  the pool never empties. For urgent replacement,
  `replicate --all-at-once` removes them before making new ones.
- **Claimed copies** belong to their consumer until released. On Kubernetes,
  a `k8s-pv` volume is kept (`Retain`) when its PersistentVolumeClaim is
  deleted, and Datadouble removes the released volume the next time
  `replicate`, `claim` or `release` runs for its image line.
- **Incomplete copies** are always removed, by the same three commands.

#### Withdrawing announcements {#withdrawing-announcements}

Every command that removes a copy also withdraws its announcements, so its
credentials don't linger in a Secret or a vault. That is `release`, and also
`replicate`, `claim` and `prune` when they retire copies: a stale pool copy
that a fresh one replaces, a returned or incomplete copy that tidying
removes, and an old engine version's unclaimed pool copies. The place an announcement
went can depend on where it was made. A `k8s-secret` Secret announced from a
laptop goes into the laptop's kubeconfig context's namespace, while a release
sweep may run in a pod in another namespace.

So Datadouble's registry of copies records, for each copy, the targets each
`announce` entry reported. Withdrawing gives each entry back only its own
targets, and the entry withdraws them from where they were actually written
(decision 135). In the example, the sweep looks for the Secret in the
laptop's namespace.

This works only if both of these hold:

- every process that announces or releases with the spec reaches the same
  cluster through that entry;
- the releasing identity may delete Secrets in every namespace a copy was
  announced into.

A copy with nothing recorded is looked for where the entry's settings resolve
now.

Withdrawing tries every target of every entry. Then, if any failed, the
command fails once, naming each announcement left behind for a person to
remove by hand. The copies themselves are already gone at that point.
`replicate` and `claim` withdraw before they announce their own copies, and
they still announce when withdrawing failed. So a stuck target never keeps
fresh copies unannounced, and the command reports the leftovers only after
announcing. `prune` withdraws after it has pruned everything else, and
`--dry-run` withdraws nothing.

A command that fails part way, such as a `claim` that tidies away a returned
copy and then finds no free one, still withdraws the copies it had already
removed. Its error then also names any announcement it left behind.

Entries are told apart by adapter and position: `k8s-secret`, then
`k8s-secret#2` for the second entry of the same adapter. So reordering or
removing entries of the same adapter while copies are live also leaves their
announcements to remove by hand.

### prune {#prune}

`prune` applies retention to images in any store and in the staging
directory, and to old generations in the build's work directory. Its
`--target` says where: `store` (the build's stores), `export` (the export
stores), `staging` or `work`. For each image line it keeps:

- the newest `prune.keep` generations (3 by default; `fetch.keep` in the
  staging directory);
- in stores, anything built within `prune.keep_days` days (7 by default);
- always, whatever any channel points at.

With `prune.keep_older_servers: false`, `prune` also removes each line's
generations that an older server built than built the line's newest
generation, even ones `keep` or `keep_days` would keep. Versions compare by
their numbers, so 8.4.9 is older than 8.4.13. The newest generation by build
time is the reference, not the highest version stored, so a build on a
downgraded server never loses its own newest image. A channel's target still
stays. The setting applies to the stores, the export stores and
`--target staging`; `fetch` trims staging by `fetch.keep` alone. It works
inside each line, so it is separate from `keep_versions`, which chooses
whole lines: a line beyond `keep_versions` keeps only its channels' targets
either way.

`prune` names each generation it removes by its directory, then its ID, so
you can match the line both to the store's listing and to a channel:

```
prune: removed 1843921 bytes
  removed shop-qa/omnibus/mysql-8.4/shop-qa-20261204T190112Z-8.4.11 (01a2426e92579c2b) from s3://exports (1843921 bytes)
```

A generation's files go before its summary, whatever the layout named them,
so a prune that stops part way still finds the generation next time.

Retention also works by compatibility line. Only a group's newest
`prune.keep_versions` lines (2 by default) keep their generations. Older
lines keep only their channels' targets. With `--target staging`, their
unclaimed pool copies are removed too.

With `--target work`, `prune` removes old generations' directories from the
build's work directory, which it is given with `--work`. Every `run` leaves
its generation's directory there, holding each stage's output and the
engines' data directories, so a failed build can be resumed and read. The
spec's newest `prune.keep` generation directories stay, along with any
started within `prune.keep_days` days. A failed generation counts like any
other, so the newest failures stay to be resumed. `prune` removes only
directories it can tell are generations, named by a generation ID and
holding the spec's run record (`run.json`), and leaves anything else alone.
`--work` is refused with any other target.

A generation a run is using is never removed, and two things make sure of
it. The run holds a file lock (`flock`) on `run.lock` in its directory, and
`prune` skips any directory whose lock it cannot take. The run also touches
`heartbeat` in its directory as it starts and every five minutes after, and
`prune` skips any directory whose heartbeat is less than an hour old. The
heartbeat covers volumes whose locks are not shared between machines, such
as NFS mounted with `nolock` or `local_lock`, where a `prune` pod on one
node cannot see a run's lock on another. Mount the work volume with locking
all the same: a run and a `prune` refuse to start where the filesystem has
no lock support at all, and `prune` then removes nothing. A crashed run
keeps its generation for that hour too.

`prune` removes only files. If a run was killed before it stopped its
engine containers or pods, they are still labelled with the generation's
directory, and removing the directory does not stop them. Resuming the
generation stops them; otherwise remove them with the container runtime's
own tools.

A build's files belong to the user it runs as, which for most engines is
the user the engine's image serves as, such as `999:999`. `prune` removes
them as an ordinary user, so it must run as that same user. The generated
jobs all run as the same user, so the production `prune` job can. If
`prune` cannot remove a file, it finishes the rest, then fails, naming the
file and listing the generations it did remove. The next `prune` finishes
what is left.

`prune` supports `--dry-run`, which reports what it would remove and the
space it would recover. A dry run writes nothing, not even a lock file.

### activate {#activate}

`activate` moves the staging channel to a generation someone chooses (with
`files`, both lines' channels, to a generation staged on both). Its main
use is rollback: if a new image turns out to be bad, `activate` points the
channel back at a previous generation that the staging directory still
holds, and new copies come from that generation. Pool copies of other
generations are then recycled as [release](#release) describes.

To find a generation to activate, look in the staging directory. It is laid
out like a store: each staged generation is a directory under its image line,
named as in the stores for its build's start and server version, such as
`shop/billing/postgres-18/20241208T193216Z-18.1/`, holding the unpacked
image and its `summary.json`. The line's `channels/active.json` (named by
`fetch.staging_channel`) lists, by ID, the generations the channel pointed
at before. `activate` takes either the generation's ID or its directory's
name; with `files`, the name is the database line's, since the files line's
directory carries the files layout's version instead. `fetch`'s output names
the directory and ID each line now has, and `activate` given a generation
that is not staged fails and lists the ones that are.

## CI/CD adapters {#ci-cd-adapters}

A **CI/CD adapter** turns the jobs into something a particular CI/CD system
runs. It contains **no pipeline logic**. Like the CLI, it only builds JSON
requests and maps the CI system's conventions onto them. It has three parts:

1. **Distribution:** the system's own packaging, so a pipeline references a
   versioned Datadouble step rather than a shell script.
2. **Generation:** `datadouble ci init` writes pipeline configuration for a
   spec and one or more jobs, ready to commit.
3. **Runtime bridging:** while a job runs, the adapter translates secrets,
   outputs, outcomes, log masking, summaries and concurrency between the CI
   system and Datadouble's JSON interface.

### Generation {#generation}

`datadouble ci init` writes one side of the boundary at a time:

```
datadouble ci init --system github-actions --job build,promote,prune,lock \
    --spec datadouble/shop.yml --runner prod-db --work /srv/datadouble/work
datadouble ci init --system github-actions --job fetch,provision,release,prune,activate \
    --spec datadouble/shop.yml --runner staging
```

The equivalent JSON request for the first command, without `lock`:

```json
{"command": "ci.init", "system": "github-actions", "jobs": ["build", "promote", "prune"],
 "spec": "datadouble/shop.yml", "runner": "prod-db", "work": "/srv/datadouble/work"}
```

The response lists the files written and the environment variables the jobs
read secrets from.

One call writes one side. Mixing production and non-production jobs in one
call fails. `prune` runs on either side, so `prune` on its own needs `--side`.

Each call writes the jobs of one spec. A team that builds several
[sizes](using/spec-sizes.md) of one copy, such as `shop.yml` and
`shop-micro.yml`, runs `ci init` once per spec and side, and gets a set of
jobs for each, `lock` included, since each spec has its own lock. By default
the jobs read the spec from its path in the repository, and the specs it
extends from beside it. On Argo CD, the Application's values carry every one
of those files and the lock. [Where jobs find the
spec](#where-jobs-find-the-spec) covers the other places a job can read them
from.

Datadouble's core, not the adapter, decides what every job runs (decision
100):

- its `datadouble` command lines;
- its triggers, schedules and parameters;
- which secrets it reads;
- which host paths it needs.

The adapter only writes that in its system's form. So the jobs are the same on
every system.

Generated configuration:

- **Pins the Datadouble version:** the native step at that release's tag, and
  the release's image. The release is the running `datadouble`'s version, or
  the one `--release` names. A development version, built from a commit no
  release tag names (such as `0.0.5.dev3+gabc1234`), has no tag to pin, so
  `ci init` refuses it unless `--release` names a release (decision 165).
  The jobs then use that release's published pieces with this checkout's
  generated configuration, so name a release whose pieces match this
  checkout's. GitLab is stricter: its include pins the job template's
  SHA-256, and `ci init` can hash only the installed template. GitLab
  refuses the include if the named release's template differs from it, so
  on GitLab `ci init` writes the jobs but its setup steps say to generate
  them again with that release itself before using them.
- **References secrets by name only.** Each job gets only the secrets named
  in the spec sections it reads, and mounts only the absolute paths on its
  own machine named there ([which settings become
  mounts](#which-settings-become-mounts)):
    - `build` reads `sources`, `files`, `package` (only the password
      references of `package.accounts`), `store`, `signing`, `secrets` and
      `runtime`. It also gets `COSIGN_PASSWORD` for a build signed with a key;
    - `promote` reads `store`, `promote` and `trust`;
    - `lock` reads `sources`;
    - `fetch` reads `fetch` and `trust`;
    - `provision` and `release` read `fetch`, `replicate`, `announce` and
      `runtime`;
    - `activate` reads `fetch`;
    - `prune` reads `store` and `promote` in production, where it also mounts
      the work directory, and `fetch` and `replicate` outside it;
    - every job reads `notify`, and gets each `--env NAME` given, for
      credentials that adapters read from the environment, such as
      `AWS_ACCESS_KEY_ID`.
- **Includes schedules,** in UTC, and job chaining: `promote` after a
  successful `build`, and a pool's `provision` after `fetch`.
- **Includes the system's concurrency controls,** per job. On GitHub,
  on-demand copies also get one per request.
- **Exposes run-time switches as job parameters:** `--dry-run` for `prune`,
  and the generation to `activate`.
- **Passes the CI system's run ID as `--retry-key` to `build`,** so retrying a
  failed run resumes the generation it started (decision 100). Jenkins runs a
  retry as a new build, so its `build` job takes a `RETRY_KEY` parameter:
  give it the failed build's `BUILD_TAG` to resume it.
- **Publishes the `lock` job's new lock and its changes** as the job's
  artifact (see [the lock job](#the-lock-job)). No other job publishes files.
- **Writes the spec's `notify` email** in the system's own form, or lists the
  setup in `instructions` (see [notifications](#notifications)).
- **Makes on-demand copies when a pull or merge request opens,** and releases
  them when it closes. The owner is `pr-<number>` on GitHub and Argo CD, and
  `mr-<iid>` on GitLab. Jenkins shares no request events across
  installations, so there a request's own pipeline starts `provision` and
  `release` with an `OWNER` parameter. On GitHub and GitLab, requests from
  forks never run on the team's runners.

The mode, pool or on-demand, comes from the spec's `replicate` section.

Every production-side call needs an explicit runner, `--runner`. That
includes `build`, `promote` and `lock`, and also `prune --side production` on
its own. GitLab, Jenkins and Argo CD need `--runner` on both sides: runner
tags, agent labels, or the side's namespace. On GitHub, a non-production call
without it runs on any `self-hosted` runner. `build` also needs `--work`, an
absolute work directory, and so does every production job when `notify`
sends recoveries to a webhook (see [recoveries](#recoveries)). Given
`--work`, the production `prune` job also mounts the work directory and
removes old generations from it with `prune --target work`
([prune](#prune)). See [where jobs run](#where-jobs-run).

#### Which settings become mounts {#which-settings-become-mounts}

A job's container sees only the paths `ci init` mounts into it. So `ci init`
looks through the spec sections each job reads and mounts every string that
looks like an absolute path: a store's `path`, `fetch.staging`, a copy
directory, a Unix socket directory, a `file: ...` secret reference.

Some settings look like paths but name something that is not on the job's
machine. `k8s-pv`'s `nfs.path` is the export's path on the NFS server: the
PersistentVolumes point at it, and Datadouble writes the copies through
`path`. Mounting it would be wrong. On a Docker agent the job would refuse to
start when the agent has no such directory, or mount an unrelated one when it
has. On a Kubernetes agent `ci init` would refuse the spec, since the path is
not on the work PVC.

So each adapter declares the settings that name places elsewhere, and `ci
init` never mounts them (decision 140):

| Adapter | Settings left out | What they name |
|---|---|---|
| `k8s-pv` (replicate) | `nfs.path` | the export's path on the NFS server |
| `s3` (store) | `prefix` | a key prefix in the bucket |
| `vault` (announce) | `mount`, `path` | the KV mount and the path inside Vault |
| `redis` (engine) | `connection.patterns` | key patterns on the source |

Of the `files` section, only `connection` is searched for paths. Its `select`
tests, `exclude` names and `paths_from` paths are relative to the tree, and
its `cleanup` commands run inside the cleanup image.

Every other absolute path in a job's sections is mounted. URLs are not paths
(`s3://`, `https://` and `unix://` values never match), and neither is a
plain-text account password or user name. An adapter from outside this
repository declares its own settings the same way, with
`datadouble.settings.remote` on its entry point (see
[adapters](architecture.md#adapters)).

#### Jobs for trying a branch {#manual-jobs}

`ci init --manual` generates the same jobs without what starts them
unasked: every schedule, and every follow-on trigger such as `promote` after
`build` (decision 146). Only a person starts them then, or a request, for
on-demand copies. Everything else stays as it is, so trying the jobs runs
what the real jobs will. Each generated file says why it has no triggers.

That includes the spec's store, work directory, export and outcome records,
which the real jobs use too. A branch's `promote` publishes to the real
export, its `prune` removes real images, and its `build` can run beside the
real one on the same work directory, since no CI system stops two jobs in
different folders or projects from running at once. A branch that must stay
apart needs a spec of its own, extending the real one with its own name and
paths. On Argo CD, `--manual` Applications get their own name,
`datadouble-<spec>-<side>-manual`, so they don't replace the real one.

They are for a branch's jobs, run beside the real ones before the branch
merges. Generated as usual, the branch's schedules would run alongside the
real jobs' until someone removed them. Jenkins applies a Jenkinsfile's
triggers after its first run, even a run by hand.

### Where jobs find the spec {#where-jobs-find-the-spec}

A job needs more than the spec file. It also reads the specs it extends
([spec sizes](using/spec-sizes.md)) and the spec's catalog lock, and all of
them sit in the spec's directory. That directory is the unit a job receives.

By default a job reads the directory from the CI system's own checkout of
the repository the pipeline configuration lives in. Some teams keep the two
apart:

- A platform team generates and installs jobs for several teams from one
  place, while each team keeps its specs and locks in its own repository.
- The same jobs run against a branch for testing, or against a directory
  that isn't committed.
- The job's runner shouldn't hold credentials for the specs' repository at
  all.

`ci init --spec-source` (`spec_source` in the JSON request) says where jobs
find the directory. `--spec` is still a local path: `ci init` reads that
spec to check it and to work out the jobs. The jobs pass `--spec <their spec
directory>/<the spec's file name>`, and Datadouble finds the parents and the
lock beside it by the usual rules, whichever source the directory comes
from.

| Source | The job's spec directory | What the jobs pass |
|---|---|---|
| `checkout` (default) | The CI system's checkout of this repository | `--spec datadouble/shop.yml` |
| `mounted` | A directory already in the job, at an absolute path that someone else manages | `--spec /etc/datadouble-spec/shop.yml` |
| `git` | Another repository, which the job clones into its workspace before Datadouble runs | `--spec .datadouble-spec/datadouble/shop.yml` |

With `checkout`, the spec must be inside the repository root (`--output`),
since the jobs name it by its path from there. The other sources have no
such rule.

#### A mounted directory {#mounted-spec-directory}

```
datadouble ci init --system jenkins --job fetch,provision \
    --spec datadouble/shop.yml --runner staging \
    --spec-source mounted --spec-dir /etc/datadouble-spec
```

The equivalent JSON request:

```json
{"command": "ci.init", "system": "jenkins", "jobs": ["fetch", "provision"],
 "spec": "datadouble/shop.yml", "runner": "staging",
 "spec_source": {"mounted": {"path": "/etc/datadouble-spec"}}}
```

On a Docker agent, the directory is a path on the runner. Every job mounts
it at the same path, like the other host paths it needs ([which settings
become mounts](#which-settings-become-mounts)), so it must exist on the
runner.

On Kubernetes agents (Jenkins with `--agent kubernetes`, and Argo CD) the
directory comes from a ConfigMap that someone else manages, named with
`--spec-config-map` (`config_map`). The job's pod mounts it read-only at the
path, beside the work PVC. The name must be a Kubernetes object name
(lower-case letters, digits, `-` and `.`, at most 253 characters), which
`ci init` checks. Each key of the ConfigMap is a file name: the
spec, the specs it extends and its lock. `ci init` fails when a Kubernetes
agent has no ConfigMap, and when the spec reads a file from a subdirectory,
which a ConfigMap can't hold. Kubernetes limits a ConfigMap to 1 MiB.

On Argo CD, the chart then mounts the named ConfigMap instead of rendering
its own from the values. The Application's values carry only the spec's path
and the ConfigMap's name, so a changed spec or lock needs a new ConfigMap,
not a new Application.

#### A directory in another repository {#git-spec-directory}

```
datadouble ci init --system github-actions --job build,promote \
    --spec datadouble/shop.yml --runner prod-db --work /srv/datadouble/work \
    --spec-source git --spec-repository https://github.com/example/specs.git \
    --spec-ref main --spec-dir datadouble --spec-credential SPECS_TOKEN
```

The equivalent JSON request:

```json
{"command": "ci.init", "system": "github-actions", "jobs": ["build", "promote"],
 "spec": "datadouble/shop.yml", "runner": "prod-db", "work": "/srv/datadouble/work",
 "spec_source": {"git": {"url": "https://github.com/example/specs.git", "ref": "main",
                         "path": "datadouble", "credential": "SPECS_TOKEN"}}}
```

Before Datadouble runs, each job checks out `ref` into `.datadouble-spec` in
its workspace, which every system already mounts. It then reads the spec from
`path` in that clone, the repository's root by default. The CI system clones
with its own tools and its own credential store, so the clone shows in the
job's log as a step of its own, and the Datadouble image holds no git client
and no git credentials.

`ref` is written the same way on every system:

- a branch by its name, such as `main`;
- a tag as `refs/tags/<tag>`, such as `refs/tags/v1.2`, since Jenkins' Git
  plugin doesn't recognize a bare tag name;
- a commit by its full SHA. A short SHA fails on every system.

A ref can't start with `-`.

`credential` names the secret that can read the repository, the way the
system names secrets. `ci init` lists it among the response's
`environment`, with the jobs' other secrets. The URL never holds a
password.

| System | How the job clones | The credential |
|---|---|---|
| GitHub Actions | A second `actions/checkout` step, at the same pinned version as the first, with `repository`, `ref`, `path` and `persist-credentials: false`. A host other than `github.com` sets `github-server-url`. The URL must be `https://<server>/<owner>/<name>` | A repository secret, used as the step's `token` |
| GitLab CI | The generated job's `before_script` fetches the ref with the runner host's `git`, which the shell executor already uses to clone the project. The URL and ref are written into the script, not into variables a pipeline run could override. The job template, pinned by its SHA-256, is unchanged. The URL must be `https` | A masked CI/CD variable. A credential helper reads it from the environment, so it never appears on a command line or in the clone's configuration. The helper answers only for the repository's host. The user name is `oauth2` unless the URL names one, as a deploy token needs |
| Jenkins | A first stage, `spec`, runs `checkout scmGit(...)` inside `dir('.datadouble-spec')`, on Docker and Kubernetes agents alike | A credential ID: Username with password (an access token as the password), or SSH Username with private key for an SSH URL |
| Argo CD | Not supported: `ci init` fails, naming `checkout` and `mounted` | |

GitHub secret names and GitLab variable names are letters, digits and
underscores, not starting with a digit, and `ci init` refuses any other
credential name for those systems. GitHub also reserves names starting with
`GITHUB_`. On GitHub, the URL, ref and path can't hold `${{`, which GitHub
would read as an expression. On every system, the credential can't have the
name of a secret the jobs read from the environment.

On GitLab, a job's `before_script` replaces any `before_script` the project
sets under `default`, so a git source's jobs don't run the project's
default one. On-demand `provision` and `release` run in merge request
pipelines, which see no protected variables, so the response's
`instructions` say to make the credential available there. The jobs' other
variables, such as `DATADOUBLE_ARGUMENTS` and `DATADOUBLE_IMAGE`, can be
overridden by whoever runs a pipeline, from the Run pipeline form, a
schedule or the trigger API. Consider the project setting
`restrict_user_defined_variables`, with a minimum role for overriding
variables, which limits who can do that.

### Supported systems {#supported-systems}

**Tier 1** systems are shipped and tested from the first CI/CD release. Each
one has its own native form:

| System | Native form | Outputs | Secrets | Teardown hook |
|---|---|---|---|---|
| GitHub Actions | A workflow per job, using one action in this repository (`datadouble/datadouble/ci/github-actions`) at the release's tag, which runs the Datadouble image | `$GITHUB_OUTPUT`, `$GITHUB_STEP_SUMMARY` | Repository secrets of the same name; the workflow's identity token for keyless signing | A `pull_request: closed` workflow |
| GitLab CI | An included file of jobs per side, extending a job template that this repository publishes at each release's tag, pinned by its SHA-256 (`include: remote` with `integrity`) | dotenv report artifacts | Masked, protected CI/CD variables; an ID token for Sigstore (`id_tokens:`) for keyless signing | Environments with `on_stop` |
| Jenkins | A declarative Jenkinsfile per job, loading this repository's shared library at the release's tag and calling its one `datadouble` step, on an agent with Docker or, with `--agent kubernetes`, in a pod of the Kubernetes plugin; `activate` takes the generation as a parameter | Step return values, the build's description | Secret text credentials, bound with `withCredentials` | A request's own pipeline starts `release` with its `OWNER`, for example in `post { cleanup }` |
| Argo CD | An Application per side, installing this repository's Helm chart at the release's tag: a CronJob per job, with a following job also running as a later step of its leader's pod; a PreSync hook Job for on-demand provision; a PostDelete hook Job for release. The adapter's README has an ApplicationSet example with the pull-request generator | Kubernetes PersistentVolume or Secret via `k8s-pv` or `k8s-secret`; containers' termination messages | A Kubernetes Secret, `datadouble-<spec>`, with a key per variable | PostDelete hook |

Keyless signing (`signing.cosign.keyless: true`) needs an identity token from
the CI system, which cosign trades for a short-lived signing certificate.
GitHub Actions and GitLab jobs get one: the `build` workflow asks for it with
`id-token: write`, and the GitLab `build` job with an `id_tokens:` entry whose
audience is `sigstore`. Jenkins and Argo CD jobs get none, so `ci init`
refuses to generate a keyless `build` job for them and asks for a key pair
(`signing.cosign.key`) instead (decision 148).

The Kubernetes pieces (container image, Job templates, RBAC) form a shared
base. Argo CD uses it directly, and the Tier 2 Kubernetes systems will build
on it.

**Tier 2** systems come after Tier 1 is stable: Argo Workflows, Tekton, Flux,
Azure Pipelines, CircleCI, Bitbucket Pipelines and Buildkite.

GitLab's CI/CD Catalog needs components to live in a GitLab project, so they
will be published from a GitLab mirror of this repository. Until that project
exists, generated jobs include the job template straight from this repository
(decision 101). Self-managed GitLab users can mirror the file or the project.

Some setup cannot live in a system's configuration. GitLab's pipeline
schedules are one example. `ci init` lists those steps in its response, under
`instructions`. A GitLab schedule names the job it runs in the
`DATADOUBLE_JOB` variable.

### Runtime bridging {#runtime-bridging}

Generation happens each time someone runs `ci init`. Runtime bridging happens
every time a job runs. The core learns which CI system it is running under
from an explicit `--ci <system>`, which the native steps set (`ci` in a JSON
request). It never guesses. The CI/CD adapter then handles four things.

**Secrets.** Secrets reach Datadouble as environment variables, set from the
system's own secrets. The adapter registers every secret value Datadouble
resolves with the system's log masking, where the system has it (GitHub's
`add-mask`). GitLab masks the variables defined as masked, and Jenkins masks
the credentials it binds, so their adapters have nothing to add. Kubernetes
has no log masking at all. On Argo CD, Datadouble keeps secret values out of
the pods' logs itself.

**Outputs and outcomes.** The adapter:

- writes the JSON response's outputs as native job outputs: `outcome`, the
  `generation` a run built, and the `error` code of a failure;
- maps the outcome (success, warning or failure) to the native build state;
- writes the summary the CLI prints wherever the system has a place for one,
  so the system's own notifications report it.

Each system shows a warning in its own way:

| System | A warning appears as |
|---|---|
| GitHub Actions | A passing step with a warning annotation (GitHub Actions has no warning state) |
| GitLab CI | An allowed failure: a distinct exit code that `allow_failure: exit_codes` recognizes |
| Jenkins | An `UNSTABLE` build |
| Argo CD | A succeeding Kubernetes Job that says so in its log |

**Concurrency.** Generated configuration includes the system's concurrency
controls: GitHub `concurrency`, GitLab `resource_group`, Jenkins
`disableConcurrentBuilds`, and a CronJob's `concurrencyPolicy: Forbid` on Argo
CD. Different systems may run jobs for the same spec, so the core also locks
each image line in the staging directory: only one `fetch`, `replicate` or
`release` works on a line at a time. An operation on a group with `files`
holds both its lines' locks. A `run` also locks its generation's work
directory, so two runs never work on the same generation at once
([prune](#prune)).

**Failure.** There is no continue-on-error switch. A failed stage stops the
job.

### Notifications {#notifications}

A failed build is no use if nobody hears about it. A spec's `notify` section
configures notifications for generated jobs that fail, end with a warning,
or succeed after a run that didn't (decisions 125 and 142):

```yaml
notify:
  when: [failure, warning, recovery]   # default: [failure]
  to:
    - webhook:
        url:
          env: ALERTS_WEBHOOK
    - email:
        to: [data-team@example.com]
```

#### Why notify is in the spec {#why-notify-is-in-the-spec}

`notify` lives in the spec, not in `ci init`'s options. `ci init` runs again
whenever the spec, the Datadouble version or the job options change. Its
options are recorded only in the files it writes. So an option left off a
later run would silently drop notifications. The spec already describes an
image's whole life (decision 57), and notifications belong to it.

#### Webhooks {#webhooks}

Datadouble posts webhooks itself, after the command and before the job ends.
So they work the same way on every system, Kubernetes included.

- Generated jobs name themselves with `--ci-job` (`ci.job` in JSON).
- Every job receives the webhook URL's secret, since every job can fail.
- One webhook serves both sides of the boundary, since both read the same
  spec. A `file: ...` reference becomes a path mounted in every job.

The URL is a secret reference, because a webhook's URL usually carries its
credential. Credentials in the URL (`https://user:token@host/...`) are sent
as basic authentication, and only over HTTPS: a URL with credentials and
`http://` is refused.

Posts go through the environment's proxy settings (`HTTPS_PROXY`,
`HTTP_PROXY`, `NO_PROXY`). They verify the server's certificate and host name,
and never follow a redirect.

The body is a JSON POST:

```json
{"spec": "shop", "job": "build", "outcome": "failure", "recovered": false,
 "generation": null, "error": "store_failed",
 "run_url": "https://github.com/example/shop/actions/runs/42",
 "text": "Datadouble shop: build failed (store_failed) - https://github.com/example/shop/actions/runs/42"}
```

- `recovered` is true for a recovery: a success after a run that did not
  succeed (see [recoveries](#recoveries)), and false otherwise.
- `generation` is the generation a build made. It is given with a warning or
  a failed verification, and is null with an error code.
- `error` is the error code of a failed request. It is null for a failed
  verification, whose report is in the job's log.
- `run_url` is the system's page for the run. It is null on Argo CD, where a
  Job has no page.
- `text` is one line for people, built from the other fields. It says
  `failed` for a failure, `passed with warnings` for a warning and
  `recovered` for a recovery, and leaves out the fields that are null.

The body carries names, codes and outcomes, never data values or secrets
(decisions 18 and 54). That holds for `text` too.

A webhook to a chat room takes `format: chat`. Datadouble then posts only
the line, as `{"text": "..."}`, which Google Chat, Slack, Mattermost and
Rocket.Chat incoming webhooks all accept:

```yaml
notify:
  to:
    - webhook:
        url:
          env: CHAT_WEBHOOK
        format: chat
```

Google Chat refuses a body with any key it doesn't know, so it needs
`chat`. The default, `format: json`, posts the whole body above, for a
receiver written for Datadouble.

Each attempt at a job posts. So a system that runs a failed job again, such as
a Kubernetes Job with a `backoffLimit`, notifies once per attempt. A follower
in the same run (`promote` after `build`) notifies as its own job. Argo CD
never runs a pod again because its follower failed: a `podFailurePolicy` fails
the Job instead. Running the pod again would run the leader again too, so a
build that warned would build, and notify, a second time.

#### Recoveries {#recoveries}

`recovery` in `when` notifies when a job succeeds and its previous run did
not: it failed, warned, or was stopped. Teams that hear about failures can
then stop worrying without opening the CI system. One recovery post follows
the first success; later successes post nothing.

The CI system knows the previous run, but Datadouble posts webhooks itself,
so each generated job keeps its own record of its last outcome (decision
142). `ci init` names the record file with `--ci-record` (`ci.record` in
JSON) on each command line, when the spec lists `recovery` and a webhook:

- On the production side, records go in the work directory (`ci init
  --work`), in `.datadouble-notify/`. Every production job then mounts the
  work directory, and `ci init` refuses to generate production jobs without
  it, even `promote` or `lock` alone.
- On the other side, records go in the staging directory (`fetch.staging`), in
  `.datadouble-notify/`. Every non-production job needs the `fetch` section
  already, so `ci init` refuses a spec without it.

A record is a small file such as `shop.promote.json`, holding only
`{"outcome": "failure"}`. A job with several command lines, such as
`prune`, keeps one per line (`shop.prune.1.json`, `shop.prune.2.json`), since
each line notifies on its own.

Before its command starts, the job reads its record and marks it `running`.
When the command ends, it writes its outcome there. A success is a recovery
when the record held anything but `success`, so a run stopped part-way, which
leaves `running`, counts as a run that did not succeed. With no record yet,
as on the first run after `recovery` is added, there is nothing to recover
from and no recovery is posted.

A record that cannot be read or written is a warning line in the job's log,
like a webhook that fails, and never changes the job's outcome.

A run that never reaches Datadouble can't be recorded: one stopped while its
image was pulled, or cancelled before it started, leaves the record as the
run before it left it. So a job that succeeded, was then aborted before
Datadouble started, and succeeds again posts no recovery. The system's own
notifications cover runs like that.

#### When a webhook fails {#when-a-webhook-fails}

A notification that fails never changes the job's outcome. A webhook that
cannot be posted to is a warning line in the job's log. That covers a timeout
of ten seconds, a refused connection, a redirect, and any status other than
2xx. The warning names the webhook by its position and never quotes its URL.
The job's outcome is what it would have been without the webhook.

A missing webhook secret depends on the system:

- Jenkins' `withCredentials` and Argo CD's `secretKeyRef` fail the job before
  it starts, as for any missing credential.
- GitHub and GitLab pass an empty variable instead. The job runs, and its log
  warns that the webhook's variable is not set.

#### Email {#email}

Datadouble doesn't send email itself. It uses the system's own mechanism,
where there is one:

| System | Email |
|---|---|
| GitHub Actions | None a workflow can send. GitHub mails a failed run only to whoever started it, and never mails a warning or a recovery, so `ci init` says so in `instructions`. A webhook to a service that sends mail can reach a list |
| GitLab CI | The project's Pipeline status emails integration, set up by hand and listed in `instructions`. It mails broken pipelines only, so warnings need a webhook. It never mails a recovery: GitLab's own Fixed pipeline notification does, to the pipeline's author (for a schedule, its owner), when that person turns it on in their notification settings, and `instructions` says so. On-demand provision and release run in merge request pipelines, which see no protected variables, so `instructions` asks for the webhook's variable to be available there |
| Jenkins | The `mail` step in each Jenkinsfile's `post` section: `failure` and `aborted` (a timed-out build) for failures, `unstable` for warnings, and `fixed` for recoveries. A mail that cannot be sent is logged and leaves the build's result alone |
| Argo CD | None: `ci init` fails, naming email, since Kubernetes Jobs have no mail mechanism |

Jenkins judges `fixed` from the previous build's result: a success after a
failed or unstable build. Unlike Datadouble's record, it doesn't count a
previous aborted build, so after an aborted build a webhook posts a recovery
and Jenkins sends no recovery mail.

#### Jobs that fail before Datadouble starts {#jobs-that-fail-before-datadouble-starts}

A job that fails before Datadouble starts posts no webhook, because nothing
was running to post it. Examples:

- an image that cannot be pulled;
- a runner without Docker;
- a path the runner lacks;
- a spec that does not parse;
- a job the system stops at its time limit.

The system's own notifications cover those, where it has them:

- GitHub's failed-run mail to whoever started the run;
- GitLab's Pipeline status emails;
- Jenkins' `post` mail, when the spec lists email, which runs whatever failed.

Argo CD has none. So `ci init` asks the operator to alert on failed Jobs in
the namespace with the cluster's monitoring, such as kube-state-metrics'
`kube_job_status_failed`.

### No data in CI storage {#no-data-in-ci-storage}

CI systems have their own storage for artifacts and caches, and it is often
outside production. GitHub's artifact storage is on github.com, for example.
So CI/CD adapters never upload extract artifacts, working databases or golden
images there.

That rules out keeping a failed build's progress in the CI workspace.
Instead, resumability for `build` ([decision 7](decisions.md#decision-7))
uses a persistent work directory in production scratch space. It is named when the
jobs are generated, with `--work`.

Manifests and reports may be uploaded as CI artifacts, so they must never
contain data values. In particular, `pii-scan` reports name columns, JSON
paths and detector types, never the matched values. The `lock` job's catalog lock and
its changes are published this way too. They hold names, types, keys and
requirement versions, never values (decision 123).

## Where jobs run {#where-jobs-run}

The boundary holds only if production jobs run inside it, so Datadouble
checks the machine as well as the configuration.

### Production runners {#production-runners}

`build`, `promote` and `lock` must run on infrastructure inside the
privacy boundary. Depending on the system, that is:

- self-hosted GitHub runners, or Actions Runner Controller;
- GitLab runners selected by tag;
- Jenkins agents selected by label;
- a Kubernetes cluster in production.

Four rules keep them there:

- **Runners are marked inside the boundary.** Reading a spec's sources
  (`lock`, `plan`, and every `run` that plans or extracts) and `promote`
  refuse to run unless the machine's environment sets
  `DATADOUBLE_BOUNDARY=inside`. The error is `outside_boundary` (decision
  98). The operator sets the mark once, where the runner is configured:
    - a self-hosted GitHub runner's `.env`;
    - a GitLab runner's `environment`;
    - a Jenkins agent's environment;
    - the pod template of Datadouble's Kubernetes jobs.

    A machine nobody marked, such as a vendor's hosted runner or an
    unfamiliar CI system, is refused before anything connects.

- **Generation needs a runner.** `datadouble ci init --job build` (or
  `promote`, or `lock`) fails without `--runner`. It never writes a
  vendor-hosted runner: the GitHub and GitLab adapters refuse their vendors'
  runner labels, such as `ubuntu-latest` or `saas-linux-small-amd64`, on
  either side.
- **Hosted runners are refused even when marked.** At run time, reading the
  source and `promote` also fail if any installed CI/CD adapter recognizes a
  vendor-hosted runner, for example from GitHub's
  `RUNNER_ENVIRONMENT=github-hosted`.
- **`build` needs a container runtime.** `build` runs engine software in
  containers (decision 72), so its runner needs the spec's container runtime.
  That is a Docker-compatible daemon that sees the work directory at the same
  path, or, for `kubernetes`, a pod whose work directory is on the
  PersistentVolumeClaim the engine pods share.

Non-production jobs get separate generated configuration and separate
secrets. Generation never puts production credentials into a non-production
job.

### How a job runs Datadouble {#how-a-job-runs-datadouble}

By default, each job's native step runs the pinned Datadouble image with the
runner's Docker daemon (decision 100). The image runs:

- as the engine's user (decision 86);
- on the host's network, so it reaches the source, and the working servers'
  published ports, just as the runner would.

The workspace is mounted at the same path inside the container. So is every
absolute path on the runner that the job's spec sections name: stores, the
staging directory, copies, a Unix socket directory, a secret file and the
work directory ([which settings become mounts](#which-settings-become-mounts)).
They must keep their paths because the engine containers Datadouble starts
mount them by those paths. A job's runner therefore needs Docker, with those
paths owned by the engine's user.

#### Another Docker command or daemon {#another-docker-command-or-daemon}

The steps use the `docker` command and the daemon at `/var/run/docker.sock`.
To use something else, such as Docker installed outside `PATH`, or another
Docker-compatible daemon on another socket, either:

- set it in the runner's environment: `DATADOUBLE_DOCKER` for the command,
  and `DATADOUBLE_DOCKER_SOCKET` or a `unix://` `DOCKER_HOST` for the socket;
  or
- pass `ci init --docker` and `--docker-socket`, which write them into the
  generated configuration (decision 126).

A step reads the socket's group from the configured path. It starts the image
on that daemon (setting `DOCKER_HOST`, and `CONTAINER_HOST` for podman), and
mounts the socket at `/var/run/docker.sock` inside the Datadouble container.
That is where `DOCKER_HOST` points, and where the `docker` runtime finds it as
always.

Rootless Docker is not supported. Its user namespace breaks both the socket's
group and the shared user that decision 73 relies on.

#### Paths that live elsewhere on the runner {#host-paths}

Sometimes a job must run on a runner where the spec's directories have other
paths. Say most of a spec's non-production jobs run as Kubernetes pods that
mount an NFS share at `/srv/datadouble`, but the production file server
accepts only one fixed-address VM, so `fetch` must run there with Docker. The
VM mounts the same share at `/mnt/nfs/datadouble`. Other pipelines share the
VM, so a symlink at `/srv/datadouble` is no answer.

`ci init --host-path PATH=HOST` maps the spec's directory `PATH` to `HOST` on
the runner. Every mount under `PATH` is bound from the same place under
`HOST`, and the job still sees it at the spec's path, so the spec doesn't
change. With `--host-path /srv/datadouble=/mnt/nfs/datadouble`, `fetch`
binds `/mnt/nfs/datadouble/staging` at `/srv/datadouble/staging`. The step
checks that the runner's path exists, and paths outside every mapping keep
their own paths. Repeat the option to map several directories.

Each mapping joins two absolute directories other than `/`, and no mapped
directory may be inside another. A mapping must cover at least one path the
generated jobs mount, so a typo fails rather than doing nothing. Only Docker
agents take mappings: a Kubernetes pod mounts its claims at the spec's paths.
A job that starts engines on the `docker` runtime, such as `provision` or
`build`, refuses a mapping over its paths. Datadouble hands the engine
containers those paths, and the daemon binds them from the host by the same
paths, so they must really be there (decision 171).

#### Kubernetes agents {#kubernetes-agents}

Some systems run their agents as Kubernetes pods. There, a runner with Docker
may not exist. `ci init --agent kubernetes` instead runs each job in a pod of
its own (decision 127). Of the systems that run jobs on Docker, only Jenkins
supports this, through the Kubernetes plugin's `agent { kubernetes { ... } }`,
and Docker stays its default. Argo CD jobs are always pods.

It names things as the Argo CD adapter does (decision 103):

- `--runner` is the side's namespace, and the pod mounts that namespace's
  `datadouble` PersistentVolumeClaim, the **work PVC**.
- `--cloud` names the plugin's cloud. Without it, the plugin's default cloud
  is used.

The two sides need separate namespaces, ideally separate clusters, since each
side's work PVC holds that side's data.

**Engines and the work PVC.** Jobs that start engine software need the spec's
`kubernetes` runtime on that PVC, with every path the job mounts under the
runtime's `mount`. Settings that name paths elsewhere, such as `k8s-pv`'s
`nfs.path`, need not be ([which settings become
mounts](#which-settings-become-mounts)). Those jobs' pods mount the PVC at
`mount`, the path the engine pods use. Other jobs mount it at their paths'
common directory.

**Other claims.** The runtime's `claims` lists more claims, each with its
own `mount`, for the job's own pod (decision 145). Engine pods never mount
them, so only jobs that start no engines may name paths on them, and those
paths need not be under the work PVC's mount. They keep a directory that
another system shares, such as `promote`'s export on a web server's share,
apart from the work directory, which holds data extracted from the source.
A job mounts only the claims its paths are on, so one spec can name a claim
only one side has: production's export claim never reaches a non-production
pod. The Argo CD chart mounts them the same way, and a pod that runs a
follower after its leader mounts both jobs' claims.

**The runtime's namespace.** It is best to leave the runtime's `namespace`
out. Engine pods then start in the namespace of the pod that starts them,
which is each side's own, so one spec serves both sides. A runtime that does
name a namespace must name the side's own, for every job that starts engines,
with Jenkins and Argo CD alike (decision 133). Otherwise `ci init` refuses.

**Which nodes the pods run on.** Many clusters keep workloads on separate
node pools, each pool's nodes tainted, and let only some pools reach a
source, a store or a model server. The runtime's `node`, `node_selector` and
`tolerations` say which nodes pods run on, and every pod a job defines
carries them, not only the engine pods (decision 186). That includes jobs
that start no engines, such as `fetch`, and the Argo CD chart's pods. The
work PVC may be ReadWriteOnce only when every pod runs on one node, named by
`node` or by `kubernetes.io/hostname` in `node_selector`. The [Kubernetes
adapter's
README](https://github.com/datadouble/datadouble/tree/main/adapters/kubernetes#which-nodes-pods-run-on)
explains the settings.

**Containers and users.** The pinned image runs as a container of the pod, as
the engine's user, and the step runs `datadouble` in it. The plugin's own
agent container keeps its image's user. It starts with a umask that lets both
containers write the pod's workspace.

**The boundary mark.** On Kubernetes agents, the boundary mark is only the
namespace's `datadouble-boundary` ConfigMap, mounted as a file. An
environment variable won't do, because the CI system lays its own environment
over the container's.

**SSH checkouts.** Jenkins checks the job's repository out in the plugin's
agent container. Over SSH, with strict host key checking, a fresh pod has no
`known_hosts` and the checkout fails. So the agent container mounts the
namespace's optional `datadouble-ssh-known-hosts` ConfigMap as its `~/.ssh`.
Give it a `known_hosts` key holding the Git server's host keys, from
`ssh-keyscan`. A checkout over HTTPS needs none of this.

**The spec's directory.** With `--spec-source mounted`, the pod also
mounts a ConfigMap that holds the spec's directory, read-only, in the
Datadouble container. It is not on the work PVC, so its path need not be
under the PVC's mount ([where jobs find the spec](#mounted-spec-directory)).

**Permissions.** The pods run as a service account,
`datadouble-<spec>-<side>`. Its RBAC lets Datadouble run engine pods (pods,
their logs, exec and port forwarding, and Secrets), read
PersistentVolumeClaims and, for `k8s-pv`, manage PersistentVolumes.
`ci init`'s `instructions` list it, with the plugin's cloud and the work PVC.

**An existing service account.** Some clusters keep service accounts and
their RBAC under an administrator's control, so a team can't create one for
each spec. `--service-account NAME` makes the pods run as an account that
already exists in the side's namespace. The `instructions` then ask you to
check its RBAC instead of creating an account. On Argo CD the chart then
creates no service account, Role or binding of its own (decision 172). The
name must be a Kubernetes object name, and `ci init` refuses it for Docker
agents, as it refuses `--cloud`.

The account is named after the spec, so a spec tried under another name
(a thin spec that extends the real one with its own `name`) would otherwise
need a new account and RBAC, created for the trial and removed after it.
With `--service-account`, the trial's jobs run as the side's existing
account, while their images, staging, copies and job names stay apart from
the real spec's.

Kubernetes agents refuse a Docker command or socket. GitLab's Kubernetes
executor and GitHub's Actions Runner Controller could follow the same model.

## Testing {#testing}

An adapter that writes broken configuration, or leaks a secret into a log,
fails in someone else's pipeline. So each CI/CD adapter is tested at three
levels, from cheapest to most realistic.

### 1. Generated configuration {#testing-generated-configuration}

Golden-file tests cover every combination of system and job. Each system's
own tooling then validates the files:

| System | Validator |
|---|---|
| GitHub Actions | `actionlint` |
| GitLab CI | The CI Lint API, against the containerized GitLab below |
| Jenkins | The declarative pipeline validator in the Jenkins container, with the Kubernetes plugin installed for Kubernetes agents' Jenkinsfiles; the conformance suite runs the shared library itself |
| Argo CD / Kubernetes | `helm lint`, `kubeconform` |

### 2. Local end-to-end {#testing-local-end-to-end}

Each system runs locally, and runs every job as `ci init` wrote it, against a
small shop database in PostgreSQL. The Datadouble image is built from the
checkout. Run it with `make test-ci SYSTEM=<name>`.

| System | Local runtime |
|---|---|
| GitHub Actions | `act`, running jobs on the host as a self-hosted runner does |
| GitLab CI | GitLab CE and a GitLab Runner with the shell executor, in containers |
| Jenkins | `jenkins/jenkins` with pinned plugins, configured with Configuration as Code, its built-in node running jobs with the host's Docker daemon |
| Jenkins, Kubernetes agents (`jenkins-kubernetes`) | The same Jenkins on the host, its Kubernetes plugin's cloud starting every job as a pod on a kind cluster that reaches it over WebSocket, with job repositories served by `git daemon`; this has its own two CI jobs, each running half its tests |
| Argo CD | A kind cluster with Argo CD's core install and a Helm repository serving the checkout's chart |

`make test-ci` builds the Datadouble image and runs the system's conformance
tests, which start the system's local runtime themselves. `SYSTEM` is one of
`github-actions`, `gitlab`, `jenkins`, `jenkins-kubernetes` and `kubernetes`
(Argo CD). `dev/ci/` holds the images for the GitLab and Jenkins runtimes.
`make test-integration` runs every system after the engine groups. See
[CI/CD systems](local-development.md#cicd-systems) for running them locally.

### 3. Scheduled runs on hosted services {#testing-scheduled-runs}

Local runtimes like `act` don't reproduce every API and runner change. So
GitHub Actions on this repository runs the generated jobs nightly, on a
self-hosted runner that the test starts, and the hosted-runner refusal in
`build` is exercised exactly as in real use. A nightly run on a GitLab.com
project is planned, once that project exists (decision 99).

On GitHub (`.github/workflows/nightly.yml`, decision 104):

1. A job on a GitHub-hosted machine starts a source database and a self-hosted
   runner on that machine, marked inside the boundary.
2. It runs, in order, the workflows that `ci init` writes for
   `tests/nightly/nightly.yml`: build, promote (by `workflow_run`), fetch,
   provision (by `workflow_run`), and prune on both sides.
3. The build signs without keys, through GitHub's identity token.
4. The job checks that the hosted machine itself is refused, even when marked
   inside.

Those workflows are committed, since GitHub runs only workflows in the
repository. `scripts/nightly.py` writes them, using the checkout's action and
without schedules, and `make lint-workflows` fails if they are stale.

### CI/CD conformance suite {#ci-cd-conformance-suite}

Every CI/CD adapter must pass a shared suite, `datadouble_conformance.ci` in
the conformance package. The adapter's tests supply a harness that runs one
generated job in the system's local runtime. Each test starts from a fresh
source, stores and repository, with jobs `ci init` wrote for both sides. The
suite checks that:

- build → promote → fetch → provision completes in both pool and on-demand
  modes, and each job's native outputs and build state match its JSON
  response;
- a warning outcome maps to the native warning state, and a failure stores
  nothing;
- a known test secret never appears in the job logs;
- `promote` refuses when verification failed;
- `build` refuses to generate or run on a vendor-hosted runner, or on a runner
  nobody marked inside the boundary;
- a `build` that fails part way resumes from the last completed stage when the
  run is retried;
- `fetch` skips the download when nothing newer exists;
- `activate` rolls the staging channel back, and new copies come from the
  chosen generation;
- `release` removes every on-demand copy `provision` created when the request
  closes, and its scheduled sweep runs;
- `prune` never removes an image a channel points to;
- no data artifact is uploaded to the CI system's artifact storage;
- `lock` publishes the new lock and its changes (in the job's artifact, or on
  Argo CD in its log), leaves the committed lock as it is, and is refused on a
  vendor-hosted runner;
- a failing job posts its outcome to the spec's webhook, a warning does too, a
  succeeding job does not, the first success after the failure posts one
  recovery, and a webhook that cannot be reached leaves the job's outcome
  alone;
- where jobs run as pods (Jenkins with Kubernetes agents), each job runs in a
  pod holding everything its Jenkinsfile declares, under the RBAC that
  `instructions` lists, and a namespace without the `datadouble-boundary`
  ConfigMap is refused `build`, `promote` and `lock` even when Jenkins'
  environment sets the mark.

The core's own tests cover what needs a clock or a race rather than a CI
system:

- `release --expired` collecting a copy past its expiry;
- pool recycling across generations;
- `replicate` never copying an image `fetch` is still writing.
