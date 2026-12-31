<!-- Copyright (c) 2026- Tight Line LLC -->
<!-- SPDX-License-Identifier: MIT -->

# Screenshots {#screenshots}

The documentation shows the refine session's web view in screenshots. The
web view changes often, so its screenshots are generated, never taken by
hand: a script serves a refine session on a demo survey of an invented
database, drives the web view to each state the docs show, and writes the
images under `docs/assets/refine/`. No screenshot may show real data, and
nothing in the demo is real: every name, address and number in it is invented.

This page says how to regenerate the images, what the demo holds, how each
image is chosen and annotated, and how to change one or add another.

## Regenerating them {#regenerate}

```console
$ make screenshots
$ make screenshots SHOTS="regions.png sizes.png"
```

The first form writes every image, the second only the ones named. It takes a
few minutes. It needs Docker, to run the demo's PostgreSQL server, Node, to
build the page first, and the browser Playwright drives, which the target
installs the first time. On a machine that lacks the browser's system
libraries, run a Playwright server elsewhere, such as in a container on the
host's network, and give its address in `PLAYWRIGHT_SERVER`. The Python
packages it uses, Playwright and Pillow, are in the `screenshots` dependency
group, so `make check` never needs them.

Run it after any change to the web view that the images show, look at every
image it rewrote, and commit them with the change.

## The demo {#demo}

Every image shows a survey of the same invented online shop, so the pages
read as one story. `dev/screenshots/` holds everything the demo is made of:

| File | What it holds |
|---|---|
| `shop.sql` | The shop's tables and their invented rows: `customers`, `orders`, `order_items`, `products`, `categories`, `reviews`, `vendors`, `events`, `import_log`, `orders_backup_2023` and `tmp_import_0412`. Names come from short invented lists, email addresses are at `example.com`, phone numbers are in the fictional 555-01xx range and IP addresses in the documentation ranges |
| `model.py` | A stand-in judge model, an OpenAI-compatible server that answers from fixed tables of verdicts and of what each reference is, rather than by reading values, so every run shows the same survey |
| `generate.py` | The generator: it builds the demo, serves it and drives the page |
| `shots.py` | Every image, as data: the state to reach, the part of the page to keep, and the annotations |
| `check.py` | A walk through every area, panel and dialog on the same demo, which fails when the page breaks. `make test-page` runs it, and so does CI |

