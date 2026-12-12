# Quickstart

This page takes you from nothing to a verified, anonymized golden image of a
small PostgreSQL database, on your own machine. A **golden image** is what a
Datadouble build produces: a copy of the source's data, cut down to a subset,
with personal data replaced, checked, and packaged so that copies can be made
from it. Then it follows that image the rest of the way, to a database a
developer can connect to.

You will:

1. get Datadouble's container image;
2. start a throwaway PostgreSQL database to copy from;
3. write a **spec**, the file that tells Datadouble what to copy and how to
   anonymize it;
4. record the source's catalog, plan the build, and run it;
5. sign the image and promote it out of production;
6. fetch it onto the non-production side;
7. make copies of it;
8. claim a copy, connect to it, and release it.

The spec on this page is written by hand, because the database has two
tables and nothing to discover. For a real database with many tables, the
first spec comes from a survey instead, reviewed in a refine session:
[writing a spec with survey and refine](survey-and-refine.md) walks
through that path, and ends where step 4 of this page begins. The
[concepts](../concepts.md) page explains the terms both pages use.

You need Docker and a checkout of
[datadouble/datadouble](https://github.com/datadouble/datadouble). Run every
command from the root of the checkout. The commands work on Linux, and on
macOS with OrbStack.

## 1. Get the image

Datadouble itself runs in a container. It doesn't bundle any database
software. Instead, it starts the database vendor's own images beside it
whenever it needs a server or a tool such as `pg_dump` (decision 72).

Pull the newest release's image and tag it `datadouble`, the name the
commands below use:

```
docker pull ghcr.io/datadouble/datadouble:latest
docker tag ghcr.io/datadouble/datadouble:latest datadouble
```

To try a change you made to Datadouble itself, build the image from the
checkout instead:

```
docker build --target runtime --tag datadouble .
```

## 2. Start a source

Next you need a database to copy from, called the **source**. This one is a
throwaway PostgreSQL server holding a few customers and their orders.

It runs on its own Docker network, `shop`, at a fixed address. Later, the
containers Datadouble starts join the same network, which is how they reach
the source.

```
docker network create --subnet 172.31.0.0/24 shop
docker run --detach --name shop-db --network shop --ip 172.31.0.10 \
    --env POSTGRES_PASSWORD=local-only postgres:18.4-trixie
```

The server takes a few seconds to start. Wait until it accepts connections,
then load the sample data:

```
docker exec shop-db sh -c \
    'until pg_isready --quiet --host 127.0.0.1 --username postgres; do sleep 1; done'
docker exec -i shop-db psql -U postgres -q -v ON_ERROR_STOP=1 < tests/nightly/shop.sql
```

`shop.sql` creates two tables: `customer`, with 30 rows of names and email
addresses, and `orders`, with 90 orders that each belong to a customer.

## 3. Write a spec

A spec is a YAML or JSON file that describes one build: where the source is,
which rows to copy, which columns to anonymize, and where to store the image.
Save this one as `shop/shop.yml`:

```yaml
name: shop
sources:
  app:
    engine: postgres
    connection:
      dsn:
        env: SHOP_DSN
runtime:
  docker:
    network: shop
subset:
  seeds:
    customer: "id <= 5"
  follow:
    down: [customer -> orders]
anonymize:
  customer:
    name:
      faker: name
    email:
      faker: email
      unique: true
store:
  - filesystem:
      path: shop/out/store
      mode: "0644"
```

Here is what each section does:

| Section | What it says |
|---|---|
| `sources` | One PostgreSQL source, named `app`. Its connection string comes from the environment variable `SHOP_DSN`. |
| `runtime` | Start engine containers with Docker, on the `shop` network, so they can reach the source. |
| `subset` | Start from the first five customers (`id <= 5`), then follow references down from `customer` to their `orders`. |
| `anonymize` | Replace each customer's `name` and `email` with fake values. The fake emails are unique. |
| `store` | Keep the finished image under `shop/out/store`, readable by everyone. The default, `"0640"`, keeps it from other users, which matters for real data but not for this example. |

The connection names an environment variable instead of holding the
password, so the spec is safe to commit.

The [spec reference](spec-reference.md) documents all spec configuration options.

## 4. Lock, plan and build

A build takes three commands:

- `datadouble lock` reads the source's catalog (its tables, columns and other
  objects) and records it in a file called the **catalog lock**.
