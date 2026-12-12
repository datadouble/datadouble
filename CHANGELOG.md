# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Until 1.0, a minor release may change the spec format or the commands. Its
entry here says how to move to it.

## [Unreleased]

### Added

- **Kept tables and patterns can't conflict**: a refine session refuses an
  `exclude` or `structure_only` pattern over a table a person kept with
  rows, and a keep for a table such a pattern covers, naming the other.
- **A busy state directory names its session**: when the lock file can't
  be read yet, a refused second refine session names the survey's open
  session from its log, with its owner and when it opened.
- **Supporting a proposal**: a proposal identical to an open one on the
  same subject and channel is written as `decision.supported`, naming its
  author as a supporter, and the web view shows who supports each proposal.
- **A removed pattern asks about its tables**: removing a table pattern in
  a refine session asks a question on each table it covered that has no
  disposition of its own, and the session answers it once the table has one.
- **The judge pass keeps watching**: once done, a refine session's judge
  pass judges the columns the survey comes to need judged while it runs,
  such as those of a table a person keeps after its pattern is removed.
  Each `survey` inquiry names the columns it judges, so a restart judges
  only the columns no answered inquiry covered.
- **Undo a code base's change**: adding or removing a code base in a
  refine session is a change in `GET /changes`, and an owner undoes it as
  any other: an addition is removed again, and a removal puts the code base
  back at the revision it left, with its uses.
- **A judge says why**: each verdict carries the judge's one-sentence
  reason, which the survey stores on the `verdict` fact and the web view
  shows beside a proposal it made. A reason that contains any value the
  judge read is dropped before it leaves the session.
