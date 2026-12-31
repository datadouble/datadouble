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

- ``("open", HASH)`` loads the page at that hash, such as ``area=sizes``;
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
    around: int
    """How much of the page to keep on each side of the crop, in pixels."""
    rows: str
    """Elements a ``height`` cut keeps whole: the cut ends where the last one that fits ends."""
    viewport: int
    """The browser window's height for this shot, when 900 isn't enough."""
    marks: list[Mark]
    frames: list[Frame]


CUSTOMERS = "shop.public.customers"
NOTES = f"{CUSTOMERS}.notes"
EMAIL = f"{CUSTOMERS}.email"
EVENTS = "shop.public.events"
VENDORS = "shop.public.vendors"

PANEL = "aside.panel"
CARD = ".card.focus"
MODAL = ".ant-modal-container"
TOOLBAR = ".main .toolbar"
LARGEST = "section[aria-label='Largest tables']"
ALONG = f"{PANEL} [aria-label='Rows that come along']"
AGENTS = "details:has(summary:has-text('Let an agent do more'))"


def row(name: str) -> str:
    """The tree row whose name is exactly ``name``."""
    return f".tree-row:has(.label:text-is('{name}'))"


def button(name: str) -> str:
    """A button by its exact words."""
    return f'role=button[name="{name}"]'


def option(label: str) -> str:
    """The choice with this label in a side panel's settings."""
    return f"{PANEL} .option:has(.ant-radio-label:has-text('{label}'))"


def pick(label: str) -> Step:
    """Choose it."""
    return ("click", f"{option(label)} input")


CHANGE_RECENT = f"tr:has(td:text-is('customers-30d')) >> {button('Change')}"

