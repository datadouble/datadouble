# Rendering specs from a survey {#survey-rendering}

A [survey](survey-format.md) holds what people and agents have decided about
a pipeline's source: its sizes, which tables to copy, and how to handle each
column. Builds don't read the survey. They read specs. So the decisions have
to become spec files, and the spec files people still edit by hand have to
find their way back into the survey.

This page explains both directions. It covers, in order:

1. which settings of a spec the survey owns, and which stay hand-written;
2. how each kind of decision renders;
3. how rendering writes into an existing spec file without disturbing the
   rest of it;
4. drift: how hand edits to a spec become proposals in the survey, and how a
   survey can start from specs written by hand.

The core library's `datadouble.survey.render` and `datadouble.survey.drift`
modules do both. A [refine session](using/refine.md) previews the specs with
`POST /render`, and its `--specs` option starts a survey from spec files.

## What the survey owns {#owned}

One survey renders every spec of its pipeline: one spec for each accepted
size. The size `qa` of the pipeline `crm` renders the spec `crm-qa`, written
to `crm-qa.yml`, and every spec of the pipeline sits in one directory.

A survey decides about the source's shape, so it owns the settings that
describe it:

| Setting | Rendered from |
| --- | --- |
| `extends`, `name` | the size |
| `subset.seeds` | the size's seeds |
| `subset.follow.down` | the size's edges, when its decision has any |
| `subset.edges` | the size's fallbacks, when its decision has any. `follow: all` entries stay as written |
| `exclude.tables`, `structure_only` | the dispositions of tables and table patterns |
| `anonymize` | column and JSON path handling |
| `verify.pii_scan.allow` | false alarms and public data that a PII scan finding backs |
| `subset.virtual_fks` | the references columns make |

Everything else is hand-written: `sources`, `subset.follow` of a size whose
decision has no edges, `subset.edges`, `subset.strategy`, `hooks`, `verify.pii_scan.locales` and `verify.assertions`,
`store`, `replicate`, `prune` and the rest. Rendering never changes them.
That includes the other kinds under `exclude`, such as `namespaces`,
`functions` and `requirements`: the survey decides tables, and renders only
`exclude.tables`.

A size that only narrows another renders as a spec that
[extends](using/spec-sizes.md) it, and holds just `extends`, `name` and its
own seeds. Dispositions and handling are decided once for the whole pipeline,
so they render into the specs that extend nothing, and the narrower sizes
inherit them. If a size that extends another has its own `exclude.tables`,
`structure_only`, `anonymize`, `allow` or `virtual_fks`, drift asks about it, and rendering
takes it out once nobody has a question or proposal about that size open.

## How decisions render {#decisions}

Rendering is a pure function of the accepted decisions. The same survey
always renders the same text, whatever order the decisions came in. Proposed,
rejected and superseded decisions don't render.

### Sizes {#sizes}