- **A `fixed` anonymization rule**
  ([#313](https://github.com/datadouble/datadouble/issues/313), decision 210).
  `fixed: "0.0.0.0"` sets every value of a column, or of a JSON path, to one
  value: a string, number, boolean or `null`. It fills text, integer,
  decimal, float, boolean, date and timestamp columns, on every engine with
  column rules. The plan refuses a value the column can't store: of the
  wrong kind, too long, beyond a decimal's precision, with characters its
  character set lacks, or in a column in a unique index. The PostgreSQL and MySQL catalogs now record
  each column's unique indexes and narrow character set for that check. A
  survey proposes, renders and reads back `fixed` as a handling method.
- **Public data in a survey**
  ([#314](https://github.com/datadouble/datadouble/issues/314), decision 210).
  The handling method `public_data` keeps real values that are public, such
  as the names of the businesses a product lists. Its reasoning says why
  they are public, and the survey refuses it without one. It renders the
  reasoning as a comment and, for each scan finding in its
  evidence, a `verify.pii_scan.allow` entry whose comment starts `public
  data:`, which drift reads back. Scan evidence can now name any kind the
  PII scan reports, such as `personal-name`.
- **The survey format**
  ([#290](https://github.com/datadouble/datadouble/issues/290), decision 196).
  A survey keeps what is known and decided about a pipeline's source in one
  append-only, hash-chained log of events, `events.jsonl`, with no real
  values in it. The core library's `datadouble.survey` package reads, writes
  and replays it, one process at a time, and `datadouble refine serve`
  holds one while people and agents refine it. The
  [survey format](https://datadouble.tightlinesoftware.com/survey-format/)
  page describes it.
- **Inquiries**
  ([#291](https://github.com/datadouble/datadouble/issues/291)).
  An inquiry asks about a source's data from inside the privacy boundary and
  answers only in fixed shapes, whose types have no field a sampled value
  could reach: `count`, `shape`, `distinct`, `verdict`, `example` (a value
  the judge invents), `try_rule` and `references`. `try_rule` applies a
  proposed anonymization rule to sampled rows without a build, and counts
  the problems a build would hit: failures such as a JSON path that holds an
  array in some rows, PII the scan still finds, outputs too long or of the
  wrong type, and characters the column's character set can't store. Its
  results are a new survey fact, `rule_trial`. The core library's
  `datadouble.survey.inquiries` module implements them, and a refine
  session runs them. The MySQL and PostgreSQL adapters answer the counts
  and reads they need. The
  [inquiries](https://datadouble.tightlinesoftware.com/inquiries/) page
  describes them.

- **Rendering specs from a survey, and reading drift back**
  ([#296](https://github.com/datadouble/datadouble/issues/296)). The core
  library's `datadouble.survey.render` renders every spec of a pipeline from
  its survey's accepted decisions: sizes become `subset.seeds`, and a size
  that narrows another a spec that `extends` it; dispositions become
  `exclude` and `structure_only`; handling becomes `anonymize` rules; and
  false alarms that a PII scan finding backs become
  `verify.pii_scan.allow` entries. A changed or new entry, and one whose
  decision a person or agent reasoned, has a comment with its decision's
  reasoning and id. Rendering writes again only the entries whose values
  changed and keeps every other line, with its comments, quotes, order and
  JSON path spelling, so a survey started from hand-written specs renders
  them back byte for byte. A JSON path written twice as `.*` and `[*]`,
  which mean the same, stays as written, and drift asks which rule it
  should have. `--table-parts` follows how the pipeline's specs name
  tables, 1 for bare names, and inquiries find a key's table from the
  right, as specs do.
  `datadouble.survey.drift` compares spec files with what the survey
  renders and proposes each difference as a decision by a new `unknown`
  actor, so a survey can start from specs written by hand. Until someone
  decides a proposal or answers a question, rendering keeps what the spec
  file says about its subject, so it never takes protection away. A refine
  session uses both; the
  [rendering](https://datadouble.tightlinesoftware.com/survey-rendering/)
  page describes them.
- **`datadouble refine serve`**
  ([#293](https://github.com/datadouble/datadouble/issues/293), decision 197).
  A refine session holds one survey in a state directory and serves an HTTP
  API that people's tools and agents call: reads of the survey and its
  subjects, the events since a sequence number and a live event stream, and
  writes that propose, amend, accept, reject and supersede decisions, ask,
  answer and withdraw questions, record code, run inquiries and close the
  session. Every write carries its reasoning and the version of the subject
  its writer read, and a write to a subject that moved on gets `409` with
  the events it missed. Inquiries run in the background, and their answers
  become facts; a newer answer that disagrees contradicts the older fact.
  When a fact is contradicted or a decision superseded, the session flags
  each decision resting on it stale and asks its decider about it.
  `POST /render` previews the specs without writing them. A lock lets only
  one session run on a directory, and a session stopped or crashed carries
  on when served again; an inquiry the stop interrupted ends as
  `interrupted`. Inquiries wait in a bounded queue (`--workers` and
  `--queue`), and asking past it gets `429`. Given the pipeline's spec files, a session runs drift each
  time it opens: it starts a survey from them, and a hand edit made between
  sessions becomes a proposal. A session listens on a loopback address
  only, and treats every caller as its owner until sessions have tokens.
  The core library now depends on Starlette and uvicorn. The
  [refine session](https://datadouble.tightlinesoftware.com/using/refine/)
  and [API](https://datadouble.tightlinesoftware.com/using/refine-api/)
  pages describe it.
- **`datadouble refine open` and `datadouble refine pull`**
  ([#295](https://github.com/datadouble/datadouble/issues/295), decision 198).
  A committed survey lives beside its specs as `<pipeline>.survey/`, holding
  the log `events.jsonl` and `state.json`, a sorted view of what the log
  says now for readers and diffs. `refine open --survey DIR` starts a
  session from one: it checks the log's hash chain and seeds the state
  directory, keeps a state directory that has gone further, and refuses one
  that disagrees. `refine pull` fetches a running session's log through the
  new `GET /survey/events.jsonl`, checks its chain, and writes the survey and
  the specs it renders into a checkout, keeping each spec's hand-written
  lines; every file is replaced whole, and a pull never replaces a log that
  the session's doesn't continue. `refine pull --close` closes the session
  and takes the log as it closed. A pull reads the session's URL and token
  from `--url` and `--token`, or from `DATADOUBLE_REFINE_URL` and
  `DATADOUBLE_REFINE_TOKEN`, and trusts a session's self-signed certificate
  by the fingerprint the session printed, `--fingerprint` or
  `DATADOUBLE_REFINE_FINGERPRINT`. `--pipeline` refuses a session holding
  another pipeline's survey, and without it a pull refuses a directory that
  holds only other pipelines' surveys. A pull follows no redirect.
  `GET /survey` reports the last pull. The
  [refine session](https://datadouble.tightlinesoftware.com/using/refine/#open-pull)
  page explains why to pull often.
- **Tokens, roles and TLS for refine sessions**
  ([#294](https://github.com/datadouble/datadouble/issues/294), decision 199).
  `datadouble refine serve --listen` takes any address, and every request
  needs a token, on loopback too. The first serve of a state directory prints
  an owner URL with the owner's token; `--new-owner-token` replaces it. The
  owner issues, lists and revokes tokens for people and agents through
  `/tokens`. An owner may do everything; a contributor may propose, ask,
  answer, run inquiries and add code, but not decide, close the session or
  issue tokens. An agent's token is a contributor's and works only while its
  sponsor holds a live token. Events name the actor the token names. Tokens
  are kept as SHA-256 digests in `tokens.json`, so they survive a restart. A
  browser opens a URL with `?token=` and gets a cookie, named for the
  session's port, holding a sign-in that lasts at most 12 hours and ends when
  its token is revoked or the browser signs out; the event stream uses it too,
  and every stream ends when its token stops working. Beyond loopback a
  session serves HTTPS, with `--tls-cert` and `--tls-key` or a self-signed
  certificate whose fingerprint it prints; `--no-tls` serves plain HTTP with a
  warning. Every request must also name the session in its `Host`, which
  `--allow-host` extends (a name given there may also be served by a TLS
  proxy, whose `https://` page origin the session takes), carry no other
  site's `Origin`, and send `POST` bodies as `application/json`, so a web page
  can't drive a session on loopback through cross-site requests or DNS
  rebinding.
- **The refine session's web view**
  ([#297](https://github.com/datadouble/datadouble/issues/297)).
  A refine session serves a web page at `/`, where the owner URL now lands.
  It shows the survey as one tree of databases, schemas, tables, columns and
  JSON paths. Each node shows its decisions, who made them and when, and
  opens to their reasoning and evidence, its facts as counts and shapes, its
  questions and its audit trail, and what it shows is kept in the address
  so a view can be shared. A Sign out
  button ends the browser's sign-in, and when a sign-in ends for any reason
  the page says so and stops rather than reconnect. The page is
  plain HTML, CSS and JavaScript modules in the core package, loads nothing
  from elsewhere and runs under a strict Content-Security-Policy, and it
  reads only the API and its event stream. `GET /subjects` summaries now
  carry each subject's `live` decisions with who last acted on them and
  when, `GET /subjects/{key}` returns its `events` in full rather than their
  numbers, the event stream prefers `Last-Event-ID` to `?since=` so a
  browser resumes where it left off, and `GET /` serves the page rather
  than answering as `GET /me`. `make check` now also runs the web view's
  JavaScript tests with Node's own test runner (`make test-js`). The
  [refine session](https://datadouble.tightlinesoftware.com/using/refine/#web-view)
  page describes it.
- **Generated screenshots of the web view**
  ([#321](https://github.com/datadouble/datadouble/issues/321)).
  `make screenshots` surveys an invented shop database with a stand-in
  judge model, serves a refine session on it, drives the web view with
  Playwright, and writes the documentation's images, annotated, to
  `docs/assets/refine/`. Each image's state, crop and annotations are data
  in `dev/screenshots/shots.py`, with annotations placed by element rather
  than by pixel. The
  [screenshots](https://datadouble.tightlinesoftware.com/project/screenshots/)
  page says how to regenerate, change and add them.
- **Web view statuses follow the session's**
  ([#321](https://github.com/datadouble/datadouble/issues/321)).
  A subject reads as Unresolved in the web view only when the session
  counts it unresolved. A table nobody decided, or a column with no
  handling, reads as Unreviewed and says what a build does with it, such as
  "Kept real: the judge found nothing personal", with a Confirm button
  that records the person's `keep` or `keep_real`. `GET /subjects`
  summaries now carry `judged`, the kind the newest verdict gives the
  subject.
- **The web view says what a number refers to**
  ([#321](https://github.com/datadouble/datadouble/issues/321)).
  Evidence, history, stale decisions and table pattern coverage read as
  what the fact or event was, such as "judge read it as free text, 0.62",
  with the number in a tooltip. A change's `why_not` in `GET /changes`
  names who made the later change and when, rather than its number. The
  session's refusals, its stale-decision questions and the reasons it
  writes name a decision, fact, question, inquiry, lock or grant the same
  way, by what it is about, who made it and when, as in "the handling
  decision on crm.contacts.email that ana proposed at 2026-03-02 14:05 UTC".
- **`datadouble refine mcp` and the `datadouble-refine` skill**
  ([#298](https://github.com/datadouble/datadouble/issues/298), decision 202).
  An MCP server over standard input and output wraps a refine session's
  API, so any MCP client can drive a session as an agent with no code of
  its own. It has a tool for each thing a contributor may do: read the
  survey, its unresolved subjects and one subject in full, read the events
  since a sequence number in place of the event stream, run and read
  inquiries, propose and amend decisions, ask, answer and withdraw
  questions, and add code. It has none to accept, reject, supersede or
  close. It reaches the session as `refine pull` does, with the same
  options and environment variables, holds one token and never quotes it,
  and turns `409 stale_version` and `429 too_many_inquiries` into errors
  that say what to do next. It needs the new `mcp` extra,
  `pip install 'datadouble[mcp]'`. The `datadouble-refine` agent skill
  teaches the loop and how to add the server to Claude Code or another
  client. The
  [refine session](https://datadouble.tightlinesoftware.com/using/refine/#mcp)
  page describes it.
- **A refine session starts a survey from hand-written specs, and judges
  what they leave out** (decision 203).
  A new survey served with `--spec` and the pipeline's spec files reads
  the live catalog of the spec's sources and records every table and
  column. Its owner then accepts what the files say, with every other table
  kept and every other column of a kept table keeping real values, so the
  survey renders the files back byte for byte and only drift's questions
  wait for a person. A new `spec.adopted` event records each file's name
  and hash, and the acceptances cite them. Right after it starts serving,
  the session runs a judge pass in the background: for each kept table with
  such columns it does what `datadouble survey` does, as a new `survey`
  inquiry, writes the facts and proposes rules on top of `keep_real`. It
  judges one table fewer at once than the judge model allows, waits out a
  model that goes away, carries on after a restart from the tables it
  hasn't finished without writing a fact twice, and runs the detectors
  alone when there is no judge model. A new survey's first open is written
  whole or not at all, so a session killed partway starts it over. A table
  pattern in `exclude` or `structure_only`, such as `"tmp_*"`, is a subject
  of its own, `pattern/tmp_*`, adopted, rendered and drifted like a table's
  disposition. Each table it matches takes its disposition with no decision
  of its own: `GET /subjects` and `GET /subjects/{key}` report it as
  `covered`, and the web view shows such a table as decided, naming the
  pattern. `GET /survey` reports its progress as
  `judge_pass`, which the MCP server's `get_survey` passes on, and the web
  view shows it as a line that updates as the pass goes. `GET
  /subjects/{key}` now answers for a table or column with no history of its
  own when something under it has some, as an empty subject, rather than
  `404`. The web view no longer marks a JSON path whose column has a
  handling as unresolved, nor a column of an excluded or structure-only
  table. The
  [refine session](https://datadouble.tightlinesoftware.com/using/refine/#start-from-specs)
  page describes it.
- **A judge's example is checked against the sampled values**
  ([#306](https://github.com/datadouble/datadouble/issues/306), decision 204).
  Before an `example` fact is written, the session compares the example
  with each value sampled from the subject, by a rule for its kind: no
  exact copy, no name within a small edit distance, no email at a sampled
  domain other than a reserved one, and no long shared run of digits for
  phone numbers and IDs. An example too close is dropped and the judge
  asked again, up to three calls, and the fact records how many values it
  was checked against and how many examples were rejected, never which.
  The [inquiries](https://datadouble.tightlinesoftware.com/inquiries/#example)
  page describes the rules.
- **Change, confirm and undo decisions in a refine session**
  ([#315](https://github.com/datadouble/datadouble/issues/315), decision 230).
  `POST /changes` gives a subject a new decision in one request, proposed,
  accepted and superseding the current one together, and an undecided
  subject takes its first decision the same way. `POST /sizes` and
  `POST /patterns` add a size or a table pattern, and their `remove`
  endpoints remove one; a size another extends can't be removed. A reason
  is optional when a person changes, accepts or confirms a decision.
  Decisions adopted from a starting spec read as `adopted` until a person
  confirms one with `POST /decisions/{id}/confirm`, which writes a new
  `decision.confirmed` event; `GET /survey` counts them apart from the
  unreviewed ones, and accepting one again is refused. `GET /changes` lists
  the changes people made in the session, newest first, with what each
  replaced and whether it can still be undone, and
  `POST /changes/{id}/undo` undoes one by writing new events, marked with
  `undoes`, that put back what was there: new `decision.reopened` and
  `decision.unconfirmed` events take back a rejection and a confirmation,
  and a superseded decision is accepted again as it was. Only the person
  who made a change, or the session's owner, can undo it, and a later
  change on the same subject blocks it. `GET /patterns/preview` says which
  tables a glob would match, as a build matches them, and which of them a
  spec keeps by name. `refine serve --restart-help FILE` serves a
  deployment's own restart steps as Markdown at `GET /restart-help`, and
  `GET /survey` says whether each source's connection variables are set on
  the server, never their values. The MCP server gains `list_changes` and
  `preview_pattern`, and no tool to decide. The
  [refine session](https://datadouble.tightlinesoftware.com/using/refine/#change)
  page describes it.
- **Deciders, scoped roles and sign-in through a provider**
  ([#304](https://github.com/datadouble/datadouble/issues/304), decision 250).
  A refine session has a third role, `decider`, who accepts, rejects and
  supersedes decisions, answers questions addressed to `role/decider`, and
  places locks. An owner gives a person a role within part of a survey,
  such as decider within `crm.leads`, with `POST /grants/roles`. Role grants
  are events in the survey, so they hold in every later session.
  `refine serve --oidc FILE` lets people sign in through the organization's
  OpenID Connect provider, as the actor and role the file gives them.
- **Decision locks**
  ([#299](https://github.com/datadouble/datadouble/issues/299), decision 250).
  Deciders and owners lock an accepted decision, a subject and everything
  inside it, or a policy, with a reason, through `POST /locks`. Only the
  locker and owners change what a lock holds; anyone else's proposal there
  becomes a question to the locker. An owner can let an agent lock within
  some subjects, and any person who decides there may lift an agent's lock.
- **Agents accept what an owner grants them**
  ([#305](https://github.com/datadouble/datadouble/issues/305), decision 250).
  `POST /grants/agents` lets an agent accept named kinds of decision, such
  as `handling/false_alarm`, within some subjects. Its acceptances are
  marked as the agent's and stay unreviewed by a human. The MCP server
  gains `accept_decision`, `place_lock`, `lift_lock` and `get_access`.
- **A refine session checks hooks, and proposes rules for constant updates**
  ([#319](https://github.com/datadouble/datadouble/issues/319), decision
  220). A hook takes an optional `name`. A refine session parses every hook
  of its spec files with sqlglot, a new dependency, in the source engine's
  dialect, and says whether each `after_transform` hook's SQL `matches` its
  `rewrites`, writes a column it doesn't declare, or can't be read. A judge
  model that reads hooks guesses at what the parser can't. Each statement
  that sets one column to one constant is proposed as the rule that does the
  same (`null`, `fixed`, or an `expression` for some rows), citing the statement as `{"hook": ...}` evidence, and accepting the
  rule takes the statement out of its hook when the specs render.
  `GET /hooks` and the MCP tool `list_hooks` list them. The judge pass
  leaves alone the columns a hook declares it rewrites, and each such
  column's subject names the hook under `rewritten_by`. The
  [refine session](https://datadouble.tightlinesoftware.com/using/refine/#hooks)
  page describes it.
- **Code bases by git URL or server path**
  ([#318](https://github.com/datadouble/datadouble/issues/318), decision
  221). An owner adds a code base with `POST /code`, giving a git URL or a
  directory on the session's server, an optional ref, paths such as
  `["app/", "!spec/"]`, and the name of an environment variable that holds
  a token. The session clones or reads it, finds the SQL in its files, and
  records each table and column use it finds. `POST /code/{name}/rescan`
  reads it again and retires the uses gone, `POST /code/{name}/remove`
  takes it out with the new `code.removed` event, and `GET /code` lists the
  code bases with their uses and which kept tables no code uses.
  `code.added` records the location, ref, paths, credentials variable and
  whether the revision is a commit or a hash of files. Agents record the
  uses a scan missed with `POST /code/uses` and the MCP tool
  `record_code_uses`, and rescan with `rescan_code`; the MCP tool
  `add_code` is gone, since adding a code base is an owner's call. The
  [refine session](https://datadouble.tightlinesoftware.com/using/refine/#code)
  page describes it.

- **A refine session previews a table's rows**
  ([#317](https://github.com/datadouble/datadouble/issues/317), decision 240).
  `GET /preview/{table}` samples up to 50 of a table's rows inside the
  boundary and sends five at a time, under no rules, the spec's rules, or
  the spec's rules with open proposals on top, applied as the `try_rule`
  inquiry applies them. By default every value that would be real is a
  stand-in of the same shape, made from its class: a fake email for an
  email, a valid date for a date, and so on. With `refine serve
  --allow-real-preview`, the session's owner may ask for real values. Each
  real response is recorded in a new `preview.viewed` event, with the
  table, the rule mode and the row count and never a value, and tells
  browsers and proxies not to keep it. A value is never cut short; one
  response holds at most 4 MiB of rows. The web view's grid for it comes
  in a later change. The
  [refine session](https://datadouble.tightlinesoftware.com/using/refine/#web-preview)
  page describes it.
- **Work claims in a refine session**
  ([#300](https://github.com/datadouble/datadouble/issues/300), decision 205).
  A driver claims a subject with `POST /claims` so others leave it, and
  everything inside or around it, alone; another actor's overlapping claim
  gets `409 claimed`, naming the claimant and when the claim expires.
  Claims are advisory, last 30 minutes, renew with every write their
  claimant makes about the subject, and live in memory only. `GET /claims`,
  `GET /survey`, `GET /subjects/{key}` and the event stream show them, and
  the MCP server has `claim_subject`, `release_claim` and `list_claims`.
  The
  [refine session](https://datadouble.tightlinesoftware.com/using/refine/#claims)
  page describes them.
- **Inquiry budgets**
  ([#301](https://github.com/datadouble/datadouble/issues/301), decision 206).
  The owner limits what each actor's inquiries use in any hour, inquiries,
  rows read and judge calls, with `POST /budgets`, which writes a new
  `budget.set` event so budgets outlast a restart. A budget with no holder
  is the default for every person and agent. An inquiry over budget gets
  `429 over_budget`, naming the limit and when it frees up, and is never
  queued. The judge pass spends a budget of its own, `session/survey`'s,
  and waits when it runs out. `GET /budgets` shows every budget and what
  it used, and the MCP server's `get_budgets` passes it on. The
  [refine session](https://datadouble.tightlinesoftware.com/using/refine/#budgets)
  page describes them.
- **The web view decides, previews and asks the assistant**
  ([#316](https://github.com/datadouble/datadouble/issues/316),
  [#320](https://github.com/datadouble/datadouble/issues/320),
  [#307](https://github.com/datadouble/datadouble/issues/307),
  [#317](https://github.com/datadouble/datadouble/issues/317)).
  The page has tabs for the schema, sources, sizes, table patterns and,
  when the session has them, code and hooks, each with how many of its
  subjects wait for a person. Every subject has one status, shown by color,
  icon and word, and chips choose which statuses the schema tree shows; a
  name filter takes globs. Whoever decides at a subject accepts, rejects,
  changes, confirms and locks from the page, and a contributor proposes;
  every change can be undone from its message or from the Changes drawer.
  The row preview is a grid with a fixed header, resizable columns, an
  inspector for whole values and JSON, and keyboard navigation, and it asks
  before the first real values each time the page loads. An assistant
  panel proposes a handling from a verdict, shows checked synthetic
  examples, says how code uses a column, estimates sizes and suggests
  patterns for dead tables. `POST /assistant` turns a request in plain
  words into a plan of the same API calls, using the session's judge model
  and never a value; the page shows the plan and sends it, as the person,
  only once they confirm. A proposed handling's reasoning says which verdict
  it rests on and why that kind gets that handling. With several sources, a
  subject's path starts with the source that holds its table, which `GET
  /subjects` now gives each table as `source`. The Access drawer shows claims, budgets, roles,
  agents' grants and locks, and lets an owner change them. The
  [refine session](https://datadouble.tightlinesoftware.com/using/refine/#web-view)
  page describes it.
### Changed

- **Policies in a survey**
  ([#302](https://github.com/datadouble/datadouble/issues/302), decision 260).
  A policy, `policy/<name>`, states a rule once, such as "staff names stay
  real", with a selector over subject keys, column names and judge verdicts,
  and the handling or disposition it decides. Only a person accepts one.
  Accepting it decides every subject it selects that no person decided, as
  the policy's own actor, and it goes on deciding subjects that come to
  match it as facts arrive. Its decisions rest on it, so superseding it
  flags them all stale with one question, and rendered specs name the
  policy beside each one. `GET /policies` and the MCP tool `list_policies`
  show what a policy selects before anyone accepts it.
- **The documentation leads with the survey-and-refine path**
  ([#321](https://github.com/datadouble/datadouble/issues/321)). The home
  page and the README start with the problem, a simple complete spec for a
  small shop, and the concepts in a paragraph each. A new
  [concepts](https://datadouble.tightlinesoftware.com/concepts/) page
  explains sources, sizes and subsets, anonymization rules, verify and the
  PII scan, the privacy boundary, the build, surveys, refine sessions and
  rendering, each linking to its full page. A new walk-through,
  [writing a spec with survey and refine](https://datadouble.tightlinesoftware.com/using/survey-and-refine/),
  goes from nothing to a built image: `datadouble survey`, `refine serve`,
  every region of the web view by name, deciding tables and columns, the
  assistant, the row preview, sizes, `refine pull` and the build. An
  `llms.txt` at the site's root lists the key pages for coding agents, and
  the agent skills point at the walk-through. The site's
  navigation is now Get started, Guides, Reference, Design and Project.
  The engines, the pipeline diagram and the design principles move from the
  home page to the concepts and architecture pages. The walk-through shows
  the generated screenshots of the web view, each beside the idea it
  explains. No page is removed.
- **`datadouble survey` replaces `datadouble discover`**
  ([#292](https://github.com/datadouble/datadouble/issues/292), decision 200).
  A survey profiles the source as discover did, then starts the pipeline's
  survey with what it found: facts for sizes, counts, shapes, labels,
  verdicts and references; decisions for clutter, inferred references,
  rules that fit the personal-looking columns, and a size per time window,
  each accepted by `session/survey` and unreviewed until a person accepts
  it; and questions for what it can't decide. Where a decision or proposal
  already there says otherwise, such as a hand-written spec's choice, it
  proposes its own without accepting it and asks the owner which it should
  be. It renders the pipeline's specs, now with accepted references as
  `subset.virtual_fks` entries, which drift reads back, and closes. Run it with `datadouble survey --spec SPEC --state DIR
  --pipeline NAME`; `--sample-rows`, `--timeout` and `--windows` keep their
  names. `discover` is removed, with its `bundle.json`, `summary.md`,
  `suggested.yml`, `sizes/` and the `sample` level, so `--output`,
  `--level`, `--acknowledge-destination` and `--sample-values` are gone.
  The `discover_failed` error is now `survey_failed`. To move, rename the
  spec's `discover:` section to `survey:` (it holds `model`), and run a
  survey where you ran discover, then review it in a refine session. The
  `datadouble-discover` agent skill is now `datadouble-survey`. The
  [survey](https://datadouble.tightlinesoftware.com/using/survey/) page
  describes it.

## [0.1.4] - 2026-12-09

### Fixed

- **A table with many JSON paths no longer stops discover's judging**
  ([#279](https://github.com/datadouble/datadouble/issues/279), decision 194).
  The judge asked about every column and path in one call, so a table whose
  JSON columns held 150 paths got an answer long enough for a gateway to cut
  it off, and that failure ended judging for every table after it. A call
  now asks about at most 40 columns and paths, a wider table goes in several
  calls, and each call caps its answer's length. A table whose call still
  fails after its retries loses only its own verdicts; discover stops using
  the model only after three tables in a row fail.
  A new model list field, `cap_answers`, turns the length cap off for a
  model that reasons before it answers.

## [0.1.3] - 2026-12-09

### Changed

- **Oracle builds script the schema about three times faster.** The Oracle
  adapter now asks for object definitions one type at a time per schema
  instead of one object at a time, which reloaded the same metadata for every
  table with LOB columns. The statements it writes are unchanged. Working
  containers, whose databases are thrown away, also stop in under a second
  instead of 10.

## [0.1.2] - 2026-12-09

### Added

- **Model calls that fail on the way are tried again**
  ([#277](https://github.com/datadouble/datadouble/issues/277), decision 191).
  A connection error, a timeout, status 408, 429 or 5xx, or a proxy's error
  page in place of JSON no longer ends
  discover's use of a model: the call is tried again, waiting 5 seconds and
  doubling up to 120, six tries in all, and a `Retry-After` from a busy
  server is honoured. New model list fields `retries`, `retry_wait` and
  `retry_wait_max` change that; see [When a call fails on the
  way](https://datadouble.tightlinesoftware.com/using/choosing-models/#retries).

### Changed

- **The production boundary is now called the privacy boundary,** in the
  docs, the skills and every message, including the error a run gives on an
  unmarked machine ([#269](https://github.com/datadouble/datadouble/issues/269),
  decision 190). What the mark protects is where real personal data may go,
  and that can differ from production: a hosted model platform covered by
  your data agreements can be inside it, and a vendor's production machine
  can be outside. [Drawing the
  boundary](https://datadouble.tightlinesoftware.com/ci-cd/#drawing-the-boundary)
  explains how to decide which machines and services belong inside.
  `DATADOUBLE_BOUNDARY=inside`, the `datadouble-boundary` ConfigMap and the
  `outside_boundary` error code are unchanged, so nothing needs updating.

### Fixed

- **Discover prints what it found in each table again when it judges
  several at once.** With `concurrency` above 1, the per-table "judged"
  lines were lost.
- **Starting Elasticsearch nodes takes about 7 seconds less** wherever no
  cloud instance metadata service answers. Datadouble's nodes now skip the
  S3 module's region lookup, which they never need: they only use
  filesystem snapshot repositories.
- **Discover's progress lines say which tables are excluded.** An excluded
  table is listed as "excluded, not read" instead of looking as if it were
  sampled.

## [0.1.1] - 2026-12-09

### Added

- **`discover` judges several tables at once** when the model's entry in the
  machine's model list sets `concurrency`
  ([#262](https://github.com/datadouble/datadouble/issues/262), decision 189).
  A judge call spends nearly all its time waiting for the server, so four at
  a time judges a source about four times as fast. Without it, discover
  judges one table at a time, as before. The bundle and summary keep the
  tables' order, and a failing call still stops judging and is recorded once.

## [0.1.0] - 2026-12-09

### Added

- **`scrub` replaces names and street addresses in free text, with the
  span model, when a rule lists `person` or `address`**
  ([#248](https://github.com/datadouble/datadouble/issues/248), decision 184).
  Each name gets the `name` fake of the same text, and each address the
  `street_address` fake, from the fictional vocabulary, so a name in a note
  gets the fake a `faker: name` rule gives it in its own column. The model
  comes from the machine's model list: the entry a rule names with the new
  `model` field, or else the one `discover.model` names, or else the list's
  first. The plan names each rule's entry and lists the entries in
  `plan.json`, and it fails when the list is empty, holds no such entry, or
  the entry is a generative (`openai`) model. The transform starts each
  model once per build, sends each column's distinct values in batches of
  about 50,000 characters, and reports how many values it has read, never
  the values. A model that can't start or fails partway fails the build.
  The model reads about 6,000 characters a second on a CPU, so these kinds
  are opt-in per column, and `discover` suggests them only where it
  labelled names or addresses. Read
  [Names and addresses](docs/anonymization.md#scrub-names).
- **AI-assisted discovery: `discover` has a generative model inside the
  boundary judge each table for personal data** (decision 185). List a
  model your organization runs behind an OpenAI-compatible API with kind
  `openai`, its `url`, `model` and a `key` reference (`{env: ...}` or
  `{file: ...}`). Discover sends it each copied table's schema and sampled
  rows, each value cut to 500 characters, and the model answers with a kind
  and a confidence per column and JSON path, through a JSON schema whose only
  free field, a JSON path, must be one discover found. Personal verdicts become gaps with suggested rules: `high` at
  confidence 0.8 or more with every call agreeing, `review` otherwise. A
  sure `none` clears a column flagged only by its name. Without a
  generative model, `summary.md` opens with a "Best effort" note. The
  bundle gains `classifier.judged` and `calls`, and per-column `verdicts`.
  Read [AI-assisted discovery](docs/using/ai-assisted-discovery.md).
- **`discover` says what the model found in each table as it judges.** The
  progress line for each judged table names every column and JSON path the
  model found personal, with its kind and confidence, and counts the rest:
  `judged crm.contacts in 12s: email_address looks like email (0.95); 14
  columns nothing personal`. Names and kinds only, never values.
- **`discover` samples across each table.** MySQL reads a table whole when
  it is no bigger than the sample, and a bigger one with a single-column integer key
  as the newest rows plus eight runs from random points of the key. Text
  and JSON columns with fewer than 20 non-empty values in the sample get up
  to 50 more. Each table's `sampling` says how it was read, and
  `summary.md` lists tables sampled from one end.
- **`discover` labels names and street addresses in free text with a model
  inside the boundary**
  ([#248](https://github.com/datadouble/datadouble/issues/248), first pass).
  Sampled text and JSON strings go to a span model that runs on the machine,
  by default `knowledgator/gliner-pii-base-v1.0` in the new `span-model`
  image, and only positions, kinds and scores come back. The bundle gains
  `classifier` and per-column `labels`, `summary.md` a "Labelled by the
  model" section, and labelled columns without a rule become gaps. A
  machine lists the models it allows in the file `DATADOUBLE_MODELS` names,
  and a spec picks one with `discover.model`. A name the machine doesn't
  list fails the run, as does a server running another model than its entry
  names; a model that won't start leaves the detectors working alone. Read
  [Choosing the models discover and verify use](docs/using/choosing-models.md).
  The model reads after every source query is done, at most 200 values per
  table, each cut to 2,000 characters, and discover prints a line per table
  it labelled with how long it took. A MySQL or PostgreSQL profiling query
  that finds its connection dropped reconnects and runs once more, with a
  warning; `discover --quiet` turns progress lines off. A `person` or
  `address` label makes a high gap only with a best score of at least 0.8
  in at least 20% of the values read, and a review gap over one of those
  bars. The model also reports places as `location`, which never make a gap
  alone, and short, repeated values such as state names are reviewed at
  most.
- **The `kubernetes` runtime takes `node_selector` and `tolerations`, and
  every pod Datadouble defines carries them**
  ([#258](https://github.com/datadouble/datadouble/issues/258)). Clusters
  that keep workloads on tainted node pools, or let only some pools reach a
  source or a model server, needed hand-edited Jenkinsfiles before. Now the
  runtime's engine pods, every Jenkins Kubernetes agent pod and every Argo
  CD chart pod run on the nodes `node`, `node_selector` and `tolerations`
  allow. Tolerations take Kubernetes' own form, and `ci init` refuses one
  Kubernetes would reject or misread. Agent pods for jobs that start no
  engines, such as `fetch`, and the Argo CD chart's pods now also follow
  `node`, so regenerate your jobs with `ci init` after upgrading. Read
  [Which nodes pods run
  on](https://github.com/datadouble/datadouble/tree/main/adapters/kubernetes#which-nodes-pods-run-on).
  Decision 186.

### Changed

- **`discover` suggests `faker: credit_card` and `faker: national_id` for
  card and national ID columns,** in place of `format_preserving`, whose
  fakes the PII scan often flags as real: about a quarter of Luhn-valid
  cards, most US Social Security numbers. `format_preserving` is still
  suggested for those numbers in integer columns, which the scan doesn't
  read. The anonymization docs' card example uses the faker.

### Fixed

- **A resumed run no longer fails because a killed run's server started
  late on the same data** ([#239](https://github.com/datadouble/datadouble/issues/239),
  decision 187). A run killed while it started a server left its `docker
  run` or `kubectl create` behind, and the server could start after the
  resumed run had remade the stage, sharing its data path. The resumed
  server then failed with `the server stopped while starting`. Servers'
  containers and pods are now named `datadouble-<hash>-<n>` from the stage
  directory and the paths they mount, the same in every attempt, and
  starting one removes anything already under its name.
- **A server that stops while starting says why.** The error quotes the
  first line of the server's log that names an exception, or else its last
  line, rather than always the last. Elasticsearch's last line,
  `died while starting up`, hid the reason; its JSON record of the failure
  is shortened to the message and error, such as `fatal exception while
  booting Elasticsearch: java.lang.IllegalStateException: failed to obtain
  node locks`.

## [0.0.12] - 2026-12-08

### Fixed

- **`scrub` replaces every email the PII scan finds, and a cut to fit a
  column never keeps part of a fake**
  ([#246](https://github.com/datadouble/datadouble/issues/246)). `scrub`
  wanted a top-level domain of two or more letters, so in `x@host.com-2` it
  left `-2` on the fake, and the scan read the fake's domain as
  `example.com-2` and failed verification. It now finds emails with the
  scan's own pattern. A replacement cut to fit its column could also end in
  part of a fake, such as `someone@example.c`, which the scan flags too.
  Scrubbed text is now cut before the fake the cut would split, a fake email
  keeps its domain and loses the end of its name, and any other cut fake
  the scan would flag fails the run, naming the column. Decision 180.

## [0.0.11] - 2026-12-07

### Fixed

- **A value rule's replacement that is longer than its column allows is cut
  to fit, instead of failing the transform**
  ([#242](https://github.com/datadouble/datadouble/issues/242)). A fake can
  be longer than what it replaces, so `scrub` on a MySQL `TEXT` column whose
  notes already fill its 65,535 bytes, or a `faker` email on a `VARCHAR(n)`
  the real values only just fit, failed with "a value is longer than the
  column allows". The MySQL, PostgreSQL, SQL Server and Oracle adapters now
  give each text column's limit, in characters, bytes or UTF-16 code units
  as the engine counts, and a `faker`, `hash`, `format_preserving` or
  `scrub` replacement that doesn't fit is cut to its longest start that
  does. The cut keeps only replaced text, never any of the original. A
  `paths` document can't be cut and still be JSON, so one that doesn't fit
  fails the run, naming the column, its limit and the document's length.
  The run warns how many replacements it cut in each column, so a column
  too small for its fakes shows up. Decision 179.

## [0.0.10] - 2026-12-07

### Added

- **`scrub` replaces card numbers and national IDs in free text**
  ([#198](https://github.com/datadouble/datadouble/issues/198)). A rule can
  now list `credit_card` and `national_id` beside `email` and
  `phone_number`, as in `scrub: [email, phone_number, credit_card,
  national_id]`. Both are found with the PII scan's own detectors for the
  packs in `verify.pii_scan.locales`, so `scrub` replaces what the scan would
  flag and leaves what it wouldn't: a US Social Security number or a UK
  National Insurance number is replaced with its pack's `national_id` fake,
  and a card number with a fake that fails the Luhn check. A text column
  that held them no longer needs `null` or an `expression` of nested
  regular expressions to pass verification. `scrub` still doesn't find
  names or addresses in prose. The plan fails when a rule lists a kind no
  listed pack has a detector for. Decision 177.
- **A `credit_card` faker kind**
  ([#198](https://github.com/datadouble/datadouble/issues/198)). Its fakes
  start with a card brand's prefix and, for a card number written with
  only spaces or dashes between its digits, keep its length and groups. Their
  check digit is always wrong, so no issued card has them and
  verification passes them.

### Changed

- **New logo: a big database and its small copy, as a line drawing.** It
  replaces the rendered app-icon logo in the README, the docs header, the
  favicon and the Apple touch icon. `docs/assets/logo.svg` is the source.
- **`discover` suggests `scrub` for free text holding card or Social
  Security numbers**
  ([#198](https://github.com/datadouble/datadouble/issues/198)), listing
  `credit_card` and `national_id` beside any emails and phone numbers it
  found, where it used to suggest `null` or an expression.

## [0.0.9] - 2026-12-05

### Added

- **The spec's `layout` section names each generation's directory and files**
  ([#220](https://github.com/datadouble/datadouble/issues/220)). Two
  templates, `directory` (default `%{time}-%{version}`) and `file` (default
  `%{file}`), take `%{spec}`, `%{group}`, `%{engine}`, `%{line}`,
  `%{version}`, `%{time}` and `%{id}`, and `file` also `%{directory}`.
  `directory` must use `%{time}` or `%{id}`, and `file` must end with
  `%{file}`, the fixed part of each name, so
  `directory: "%{spec}-%{time}-%{version}"` with
  `file: "%{directory}-%{file}"` stores
  `shop-qa/omnibus/mysql-8.4/shop-qa-20261205T190134Z-8.4.11/shop-qa-20261205T190134Z-8.4.11-logical.tar.gz`.
  The build renders the names once, when it packages the image, and records
  them in the summary; every later step uses the recorded names, so changing
  the layout never strands older generations. The defaults keep today's
  names. Decision 176.

### Changed

- **`prune` prints each generation it removes as `<directory> (<id>)`**
  ([#220](https://github.com/datadouble/datadouble/issues/220)), so its
  output matches both the store's listing and the channels.
- **BREAKING: the image summary's format is 3 and the index's is 3**
  ([#220](https://github.com/datadouble/datadouble/issues/220)). The
  summary's identity and each index entry now carry `file_prefix`. Nothing
  reads format 2. After upgrading, 0.0.8's summaries in stores and staging
  are skipped with a warning, and `fetch` through `http` rejects the old
  `index.json` until the next `promote` rewrites it. Build, promote and
  fetch again, as after upgrading to 0.0.8.

### Fixed

- **SQL Server's development and test server runs 2022 CU27**
  ([#222](https://github.com/datadouble/datadouble/issues/222)). Microsoft
  withdrew the CU28 image from its registry, so it can no longer be pulled.
  The docs and the spec skill now say what a source on a withdrawn update
  needs: `sources.<name>.image` naming a copy of that update's image in a
  private registry.

## [0.0.8] - 2026-12-05

### Added

- **`prune.keep_older_servers` drops images built by an older server**
  ([#216](https://github.com/datadouble/datadouble/issues/216)). Set to
  `false`, `prune` removes every generation in an image line that an older
  server built than built the line's newest generation, even within `keep`
  and `keep_days`, though never a channel's target. Versions compare by
  their numbers, so 8.4.9 is older than 8.4.13, and the newest generation by
  build time is the reference, so a build on a downgraded server never loses
  the newest image. It applies to the stores, the export stores and
  `--target staging`. It defaults to `true`, which keeps today's behaviour.
  Decision 175.

### Changed

- **Each generation is stored in a directory people can read**
  ([#216](https://github.com/datadouble/datadouble/issues/216)). An image
  line now holds one directory per generation, named for the build's start
  in UTC and the server version that built it, such as
  `postgres-18/20261204T151100Z-18.4/`, with `logical.tar.gz`,
  `physical.tar.gz`, `summary.json`, `verify.json` and `sigstore.json`
  inside. Staging is laid out the same way. Generation IDs still identify
  images in summaries, channels, the index, copies and PV labels;
  `index.json` now lists each generation with its directory, and
  `promote --generation` and `activate` accept either the ID or the
  directory's name. `promote` and `fetch` print the directory with the ID,
  and `prune` prints the directory. Decision 175.

  **Upgrading:** nothing reads the flat layout, so after upgrading:

  - **Build stores.** The old `<id>.*` files are invisible. `promote` says
    there are no images until a build stores one in the new layout, and
    `prune` never removes the old files.
  - **Export stores.** `fetch` fails until the first new `promote`: from a
    store it can list, it finds no image lines; through `http`, the old
    `index.json` is rejected as not a valid image index. `promote` writes a
    new index and moves the channel, and `fetch` works again.
  - **Staging.** Each old `<line>/<id>/` directory is skipped with a warning
    on standard error by every staging command. Until `fetch` stages a new
    generation, `replicate` and `activate` fail, saying the active generation
    is not staged. Copies already made are independent of the staged image
    and keep working; `release` and `prune` remove them as before.

  So build, then promote, then fetch. After that, delete the old files by
  hand, since `prune` no longer sees them: in each build store and export
  store, the files directly under `<spec>/<group>/<engine>-<line>/` named
  `<16 hex digits>.*`; in staging, the directories there named by a 16-hex
  ID (and any `<id>.partial-*` or `<id>.deleting-*` left behind). With GNU
  find, for a filesystem store or staging root:
  `find ROOT -mindepth 4 -maxdepth 4 -regextype egrep -regex '.*/[0-9a-f]{16}([.].*)?' -exec rm -rf {} +`.
  In S3, delete the keys matching `<spec>/<group>/<engine>-<line>/<16 hex>.*`.

## [0.0.7] - 2026-12-04

### Added

- **Docker agents can bind the spec's directories from another path on the
  runner** ([#207](https://github.com/datadouble/datadouble/issues/207)).
  `ci init --host-path PATH=HOST` binds every path a job mounts
  under `PATH` from the same place under `HOST`, while the job still sees the
  spec's paths. A spec whose jobs run partly as Kubernetes pods and partly on
  a Docker host that mounts the same storage elsewhere no longer needs a
  symlink on that host. It works on GitHub Actions, GitLab and Jenkins Docker
  agents, and a job that starts engines on the `docker` runtime refuses it.
  Decision 171.
- **Kubernetes pods can run as an existing service account**
  ([#209](https://github.com/datadouble/datadouble/issues/209)).
  `ci init --service-account NAME` makes Jenkins' Kubernetes agents and Argo
  CD's jobs run as an account that already exists in the side's namespace,
  instead of `datadouble-<spec>-<side>`. The setup steps then ask you to check
  its RBAC rather than create an account, and the Argo CD chart creates no
  account or RBAC of its own. A spec tried under a temporary name can run as
  the side's usual account. Decision 172.

- **Agent skills for verification, real values and the export gateway**
  ([#211](https://github.com/datadouble/datadouble/issues/211)).
  `datadouble-verify` gets a build through verification: what each check and
  PII-scan finding means, and a fix by rule, hook or narrow allow entry,
  built again at every size. `datadouble-sensitive-data` is the gate before
  a skill reads any real value: it finds which model endpoint the
  conversation runs on, asks whether the organization approved it for the
  data, and works from value-free output when it didn't. The skills' rule 6
  and `datadouble-discover`'s sample level now go through it.
  `datadouble-export-gateway` sets up a web server that serves the export
  store to `fetch` over HTTPS. `datadouble-pipeline` now walks through a
  pipeline from scratch, tries a changed spec under a temporary name, and
  removes what a finished trial leaves. Decision 173.
- **`prune` removes old generations' work directories**
  ([#206](https://github.com/datadouble/datadouble/issues/206)).
  `prune --target work --work DIR` keeps the spec's newest `prune.keep`
  generation directories, failed ones included, and any started within
  `prune.keep_days`, and removes the rest. It never removes a generation a
  run is using, nor anything it can't tell is a generation directory. Given
  `--work`, `ci init` adds it to the production `prune` job, which now
  mounts the work directory. A run now holds a lock on its generation's
  directory and touches a heartbeat file in it every five minutes, so a
  second run of the same generation fails at once and `prune` leaves a
  generation alone while either says it is in use. The work volume needs
  file locking, as NFS without `nolock` has. If `prune` can't remove a file,
  it removes the rest and then fails, naming the file. Decision 174.

## [0.0.6] - 2026-12-03

### Changed

- **Verify scans each image for personal data once**
  ([#204](https://github.com/datadouble/datadouble/issues/204)). Every format
  of an image holds the same rows, so the PII scan now runs on the first
  format that restores rather than on each. Every format is still restored and
  its row counts, references and assertions checked. Decision 170.

### Fixed

- **Value rules no longer write NULL for values that differ only in trailing
  spaces** ([#202](https://github.com/datadouble/datadouble/issues/202)). On
  MySQL and SQL Server, a column holding both `Smith` and `Smith ` lost one of
  them from its table of replacements, so its rows became NULL, or the
  transform failed on a NOT NULL column. Each value now gets its own
  replacement.

## [0.0.5] - 2026-12-03

### Security

- **Physical images no longer hold values that anonymization replaced**
  ([#185](https://github.com/datadouble/datadouble/issues/185)). A physical
  image was a copy of the working database's files, and those files kept
  replaced values in undo and redo logs, write-ahead logs, doublewrite files
  and freed pages. The package stage now restores the anonymized data into a
  freshly initialized server and packages that server's files (MySQL,
  PostgreSQL, SQL Server, Oracle, MongoDB, Elasticsearch, OpenSearch). Rebuild
  physical images made by earlier releases, and treat existing copies of them
  as holding production values. Packaging a physical image now takes about one
  more restore of the database; logical-only builds are unchanged. Server
  state outside the databases that a logical image doesn't carry, such as
  accounts a hook creates, no longer reaches physical images. Decision 157
  records this.

### Added

- **`datadouble run` reports its progress on standard error while it works**
  ([#189](https://github.com/datadouble/datadouble/issues/189)). A build
  used to write nothing until it ended, so a CI log stayed empty for hours
  and a slow stage looked the same as a hung one. Each stage now writes a
  line when it starts and when it finishes, with its time, and the last
  line gives the run's outcome. Most adapters name each table they extract,
  load and anonymize as `n of total`, and verify, package and store name
  their steps. A heartbeat after a minute without other output says what is
  still running, with rows, documents, keys or bytes so far where the
  adapter counts them. The lines are plain text for CI logs and never show
  data values. Standard output, and so `--json`, is unchanged. `--quiet`
  turns them off. A JSON request to `datadouble api` writes them only with
  `"progress": true`.

- **Locale packs for the PII scan and the fakers, and a `gb` pack**
  ([#188](https://github.com/datadouble/datadouble/issues/188)). The scan
  only knew American phone numbers and Social Security numbers, so a UK
  mobile number or a German IBAN passed verification, and the report didn't
  say what it had checked. `verify.pii_scan.locales` now names the packs to
  scan with, `[us]` by default, which behaves exactly as before. The `gb`
  pack finds UK phone numbers, National Insurance numbers (`gb-nino`) and
  IBANs (`iban`), and its fakes use Ofcom's drama numbers. `faker` rules
  draw from the first pack, or from the one a rule names with `locale`.
  `scrub` finds the phone numbers of every listed pack. New faker kinds
  `national_id` and `iban` give fakes the scan accepts. The run output, the
  `pii scan` check and the image summary name the packs that ran. If your
  data comes from the UK as well, add `locales: [us, gb]`.

- **PostgreSQL copies extensions' configuration tables**
  ([#117](https://github.com/datadouble/datadouble/issues/117)). Tables an
  extension lists in `pg_extension.extconfig`, such as `pg_cron`'s
  `cron.job`, are now in the catalog like any other table, so seeds,
  `unselected`, `exclude`, `structure_only` and `anonymize` rules apply to
  them, and a copy keeps the selected scheduled jobs. Where the extension
  gives a condition that marks the rows it inserts itself, those rows are
  left out, and its sequences move past the copied rows. `cron.job.command`
  can hold credentials, and its `database` and `username` columns name the
  source's database and roles, so anonymize them, and turn off jobs that
  copies should not run. Each such table records the extension that makes it
  (`made_by`), and omitting the extension without excluding its
  configuration tables fails the plan. Re-lock after upgrading if a source
  has such an extension, since its configuration tables are new to the
  catalog.
- **Anonymization rules for values inside JSON documents**
  ([#174](https://github.com/datadouble/datadouble/issues/174)). A `paths`
  rule gives each JSON path in a column, such as `$.Email` or
  `$.Contacts[*].Phone`, its own `faker`, `hash`, `format_preserving` or
  `null` rule, and a string holding JSON can take `paths` again. Fakes come
  from the same deterministic generator as whole-column rules, so the same
  email gets the same fake inside JSON and out. Only values that exist
  change, and text that is not JSON stays as it is. It works on text
  columns on every engine with value rules, and on JSON columns in
  PostgreSQL, MySQL and SQL Server. Use it instead of hooks or expressions
  built on `JSON_SET`.
- **A `scrub` strategy for free text**
  ([#175](https://github.com/datadouble/datadouble/issues/175)).
  `scrub: [email, phone_number]` replaces the emails and North American
  ten-digit phone numbers it finds inside text and keeps the rest, so notes
  and survey answers stay useful without hand-written `REGEXP_REPLACE`
  expressions. Each match gets the same fake its value gets in a column of
  its own. It works on text columns on every engine with value rules, and
  as the rule at a JSON path.

- **`transform` anonymizes large tables in chunks and commits as it goes**
  ([#171](https://github.com/datadouble/datadouble/issues/171)). The SQL
  engines no longer run the whole stage in one transaction, which on a large
  table meant an undo log as large as the change, locks held for hours and a
  rollback of everything when the last statement failed. A table whose
  primary key is a single integer column that no rule changes is updated
  in chunks of the new `transform.chunk_rows` (10,000 rows by default), each
  committed on its own. Other tables get one statement, as before. A failed
  transform is still never packaged: a resumed build starts it again from a
  fresh copy of the loaded database. Decision 156 records this.

- **The plan refuses anonymization rules on generated columns**
  ([#182](https://github.com/datadouble/datadouble/issues/182)), naming the
  columns each is computed from. Such a rule used to fail in `transform`,
  hours into a build, because MySQL, PostgreSQL, SQL Server and Oracle
  refuse to update a generated column. Anonymize the source columns instead;
  the copy recomputes the generated column. The catalog lock records each
  generated column's sources as `generated_from`, so the generated columns
  in an existing lock show as changed once: re-lock after upgrading.
- **`datadouble discover` profiles a spec's sources to help write the spec**
  ([#176](https://github.com/datadouble/datadouble/issues/176)). It reads
  catalog statistics and small, time-limited samples from MySQL and
  PostgreSQL sources, and writes counts, classes and shapes: table sizes,
  rows per time window, personal-looking columns without an anonymization
  rule (JSON paths included), inferred references and clutter tables. It
  also writes suggested `exclude`, `virtual_fks` and `anonymize` entries and
  the seeds for each size, for a person to review; it never edits the spec.
  The default `profile` level writes no data values. `--level sample` also
  writes a few rows per table to a separate `samples.json`, and needs
  `--acknowledge-destination` to name where those values will go. Both levels
  run only inside the production boundary. See
  [discovering what to copy](https://datadouble.tightlinesoftware.com/using/discover/).
- **A `datadouble-discover` agent skill** works through discover's evidence
  with the person: sizes, which tables to keep, and rules that keep fake
  values consistent. It reads sampled values only when the person asks for
  the sample level and names where they go.

- **BREAKING: the PII scan finds IP addresses, unformatted phone numbers and
  personal data inside JSON documents**
  ([#178](https://github.com/datadouble/datadouble/issues/178)). It now reads
  JSON columns too, parses JSON documents (and JSON strings inside them that
  hold documents), and reports findings by column and JSON path, such as
  `events.payload$.user.email`. A path names only keys that repeat across
  the column's documents; others are `.*`. Public IPv4 and IPv6 addresses
  fail verification, as do E.164 numbers and bare ten-digit numbers in a
  column or key named for a phone. A build that passed before can fail if its
  data held any of these. Cover the column with a rule, or allow the values
  with the new `table.column$.path` keys under `verify.pii_scan.allow`. These
  are reported as warnings that don't fail the build: bare ten-digit numbers
  in other fields (`possible-phone`), values under name, address, postcode
  and date-of-birth keys inside JSON, and Oracle LOB values over 16 MB, which
  are not scanned. Verification checks have a new `warning` field, and `run`
  prints warnings. The scan's summary check now counts locations (columns or
  paths) rather than columns. An allow entry can also map kinds to patterns
  (`payment-card: ["%"]`), so that it excuses only those kinds.

- **Keyless signing on GitLab.com**
  ([#153](https://github.com/datadouble/datadouble/issues/153)). A keyless
  `build` job that `ci init --system gitlab` writes requests an ID token for
  Sigstore (`id_tokens:` with `aud: sigstore`) and passes it to cosign, so
  `ci init` no longer refuses `signing.cosign.keyless: true` on GitLab. The
  public Sigstore instance accepts GitLab.com's tokens only; a self-managed
  GitLab still signs with a key pair. `trust.cosign` names the project's CI
  configuration and branch as its `identity`, with `https://gitlab.com` as
  its `issuer`.

### Fixed

- **Pull requests from forks upload their coverage to Codecov**
  ([#116](https://github.com/datadouble/datadouble/issues/116)). The upload
  needed a `CODECOV_TOKEN` secret, which GitHub never gives a fork's pull
  request, so it never ran. Forks now upload without a token, as Codecov
  allows for public repositories, and the secret is no longer used.
- **Physical images shrink when anonymization frees space**
  ([#172](https://github.com/datadouble/datadouble/issues/172)). Since a
  physical image is now built on a clean server, a rule that blanks a large
  column no longer leaves the image as large as the original data.

- **`follow.down` and `edges` name the excluded table when an entry names
  its reference** ([#114](https://github.com/datadouble/datadouble/issues/114)).
  The plan used to say such a reference matched nothing in the catalog,
  which reads as a misspelling.
- **`import-jailer` refuses a subject's limit order**
  ([#115](https://github.com/datadouble/datadouble/issues/115)), naming the
  subject, as it refuses a limit. It used to ignore the order.
- **`extends` refuses a symbolic link that leads out of the spec's
  directory** ([#137](https://github.com/datadouble/datadouble/issues/137)).
  Such a link read fine locally, but the CI job got the directory with a
  link to a file it doesn't have. A link with an absolute target, or one
  that leaves the directory and comes back, fails too. The error names the
  link and its target. Paths are still recorded as written, and ConfigMap
  mounts keep working. Decision 164 records this.
- **Request errors name a spec source's fields by their path in the JSON
  request** ([#138](https://github.com/datadouble/datadouble/issues/138)),
  such as `spec_source.mounted.path`, rather than with the source's kind
  twice. A `spec_source` that is none of the kinds is reported at
  `spec_source` rather than at `command`.
- **The subsetting examples no longer pin `as_of`**
  ([#162](https://github.com/datadouble/datadouble/issues/162)), and the
  page says that leaving it out moves the window forward with each build,
  while pinning it copies the same rows every time.
- **Copies that `replicate`, `claim` and `prune` retire are withdrawn**
  ([#104](https://github.com/datadouble/datadouble/issues/104)). Only
  `release` used to withdraw a removed copy's announcements, so a stale pool
  copy that a fresh one replaced, a returned or incomplete copy that tidying
  removed, and an old engine version's pool copies that `prune --target
  staging` retired all left their Secrets, vault entries and dotenv files
  behind. Every command that removes a copy now withdraws it from where it
  was announced, best effort, and fails naming whatever it left behind,
  even when the command itself fails after removing a copy.
  `replicate` and `claim` announce their own copies even when withdrawing
  fails. The identity that runs them and `prune` needs the same rights to the
  announce targets as `release`.
- PostgreSQL value rules no longer fail on values longer than about 2.7 kB:
  the replacements table indexes them with a hash index rather than a
  B-tree, whose entries cannot hold them.
- **The PII scan no longer reports long numeric IDs as card numbers**
  ([#178](https://github.com/datadouble/datadouble/issues/178)). One random
  digit string in ten passes the Luhn check, so site, ad and certificate IDs
  failed verification. A card number now has 15 or 16 digits and also needs a
  brand's prefix and a length that brand issues, and digits inside a longer
  token, such as a hash, no longer count. Other card lengths are left to
  locale packs ([#188](https://github.com/datadouble/datadouble/issues/188)).
- **Oracle's PII scan reads `CLOB`, `NCLOB` and `JSON` values whole**
  ([#178](https://github.com/datadouble/datadouble/issues/178)), up to 16 MB,
  instead of their first 4000 characters.
- **The PII scan's email detector no longer slows to seconds on long runs of
  letters, digits and dots without an `@`**
  ([#178](https://github.com/datadouble/datadouble/issues/178)). It took time
  quadratic in the run's length.
- **A spec with `files` can ask for logical images**
  ([#155](https://github.com/datadouble/datadouble/issues/155)). The files
  build took the spec's `package.formats`, and the files engine makes only
  physical images, so asking for logical ones failed the plan with an error
  naming the files adapter. The files are now built in the formats the files
  engine supports, and `package.formats` and `--format` apply to the
  database's images only.
- **The spec's `verify` settings apply to its files**
  ([#156](https://github.com/datadouble/datadouble/issues/156)). The files
  build got no `verify` settings, so a file that kept a value on purpose
  could not be allowed, and no assertion could check the files. Allow keys
  under `files.`, such as `files.documents.content`, now apply to the files
  images, and an assertion with the new `files: true` setting runs its GNU
  `find` tests on each files image and fails if they choose any file. Other
  allow keys and assertions apply to the database's images, as before.
- **The files PII scan reads UTF-16 text and the text inside zip and tar
  archives, Office documents and OpenDocument files, and reports the files
  it recognizes but can't read**
  ([#157](https://github.com/datadouble/datadouble/issues/157)). It read
  only runs of single-byte ASCII in each file's raw bytes, so personal data
  in a `.docx`, `.xlsx` or `.odt` file, or in UTF-16 text, passed it. Files
  it still can't read, such as gzip files, most PDFs and archives with
  encrypted members, now get a warning, `value(s) in a format the scan
  cannot read`, instead of passing silently. Formats it doesn't recognize
  still pass without one; the files page lists the common ones. A files image that passed
  before can now fail if such a file holds personal data. Decision 166
  records this.

### Changed

- **BREAKING: fake names, user names and street addresses come from a
  fictional vocabulary, and real ones under JSON keys fail verification**
  ([#186](https://github.com/datadouble/datadouble/issues/186)). The fakers
  drew names and streets from Faker's lists of real names, so the PII scan
  couldn't tell a name the rules missed from a fake one, and only warned.
  `first_name`, `last_name`, `name`, `user_name`, the part of `email` before
  the domain, and `street_address` now come from generated words that are on
  no US Census name list, no Faker name list and no list of common English
  words, such as `Prousen Flostley` and `412 Jilfield Ave`.
  A `personal-name` or `street-address` finding now fails verification
  unless every word is from that vocabulary, a title, suffix, street or
  unit word, or holds a digit. Rebuilding an image changes every faked name,
  user name, email and street, so anyone comparing copies across versions
  sees new values. If a run now fails on a name or address key, cover the
  path with a `paths` rule using a name or address faker, or allow values
  kept real on purpose. `postcode` and `date-of-birth` findings still warn.
  A `hash` whose hex text would hold no digit gets another attempt, so a
  few hashes change too.

- **BREAKING: every package takes its version from the release tag**
  ([#134](https://github.com/datadouble/datadouble/issues/134)). A build of
  any commit other than a release's is a development version, such as
  `0.0.5.dev3+gabc1234`, instead of claiming the last release's. `ci init`
  pins jobs to the running version only when it is a release; on a
  development version, `--release` names the release whose action,
  templates, library, chart and image the jobs use. Each GitHub release now
  has the Helm chart packaged at its version, `datadouble-<version>.tgz`,
  whose image defaults to that release's. This breaks installing the chart
  straight from the repository with Helm without an `image` value, since the
  repository's chart no longer names one: set `image`, or install the
  release's package. Argo CD Applications from `ci init` already set it.

- **Faker values ignore differences in case and formatting, and take the
  input's shape** ([#173](https://github.com/datadouble/datadouble/issues/173)).
  `Alice@Example.com` and `alice@example.com` now get the same fake email,
  and `(217) 555-1234` and `2175551234` the same fake phone number, so the
  same person stays the same across tables that store them differently.
  Emails compare without case or surrounding spaces, phone numbers by their
  digits, and names, addresses and companies without case or extra spaces.
  The fake follows the input's case, and a ten-digit phone number keeps its
  layout instead of always becoming `+1-NXX-555-01NN`. Fakes of values that
  were not already in normalized form differ from earlier releases' fakes.

- **Runs need much less scratch space and time for physical images on
  filesystems without reflinks**
  ([#179](https://github.com/datadouble/datadouble/issues/179)). `verify`
  moves the unpacked image into its restored database instead of copying it,
  and SQL Server and Oracle move the fresh database a physical image is built
  from into the image. Copies that remain
  clone with `clonefile` on macOS (APFS) as well as with `FICLONE` on Linux,
  and otherwise use `copy_file_range` on Linux, which NFS 4.2 and SMB servers
  can carry out on the server. The
  [architecture](https://datadouble.tightlinesoftware.com/architecture/#stage-copies)
  page says how much disk a run needs on each kind of filesystem. Third-party
  engine adapters keep working unchanged; their `restore` may now move a
  physical image's files instead of copying them.
- **Engine errors explain their codes and name more objects**
  ([#190](https://github.com/datadouble/datadouble/issues/190)). An error
  such as `[3105] The value specified for generated column '…' in table '…'
  is not allowed.` gave neither the meaning of the number nor the names. SQL
  engine errors now carry the engine's name for the code where it has one,
  and a plain explanation at the end:
  `[3105 ER_NON_DEFAULT_VALUE_FOR_GENERATED_COLUMN] ... (a statement gave a
  value to a generated column, ...)`. A transform error names the table and
  the columns whose rules ran. MySQL keeps the names in many more of the
  server's own messages (generated columns, foreign keys, views, duplicate
  columns and keys, deadlocks, lost connections), and in any message from a
  transform `UPDATE` with no `expression` rule, since no user code runs
  there. Data values stay hidden.

## [0.0.4] - 2026-12-02

### Fixed

- MySQL servers that build and serve copies run without the zero-date
  checks of MySQL's default `sql_mode`, so a source holding dates such as
  `0000-00-00` loads instead of failing with error 1292.
- The plan no longer asks for a fallback on a reference whose own table keeps
  no rows, such as one structure-only table referencing another.
- A MySQL source dumps routines and events only when the account can see
  some, so an export account without the `EVENT` privilege no longer fails
  the extract on `SHOW EVENTS`.
- A MySQL extract that outlasts the server's `wait_timeout` no longer fails
  at the end: the snapshot's GTID set is read when the snapshot opens, not
  on the planning connection after the copy.

### Added

- Jenkins Kubernetes agents mount the namespace's optional
  `datadouble-ssh-known-hosts` ConfigMap as the agent container's `~/.ssh`,
  so an SSH checkout can verify the Git server from a fresh pod. `ci init`'s
  instructions say to create it for SSH checkouts.

## [0.0.3] - 2026-12-02

### Added

- **A filesystem export can live on a claim of its own on Kubernetes**
  ([#145](https://github.com/datadouble/datadouble/issues/145)). The
  `kubernetes` runtime's settings take `claims`, more PersistentVolumeClaims
  for the CI job's own pod, each with its `claim` and `mount`. Jenkins'
  Kubernetes agents and the Argo CD chart mount each one in the pods of the
  jobs with paths on it, beside the work claim, and `ci init`'s
  `instructions` list the side's. One spec can then name a claim only one
  side has. Engine
  pods never mount them, so only jobs that start no engines may name paths
  on them, and those paths need not be under the work claim's mount. A
  web server's share can then hold `promote`'s export and nothing else,
  rather than the whole claim with the work directory. Decision 145 records
  this.
- **`ci init --manual` generates jobs for trying a branch**
  ([#146](https://github.com/datadouble/datadouble/issues/146)). The jobs
  have no schedules and no follow-on triggers, so only a person starts them,
  or a request for on-demand copies; everything else matches the real jobs.
  Run a branch's jobs this way beside the real ones, in a separate folder or
  project, without leaving schedules running behind. Each generated file
  says it was generated with `--manual`. The jobs still use the spec's
  store, work directory and export, so give a branch that must stay apart
  a spec of its own. A manual Jenkins `prune` is a dry run unless asked,
  and a manual Argo CD Application is named `...-manual`, beside the real
  one. Decision 146 records this.
- **`ci init --library-remote` loads Datadouble's CI code from a mirror**
  ([#148](https://github.com/datadouble/datadouble/issues/148)). Jenkinsfiles
  load the shared library, and Argo CD Applications the chart, from the Git
  URL given, at the release's tag, for a controller that can't reach
  GitHub. Left out, they use the public repository. GitHub Actions and
  GitLab refuse it, since they fetch the action and the job template by
  other means. Decision 147 records this.

### Fixed

- **Resuming a generation after changing `signing` signs its images again**
  ([#151](https://github.com/datadouble/datadouble/issues/151)). The
  `store` stage's inputs now hold the spec's `signing` settings, so adding
  or changing them and running `datadouble run --resume` re-runs `store`.
  Before, the resumed run reused the old `store` result, leaving the image
  unsigned or signed the old way, and `promote` refused it. The inputs
  hold the settings only, such as where the key is, never the key itself.
  New builds were not affected.
- **`ci init` refuses keyless signing on GitLab, Jenkins and Argo CD**
  ([#152](https://github.com/datadouble/datadouble/issues/152)). Keyless
  signing needs the CI system's identity token, and only GitHub Actions
  jobs request one. On the other systems the generated `build` job ran
  the whole build and then failed when cosign tried to sign. `ci init` now
  refuses a keyless `build` job there; sign with a key pair
  (`signing.cosign.key`) instead. CI/CD adapters declare the new
  `identity_token` property. Decision 148 records this.

## [0.0.2] - 2026-11-26

### Added

- **A spec can extend other specs, so one copy comes in several sizes**
  ([#131](https://github.com/datadouble/datadouble/issues/131)). A new
  top-level `extends` names other spec files, by paths relative to the
  file, inside the directory of the spec being run. Their settings merge
  left to right, then the file's own: mappings merge key by key, and any
  other value, lists included, replaces. Each file merges once, after all
  the files it extends, so two sizes of one base combine without the base
  undoing either. Paths are taken as written: a symbolic link keeps its
  name, so a ConfigMap mounted as a directory works. Only the merged spec is
  validated, so a typo in any file still fails. The merged `name` must
  differ from every parent's, and a cycle fails naming its files. A micro
  copy for laptops is then a few lines: `extends: shop.yml`, its own
  `name`, and its seeds. The plan and each image's manifest record
  `spec_layers`: each file's path and SHA-256. `ci init` on Argo CD
  carries every file in the Application's values. The new Spec sizes page
  in the documentation explains it.
- **A `spec` command prints the merged spec**
  ([#131](https://github.com/datadouble/datadouble/issues/131)).
  `datadouble spec --spec FILE` prints the spec merged with the specs it
  extends, as YAML, after a comment listing the files it was read from.
  `--json` and the JSON request `{"command": "spec", "spec": FILE}` give the
  spec and its `layers`.
- **`ci init` jobs can find the spec outside the pipeline's own checkout**
  ([#130](https://github.com/datadouble/datadouble/issues/130)). A new
  `--spec-source` option (`spec_source` in the JSON request) says where
  jobs find the spec's directory, with the specs it extends and its lock.
  `checkout`, the default, is the CI system's checkout of the repository.
  `mounted` is a directory already in the job: a path on a Docker agent's
  runner, or on Kubernetes agents a ConfigMap that someone else manages,
  named with `--spec-config-map`. `git` has each job clone a repository at
  a ref with a named credential before Datadouble runs: a second
  `actions/checkout` step on GitHub Actions, a `before_script` on GitLab
  CI, and a `checkout scmGit` stage on Jenkins. Argo CD supports
  `checkout` and `mounted`.

### Changed

- **BREAKING: the catalog lock is named after its spec**
  ([#131](https://github.com/datadouble/datadouble/issues/131)). The
  default lock is the spec's path with the suffix `.lock`: `shop.yml` uses
  `shop.lock`, and `shop-micro.yml` uses `shop-micro.lock`, so each spec in
  a directory has its own. `--lock` still names any file, and `lock
  --output DIR` writes the new lock under the current lock's file name,
  such as `DIR/shop-micro.lock`. Anyone upgrading from 0.0.1 renames
  `catalog.lock` to the spec's lock name, and generates Argo CD
  Applications again. Until then, any command that uses the default lock
  fails when `catalog.lock` sits beside the spec, and says to rename it,
  rather than reading it.

## [0.0.1] - 2026-11-24

### Added

- **Notifications when a failing job recovers**
  ([#124](https://github.com/datadouble/datadouble/issues/124)).
  `notify.when` takes `recovery`: the job succeeded, and its previous run
  failed, warned or was aborted. Jenkinsfiles mail on `post { fixed }`,
  with a subject saying the job recovered. GitLab and GitHub mail no
  recoveries for a list of addresses, so `ci init`'s `instructions` say
  what each offers. A webhook gets one post for the first success after
  anything else, with `outcome: success`, a new `recovered: true` field
  (false in every other post) and a `text` that says the job recovered.
  For that, each generated job records its last outcome, and nothing else,
  in a file `ci init` names with the new `--ci-record` option: under
  `.datadouble-notify/` in the work directory on the production side and
  in `fetch.staging` on the other. With a recovery webhook, every
  production job mounts the work directory and `ci init` needs `--work`
  for any production job. The first run has no record and posts no
  recovery, and a run stopped before Datadouble starts can't be recorded.
- **Webhook notifications reach chat rooms**
  ([#122](https://github.com/datadouble/datadouble/issues/122)). The body
  posted to a `notify` webhook has a new `text` field: one line built from
  the other fields, such as
  `Datadouble shop: build failed (store_failed) - https://ci.example.com/42/`.
  A webhook with the new `format: chat` gets only `{"text": ...}`, which
  Google Chat, Slack, Mattermost and Rocket.Chat incoming webhooks accept
  with no service in between. Google Chat refuses any other key, so it
  needs `chat`. The default, `format: json`, keeps every other field.
- **Accounts copies carry, for logins over TCP**
  ([#70](https://github.com/datadouble/datadouble/issues/70)).
  `package.accounts` lists users, each with a password (plain text, since
  copies hold no personal data, or a secret reference) and `privileges`:
  `all` (the default; every privilege with the grant option, a PostgreSQL
  superuser) or `read` (`SELECT` on the image's data, plus what PostgreSQL's
  `PUBLIC` already has; never other accounts' password hashes). Physical
  images, and so every copy of them, get them: MySQL `'user'@'%'`,
  PostgreSQL a role with a SCRAM password and a password rule in
  `pg_hba.conf`. A consumer serving a volume copy with the engine's own image
  can then connect over the network, which it could not before: those images
  set their passwords only when a data directory is first made. Keep in mind
  that an `all` account on a reachable copy can run commands in the
  consumer's container, and that PostgreSQL images still trust local and
  loopback logins. The build logs in with each account before it stores the
  image; the image summary and manifest name the users, never the passwords;
  `ci init` passes the passwords' references to the build job; and a resumed
  or retried build packages again when a password changes. Names an engine
  can't use, duplicates, unset secrets, logical-only builds and engines
  without accounts fail at the start of the run, before extract.
- **`fetch` can read promoted images from a web server**
  ([#66](https://github.com/datadouble/datadouble/issues/66)). The new,
  read-only `http` store (`datadouble-http`) reads an export store that a web
  server serves, for non-production that reaches production's files only
  over HTTPS: `fetch.from: {http: {url: ..., auth: ..., ca_bundle: ...}}`,
  with basic auth or a bearer token given as secret references. `promote`
  still writes with the filesystem or S3 store, into the directory the server
  serves, and now also writes an index of each group's engine versions and
  generations (`<spec>/<group>/index.json`) on every export store;
  `prune --target export` keeps it current. Writing the index lists each
  export store, so `promote`'s credentials for an S3 export store need
  `s3:ListBucket`. Web servers cannot list files, so the `http` store reads
  the index instead. Writing through it fails,
  naming the store, and its errors name the URL path and HTTP status, never
  response bodies or credentials. Promote again into an existing export store
  to give it an index before reading it over HTTP.
- **A manual `lock` CI job, and lock changes**
  ([#67](https://github.com/datadouble/datadouble/issues/67)). `ci init --job
  lock` writes a job on the production side, on the build's runner with only the
  sources' and `notify`'s secrets and no schedule, for every Tier 1 system. It
  runs `datadouble lock --output datadouble-lock` and publishes the new lock and
  its changes as the job's artifact (on Argo CD, in the job's log), and never
  commits: someone checks the changes for personal data and commits the lock.
  `datadouble lock` now lists `changes` against the lock it replaces (tables,
  columns, keys and requirements added, removed or changed), in its JSON
  response and its summary, and `--output DIR` writes the new lock and
  `changes.txt` there instead of replacing the lock.
- **Generated CI jobs notify on failure and warning**
  ([#69](https://github.com/datadouble/datadouble/issues/69)). A spec's `notify`
  section lists the outcomes (`when: [failure, warning]`, failures only by
  default) and the targets. A `webhook`, whose URL is a secret reference, gets a
  JSON POST from Datadouble itself on every system: the spec, job, outcome,
  generation, error code and the run's page, never data values or secrets; posts
  follow the environment's proxy settings, and credentials in the URL need
  https. `email` uses the system's own mail: Jenkinsfiles mail from `post`,
  GitLab and GitHub need the setup `ci init` lists in `instructions`, and Argo
  CD refuses it. A notification that fails is a warning in the job's log and
  never changes its outcome. It lives in the spec so running `ci init` again
  keeps it; run `ci init` again after adding it, so every job gets the webhook's
  variable. Generated jobs now name their job to the native step (`--ci-job`).
- **CI steps can use another Docker command and socket**
  ([#71](https://github.com/datadouble/datadouble/issues/71)). The GitHub
  action, the GitLab job template and the Jenkins step read
  `DATADOUBLE_DOCKER` (the command that runs the image, `docker` by default)
  and `DATADOUBLE_DOCKER_SOCKET` (the daemon's socket,
  `/var/run/docker.sock` by default), so runners with Docker installed
  outside `PATH` or another Docker-compatible daemon on another socket work
  without editing generated files. Set them once in a runner's environment,
  or pass `ci init --docker` and `--docker-socket` to write them into the
  generated configuration. Without either, a `unix://` `DOCKER_HOST` names
  the socket. The image is started on that daemon and sees its socket at
  `/var/run/docker.sock`. Rootless Docker is not supported, and Argo CD's
  jobs, which run without Docker, refuse both options.
- **The Kubernetes adapters take their kubeconfig as a secret reference**
  ([#68](https://github.com/datadouble/datadouble/issues/68)). `k8s-pv`,
  `k8s-secret` and the `kubernetes` runtime accept `kubeconfig: {env: NAME}`
  (or `{file: /path}` for a mounted secret file), the kubeconfig's content,
  and an optional `context`, so a CI job can drive a cluster other than the
  one it runs in. Datadouble writes the kubeconfig to a private temporary
  file for each `kubectl` call and removes it afterwards, even after a
  failure or a cancelled job. Its values of 16 characters or more are
  redacted from `kubectl`'s output and are all CI systems mask. `ci init`
  lists the variable among the secrets of the jobs that use it. Exec
  credential plugins are not in the image: use token or certificate
  credentials. Without the setting, nothing changes.
- **A cancelled job cleans up.** `datadouble` turns SIGTERM, which CI
  systems send to cancel a job, into a normal exit, so temporary
  credentials and containers are removed.
- **Jenkins jobs can run as Kubernetes pods**
  ([#72](https://github.com/datadouble/datadouble/issues/72)). `ci init
  --system jenkins --agent kubernetes` writes Jenkinsfiles whose agent is a
  pod of the Kubernetes plugin, for installations whose agents have no
  Docker and for specs on the `kubernetes` runtime. As for Argo CD,
  `--runner` names the side's namespace, whose `datadouble` claim the pod
  mounts; the new `--cloud` names the plugin's cloud. Keep the two sides in
  separate namespaces, ideally clusters. The pinned Datadouble image runs in
  the pod as the engine's user, and the step runs `datadouble` in it. Jobs
  that start engines need the spec's `kubernetes` runtime in that namespace
  and claim, with every path under its mount. The boundary mark is only the
  namespace's `datadouble-boundary` ConfigMap, read from a mounted file.
  `instructions` list the plugin, the claim and the RBAC. Agents with Docker
  stay the default; other systems refuse `--agent kubernetes` for now.
- **Jenkins Kubernetes agents are tested end to end**
  ([#84](https://github.com/datadouble/datadouble/issues/84)). A CI/CD
  conformance job, `make test-ci SYSTEM=jenkins-kubernetes`, runs every
  generated job of both sides as agent pods on a kind cluster, with the pods
  as written, the service accounts and Roles `instructions` describe, and
  engine pods sharing the claim. A namespace without the
  `datadouble-boundary` ConfigMap is refused `build`, `promote` and `lock`
  though Jenkins' own environment sets the mark. One spec serves both
  sides, each in its own namespace, and each side's engine pods start in
  its namespace.
- **Several servers of one engine in one spec**
  ([#77](https://github.com/datadouble/datadouble/issues/77)). A spec's
  `sources` names one source per server; PostgreSQL and MySQL copy every
  source's databases into one image and one working server per group, and other
  engines read one source per spec. The sources must share an engine and a
  compatibility line (`17` for PostgreSQL, `8.4` for MySQL; the working server
  runs the newest of their versions), give the same `image` and `server`, hold
  no database name in common (empty databases included), and agree on
  requirements: one used at two versions, or omitted by one source and used by
  another, fails the plan naming both. Each source is read under its own
  snapshot, opened together, and the image's manifest records each source's
  snapshot and when it was opened (`sources`), since such an image is not one
  point in time. A virtual reference between sources is read with the keys
  strategy and listed in the plan and manifest (`between_sources`).
  Anonymization is keyed once per run, so equal values get equal replacements in
  every source. Each source's credentials are its own secret references, and `ci
  init` gives the build job all of them.
- **Several databases from one server in one source**
  ([#76](https://github.com/datadouble/datadouble/issues/76)). MySQL and
  PostgreSQL take `source.connection.databases`, a list of names or globs
  (`["*"]` for every database), and read them all into one catalog; working
  databases, images and copies hold every one under its own name. MySQL reads
  them under its one consistent snapshot, so foreign keys, views and triggers
  between databases are copied as they are; views over a database that is
  not read are left out. PostgreSQL cannot share a
  snapshot between databases, so it reads each under its own, opened
  together, records each in the manifest (`snapshots`), and fails the plan on
  a virtual reference between two databases. A database a glob picks up
  later is new tables to strict mode. Hooks and assertions run in a default
  database: the connection's own when it is read, otherwise the first read.
  The MySQL URL's database is now optional when `databases` is given.
- **Functions, views, triggers and other objects in the catalog**
  ([#78](https://github.com/datadouble/datadouble/issues/78)). PostgreSQL,
  MySQL, SQL Server and Oracle report their functions and procedures
  (Oracle's packages too), views, triggers, types, sequences and events,
  each with a fingerprint of its definition and the tables and objects it
  depends on, named like tables. A MySQL source's objects come from every
  database it reads, with edges across them; a PostgreSQL source's are read
  per database, under that database's snapshot. Edges come from the
  engine's own records where it keeps them
  (`pg_depend`, `sys.sql_expression_dependencies`, `ALL_DEPENDENCIES`,
  MySQL's view usage tables); the rest are parsed from bodies and marked
  inferred. The lock records them, `datadouble lock` lists objects added,
  removed or changed in its `changes`, and strict mode warns on a new, changed
  or removed one by default, per kind under `strict`. Removing an object
  that a remaining one depends on, such as a function a trigger calls,
  fails at every level, naming both; a removal that only inferred edges
  point at warns. Definitions are fingerprinted as written, apart from line
  endings and trailing spaces. Other engines report none, and their locks
  stay valid. **Re-lock PostgreSQL, MySQL, SQL Server and Oracle sources**
  with `datadouble lock`: older locks have no objects, so every object warns
  as new. An object that changes between planning and extracting stops the
  extract, as a changed table does. The MySQL adapter now needs MySQL
  8.0.13 or later and says so.
- **Package planning: each image works on its own with `standalone: true`**
  ([#79](https://github.com/datadouble/datadouble/issues/79)). After the
  subset plan, the plan works out per group what its image needs: from its
  tables, the objects that come with them (triggers, views over them alone)
  and the objects the spec or the group declares in the new `objects:` list
  (`{function: public.uuid_generate_v4}`), it follows followed references,
  what tables need and every object's dependencies, across schemas and
  databases. A group with `standalone: true` pulls what it reaches into its
  image and holds exactly that closure: tables with the rows its rows
  reference, and objects created from their definitions in dependency
  order, no others. `rows:` on the group overrides a pulled-in table's rows
  (`referenced`, `all` for every source row, or `none`), keyed by a table or
  glob or by a reference; a table reached only through objects comes
  without rows, with a warning. Pulled-in rows are read in the same snapshot
  into the group's own extract, so other groups' images are unaffected. The
  plan lists each group's declared objects, the objects its image needs and
  what it pulls in with the path that reached it; an object that needs an
  excluded table, or one the catalog does not list, fails the plan naming
  the path, or warns when an inferred edge is on it. Strict mode also fails
  on a removed object a packaged table or declared object still needs, and
  on a new or changed object on a path to an excluded table. PostgreSQL,
  MySQL and SQL Server build standalone images; Oracle and engines without
  objects refuse them by name for now.
- **Image groups' `include` patterns place objects too**
  ([#79](https://github.com/datadouble/datadouble/issues/79)). A group that
  is not standalone and needs a function, view or other object another
  group's patterns match now fails the plan, as a reference into another
  group's table does; add `requires:` for that group, or make the group
  standalone. Objects that come with a group's own tables, such as triggers
  on them, and its declared objects are its own. A declared object that
  needs a table the group and the groups it requires lack fails the plan.
  A standalone group cannot have `requires:`.
- **Tables list the objects they need.** The catalog records the sequences and
  functions tables' column defaults, generated or computed columns, check
  constraints (and on PostgreSQL index expressions and row-level security
  policies, with the tables those policies read) use, and their columns'
  user-defined types: exactly from `pg_depend` and SQL Server's dependency
  views, from `ALL_DEPENDENCIES` on Oracle (whose sequence defaults are parsed,
  so inferred), and none on MySQL, which has no such objects. A table that needs
  nothing hashes as before, so locks stay valid until a table that needs an
  object is locked.
- **Salesforce:** an engine adapter (`datadouble-salesforce`) that reads an
  org through its REST, Tooling and Bulk API 2.0 interfaces, with an
  instance URL and access token by reference. Each object is a table and
  `Id` its key; references to one object are foreign keys, and polymorphic
  ones are declared as virtual foreign keys. Seeds, `when` clauses and
  assertions are SOQL. Working copies, anonymization and checks run locally
  in SQLite, and images are logical: each object's records as JSON lines.
  Installed packages are reported as `package` requirements, which the copies
  do not need. A fake org, a SQLite file served over the same APIs
  (`connection: {fake: path}`), runs the adapter without an org, and
  `make record-salesforce` records a cassette of its calls from an org that
  stands in for a source, scrubbed of credentials and the org's identity;
  `make seed-salesforce` loads it with invented records that look real.
  Fields that field-level security hides from the org user fail the plan,
  naming each one, unless `source.connection.hidden` lists them.
- **Requirements for Oracle.** The index types of the schemas' domain
  indexes, such as Oracle Text's `CTXSYS.CONTEXT`, are options the working
  image must provide. Omitting one leaves its indexes out of the copies. SQL
  Server and MongoDB report none, as their READMEs explain.
- **Requirements for MySQL, Redis, Elasticsearch and OpenSearch.** MySQL
  reports storage engine and full-text parser plugins and installs them in
  working servers; Redis reports modules; Elasticsearch and OpenSearch
  report plugins. Listing Elasticsearch plugins needs the `monitor` cluster
  privilege.
- **Source requirements.** The catalog lists the add-ons a source uses
  beyond its server, starting with PostgreSQL extensions, at the source's
  versions. The lock records them and strict mode treats a change like a
  table change. A build checks that the working image has each one before
  it reads the source, and fails with `requirement_unmet` naming every gap.
  PostgreSQL copies create extensions at the source's versions.
  `source.omit` leaves named ones out, and PostgreSQL's `source.server`
  takes `shared_preload_libraries`.

- **Using Datadouble documentation.** The site gains a quickstart, a spec
  reference generated from the JSON Schema, a CLI reference generated from
  the CLI, and guides to the CI/CD libraries, the agent skills and the
  example repository. The spec's JSON Schema now describes each field.
- **Agent skills.** A Claude Code plugin (this repository is its marketplace)
  with skills that set up a whole pipeline, a spec, file trees, and each job,
  following shared rules: configuration only from `ci init`, no weakened
  safety settings, no secrets handled and no vendor-hosted runners for
  production jobs. `/plugin install datadouble --marketplace
  datadouble/datadouble`.
- **CI/CD jobs, starting with GitHub Actions.** `datadouble ci init` writes a
  side of the boundary's jobs for a spec (`build`, `promote`, `fetch`,
  `provision`, `release`, `prune`, `activate`), with schedules, chaining,
  concurrency and per-job secrets referenced by name. The GitHub Actions
  adapter (`datadouble-github-actions`) writes a workflow per job using the
  action at `ci/github-actions`, which runs the Datadouble image on a
  self-hosted runner. `ci init` refuses GitHub's own runners for `build` and
  `promote`.
- **GitLab CI.** The GitLab adapter (`datadouble-gitlab`) writes a file of
  jobs per side of the boundary, including a job template pinned by tag and
  SHA-256, with jobs chosen by `DATADOUBLE_JOB` from pipeline schedules or
  manual runs, and on-demand copies in merge request environments that are
  released when the request is merged or closed. Warnings are GitLab's
  allowed failures (exit code 3), and outputs a dotenv report. `ci init`
  lists the setup GitLab's configuration cannot hold, such as schedules.
- **Jenkins.** The Jenkins adapter (`datadouble-jenkins`) writes a declarative
  Jenkinsfile per job, which loads the shared library in `ci/jenkins` at the
  release's tag and calls its `datadouble` step. Schedules are UTC `cron`
  triggers, `promote` follows `build` through an `upstream` trigger, secrets
  are bound credentials, and a warning marks the build unstable. On-demand
  copies take an `OWNER` parameter, and a `RETRY_KEY` parameter resumes a
  failed build.
- **Argo CD and Kubernetes.** A Helm chart (`ci/kubernetes/chart`) runs
  Datadouble's jobs as CronJobs, and the Argo CD adapter
  (`datadouble-argocd`) writes an Application per side of the boundary that
  installs it with the jobs, the spec and its lock as values. A following
  job runs as a later step of its leader's pod, on-demand copies are PreSync
  and PostDelete hooks on a request's Application, and the boundary mark is a
  ConfigMap the cluster's operator creates.
- **Reporting to the CI system.** `--ci SYSTEM` (or `ci` in a JSON request)
  masks the secret values Datadouble resolves in the system's logs and
  reports the response as step outputs, a job summary and the system's own
  success, warning or failure state.
- **Retries resume.** `run --retry-key KEY` resumes the generation an earlier
  attempt with the same key started, so a retried CI run picks up where it
  failed.
- **Hosted runners are refused at run time.** Reading a source and `promote`
  fail on a machine a CI/CD adapter recognizes as its vendor's hosted runner,
  such as GitHub's, even when it is marked inside the boundary.
- **The production boundary mark.** Reading a source and `promote` run only
  where `DATADOUBLE_BOUNDARY=inside` is set, so a runner must be marked as
  inside the production boundary before it can read production data.
- **Files:** a spec's `files` section copies the file tree its rows refer to,
  as a second image beside the database's, through the `files` engine adapter
  (`datadouble-files`). Each top-level directory is selected with `find`
  tests or excluded, the files the chosen rows name are copied too
  (`paths_from`, a template over a table's columns with an optional pattern
  for URLs), `cleanup` commands run on the copy, and the PII scan reads
  every file's text.
- **OpenSearch:** an engine adapter (`datadouble-opensearch`) for OpenSearch
  2.4 or later, sharing the Elasticsearch adapter's code: the same tables,
  subsets, images and rules, with OpenSearch's image, security plugin and
  point-in-time API.
- **Elasticsearch:** an engine adapter (`datadouble-elasticsearch`) for
  Elasticsearch 7.17 or later. Each index is a table keyed by `_id`, with its
  mapping's field paths as columns, and the extract reads every index through
  one point in time. Images are a snapshot repository (`physical`) or NDJSON
  with each index's mappings and settings (`logical`). Expression rules are
  Painless scripts. A copied document holding a field the catalog does not
  list fails the extract.
- **Redis:** an engine adapter (`datadouble-redis`). Each key pattern is a
  table (`user:{}`, `user:{}:sessions`), with `_key` holding the values its
  `{}` stand for, so references in key names and in values are declared like
  any other. The extract reads only the chosen keys; images are the
  `dump.rdb` a working server saves. Key segments that look like data fail
  the catalog until a pattern is declared for them, so they never become
  table names.
- **The `datadouble` package and command.** `datadouble version` reports the
  installed version, `--json` prints the JSON response instead of a summary,
  `--dry-run` prints the JSON request without running it, and `datadouble api`
  reads a JSON request from standard input. Every later command follows the
  same pattern, because the command line only builds JSON requests.
- **A container image, `ghcr.io/datadouble/datadouble`,** signed with cosign
  keyless signing and published with SBOM and build provenance attestations.
  It carries Datadouble, its adapters, the `docker` command, `kubectl` and
  cosign, and no engine software.
- **A documentation site** at <https://datadouble.tightlinesoftware.com/>,
  generated from the design documents.
- **Python support:** 3.13 or later, tested on 3.13, 3.14 and 3.15. The
  container image runs Python 3.15.
- **Specs** in YAML or JSON, validated against one JSON Schema
  (`datadouble schema`), with secrets referred to by environment variable or
  file, never written into the spec.
- **`datadouble lock`** writes `catalog.lock`, and **strict mode** compares the
  live catalog with it at plan time: `columns` (the default) fails on new
  tables and columns, `tables` on new tables, `off` only warns. Removed or
  changed objects always fail.
- **Excludes and structure-only tables** by shell-style patterns, resolved once
  and recorded.
- **`datadouble plan`**: the subset planner, with starting filters (`seeds`),
  followed child edges, virtual references (optionally conditional), per-edge
  fallbacks (`follow: all`, `null`, `stub`, `drop`), image groups with
  `requires:`, and both strategies: nested queries pushed to the source, or
  key collection with the closure computed by Datadouble. Every problem in a
  spec is reported at once.
- **`datadouble run`** for the build stages (`plan`, `extract`, `load`,
  `transform`, `package`, `verify`, `store`), with a manifest per stage and
  `--resume GENERATION` to continue a stopped run from its last completed stage.
- **Anonymization:** deterministic faker values, keyed hashes, null,
  format-preserving replacement and engine-native expressions, applied in one
  native update per table; `before_load` and `after_transform` hooks.
- **Verification** of every image format after a scratch restore: row counts,
  references, a PII scan and the spec's assertions.
- **Golden images** packed per format with their build manifest, stored with an
  image summary and the verification report.
- **Engine software in the vendor's images.** Working databases, restores and
  tools such as `pg_dump` run in containers from the engine vendor's official
  image of the source's version, or the image in `source.image`, started by a
  container runtime named in the spec's `runtime:`: `docker` for any
  Docker-compatible daemon, or `kubernetes` for pods sharing the work
  directory's PersistentVolumeClaim. Working servers accept only a password
  generated for each start. Failures are reported as `container_failed`.
- **`datadouble-postgres`**, the PostgreSQL engine adapter: one exported
  snapshot for keys, rows and schema; working databases as throwaway clusters
  in the official PostgreSQL image; physical (data directory) and logical
  (`pg_dump`) images.
- **`datadouble-mongodb`**, the MongoDB engine adapter: collections and dotted
  field paths as tables and columns, from sampling and `$jsonSchema`
  validators; extract in one snapshot session with the keys strategy; seeds,
  conditions and assertions in MongoDB's own query and aggregation language;
  physical (data directory) and logical (`mongodump` archive) images.
- **`datadouble-mysql`**, the MySQL engine adapter: one consistent-snapshot
  transaction for keys and rows, the schema from `mysqldump`, working
  databases as throwaway servers in the official MySQL image, and physical
  (data directory) and logical (`mysqldump`) images.
- **`datadouble-mssql`**, the SQL Server engine adapter: keys, schema and rows
  read in one snapshot-isolation transaction, the schema scripted from the
  catalog views, working databases as throwaway instances in Microsoft's SQL
  Server image, and physical (data and log files) and logical (schema and
  rows) images. Working databases need `source.server.accept_eula: true` and
  Datadouble running as uid and gid 10001.
- **`source.server`:** settings for an engine's working servers, checked by
  its adapter.
- **`datadouble-oracle`**, the Oracle engine adapter: one or more schemas
  scripted with `DBMS_METADATA` and read in one read-only transaction,
  working databases as pluggable databases in throwaway Oracle Database Free
  containers, and physical (an unplugged pluggable database) and logical
  (schema and rows) images. Datadouble runs as 54321:54321 for Oracle.
- **Engine users:** Datadouble runs as the `uid:gid` an engine's copies are
  served as (999:999 for the official PostgreSQL, MySQL and MongoDB images,
  10001:10001 for SQL Server, 54321:54321 for Oracle), so physical images belong
  to their server on every replicate adapter; builds, `fetch` and `replicate`
  refuse to run as anyone else and say which user to run as.
- **Jailer subsets:** a spec's `subset.jailer` names a Jailer extraction model
  and data model, read and translated on every run; `datadouble import-jailer`
  writes the translation as native settings. On Sakila, Jailer and Datadouble
  choose the same rows.
- **Stores:** a filesystem store in the core package, and **`datadouble-s3`**
  for S3 and S3-compatible services.
- **`datadouble-conformance`**, the suite every engine adapter must pass.
- **Image signing** with cosign in the `store` stage, by key reference or
  keyless, and signature checks in `promote` and `fetch`.
- **`datadouble promote`**: copies verified, signed images built with the
  required strict-mode level into the export stores and advances a channel,
  refusing any image that fails a check.
- **`datadouble fetch`** and **`datadouble activate`**: staging in
  non-production, skipping generations already staged, keeping the newest
  for rollback.
- **`datadouble replicate`**, **`claim`**, **`release`** and **`copies`**:
  pool copies recycled one for one so the pool never empties, and on-demand
  copies that belong to an owner and expire. Replicate adapters: `filesystem`
  (core), **`datadouble-docker`** (`docker-volume`: volumes, or instances
  running the engine's server with a generated password),
  **`datadouble-btrfs`** (`btrfs`) and **`datadouble-kubernetes`** (`k8s-pv`).
- **`datadouble announce`**: `dotenv` and `ci-outputs` (core), `k8s-secret`
  (`datadouble-kubernetes`) and **`datadouble-vault`** (`vault`).
- **`datadouble prune`** for the build's stores, the export stores and
  staging, never removing a channel's target, with `--dry-run`.

### Changed

- The documentation is rewritten to be read: each page explains the problem
  before the mechanism, and says only how Datadouble works today. The
  decision log has one section per decision, with a `decision-N` anchor. The
  spec reference describes every setting, with its default and limits, and
  `--help` is reworded to match. An old `source:` key gets the ordinary
  unknown-setting error. [WRITING.md](WRITING.md) says how the docs are
  written.

- CI pulls Docker Hub images through Google's mirror, `mirror.gcr.io`, so
  runs no longer fail on Docker Hub's anonymous rate limit (`429 Too Many
  Requests`). Jobs still pull from Docker Hub when the mirror can't serve an
  image (decision 138,
  [#106](https://github.com/datadouble/datadouble/issues/106)).
- Zensical, which builds the documentation site, is required as `>=0.1.1`
  instead of an exact version; `uv.lock` holds the exact one (decision 136).
- **The filesystem store writes files `0640` instead of `0600`, set by a
  new `mode` setting**
  ([#102](https://github.com/datadouble/datadouble/issues/102), decision 134).
  `mode` is an octal string such as `"0644"`; every file the store writes
  gets it whatever the umask, and every directory it creates gets it plus
  the search bit wherever it has the read bit (`0640` gives `0750`).
  Directories that already exist keep their mode. A web server in front of
  an export store (the `http` store) can now read what `promote` wrote when
  it runs in the group of `promote`'s user, or as anyone with `"0644"`.
  Modes that let anyone but the owner write, or leave the owner unable to
  read and write, are refused, naming `mode`. The channel files `fetch`
  writes into staging stay `0600`; the rest of staging follows the umask,
  as before.
- **BREAKING: `k8s-secret` writes Secrets into Datadouble's own namespace
  unless `namespace` is set**
  ([#103](https://github.com/datadouble/datadouble/issues/103), decision
  135). The old default of `default` is gone: left out, `namespace` resolves
  as the `kubernetes` runtime's does, with the adapter's own `kubeconfig` and
  `context`: in a cluster, the namespace of Datadouble's own pod; outside
  one, the kubeconfig context's namespace, or `default`. `announce` reports
  and `release` deletes Secrets in that namespace, so one spec serves both
  sides, and the Secrets go where the Helm chart's Role and Jenkins
  `instructions` already allow them. The copy registry now records, per
  `announce` entry, where each copy was announced (including what an
  adapter wrote before failing part way), and `release` withdraws each
  Secret from the namespace it was written to, not the one the releasing
  process resolves: every process using the spec must reach the same
  cluster, and the releasing identity needs `delete` on Secrets in each of
  those namespaces. Withdrawing now tries every target of every announce
  entry, even when an entry cannot be made or fails with an `OSError`, then
  fails once naming each announcement left behind, including any recorded
  by an entry no longer in the spec, to remove by hand. An announcement
  that succeeds but cannot be recorded fails, naming its targets.
  A kubeconfig context `kubectl` cannot read now fails, for the runtime too,
  instead of quietly resolving to `default`; an empty `KUBECONFIG` counts as
  unset. Secrets announced into `default` under the old default were not
  recorded, so later releases look for them in the newly resolved namespace
  and leave them behind: keep `namespace: default` in the spec until those
  copies are released, or delete the `datadouble-<copy id>` Secrets in
  `default` by hand. Announce adapters' `withdraw` now takes the recorded
  targets as a second argument.
- **BREAKING: the `kubernetes` runtime's `namespace` is optional, and no
  longer defaults to `default`** (decision 133). Left out, engine pods start
  where `kubectl` would put them: in a cluster, the namespace of
  Datadouble's own pod, read from its service account; outside one, the
  kubeconfig context's namespace, or `default`. One spec now serves Jenkins
  Kubernetes agents and Argo CD jobs on both sides, each in its own
  namespace. A spec that names a namespace is refused by `ci init` for a
  side whose `--runner` differs, for jobs that start engines. `instructions`
  give a Jenkins Kubernetes cloud the Role the Kubernetes plugin documents:
  pods (with `patch` and `update`), `pods/exec`, `pods/log` and watching
  events.
- **BREAKING: a spec's `source` is now `sources`, a map of named sources**
  ([#77](https://github.com/datadouble/datadouble/issues/77)). Write
  `sources: {app: {engine: ..., connection: ...}}` instead of
  `source: {engine: ..., connection: ...}`, even for one server; the schema
  refuses `source`, saying so. Settings move with the source
  (`sources.<name>.image`, `.server`, `.omit`, `.connection`), and messages
  name them that way. Each source's extract is in its own directory
  (`extract/data/<name>`), and the image manifest's `source_server_version`,
  `snapshot`, `snapshots` and `snapshot_seconds` moved into `sources`, by
  source. Engine adapters' `WorkingDatabases.load` takes a tuple of extract
  directories, one per source, and source sessions report the databases they
  read (`namespaces()`). `RequirementError.problems` pairs each problem with
  the source that uses the requirement.
- **BREAKING: PostgreSQL tables are named `database.schema.table`, and spec
  names match from the right**
  ([#76](https://github.com/datadouble/datadouble/issues/76)). A spec may
  still write `public.users` or `users` wherever only one table fits; a name
  that fits several, even only by case, now fails the plan naming each
  instead of taking the first. Globs match part by part, so `*` no longer
  crosses a dot: `shop.*.*` is every table in PostgreSQL's database `shop`.
  Every catalog lock records a table's namespaces as a list now, so
  re-run `datadouble lock` for every spec; PostgreSQL locks also gain the
  database's name, and plans, manifests and messages show three-part names.

- **BREAKING: `strict` is a mapping of levels per kind**
  ([#78](https://github.com/datadouble/datadouble/issues/78)). Today's
  levels move under `data` (`strict: {data: tables}`), beside `functions`,
  `views`, `triggers`, `types`, `sequences` and `events` (`off`, `warn` or
  `fail`, default `warn`); kinds left out take their defaults, and a bare
  level is refused. On the command line `--strict KIND=LEVEL`, repeatable,
  replaces `--strict LEVEL` and `--no-strict`; JSON requests take
  `"strict": {"data": "tables"}`. `promote.strict` takes the same mapping,
  and image summaries record the levels per kind. A known column whose type,
  kind or nullability changed now fails only at `data: columns` and warns at
  `tables` and `off`, unless the change breaks its anonymization rule, which
  fails at every level, saying so. Removed tables and columns and changed
  keys still always fail.
- Oracle builds run every stage on one Oracle container, plugging each
  stage's database in and out, instead of starting a container per stage;
  each start takes about 35 seconds before any work.
- Engine adapters' working databases have a `close()`, which a run calls
  when its builds end, even after a failure. An adapter that keeps nothing
  running between calls implements it as doing nothing.
- On-demand `replicate` makes copies up to the spec's `size` for an owner,
  rather than `size` more each time, so repeating a request makes none.

### Fixed

- **A spec's files now reach staging and every copy**
  ([#154](https://github.com/datadouble/datadouble/issues/154)). `fetch`,
  `activate` and `replicate` used to choose one image line per group, in
  practice the database's, so copies had no files. A group's database and
  files lines now travel together: `fetch` stages a generation on both or
  neither (the files always physical), `activate` moves both, and each copy
  is the database plus a volume of its files named `<copy id>-files`, even
  for instance copies. `announce` gives the files' location with a `files_`
  prefix, such as `DATADOUBLE_FILES_PATH`; on Kubernetes the files are a
  second PersistentVolume labelled `datadouble.dev/engine: files`, so select
  copies' volumes by engine. `prune`'s `keep_versions` now counts each
  engine's lines separately. Replicate adapters take the files as an extra
  argument to `create` and remove them in `destroy`. Specs without `files`
  are unchanged. Decision 149 records this.

- **`ci init` no longer mounts settings that name paths on other machines**
  ([#121](https://github.com/datadouble/datadouble/issues/121)). It mounted
  every absolute path in a job's spec sections, so `k8s-pv`'s `nfs.path`, the
  export's path on the NFS server, became a `-v` mount on Docker agents and
  made `--agent kubernetes` refuse the spec because the path was not on the
  work claim. Adapters now declare such settings with
  `datadouble.settings.remote` on their entry point, and `ci init` leaves them
  out: `k8s-pv`'s `nfs.path`, an `s3` store's `prefix`, `vault`'s `mount` and
  `path`, and a Redis source's `connection.patterns`. Of the `files` section,
  only `connection` is searched for paths, so a `cleanup` command that runs in
  the cleanup image is no longer mounted. The CI/CD design doc lists which
  settings become mounts.
- **Error messages hide only data values, and keep the objects they name**
  ([#107](https://github.com/datadouble/datadouble/issues/107)). Engine errors
  hid every quoted string, so `null value in column "…" of relation "…"`
  didn't say which column. Each engine adapter now lists the message shapes
  its engine uses for data values (`Key (email)=(…) already exists`,
  `Duplicate entry '…' for key 'users.email'`, `The duplicate key value is
  (…)`, ORA-01722's string) and hides only those, keeping quoted table,
  column, constraint, role and file names; a quoted string it cannot classify
  is still hidden, and so is every quoted string in a message a trigger or
  procedure raised. A MySQL connection URL whose password holds a line break
  is now refused, since `mysqldump`'s option file can't carry it. When an
  engine tool exits with status 125, 126 or 127, the output comes from `docker
  run` or `podman run` failing before the tool started, or from a command that
  could not run or was not found, and is shown whole, so the message names the
  image that could not be pulled (`Unable to find image "postgres:18.7-trixie"
  locally`).
- Argo CD: a failed follower (`promote` after `build`, a pool's `provision`
  after `fetch`) made the Job run its pod again, so the leader ran a second
  time; a build whose promote was refused built, and notified, twice. A
  follower's failure now fails the Job at once (`podFailurePolicy`), and
  its own CronJob runs it again
  ([#69](https://github.com/datadouble/datadouble/issues/69)).
- **The Helm chart no longer changes the work claim's ownership on every
  start** ([#72](https://github.com/datadouble/datadouble/issues/72)). Its
  pods' `fsGroup` now applies only when the claim's root has another group
  (`fsGroupChangePolicy: OnRootMismatch`), so a terabyte-scale work
  directory is not walked each time a job starts.
- **BREAKING: a kept table that no seed or followed reference selects now
  fails the plan** ([#65](https://github.com/datadouble/datadouble/issues/65)).
  Until now such a table was copied without rows and nothing said so: a spec
  with no seeds built empty images that passed verification. The plan names
  each table and how to resolve it. Seed keys now take globs, as excludes do,
  so `seeds: {"*": "TRUE"}` copies every row of every table in SQL engines;
  `subset.unselected: all` does the same in any engine, and
  `subset.unselected: none` keeps the old behaviour with a warning per table.
  Specs whose subsets leave tables unreached on purpose need
  `unselected: none`. Jailer subsets keep Jailer's own behaviour, as if they
  said `unselected: none`, and `import-jailer` writes that setting.
- **BREAKING: images are filed by the engine's compatibility line**
  ([#74](https://github.com/datadouble/datadouble/issues/74)). The image
  identity, store path and copies' `engine-version` label carried the version's
  first number, so MySQL 8.0 and 8.4 images shared the line `8` though 8.0
  cannot open what 8.4 wrote. MySQL, MongoDB, Redis, Elasticsearch and
  OpenSearch lines now have two numbers (`mysql-8.4`); other engines' lines are
  unchanged. Images in existing stores keep their old line until pruned, and
  newer lines sort after them. `fetch.engine_version` names a line: change an
  existing `"8"` to `"8.4"`, or fetch keeps serving the old line. The image
  summary now records the exact server version, and `k8s-pv` copies carry it
  as `datadouble.dev/server-version`. Images signed before this change no
  longer verify, since their summaries lack the field: rebuild them.
- Redis working servers and copies did not load the image's bundled
  modules, so a source with JSON, search, time series or Bloom keys could
  not load. They now load every module in the image's module directory, and
  a key of a module's type gets a column strict mode asks about.
- OpenSearch's query insights plugin writes a `top_queries-*` index each
  day, which the catalog counted as a consumer's index, so strict mode and
  the point-in-time check failed builds that crossed one being made. The
  catalog now leaves out indices whose mapping marks them as the plugin's.

- A catalog lock Datadouble could not write ended with a generic file error;
  the error now names the lock file.

- The Datadouble image could not load the S3 store adapter, which imported a
  typing-only package at run time. Every command that loads the installed
  adapters failed in the image.
- A work directory, filesystem store or staging directory Datadouble could
  not write ended the command with a Python traceback. Each is now an error
  response (`run_failed`, `store_failed`, `staging_failed`), and any other
  file that fails is `file_failed`, without the file's name.
