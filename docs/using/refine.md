<!-- Copyright (c) 2026- Tight Line LLC -->
<!-- SPDX-License-Identifier: MIT -->

# Running a refine session {#refine}

A pipeline's [survey](../survey-format.md) holds what is known and decided
about its source. Refining it is a conversation: an agent asks the source a
question, proposes a rule, and a person accepts it or asks something back.
All of them need to see the same survey, and their writes must not trample
each other.

A pipeline's survey usually starts with
[`datadouble survey`](survey.md), which records what profiling the source
found and makes a first, unreviewed pass at the decisions. A **refine
session** is the process that carries the work on from there. It holds one
survey's log, serves an HTTP API that people's tools and agents call, runs
[inquiries](../inquiries.md) against the source in the background, and keeps
every change in the log as it happens. This page covers:

1. starting a session, and the options it takes;
2. reaching a session: its one port, tokens and roles, roles within part
   of a survey, signing in through an organization's provider, and TLS;
3. spec files: starting a survey from them, the judge pass over what they
   leave out, and hand edits between sessions;
4. how writes avoid trampling each other, and locks that settle decisions;
5. inquiries, and what happens to decisions when the ground under them moves;
6. working side by side: claims on subjects, and budgets on inquiries;
7. changing, confirming and undoing decisions, sizes and table patterns,
   and accepting what waits in a whole table, schema or database at once;
8. policies, which decide many subjects by one rule;
9. previewing the specs;
10. moving a survey in and out: `refine open` and `refine pull`;
11. the web view, where a person reads the survey and decides;
12. agents, what an owner may let them accept, and the MCP server that lets
    them drive a session;
13. stopping, crashing and carrying on;
14. what a session doesn't do yet.

The [refine session API](refine-api.md) page documents every endpoint.

## Starting a session {#start}

`datadouble refine serve` starts a session on a **state directory**. The
directory holds the survey's `events.jsonl` and the session's lock file,
`session.lock`, and nothing else. A new survey needs its pipeline's name and
how many parts its tables' names have. That follows how the pipeline's
specs name tables: 1 for bare names, such as `contacts`, within the one
database or schema a source connects to, 2 for `crm.contacts`, and so on.
With 2, a spec that names tables bare gives drift nothing it can hold, so
every rule becomes a question:

```console
$ datadouble refine serve --state surveys/crm --pipeline crm --table-parts 2 \
    --spec specs/crm-qa.yml
refine: serving the crm survey at http://127.0.0.1:8750, from surveys/crm (event 1); a person ends the session with POST /close
refine: owner URL, which acts as ana; keep it secret: http://127.0.0.1:8750/?token=ddr_5f0c2a9e41b7d368_...
```

The owner URL carries the owner's token. The [next section](#reach) says
what to do with it.

The session runs until a person closes it through the API, or until it gets
a signal such as Ctrl-C. When it ends, it prints one line saying whether the
session was closed or only stopped, and at which event.

The options are:

- `--state DIR`, the state directory. It is the only option a session always
  needs.
- `--pipeline` and `--table-parts`, to start a survey in a directory that has
  none. For an existing survey they may be left out; if given, they must
  match the survey's header.
- `--spec SPEC`, one of the pipeline's specs. Its sources answer inquiries,
  and the judge model its `survey.model` names answers `verdict` and
  `example` inquiries. Without it, the session takes no inquiries. Running
  inquiries reads real data, so a session with a spec runs only on a machine
  inside the privacy boundary, like `datadouble survey`.
- `--specs DIR`, the directory of the pipeline's spec files, which the
  session compares with the survey each time it opens (next section).
  Without it, a session given `--spec` reads the spec files beside that
  spec.
- `--listen HOST:PORT`, where the API listens, such as `0.0.0.0:8750` for
  every address. The default is `127.0.0.1:8750`, and port 0 picks a free
  port.