The generator starts a PostgreSQL container and loads `shop.sql`, writes a
spec for the pipeline `shop` with the source `app` and the connection
variable `SHOP_DSN`, and runs `datadouble survey` on it with the stand-in
judge, as the owner `ana`. The spec has one `after_transform` hook that
rewrites a column it doesn't declare, `UPDATE events SET ip_address =
'0.0.0.0'`, for the Hooks area.

Then it serves a refine session with `--allow-real-preview` and
`--allow-agent-rows`, waits for its judge pass to finish, and adds what
people and an agent would have done since the survey: an
agent's proposals to keep `customers` and `vendors`, to keep `customers.id`
and `customers.created_at` real, and to fake `$.user.email` in
`events.payload`; and a few changes by the owner, the last of which changes
`products.description` a second time, so My changes has an Undo
that must wait. The pass ranks the tables again once these are in, so the
generator waits for that too, about 25 seconds. Real previews in the images show these invented rows.

## The images {#images}

Each image explains one thing, and its form follows from what that is. An
action and its result, such as undoing a change or switching the preview to
real values, is a short animated GIF: one action, a few seconds long, with
a pause on the result. Where something is, or what a part of the page
means, is a still PNG with the parts outlined and labelled. Each image is
cropped to the part of the page its paragraph describes, at a window width
of 1440 pixels, in the light color scheme.

| File | State of the web view | What it shows |
|---|---|---|
| `regions.png` | Schemas, `customers.notes` selected, Review open | The whole page with each region numbered: areas, tree, path and tabs, rules, side panel, tools and status bar |
| `tree-filters.png` | The tree, the search `customers.*` typed and the funnel open | One count per status, and the rows of `customers` that wait |
| `review-card.png` | Review, the card for `customers.email` | What the copy holds now, the reason under Why, and the buttons |
| `rules.png` | The Rules tab of `customers` | A row per column, with an example in italic and `notes` in the warning color |
| `table-settings.png` | Settings of the table `vendors` | The three dispositions, and Public data for the whole table with its reason |
| `connections.png` | The Connections tab of `orders` | The tables it refers to on the left and those that refer to it on the right |
| `table-patterns.png` | Table patterns, after typing `tmp_*` with **Don't copy** | The tables the glob would match, listed under the field |
| `column-settings.png` | Settings of `customers.email` | The eleven methods in three groups, with Fake chosen and its settings under it |
| `column-change.gif` | Settings of `customers.notes`, choosing a method | **Clean text** picked, its settings, and what **Try on sample** reports |
| `column-public-data.png` | Settings of `vendors.contact_phone` | **Public data** chosen, and the reason it requires |
| `column-history.png` | History of `customers.email`, with scans and suggestions shown | Each event in plain words, newest first |
| `accept-all.png` | **Accept all…** over `customers` | What the batch would accept and confirm, how many keep real values, and what it leaves |
| `changes-undo.gif` | My changes, after several changes | One Undo waits because a later change touched the same subject, and undoing the newest frees it |
| `preview-synthetic.png` | The Preview tab of `customers`, Synthetic, With suggestions accepted | Each header with its column's rule, stand-ins in italic and faked values in plain text |
| `preview-inspector.png` | The Preview tab of `events`, with a `payload` cell's whole value open | The JSON document as a tree, before and after the suggested rule on `$.user.email` |
| `preview-real-consent.gif` | The Preview tab of `customers`, switching Values to Real | The dialog with two statements to tick, then the real rows under their red bar |
| `sizes.png` | Sizes, with the settings of `customers-30d` open | Each size with what it is built on, its window and its estimate, and the ranked tables |
| `shorten-suggestion.png` | Review of `import_log.contents` | The survey's suggestion to keep the first 500 characters of a log's text, with its reason |
| `largest-tables.png` | Sizes, Largest tables with **Compare sizes** | Every size side by side, with the table that keeps its full size in each |
| `size-references.png` | Settings of the size `customers-30d`, **Rows that come along** | Which references the size follows, why, and what each adds |
| `agent-rows.png` | Access, **Let an agent do more** filled in | The grant that lets one agent read one table's real rows for an hour |
| `sources.png` | Sources | The source `app` and its connection variable `SHOP_DSN` by name, marked set, never its value |
| `hooks.png` | Hooks | The hook's SQL, the warning that names the undeclared column, and the statements that could be rules |

## Annotations {#annotations}

An annotation is an outline around an element, perhaps with a label joined
to it by a line. Outlines and labels sit around and beside what they point
at, never over text or a control the reader needs. When there is no free
space beside an element, the label goes in a margin the generator adds
outside the screenshot (`gutter`), so it can't cover anything.

`shots.py` holds each annotation next to its shot, as data. A mark names its
element with a Playwright selector, never with pixel positions, so when the
layout moves, the next run puts it in the right place. Its keys are:

| Key | Holds |
|---|---|
| `box` | The selector of the element to outline |
| `span` | Another element the outline stretches to cover, such as the last of a row of toggles |
| `label` | The label's text; without it, the outline stands alone |
| `side` | Where the label sits: `left`, `right`, `top` or `bottom` of the outline |
| `gutter` | True to put the label in a margin outside the screenshot |
| `pad` | Room between the element and its outline, 4 pixels unless given |

## Changing an image or adding one {#change}

Each shot in `shots.py` has a `name`, the `steps` that drive the page from
a fresh load to its state, the elements to `crop` to, and its `marks`. A
GIF has `frames` instead of marks: each frame runs its own steps, then
holds for `hold` milliseconds, with marks of its own. The steps are:

| Step | Does |
|---|---|
| `("open", HASH)` | Loads the page afresh at that hash, such as `area=sizes` or `s=shop.public.customers` |
| `("click", SELECTOR)` | Clicks the first element that matches |
| `("type", SELECTOR, TEXT)` | Types the text a key at a time |
| `("fill", SELECTOR, TEXT)` | Sets the field's text at once |
| `("press", SELECTOR, KEY)` | Presses a key in the element |
| `("wait", SELECTOR)`, `("gone", SELECTOR)` | Waits until the element shows, or until it doesn't |

`height` keeps only that many pixels of the crop from its top. With `rows`, a
selector such as the tree's rows, the cut moves up to where the last of those
that fits ends, so no row is cut in half. A GIF's frames all end at the lowest
such cut among them, so every frame is the same size. `viewport` makes the
window taller than its usual 900 pixels for a shot that needs more of the page.

To change an image, edit its shot and run `make screenshots SHOTS=<name>`.
To add one, add a shot, and if it needs a state the demo lacks, add it to
`seed` in `generate.py` or to `shop.sql`, keeping every value invented.
Then look at the image as a reader would. Does it show the point the
paragraph beside it makes? Does any label or outline cover something the
reader needs? If so, change the state, the crop, the form or a mark's
`side`, and run it again.
