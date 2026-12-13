# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Every screenshot the documentation shows, as data.

Each shot names the state to drive the web view to (``steps``), the part of
the page to keep (``crop``), and its annotations (``marks``). A shot with
``frames`` is an animated GIF: each frame runs its steps, then holds for its
``hold`` in milliseconds. Positions are never pixels: each mark names the
element it points at with a Playwright selector, and the side its label
sits on, so a layout change only needs a selector updated and the command
run again (docs/project/screenshots.md).

Steps:

- ``("open", HASH)`` loads the page at that hash, such as ``tab=sizes``;
- ``("click", SELECTOR)``, ``("fill", SELECTOR, TEXT)``,
  ``("type", SELECTOR, TEXT)`` (key by key), ``("press", SELECTOR, KEY)``;
- ``("wait", SELECTOR)``, until it shows, and ``("gone", SELECTOR)``,
  until it doesn't.

A mark is a dictionary: ``box``, the selector of what it outlines; ``label``,
its text, if any; ``side``, where the label sits: ``left``, ``right``,
``top`` or ``bottom`` of the box; and ``gutter``, true to put the label in a
margin added outside the screenshot, so it can never cover the page. The
typed dictionaries below list every key.
"""

from typing import Required, TypedDict

Step = tuple[str, ...]


class Mark(TypedDict, total=False):
    """An outline around an element, and perhaps a label beside it."""

    box: Required[str]
    label: str
    side: str
    gutter: bool
    span: str
    """Another element the outline stretches to cover."""
    pad: int
    """Room between the element and its outline, in pixels; 4 unless given."""


class Frame(TypedDict, total=False):
    """One picture of an animated shot."""

    steps: Required[list[Step]]
    hold: Required[int]
    marks: list[Mark]


class Shot(TypedDict, total=False):
    """One image the documentation shows."""

    name: Required[str]
    steps: Required[list[Step]]
    crop: Required[list[str]]
    """The elements the image keeps: the smallest box that holds them all."""
    height: int
    """The most of the crop to keep, from its top, in pixels."""
    rows: str
    """Elements a ``height`` cut keeps whole: the cut ends where the last one that fits ends."""
    viewport: int
    """The browser window's height for this shot, when 800 isn't enough."""
    marks: list[Mark]
    frames: list[Frame]


CUSTOMERS = "shop.public.customers"
NOTES = f"{CUSTOMERS}.notes"
EMAIL = f"{CUSTOMERS}.email"
EVENTS = "shop.public.events"
VENDORS = "shop.public.vendors"

ROW = ".pane.list .row"
DETAIL = ".pane.detail"
REASON = f"{DETAIL} textarea[placeholder='Optional']"


def row(name: str) -> str:
    """The tree row whose name is exactly ``name``."""
    return f"{ROW}:has(button.name:text-is('{name}'))"


def field(label: str) -> str:
    """The input of the form field with this label."""
    return f".field:has(label:text-is('{label}')) :is(input, textarea)"


def cell(label: str) -> str:
    """The handling grid's cell for a method."""
    return f".methods button:has(b:text-is('{label}'))"


