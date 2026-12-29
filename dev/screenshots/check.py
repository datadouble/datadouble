# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Open every part of the refine session's web view in a browser, and fail on any trouble.

It uses the same demo session as the screenshots (``generate.py``). Trouble
is an error on the page, a file that doesn't load, or anything the session's
Content-Security-Policy blocks: Ant Design writes styles as it runs, and
docs/refine-ui.md#csp says how the build keeps them within the policy. The
walk also makes a few decisions, since dialogs, menus and messages are what
an upgrade is most likely to break. Run it with ``make test-page``.
"""

import sys
from http import HTTPStatus

from generate import ROOT, Session, act, demo, signed_in
from playwright.sync_api import Error as BrowserError
from playwright.sync_api import Page, Response, expect
from shots import Step

CUSTOMERS = "shop.public.customers"
EVENTS = "shop.public.events"

FAILED = ROOT / ".reports" / "page.png"
"""Where the page is pictured when a step fails: the last one to fail wins."""

WATCH = """
window.blocked = [];
document.addEventListener("securitypolicyviolation", (event) => {
  window.blocked.push(`${event.effectiveDirective} blocked ${event.blockedURI}`);
});
"""


def button(name: str) -> str:
    """A button by its exact words."""
    return f'role=button[name="{name}"]'


WALK: list[tuple[str, list[Step]]] = [
    ("the table's columns", [("open", f"s={CUSTOMERS}"), ("wait", "text=created_at")]),
    (
        "a suggestion accepted from the panel, and undone from its message",
        [
            ("open", f"s={CUSTOMERS}.id&panel=review"),
            ("click", f".card.focus >> {button('Accept')}"),
            ("wait", ".toast:has-text('accepted')"),
            ("click", f".toast >> {button('Undo')}"),
            ("wait", ".toast:has-text('Undone')"),
        ],
    ),
    (
        "a column's settings, tried on the sample and saved",
        [
            ("open", f"s={CUSTOMERS}.notes&panel=settings"),
            ("click", ".option:has-text('Clean text') input"),
            ("click", button("Try on sample")),
            ("wait", "text=sampled values"),
            ("click", button("Save")),
            ("wait", ".toast:has-text('Clean text')"),
        ],
    ),
    (
        "the menu of what a column holds in the copy",
        [
            ("open", f"s={CUSTOMERS}"),
            ("click", "td button:has-text('Fake')"),
            ("wait", ".ant-dropdown-menu-item"),
        ],
    ),
    (
        "a table's settings",
        [("open", "s=shop.public.vendors&panel=settings"), ("wait", "text=Don't copy")],
    ),
    (
        "history and questions",
        [
            ("open", f"s={CUSTOMERS}.email&panel=history"),
            ("wait", ".trail"),
            ("open", "s=shop.public.reviews&panel=questions"),
            ("wait", ".panel-head"),
        ],
    ),
    (
        "sampled rows, a JSON value, and the question before real values",
        [
            ("open", f"s={EVENTS}&tab=preview"),
            ("click", button("Sample rows")),
            ("click", ".grid.preview td .tag"),
            ("wait", ".inspector"),
            ("click", ".ant-segmented-item:has-text('Real')"),
            ("wait", ".ant-modal:has-text('Show real values?')"),
            ("click", button("Keep synthetic")),
            ("gone", ".ant-modal"),
        ],
    ),
    ("references", [("open", "s=shop.public.orders&tab=connections"), ("wait", "svg")]),
    (
        "sizes, and one size's settings",
        [("open", "area=sizes"), ("click", button("Change")), ("wait", "text=Size settings")],
    ),
    ("patterns", [("open", "area=patterns"), ("wait", ".area")]),
    ("sources", [("open", "area=sources"), ("wait", "text=SHOP_DSN")]),
    ("code", [("open", "area=code"), ("wait", "text=shop-web")]),
    ("hooks", [("open", "area=hooks"), ("wait", "text=tidy events")]),
    ("access", [("open", "area=access"), ("wait", "text=Budgets")]),
    ("changes", [("open", "area=changes"), ("wait", button("Undo"))]),
]


def walk(page: Page, base: str) -> list[str]:
    """Go through every part of the page; return what went wrong, each with where."""
    wrong: list[str] = []
    where = "signing in"

    def note(what: str) -> None:
        wrong.append(f"{where}: {what}")

    def answered(response: Response) -> None:
        if not response.ok and response.status != HTTPStatus.NOT_MODIFIED:
            note(f"{response.request.method} {response.url.split('?')[0]} gave {response.status}")

    page.set_default_timeout(15_000)
    page.add_init_script(WATCH)
    page.on("pageerror", lambda error: note(f"error on the page: {error}"))
    page.on("response", answered)
    for where, steps in WALK:  # `note` reads `where`
        print(f"check: {where}", flush=True)
        try:
            for step in steps:
                act(page, step, base)
        except BrowserError as error:
            note(str(error).splitlines()[-1].strip())
            page.screenshot(path=FAILED)
        for blocked in page.evaluate("window.blocked.splice(0)"):
            note(blocked)
    # The page has to be the built one with its styles, not only free of errors.
    expect(page.locator(".shell")).to_have_css("display", "flex")
    return wrong


def edited_by_two(page: Page, session: Session) -> str | None:
    """Decide a column while its settings are open: a save has to stop until the person knows."""
    key = f"{CUSTOMERS}.phone"
    act(page, ("open", f"s={key}&panel=settings"), session.url)
    act(page, ("click", ".option:has-text('Clean text') input"), session.url)
    choice = {"channel": "handling", "method": "null", "rule": {"null": {}}}
    session.call(
        "POST",
        "/changes",
        {"subject": key, "choice": choice, "if_version": session.version(key)},
    )
    page.locator("text=This changed while you were editing it").wait_for()
    page.locator(button("Save")).click()
    page.wait_for_timeout(500)
    live = session.current(key)
    if live != "null":
        return f"a save replaced a decision nobody had seen: it is now {live}"
    page.locator(button("Keep my choices")).click()
    page.locator(button("Save")).click()
    page.locator(".toast:has-text('Clean text')").wait_for()
    live = session.current(key)
    return None if live == "scrub" else f"the save didn't go through: it is still {live}"


def main() -> None:
    """Walk the page on the demo session, and exit 1 if anything went wrong."""
    with demo() as session, signed_in(session) as page:
        wrong = walk(page, session.url)
        print("check: a column two people edit at once", flush=True)
        found = edited_by_two(page, session)
        if found is not None:
            wrong.append(found)
    for each in wrong:
        print(f"check: {each}")
    sys.exit(1 if wrong else 0)


if __name__ == "__main__":
    main()
