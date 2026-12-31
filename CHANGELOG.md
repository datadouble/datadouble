# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Until 1.0, a minor release may change the spec format or the commands. Its
entry here says how to move to it.

## [Unreleased]

### Changed

- **The refine web view has a new design**
  ([#420](https://github.com/datadouble/datadouble/issues/420), decision
  420). An area list and the schema tree sit beside the open table, which has
  tabs for its rules, a row preview and its references. A review panel walks
  through what waits. The page uses plainer words than the spec, and
  [its design](https://datadouble.tightlinesoftware.com/refine-ui/) maps
  each to the spec's. The spec and the event log are unchanged.
  Links to the old page open the new one, but not at the same place.
- **Coding agents read the application's code, and refine sessions don't**
  ([#426](https://github.com/datadouble/datadouble/issues/426), decision 426).
  An agent proposes what it finds through the MCP server, and cites a
  repository, commit, path and line that nobody has to register first. The
  `datadouble-refine` skill says what to look for.
- **A git checkout builds the web view with `make page`,** which needs Node.js
  22.18 or later and npm. Released packages and images include it.

### Added

- **A refine session finds the references a database doesn't declare**
  ([#429](https://github.com/datadouble/datadouble/issues/429), decision 429).
  Its judge pass suggests parents from column names and polymorphic type
  columns, checks them against sampled values, and has the judge say whether
  each row is part of its parent, a record about it, or only mentions it. It
  then proposes the references, and sizes that follow only the rows that
  belong, once the accepted ones show a core table. This works in a session
  started from spec files too.
- **Turn each reference of a size on or off, and see what it adds,** with the
  reason for it, before you save. A size can hold fallbacks (`on_missing`),
  which render as `subset.edges`. `POST /sizes/estimate` takes `references`
  for the same numbers.
- **A `shorten` rule keeps the start of long text,** so logs take less of a
  copy's space ([#430](https://github.com/datadouble/datadouble/issues/430),
  decision 430). It works the same on every engine with column rules, and it
  doesn't anonymize: a shortened column still counts as one with no rule. Write
  `shorten` beside `scrub` for text that needs both.
- **The survey finds tables that look like logs** and suggests shortening their
  long text, with the reasons and the estimated saving (decision 430). It never
  accepts the suggestion itself. The web view shows it in the table's settings,
  and offers **Keep real, shortened** in a column's. A size's estimate counts
  what an accepted cut saves
  ([#448](https://github.com/datadouble/datadouble/issues/448)).
- **See which tables take the most space in a size, as you edit its rules**
  ([#431](https://github.com/datadouble/datadouble/issues/431), decision 431).
  **Largest tables** in the Sizes area shows each table's estimated bytes and
  rows, why it has them, and what they were before the edit. It compares sizes
  side by side, and marks each guess. It uses what the survey counted, so it
  asks the source nothing. `POST /sizes/estimate` and the `estimate_size` tool
  give the same numbers.
- **The judge says what a column is for before it names its kind**
  ([#427](https://github.com/datadouble/datadouble/issues/427), decision 427).
  Published text, text users publish and values the software makes have kinds
  of their own, and the judge can answer that it can't tell. Empty columns get
  no verdict and no rule. A `verdict` inquiry takes `usage`, what the
  application's code says about the column.
- **An agent can read a few real rows,** for an organization that lets the
  agent's model see them
  ([#428](https://github.com/datadouble/datadouble/issues/428), decision 428).
  It is off by default. The session needs `--allow-agent-rows`, and an owner
  grants one agent some tables for up to 7 days or until the session is closed.
  The agent's client also asks the person using it, and the log records what the
  client reported. Columns named for credentials, payment details and national
  IDs are withheld, each read is recorded, and the session refuses an agent's
  text that quotes a value directly.
- **A Claude model can judge a survey** through the Claude API, with a
  `kind: anthropic` entry in the models file
  ([#432](https://github.com/datadouble/datadouble/issues/432), decision 432).
  A call the API is too busy for (status 529) is tried again.
- **Connections**, a diagram of the tables a table refers to and those that
  refer to it.
- **Public data or False alarm for a whole table**, as one policy, from the
  table's settings.
- **A column can refer to several tables.** A `relations` decision takes
  `parents`, each with a `when` condition, for a polymorphic reference. It
  renders as one `subset.virtual_fks` entry for each, and `datadouble` reads
  such entries back from a spec as one decision.
- `GET /events/stream` sends a `pulled` message when someone pulls the survey,
  and a preview whose source can't be connected to answers `503
  source_unreachable`.

### Fixed

- **The web view no longer saves over a decision made while a form was open.**
  It says what changed and asks before it goes on. A reason typed to reject one
  suggestion no longer goes to a newer one.
- **An outdated or unreviewed Public data decision can be accepted** from the
  web view. The page sent no reason, so the session refused it.
- **Accept all works with a reason** when a suggestion needs one.
- **Lock this decision locks that decision only,** not everything about the
  column.
- **The survey's own question about sizes shows in the web view,** at the top of
  Sizes. `GET /survey` lists the open questions about the whole survey.
- A preview no longer marks a `fixed` value as synthetic.
- A batch's plan counts False alarm among the choices that keep real values.
- **A session started from spec files shows the tables' connections.** It records
  the foreign keys the source declares, in a survey it started earlier too. The
  Connections tab used to be empty in such a session, with a message that
  didn't say why. It now says that nobody searched for undeclared ones.

### Removed

- **The assistant panel.** Try on sample and Ask the judge are in a column's
  settings. `POST /assistant` stays in the API.
- **Code bases in refine sessions** (decision 426): the Code area, `GET /code`
  and `POST /code*`, `code` in `GET /survey` and `state.json`, and the MCP tools
  `list_code_bases`, `record_code_uses` and `rescan_code`. A survey that holds
  scanned code bases still opens.

## [0.4.1] - 2026-12-28

### Changed

- **Newer dependencies:** sqlglot 30.41.0; Docker in Docker 29.10.2 and
  SeaweedFS 4.59 in the test services; a newer Python base image for the
  span model; and newer development tools and GitHub Actions.

### Security

- **httpx2 2.18.4.** 2.18.1 has two advisories for allocating resources
  without limits (SNYK-PYTHON-HTTPX2-24783607 and
  SNYK-PYTHON-HTTPX2-24783671). It comes in through the MCP client.

## [0.4.0] - 2026-12-25

A spec now selects tables, objects, namespaces and requirements one way, by
kind. This changes the spec format: `exclude`, `include` and `objects` are
mappings, and a source's `omit` is gone. A spec in the earlier shape fails to
load, and the error shows the shape to use.

### Fixed

- **A function that uses an excluded extension fails the plan, and a spec can
  leave it out** ([#408](https://github.com/datadouble/datadouble/issues/408),
  decision 408). A PostgreSQL source whose only users of an extension were
  functions, such as PL/Python monitoring helpers, could not be copied without
  the extension: the plan passed, and `load` failed after the whole extract
  with a piece of a function's body. The plan now names each function, view,
  trigger or type that uses an excluded extension, with the `exclude` entry
  that leaves it out. A failed `pg_restore` reports the archive entry and
  PostgreSQL's error, without the statement.

### Changed

- **BREAKING: `exclude`, `include` and `objects` are mappings from a kind to patterns**
  ([#409](https://github.com/datadouble/datadouble/issues/409), decision 409).
  The kinds are `namespaces`, `tables`, `functions`, `views`, `triggers`,
  `types`, `sequences`, `events` and, for `exclude` only, `requirements`. To
  move a spec:

    - `exclude: ["tmp_*"]` becomes `exclude.tables: ["tmp_*"]`. A pattern for
      a whole schema, `audit.*`, can stay under `tables`, or become
      `exclude.namespaces: [audit]` to take the schema's functions and views
      too.
    - `sources.<name>.omit: [aws_s3]` becomes `exclude.requirements: [aws_s3]`,
      at the top of the spec. It applies to every source.
    - A group's `include: ["billing.*"]` becomes
      `include.namespaces: [billing]`, which places the schema's tables and
      objects as before. `include.tables` places only tables.
    - `objects: [{function: public.uuid}]` becomes
      `objects.functions: [public.uuid]`.

  The same spec, in the earlier shape and in this one:

    ```yaml
    # earlier
    sources:
      app:
        omit:
          - plpython3u
    exclude:
      - "tmp_*"
      - "audit.*"
    objects:
      - function: public.uuid_generate_v4
    images:
      billing:
        include:
          - "billing.*"
    ```

    ```yaml
    # now
    exclude:
      namespaces:
        - audit
      tables:
        - "tmp_*"
      requirements:
        - plpython3u
    objects:
      functions:
        - public.uuid_generate_v4
    images:
      billing:
        include:
          namespaces:
            - billing
    ```

  To check a spec, run `datadouble plan --spec <spec>`. A spec in the earlier
  shape fails with one line per key to change, such as ``sources.app.omit: a
  source has no `omit`; list the requirements the copies leave out under the
  spec's `exclude.requirements` ``. A spec that loads may still fail the
  plan: a kept function, view, trigger or type that uses an excluded
  requirement, or needs an excluded object, must be excluded by name, and the
  failure names it. PostgreSQL identifies a function by its arguments, names
  included, so one overload is `"shout(value text)"` and `shout` is every
  overload. [Excludes and strict
  mode](https://datadouble.tightlinesoftware.com/excludes-and-strict-mode/#excludes) describes the kinds and
  the patterns, the [spec reference](https://datadouble.tightlinesoftware.com/using/spec-reference/#exclude)
  lists the keys, and `datadouble schema` prints the JSON Schema.

  A spec that extends another now merges these key by key: a later file's
  `exclude.tables` replaces the earlier list and leaves the other kinds as
  they were. `structure_only` and the `files` section's `exclude` are
  unchanged. No re-lock is needed.

- **A spec can exclude functions, views, triggers, types, sequences and
  events, and copies leave them out.** A kept table or object that needs an
  excluded object fails the plan, naming both. Datadouble excludes nothing
  because something else was, except the views over an excluded table and the
  foreign keys into it, as before. `datadouble plan` prints what each entry
  matched and the views left out.

- **An `exclude` entry that matches nothing is not an error.** An entry in a
  source's `omit` that named no requirement failed the plan. Entries are now
  patterns, and a source that dropped what one named still builds. Check the
  spelling of a requirement: a misspelt entry leaves it in, and the build
  fails with `requirement_unmet`.

- **Strict mode ignores what `exclude` names in the lock too.** An excluded
  table that was dropped from the source failed the plan as a removed table
  until someone re-locked.

- **The survey writes excluded tables under `exclude.tables`.** `datadouble
  survey` and `refine` render a table's `exclude` decision there, and leave
  the other kinds under `exclude` as you wrote them. Profiling does not read
  a table in an excluded namespace. A spec file whose `exclude` is a list is
  refused, with the shape to use.

- **Newer dependencies:** Faker 40.83, boto3 1.45.8, elastic-transport
  9.6.2, pymssql 2.4.8, PyYAML 6.0.5 and redis 8.2.1; uv 0.14.0 in the
  image; and newer development tools, test services and GitHub Actions.

### Security

- **Starlette 1.11.2.** 1.10.0 has two advisories for allocating resources
  without limits (SNYK-PYTHON-STARLETTE-24583851 and
  SNYK-PYTHON-STARLETTE-24633707). The refine session's server runs on
  Starlette.

## [0.3.4] - 2026-12-17

The survey proposes judge rules for a JSON column's paths only, and only
from verdicts most of the judge's calls gave, with that verdict as the
reason. In the refine view, saving the rule a hook statement's proposal
gives removes the statement from its hook, the Hooks tab shows what became
of each statement, and the session refuses a column rule beside rules on
its JSON paths instead of leaving a spec it can't render.

### Fixed

- **A JSON column gets rules for its paths, never one for all of it.** When
  one of the judge model's calls judged a whole JSON column as a person,
  the survey proposed `faker: name` for the column, which would replace
  every document with a name, even though the model had judged its paths
  one by one. A column that holds JSON documents, by its type or in more
  than half of its sampled values, now only gets rules for its paths.
- **A rule rests on a verdict most calls gave.** The survey proposed rules
  from a verdict that 1 of 3 judge calls gave. It now needs most of them,
  2 of 3 or the only call. A verdict fewer calls gave still makes a finding
  for a person to look at.
- **A rule from a whole-column verdict says why in one line.** Its reason
  listed everything found in the column. It now names the verdict it rests
  on.
- **Saving the rule a hook statement's proposal gives replaces the
  statement** ([#396](https://github.com/datadouble/datadouble/issues/396)).
  Saving the same rule by hand closed the proposal and left the statement
  in its hook, so a build ran both. The rule now cites the statement, as
  accepting the proposal does. The Hooks tab says whether each statement
  could be a rule, is replaced by one, or is kept in the hook, counts only
  those still waiting, and has a **Replace with a rule** button for a kept
  one.
- **A column can't take a rule beside rules for its JSON paths.** The
  session accepted a rule for all of a column whose paths had rules, and
  writing the specs then failed. It now refuses such a decision, saying to
  keep the paths' rules or set them to keep real values first. Undo, batch
  accepts and policies keep to the same rule.

### Security

- **python-multipart 0.0.36.** 0.0.34 has a directory traversal advisory.

## [0.3.3] - 2026-12-16

The survey now picks the faker a column's name or a JSON path's key names
when the model judges it personal, so a `last_name` path gets
`last_name`, and each path's reason is its own. In the refine view,
accepting a proposal replaces the current decision, saving the rule a
subject already has settles its proposals, and refusals read in one line.

### Fixed

- **A judged JSON path or column gets the faker its name names**
  ([#393](https://github.com/datadouble/datadouble/issues/393)). The survey
  gave every JSON path the model judged a person `faker: name`, so a
  `last_name` path that a starting spec already faked as `last_name` drew a
  less precise proposal. A path's last key, or a column's name, now refines
  the judged kind as a name hint does: `last_name` gets `last_name`, `zip`
  judged an address gets `postcode`, and an IP address path gets `ipv4`.
- **Accepting a proposal replaces the current decision.** Accepting a
  proposal for a subject that already had a decision on its channel was
  refused with "supersede it first". A person's acceptance now makes the
  change in one step, and undo puts the old decision back. Refusals in the
  refine view now say what went wrong in one line, call the open subject
  "this column" or "this path", and keep the rest under Details. A decision
  adopted from a starting spec is named that way in messages, not as one
  that `unknown` proposed.
- **Each JSON path gives its own reasons.** When the survey split a
  column's paths rule into a decision per path, every path's reason was the
  whole column's findings. Each now gives only what was found at it.
- **Saving the rule a subject already has settles its proposals.** In the
  refine view, saving the handling a subject already has said only that
  nothing changed, and left the proposal beside it open. It now reviews the
  rule, as Looks right does, or, if it is reviewed already, rejects the
  proposal and keeps the rule.

## [0.3.2] - 2026-12-16

A person's decision in the refine view now settles what it decides: it
closes the other proposals on its channel and answers the questions about
it, including those on the JSON paths inside a column it gives a rule. A
spec that gives a path two rules offers them as buttons. Tabs show a count
only when something waits.

### Fixed

- **A person's decision closes the other proposals on its channel**
  ([#389](https://github.com/datadouble/datadouble/issues/389)). A proposal
  stayed open beside a decision a person made instead, so a column the
  survey proposed to fake and a person set to null read as `null → fake`
  and still counted as Proposed. When a person accepts or confirms a
  decision, the session now rejects every other open proposal on that
  subject's channel, saying whether the person decided the same or
  otherwise. A session's or an agent's decision closes nothing.
- **A spec that gives a path two rules offers them as buttons.** A JSON
  path written once with `.*` and once with `[*]`, or a column two sizes
  handle differently, raised a question with only a text box, and its row
  read `keep real · default` though a build uses the spec as written. The
  question now lists each rule, as `choices` in the API and as buttons in
  the web view. The row reads `undecided · 2 rules in the spec`. Picking a
  rule, or any person's decision there, answers the question.
- **A rule for a whole column answers the questions on its paths.** A
  fixed value or a fake on a JSON column replaces its paths' rules, but
  their questions stayed open. A person's rule for the column now answers
  the survey's and the spec's questions on the paths inside it.
- **A closed column says its questions are on its paths.** A column whose
  JSON paths had a question showed `? 1`, and its own Questions card said
  none were open. It now shows `? 1 in paths`, as a table shows
  `? 1 in columns`.
- **A tab where nothing waits shows no count.** Each tab counts what waits
  for a person, so a Sizes tab with two settled sizes showed `0`, which
  read as no sizes at all. A tab now shows its count only when something
  waits.

## [0.3.1] - 2026-12-16

The refine view keeps excluded tables out of the way, shows a question the
same way at every level, and treats a person's decision as the answer to the
survey's question about it. A survey checks its owner before it starts work.

### Fixed

- **An excluded table reads as Excluded in the refine view, whatever waits
  in it** ([#370](https://github.com/datadouble/datadouble/issues/370)). A
  table excluded by its own disposition or a table pattern still showed
  under Question, Proposed or Unreviewed while anything in it waited, so
  unchecking Excluded left most excluded tables in the tree. Such a table,
  and everything in it, is now Excluded: it hides with the toggle, its
  counts move to Excluded, and a batch over a view without Excluded leaves
  it out. Its questions stay open, and its rows still show them.

- **A question looks the same at every level of the refine tree**
  ([#370](https://github.com/datadouble/datadouble/issues/370)). Every row
  with an open question shows a `?` pill, and its answer button reads
  **? Answer** instead of `↳`. A closed table's count says its questions
  are on its columns, as `? 1 in columns`.

- **A person's decision answers the survey's question about it**
  ([#370](https://github.com/datadouble/datadouble/issues/370)). When a
  person accepts or confirms a table's disposition or a column's handling,
  the session answers the survey's open questions on that subject, naming
  the decision. Questions people and agents asked stay open.

- **A survey checks its owner before it profiles anything**
  ([#339](https://github.com/datadouble/datadouble/issues/339)). With no
  `--owner`, in a container running as a user with no login name, a survey
  profiled and judged every table, then failed when it opened its session
  because `uid 999` can't own one, and wrote nothing. `survey` and
  `refine serve` now check the owner first, and the error says to pass
  `--owner`.

## [0.3.0] - 2026-12-16

Salesforce sources can now be surveyed, and the adapter works for the
read-only user its README asks for, on orgs with thousands of fields. Copies
of Salesforce sources no longer keep real values in fields the org builds
from others. Several entries are breaking for Salesforce specs: write every
Salesforce lock again, and rebuild any Salesforce image.

### Security

- **BREAKING: Salesforce copies leave out fields the org derives, which kept
  their production values after anonymization**
  ([#350](https://github.com/datadouble/datadouble/issues/350), decision 338).
  The adapter copied formula and roll-up summary fields, auto-numbers and
  compound fields such as a contact's `Name` as ordinary columns, with values
  Salesforce had computed from production's records. Anonymizing `FirstName`
  and `LastName` left `Name` unchanged, and verify passed. The catalog now
  leaves these fields out, as it already did address fields. A spec with a
  rule on one of them must drop the rule. Build a new image from a Salesforce
  source to replace any image built before this release.

- **BREAKING: Salesforce copies leave out a case's contact details**
  ([#358](https://github.com/datadouble/datadouble/issues/358), decision 338).
  A case's `ContactEmail`, `ContactPhone`, `ContactMobile` and `ContactFax`
  show its contact's values, so they kept the real ones after the contact was
  anonymized. The describe doesn't flag them, so the adapter names them and
  leaves them out. A spec with a rule on one of them must drop the rule.

- **BREAKING: Salesforce plans require a rule on `Account.Name` when person
  accounts' name fields are anonymized**
  ([#355](https://github.com/datadouble/datadouble/issues/355), decision 338).
  With Person Accounts on, a person account's `Name` is built from `FirstName`
  and `LastName`, so it kept the real name whatever rules they had. The
  catalog now records which fields an `Account.Name` is built from, and a plan
  that anonymizes any of them fails until `Account.Name` has a rule too.
  Business accounts keep their `Name`: a compound field that can be set is
  stored, not derived. A spec for an org with Person Accounts that anonymizes
  their names must add a rule on `Account.Name`. The rule applies to every
  account, so business accounts get fake names too.

- **A survey no longer loses the rules of a spec file whose `name` doesn't
  match the file** ([#371](https://github.com/datadouble/datadouble/issues/371)).
  With `crm-all.yml` saying `name: patest`, the survey counted the file's
  rules as covered, proposed none of its own for those columns, and rendered
  `crm-all.yml` without them, so a build from it copied real values. A survey
  now refuses such a `--spec`, or such a `<pipeline>-all.yml`, before it
  profiles. Rendering, in a survey, a refine session or a pull, refuses to
  write over a file that holds another spec's name. Rename the file, or set
  its `name` to the size it holds.

- **A spec file whose size is waiting for a decision takes the rules the
  survey accepted, and a pull never drops a rule nobody decided on**
  ([#372](https://github.com/datadouble/datadouble/issues/372)).
  When a survey's size `all` differed from the seeds in `<pipeline>-all.yml`,
  the survey accepted neither and left the file unchanged, without the rules
  it had just accepted. The same happened to any size drift proposed from its
  file that nobody had accepted, in a survey, a refine session or a pull.
  Such a file now keeps its own `extends`, seeds and `subset.follow`, and
  takes the accepted dispositions, rules and references, so pulling an
  existing survey can add them to files it left alone before. A pull also
  refuses to take a column's rule, or a table in `exclude` or
  `structure_only`, out of a spec file when the survey has no decision or
  question about it, such as a rule added by hand while the session ran. It
  names each entry and writes nothing. Propose the entry in the session, or
  take it out of the file, and pull again.

### Added

- **Surveys profile Salesforce sources**
  ([#352](https://github.com/datadouble/datadouble/issues/352), decision 343).
  A survey reads record counts, samples each object's newest records and
  counts time windows on `CreatedDate`, all through bounded REST queries.
  Each field's label, help text and picklist values go to the judging model,
  and a field whose name says nothing takes the name hints of its label.
  Salesforce seeds and `when` clauses also accept `:as_of - 30 days`. A
  refine session's inquiries aren't supported for Salesforce yet. An object
  with more fields than fit in one query is sampled in parts, and the later
  parts read the first part's records by `Id`
  ([#360](https://github.com/datadouble/datadouble/issues/360)). `--timeout`
  limits each whole query, with all its pages, and a query that runs past it
  is skipped ([#361](https://github.com/datadouble/datadouble/issues/361)).

- **Surveys give no name hints to columns chosen from a list**
  ([#359](https://github.com/datadouble/datadouble/issues/359), decision 344).
  Salesforce picklists such as `Opportunity.StageName` were suggested a fake
  name because their API names end in `Name`. A column whose engine says it
  holds only values from a list, as a restricted picklist does, now takes no
  hints from its name or label. An unrestricted picklist accepts any text, so
  it keeps them.

- **Surveys flag greetings as people's names**
  ([#379](https://github.com/datadouble/datadouble/issues/379)).
  A text column called a greeting, such as a household's
  `Formal_Greeting__c`, or a qualified salutation, such as
  `mailing_salutation`, now takes the name hint, so a survey proposes a
  `faker: name` rule for it.

- **Salesforce images name their record types**
  ([#356](https://github.com/datadouble/datadouble/issues/356), decision 341;
  [#368](https://github.com/datadouble/datadouble/issues/368), decision 348).
  Records keep the source org's `RecordTypeId`, which means nothing in another
  org. `objects.json` now lists each record type of the image's objects by Id,
  object, developer name and `namespace`, the managed package's prefix or
  null, so a loader can map them to the target org's. A package's record type
  and the org's own can share a developer name, which the namespace tells
  apart.

### Fixed

- **A read-only Salesforce user gets a catalog with objects in it**
  ([#365](https://github.com/datadouble/datadouble/issues/365), decision 345).
  The catalog kept only objects the connecting user could create, so for the
  read-only user the README asks for, it left out most objects, and `lock`
  and `survey` carried on without a message. It now keeps objects that anyone
  can create, asking the Tooling API's `EntityDefinition` about those the
  user can't. A pattern in the connection's `objects` that keeps no object
  now fails, saying why each object it matched was left out.

- **A Salesforce user who can't list the installed packages can lock and
  survey** ([#366](https://github.com/datadouble/datadouble/issues/366),
  decision 346). Listing packages needs View All Data or Download AppExchange
  Packages, so for a read-only user the catalog stopped with `INVALID_TYPE`.
  The adapter now takes the packages from the namespaces of the catalog's
  objects and fields, and the lock says their versions are unknown
  (`version_from: unknown`). Give the versions in the connection's
  `package_versions` to have strict mode notice upgrades. Lock with the user
  that runs the builds: an admin's lock lists packages a read-only user can't
  see, so strict mode fails when the other user checks it.

- **With Person Accounts on, a read-only Salesforce user's copies keep
  `Account.Name`** ([#367](https://github.com/datadouble/datadouble/issues/367),
  decision 347). The catalog kept a compound field only when the describe
  said the connecting user could set it, so for a read-only user it dropped
  `Account.Name` from every account. It now keeps a compound field that
  names itself as its compound, as `Account.Name` does for every user.

- **`lock` and `survey` work on Salesforce objects with over 2,000 fields in
  total** ([#376](https://github.com/datadouble/datadouble/issues/376),
  decision 376). The catalog asked the Tooling API for the fields of up to
  100 objects at once, and Salesforce refuses an answer of over 2,000 rows
  (`EXCEEDED_ID_LIMIT`). It now asks about fewer objects at a time.

- **The specs a survey writes for Salesforce can be built**
  ([#377](https://github.com/datadouble/datadouble/issues/377), decision 377).
  They seed tables with `TRUE` and `FALSE`, which SOQL doesn't accept as a
  condition, so a build failed with `MALFORMED_QUERY`. The adapter now reads
  a seed or `when` that is exactly `TRUE` or `FALSE` as every record or none.
  When Salesforce refuses another seed or `when` as malformed, the error
  names the object and the setting. Any other refusal, such as an expired
  session, keeps its own error.

- **BREAKING: fakes fit the Salesforce fields they go in, and Salesforce locks
  must be written again**
  ([#378](https://github.com/datadouble/datadouble/issues/378), decision 378).
  The catalog recorded a text field as plain `string`, so a fake could be
  longer than its field and an org refused the record. It now records the
  length, as `string(80)`, and replacements are cut to fit or fail the run, as
  on the SQL engines. Every text field now differs from an existing lock, so a
  build with the default `strict` fails with `column-changed` until you run
  `datadouble lock` again. The catalog's fingerprint changes too. Nothing in
  the spec has to change. In new images, the column types in `objects.json`
  also carry the length.

- **A Salesforce request that stalls once no longer fails a survey or a
  build** ([#373](https://github.com/datadouble/datadouble/issues/373)).
  A GET that times out, such as an object's describe, is sent again up to
  twice more, while its time limit allows. Requests that change something
  aren't sent again.

- **`fetch` stages Salesforce images**
  ([#351](https://github.com/datadouble/datadouble/issues/351), decision 339).
  `fetch.format` defaulted to `physical`, so fetching an image of an engine
  that makes only logical images failed with "has no physical archive". When
  the spec names no format, `fetch` now takes `physical` if the engine makes
  physical images, and `logical` otherwise, with the same signature and hash
  checks.

- **A survey can start the built-in span model with the Docker runtime**
  ([#357](https://github.com/datadouble/datadouble/issues/357), decision 342).
  The runtime failed on any container that named no command, as the span
  model's doesn't, instead of running the image's entrypoint. The default
  image, `ghcr.io/datadouble/span-model:latest`, isn't published yet: build it
  from `images/span-model`, as [choosing
  models](docs/using/choosing-models.md#default) says.

### Changed

- **A `date_of_birth` fake in a text column takes the layout of the date it
  replaces, and is never cut**
  ([#378](https://github.com/datadouble/datadouble/issues/378), decision 378).
  On every engine, a text column of dates such as `25021990` or `25/02/1990`
  got `1957-09-14`, or `1957-09-` where that didn't fit. It now gets
  `14091957` or `14/09/1957`. A value in no layout the fake can follow still
  gets an ISO date, and the run fails, naming the column, if that doesn't fit.
  Columns that hold ISO dates get the same fakes as before.

- **A Salesforce spec needs no `runtime`**
  ([#353](https://github.com/datadouble/datadouble/issues/353), decision 340).
  The adapter starts no containers, yet a build needed a Docker `runtime`
  and the Docker socket. A spec without `runtime` now builds, and only a step
  that does need a container, such as starting a model server, asks for one.

- **Dependency updates.** cryptography 51.0.1, whose wheels are built with
  OpenSSL 4.1.1; psycopg 3.3.10; boto3 1.45; elastic-transport 9.6; pyjwt
  2.15.1 or later; uv 0.13.15 in the image; and newer development tools,
  GitHub Actions and test images.

## [0.2.1] - 2026-12-13

### Sizes start from the core table

- **A survey writes only `<pipeline>-all.yml`.** It no longer writes a size
  per time window. It ranks the tables by how many rows descend from each,
  finds the core table, and proposes sizes seeded from it, such as
  `contacts-30d`, for a person to accept. Each proposal seeds the core
  table, or its busiest child, by a time window and follows the core
  table's edges down with `subset.follow.down`. `--windows` now sets the
  windows each proposal is estimated at.
- **New survey facts and a new channel.** `time` records each table's time
  column and why it was picked, `core` the ranking, and `seed` each
  proposal's estimate per window. A `time` decision on a table changes its
  time column. Declared foreign keys are recorded as `reference` facts,
  those of several columns marked `composite`. Older surveys load and
  render as before.
- **Sizes can follow edges.** A sizes decision takes an optional `follow`
  list, rendered as `subset.follow.down`. `POST /sizes` accepts it. Edges
  written by hand stay as they are for a size without its own.
- **The Sizes tab shows the core tables.** It lists the ranking and each way
  to seed with its estimates, to accept, move to another window, or add for
  another table. A table's details show its time column, and a person can
  change it there. `GET /core` and the `list_core_tables` MCP tool return
  the same, and the assistant reads it.
- **A refine session ranks again** when references, dispositions, time
  columns or table names change, and flags proposals resting on the old
  ranking stale. New row counts alone don't.

### Added

- Refine: **Accept…** on a database, schema or table accepts its proposals,
  confirms its unreviewed decisions, or both, in one batch (`POST /accept`,
  the MCP tool `preview_batch`). The preview counts what it would do by
  kind, says how many decisions keep real values, and names what it skips.
  A whole database needs its name typed. The batch takes only what the
  Schema tree shows, and writes only what its preview showed. Each
  subject's event names the batch, and Changes undoes the batch whole
  (#337).
- Refine: `POST /decisions/{id}/confirm` also confirms a decision the session
  or an agent accepted, which then reads as reviewed and keeps its decider.

### Changed

- Refine: undoing an acceptance of a proposal returns it to proposed
  (`decision.reopened`), as the docs said, rather than superseding it.

### Security

- The MongoDB adapter needs pymongo 4.20.3 or later, which fixes
  SNYK-PYTHON-PYMONGO-24357064.

## [0.2.0] - 2026-12-13

0.2.0 makes surveys and refine sessions the way to write a spec. A
survey records what a source holds, and people and agents decide the
rest together in a refine session's web view before pulling the specs.

### Moving to 0.2.0

- **`datadouble survey` replaces `datadouble discover`.** Run a survey
  where you ran discover, then review it in a refine session.
- **Rename the spec's `discover:` section to `survey:`.** It still holds
  `model`.
- **The `datadouble-discover` agent skill is now `datadouble-survey`.**
  Reinstall or update the plugin.
- **The `discover_failed` error is now `survey_failed`.** Update anything
  that matches on it.
- **Discover's outputs and flags are gone.** `bundle.json`, `summary.md`,
  `suggested.yml`, `sizes/` and the `sample` level no longer exist, nor do
  `--output`, `--level`, `--acknowledge-destination` and `--sample-values`.
  `--sample-rows`, `--timeout` and `--windows` keep their names.
- **Run `datadouble lock` again for PostgreSQL and MySQL specs.** A 0.1.x
  `catalog.lock` still reads, but a column in a unique index or with a
  narrow character set, such as `latin1`, now counts as changed. With
  `strict.data: columns`, the default, the build fails until you lock
  again; with `strict.data` set to `tables` or `off` it only warns.
- **New dependencies.** The core package now needs Starlette, uvicorn and
  sqlglot. The MCP server needs the `mcp` extra,
  `pip install 'datadouble[mcp]'`.

### The survey-and-refine workflow

- **Surveys** ([#292](https://github.com/datadouble/datadouble/issues/292),
  decision 200). `datadouble survey` profiles a source, judges its columns,
  and starts the pipeline's survey with facts, decisions for a person to
  review, and questions. See
  [surveying a source](https://datadouble.tightlinesoftware.com/using/survey/).
- **The survey format** ([#290](https://github.com/datadouble/datadouble/issues/290),
  decision 196). A survey is one append-only, hash-chained log,
  `events.jsonl`, with no real values in it. See
  [the survey format](https://datadouble.tightlinesoftware.com/survey-format/).
- **`datadouble refine serve`** ([#293](https://github.com/datadouble/datadouble/issues/293),
  decision 197). A refine session holds one survey and serves an HTTP API
  and event stream that people's tools and agents call. A survey can start
  from hand-written specs, which render back byte for byte, and a judge
  pass proposes rules for what they leave out (decision 203). See
  [refine sessions](https://datadouble.tightlinesoftware.com/using/refine/).
- **The web view** ([#297](https://github.com/datadouble/datadouble/issues/297),
  [#316](https://github.com/datadouble/datadouble/issues/316),
  [#320](https://github.com/datadouble/datadouble/issues/320),
  [#321](https://github.com/datadouble/datadouble/issues/321)). A session
  serves a page with tabs, a tree of every table and column with one status
  each, and a detail pane where people accept, reject, change, confirm and
  lock decisions. See
  [what you're looking at](https://datadouble.tightlinesoftware.com/using/survey-and-refine/#web-view).
- **Change, confirm and undo** ([#315](https://github.com/datadouble/datadouble/issues/315),
  decision 230). A person changes a decision in one step, confirms what
  came from the specs, and undoes any change from the Changes drawer. A
  second identical proposal joins the first as a supporter. See
  [changing decisions](https://datadouble.tightlinesoftware.com/using/refine/#change).
- **The assistant** ([#307](https://github.com/datadouble/datadouble/issues/307)).
  It proposes a handling with the judge's one-sentence reason, shows
  checked synthetic examples, tries a rule on the sample, and turns a
  request in plain words into a plan that runs only when you confirm. See
  [asking the assistant](https://datadouble.tightlinesoftware.com/using/refine-api/#post-assistant).
- **`datadouble refine open` and `pull`** ([#295](https://github.com/datadouble/datadouble/issues/295),
  decision 198). A committed survey lives beside its specs, and a pull
  writes the survey and the specs it renders into a checkout. See
  [open and pull](https://datadouble.tightlinesoftware.com/using/refine/#open-pull).
- **`datadouble refine mcp`** ([#298](https://github.com/datadouble/datadouble/issues/298),
  decision 202). An MCP server lets any MCP client drive a session as an
  agent, and the `datadouble-refine` skill teaches the loop. See
  [the MCP server](https://datadouble.tightlinesoftware.com/using/refine/#mcp).
- **Inquiries** ([#291](https://github.com/datadouble/datadouble/issues/291),
  [#306](https://github.com/datadouble/datadouble/issues/306), decision 204).
  An inquiry asks about the source inside the privacy boundary and answers
  only in fixed shapes. A judge's invented example is checked against the
  sampled values so it can't echo one. See
  [inquiries](https://datadouble.tightlinesoftware.com/inquiries/).
- **Rendering and drift** ([#296](https://github.com/datadouble/datadouble/issues/296)).
  Specs render from a survey's accepted decisions and keep every
  hand-written line they don't change. A hand edit comes back as a
  proposal. See
  [rendering](https://datadouble.tightlinesoftware.com/survey-rendering/).
- **Documentation that starts with the survey-and-refine path**
  ([#321](https://github.com/datadouble/datadouble/issues/321)). A
  [concepts](https://datadouble.tightlinesoftware.com/concepts/) page and a
  [walk-through](https://datadouble.tightlinesoftware.com/using/survey-and-refine/)
  with screenshots of every region of the web view, and an `llms.txt` for
  coding agents.

### Handling methods

- **A `fixed` rule** ([#313](https://github.com/datadouble/datadouble/issues/313),
  decision 210). `fixed: "0.0.0.0"` writes one value in every row of a
  column or JSON path. The plan refuses a value the column can't store, and
  any column in a unique index. See
  [one value in every row](https://datadouble.tightlinesoftware.com/anonymization/#fixed).
- **Public data** ([#314](https://github.com/datadouble/datadouble/issues/314),
  decision 210). `public_data` keeps real values that are public, and
  requires a reason saying why. The reason goes into the spec as a comment
  and its scan findings become `verify.pii_scan.allow` entries. See
  [decisions](https://datadouble.tightlinesoftware.com/survey-format/#decisions).

### Access

- **Tokens, roles and TLS** ([#294](https://github.com/datadouble/datadouble/issues/294),
  decision 199). Every request needs a token. An owner issues tokens to
  contributors and agents, and a session beyond loopback serves HTTPS. See
  [tokens](https://datadouble.tightlinesoftware.com/using/refine/#tokens).
- **Deciders and sign-in** ([#304](https://github.com/datadouble/datadouble/issues/304),
  decision 250). An owner grants a decider role within part of a survey,
  and people can sign in through the organization's OpenID Connect
  provider. See [roles](https://datadouble.tightlinesoftware.com/using/refine/#roles).
- **Locks** ([#299](https://github.com/datadouble/datadouble/issues/299),
  decision 250). A decider locks a decision, a subject or a policy, with a
  reason, so others can only ask about it. See
  [locks](https://datadouble.tightlinesoftware.com/using/refine/#locks).
- **Agents' grants** ([#305](https://github.com/datadouble/datadouble/issues/305),
  decision 250). An owner lets an agent accept named kinds of decision
  within some subjects. Its acceptances stay unreviewed until a person
  reviews them. See
  [agents' grants](https://datadouble.tightlinesoftware.com/using/refine/#agent-grants).
- **Claims and budgets** ([#300](https://github.com/datadouble/datadouble/issues/300),
  [#301](https://github.com/datadouble/datadouble/issues/301), decisions
  205 and 206). A driver claims a subject so others leave it alone, and an
  owner limits the inquiries, rows and judge calls each actor uses in an
  hour. See [claims](https://datadouble.tightlinesoftware.com/using/refine/#claims)
  and [budgets](https://datadouble.tightlinesoftware.com/using/refine/#budgets).

### Policies

- **Policies** ([#302](https://github.com/datadouble/datadouble/issues/302),
  decision 260). A policy such as "staff names stay real" states a rule
  once and decides every subject it selects that no person decided,
  including ones that come to match later. See
  [policies](https://datadouble.tightlinesoftware.com/using/refine/#policies).

### Hooks and code bases

- **Hooks** ([#319](https://github.com/datadouble/datadouble/issues/319),
  decision 220). A session checks that each hook writes only what it
  declares, and proposes a rule for each statement that sets a column to a
  constant. A hook takes an optional `name`. See
  [hooks](https://datadouble.tightlinesoftware.com/using/refine/#hooks).
- **Code bases** ([#318](https://github.com/datadouble/datadouble/issues/318),
  decision 221). An owner adds a code base by git URL or server path, and
  the session records each table and column its SQL uses, so you can see
  which kept tables no code reads. See
  [code](https://datadouble.tightlinesoftware.com/using/refine/#code).

### Previewing rows

- **Row preview** ([#317](https://github.com/datadouble/datadouble/issues/317),
  decision 240). A session shows sampled rows under no rules, the spec's
  rules or the open proposals, with stand-ins for real values. The owner
  sees real values only in a session started with `--allow-real-preview`,
  and the page asks before showing them. See [previewing rows](https://datadouble.tightlinesoftware.com/using/refine/#web-preview).

### Smaller changes and fixes

- **Kept tables and patterns can't conflict.** A session refuses a table
  pattern over a table a person kept with rows, and the reverse, naming the
  other. Removing a pattern asks about each table it leaves undecided.
- **A busy state directory names its session**, with its owner and when it
  opened, when a second session is refused.
- **The web view says what a number refers to.** Evidence and history
  read as what each fact or event was, such as "judge read it as free text,
  0.62", with the number in a tooltip. The session's refusals and
  questions name a decision, fact or lock by what it is about, who made it
  and when, never by its number in the log.
- **Generated screenshots** ([#321](https://github.com/datadouble/datadouble/issues/321)).
  `make screenshots` regenerates the documentation's images of the web
  view from an invented shop. See
  [screenshots](https://datadouble.tightlinesoftware.com/project/screenshots/).
- **A `paths` rule keeps a document's `\uXXXX` escapes**
  ([#288](https://github.com/datadouble/datadouble/issues/288)). A
  document that escaped characters outside ASCII came back with them raw,
  which a latin1 or utf8mb3 column could reject. It now stays escaped.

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