SHOTS: list[Shot] = [
    {
        "name": "regions.png",
        "steps": [
            ("open", f"s={NOTES}"),
            ("wait", ".card.ai"),
        ],
        "crop": ["body"],
        "marks": [
            {"box": "header .top", "label": "1 Header", "side": "top", "gutter": True},
            {"box": "#tabs", "label": "2 Tabs", "side": "left", "gutter": True},
            {"box": ".toolbar", "label": "3 Toolbar", "side": "left", "gutter": True},
            {"box": ".pane.list", "label": "4 Tree", "side": "left", "gutter": True},
            {
                "box": f"{row('vendors')} .acts",
                "label": "5 Row buttons",
                "side": "bottom",
                "gutter": True,
            },
            {"box": DETAIL, "label": "6 Detail pane", "side": "bottom", "gutter": True},
            {"box": ".card.ai", "label": "7 Assistant", "side": "right", "gutter": True},
            {
                "box": "#open-changes",
                "label": "8 Changes, opens the drawer",
                "side": "top",
                "gutter": True,
            },
        ],
    },
    {
        "name": "schema-filters.png",
        "steps": [
            ("open", "q=customers.*&show=unresolved,proposed,question,unreviewed"),
            ("wait", row("notes")),
        ],
        "crop": [".toolbar", ".pane.list"],
        "height": 420,
        "rows": ROW,
        "marks": [
            {"box": ".toolbar .search", "label": "Name filter", "side": "left", "gutter": True},
            {
                "box": ".toolbar .chip.st-question",
                "label": "Status toggles",
                "side": "top",
                "gutter": True,
                "span": ".toolbar .chip.st-unreviewed",
            },
        ],
    },
    {
        "name": "table-patterns.png",
        "steps": [
            ("open", "tab=patterns"),
            ("wait", "#content input"),
            ("type", "#glob", "tmp_*"),
            ("wait", ".matches li"),
        ],
        "crop": [".twocol > div:first-child"],
        "marks": [
            {"box": ".matches", "label": "What it would match", "side": "right", "gutter": True}
        ],
    },
    {
        "name": "code-tab.png",
        "steps": [("open", "tab=code"), ("wait", "text=shop-web")],
        "crop": ["#content"],
        "height": 250,
        "marks": [],
    },
    {
        "name": "column-detail.png",
        "steps": [
            ("open", f"s={EMAIL}"),
            ("click", f"{DETAIL} button:has-text('Change')"),
            ("wait", ".methods"),
        ],
        "viewport": 1000,
        "crop": [DETAIL],
        "height": 900,
        "marks": [
            {"box": f"{DETAIL} .facts", "label": "Facts", "side": "right"},
            {
                "box": f"{DETAIL} .card[aria-label=Handling]",
                "label": "Handling",
                "side": "left",
                "gutter": True,
            },
            {"box": ".card.ai", "label": "Assistant", "side": "right", "gutter": True},
        ],
    },
    {
        "name": "column-change.gif",
        "steps": [("open", f"s={NOTES}"), ("wait", ".card.ai")],
        "viewport": 1200,
        "crop": [f"{DETAIL} .card[aria-label=Handling]"],
        "frames": [
            {"steps": [], "hold": 1400, "marks": [{"box": cell("Scrub"), "pad": 14}]},
            {
                "steps": [("click", cell("Scrub"))],
                "hold": 1400,
                "marks": [{"box": "fieldset:has(legend:text-is('Find'))"}],
            },
            {
                "steps": [("click", "label:has-text('person') input")],
                "hold": 1400,
                "marks": [{"box": "label:has-text('person')"}],
            },
            {
                "steps": [("type", REASON, "It names people.")],
                "hold": 2800,
                "marks": [{"box": REASON}],
            },
        ],
    },
    {
        "name": "column-public-data.png",
        "steps": [
            ("open", f"s={VENDORS}.contact_phone"),
            ("click", f"{DETAIL} button:has-text('Change')"),
            ("click", cell("Public data")),
            (
                "type",
                field("Reason (required)"),
                "Office numbers of the businesses we list, shown on every product page.",
            ),
        ],
        "viewport": 1000,
        "crop": [DETAIL],
        "height": 860,
        "marks": [
            {"box": cell("Public data"), "label": "Chosen", "side": "right"},
            {
                "box": field("Reason (required)"),
                "label": "Why it is public",
                "side": "right",
            },
        ],
    },
    {
        "name": "column-kept.png",
        "steps": [
            ("open", f"s={EVENTS}.payload:$.action"),
            ("wait", f"{DETAIL} button:has-text('Confirm')"),
        ],
        "crop": [f"{DETAIL} .card:has(h3:text-is('Handling'))"],
        "marks": [
            {
                "box": f"{DETAIL} .current",
                "label": "What a build does now",
                "side": "right",
                "gutter": True,
            },
            {
                "box": f"{DETAIL} button:has-text('Confirm')",
                "label": "Make it your decision",
                "side": "bottom",
                "gutter": True,
            },
        ],
    },
    {
        "name": "changes-undo.gif",
        "steps": [("open", ""), ("click", "#open-changes"), ("wait", "#changes .change")],
        "crop": ["#changes"],
        "height": 470,
        "frames": [
            {
                "steps": [],
                "hold": 1500,
                "marks": [{"box": "#changes .change >> nth=0 >> button", "side": "left"}],
            },
            {
                "steps": [
                    ("click", "#changes .change >> nth=0 >> button"),
                    ("wait", "#changes .change.undone"),
                ],
                "hold": 4500,
                "marks": [
                    {"box": "#changes .change.undone"},
                    {"box": "#changes .change >> nth=1 >> button"},
                ],
            },
        ],
    },
    {
        "name": "assistant-synthetic-values.png",
        "steps": [
            ("open", f"s={NOTES}"),
            ("click", ".card.ai button:has-text('Show synthetic values')"),
            ("wait", ".card.ai .answer:not(.running)"),
        ],
        "viewport": 1200,
        "crop": [".card.ai"],
        "marks": [],
    },
    {
        "name": "assistant-try-on-sample.png",
        "steps": [
            ("open", f"s={NOTES}"),
            ("click", cell("Scrub")),
            ("click", "button:has-text('Try on sample')"),
            ("wait", ".card.ai .answer:not(.running)"),
        ],
        "viewport": 1200,
        "crop": [f"{DETAIL} .card[aria-label=Handling]", ".card.ai"],
        "marks": [
            {
                "box": "fieldset:has(legend:text-is('Find'))",
                "label": "Kinds to find",
                "side": "right",
            },
            {
                "box": ".card.ai .answer",
                "label": "What the trial did",
                "side": "right",
                "gutter": True,
            },
        ],
    },
    {
        "name": "preview-synthetic.png",
        "steps": [
            ("open", f"s={CUSTOMERS}"),
            ("click", ".card.pv button:has-text('Sample rows')"),
            ("wait", ".pvgrid td"),
            ("click", ".seg button:has-text('With proposals accepted')"),
            ("wait", ".pvgrid .hm.prop"),
            ("click", ".card.pv button[aria-label='Full width']"),
        ],
        "crop": [".card.pv"],
        "marks": [],
    },
    {
        "name": "preview-inspector.png",
        "steps": [
            ("open", f"s={EVENTS}"),
            ("click", ".card.pv button:has-text('Sample rows')"),
            ("wait", ".pvgrid td"),
            ("click", ".seg button:has-text('With proposals accepted')"),
            ("wait", ".pvgrid td"),
            ("click", ".card.pv button[aria-label='Full width']"),
            ("click", ".pvgrid tbody tr >> nth=0 >> td:has(.jchip)"),
            ("wait", ".inspector"),
        ],
        "crop": [".card.pv"],
        "marks": [],
    },
    {
        "name": "preview-real-consent.gif",
        "steps": [
            ("open", f"s={CUSTOMERS}"),
            ("click", ".card.pv button:has-text('Sample rows')"),
            ("wait", ".pvgrid td"),
        ],
        "crop": ["#content"],
        "height": 600,
        "rows": ".card.pv",
        "frames": [
            {"steps": [], "hold": 1500, "marks": [{"box": ".seg button.real"}]},
            {
                "steps": [("click", ".seg button.real"), ("wait", "#modal .modal")],
                "hold": 3500,
                "marks": [{"box": "#modal button:has-text('I understand')"}],
            },
            {
                "steps": [
                    ("click", "#modal button:has-text('I understand')"),
                    ("wait", ".realbar"),
                ],
                "hold": 3000,
            },
        ],
    },
    {
        "name": "column-why.png",
        "steps": [
            ("open", f"s={NOTES}"),
            ("click", ".card.ai button:has-text('Propose a handling')"),
            ("wait", f"{DETAIL} .why"),
        ],
        "crop": [f"{DETAIL} .card:has(h3:text-is('Handling'))"],
        "marks": [
            {
                "box": f"{DETAIL} .why",
                "label": "The judge's reason",
                "side": "right",
                "gutter": True,
            }
        ],
    },
    {
        "name": "column-history.png",
        "steps": [
            ("open", f"s={EMAIL}"),
            ("click", f"{DETAIL} summary:has-text('All decisions')"),
            ("click", f"{DETAIL} summary:has-text('History')"),
            ("wait", f"{DETAIL} .trail li"),
        ],
        "viewport": 1400,
        "crop": [
            f"{DETAIL} details:has(summary:has-text('All decisions'))",
            f"{DETAIL} details:has(summary:has-text('History'))",
        ],
        "marks": [
            {
                "box": f"{DETAIL} .trail",
                "label": "History in words",
                "side": "right",
                "gutter": True,
            },
        ],
    },
    {
        "name": "sizes-tab.png",
        "steps": [
            ("open", "tab=sizes"),
            ("click", "tr:has(b:text-is('7d')) button[aria-label='Edit']"),
            ("click", "button:has-text('Estimate this size')"),
            ("wait", ".card.ai .answer:not(.running)"),
        ],
        "crop": ["#content"],
        "height": 650,
        "marks": [
            {"box": "tr.sel", "label": "Picked", "side": "left", "gutter": True},
            {"box": ".card.ai .answer", "label": "The estimate", "side": "right", "gutter": True},
        ],
    },
    {
        "name": "sources-tab.png",
        "steps": [("open", "tab=sources"), ("wait", "text=SHOP_DSN")],
        "crop": ["#content"],
        "height": 170,
        "marks": [],
    },
    {
        "name": "hooks-tab.png",
        "steps": [("open", "tab=hooks"), ("wait", "text=tidy events")],
        "crop": ["#content"],
        "height": 290,
        "marks": [
            {"box": "#content .pill.danger", "label": "Check result", "side": "top"},
            {
                "box": "#content :text('could be a rule') >> nth=1 >> xpath=..",
                "label": "Proposed rule",
                "side": "left",
                "gutter": True,
            },
        ],
    },
]