A size's seeds become `subset.seeds`, as the decision lists them. A size
that `extends` another renders `extends: crm-qa.yml` and only its own seeds.
Seeds merge key by key, so its seeds replace the base size's seeds for the
same tables and keep the rest. A size whose decision has edges, as a size
seeded from a [core table](using/survey.md#sizes) does, renders them as
`subset.follow.down`, in the decision's order. A size without edges leaves
`subset.follow` to the spec file, so edges written by hand stay as they
are. In the same way, a size's fallbacks (`on_missing`) become `subset.edges`
entries. They replace the fallbacks written there, and leave each `follow: all`
entry alone. A decision with an empty list of edges or fallbacks removes those in
the file. Sizes can extend in a chain, such as `micro`
extending `dev` extending `qa`. A size that extends one with no accepted
decision, or a chain that comes back to where it started, fails to render
and names the sizes.

### Dispositions {#dispositions}

A table decided `exclude` goes into `exclude.tables`, and one decided
`structure_only` into `structure_only`, by its full name, such as
`crm.audit_log`. A table decided `keep` renders nothing, since the spec copies
a table unless it says otherwise.

A table pattern, such as `"tmp_*"`, is a subject of its own
([`pattern/tmp_*`](survey-format.md#keys)), with a disposition like a
table's. Decided `exclude.tables` or `structure_only`, it renders into that list as
the glob itself, so a spec that excludes hundreds of scratch tables by one
pattern still has one line for them. Decided `keep`, it renders nothing: no
spec names it any more. Each table the pattern matches takes its disposition
without a decision of its own, as a build applies the pattern, and the
[web view](using/refine.md#web-unresolved) shows the table as decided by it.

### Handling {#handling}

A column's handling becomes its rule under `anonymize`, keyed by its table's
full name and then the column. The decision's rule is the spec's rule, so
`fake` with `{faker: email}` renders `email: {faker: email}`.

Only an `expression` decision takes a `where` condition, since it is the one
rule a spec can limit to some rows. The condition becomes the expression's
`where`. The survey refuses a decision that sets `where` on any other method,
the methods that keep real values included, so such a decision never reaches
rendering.

JSON paths inside a column render as the column's `paths` rule, one entry a
path. `.*` and `[*]` are the same step, every member of an object or every
element of an array, so `$.items.*.sku` and `$.items[*].sku` name the same
values. The survey keys a path by its normal form, `$.items[*].sku`, and a
new path renders that way, but a path the spec file already writes keeps the
file's spelling. When a file writes one path twice, spelled two ways, both
entries stay as written: the two rules may differ, and a survey holds one
rule a path, so drift asks which it should be. The other paths of the column
render as usual. Once someone decides the path after drift asked, the first
spelling takes the decided rule and the second goes. A column can have a rule for the
whole column or rules for paths inside it, not both, and a survey that has
both fails to render.

A `shorten` decision renders its rule, which keeps the start of the real
values.
`keep_real`, `public_data` and `false_alarm` decisions keep the column's
real values, so they render no rule. Each renders a comment instead, where
the rule would be, so a reader of the spec sees that the column was looked
at. A `public_data` comment gives the decision's reasoning whole, since it
is why the values are public:

```yaml
anonymize:
  crm.contacts:
    # The app emails these addresses. (decision 12)
    email:
      faker: email
    # crm.contacts.notes keeps real values: Staff notes written by our own people. (decision 31)
  # crm.firms.name is public data: the firms we list, by the names they publish (decision 44)
```

A `false_alarm` or `public_data` decision whose evidence includes a PII scan
finding also renders an entry in `verify.pii_scan.allow`, so the scan
accepts every value its detector flags in that column or path:
`crm.contacts.email: {email: ["%"]}`. The finding can be of any kind the
scan reports, such as `personal-name` for names under a JSON key like
`first_name`. A scan finding from the survey's own `ipv4` detector renders no
entry, since the PII scan doesn't look for it.

A `keep_real` decision renders no allow entry, so the scan still flags every
value it finds in the column. That is why a column of public names or phone
numbers needs `public_data` rather than `keep_real`: without the entry, the
build fails verification. A `public_data` allow entry carries a comment that
starts `public data:` and gives the reasoning, which is how drift tells it
from a false alarm when it reads the spec back:

```yaml
verify:
  pii_scan:
    allow:
      # public data: the firms we list, by the names they publish (decision 44)
      crm.firms.payload$.contact.first_name:
        personal-name:
          - '%'
```

### References {#references}

A column decided to refer to a column of another table becomes an entry in
`subset.virtual_fks`, keyed `child.column -> parent.column` with both tables
named in full, so subsetting follows it like a declared foreign key. A
decision with a `when` condition renders it as the entry's `when`, and the
reference holds only for the rows it selects:

```yaml
subset:
  virtual_fks:
    # 50 of 50 sampled values of crm.accounts.owner_id are keys of crm.owners.id... (decision 40, unreviewed)
    crm.accounts.owner_id -> crm.owners.id: {}
    # Notes on leads. (decision 52)
    crm.notes.subject_id -> crm.leads.id:
      when: subject_type = 'Lead'
```

A decision that a column refers to nothing renders no entry.

### Comments {#comments}

A rendered rule, table entry, seed list or allow entry can have a comment
above it: the decision's reasoning on one line, cut to 100 characters, and
the decision's id. A `public_data` decision's reasoning is never cut,
since drift reads it back. A decision only a session
accepted says so, as in
`(decision 12, unreviewed)`, until a person accepts it too. A person who
changes a decision without giving a reason gets "no reason given" in its
place. A decision a [policy](survey-format.md#policies) made names the
policy, and its reasoning is the policy's statement:

```yaml
anonymize:
  crm.staff:
    # crm.staff.full_name keeps real values: Staff names stay real: the company publishes them. (decision 88, by policy/staff-names)
```

So a pull request that changes a spec shows why each changed line is there,
which rule made it, and which lines no person has looked at.

Rendering writes the comment where the entry is new or its value changed,
and where a person or an agent gave the decision's reasoning. Drift's own
reasoning only says what the file said, such as `crm-qa.yml gives
crm.audit_log exclude`, so an entry whose decision came from drift and whose
value didn't change gets no comment. Nor does an entry whose file already
has the same comment above it. A `keep_real`, `public_data` or `false_alarm`
comment is written only for a decision a person or agent proposed.

A comment is always one line. A name can hold a line break, since quoted
identifiers in SQL and member names in JSON allow one, so every character a
comment can't show is escaped, as in `crm.contacts."a\nb"`. A name used as a
key, or any value with such a character, is written in double quotes with
YAML's escapes. Nothing a name
holds can start a line of its own in the spec.

Text written to be read over several lines, such as a hook's SQL, is the
exception. Its value is a literal block, `sql: |`, with each of its lines
indented under the key, so it reads as it was written. Text a literal block
can't hold as it is stays one double-quoted line: a line with trailing
spaces, a tab or another character YAML would have to escape, or line
breaks kept at its end.

## Writing into an existing spec file {#writing}

A rendered spec has only the owned settings, but its file has the rest too:
the sources, the hooks, and the comments that explain them. Rendering keeps
all of it. It leaves every line outside the owned settings as it was, byte
for byte, and inside them it changes only the entries whose values changed:

- An entry whose value means the same as the survey's keeps its lines, its
  quotes and flow style, and the comments above and beside it. A rule that
  spells out a default, such as `hash: {length: 16}`, means the same as the
  survey's `hash: {}`.
- An entry whose value changed is written again where it was, in block
  style. The comments above it stay, except an earlier rendering's comment,
  which the new one replaces.
- An entry the survey no longer renders goes. The comments above it and
  inside it stay, for the entry after it.
- A new entry goes last in its list or mapping, so `exclude.tables` keeps the
  order a person gave it.

A file with Windows line endings keeps them, and its new lines get them too.
An owned setting the file lacks goes where a spec usually writes it, such as
`subset.seeds` before `subset.follow`, unless the survey has nothing for it:
rendering never adds an empty `seeds: {}` or `anonymize: {}`. Rendering matches a written entry
with a rendered one by what it names: a table by its current name, a JSON
path whatever its spelling, an allow entry by its column or path, and a
virtual reference whatever its spacing around `->`. A table renamed in the
survey takes its new name. So a survey that holds exactly what its spec
files say renders them back unchanged, byte for byte.

Rendering then reads the result back and checks that it holds exactly the
settings it should. A file whose layout it can't follow fails that check:
a spec written as JSON or in flow style, a file with several documents, an
alias of an anchor inside a replaced setting, or a key written twice. Such a
file is written out again whole, in block style. Its settings are kept, but
its own comments are lost. The whole file goes through the same check, and
if it still doesn't read back as the settings it should hold, rendering
fails and names the file instead of writing it.

Some entries in the owned settings are things a survey can't hold. Rendering
leaves those as written:

- short names in `exclude.tables` and `structure_only`, such as `archived_logs`,
  since a survey names every table in full, and a pattern no key can hold,
  such as one with a space at either end;
- a `structure_only` entry for a table the survey excludes, since a table in
  both lists is excluded either way;
- `anonymize` tables named by a pattern or a short name, such as
  `tickets`, since a survey names every table in full;
- `anonymize` tables with a rule that rewrites JSON inside JSON (a `paths`
  rule inside a path), since a JSON path key has one level;
- `allow` entries with patterns of their own, such as
  `crm.contacts.website: ["%.example.com"]`, since a false alarm allows every
  value its detector flags;
- two `allow` entries for one JSON path spelled two ways, and the two
  entries of a path a `paths` rule writes twice, until someone decides the
  path after drift asked about it;
- `virtual_fks` entries that name a parent table without its column, such as
  `crm.tickets.contact_id -> crm.contacts`, or several columns, or a table
  by a short name, since a reference decision is from one column to one
  column.

An entry the survey renders replaces a written entry of the same name.

Rendering writes only over a file that holds its spec by name. Drift reads a
spec file only when its `name` is the spec its file name gives, such as
`name: crm-qa` in `crm-qa.yml`. A file that says another name is one drift
can't read, so writing over it would lose its settings without anyone
deciding to. Rendering fails instead and names the file. Rename the file, or
set its `name`. An empty file has nothing to lose, and renders as usual.

A spec has no quotes for table names: it joins a table's parts with dots and
matches them from the right, so the MongoDB collection `fs.files` in the
database `app` is `app.fs.files`. A name with more dots than a table has
parts looks like a short name or a pattern, so rendering and drift take it
as one of the survey's tables only when the survey already knows that
table.

### While a decision is open {#open}

Rendering runs on accepted decisions, but it never takes protection away
before anyone has decided to. When a subject has a proposal nobody has
accepted or rejected, or a question nobody has answered, the spec file keeps
what it says about that subject, and the survey's own entry for it waits:

- a table in `exclude.tables` or `structure_only` stays in the list it is in;
- a column's rule under `anonymize` stays as written, whole, when the
  column has one open. In a column written as a `paths` rule, only the
  paths with one open stay as written, and the others render;
- an `allow` entry for the column or path stays;
- a `virtual_fks` entry from the column stays.

Where the file says nothing about such a subject, the accepted decision, if
there is one, renders as usual. A size that extends another keeps its own
`exclude.tables`, `structure_only`, `anonymize`, `allow` and `virtual_fks` while a question or
proposal about the size is open.

A size can be open with no accepted decision at all. Drift proposes the
size a hand-written file holds, and a survey that finds different seeds
proposes its own beside it and accepts neither. Such a size still renders,
but only into its file, if it has one. The file keeps its `extends`, its
seeds and its `subset.follow` as written. Everything else renders as for any
size: a file that extends nothing takes the accepted dispositions, handling,
`allow` entries and references, and a file that extends another keeps its
own settings. So a size waiting for a decision never goes without the rules
the survey accepted. An open size with no file renders nothing, since there
is no file to keep its seeds from. Such a file is no longer left byte for
byte, so a rule written into it by hand after drift read it would go. A pull
refuses that, as it does for any size (see [Drift](#drift)).

A decision someone makes about a subject after a question about it was
asked answers that question for rendering, even while the question itself
stays open.

So drift's proposals are safe to leave for later. A hand edit that added a
rule stays in the spec until a person decides, and only a rejected proposal
lets the next render take it out.

## Drift {#drift}

People will keep editing specs by hand, and a spec may exist long before its
survey does. **Drift** is the difference between a spec file and what the
survey renders for it. Drift compares each spec file with the survey and
proposes every difference as a decision, for a person to accept or reject.

The proposals come from an `unknown` actor, since nobody knows who made the
edit. An unknown actor, like an agent, can propose but can't accept, reject
or supersede. Each proposal's reasoning names the spec file and the
difference, and the survey's current decision, if it has one:

```
crm-qa.yml sets crm.contacts.email to {"method":"hash","rule":{"hash":{}}};
the handling decision on crm.contacts.email that ana proposed at
2026-03-02 14:05 UTC says {"method":"fake","rule":{"faker":"email"}}
```

Drift reads each difference this way:

- A size's `extends` and seeds that differ from its decision propose a new
  sizes decision. So do its `subset.follow.down` edges, when its decision
  says which edges it follows, and its fallbacks in `subset.edges`, when its
  decision says what they are.
- A table or table pattern in `exclude.tables` or `structure_only` proposes that
  disposition. A table or pattern the survey excludes or keeps without rows,
  and no spec lists, proposes `keep`. One in both lists is excluded. So a
  pattern changed from `"temp_*"` to `"tmp_*"` proposes `keep` for the old
  one and `exclude` for the new.
- A rule under `anonymize` proposes that handling. An expression's `where`
  moves to the handling's `where`, and each path of a `paths` rule is its own
  proposal.
- An `allow` entry that excuses whole kinds, such as `{email: ["%"]}`,
  proposes a `false_alarm` whose evidence is a scan finding of each kind. Its
  count of matched values is unknown, so the finding has none. When a comment
  line above the entry starts `public data:`, the entry proposes
  `public_data` instead, with the rest of the line as its reasoning, less
  the decision a rendering cites. A decision that says the same but gives
  another reason is proposed again. So a comment written by hand,
  `# public data: listed firms`, reads back as `public_data` too.
- A `fixed: null` rule proposes `null`, since the two are the same rule.
- A column the survey anonymizes, or allows findings in, that no spec does,
  proposes `keep_real`.
- A `virtual_fks` entry from one column to one column proposes that
  reference, with its `when`. A column the survey says refers to another,
  and that no spec's `virtual_fks` does, proposes that it refers to nothing.

What a survey can't hold, drift asks about instead, as a question by the
same actor: a spec file not named `<pipeline>-<size>.yml`, a spec that
extends a file that isn't another size's, a narrower size with its own
`exclude.tables` or `anonymize`, two specs that disagree about one table or column,
a column with both a rule and an `allow` entry, a JSON path a column's rule
or `allow` writes twice, spelled two ways, and the `anonymize` tables and
`virtual_fks` entries that stay as written. Drift proposes no handling for
such a path, and while the file writes it twice, it doesn't propose that the
path keep real values either. A decision about the path made after drift
asked settles it, and drift doesn't ask again. An answer alone doesn't, so
drift asks again at the next open.

Drift proposes nothing it has already proposed that nobody has decided yet,
and asks nothing it has already asked that nobody has answered. It also
leaves a value a person turned down: when a file still says what drift last
proposed for a subject's channel, and that proposal was rejected or
superseded, the file hasn't changed since. Where drift never proposed
anything for the channel, a value a person's own decision had there and that
was turned down is left too. A file that changes to another value is
proposed again. So running drift again on unchanged files doesn't repeat
itself.

A [refine session](using/refine.md#from-specs) runs drift each time it
opens with the pipeline's spec files. So a hand edit made between sessions
becomes a proposal at the next open, and rendering keeps the edit while the
proposal is open. A hand edit is never undone without a person deciding to.

A hand edit made while a session runs reaches drift only at the next open.
A [pull](using/refine.md#pull) in between would render over it, and an
entry the survey has no record of goes. So a pull refuses a spec file that
holds a column's rule under `anonymize`, or a table in `exclude.tables` or
`structure_only`, that the survey has no decision or question about, in a
file that extends no other size. It names each entry and writes nothing.
Every entry of a file drift read has a record, so only an edit made since
can trip it. A proposal made in the session for the entry lets the pull
keep it while the proposal is open.

### Starting from a hand-written spec {#from-a-spec}

A spec with no survey behind it is all drift: every owned setting is a
difference. So a survey can start from specs written by hand. Start a
refine session with `--spec` and the spec files on an empty state
directory, with `--table-parts` set to how the specs name tables, and the
session [adopts them](using/refine.md#start-from-specs): its owner accepts
what drift proposes, every other table in the catalog is kept, and every
other column of a kept table keeps real values. None of those adds a line,
so the survey renders the same specs, byte for byte, comments, quotes and
order included. Datadouble's tests check this round trip on a spec of more
than 150 lines with comments in every section, sizes, excludes in a
hand-chosen order with patterns among them, structure-only tables, rules for
columns and JSON paths, one path spelled two ways, an expression with a
condition, allowed findings, and virtual references. They also check that
changing one decision afterwards changes only that entry's lines and its
comment.