SHOTS: list[Shot] = [
    {
        "name": "regions.png",
        "steps": [("open", f"s={NOTES}&panel=review"), ("wait", f"{CARD} .why")],
        "crop": [".shell"],
        "marks": [
            {"box": ".sidebar", "label": "1 Areas", "side": "left", "gutter": True},
            {"box": ".tree-pane", "label": "2 Tree", "side": "top", "gutter": True},
            {"box": ".table-head", "label": "3 Path and tabs", "side": "top", "gutter": True},
            {"box": ".grid", "label": "4 Rules", "side": "bottom", "gutter": True},
            {"box": PANEL, "label": "5 Side panel", "side": "top", "gutter": True},
            {"box": ".rail", "label": "6 Tools", "side": "right", "gutter": True},
            {"box": ".status-bar", "label": "7 Status bar", "side": "right", "gutter": True},
        ],
    },
    {
        "name": "tree-filters.png",
        "steps": [
            ("open", f"s={CUSTOMERS}&q=customers.*&show=review"),
            ("wait", row("notes")),
            ("click", ".tree-tools button[aria-label='Filters']"),
            ("wait", ".ant-popover"),
        ],
        "crop": [".tree-pane", ".ant-popover"],
        "height": 560,
        "marks": [],
    },
    {
        "name": "review-card.png",
        "steps": [("open", f"s={EMAIL}&panel=review"), ("wait", f"{CARD} .why")],
        "crop": [PANEL],
        "height": 470,
        "marks": [
            {"box": f"{CARD} .why", "label": "Why", "side": "left", "gutter": True},
        ],
    },
    {
        "name": "rules.png",
        "steps": [("open", f"s={CUSTOMERS}"), ("wait", ".grid tbody tr")],
        "crop": [".main .main"],
        "height": 420,
        "marks": [],
    },
    {
        "name": "table-settings.png",
        "steps": [
            ("open", f"s={VENDORS}&panel=settings"),
            pick("Public data"),
            ("type", f"{PANEL} .option-body input", "The businesses we list on the site"),
        ],
        "crop": [PANEL],
        "height": 560,
        "marks": [],
    },
    {
        "name": "connections.png",
        "steps": [("open", "s=shop.public.orders&tab=connections"), ("wait", "svg.diagram")],
        "crop": [".main .main"],
        "height": 420,
        "marks": [],
    },
    {
        "name": "table-patterns.png",
        "steps": [
            ("open", "area=patterns"),
            ("type", "input[placeholder='*_old']", "tmp_*"),
            ("wait", ".code:text-is('shop.public.tmp_import_0412')"),
        ],
        "crop": ["main.main"],
        "height": 620,
        "marks": [],
    },
    {
        "name": "column-settings.png",
        "steps": [("open", f"s={EMAIL}&panel=settings"), ("wait", option("Fake"))],
        "viewport": 1100,
        "crop": [PANEL, ".rail"],
        "marks": [],
    },
    {
        "name": "column-change.gif",
        "steps": [("open", f"s={NOTES}&panel=settings"), ("wait", option("Clean text"))],
        "viewport": 1100,
        "crop": [PANEL],
        "frames": [
            {"steps": [], "hold": 1400, "marks": [{"box": option("Clean text")}]},
            {
                "steps": [pick("Clean text")],
                "hold": 1400,
                "marks": [{"box": f"{PANEL} .option-body"}],
            },
            {
                "steps": [
                    ("click", button("Try on sample")),
                    ("wait", "text=sampled values"),
                ],
                "hold": 3500,
                "marks": [{"box": f"{PANEL} [aria-live=polite]"}],
            },
        ],
    },
    {
        "name": "column-public-data.png",
        "steps": [
            ("open", f"s={VENDORS}.contact_phone&panel=settings"),
            pick("Public data"),
            ("type", f"{PANEL} .option-body input", "Office numbers, shown on every product page"),
        ],
        "viewport": 1100,
        "crop": [PANEL],
        "marks": [
            {
                "box": f"{PANEL} .option-body",
                "label": "Why it is public",
                "side": "left",
                "gutter": True,
            },
        ],
    },
    {
        "name": "column-history.png",
        "steps": [
            ("open", f"s={EMAIL}&panel=history"),
            ("click", "text=Show scans and suggestions"),
            ("wait", ".trail li"),
        ],
        "crop": [PANEL],
        "marks": [],
    },
    {
        "name": "accept-all.png",
        "steps": [
            ("open", f"s={CUSTOMERS}&panel=review"),
            ("click", "text=Accept all in customers"),
            ("wait", f"{MODAL} [role=status]"),
        ],
        "crop": [MODAL],
        "marks": [],
    },
    {
        "name": "changes-undo.gif",
        "steps": [("open", "area=changes"), ("wait", button("Undo"))],
        "crop": ["main.main"],
        "height": 470,
        "frames": [
            {
                "steps": [],
                "hold": 1500,
                "marks": [{"box": f"tbody tr >> nth=0 >> {button('Undo')}"}],
            },
            {
                "steps": [
                    ("click", f"tbody tr >> nth=0 >> {button('Undo')}"),
                    ("wait", "td:text-is('Undone')"),
                ],
                "hold": 4500,
                "marks": [
                    {"box": "td:text-is('Undone')", "pad": 0},
                    {"box": f"tbody tr >> nth=1 >> {button('Undo')}"},
                ],
            },
        ],
    },
    {
        "name": "preview-synthetic.png",
        "steps": [
            ("open", f"s={CUSTOMERS}&tab=preview"),
            ("click", button("Sample rows")),
            ("wait", ".grid.preview td"),
            ("click", ".toolbar .ant-select"),
            ("click", ".ant-select-item:has-text('With suggestions accepted')"),
            ("wait", ".grid.preview :text('(suggested)')"),
            ("click", "button:has-text('Full width')"),
        ],
        "crop": [".main .main"],
        "height": 480,
        "marks": [],
    },
    {
        "name": "preview-inspector.png",
        "steps": [
            ("open", f"s={EVENTS}&tab=preview"),
            ("click", button("Sample rows")),
            ("wait", ".grid.preview td"),
            ("click", ".toolbar .ant-select"),
            ("click", ".ant-select-item:has-text('With suggestions accepted')"),
            ("wait", ".grid.preview :text('(suggested)')"),
            ("click", "button:has-text('Full width')"),
            ("click", ".grid.preview td .tag"),
            ("wait", ".inspector"),
        ],
        "crop": [".main .main"],
        "marks": [],
    },
    {
        "name": "preview-real-consent.gif",
        "steps": [
            ("open", f"s={CUSTOMERS}&tab=preview"),
            ("click", button("Sample rows")),
            ("wait", ".grid.preview td"),
        ],
        "crop": ["main.main"],
        "height": 560,
        "frames": [
            {
                "steps": [],
                "hold": 1500,
                "marks": [{"box": ".ant-segmented-item:has-text('Real')"}],
            },
            {
                "steps": [
                    ("click", ".ant-segmented-item:has-text('Real')"),
                    ("click", f"{MODAL} .ant-checkbox-input >> nth=0"),
                    ("click", f"{MODAL} .ant-checkbox-input >> nth=1"),
                ],
                "hold": 3500,
                "marks": [{"box": button("Show real values")}],
            },
            {
                "steps": [("click", button("Show real values")), ("wait", ".realbar")],
                "hold": 3000,
            },
        ],
    },
    {
        "name": "sizes.png",
        "steps": [
            ("open", "area=sizes"),
            ("click", CHANGE_RECENT),
            ("wait", f"{PANEL} [aria-label=Estimate]"),
        ],
        "viewport": 1100,
        "crop": ["main.main", PANEL],
        "height": 950,
        "marks": [],
    },
    {
        "name": "shorten-suggestion.png",
        "steps": [
            ("open", "s=shop.public.import_log.contents&panel=review"),
            ("wait", f"{CARD} .why"),
        ],
        "viewport": 1300,
        "crop": [CARD],
        "around": 12,
        "marks": [],
    },
    {
        "name": "largest-tables.png",
        "steps": [
            ("open", "area=sizes"),
            ("wait", f"{LARGEST} tbody tr"),
            ("click", f"{LARGEST} .ant-segmented-item:has-text('Compare sizes')"),
            ("wait", f"{LARGEST} th:text-is('all')"),
        ],
        "viewport": 1600,
        "crop": [LARGEST],
        "marks": [],
    },
    {
        "name": "size-references.png",
        "steps": [
            ("open", "area=sizes"),
            ("click", CHANGE_RECENT),
            ("wait", f"{ALONG} .ant-checkbox"),
        ],
        "viewport": 1900,
        "crop": [ALONG],
        "marks": [],
    },
    {
        "name": "agent-rows.png",
        "steps": [
            ("open", "area=access"),
            ("click", "summary:has-text('Let an agent do more')"),
            ("type", f"{AGENTS} .field:has-text('Agent') input", "helper"),
            ("click", f"{AGENTS} .field:has-text('Real rows') .ant-select"),
            ("click", ".ant-select-item >> nth=1"),
            ("click", f"{AGENTS} .ant-checkbox-input >> nth=1"),
            ("type", f"{AGENTS} .field:has-text('Within') input", "shop.public.vendors"),
        ],
        "viewport": 1900,
        "crop": [f"{AGENTS} .field >> nth=0", f"{AGENTS} >> {button('Allow it')}"],
        "around": 10,
        "marks": [],
    },
    {
        "name": "sources.png",
        "steps": [("open", "area=sources"), ("wait", "text=SHOP_DSN")],
        "crop": ["main.main"],
        "height": 230,
        "marks": [],
    },
    {
        "name": "hooks.png",
        "steps": [("open", "area=hooks"), ("wait", "text=tidy events")],
        "crop": ["main.main"],
        "height": 480,
        "marks": [],
    },
]
