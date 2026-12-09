<!-- Copyright (c) 2026- Tight Line LLC -->
<!-- SPDX-License-Identifier: MIT -->

# Choosing the models discover and verify use {#models}

Detectors find emails, card numbers and phone numbers because those values
have a shape. Names and street addresses don't. A `notes` column can say
"call Maria Gonzalez at 4410 Elm Street" and match no detector at all, and
a column called `name` may hold companies, not people. So `datadouble
discover` also uses a model, of one of two kinds:

- **A generative model your organization hosts** (kind `openai`), such as a
  Llama or Qwen instruct model. Discover sends it each table's schema and
  sampled rows, and it judges what every column holds. It reads names,
  neighbouring columns and values together, so it can tell a law firm from
  a person and a county from a surname. This is
  [AI-assisted discovery](ai-assisted-discovery.md), and the one to use
  when you have such a model inside your boundary.
- **The span model** (kind `builtin`), which Datadouble runs itself on a
  CPU. It marks names and addresses inside each value, but it can't tell
  what a column is for, so discover calls its suggestions best effort.

The model reads real values, so where it runs matters as much as where
discover runs. Datadouble only sends values to a model that runs inside the
[privacy boundary](../ci-cd.md#drawing-the-boundary), on a machine whose
owner listed it. Nothing is sent to a hosted service unless that owner lists
one. A hosted model platform, such as an enterprise model API or a cloud
provider's hosted models, is inside the boundary when your organization's
data agreements put it there. Choosing a model follows the same rule as
choosing any other machine that may read real values. This page explains how that
list works, then walks through the common setups:

1. what the model sees and what comes back;
2. the default, with no list at all;
3. the model list, and how a spec chooses from it;
4. worked examples: a laptop, French or German text, your organization's own
   endpoint, and a CI runner or Kubernetes namespace;
5. finding which model labelled a column;
6. the errors you can meet, and what each means.

`discover` and `scrub` rules that list `person` or `address` use a model
today. `verify` still relies on the detectors alone, and will read the same
list when it starts using one.

## What the model sees, and what comes back {#boundary}

Discover sends the model some of the values its profile level samples:

- at most 50 values from each free-text column, or from each path inside a
  JSON column;
- at most 200 values from each table, taken column by column in the
  table's order, so a wide table doesn't send 50 values from every column;
- each value cut to its first 2,000 characters. A 64 KB note is cut to its
  start, and the label's `cut` count says how many values were.

The model reads them only after discover has finished every query on the
source and closed its connections. On a CPU the model can take minutes on
long text, and a source connection left idle that long can be dropped by
the server or by something between it and Datadouble. Discover prints a
line for each table the model labelled, with how long it took, and a total
at the end, so a slow run shows where the time goes. `--quiet` turns those
lines off.

The model answers with positions, a kind and a score, such as "characters 15 to
29 are a `person`, score 0.99". Discover asks for three kinds: `person` (a
name), `address` (a street address) and `location` (a city, county, state or
country). Asking for places as well keeps them out of `person`: without it,
the model often calls "Maine" or "Cumberland County" a name. Discover checks
every answer. A kind other than these three, a position outside the text or a score outside
0 to 1 is dropped and counted, so nothing a model writes can carry a value
into the report. The report holds counts and scores, never the text.

A model reads only the languages it was trained on. On text in another
language it finds less, and finding nothing proves nothing, just as with
the detectors.

## The default: no list at all {#default}

A machine with no list uses one built-in model,
`knowledgator/gliner-pii-base-v1.0`. Its weights are Apache-2.0 licensed;
its publisher doesn't say what it was trained on. It reads English.

The model runs in the `span-model` container image, which holds the weights
and a small HTTP server. Discover starts the container through the spec's
`runtime`, the same way it starts engine containers, and stops it when the
run ends. The image needs no network: everything it needs is inside it.