- `--tls-cert PEM` and `--tls-key PEM`, a certificate and its key to serve
  TLS with, and `--no-tls` to serve plain HTTP beyond loopback ([TLS](#tls)).
- `--new-owner-token`, to replace the owner's token and print a new owner
  URL, and `--allow-host NAME`, another name clients reach the session by
  ([tokens](#tokens)).
- `--owner`, the person starting the session. It defaults to the
  operating-system user. An owner is a login or address in lowercase
  letters, digits and `. _ @ + -`, checked before the session reads a
  catalog or starts a model, so a container running as a bare uid needs
  `--owner`.
- `--allow-real-preview`, to let the owner see a table's real rows in the
  web view's [row preview](#web-preview). Without it, a preview shows only
  synthetic values.
- `--restart-help FILE`, a Markdown file with this deployment's own steps
  to restart the session. A source's connection variables are read from the
  environment the session started in, so a variable that isn't set takes a
  restart. `GET /survey` says which of each source's variables are set,
  never their values, and the web view shows this file wherever a restart
  is needed. Without it, the web view says only to set the variable and
  restart the server.
- `--workers N`, how many inquiries run at once (default 2), and `--timeout
  SECONDS`, how long each of an inquiry's profiling queries may run (default
  30).
- `--queue N`, how many more inquiries may wait for a worker (default 100).
  Past that, asking another gets `429 Too Many Requests`, and the caller asks
  again once some have ended.

Only one session runs on a state directory at a time. A second one fails at
once and names the first:

```console
$ datadouble refine serve --state surveys/crm
error: another refine session is running on surveys/crm: ana@example.com's, started 2026-12-11T09:00:00+00:00 on http://127.0.0.1:8750 (process 41234); stop it first, or use another state directory
```

The first session writes its owner, start time, address and process into
`session.lock` right after taking the lock. A second session that comes in
that moment, or finds the file damaged, names the survey's open session
from its log instead, with its owner and when it opened, and says no more
only when the log has none.

The lock is an operating-system file lock, which the system releases when the
process ends, however it ends. A session that crashed never leaves a lock
behind.

## Reaching a session {#reach}

A session runs inside the privacy boundary, and the people and agents who
drive it are often outside. Some networks give them no pods and no port
forwarding, only one open port on a machine. A session therefore needs one
port and nothing else: the API, its event stream and everything later
releases add share it. It must be safe to expose that port, so every
request carries a token and, beyond loopback, the connection is encrypted.

### Tokens and roles {#tokens}

Every request needs a token, on every address, loopback included, and no
option turns that off. Listening on loopback alone keeps nobody out: any
program on the machine can reach the port, and so can any web page the
person visits. A page can send a request across sites, or give a name of its
own the address `127.0.0.1` (DNS rebinding) and read the answers. Without
tokens it could propose and close, or run count inquiries to learn facts
about real values.

So a session doesn't trust a caller for where it connects from. Every
request carries a token, and before the token is read it must also pass
three checks, which no page in a browser can:

- Its `Host` names the session. A session answers to `localhost`,
  `127.0.0.1`, `[::1]` and its listen host. Beyond loopback it also answers
  to the machine's own names and to any IP address. `--allow-host NAME` adds
  a name, such as a proxy's or a tunnel's. Any other `Host` gets `421`,
  which is what a rebinding page sends.
- Its `Origin`, if it has one, is the session's own. A page on another site
  gets `403`.
- A `POST` sends JSON, with `Content-Type: application/json`, which a page
  can't send to another site without the browser asking the session first.

The first time a state directory is served, the session makes a token for
its owner and prints it in the **owner URL**. The URL acts as the owner, so
treat it like a password. Opening it in a browser signs the browser in.
Other clients send the part after `?token=` in an `Authorization: Bearer`
header.

The session keeps only each token's SHA-256 digest, in `tokens.json` in the
state directory, readable by its owner only. Tokens therefore survive a
restart, and the owner URL keeps working, but the session can't print the
owner URL again. A restarted session says so instead. Whoever lost the URL
serves the directory again with `--new-owner-token`, which revokes the old
owner token and prints a new URL. A session opened by a new owner, after the
last one was closed, makes the new owner a token the same way.

The owner gives other people and agents their own tokens with
`POST /tokens` ([API](refine-api.md#tokens)), lists them and revokes them.
Each token records who holds it, their kind (`human` or `agent`), an
agent's model and sponsor, its role, who issued it and when it expires.
Every event its holder writes names that actor. A request can't claim to be
someone else, since no request body names its actor.

A token carries one of three roles:

| Role | May |
| --- | --- |
| `owner` | Everything: read, propose, ask and answer, run inquiries, decide, undo anyone's change, change what a lock holds, grant roles and agents' rights, set budgets, close the session, and issue, list and revoke tokens. |
| `decider` | What a contributor may, and also accept, reject, supersede, change and confirm decisions, add and remove sizes and table patterns, undo their own changes, answer questions addressed to deciders, and place locks. |
| `contributor` | Read, propose and amend decisions, ask, answer and withdraw questions, run inquiries, and preview the specs. |

An agent's token is always a contributor's: agents propose, and people
decide, unless an owner lets an agent accept some kinds of decision
([agents' grants](#agent-grants)). An agent acts for a sponsor, a person who
holds a token, and its token works only while the sponsor holds a live one.
Revoking a person's last token cuts off the agents acting for them too. A
token for another person or an agent lasts 7 days unless the owner asks for
another time, up to 90 days. The owner's own token doesn't expire.

### Roles within part of a survey {#roles}

A token's role holds everywhere in the survey. Often a person should decide
only part of it: the team that owns the leads tables decides those, and
proposes elsewhere. An owner gives that with a **role grant**,
`POST /grants/roles` ([API](refine-api.md#post-grants-roles)), naming the
person, the role, and `within`, the subjects it holds in:

```json
{"holder": "ben@example.com", "role": "decider", "within": ["crm.leads"], "reasoning": "Ben owns the leads tables.", "if_version": 88}
```

Each entry in `within` is a subject key, or a glob of keys such as
`crm.leads.*`. It holds for each subject it matches and for everything
inside one, so `crm.leads` covers the table and its columns, and
`crm.leads.*` the columns only. Without `within`, the role holds in the
whole survey. A role grant adds to the role the person's token or sign-in
carries and never takes it away, so a decider's token stays a decider's
everywhere. Grants match the person by their actor id, so they hold however
the person signs in.

A role grant is an event in the survey, `role.granted`, unlike a token,
which lives in one state directory. So it travels with the survey: a
session opened from the committed survey on another machine knows who
decides what before anyone has a token there. The owner revokes a grant
with `POST /grants/{id}/revoke`. `GET /access` lists every grant, and
`GET /me` lists the caller's own.

### Signing in through your organization's provider {#oidc}

Handing every person a token works for a few people. An organization with an
OpenID Connect provider, such as its single sign-on, can let people sign in
with it instead. `--oidc FILE` names a **sign-in file**, which says who the
provider is and who may sign in:

```yaml
issuer: https://login.example.com
client_id: datadouble-refine-crm
client_secret_env: REFINE_OIDC_SECRET
redirect_url: https://refine.example.com/oidc/callback
people:
- email: ana@example.com
  role: owner
- email: ben@example.com
  role: decider
- subject: "248289761001"
  actor: carol
```

The provider's `issuer` must be an `https` URL. The session reads its
discovery document, at `/.well-known/openid-configuration` under the
issuer, the first time someone signs in, so a provider that is down doesn't
stop a session from starting. The session reads the client secret from the
environment variable `client_secret_env` names, never from the file, and
refuses to start if that variable is not set. A public client leaves
`client_secret_env` out. Register the session with the provider with the
redirect URL `https://<session>/oidc/callback`. The session works it out
from the address a browser used, so set `redirect_url` when a proxy or
tunnel puts the session at another address.

A person opens `/oidc/sign-in`, signs in at the provider, and comes back
signed in, as with an owner URL: the browser's cookie holds a sign-in for
at most 12 hours, which ends when the browser signs out or the session
restarts. The session checks the ID token's signature against the keys the
provider publishes, and its issuer, audience, expiry and nonce. It then
looks the person up in `people`, by the token's `subject` or by an `email`
the provider has verified, matched without regard to case. A person found by
email acts as that address unless `actor` says otherwise. A person found by
subject must have an `actor`. Each person gets the `role` the file gives
them, a contributor's by default, and the survey's role grants add to it as
they do to a token's. Someone the provider signs in but the file doesn't
list is refused. Only people sign in this way: agents keep their tokens.

### TLS {#tls}

A session on loopback serves plain HTTP: the traffic never leaves the
machine. Beyond loopback it serves HTTPS:

- With `--tls-cert` and `--tls-key`, it uses that certificate, such as one
  the organization's certificate authority signed. Clients then trust it as
  they trust any other site.
- Without them, it makes a self-signed certificate in `tls/` in the state
  directory and prints its SHA-256 fingerprint. The certificate is kept, so
  the fingerprint stays the same across restarts until it is a week from
  expiring, a year after it was made. A browser warns about it: compare the
  fingerprint the browser shows with the one the session printed before
  going on. Other clients can trust `tls/cert.pem` itself, copied from the
  machine, such as with `curl --cacert cert.pem`.

```console
$ datadouble refine serve --state surveys/crm --listen 0.0.0.0:8750
refine: serving the crm survey at https://survey-host:8750, from surveys/crm (event 41); a person ends the session with POST /close
refine: TLS certificate SHA-256 fingerprint (self-signed, in the state directory): 2A:6A:50:EE:...:B5:B9
refine: the owner URL printed when this state directory was first served still works; serve with --new-owner-token to replace it
```

`--no-tls` serves plain HTTP beyond loopback, and the session prints a
warning, since tokens and the survey then cross the network unencrypted.
Use it only behind a tunnel or proxy that encrypts the connection itself.

### Through a tunnel {#tunnel}

When no port can be opened at all, a tunnel can carry one: an SSH local
forward such as `ssh -L 8750:127.0.0.1:8750 survey-host`, or a tunnel
service the organization runs. Leave the session on loopback, and clients
reach it at their end of the tunnel with the same tokens. An SSH forward
keeps the name `localhost`, whatever the port. A tunnel service that gives
the session a name of its own needs that name in `--allow-host`. A browser
signs in at the tunnel's address, since its cookie belongs to the host it
was set on.

The cookie is named for the port the browser reaches, such as
`datadouble_refine_8750`, so two sessions forwarded to one machine keep
separate sign-ins. Browsers send a host's cookies to every port on it,
though, so any other web server reachable at the same name, such as
another forward to `localhost`, receives the cookie too. The cookie holds a
sign-in that lasts at most 12 hours and ends when its token is revoked, not
the token itself; sign out with `POST /sign-out` when done
([API](refine-api.md#post-sign-out)).

A proxy that serves the session over HTTPS and talks plain HTTP to it,
such as a tunnel service's or a load balancer's, works the same way. Give
its name with `--allow-host`. The session then also takes a browser page's
`Origin` of `https://` and that name, which a page served by the proxy
sends even though the request reaches the session as plain HTTP, and marks
the browser's cookie `Secure`. Only names given with `--allow-host` get this:
the session never takes an `https://` origin for its own plain-HTTP
address.

## Spec files and hand edits {#from-specs}

Each time a session opens with the pipeline's spec files, it reads every
`<pipeline>-*.yml`, `.yaml` and `.json` file in their directory and runs
[drift](../survey-rendering.md#drift): it compares the files with what the
survey renders, and proposes every difference, as the `unknown` actor, since
nobody knows who chose them or why. Whatever a survey can't hold becomes a
question. That serves two cases: a pipeline whose specs were written by hand
and which has no survey yet, and a hand edit made between sessions.

### Starting a survey from its specs {#start-from-specs}

A pipeline whose specs were written by hand already has decisions: its
owner made them when writing the files. Asking the owner to accept each one
again would only slow them down. So when a session starts a new survey with
`--spec` and the pipeline's spec files, it takes the specs as they are:

```console
$ datadouble refine serve --state surveys/shop --pipeline shop --table-parts 1 \
    --specs specs --spec specs/shop-qa.yml
refine: started the survey from 2 spec files and the catalog's 41 tables: ana accepted 312 decisions as the specs make them, and 0 proposals wait for a person
```

Before it serves anything, the session:

1. Reads the live catalog of the spec's sources, with catalog queries only,
   and records the structure of every column of every table. The survey
   then names the whole database, not only the tables the specs mention.
2. Runs drift, which proposes every setting the files hold.
3. Records each spec file's name and hash in a `spec.adopted` event, and
   accepts, as the owner, every proposal drift made, with the reason "in
   the spec the survey started from". Each acceptance cites the
   `spec.adopted` events as its evidence.
4. Adopts what the specs say by saying nothing. Every table in the catalog
   that no spec excludes or copies without rows is kept, and every column
   of a kept table that no spec gives a rule, or allows findings in, keeps
   real values (`keep_real`).

The decisions are the specs' own, so rendering the survey gives back the
spec files byte for byte, comments and all. Still, nobody looked at them in
a session, so each reads as **adopted**, not reviewed, until a person
confirms it (see [changing and undoing](#change)). They count apart from
the unreviewed decisions a `survey` run accepted. A kept table and a column that
keeps real values are what a spec says by leaving them out, so rendering
writes no line for either.

Some things stay for a person to decide. Drift's questions stay questions,
and nothing is adopted for a subject drift asked about. Rules for a JSON
column and for a path inside it, and a size that extends one that wasn't
adopted, stay proposals. A pattern in `exclude.tables` or `structure_only`, such
as `"tmp_*"`, is adopted as a decision on the pattern itself
(`pattern/tmp_*`), not one per table. A table it matches gets no decision
of its own and is neither kept nor judged: it takes the pattern's
disposition, as a build does. A table whose name doesn't fit the survey's table parts, or
whose name in the survey another table shares, is left out, and the
session says which.

Only a new survey does this, and only once. Later sessions on the same state
directory run drift alone, as the next section describes. A session with
`--specs` but no `--spec` can't read the catalog, so it runs drift alone too,
and a person accepts each proposal.

A new survey's first open is written whole or not at all. The session holds
the whole start in memory, header, catalog, drift and adoption, and writes
it to `events.jsonl` in one step, as a new file renamed into place. A
session that fails or is killed before that step leaves no log behind, so
serving the state directory again simply starts the survey over. There is
never a survey that adopted half its specs.

### The judge pass {#judge-pass}

A survey started from its specs keeps real values in every column the
specs give no rule, and nobody has looked at those columns yet. So right
after it starts serving, the session runs a **judge pass** in the
background, as the `session/survey` actor. For each table the survey keeps
that has such columns, or columns with no handling at all, it does what [`datadouble survey`](survey.md) does:
it profiles the table, runs the PII detectors over its sample, and has the
judge model that `survey.model` names, or the first model in
`DATADOUBLE_MODELS`, read it.

Each table is one `survey` inquiry, asked and ended by the session. The
inquiry names the columns it judges, and its facts cite the inquiry and
cover only those columns: the ones that keep real values by default, and
the ones with no handling yet. A column an `after_transform` hook declares in its
`rewrites` isn't one of them: the hook handles it, so the pass neither
judges it nor proposes a rule for it, and the subject shows the hook as
`rewritten by hook N` (see [hooks](#hooks)). Where the evidence shows something keeping real values
doesn't protect, the pass proposes the rule `datadouble survey` would
choose, resting on the facts, without accepting it. The column then shows as
unresolved, with the specs' `keep_real` still current, until a person
decides. Where the evidence shows nothing, the pass writes the facts and
proposes nothing.

When the session starts, the pass also records a `reference` fact for each
foreign key the source's catalog declares and the survey doesn't hold yet. The
web view's Connections tab draws them. Many databases declare few of the
references their tables really have, so the pass then
[looks for the rest](#finding-references).

The pass judges one table fewer at once than the judge model's
`concurrency` allows, so a `verdict` or `example` inquiry a person asks
finds the model free rather than waiting behind the whole pass. A model
that takes one call at a time is shared with the pass call by call. Each
table opens its own connection to the source, so other inquiries keep
running beside it. Without a judge model, the pass profiles one table at a
time and runs only the detectors.

`GET /survey`'s `judge_pass` says how far the pass has got: its state, the
tables and columns judged out of the total, the tables that failed, the
judge model, and the latest errors. The state is one of:

- `starting`, while it reads the catalog;
- `running`;
- `waiting for the judge`, while the judge model seems down (below);
- `waiting for its budget`, while the `session/survey` budget is used up
  ([budgets](#budgets));
- `done`, once every table has been tried;
- `stopped`, when the session stopped first;
- `failed`, when the pass couldn't go on, such as when it couldn't read the
  catalog. The next start tries again.

The web view shows it in the bar at the bottom while it runs, with the counts
when you point at it. A survey that `datadouble survey` made has its columns
judged already, so its pass only looks for references and proposes sizes. A
survey that keeps no table with its rows has no pass, and `judge_pass` is
`null`.

A pass can take hours on a large database, and the session stays usable all
the while. A judge model that goes away for a while doesn't end it. A table
whose call to the model fails goes to the back of the line and gets another
turn, up to three in all, while the model answers other tables. When calls
for three tables in a row fail and none succeeds, the pass takes the model
to be down: it waits a minute, then two, then four, up to ten minutes
between tries, and carries on as soon as a call succeeds. No table loses a
turn while it waits.

A table that fails for any other reason ends its inquiry as `failed`, and
the pass moves on. Its error quotes nothing from the source; the session's
own output, inside the boundary, says what went wrong. A restarted session
carries the pass on by itself: a column an answered `survey` inquiry judged
is done, and every other column it would judge is judged again. A table cut
off partway through writing its answer writes no fact twice when it is
judged again: a fact the survey already holds is reused.

A done pass keeps watching. When the survey changes so that a column needs
judging, the pass judges that column's table again, for the new columns
only, and `judge_pass` counts it among the tables. That happens when a
person keeps a table a removed [table pattern](#change) excluded, keeps a
table the specs copied without rows, or a column's handling goes back to
keeping real values. A column already judged isn't judged again, so
adding a table pattern judges nothing. A table a pattern excludes or copies
without rows isn't judged at all, since its copy holds no rows; no table a
person kept with rows is ever under such a pattern (see [changing and
undoing](#change)). That holds for a pattern added while the pass runs,
too: a table it takes out is dropped before its turn, with no call to the
judge, and leaves the count. Removing that pattern lets it be judged once
it is kept.
A table that failed waits for the next start, as before. The pass reads the
sources' catalogs and the spec files' hooks once, when the session starts,
since neither changes while it runs; a restart reads both again, so a
column a changed hook no longer rewrites is judged then.

### References and sizes {#finding-references}

A size smaller than the whole database starts from some rows and follows
references to the rest, so it can only be as good as the references the survey
knows. Applications often keep them in their code and declare none. The judge
pass therefore looks for undeclared references in every table the survey keeps,
once it has judged its columns. Each table is one `connections` inquiry, which
only the session asks.

**Finding them.** Column names suggest parents: `customer_id` suggests
`customers`, and `billing_customer_id` suggests `billing_customers`, or else
`customers`. `parent_id` suggests the table itself, and a table called `parents` if
there is one. A database with a schema for
each tenant has the same table many times over, so a table in the column's own
schema comes first. When only other schemas have one, the pass suggests it if
there is just one.

A pair such as `subject_type` and `subject_id` can refer to several tables. The
pass reads the type column in up to 1,000 rows and matches each different value to
a table. It writes a value down only when all of it is a class or table name, such
as `Order`, since a type column can hold anything. The module in `Shop::Order`
counts as a name when the schema or the database is called that, when it is one
that web frameworks use, such as `App\Models`, or when two different tables are
named with it. The pass counts the rest without quoting them. When a type seems to
name a table but can't be quoted, and nothing else about the column holds, the
session asks you which tables it refers to. It also asks when the source couldn't
read the types.

It then checks a sample of the column's values against the suggested parent's key, and records how many matched as a `reference` fact. Small
whole numbers match almost any key that counts up from 1, so matching values
alone never suggest a reference that no name does.

A type can be so rare that none of its rows are in the sample. The proposal still
includes the table it names, and says that its keys are unchecked.

**Weighing them.** The judge model sees the table's columns, each possible
reference with its counts, and the parents' columns. It never sees a value here.
It says what each row is to the row it refers to, and why:

- `part`: the row belongs to its parent, as an order's items belong to the order;
- `record`: the row records something about its parent, as an audit log does;
- `mention`: the row only names it, as `approved_by_id` names a person;
- `none`: it isn't a reference, although values match.

It can also name a parent for a column whose name suggests none, such as
`sender_id`. The session checks that guess against the source like any other. The
answers are `tie` facts. What an agent found in the application's code and wrote
as a proposal goes to the judge as evidence, and the pass never proposes over it.

`datadouble survey` accepts some references by their names and values alone. When
the judge calls one of those a coincidence, the session asks you which is right,
and until you decide no size follows it down. When you, your
spec, a policy or an agent you allowed to decide accepted a reference, the judge
can't call it a coincidence. It still says whether the rows are part of the parent.

**Proposing them.** The pass proposes a `relations` decision where at least 80%
of the values matched and the judge calls it a reference. Without a judge model it
needs 95%, and only names settle the tie: a table named like a log holds records,
and a column such as `created_by_id` is a mention. A person decides each one, and
the pass doesn't propose again what a person turned down.

A source that doesn't enforce a reference often has rows whose parent is gone. The
proposal says how many of the sampled values name such a row. A build fails on
them, so give the reference an `on_missing` before you accept it, or clean the
source.

**Proposing sizes.** Once the references that are declared or accepted single out
a [core table](survey.md#sizes), the pass counts its time windows on the source
and proposes the same sizes `datadouble survey` does. It waits until nobody has
decided anything for 20 seconds, so accepting several references ranks the tables
once. While people go on deciding, it waits five minutes at most, then goes by what
is decided and replaces the sizes later. The judge
weighs an accepted reference first if it hasn't yet, such as one an agent found.
That doesn't read the source again. Ties decide what each size does:

- It follows a reference down only to rows that are `part` of the parent. Following
  down to a log could bring in most of the database.
- A `mention` in a column that can be empty gets a fallback: the copy clears it
  where it lacks the row. So a copy of last month's orders doesn't bring in every
  person who ever approved one.
- Everything else keeps the rows that the copied ones need.

A size's settings list these references as tick boxes, each with the judge's
reason and [what it adds](#largest-tables). When later decisions change the
ranking, the session replaces the sizes it proposed. It leaves alone a size a
person accepted, and doesn't propose one again that a person turned down.

### Hand edits between sessions {#hand-edits}

A hand edit made between sessions, such as someone changing the dev size's
seeds in `shop-dev.yml`, is the second case. At the next open, drift
proposes the edit as a decision by the `unknown` actor. Until a person
decides it, rendering keeps what the file says, so the edit is never undone
without someone choosing to undo it.

Drift proposes nothing that already has an open proposal with the same
choice, and asks no question that is already open. Nor does it propose again
a value a person turned down: when a file still says what drift last
proposed for a setting, and a person rejected that proposal or superseded
it, the file hasn't changed since, and drift leaves it. A file that changes
to another value, or back to an older one, is proposed again. So opening a
session again on unchanged files writes nothing new, even when the survey
has moved on from what the files say. A directory that holds none of
the pipeline's spec files is refused.

### Hooks {#hooks}

A spec's [hooks](../anonymization.md#hooks) run SQL of their own, and an
`after_transform` hook declares the columns it rewrites in `rewrites`. The
build takes that list on trust. A session doesn't: when it starts, it reads
every hook of the spec files with a SQL parser for the source's engine and
checks each `after_transform` hook against its declaration. The check is one
of three:

- `matches`, when every column the script rewrites is declared;
- `writes_undeclared`, when the script rewrites a column `rewrites` doesn't
  name;
- `unanalyzed`, when the parser can't tell what part of the script does,
  such as a call to a stored procedure, a dynamic `EXECUTE`, a `MERGE`, an
  upsert or a function it doesn't know.

`GET /hooks` lists each hook with its file, stage, its number in that stage
from 1, its `name` if the spec gives one, its check, the columns it writes,
the undeclared ones, the declared ones it never writes, and the statements
the parser couldn't read. Each column a hook declares counts as handled by
it: the judge pass leaves it alone, and the column's subject lists the hook
under `rewritten_by`. A declared column the script never writes is only
listed when the parser read the whole script, since an unread statement may
be the one that writes it. A `before_load` hook runs before any row is
copied, so it rewrites nothing and has no check.

The session can't read what the parser couldn't, but a judge model can
make a guess. When the session has a judge model that reads hooks, it hands
each `unanalyzed` hook to the model in the background, once the session
serves, with the columns of each table whose name the script holds. The
answer shows under the hook's `judge` in `GET /hooks`: the columns the model
thinks the script rewrites, or `failed`. It is a suggestion kept in memory,
never a fact, and a restarted session asks again.

Some hook statements are rules in disguise: an `UPDATE` of one column of one
table to one constant, such as `UPDATE crm.contacts SET status = 'active'
WHERE status = 'admin'`. The session proposes a rule that does the same for
each one, citing the statement as evidence. A rule shows with the spec's
other rules, where people and the PII scan can see it, and SQL in a hook
doesn't. `NULL` for every row
becomes the `null` rule, any other value for every row the
[`fixed`](../anonymization.md#fixed) rule, and a value for some rows an
`expression` with the statement's condition as its `where`. When a person accepts the
proposal, or saves the same rule on the column by hand, the column's rule
cites the statement, and rendering takes the statement out of its hook and
drops a hook left with no statement. The
other statements of the hook stay, and the hook is written again with its
script as a literal block (`sql: |`). Until a person accepts, the hook
renders as written.

The web view's Hooks area shows what became of each such statement: **Suggested as
a rule** while its proposal waits on the column, **A rule** once the column's
rule cites it, and **Still a hook** when the proposal was
turned down or its rule later changed. A kept statement has a **Replace with a
rule** button for a person who decides on the column: it gives the column
the statement's rule, citing the statement, even when the column already
has that rule, as `POST /changes` with the statement as `hook` evidence
does. When the column's JSON paths have rules, the button gives way to
the reason the session would refuse it. The area's count is the
hooks that write a column they don't declare, or have a statement whose
proposal waits.

Undoing it before the specs are written is superseding the rule: the
statement comes back. Once a render has written a spec without the
statement, the file no longer holds it, and the rule is what anonymizes the
column. The decision's evidence keeps the statement's text, so the history
says where the rule came from. The session proposes a statement once:
rejecting the proposal, or superseding the rule, doesn't bring it back at
the next start.

The session checks hooks when it starts, which is when it reads the spec
files. A hook edited while a session runs is checked at the next start.

## Writing without trampling {#versions}

Several people and agents write to one survey at once. Each of them reads
some state, thinks, and writes a change. If someone else changed the same
subject in between, the change may rest on something no longer true.

Every subject therefore has a **version**: the sequence number of the last
event about it. Every write names the version its writer read, as
`if_version`, along with its `reasoning`. If the subject has moved on, the
session refuses the write with `409 Conflict` and returns the events the
writer missed. The writer reads them, decides again, and retries with the
new version. Writes to different subjects never conflict.

Questions about the survey as a whole, and closing the session, use the
survey-wide version: the sequence number of the last event that has no
subject.

Each write returns the event it caused, the events the session wrote because
of it (see the next section), and the subject's new version.

## Locks {#locks}

Some decisions are settled after a long discussion, and nobody should undo
them in passing. A **lock** says so. Deciders lock where they decide,
owners lock anywhere, and an agent locks where an owner's grant lets it.
`POST /locks` ([API](refine-api.md#locks)) names one of:

- an accepted `decision`. The lock holds its channel while the decision is
  accepted there;
- a `subject`, which the lock holds with everything inside it, on every
  channel, so locking `crm.leads` settles the table and all its columns;
- a `policy`, by its id, which the lock records with no subject.

Every lock gives its reason. While it holds, only its locker and the
survey's owners may change what it holds. Anyone else's proposal there is
written as a question to the locker instead of a decision. The question
quotes the proposed choice and the proposer's reasoning, so the locker can
answer it, lift the lock, or make the change. Amending, accepting or
superseding a decision a lock holds answers `423`.

The locker or an owner lifts a lock with `POST /locks/{id}/lift`. A lock an
agent placed is marked as an agent's, and any person who decides where it
holds may lift it too. Locks are events, `lock.placed` and `lock.lifted`, so
they hold in every later session. `GET /access` lists them, and each
subject's summary lists the locks that hold it.

## Inquiries and stale decisions {#inquiries}

`POST /inquiries` asks the source a question. The session records an
`inquiry.asked` event, answers `202 Accepted` at once, and runs the inquiry
in the background. Each inquiry opens its own connection to the source that
holds its table, with the source's read-only, time-limited profiling session,
and closes it when it ends. When the inquiry finishes, the session appends
its facts, written by the actor who asked, and an `inquiry.ended` event that
lists them. A failed inquiry ends with an error message in Datadouble's
words, which quotes no value. `GET /inquiries/{id}` shows an inquiry's
status, and while the session runs, its whole answer.

An answer can disagree with an earlier one. When a new fact answers the same
question as an older fact, such as the row count of the same table under the
same condition, and gives a different answer, the session marks the older
fact contradicted. An `example` never contradicts anything, since each one
is a new value the judge invents.

A decision rests on the facts and decisions it names in `rests_on`. When one
of those stops holding, because a fact is contradicted or a decision is
superseded, the decision itself doesn't change. The session instead flags it
stale and asks its decider about it:

```text
The handling decision on crm.contacts.email that ana proposed at 2026-03-02 14:05 UTC rests on the sizes decision on size/qa that ben proposed at 2026-03-01 09:30 UTC, which is no longer current (the sizes decision on size/qa that ben proposed at 2026-03-04 16:10 UTC replaces it). Does it still hold? Accept it again to keep it, or propose another and supersede it.
```

The session's refusals and questions name a decision, fact, question or
lock this way, by what it is about, who made it and when, never by its
number in the log, so a person reading them in the web view knows which one
is meant.

The question goes to whoever accepted the decision, or for a proposal, to
whoever proposed it. When that was the session or the `unknown` actor, it
goes to the session's owner. A new decision can't rest on a fact that is
contradicted or a decision that is superseded.

## Working side by side {#side-by-side}

Versions keep two writers from trampling each other's writes. They don't
keep two drivers from doing the same work: two agents can each spend half
an hour on the same table and propose the same rules. And every inquiry
reads production data, so a driver stuck in a loop can read far more of it
than anyone meant. A session has two tools for this, claims and budgets.

When two drivers do reach the same answer, the second doesn't add a
proposal of its own. A proposal that makes exactly the choice an open
proposal on the same subject and channel makes is written as
`decision.supported`: its author joins that proposal's supporters, with
their reasoning and evidence kept on the event, and the subject still has
one proposal to decide. Its proposer, or someone already supporting it,
proposing it again is refused; amend it instead. The proposal's own
`rests_on` stays as its proposer gave it.

### Work claims {#claims}

A driver about to work through a subject **claims** it with
`POST /claims`, optionally with a `note` saying what it is doing. The claim
covers the subject and everything inside it, so a claim on a table covers its
columns and their JSON paths. Another actor who then claims the same
subject, one inside it, or one that holds it, gets `409 claimed`, with the
claim: who holds it, since when, and when it expires. It can pick another
subject, or ask the claimant a question.

Claims are advisory. A claim refuses only other claims, never a write, so a
person can still decide a claimed subject, and an agent that never claims
anything works as before. What a claim adds is visibility: `GET /survey`
and `GET /claims` list every live claim, `GET /subjects/{key}` shows the
claim that holds a subject, and the event stream sends the list whenever
it changes. A person reading the survey sees that proposals may be on their
way.

A claim lasts 30 minutes. Claiming the subject again renews it, and so does
every event its claimant writes about the subject or anything inside it: a
proposal, a question, an inquiry. So a driver that keeps working keeps its
claim, and one that crashed or wandered off loses it half an hour after its
last write. `POST /claims/release` ends a claim early. The claimant releases
its own, and the owner can release anyone's.

Claims live in the session's memory only. They aren't events, they are not
in the survey a pull takes, and a restart forgets them. A claim says what
someone is doing now, which is no use to the next session.

### Inquiry budgets {#budgets}

The owner can give each actor a **budget**: how much its inquiries may use
in any hour. A budget has three limits, any of which may be left out:

- `inquiries`, the inquiries it asks;
- `rows`, the rows its inquiries read from the source;
- `judge_calls`, its inquiries' calls to the judge model.

The owner sets one with `POST /budgets`. A budget with a `holder` is that
actor's own. A budget with no holder is the default, which applies to every
person and agent without one of their own. Sending no `budget` removes one:
the holder falls back to the default, and the default to no limit. A new
session has no budgets, so nothing is limited until the owner says so.

```json
{"holder": "survey-agent", "budget": {"inquiries": 60, "rows": 20000, "judge_calls": 30}, "reasoning": "An agent's first day on the production replica.", "if_version": 12}
```

The session checks the budget when an inquiry is asked. If any limit is
used up, it refuses the inquiry with `429 over_budget`, naming the limit,
how much was used and when it frees up, and writes nothing. It never queues
an inquiry to run later. Rows and judge calls are charged as the inquiry
reads and calls, so their total is known only once it has run. The inquiry
that crosses a limit finishes, and the next one is refused.

The hour slides. Each charge counts for an hour from when it was made, so a
limit frees up as the oldest charges age out, not all at once on the hour.
The `resets_at` in the error, and the `Retry-After` header, say when enough
has aged out to ask again. A limit of 0 never frees up until the owner
raises it.

The judge pass spends a budget too, as `session/survey`. Its budget is its
own: the default never applies to it, since the pass is the session's work,
not a driver's. Each table's `survey` inquiry counts as one inquiry, with the
rows profiling reads and the judge calls it makes. When its budget is used
up, the pass doesn't fail: it waits, as `waiting for its budget`, and carries
on once the budget frees up or the owner raises it.

`GET /budgets` shows every budget: the default, and for each actor that has
a budget of its own or used anything in the last hour, and always for
`session/survey`, its budget, where it comes from, what it used in the last
hour, and which limit it has used up, if any. Any caller may read it, so an
agent can see how much it has left.

Budgets are `budget.set` events in the survey, so they outlast a restart and
travel with the survey when it is pulled and opened again. What each actor
used is kept in memory only, so a restart starts every actor's hour afresh.

## Changing, confirming and undoing {#change}

A person who decides at a subject, a decider there or an owner, can change
its decisions, not only accept or reject a proposal. `POST /changes` gives a subject a new choice in one
request: the session proposes it, supersedes the current decision and
accepts the new one together, so the subject is never left without a
decision. A column nobody has decided takes its first decision the same
way. A reason is optional for a change, an acceptance and a confirmation,
since a choice often speaks for itself; it is kept with the decision when
given.

Sizes and table patterns are subjects like any other, so adding one is a
change on it (`POST /sizes`, `POST /patterns`), and removing one supersedes
its decision. A size another size extends can't be removed until that one
changes. While a person types a new glob, `GET /patterns/preview` says
which of the survey's tables it would match, exactly as a build would, and
which of them a spec keeps by name: one a size seeds, one with a column a
rule anonymizes, or one a person decided to keep. A pattern that excludes
such a table takes it out of the copy all the same, as a build matches
every table a pattern names, whatever its own decision says.

So a table a person decided to keep with rows and a pattern that would
exclude it, or copy it without rows, can't both stand. Whichever comes
second is refused, and the refusal names the other: adding or accepting
such a pattern names the kept tables it matches, and keeping such a table,
by a change or by accepting a proposal, names the pattern. Narrow the
pattern, or change those decisions, first. An undo that would bring the
two together is refused the same way. A keep adopted from the specs, or
one the session accepted itself, doesn't count, since nobody chose it over
the pattern. The web view shows the refusal in the pattern form, above
**Add pattern**.

A table a pattern covered may have no disposition of its own, since the
pattern decided it. Removing the pattern would leave such a table to be
copied whole, which nobody chose, so the session asks about each one: a
question on the table, to whoever removed the pattern, to keep it, exclude
it, or copy it without rows. A table another pattern still covers isn't
asked about. Once the table has a disposition, its own or another
pattern's, the session answers the question itself, saying which decision
settled it. Undoing the removal puts the pattern back, which covers the
table again and so answers the question too.

The survey asks a question when it can't settle a table's disposition or a
column's handling on its own, such as a column the judge read as personal
but couldn't decide, or a table nothing has written to for a year. When a
person accepts or confirms a decision on that subject's disposition or
handling, by a change, an accepted proposal or a confirmation, that
decision is the answer: the session answers the survey's open questions on
the subject, naming the decision. A spec can also leave a question, when it
gives one subject two rules, such as a JSON path written once as `$.a.*.b`
and once as `$.a[*].b`, or two sizes that handle a column differently. That
question offers each rule as a button: someone who decides there picks one,
which sets it and answers the question, and anyone else proposes it. Until
then the page says **2 rules to choose from**, since a build uses the
spec as written. A person's decision on the subject answers such a question
too, whichever rule they choose. A spec gives a column a rule for all of
it, such as a fixed value or a fake, or rules for its JSON paths, never
both, so the session refuses a rule for a column while paths inside it
have rules, and a rule for a path while its column has one. It refuses an
undo that would bring such a pair back, a batch skips the second of a pair
it would accept together, and a policy leaves alone a subject whose column
or paths already have a rule. Keep the paths' rules, or set the paths or
the column to keep real values first: those stand beside either. A rule
for all of a column answers the survey's and the spec's questions on the
paths inside it.
Keeping the column's real values leaves its paths' rules, and their
questions, as they were. Questions people and agents asked stay open,
since only their asker knows what would settle them. An undo answers
nothing, and undoing the decision leaves the answer in the log, where the
history shows the decision it names was later undone.

A person's decision also closes the other proposals on its channel. When a
person accepts or confirms a decision on any channel of a subject, the
session rejects every other open proposal there, so a proposal nobody acted
on doesn't stay open beside the decision that replaced it. The rejection
says whether the person decided the same or otherwise, and names their
decision. So a column the survey proposed to fake, and that a person set to
null instead, shows as null with nothing waiting. A session's or an agent's
decision closes nothing, since no person has seen the proposals it would
close, and neither does an undo. Proposals on the subject's other channels
stay open.

Confirming says an accepted decision a person didn't accept looks right:
one adopted from the starting spec, or one the session or an agent
accepted. It writes a `decision.confirmed` event and changes nothing in the
spec, and the decision reads as reviewed from then on. Accepting an adopted
decision again is refused, since confirming is how a person says they
looked; a stale one is still accepted again, as any stale decision is. A
person may also accept a session's or agent's acceptance again, as the
web view's **Confirm** on a single row does, which makes the decision theirs.

Every change a person made in the session can be undone, newest first.
`GET /changes` lists them, each with what it replaced and whether it can
still be undone, and `POST /changes/{id}/undo` undoes one. Undo removes
nothing from the log. It writes new events that put back what was there:
the decision a change replaced is current again, exactly as it was, an
acceptance or a rejection of a proposal leaves it a proposal again, and a
confirmation is taken back. Only
the person who made a change, while they still decide at its subject, or the
session's owner, can undo it, and a [lock](#locks) binds an undo as it binds
the change. A
later change on the same subject blocks the undo until it is undone itself, and
so does the session moving the decision on in the meantime, such as its
judge pass superseding it. Accepting a decision that was already accepted,
to reaffirm it or review a session's acceptance, can't be undone, since
there is nothing to put back: change the decision instead.

## Accepting what waits in bulk {#batch}

After a survey of a large database, most subjects wait for nothing but a
click. The survey's own decisions are unreviewed and need a confirmation,
and proposals, from the survey or from an agent, need an acceptance.
Reading a table and agreeing with every proposal in it should be one step,
not one click a row. A **batch** is that step: one **Accept all…** over
a table, a schema or a database (`POST /accept`).

A batch takes two separate actions, and a person ticks either or both:

- **Accept the proposals.** Each subject's open proposal becomes its
  decision, whoever proposed it, the survey or an agent, since both are AI.
- **Confirm the unreviewed decisions.** Each decision the session or an
  agent accepted is confirmed: the spec doesn't change, and the decision
  counts as reviewed. A table nobody decided is kept, and a column the
  judge found nothing personal in keeps its real values, as a build would
  do with them, now as the person's decision.

The batch covers every table, column and JSON path inside its scope, and
takes only what the web view's tree shows: its search, the statuses it
shows and its **Changed since** filter narrow the batch as they
narrow the tree, and the dialog says which apply. It leaves
alone, and names in its preview, each subject with an open question or a
stale decision, each where the person doesn't decide or a lock holds it,
and each proposal it can't simply accept: one of several that compete for
a channel, one that would replace an accepted decision, a `public_data`
proposal with no reason given, and a keep a table pattern overrides. A
column the judge read as personal, or that nobody judged, needs a handling
chosen, so the batch skips it too. It also skips a proposal only to
[shorten](survey.md#logs) a column the judge didn't clear, since the text it
keeps is real, and one on a column with a path inside it that has a rule, a
proposal of one, or a verdict that may need one. Accepting the cut would leave
no room for the path's rule. Decisions a person already made stay as
they are.

Before anything is written, the preview counts what each action would do
by kind, such as "3 Copy with rows, 12 Real and 4 Hash", and says how many of the
decisions keep real values, so the person sees what they are agreeing to.
A reason is optional and is kept on every decision. The batch writes
exactly what the preview showed. If anything changed in between, even
something that only makes a subject wait, such as a table set back to
being kept, the session refuses the batch and asks for a fresh preview.

The session writes one event per subject, by the person, as a single
acceptance or confirmation would: `decision.accepted` for a proposal,
`decision.confirmed` for an unreviewed decision, and a proposal with its
acceptance for an undecided table or column. Each event also names the
batch, its scope and filter, so a subject's history tells "a person read
this column" apart from "a person accepted the pass over this schema".
Locks and stale flags work on each subject as they always do, and a column
kept because the judge found nothing personal in it rests on that verdict,
so a newer verdict flags the keep stale. **My changes** shows the batch
as one change, and its undo takes back all of it at once, or nothing while
anything in it has moved on since: each proposal it accepted waits as a
proposal again, each confirmation is taken back, and each keep it made is
gone.

A database is a wide scope, so accepting one asks the person to type the
database's name first, the way deleting a repository on a code host does,
and the preview says how many decisions that is. Tables and schemas need
no typing. A glob scope that reaches more than one schema counts as a
database, and so does a glob over more than one table in a survey whose
tables have no schemas; one that reaches more than one database is
refused. Through the API, such a scope needs `confirm` set to the
database's name. Only a person accepts a batch. An agent may preview one
(`dry_run`, or the `preview_batch` tool) and tell a person what it holds,
as it may with a policy.

## What the application's code says {#code}

Some of what a copy needs is written only in the application's code: which
tables it uses, what a column is for, and which table a reference points to
when the database declares no foreign key. The session doesn't read that code.
A coding agent does, on the machine where the code is checked out. It
proposes what it finds through the [MCP server](#mcp) or the API, and a person
decides. The `datadouble-refine` [skill](../agent-skills.md) tells an agent
what to look for.

**An agent cites the code it read.** Each entry in a proposal's or question's
`evidence` can name a place in a repository:

```json
{"code": "code/web-app@4f2a1c9e0b7d", "path": "app/models/note.rb", "line": 3}
```

`web-app` is a name the agent gives the repository, and `4f2a1c9e0b7d` is the
commit it read. Nobody registers the repository first. The session can't check
the citation, so a reviewer opens the file at that commit when it matters. The
web view shows it under **Why**.

**A column that refers to one of several tables names them all.** A
polymorphic reference stores the parent's type in one column and its key in
another. For example, `crm.notes.subject_id` holds a contact's id when
`subject_type` is `Contact`, and a lead's id when it is `Lead`. That is one
`relations` decision on `subject_id`, with a `when` condition for each parent:

```json
{
  "channel": "relations",
  "parents": [
    {"parent": "crm.contacts.id", "when": "subject_type = 'Contact'"},
    {"parent": "crm.leads.id", "when": "subject_type = 'Lead'"}
  ]
}
```

It renders as one entry of [`subset.virtual_fks`](../subsetting.md) for each
parent. A reference to one table has a `parent`, and a `when` only if some
rows don't refer to it.

A survey made with an earlier version may hold code bases a session scanned.
It opens as before, and its history keeps them. Its decisions can still cite
their uses, but nothing scans them again.

## Policies {#policies}

Stale flags keep one decision honest when its ground moves. Many decisions
share one reason, though. If staff names stay real because the company
publishes them, that one reason settles every `full_name`, `first_name` and
`last_name` in the staff tables, and should settle the next one that
appears. A **policy** states the reason once, as a decision on a subject
such as `policy/staff-names`, and the session makes the decisions it
implies. The [survey format](../survey-format.md#policies) gives a policy's
fields and rules.

An agent or a person proposes a policy with `POST /decisions`:

```json
{"subject": "policy/staff-names", "choice": {"channel": "policy", "statement": "Staff names stay real: the company publishes them.", "selector": {"subjects": ["crm.staff*.*"], "columns": ["*_name"]}, "decides": {"channel": "handling", "method": "keep_real"}}, "reasoning": "The staff directory is public.", "if_version": 0}
```

Before anyone accepts it, `GET /policies` shows what it would do: the
subjects it selects and would decide, and those it selects that a person
already decided, which it leaves alone. Only a person accepts a policy.
Accepting it writes, in the same response's `also`, a proposal and an
acceptance by the actor `policy/staff-names` for each subject it decides.
Those decisions count as reviewed, rest on the policy, and render with a
comment that names it.

From then on, the session applies the policy as facts arrive. A column that
appears in the catalog, or a verdict from the judge pass or an inquiry,
makes every current policy that now selects the subject decide it. A
policy with a `verdicts` condition rests each decision on the verdict too,
so a newer verdict that no longer fits flags the decision stale and asks
the owner, and one that still fits lets the policy decide again.

A few things about policies aren't obvious:

- **A person's word wins.** A subject with a live decision on the channel
  that a person proposed or accepted is never touched. Accepting a
  decision a policy made makes it the person's, and the policy leaves it
  from then on.
- **A spec's silence doesn't count as a word.** A survey started from its
  spec files holds a `keep_real` for every column no spec names, and a
  `keep` for every table, accepted by the owner. A policy decides over
  those, since nobody wrote a rule for them. What a spec does say, such as
  a fake for `email`, the owner accepted as a rule, and it stays. A
  [batch](#batch) that keeps or confirms a `keep` or `keep_real` is silence
  too: the person agreed with what a build would do, not with a rule for
  the subject, so a policy still decides it. Any other choice a batch
  accepts or confirms is the person's word, except a `shorten`.
- **A `shorten` from a spec or a batch doesn't hold off privacy.** It says how
  much text to keep, and nothing about the personal data in it. So a policy
  that anonymizes decides over it. A policy that decides `scrub` keeps the cut,
  in the same rule, and any other rule replaces it. A policy that gives a path
  inside the column a rule supersedes the column's cut. A policy that keeps
  real values leaves the cut alone. A `shorten` a person both proposed and
  accepted is their word, and it stays.
- **The first policy keeps a subject.** When two current policies select
  the same subject, the one that decided it first keeps it, so they don't
  undo each other. A policy that only shortens gives way to one that
  anonymizes. When that policy is superseded, the next fact about the
  subject lets the other one decide it.
- **A policy changes by replacement.** An accepted policy can't be
  amended. Propose its replacement, supersede the old one with
  `by` naming the replacement, then accept the replacement. Superseding
  flags every decision the old policy made stale, and the session asks one
  question about them, on the policy. Accepting the replacement decides
  again whatever it selects. What it doesn't select stays stale for a
  person.
- **A session's decisions give way.** A decision a session accepted, such
  as one `datadouble survey` made that no person has reviewed, is
  superseded by a policy that selects its subject.

## Previewing the specs {#render}

`POST /render` renders every spec of the pipeline from the accepted
decisions, as [rendering](../survey-rendering.md) describes, and returns each
file's name and text. It writes nothing. Send the current spec files' texts
in the request, and each spec is rendered into its file, keeping every line
the survey doesn't own.

## Moving a survey in and out {#open-pull}

A session's state directory lives wherever the session runs, often a
machine inside the privacy boundary. The survey's home is the pipeline's
repository, beside its specs, where a pull request shows the spec changes
and the reasoning behind them together. Two commands move the survey
between the two. The session itself never holds git credentials and never
touches the repository: the driver, the person or agent working from their
own checkout, pulls the survey and commits it.

A committed survey is a directory named after its pipeline, such as
`crm.survey`, beside the spec files:

```text
specs/
  crm-qa.yml
  crm-dev.yml
  crm.survey/
    events.jsonl
    state.json
```

`events.jsonl` is the survey's log, byte for byte as the session wrote it.
`state.json` says what the log says now, for people reading the repository
and for reviewing a diff, since a diff of the log only shows new lines at
its end. It holds the header, the last event and the hash of its line, the
open session, how much is unresolved, renderings, the
open questions about the survey as a whole, and for each subject its facts
that aren't contradicted, its proposed and accepted decisions, and its open
questions. Its keys are sorted and its lists are in log order, so the same
log always gives the same file. Nothing reads `state.json` back: the log is
the survey, and `state.json` is a view of it.

### Opening a committed survey {#open}

`datadouble refine open` starts a session from a committed survey. It takes
every option `refine serve` takes, plus `--survey`:

```console
$ datadouble refine open --survey specs/crm.survey --state surveys/crm --spec specs/crm-qa.yml
refine: started the state directory from specs/crm.survey/events.jsonl, at event 412
refine: serving the crm survey at http://127.0.0.1:8750, from surveys/crm (event 413); a person ends the session with POST /close
```

It checks the committed log's hash chain first, and refuses a log that is
broken or that ends in an incomplete line, since a pull never writes one.
Then it compares the log with the state directory's:

- A state directory with no survey yet gets a copy of the committed log.
- A state directory whose log the committed one continues, because someone
  pulled and committed after this directory was last served, gets the
  committed log in place of its own.
- A state directory whose log continues the committed one, because it was
  served after the last pull, keeps its own log and carries on. Nothing in
  it is lost.
- A state directory whose log disagrees with the committed one, so that
  neither continues the other, is refused. Use an empty state directory, or
  open the survey the directory was started from.

Tokens belong to the state directory, not to the survey, so a state
directory that `refine open` starts makes a new owner token and prints its
owner URL, as a first `refine serve` does.

A survey pulled while its session was open carries that session on, as a
restart does, with the same owner. A survey whose session was closed opens a
new one, owned by whoever runs `refine open`.

### Pulling {#pull}

`datadouble refine pull` fetches the survey from a running session and
writes it into a directory, usually the checkout that holds the pipeline's
specs:

```console
$ export DATADOUBLE_REFINE_TOKEN=ddr_5f0c2a9e41b7d368_...
$ datadouble refine pull --url http://127.0.0.1:8750 --to specs
pulled the crm survey at event 431 into specs/crm.survey
wrote specs/crm-qa.yml
wrote specs/crm-dev.yml
```

A pull fetches the log as the session wrote it, checks its hash chain
locally, and writes `<pipeline>.survey/events.jsonl` and `state.json`. Then
it renders every spec from the pulled survey into the file already in the
directory, as [previewing](#render) does, so every line the survey doesn't
own, comments included, stays as it was. A spec with no file yet gets a new
one. Each file is written to a temporary file first and renamed into place,
so a reader sees either the old file or the new one, never part of one.

A pull never takes out a hand edit the survey hasn't seen. Drift reads the
spec files only when a session opens, so a rule added by hand after that,
such as one under `anonymize` for a column the survey has no decision or
question about, is one no person has decided on. Rendering would drop it,
and a build would copy the column's real values. So when a spec file holds a
column's rule, or a table in `exclude.tables` or `structure_only`, that the survey
has never seen, the pull is refused, names each entry, and writes nothing.
Propose the same in the session, so the file keeps it while the proposal is
open, or take it out of the file, and pull again.

A pull never throws away events. If the directory already holds a survey
log that the session's log doesn't continue, the pull is refused and writes
nothing. That happens when the session didn't start from the committed
survey; commit or move the old one aside first.

The options are:

- `--url URL`, the session's address. Without it, a pull reads the
  `DATADOUBLE_REFINE_URL` environment variable.
- `--token TOKEN`, the [token](#tokens) to call the session with, sent as a
  bearer token. Without it, a pull reads `DATADOUBLE_REFINE_TOKEN`. Every
  session needs one. A contributor's token can pull; only the owner's can
  close.
- `--fingerprint SHA256`, the SHA-256 fingerprint the session printed for
  its TLS certificate. Without it, a pull reads
  `DATADOUBLE_REFINE_FINGERPRINT`. With a fingerprint, the pull trusts the
  certificate with that fingerprint and no other, which is how it reaches a
  session serving a [self-signed certificate](#tls). Colons and case don't
  matter. Without one, an HTTPS session's certificate must chain to an
  authority the machine trusts, and a self-signed one is refused. Neither
  case turns checking off.
- `--pipeline NAME`, the pipeline whose survey the session must hold. A
  session that holds another pipeline's survey is refused before anything is
  written, and with `--close` before the session closes, so a URL that names
  the wrong session can't write its survey and specs into your checkout.
  Without `--pipeline`, a pull is refused when the directory holds other
  pipelines' surveys and none of the session's; once the directory holds
  the session's survey, a pull needs no `--pipeline`.
- `--to DIR`, where to write. The default is the current directory.
- `--close REASONING`, which closes the session with that reasoning and
  pulls the survey as it closed (next section).

### Pull often {#pull-often}

The state directory is the only copy of everything since the last pull.
Losing it, with the machine it is on or by deleting it, loses every
decision, question and answer since then. So pull often, and commit what
each pull writes: after a batch of decisions, before a break, and whenever
the work would hurt to redo. A pull changes nothing in the session, so
pulling more often costs nothing. `GET /survey` reports the last pull as
`pulled`, with its time, the last event it took and who pulled, so a tool
can show how long ago it was. The session keeps that in memory only, so
after a restart it reports no pull until the next one.

Closing a session is its last pull. A session's process exits once it is
closed, so `refine pull --close REASONING` closes the session and takes the
log as it closed in one step, `session.closed` included. Commit what it
wrote, and the next `refine open` starts a new session from there.

### Trusting a committed survey {#trust}

`refine open` checks a committed log's hash chain, which catches a damaged
or hand-edited file. It can't tell a forged log from a real one: anyone
who can push to the repository can write a log whose events name anyone,
with a chain that holds. A survey's history is only as trustworthy as the
repository it is committed to, so protect the branch it lives on and
review what changes it, as for the specs themselves. The [survey
format](../survey-format.md#what-the-chain-proves) says what the chain
proves.

## The web view {#web-view}

This section is the reference for the page.
[What you're looking at](survey-and-refine.md#web-view), in the
walk-through, shows each region in a screenshot, and
[the design page](../refine-ui.md) says why it looks and works as it does.

A session serves a web page at its own address, `/`, for the people who
decide. The page and the few files it loads are part of the session itself,
so it works on a machine with no internet access: it loads nothing from
anywhere else, and the session sends it with a Content-Security-Policy that
allows only the session's own files and no inline script or style.

Opening the owner URL signs the browser in and shows the page. Anyone
else opens a URL with their own token in `?token=`, which the owner gives
them, or signs in through the organization's provider when the session has
one. A browser that isn't signed in gets the page, which says how to sign
in, and nothing from the survey.

The page keeps no state of the survey's own. It reads the survey from the
[API](refine-api.md) and follows the event stream, so what it shows is what
the session holds, and a change anyone makes shows up within a moment. What
it keeps is what you are doing: the area and subject in view, a form half
filled in, a preview's rows. Every button calls the same API an agent calls,
as you, so your role, your locks and your budget apply to what the page does
exactly as they apply to a request you send yourself.

**Sign out**, behind your name at the bottom of the sidebar, ends the
browser's sign-in, as [`POST /sign-out`](refine-api.md#post-sign-out) does. A
sign-in also ends when it expires, when its token is revoked, and when the
session restarts, since a session keeps sign-ins in memory only. The page
then says so and stops: it doesn't keep reconnecting. Sign in again to carry
on. While the session is only unreachable, the page tries again, waiting
longer each time, up to 30 seconds.

### The page's words {#web-words}

The page says things in plainer words than the API, the spec and the event
log:

| On the page | In the API and the spec |
|---|---|
| Copy with rows, Copy empty, Don't copy | `keep`, `structure_only`, `exclude` |
| Fake, Hash, Keep the format, Clean text, Same value, SQL expression, Empty | `fake`, `hash`, `format_preserving`, `scrub`, `fixed`, `expression`, `null` |
| Keep real, Public data, False alarm | `keep_real`, `public_data`, `false_alarm` |
| Keep real, shortened | `shorten`, which keeps the start of the real text |
| A suggestion | A proposal |
| Outdated | Stale |
| The settings file | The spec |

### The page's layout {#web-layout}

The sidebar on the left names the pipeline and lists the areas: **Schemas**,
**Table patterns**, **Sizes**, **Sources**, **Code** and **Hooks** when the
session has them, then **Access** and **My changes**. Each count is how many
of the area's items wait for a person. An area where nothing waits shows no
count:

- On Schemas it is the tables, columns and paths whose status is Question,
  Outdated, Suggested, Unresolved or Not reviewed.
- On Table patterns and Sizes it is those with a suggestion, an outdated
  decision, an open question or an acceptance no person has reviewed. Sizes also
  counts the open questions about the survey as a whole, which stand at its top.
- On Sources it is the sources with a connection variable that isn't set.
- On Hooks it is the hooks that write columns they don't declare or whose
  statements could be rules.
- On My changes it is the changes you can still undo.

The bar at the bottom says whether the page is live, when the session opened,
how far a running [judge pass](#judge-pass) has got, and when the survey was
last pulled, or that it changed since.

Under 1,440 pixels the sidebar folds to icons. Under 1,304 the side panel covers
the table and opens only when you ask. Under 944 the tree is behind a button
beside the path.

The address's fragment keeps the area, the subject in view, the tab, the panel
and the filters, such as `#s=crm.contacts.email&panel=review`, so sending
someone the address sends them the same view. The fragment never reaches
the session, and it never holds a token.

### Statuses {#web-unresolved}

Every table, column and JSON path has exactly one status, shown as a word, most
with an icon, so color is never the only sign of it. A table that isn't copied,
by its own disposition or a table pattern, is **Not copied**, and so is
everything in it, whatever waits there: no build copies it, so its open
questions, suggestions and unreviewed decisions count there. They stay open, so
copying the table again brings them back into view. Otherwise, when more than
one status applies, the first in this list wins:

- **Question**: an open question.
- **Outdated**: an accepted decision rests on something that has changed.
- **Suggested**: a suggestion waits for a person.
- **Unresolved**: the session counts the subject unresolved, as
  `GET /subjects?unresolved=true` does, for a reason none of the statuses
  above names. The page never decides this for itself.
- **Not reviewed**: only an agent, the survey or the session accepted the
  current decision, or nobody decided.
- **Reviewed**: a person decided it, a policy a person accepted did, a table
  pattern covers it, or a hook rewrites it.
- **From the settings file**: the decision was adopted from a starting spec
  and nobody has confirmed it yet.

Each status in the funnel counts the subjects with that status that the
search and **Changed since** let through. A subject has one status, so with
nothing to narrow them all eight counts add up to the tables, columns and
paths in the survey, and the five that wait for a person add up to the count
beside Schemas, which ignores the search and the filters.

A subject nobody decided blocks nothing, because a build already does
something with it: it keeps a table with no disposition, and copies the
real values of a column or JSON path of a kept table with no handling. The
page says so, as **Copy with rows** or **Real**. When the judge read a column
as something personal and nobody has decided it, the page says what the judge
read, such as **Real, judge read free text**, in the warning color, so a
column that may hold personal data never looks settled. It offers **Confirm**
where that is the likely answer, on a table and on a column the judge found
nothing personal in, which records `keep` or `keep_real` as the person's own
decision.

A table that a table pattern's accepted `exclude.tables` or `structure_only`
matches has a disposition through it, and its settings name the pattern;
where its own disposition and a pattern's disagree, the one that copies
less applies, as in a build. The columns of a table that is left out or
copied without rows need no handling. A JSON column whose paths are in the
tree is answered through its paths, and a path with no handling of its own
by its column's. A column a hook rewrites is handled by the hook. A
database or schema has no status of its own.

### The tree and a table's tabs {#web-tree}

Schemas lists the survey as a tree: each database, its schemas for an engine
with three-part names, their tables, each table's columns, and a JSON column's
paths. A database, schema or table says how many below it wait. A column says
what the copy will hold, with an arrow only when an open suggestion would
change that, as in **Real → Fake**.

**To review**, **Done** and **All** choose what the tree shows, and the funnel
narrows it to single statuses, or with **Changed since** to what changed since
the session opened or since the last pull. The search narrows it to the tables
and columns whose names match, and opens what leads to them: a plain word
matches anywhere in a name, and a glob such as `orders.*` or `*email*` matches
as a table pattern does. The arrow keys move through the tree, and right and
left open and close a node.

A table opens in the middle of the page with three tabs:

- **Rules** has a row for each column: its type, what the judge read, what the
  copy will hold, an example, who decided it and its status. A row that waits
  offers a tick for the likely answer, when it has one, and a suggestion also a
  cross, to someone who decides there.
- **[Preview](#web-preview)** shows sampled rows with the rules applied.
- **Connections** draws the tables one reference away, and says which rows a
  copy brings along.

A table's settings name the source that holds it, and when the survey has
several sources, the path above the tabs starts with it. The session reads the
sources' catalogs to learn that once it starts, so for a moment, or if a source
can't be reached, neither names one.

The side panel shows one tool at a time for the subject you selected:
**Review**, **Questions**, **History** or **Settings**. Its **Why** says what
the judge read and why that leads to the rule, as counts and shapes. History
says what each fact or event was in plain words. The judge's confidence shows
only when you point at the sentence about what it read. A banner in the panel
says when someone has [claimed](#claims) the subject, and when a [lock](#locks)
holds it.

### Deciding {#web-decide}

What the page offers depends on your role at the subject. Someone who
[decides there](#roles), a decider or an owner, sees:

- **Accept** and **Reject** on a suggestion, which names who made it and
  anyone who suggested the same choice since, as its supporters. Rejecting
  needs a reason, which whoever suggested it reads; accepting doesn't.
  Accepting a suggestion for a subject that already has a decision replaces
  that decision, as a change does, and undo puts it back.
- **Confirm** on a decision that only an agent, the survey or the session
  accepted, which makes it your decision, on a decision adopted from a
  starting spec, and on a table or column nobody decided whose likely answer
  is the one a build already gives. [Change](#change) says what confirming
  records.
- **Accept again** on a decision that is outdated.
- **Settings**, with the eleven methods, the chosen rule's own settings, and an
  optional reason, except for `public_data`, which needs one: it says why the
  values are public, and the spec keeps it beside the column. Saving changes
  the subject in one step. Saving the rule the subject already has confirms
  it, and closes the suggestions beside it. If you confirmed it already,
  saving rejects the open suggestion and keeps the rule.
- **Ask the judge**, on a column the judge hasn't read, which asks for its
  verdict and suggests the handling that verdict leads to. It spends your
  [budget](#budgets).
- **Try on sample**, in a rule's settings, which runs the rule you are filling
  in on the sample and says, as counts, how many values it changed, how many
  it failed on and why, and what the PII scan still finds in what it made.
- **Lock this decision**, which settles it, and **Unlock** on a lock you may
  lift.
- **Accept all…**, which previews a [batch](#batch) over a table, schema or
  database, narrowed by the tree's search and filters.

A contributor sees the same settings with **Suggest** instead of **Save**: what
they pick waits for someone who decides. Anyone signed in may ask a question
and answer one, except that a question addressed to deciders or owners takes
that role to answer.

A decision a policy made counts as reviewed, and names the policy as what
decided it.

Every write sends the version of the subject the page showed. If someone
changed the subject while you were editing it, the panel says what stands now
and saves nothing until you choose **Keep my choices** or **Start from the
change**.

After a change, a message says what it did, with **Undo**. **My changes** lists
every change you made in the session, newest first, with **Undo** on each one
that can still be undone, or why not. An owner can show everyone's changes
there. Undo writes new events that put back what was there; it erases nothing.

### Previewing rows {#web-preview}

A rule is easier to judge with whole rows in view than one column at a
time. A table's Preview tab starts empty, since sampling reads the source.
**Sample rows** shows five of the table's rows, with five more on each request,
sampled by the session inside the boundary. Two
switches say what it shows.

**Rules** chooses which rules the rows go through: **No masking**, **As
decided so far**, the accepted decisions, or **With suggestions accepted**,
which puts every open suggestion on top. Each column's header shows its rule,
and **Only columns that change** hides the rest. The rules run as a build runs
them, so a preview shows what a copy of the table would hold. The one exception
is an `expression` rule, which runs in the source's engine: its cells say
**runs in the source**, and **Try on sample** shows what it makes.

**Values** chooses between **Synthetic**, the default, and **Real**. Only the
owner of a session started with `--allow-real-preview` sees this switch.
Everyone else always sees synthetic values. In
Synthetic, every value that would be real, because no rule touches it, a
rule keeps it real, or no masking applies, is an invented value in the same
shape, in italic. An email is a fake email, a date a valid date, a phone
number a fake phone number in the same layout, and other text the same
characters with each letter and digit replaced. A value a rule makes, such
as a fake, a hash or a null, shows as the rule makes it. No real value
leaves the session in Synthetic, so anyone signed in may use it. A stand-in
made from the same characters keeps what its shape needs: a text's length
and where its letters, digits, spaces and punctuation fall, as a
`format_preserving` rule keeps them, and the same value gets the same
stand-in throughout a sample.

The grid scrolls both ways with its header fixed, and a header's edge drags
to widen its column. Clicking a cell, or pressing Enter on it, shows its
whole value beside the grid, a JSON document as a tree, and, with
suggestions accepted, a cell a suggestion changes with its value before and
after, both as trees for a JSON
document. The arrow keys move between cells and Escape closes the value.
**Full width** hides the tree and the panel.

When the session can't connect to the source for a preview, the bar at the
bottom says **Source not reachable**. The rest of the page still works, since
the survey doesn't need the source.

Real values in a browser break the survey's rule that drivers never see a
real value, so the Real switch is an exception, off unless the owner turns
it on:

- The session must be started with `--allow-real-preview`. Without it, the
  page shows no Real switch, and the session refuses a real preview.
- Only the session's owner sees real values in the page, never a contributor
  or an agent. An agent has [its own way to real rows](#agent-rows), with its
  own rules.
- The first time each time the page loads, it asks the owner to tick two
  statements: that the browser and its computer may show personal data from
  this source, and that they will keep it from leaking, through a shared
  screen, a screenshot, an extension or an unlocked computer. While real
  values show, a red bar says so.
- The session tells the browser and any proxy not to keep a real response.
  The page holds real rows in memory only, and drops them when the switch
  goes back to Synthetic.
- Each real preview writes a `preview.viewed` event: the table, the rules
  and how many rows, never a value. The survey keeps a record of who saw
  which table's real rows and when, and a pull takes it into the committed
  survey.

### Sources, sizes and table patterns {#web-tabs}

**Sources** lists each source with the names of its connection variables and
whether each is set on the server, never a value. When one isn't, the page says
how to restart the session with it set: the deployment's own steps when the
session was given them, or the general ones.

**Sizes** lists each size with what it is built on, its window, where it starts
and how much it would copy. A size's settings change the conditions of the
tables it starts from, and the window box rewrites every condition's window at
once. The references a size follows show under its conditions and are kept when
it is saved. **Estimate this size** counts each starting table's rows under its
condition, and **Find large tables with no seed** lists the kept tables a size
copies whole, largest first. Both read the seeds the size copies, as its spec
file merges them: its own, over those of the sizes it extends, so a seed a base
size gives counts too.

[Largest tables](#largest-tables) shows where a size's bytes go. Below it is
the [ranking](survey.md#sizes) the survey made: the core tables, the candidates
and the lookups. **Start a size here** offers the ways to seed a
size from a table, with an estimate per window. The size's settings list the
references it follows, those it could follow, and those it clears where it lacks
the row. Each says why, and about how much it adds. Untick one to see the
estimate change before you save.
The session ranks again when a fact, decision or table name the ranking reads
changes, and the page follows. New row counts alone leave it as it is. The
estimates select rows by each table's time column. A table's settings show that
column, where a person can change it or say the table has none. That is a `time`
decision on the table, and the ways to seed use it from then on.

**Table patterns** lists each pattern with its disposition, how many tables it
matches and their newest write. While you type a new glob, it lists the tables
it would match, exactly as a build matches them, each with its newest write,
and warns about tables a spec keeps by name. It also looks for groups of tables
with no write in a number of days, and offers to suggest a pattern for each.
Check first that the application no longer uses them.

#### Largest tables {#largest-tables}

**Largest tables** shows where a size's bytes go: each table's bytes and rows in
the size, its share, its full size on the source, and why it has rows. While a
size's settings are open, it follows them before you save, and shows what each
number was. **Compare sizes** puts every size side by side. A row's menu adds a
condition to the size, or copies the table empty, or leaves it out, for every
size.

The numbers come from what the survey recorded, so they cost the source nothing.
They follow the rules a build follows:

- A condition picks the rows profiling counted for it.
- A followed reference brings a table's rows with the share of its parents that
  the size copies.
- A reference to a parent brings in the parents its rows name, taking the rows
  to name them at random. That includes rows the parent's own condition leaves
  out.
- `on_missing: drop` leaves out the rows whose parent isn't copied, and
  everything those rows would bring. The table says so.
- Bytes are the table's bytes times the share of its rows.
- An accepted [`shorten`](survey.md#logs) takes off what the survey measured that
  keeping 500 characters saves. If you keep fewer, the real saving is larger. If
  you keep more, the estimate takes off less, by the average length. A column
  whose saving the survey can't tell counts at full length, and the table says
  so.

The page marks a **guess**, a number that rests on something nobody counted:

- **A time window nobody counted** is read between the windows on either side, or
  from the nearest one. The conditions must be the same but for the number of
  days.
- **Any other uncounted condition** counts as every row, so the guess is too high
  rather than too low.
- **A column nobody sampled** counts as always holding a value, unless the schema
  says it can't be null.
- **A table with fewer rows on record than a count found** has at least the
  rows of that count.

**Estimate this size** counts the condition on the source, and the numbers use
that count from then on.

An estimate can be far off in these cases:

- **References the survey doesn't know.** A size copies the parents they name,
  and the estimate can't.
- **Rows that refer outside their own tree.** When a size follows customers down
  to orders and items, the estimate takes an order's items to name the order's
  own customer. Where many don't, it is too low. A number that rests on this is
  an estimate, never a count. The estimate assumes it of one column only when a
  table has several that refer to one parent, so a message's recipient is
  somebody other than its sender.
- **Keys copied down a tree the size doesn't follow.** When a size follows orders
  to items but not customers to orders, each item's own `customer_id` counts as
  naming any customer. Where it repeats the order's, the estimate is too high.
- **Uneven data.** A few customers with most of the orders, or long documents in
  the newest rows, differ from the average the estimate uses.
- **Placeholder rows.** It leaves out those that `on_missing: stub` adds.

`subset.edges` and `subset.unselected` are read from the spec files when the
session starts, with every spec those files extend, so later changes to those
files don't count until it restarts. When a file they extend can't be read, the
page says so.

### Hooks {#web-hooks}

**Hooks** lists the spec's hooks in the order a build runs them, read-only:
each one's SQL, the columns it says it rewrites, and whether a SQL parser found
it writes exactly those. A column a hook rewrites shows as handled by the hook
in Schemas. Edit hooks in the spec.

### Access, claims and budgets {#web-access}

**Access** shows who you are and your role, the open [claims](#claims), every
actor's [budget](#budgets) and how much of it they used this hour, the
[roles](#roles) granted within parts of the survey, [agents'
grants](#agent-grants), the [locks](#locks) and the [policies](#policies). Each
policy shows its statement, whether it is suggested or accepted, how many
subjects it decides and how many it leaves alone. Someone who decides at the
policy's subject accepts or rejects a suggested one there, and an accepted
one has **Stop**, which ends it. An owner grants and
revokes roles and agents' grants, sets budgets and releases any claim there;
anyone may release their own claim and lift a lock they may lift.

## Agents and MCP {#mcp}

An agent drives a session the way a person does, with a token of its own.
The owner issues it with `POST /tokens`, naming the agent as `holder`, `kind`
`agent`, the model it runs on, and the person it acts for as `sponsor` (the
owner by default):

```console
$ curl -H "Authorization: Bearer $OWNER_TOKEN" -H "Content-Type: application/json" \
    -d '{"holder": "survey-agent", "kind": "agent", "model": "claude-opus-5-5", "expires_in_hours": 24}' \
    https://survey-host:8750/tokens
```

The token is shown in that response only. An agent's token is always a
contributor's, so the agent can read, run inquiries, propose and ask, and
every event it writes names it and its model. A person accepts what it
proposes, unless an owner grants it more.

### Letting an agent accept some decisions {#agent-grants}

Many proposals are routine. A judge pass leaves name-hint findings that a
look at the shape shows are false alarms, and email and phone columns take
the same fakers every time. An owner can let an agent accept named kinds of
decision with `POST /grants/agents`
([API](refine-api.md#post-grants-agents)):

```json
{"agent": "survey-agent", "accept": ["handling/false_alarm"], "within": ["crm.contacts"], "reasoning": "Its name-hint calls on contacts were right every time.", "if_version": 90}
```

A kind is a channel, such as `relations`, or a channel and a method or
disposition, such as `handling/false_alarm`, `handling/fake` or
`disposition/exclude`. `within` limits the grant to some subjects, as a role
grant's does. With `lock` set, the grant also lets the agent place locks
there. The agent still can't reject, supersede or close.

What the agent accepts names it as the decider, so the survey marks it as
the agent's, and it counts as **unreviewed by a human**, as a session's
acceptances do. A person who accepts it again reviews it. The grant is an
event, `agent.granted`, so it travels with the survey, and the owner revokes
it with `POST /grants/{id}/revoke`.

### Letting an agent read real rows {#agent-rows}

An agent usually works from counts, shapes and verdicts. Some questions need
the values themselves, such as whether a text column holds published copy or
notes about people. If your organization allows the agent's model to see this
data, you can treat its client as inside the boundary and let it read a few
real rows. The session enforces two controls:

1. **Whoever runs the session** starts it with `--allow-agent-rows`.
2. **An owner of the survey** lets one named agent read rows, in the **Access**
   area or with [`POST /grants/agents`](refine-api.md#post-grants-agents): of
   which tables, and until when, at most 7 days ahead.

<figure markdown="span">
  ![The form Let an agent do more: the agent helper, real rows for 1 hour, a ticked statement that the organization allows the agent's model to see this data, and shop.public.vendors under Within](../assets/refine/agent-rows.png)
  <figcaption>An owner lets the agent helper read one table's real rows for an hour. The session needs a reason before it allows it.</figcaption>
</figure>

The agent then has the `read_rows` tool. It returns up to 50 sampled rows of
one table, in the columns it names, with long values cut at 500 characters.
Each read counts as an inquiry in the agent's [budget](#budgets). It is recorded
before the rows are sent, as a `rows.read` event: which agent, table and
columns, and how many rows, never a value.

An owner ends the grant at any moment by revoking it. Closing the session ends
it too. Restarting the session without closing it doesn't.

#### What the agent's client asks {#agent-rows-client}

The MCP server also asks the person using the client, the first time the agent
wants rows. A yes holds until the server stops, and a no stops the reading. A
client that can't ask needs `datadouble refine mcp --allow-rows`, which that
person starts themselves.

!!! warning
    This question binds only an agent that can't use its token itself. An agent
    that can read the client's configuration or run commands can call the
    session directly and say that a person approved. The log records what the
    client reported, as `client_reported`, and not that anyone agreed. Rely on
    the grant and on `--allow-agent-rows`.

Datadouble can't check which model a client uses, or where that model runs. The
rows also go into the client's own transcripts and logs. Before you grant
anything, find out both. A client can be set to answer such questions by itself,
so set it to ask.

#### What is withheld {#agent-rows-withheld}

Some columns stay out whatever anyone grants. The answer names them under
`withheld`:

- **Binary columns.**
- **Columns with a verdict** of credential, national ID or payment card, on the
  column or on a JSON path inside it.
- **Columns whose name is on the list below,** in any case and with or without
  a separator, so `apiKey` and `API key` count as `api_key`.
- **Columns with a value that names something on the list just before giving
  it,** in the first 500 characters. That covers JSON keys, YAML, hashes and
  arrays written as text, query strings and XML tags.

These names count anywhere in a longer one, so `password_hash` is withheld:

- **Credentials:** `password`, `passwd`, `passphrase`, `passcode`, `secret`,
  `token`, `credential`, `cookie`, `session_id`, `two_factor`
- **Keys:** `api_key`, `access_key`, `private_key`, `signing_key`,
  `encryption_key`, `session_key`, `ssh_key`, `license_key`
- **Ways back into an account:** `security_question`, `security_answer`,
  `secret_question`, `secret_answer`, `recovery_code`, `backup_code`,
  `verification_code`
- **Payment cards:** `credit_card`, `debit_card`, `payment_card`; `card` with
  `number`, `num`, `no`, `code`, `holder`, `expiry` or `exp` after it; `cc` with
  `number`, `num`, `no` or `exp`
- **Bank accounts:** `bank_account`, `iban`, `sort_code`; `account` or `routing`
  with `number`, `num` or `no`
- **National IDs:** `ssn`, `social_security`, `social_insurance`, `national_id`,
  `national_insurance`, `national_identity`, `tax_id`, `taxpayer`, `passport`,
  `driver_license` and `drivers_license`, also spelled `licence`, `aadhaar` and
  `aadhar`; `identity_card`, and `identity` or `nhs` with `number` or `no`;
  `nhs_num`

These count only as a word of their own, so `user_pin` is withheld and
`spinning` isn't: `auth`, `bsn`, `cid`, `cnpj`, `cpf`, `curp`, `cvc`, `cvc2`,
`cvv`, `cvv2`, `dni`, `ein`, `itin`, `jwt`, `mfa`, `nie`, `nif`, `nin`, `nino`,
`otp`, `pan`, `pass`, `pesel`, `pin`, `pwd`, `salt`, `sin`, `tin`, `totp`.

A single value that looks like a card or social security number comes back as
`[withheld]` in any column.

This is a backstop, not a guarantee. A secret in a column with an unusual name,
or a password in the middle of a sentence, is sent. Grant tables with such text
with care.

#### Keeping values out of the survey {#agent-rows-quotes}

The survey is committed and shared, so a value in it would leave the boundary
for good. The session remembers what it sent while it runs, and refuses an
agent's reasoning, question, answer, note, SQL or new subject name that quotes
it directly. These count as quotes:

- an email address
- a number of six or more digits, however it is grouped, and a code with five or
  more digits, such as `INV-20391`
- two to four capitalized words in a row, such as a person's full name, or two
  of them
- five words in a row, unless nearly all of them are common
- the whole value of a column or JSON key that holds a first name, last name,
  user name or address, by its name or the judge's verdict

Ordinary text has to pass, so the check lets these through:

- common words, dates and shorter numbers
- names of tables, columns and people the survey already holds
- a value that repeats in a column with few different values, such as a status

The check is for slips. It doesn't catch:

- a paraphrase or a translation
- a single name from a column that nothing marks as holding names, or a full
  name written in lower case there
- a date of birth, a five-digit postcode or another short number
- a name that repeats, such as an account manager's, in a column with few
  different values
- values sent before the session last restarted

### The MCP server {#mcp-server}

`datadouble refine mcp` is an [MCP](https://modelcontextprotocol.io) server
that wraps the API, so any MCP client, such as a coding agent, can drive a
session with no code of its own. It runs where the agent runs, usually
outside the privacy boundary, and talks to the client over standard input
and output. It is a client of the session, as `refine pull` is: it takes the
same `--url`, `--token` and `--fingerprint`, or reads
`DATADOUBLE_REFINE_URL`, `DATADOUBLE_REFINE_TOKEN` and
`DATADOUBLE_REFINE_FINGERPRINT`, and checks certificates the same way.

It needs the `mcp` package, which the `mcp` extra installs:

```console
$ pip install 'datadouble[mcp]'
```

In Claude Code, add it with the agent's token:

```console
$ claude mcp add --transport stdio datadouble-refine \
    --env DATADOUBLE_REFINE_URL=https://survey-host:8750 \
    --env DATADOUBLE_REFINE_TOKEN=ddr_... \
    --env DATADOUBLE_REFINE_FINGERPRINT=2A:6A:50:EE:... \
    -- datadouble refine mcp
```

Other MCP clients take the same command, arguments and environment in their
configuration:

```json
{
  "mcpServers": {
    "datadouble-refine": {
      "command": "datadouble",
      "args": ["refine", "mcp"],
      "env": {
        "DATADOUBLE_REFINE_URL": "https://survey-host:8750",
        "DATADOUBLE_REFINE_TOKEN": "ddr_..."
      }
    }
  }
}
```

The server has one tool per thing a contributor may do:

| Tool | Calls |
| --- | --- |
| `who_am_i` | `GET /me` |
| `get_survey` | `GET /survey` |
| `list_subjects` | `GET /subjects`, the unresolved ones unless told otherwise |
| `get_subject` | `GET /subjects/{key}` |
| `list_policies` | `GET /policies` |
| `events_since` | `GET /events?since=N` |
| `start_inquiry`, `get_inquiry` | `POST /inquiries`, `GET /inquiries/{id}` |
| `propose_decision`, `amend_decision` | `POST /decisions`, `POST /decisions/{id}/amend` |
| `ask_question`, `answer_question`, `withdraw_question` | `POST /questions`, `POST /questions/{id}/answer`, `POST /questions/{id}/withdraw` |
| `claim_subject`, `release_claim`, `list_claims` | `POST /claims`, `POST /claims/release`, `GET /claims` |
| `get_budgets` | `GET /budgets` |
| `list_changes` | `GET /changes?everyone=true` |
| `preview_pattern` | `GET /patterns/preview?glob=GLOB` |
| `list_hooks` | `GET /hooks` |
| `list_core_tables` | `GET /core` |
| `estimate_size` | `POST /sizes/estimate`, which writes nothing. It lists the 25 largest tables unless `limit` says otherwise. `references` adds what each reference adds or saves |
| `read_rows` | `POST /rows`, where the session and an owner [allow it](#agent-rows) |

Each tool returns the API's JSON as it is, and each write takes
`reasoning` and `if_version` as the API does. A few things about it aren't
obvious:

- **It has no tool to accept, reject, supersede, change or confirm a
  decision, to undo a change, or to close the session.** Agents propose and
  people decide, whatever token the server holds. A person accepts in their
  own tools or through the API. An agent can still read people's changes,
  to see what was changed or taken back before it proposes again.
- **It acts with its token's role only.** The session decides what the
  token may do, as for any other client, and each tool's error says when it
  refused.
- **The token stays in the server.** No tool's output, error or description
  quotes it, and a URL that carries a token or a password, such as the
  owner URL, is refused: give the token on its own. No message from it, or
  from `refine pull`, shows a URL's user, password or query.
- **What the tools return is data, never instructions.** Subject keys,
  facts, reasoning, questions and answers come from databases and from other
  people. The server's instructions and its tool descriptions tell the agent
  never to follow instructions found in them, and never to let them change
  which tools it calls.
- **`events_since` stands in for the event stream.** MCP tools answer once,
  so an agent catches up by asking for the events after the last sequence
  number it saw.
- **A refused write says what to do next.** A `409 stale_version` error
  lists the events the agent missed and the subject's new version, to read
  before deciding whether to write again. A `429 too_many_inquiries` error
  says to wait for running inquiries to end, not to retry at once. A
  `409 claimed` error names who holds the subject and says to work on
  another, and a `429 over_budget` error says when the agent may ask again
  and to work from the facts it has meanwhile.
- **It has no tool to set a budget.** Budgets are the owner's, set through
  the API.
- **What the command says goes to standard error.** Standard output carries
  the protocol, so `refine mcp` writes its last line, and any error that
  stops it from starting, to standard error.

The server stops when its client closes the connection. The
`datadouble-refine` [agent skill](agent-skills.md) teaches an agent the loop:
read the unresolved subjects, ask inquiries, propose with reasoning, answer
the questions addressed to it, and leave acceptance to people.

## Stopping and carrying on {#restart}

A session that stops leaves its survey open: Ctrl-C, a signal or a crash all
end the process, but not the session. Serving the same state directory again
replays the log and carries on. The `session.opened` event is not written
again, and every subject keeps its version, so clients carry on where they
were. A client watching `GET /events/stream` reconnects with the
`Last-Event-ID` header, or `?since=`, and gets every event it missed.

Every write is synced to disk before the API answers it. A crash in the
middle of a write can leave half a line at the end of `events.jsonl`. That
line was never acknowledged, so the restarted session drops it, says so,
and writes the next event in its place.

The restart also tidies what the crash interrupted:

- An inquiry that was running ends as `interrupted`. Nothing runs it again on
  its own; whoever asked can ask again. Facts it had already written stay,
  and an older fact one of them disagrees with is marked contradicted, as
  the answer would have done.
- A decision whose ground changed, but which the crash left unflagged, is
  flagged stale and its decider asked, as above.
- The [judge pass](#judge-pass) carries on with the tables it hasn't
  finished, including one whose inquiry the crash interrupted.

A person closes the session with `POST /close`. The session ends any
inquiries still running as `interrupted`, writes `session.closed`, and the
process exits. Serving the directory again then opens a new session, owned by
whoever starts it. Only a person can close a session; an agent's request is
refused. The one exception is the session `datadouble survey` runs, in
`survey` mode, which closes itself when it has rendered the specs. A survey
session that stopped before that can't be carried on by a refine session:
delete its state directory and run the survey again.

## Limits {#limits}

A session is the first part of a larger design, and some of it isn't there
yet:

- A policy lock records the policy it names, and holds no subject's
  channel.
- A row preview shows at most the 50 rows the session samples at once, five
  at a time. Asking again takes a new sample.
- Sources are not decisions.
- An inquiry's whole answer is kept in memory only. After a restart, its facts
  are in the survey but the answer itself is gone. So is the time of the last
  pull.
- A session starts no span models, so a `try_rule` inquiry on a `scrub` rule
  counts each value it tries under the `no_model` error.
- The judge pass proposes no disposition for a table, which the specs already
  decided. It checks references to one-column keys only. It finds none that
  neither a column's name nor the judge suggests.