- `datadouble plan` reads the source's catalog again, checks the spec
  against it and the lock, and works out what a build would copy, without
  copying anything.
- `datadouble run` runs the build's stages: plan, extract, load, transform,
  package, verify and store.

Before you can run them, the Datadouble container needs a little setup.

### Prepare the output directory and the command

Datadouble runs as the user that the engine's copies are served as. For
PostgreSQL's official image, that user is `999:999`. The files Datadouble
writes then belong to the server that will open them.

Datadouble writes everything for this example under `shop/out`. Create that
directory, owned by user 999, so that Datadouble can write to it. A container
does this, so the command needs no `sudo` and is the same on every system:

```
docker run --rm --user 0 -v "$PWD:$PWD" --entrypoint install datadouble \
    -d -o 999 -g 999 "$PWD/shop/out"
```

On macOS, the directory still belongs to you, because Docker writes to your
Mac's files as you. Either way, you can read everything Datadouble writes there.

Datadouble's user also needs to start containers, so it needs the group that
owns the Docker socket. Docker runs inside a virtual machine on macOS, so ask a
container for that group rather than looking on your own machine:

```
DOCKER_GID=$(docker run --rm -v /var/run/docker.sock:/var/run/docker.sock \
    --entrypoint stat datadouble -c %g /var/run/docker.sock)
```

Then define `datadouble` as an alias that runs the image:

```
alias datadouble='docker run --rm --network host --user 999:999 \
    --group-add "$DOCKER_GID" -v /var/run/docker.sock:/var/run/docker.sock \
    -v "$PWD:$PWD" -w "$PWD" -e HOME=/tmp -e DATADOUBLE_BOUNDARY=inside \
    -e SHOP_DSN=postgresql://postgres:local-only@172.31.0.10:5432/postgres datadouble'
```

Each option has a reason:

| Option | Why |
|---|---|
| `--network host` | The working servers Datadouble starts publish their ports on the host, and Datadouble must reach them there. |
| `--user 999:999` | Run as PostgreSQL's user, as described above. |
| `--group-add "$DOCKER_GID"` and the socket mount | Let that user start containers through the Docker daemon. |
| `-v "$PWD:$PWD" -w "$PWD"` | The checkout, at the same path as outside the container. The containers Datadouble starts mount directories under `shop/out` by their full path, so the path must be the same everywhere. |
| `-e HOME=/tmp` | User 999 has no home directory in the image. |
| `-e DATADOUBLE_BOUNDARY=inside` | Mark this machine as inside the privacy boundary, explained next. |
| `-e SHOP_DSN=...` | The connection string the spec refers to. |