Discover talks to that container over plain HTTP. With Docker, the traffic
stays on the machine. With the Kubernetes runtime's `port-forward` access,
it travels inside kubectl's encrypted tunnel to the pod. With
`access: pod-ip`, sampled values cross the cluster's pod
network unencrypted, so run the namespace inside the boundary, as the
database's replica already is, and under a network policy that lets only
discover's pod reach the model's.

If the model can't start, discover warns, says the free text wasn't
labelled, and carries on with the detectors. The run still succeeds, and
`summary.md` says "No model labelled values; only the detectors ran."

## The model list {#list}

A machine's owner lists the models it may use in a YAML file, and sets
`DATADOUBLE_MODELS` to its path, next to `DATADOUBLE_BOUNDARY=inside`:

```yaml
# /etc/datadouble/models.yml
- name: pii-en
  kind: builtin
  model: knowledgator/gliner-pii-base-v1.0
  languages: [en]
- name: pii-eu
  kind: builtin
  model: urchade/gliner_multi_pii-v1
  languages: [en, fr, de, es, pt, it]
  image: registry.example.com/span-model-multi:1
```

Each entry has:

| Field | Holds |
|---|---|
| `name` | What specs and reports call the model. Names are unique in a list |
| `kind` | The adapter that talks to it. `builtin` is the span-model server, and `openai` is a general-purpose model behind an OpenAI-compatible API ([below](#openai)). Other adapters can be installed as plugins |
| `model` | The model it runs. For `builtin`, a Hugging Face model id, by default `knowledgator/gliner-pii-base-v1.0`. For `openai`, the id the server lists at `GET /models`, which you must give |
| `languages` | The languages it reads, as two-letter codes. Reports show them; discover doesn't check them |
| `url` | Where its server is already running, such as a sidecar. Without it, discover starts `image`. Real values go to this address, so it must be `https://`, unless the server is on the same machine or pod (`localhost`, `127.0.0.1` or `::1`) |
| `image` | The span-model image to start when there is no `url`. Defaults to `ghcr.io/datadouble/span-model:latest` |
| `key` | For `openai`: the server's API key, as `{env: NAME}` or `{file: PATH}`. The list names where the key is, never the key itself |
| `concurrency` | For `openai`: how many calls its server takes at once, from 1 (the default) to 32. Discover judges that many tables together ([below](#openai)) |
| `retries` | How many more times a call that fails on the way is tried, from 0 to 20; the default is 5 ([retries](#retries)) |
| `retry_wait` | Seconds before the first retry, 5 by default; each later wait is twice the one before |
| `retry_wait_max` | The longest wait between tries, 120 seconds by default |
| `cap_answers` | For `openai`: whether each call caps its answer's length with `max_completion_tokens`; `true` by default. Set `false` for a model that reasons before it answers ([below](#openai)) |

A spec picks an entry by name:

```yaml
discover:
  model: pii-eu
```

Without `discover.model`, discover uses the list's first entry. An empty
list (`[]`) turns the model off, and discover uses only the detectors.

The list belongs to the machine, not the spec, on purpose. A spec lives in
a repository that many people can change; the machine is where a security
team decides what may see production values. A spec can only choose among
models the machine already allows. If it names one the machine doesn't
list, discover fails. It never falls back to another model, because a
fallback could send values somewhere nobody approved.

Before sending any value, discover asks the server which model it runs and
fails if that isn't the entry's `model`. An entry can't say one model while
its image runs another.

## Worked examples {#examples}

### A laptop with no list {#laptop}

You are profiling a local copy, or a database you are allowed to read from
your laptop, with Docker running. Set nothing:

```
export DATADOUBLE_BOUNDARY=inside
datadouble discover --spec datadouble/crm.yml --output discover
```

The spec needs `runtime: {docker: {}}` so discover can start the model's
container. The first run pulls the image, about 2.5 GB, and the model takes
a few seconds to load. On a laptop CPU, 50 values from each of a few dozen
text columns take a minute or two.

### French or German text {#languages}

The default model reads English. For a database whose free text is mostly
French or German, use `urchade/gliner_multi_pii-v1`, which reads English,
French, German, Spanish, Portuguese and Italian. Check its licence on its
Hugging Face page before you use it.

The span-model image holds one model's weights, so build an image for it.
Pin the model's revision, a commit id from its page on Hugging Face:

```
docker build images/span-model \
  --build-arg MODEL=urchade/gliner_multi_pii-v1 \
  --build-arg REVISION=<commit> \
  --tag registry.example.com/span-model-multi:1
docker push registry.example.com/span-model-multi:1
```

List it on the machine:

```yaml
- name: pii-eu
  kind: builtin
  model: urchade/gliner_multi_pii-v1
  languages: [en, fr, de, es, pt, it]
  image: registry.example.com/span-model-multi:1
```

and choose it in the spec:

```yaml
discover:
  model: pii-eu
```

The image records the model it was built with, so a mismatch between
`model` and `image` fails the run before any value is sent.

### Your organization's own endpoint {#endpoint}

Your organization may already run a model server inside its network, under
its own controls. If it speaks the span-model protocol, list it with a
`url`:

```yaml
- name: corp-pii
  kind: builtin
  model: knowledgator/gliner-pii-base-v1.0
  url: https://pii.internal.example.com
```

Discover then starts nothing. It calls `GET /health`, which must answer
`{"model": "<id>", ...}`, and `POST /classify` with
`{"texts": [...], "kinds": ["person", "address", "location"]}`, which must answer
`{"spans": [[{"start": 0, "end": 5, "kind": "person", "score": 0.9}], ...]}`
with one list per text. Read `images/span-model/server.py` for a complete
server.

A server with a different protocol needs its own adapter. An adapter is a
Python callable registered under the `datadouble.classifiers` entry-point
group, and an entry names it in `kind`. It gets the entry, the spec's
container runtime and a working directory, and returns a context manager
that yields an object with `classify(texts, kinds)`. That object returns
positions, kinds and scores, which discover checks as above.

### A generative model your organization hosts {#openai}

If your organization runs a general-purpose model inside its network, or
uses a hosted model platform its data agreements cover, behind an
OpenAI-compatible API (vLLM, LiteLLM and others speak it, and LiteLLM can
sit in front of a hosted platform), list it with kind `openai`:

```yaml
- name: corp-llm
  kind: openai
  url: https://llm.internal.example.com/v1
  model: example/Llama-3.3-70B-Instruct
  languages: [en, de, fr, es, it, pt]
  key:
    env: DATADOUBLE_LLM_KEY
  concurrency: 4
```

- `url` is the API's base, the part before `/chat/completions`.
- `model` is the id the server lists at `GET {url}/models`. Discover checks
  it there before sending anything, and stops if the server doesn't list it.
- `key`, if the server wants one, says where to read it. With
  `{env: DATADOUBLE_LLM_KEY}`, the job that runs discover sets that variable
  from its CI system's secret store. With `{file: /run/secrets/llm-key}`, a
  Kubernetes Secret is mounted at that path. Discover sends it as
  `Authorization: Bearer ...`. Leave `key` out for a server that wants none.
- Each call asks about at most 40 columns and JSON paths. A wider table,
  such as one whose JSON columns hold many distinct paths, is judged in
  several calls, each with only its own columns' values. Each call also tells
  the server the longest answer it needs, as `max_completion_tokens`, so a
  model that runs on stops instead of tying up the server. A model that
  reasons before it answers, such as Qwen3 with thinking on, spends that
  budget on its reasoning and may never reach the answer: give its entry
  `cap_answers: false`, or turn thinking off on the server.
- `concurrency` is how many tables discover judges at once. A call spends
  nearly all its time waiting for the server, so four at a time judges a
  source about four times as fast. Set it to what the server can take
  alongside its other users; without it, discover judges one table at a time.

Put it first in the list, or have the spec pick it with
`discover.model: corp-llm`.

**What it is sent.** After its last query on the source, discover sends
the model one copied table per call: the table's name, its columns with
their types, its primary key and foreign keys, the JSON paths discover
found in its JSON columns, its sampled rows with each value cut to 500
characters, and more values of any column that was mostly empty in the
sample. A table whose rows run past about 100,000 characters (some 25,000
tokens) is sent in up to three calls with different rows. [Load on the
source](discover.md#load) explains how the rows are chosen, so that they
come from across the table and not only its newest rows.

**What comes back.** The model must answer in a JSON schema whose columns
and kinds are enums: for each column, and each JSON path, a kind (`person`,
`email`, `phone_number`, `address`, `location`, `national_id`,
`payment_card`, `date_of_birth`, `ip_address`, `credential`, `free_text` or
`none`) and a confidence from 0 to 1. The only free field is the JSON
path, and discover drops any verdict whose path it didn't find in that
column, so no value can come back out. It also drops, and counts, any
verdict for a column the table doesn't have, a kind outside the list or a
confidence outside 0 to 1. The server must support `response_format` of
type `json_schema`, as vLLM and most proxies in front of it do.

**What discover does with it.** Discover merges the calls (any call saying
a column is personal makes it so), turns the kind into a suggested rule,
and reports the column as a gap if the spec has no rule for it.
[How sure the findings are](discover.md#findings) gives the details.
`summary.md` lists every verdict under "Judged by the model".

**How long it takes.** One call per table, or up to three for a big one.
On a 70B model, a call takes a few seconds to a minute, so a source of a
few hundred copied tables takes from tens of minutes to a few hours.

Before you list a hosted model, check two things with whoever runs it:

- **Where it runs.** The values go to that server, so it must be inside the
  same privacy boundary as the database. A server on your own network and a
  hosted platform are both inside it only when your privacy and security
  people say so, for a hosted platform through a data agreement that covers
  it ([drawing the boundary](../ci-cd.md#drawing-the-boundary)). Datadouble
  can't check that for you.
- **What it logs.** Proxies and servers often log requests, prompts
  included. Real values in a prompt log are a copy of personal data
  outside the database. Ask for a key whose requests aren't logged with
  their content, or for logging turned off for it.

#### When a call fails on the way {#retries}

A long run meets the odd
dropped connection, a proxy that times out, or a server that's busy (status
429) or briefly broken (5xx). Discover tries such a call again, for an
`openai` judge and for a span-model server alike. With the defaults it waits
5 seconds, then 10, 20, 40 and 80, so a call gets six tries over about two
and a half minutes: long enough to ride out a proxy restart. When a busy
server says how long to wait, with a `Retry-After` header in seconds,
discover waits that long instead, up to `retry_wait_max`. Each retry prints
a progress line naming the table and the try, never the request or the
answer, which could hold values.

A response that isn't JSON is retried too, since it comes from something
between discover and the model, such as a proxy's HTML error page or an
answer cut short. That's different from a model that replies in the wrong
shape: its reply arrives intact, and discover counts it as unreadable
without retrying. Any other HTTP status, such as a refused key or a bad
request, would fail the same way again, so discover doesn't retry it.

When a call still fails after its last try, discover gives up on that table
alone. The table keeps its profile and what the detectors found, and the
summary names it. When three tables in a row fail that way, the server is
probably down, so discover stops using the model for the rest of the run and
still writes its report.

Raise `retries` or `retry_wait_max` for a server that restarts slowly. Set
`retries: 0` to try each call once.

### A CI runner or a Kubernetes namespace {#ci}

A CI job that runs discover inside the boundary works like the laptop. With
`runtime: {docker: {}}`, discover starts the image on the runner's Docker.
Bake the list into the runner's environment, not the job, so the job can't
change what the model is:

```
DATADOUBLE_BOUNDARY=inside
DATADOUBLE_MODELS=/etc/datadouble/models.yml
```

With `runtime: {kubernetes: {...}}`, discover starts the model as a pod in
the runtime's namespace, as it does engine pods. Datadouble's pod must be
able to reach it on port 8080, and the namespace must be allowed to pull the
image.

If you'd rather not start a pod each run, run the server as a sidecar in
Datadouble's own pod and list it by `url`:

```yaml
# the sidecar, in the pod spec
- name: span-model
  image: ghcr.io/datadouble/span-model:latest
  ports:
    - containerPort: 8080
```

```yaml
# the machine's model list
- name: builtin
  kind: builtin
  url: http://127.0.0.1:8080
```

The sidecar needs no network access beyond the pod, and about 2 GB of
memory.

## Which model labelled a column {#which}

`summary.md` has a section, "Labelled by the model", that names the model
and lists each column or JSON path it labelled:

```
## Labelled by the model

Model `pii-en` (builtin, `knowledgator/gliner-pii-base-v1.0`, reads en) read 812 sampled
values inside the boundary and returned only labels. It dropped 0 malformed pieces of its answers.

| Column | Path | Kind | Values | Mean score | Rule |
|---|---|---|---|---|---|
| `app.contacts.notes` |  | person | 31 of 50 | 0.87 | no |
| `app.orders.meta` | `$.shipping.to` | address | 12 of 40 | 0.71 | no |
```

`bundle.json` has the same facts. Its `classifier` field says which model
ran: `name`, `kind`, `model`, `languages`, the number of values it
`checked`, and how many of its answers were `dropped` as malformed. It is
`null` when no model ran. Each column in `tables[].columns` has `labels`, one
per path and kind, with `path` (`null` for a whole column), `kind`,
`checked` (the values the model read), `cut` (how many of those were cut to
2,000 characters first), `hits`, `max_score` and `mean_score`.

A generative model's verdicts go in a section of their own, "Judged by the
model", with one row per column or JSON path: the kind, the confidence,
how many calls agreed, and whether the spec has a rule for it. In
`bundle.json`, `classifier` also says how many tables it `judged` and in
how many `calls`, and each column has `verdicts`: `path`, `kind`,
`confidence`, `agreed` and `calls`. When no generative model judged the
tables, `summary.md` opens with a "**Best effort.**" note instead.

### When a label makes a gap {#gaps}

The model finds a name in almost anything if you let it, so a label alone
makes a column a gap only when it clears two bars:

- its best score, `max_score`, is at least **0.8**, and
- it found its kind in at least **20%** of the values it read
  (`hits` at least a fifth of `checked`).

A `person` or `address` label over both bars makes the column a `high` gap.
Over one bar only, the column is a `review` gap, and the gap names the label
and its best score. Under both, the label stays in the bundle and the
summary, and the column is not a gap unless a detector or its name says so.

Two more rules keep common mistakes out of `high`:

- **Places are never a gap on their own.** A `location` label is reported,
  so you can see the model read the column, but it doesn't make a gap.
- **Short, repeated values are reviewed, not flagged.** When at least 80% of
  a column's sampled values are 32 characters or fewer, and distinct values
  are at most 20% of the sample, a model label makes it a `review` gap at
  most. A column of state or county names looks like that, and it is the
  model's usual false `person`. A column of real names is short too, but
  its values are mostly distinct, so it still makes a `high` gap.

A detector match still makes a gap as it always has. These bars only decide
what a model label adds. The numbers are `LABEL_SCORE`, `LABEL_SHARE`,
`SHORT_SHARE` and `DISTINCT_SHARE` in `datadouble.discover`.

A labelled free-text column gets a suggested `scrub` rule that lists
`person` or `address`, so the build replaces the names and addresses the
same model finds ([scrubbing names and addresses](#scrub)).

## Scrubbing names and addresses {#scrub}

A [`scrub` rule](../anonymization.md#scrub-names) that lists `person` or
`address` has a span model find them during the build's transform stage.
It uses the same list, and chooses from it in this order:

1. the entry the rule names with `model`;
2. the entry the spec's `discover.model` names, so the model that labelled
   a column is the one that scrubs it;
3. the list's first entry, which on a machine with no list is the built-in
   model.

```yaml
anonymize:
  tickets:
    body:
      scrub: [email, phone_number, person, address]
      model: pii-eu                  # optional: an entry of the machine's list
```

The plan names the chosen entry in each rule and lists the entries in
`plan.json`, so the plan shows which model will read each column. The
transform starts each model's server once, the first time a column needs
it, and keeps it until every image group is built. It sends every distinct
value of a column in batches of about 50,000 characters, and prints how
many values and characters it is reading. The heartbeat counts the values
read so far, and a last line says how long it took. Values never appear in
any of these lines.

The entry must be a span model, such as one of kind `builtin`. A
generative model (kind `openai`) judges whole tables and can't say where a
name sits in a value, so the plan refuses it. Unlike discover, a build
never goes on without the model: if its server can't start, or it fails
partway, the build fails, because the copy would keep the names the rule
asked to replace.

The span model reads about 6,000 characters a second on a CPU, in a Linux
container, so a column of 100,000 notes of 2 KB can take some 20 hours. So
list `person` and `address` only on columns that hold names or addresses.

## Errors {#errors}

| Message | Means |
|---|---|
| `DATADOUBLE_MODELS names <path>, which can't be read` | The file is missing or unreadable. Discover stops |
| `<path> (DATADOUBLE_MODELS) isn't a list of models: ...` | The file isn't a YAML list of entries, or an entry has an unknown field. Discover stops |
| `... names <name> more than once` | Two entries share a name. Discover stops |
| `the spec's discover.model names '<name>', which this machine's model list doesn't hold` | The spec chose a model the machine doesn't allow. Discover stops |
| `model '<name>' names <model>, but its server runs <other>` | The image or url runs another model. Discover stops |
| `model '<name>' names <model>, but the server at <url> serves ...` | An `openai` server doesn't list the entry's `model` at `GET /models`. Copy the id it lists. Discover stops |
| `model '<name>' is kind openai, which needs the url of the server that runs it` | An `openai` entry has no `url`. Discover stops |
| `model '<name>': its key can't be read: ...` | The variable or file `key` names is missing or empty. Discover stops |
| `url sends real values, so it must use https:// unless the server is on this machine` | The list gives a plain `http://` address on another host. Use `https://`, or run the server as a sidecar and list it on `127.0.0.1` |
| `labelling with model '<name>' skipped, so free text wasn't labelled and only the detectors ran: ...` | The model's server didn't start or didn't answer. Discover warns and carries on |
| `labelling with model '<name>' stopped at <table>.<column>: ...` | The model failed partway through. Discover labels nothing more and carries on with the detectors |
| `judging <table> with model '<name>' failed, so it has no verdicts: ...` | A call for that table still failed after its retries. The table keeps its profile and detector findings; discover judges the others |
| `judging with model '<name>' stopped after 3 tables in a row failed, the last <table>: ...` | The server is probably down. Discover judges nothing more and carries on without the model |
| `scrub lists person, which only a span model finds, and this machine's model list ... has no entries` | A `scrub` rule needs a model, and the machine's list is empty. The plan fails |
| `scrub lists person, and its model names '<name>', which this machine's model list doesn't hold` | The rule, or `discover.model`, names an entry the machine doesn't list. The plan fails |
| `scrub lists person, and model '<name>' is a generative model (kind openai) ...` | The chosen entry can't mark spans. Name a span model with the rule's `model`. The plan fails |
| `scrub needs model '<name>', which didn't start: ...` | The model's server didn't start during the transform. The build fails |
| `model '<name>' failed after reading <n> of <total> values: ...` | The model failed partway through a column. The build fails |
