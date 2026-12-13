<!-- Copyright (c) 2026- Tight Line LLC -->
<!-- SPDX-License-Identifier: MIT -->

# Screenshots {#screenshots}

The documentation shows the refine session's web view in screenshots. The
web view changes often, so its screenshots are generated, never taken by
hand: a script serves a refine session on a demo survey of an invented
database, drives the web view to each state the docs show, and writes the
images under `docs/assets/refine/`. No screenshot may show real data, and
nothing in the demo is real: every name, address and number in it is made
up.

This page says how to regenerate the images, what the demo holds, how each
image is chosen and annotated, and how to change one or add another.

## Regenerating them {#regenerate}

```console
$ make screenshots
$ make screenshots SHOTS="regions.png sizes-tab.png"
```

The first form writes every image, the second only the ones named. It
takes about half a minute. It needs Docker, to run the demo's PostgreSQL
server, and the browser Playwright drives, which the target installs the
first time. The Python packages it uses, Playwright and Pillow, are in the
`screenshots` dependency group, so `make check` never needs them.

Run it after any change to the web view that the images show, look at every
image it rewrote, and commit them with the change.

## The demo {#demo}

Every image shows a survey of the same invented online shop, so the pages
read as one story. `dev/screenshots/` holds everything the demo is made of:

| File | What it holds |
|---|---|
| `shop.sql` | The shop's tables and their made-up rows: `customers`, `orders`, `order_items`, `products`, `categories`, `reviews`, `vendors`, `events`, `orders_backup_2023` and `tmp_import_0412`. Names come from short invented lists, email addresses are at `example.com`, phone numbers are in the fictional 555-01xx range and IP addresses in the documentation ranges |
| `model.py` | A stand-in judge model, an OpenAI-compatible server that answers from a fixed table of verdicts rather than by reading values, so every run shows the same survey |
| `generate.py` | The generator: it builds the demo, serves it and drives the page |
| `shots.py` | Every image, as data: the state to reach, the part of the page to keep, and the annotations |