The **privacy boundary** separates the machines and services your
organization lets real personal data reach from those it doesn't
([drawing the boundary](../ci-cd.md#drawing-the-boundary)). Datadouble reads
a source only on a machine marked as inside it (decision 98). This machine holds nothing but
test data, so it is fine to mark it for these commands.

### Run the three commands

```
datadouble lock --spec shop/shop.yml --lock shop/out/shop.lock
datadouble plan --spec shop/shop.yml --lock shop/out/shop.lock
datadouble run plan,extract,load,transform,package,verify,store \
    --spec shop/shop.yml --lock shop/out/shop.lock --work shop/out/work
```

By default the lock goes beside the spec and is named after it, as
`shop/shop.lock`. Here it goes in `shop/out`, because on Linux Datadouble's
user can't write to `shop` itself.

`plan` doesn't write a file. It prints a summary of what a build would copy,
or fails if the source no longer matches the spec and the lock. To see the
full plan as JSON, put `--json` before the command:

```
datadouble --json plan --spec shop/shop.yml --lock shop/out/shop.lock
```

`run` saves the same plan as `plan.json` in the build's work directory, under
`shop/out/work/shop/<generation>/plan/`, where `<generation>` is the ID that
`run` prints first.

When it finishes, `run` lists each stage it ran, then the verification
result, then the image summary it stored. Look at what it wrote:

```
cat shop/out/shop.lock
ls shop/out/store/shop/all/postgres-18/
```

In that path, `shop` is the spec's name and `all` is the default image group,
which holds every table. `postgres-18` is the engine and the major version of
the server that built the image, which by default runs the source's exact
version, here 18.4. Inside it is one directory for this build, the image's
**generation**, named for the time the build started and that exact version,
such as `20261201T214815Z-18.4`. That directory holds the image itself (a physical and
a logical archive), its summary, and the verification result.

### Why the lock matters

The lock is what keeps Datadouble safe as the source changes. Suppose someone
later adds a table or a column. The next plan fails, because the source no
longer matches the lock, and it keeps failing until someone decides what to
do with the new data. This is called **strict mode**.

To accept a change, run `lock` again. It lists what changed since the last
lock, so someone can check the new tables and columns for personal data. In
CI, the `lock` job that `datadouble ci init` writes does this. It runs only by
hand, and publishes the new lock and its changes for review.

## 5. Sign and promote the image {#sign-and-promote}

The image is in the build's own store, on the production side of the
boundary. Developers work outside it, so the image has to cross.
`datadouble promote` is the only command that copies an image out, into an
**export store** that the non-production side can read. It refuses any image
that doesn't carry a signature the spec trusts
([promote: the gate](../ci-cd.md#promote)). So the build has to sign what it
stores first.

### Make a key pair {#make-a-key-pair}

Datadouble signs images with [cosign](https://docs.sigstore.dev/cosign/),
which its image includes. Use that cosign to make a key pair in `shop/keys`:

```
mkdir shop/keys
export COSIGN_PASSWORD=local-only
docker run --rm --user "$(id -u):$(id -g)" -v "$PWD:$PWD" -w "$PWD" \
    -e COSIGN_PASSWORD --entrypoint cosign datadouble \
    generate-key-pair --output-key-prefix shop/keys/shop
```

```
Private key written to shop/keys/shop.key
Public key written to shop/keys/shop.pub
```

cosign encrypts the private key, `shop.key`, with the password in
`COSIGN_PASSWORD`, and Datadouble reads the password from the same variable
when it signs. In production, the private key and its password are secrets
of the build job, and every machine that checks signatures gets the public
key.

### Add signing and trust to the spec {#add-signing-and-trust}

Add two sections to `shop/shop.yml`:

```yaml
signing:
  cosign:
    key:
      env: SHOP_SIGNING_KEY
    transparency_log: false
trust:
  cosign:
    public_key:
      file: shop/keys/shop.pub
    transparency_log: false
```

`signing` tells the `store` stage to sign each image with the private key,
which it reads from the variable `SHOP_SIGNING_KEY`. `trust` tells `promote`,
and later `fetch`, to accept only signatures that verify against the public
key.

By default, cosign also records every signature in Sigstore's public
transparency log. A key made for this page doesn't belong there, so both
sections turn the log off. The [spec reference](spec-reference.md#cosignsigning)
documents the other options, including keyless signing with a CI system's
identity.

The spec reads the private key from a variable rather than from its file.
cosign made `shop.key` readable only by you, and on Linux, Datadouble's user
999 can't read it. Put the key in the variable, and define the alias again so
that it passes both variables into the container:

```
export SHOP_SIGNING_KEY="$(cat shop/keys/shop.key)"
alias datadouble='docker run --rm --network host --user 999:999 \
    --group-add "$DOCKER_GID" -v /var/run/docker.sock:/var/run/docker.sock \
    -v "$PWD:$PWD" -w "$PWD" -e HOME=/tmp -e DATADOUBLE_BOUNDARY=inside \
    -e SHOP_DSN=postgresql://postgres:local-only@172.31.0.10:5432/postgres \
    -e SHOP_SIGNING_KEY -e COSIGN_PASSWORD datadouble'
```

An `-e NAME` option without a value copies the variable from your shell.

### Build a signed image {#build-a-signed-image}

Run the build again:

```
datadouble run plan,extract,load,transform,package,verify,store \
    --spec shop/shop.yml --lock shop/out/shop.lock --work shop/out/work
```

Each build makes a new generation of the image, identified by an ID such
as `01a233948f1e4820`. The store keeps each generation in a directory named
for the time its build started, in UTC, and the exact PostgreSQL version that
built it. The store now holds two. The new one has a signature,
`sigstore.json`, beside its summary:

```
ls shop/out/store/shop/all/postgres-18/*
```

```
shop/out/store/shop/all/postgres-18/20261201T214815Z-18.4:
logical.tar.gz
physical.tar.gz
summary.json
verify.json

shop/out/store/shop/all/postgres-18/20261201T214823Z-18.4:
logical.tar.gz
physical.tar.gz
sigstore.json
summary.json
verify.json
```

Your directories' times will differ.

### Promote {#quickstart-promote}

Next, tell `promote` where the export store is. Here it is a directory. In
production it is often an S3 bucket, or a directory that a web server serves
([export stores](../ci-cd.md#export-stores)). Add this to the spec:

```yaml
promote:
  to:
    - filesystem:
        path: shop/out/export
        mode: "0644"
```

Then promote the newest generation:

```
datadouble promote --spec shop/shop.yml
```

```
promoted shop/all/postgres-18/20261201T214823Z-18.4 (01a233948f1e4820) to channel latest in filesystem:shop/out/export
```

`promote` pointed the export store's `latest` **channel** at the generation.
A channel is a named pointer to one generation, and the non-production side
follows it ([channels](../ci-cd.md#channels)).

To see the gate at work, try to promote the first generation, which has no
signature. Use the ID of your own first generation, or its directory's name:

```
datadouble promote --spec shop/shop.yml --generation 01a233946f1c2a96
```

```
error: promote refused: 1 problem
  promote: shop/all/postgres-18/20261201T214815Z-18.4: the image is not signed
```

In production, `promote` is a job on the production side that runs after
`build` ([jobs](../ci-cd.md#jobs)). Like `lock` and `run`, it runs only on a
machine marked as inside the boundary.

## 6. Fetch the image {#fetch-the-image}

Everything from here on runs on the
[non-production side](../ci-cd.md#the-non-production-side) in production: on
machines outside the boundary, which can read the export store and nothing
else from production. They have no connection to the source and no signing
key, and `fetch` and the commands after it need neither. On this page one
machine plays both sides, so the same alias works.

`fetch` copies an image from the export store into a **staging directory**,
the local directory that copies are made from. Add this to the spec:

```yaml
fetch:
  from:
    filesystem:
      path: shop/out/export
  staging: shop/out/staging
```

Then fetch:

```
datadouble fetch --spec shop/shop.yml
```

```
shop/all/postgres-18: fetched 20261201T214823Z-18.4 (01a233948f1e4820)
```

`fetch` read the export store's `latest` channel, checked the image's
signature against `trust`, downloaded the physical archive and checked its
hash, and unpacked it into a data directory under `shop/out/staging`
([fetch](../ci-cd.md#fetch)). Run it again, and it finds nothing new:

```
datadouble fetch --spec shop/shop.yml
```

```
shop/all/postgres-18: skipped 20261201T214823Z-18.4 (01a233948f1e4820)
```

That check reads only a few bytes, so in production the `fetch` job runs on
a schedule, every few minutes.

## 7. Make copies {#make-copies}

A **copy** is a database made from the staged image, for one person or job
to use and throw away. `replicate` makes copies, and `announce` tells their
consumers where they are. Add both to the spec:

```yaml
replicate:
  using:
    docker-volume:
      kind: instance
  mode: pool
  size: 2
announce:
  - dotenv:
      path: shop/out/copies.env
```

The `docker-volume` replicate adapter makes each copy as a Docker volume.
With `kind: instance`, it also starts a PostgreSQL server on the volume and
publishes its port, so each copy is a running database with its own
password. In `pool` mode, `replicate` keeps `size` unclaimed copies ready
for people to take. The `dotenv` announce adapter writes where the copies
are to a file. [replicate](../ci-cd.md#replicate) and
[announce](../ci-cd.md#announce) describe the other adapters and modes.

Make the copies:

```
datadouble replicate --spec shop/shop.yml
```

```
replicate: 2 copies recorded
  made 1cff0d1fafb3 (instance, 01a233948f1e4820) host=localhost, port=32771, database=postgres, user=postgres, container=datadouble-1cff0d1fafb3, volume=datadouble-1cff0d1fafb3
  made d904db10fc3c (instance, 01a233948f1e4820) host=localhost, port=32772, database=postgres, user=postgres, container=datadouble-d904db10fc3c, volume=datadouble-d904db10fc3c
  announced to dotenv:shop/out/copies.env
```

`replicate` announces the copies it makes. `datadouble announce` writes the
announcements again for copies that already exist.

The dotenv file is readable only by its owner, which on Linux is user 999. So
read it through a container that runs as that user:

```
docker run --rm --user 999:999 -v "$PWD:$PWD" --entrypoint cat datadouble \
    "$PWD/shop/out/copies.env"
```

```
DATADOUBLE_COPY_ID=1cff0d1fafb3
DATADOUBLE_KIND=instance
DATADOUBLE_SPEC=shop
DATADOUBLE_GROUP=all
DATADOUBLE_ENGINE=postgres
DATADOUBLE_ENGINE_VERSION=18
DATADOUBLE_GENERATION=01a233948f1e4820
DATADOUBLE_BUILT_AT=2026-12-01T21:48:28.382489+00:00
DATADOUBLE_MODE=pool
DATADOUBLE_HOST=localhost
DATADOUBLE_PORT=32771
DATADOUBLE_DATABASE=postgres
DATADOUBLE_USER=postgres
DATADOUBLE_CONTAINER=datadouble-1cff0d1fafb3
DATADOUBLE_VOLUME=datadouble-1cff0d1fafb3
DATADOUBLE_PASSWORD=5875c955b00894ab9133a81269f1f81c
DATADOUBLE_1_COPY_ID=1cff0d1fafb3
...
DATADOUBLE_2_COPY_ID=d904db10fc3c
...
```

The unnumbered variables describe the first copy. Every copy also appears
with its number, as `DATADOUBLE_1_...`, `DATADOUBLE_2_...` and so on.

In production, `replicate` and `announce` run together as the `provision`
job, on a schedule in pool mode, so the pool refills as people take copies
([jobs](../ci-cd.md#jobs)).

## 8. Claim, use and release a copy {#claim-use-release}

Pool copies wait until someone claims one. A claimed copy belongs to its
**owner** until they release it, and `replicate` never touches it. Claim one
for `alice`:

```
datadouble claim --spec shop/shop.yml --owner alice
```

```
claim: 2 copies recorded
  claimed 1cff0d1fafb3 (instance, 01a233948f1e4820 for alice) host=localhost, port=32771, database=postgres, user=postgres, container=datadouble-1cff0d1fafb3, volume=datadouble-1cff0d1fafb3
  announced to dotenv:shop/out/copies.env
```

`claim` announces the copy it hands out. The dotenv adapter replaces the
file each time, so `copies.env` now describes only alice's copy, with
`DATADOUBLE_OWNER=alice` among its variables.

### Connect to the copy {#connect-to-the-copy}

The file's values are quoted for the shell, so a shell can read it with `.`.
This command does that inside PostgreSQL's image, as user 999 so that it can
read the file, and then runs `psql` against the copy:

```
docker run --rm --network host --user 999:999 -v "$PWD:$PWD" \
    --entrypoint sh postgres:18.4-trixie -c '
        . "$1"
        PGPASSWORD=$DATADOUBLE_PASSWORD psql --host "$DATADOUBLE_HOST" \
            --port "$DATADOUBLE_PORT" --username "$DATADOUBLE_USER" \
            --dbname "$DATADOUBLE_DATABASE" \
            --command "SELECT id, name, email FROM customer ORDER BY id" \
            --command "SELECT count(*) FROM orders"
    ' sh "$PWD/shop/out/copies.env"
```

```
 id |      name       |            email
----+-----------------+-----------------------------
  1 | Noah Daniels    | joanna38@example.net
  2 | Erica Smith     | monica90@example.com
  3 | Nathaniel Riley | crystal45@example.net
  4 | Joe Morrison    | garciabrittney@example.com
  5 | Leslie Perkins  | virginiarussell@example.org
(5 rows)

 count
-------
    15
(1 row)
```

The copy holds the subset the spec asked for: the first five customers and
their 15 orders. Their names and emails are fake. Compare the same customers
in the source:

```
docker exec shop-db psql -U postgres \
    --command "SELECT id, name, email FROM customer WHERE id <= 5 ORDER BY id"
```

```
 id |    name    |           email
----+------------+----------------------------
  1 | Customer 1 | customer1@shop.example.com
  2 | Customer 2 | customer2@shop.example.com
  3 | Customer 3 | customer3@shop.example.com
  4 | Customer 4 | customer4@shop.example.com
  5 | Customer 5 | customer5@shop.example.com
(5 rows)
```

### Release the copy {#release-the-copy}

When alice is done, she releases her copy:

```
datadouble release --spec shop/shop.yml --owner alice
```

```
release: 1 copies recorded
  removed 1cff0d1fafb3 (instance, 01a233948f1e4820 for alice) host=localhost, port=32771, database=postgres, user=postgres, container=datadouble-1cff0d1fafb3, volume=datadouble-1cff0d1fafb3
  withdrew dotenv:shop/out/copies.env
```

`release` removed the copy's container and volume, and withdrew its
announcements, which here deleted `copies.env`
([release](../ci-cd.md#release)). The pool now has one unclaimed copy, so
the next `replicate` makes one more:

```
datadouble replicate --spec shop/shop.yml
```

```
replicate: 2 copies recorded
  made f33c5f91cf42 (instance, 01a233948f1e4820) host=localhost, port=32773, database=postgres, user=postgres, container=datadouble-f33c5f91cf42, volume=datadouble-f33c5f91cf42
  announced to dotenv:shop/out/copies.env
```

## Clean up

If you made copies, remove them first. Their containers and volumes live
outside `shop/`, and the `docker-volume` adapter labels each one with the
spec's name:

```
docker rm --force $(docker ps --all --quiet --filter label=datadouble.spec=shop)
docker volume rm $(docker volume ls --quiet --filter label=datadouble.spec=shop)
```

Then remove everything else this page created, including the keys in
`shop/keys`:

```
docker rm --force shop-db
docker network rm shop
docker run --rm --user 0 -v "$PWD:$PWD" --entrypoint rm datadouble -rf "$PWD/shop"
```

The last command uses a container because on Linux the files under
`shop/out` belong to user 999, so you can read them but not delete them.

## Next

- How to write the specs for a real database:
  [writing a spec with survey and refine](survey-and-refine.md).
- How these commands become jobs on both sides of the boundary: the
  [CI/CD integration](../ci-cd.md) design.
- Jobs for your CI/CD system: [CI/CD libraries](ci-cd-libraries.md).
- A whole pipeline to copy: the [example repository](example-repository.md).