The generator starts a PostgreSQL container and loads `shop.sql`, writes a
spec for the pipeline `shop` with the source `app` and the connection
variable `SHOP_DSN`, and runs `datadouble survey` on it with the stand-in
judge, as the owner `ana`. The spec has one `after_transform` hook that
rewrites a column it doesn't declare, `UPDATE events SET ip_address =
'0.0.0.0'`, for the Hooks tab. A small git repository of the shop's
queries, at `/tmp/datadouble-demo/shop-web` while the generator runs, is
the code base the Code tab shows.

Then it serves a refine session with `--allow-real-preview`, and adds what
people and an agent would have done since the survey: the code base; an
agent's proposals to keep `customers` and `vendors`, to keep `customers.id`
and `customers.created_at` real, and to fake `$.user.email` in
`events.payload`; and a few changes by the owner, the last of which changes
`products.description` a second time, so the Changes drawer has an Undo
that must wait. Real previews in the images show these invented rows.

## The images {#images}

Each image explains one thing, and its form follows from what that is. An
action and its result, such as undoing a change or switching the preview to
real values, is a short animated GIF: one action, a few seconds long, with
a pause on the result. Where something is, or what a part of the page
means, is a still PNG with the parts outlined and labelled. Each image is
cropped to the part of the page its paragraph describes, at a window width
of 1280 pixels, in the light color scheme.

| File | State of the web view | What it shows |
|---|---|---|
| `regions.png` | The Schema tab, just after the owner URL opens, with `customers.notes` selected | The whole page with each region labelled: header, tabs, toolbar, tree, row buttons, detail pane, assistant panel, and the **Changes** button that opens the drawer |
| `schema-filters.png` | Schema, with the question, proposed, unresolved and unreviewed toggles on and the name filter `customers.*` | The status toggles in their colors, one count per status, the name filter, and the `customers` rows that wait for a person, each saying what a build will do and who said so |
| `table-patterns.png` | Table patterns, after typing `tmp_*` with the disposition `exclude` | The tables the glob would match, listed under the field with their newest writes |
| `code-tab.png` | Code, with one code base scanned | The code base's location, pinned commit, paths and uses, and its coverage: kept tables no code reads, and excluded tables some code does |
| `column-detail.png` | Schema, `customers.email` selected, its handling being changed | Facts as chips, the handling grid with `fake` chosen and the faker kind `email`, the judge's suggestion outlined, and the assistant panel |
| `column-change.gif` | Schema, `customers.notes`, choosing a handling | `scrub` chosen in the grid, `person` ticked beside `email` and `phone_number`, and a reason typed |
| `column-public-data.png` | Schema, `vendors.contact_phone`, choosing `public_data` | The `public_data` cell chosen, and the decision's Reason box, which `public_data` requires, saying why the values are public |
| `column-kept.png` | Schema, the JSON path `events.payload:$.action`, which the judge found nothing personal in and nobody has decided | The path reads as Unreviewed with what a build does with it, and Confirm records it as a person's `keep_real` |
| `changes-undo.gif` | The Changes drawer, after several changes | Changes newest first, each with what it replaced; one Undo waits because a later change touched the same subject, and undoing the newest frees it |
| `assistant-synthetic-values.png` | `customers.notes`, after **Show synthetic values** | Several invented notes, each with how many sampled values it was checked against |
| `assistant-try-on-sample.png` | `customers.notes`, after **Try on sample** with `scrub` | The values changed, the errors and what the PII scan still finds, as counts |
| `preview-synthetic.png` | The row preview of `customers`, Values: Synthetic, Rules: With proposals accepted | The grid with its header and row numbers, each header showing its column's rule, stand-ins in italic and faked values in plain text |
| `preview-inspector.png` | The row preview of `events`, with the inspector open on a `payload` cell | The JSON document as a tree, before and after the proposed rule on `$.user.email` |
| `preview-real-consent.gif` | The row preview of `customers`, switching Values to Real | The dialog asking the owner to affirm that the browser is inside the privacy boundary, then the real rows under their red bar |
| `column-why.png` | Schema, `customers.notes`, after **Propose a handling** | The proposal in Handling, with its Why quoting the judge's one-sentence reason for reading the column as free text |
| `column-history.png` | Schema, `customers.email`, with All decisions and History open | Each decision's evidence and each event in plain words, such as "judge read it as email, 0.99", with the numbers only in tooltips |
| `sizes-tab.png` | Sizes, with `7d` picked, after **Estimate this size** | The sizes with what they extend, their windows and seeds, and the estimate's rows per seed table |
| `sources-tab.png` | Sources | The source `app` and its connection variable `SHOP_DSN` by name, marked set, never its value, beside the note that sources come from the spec the session started with |
| `hooks-tab.png` | Hooks | The hook's stage and SQL, its check naming the undeclared column, and the proposal to turn its constant update into a `fixed` rule |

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
| `("open", HASH)` | Loads the page afresh at that hash, such as `tab=sizes` or `s=shop.public.customers` |
| `("click", SELECTOR)` | Clicks the first element that matches |
| `("type", SELECTOR, TEXT)` | Types the text a key at a time |
| `("fill", SELECTOR, TEXT)` | Sets the field's text at once |
| `("press", SELECTOR, KEY)` | Presses a key in the element |
| `("wait", SELECTOR)`, `("gone", SELECTOR)` | Waits until the element shows, or until it doesn't |

`height` keeps only that many pixels of the crop from its top. With `rows`,
a selector such as the tree's rows, the cut moves up to where the last of
those that fits ends, so no row is cut in half. A GIF's frames all end at
the lowest such cut among them, so every frame is the same size. `viewport` makes the window taller than its usual 800 pixels for a shot
that needs more of the page.

To change an image, edit its shot and run `make screenshots SHOTS=<name>`.
To add one, add a shot, and if it needs a state the demo lacks, add it to
`seed` in `generate.py` or to `shop.sql`, keeping every value invented.
Then look at the image as a reader would. Does it show the point the
paragraph beside it makes? Does any label or outline cover something the
reader needs? If so, change the state, the crop, the form or a mark's
`side`, and run it again.
