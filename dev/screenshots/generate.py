# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Generate the documentation's screenshots of the refine session's web view.

It starts a PostgreSQL container with the invented shop in ``shop.sql``, a
stand-in judge model (``model.py``), runs ``datadouble survey`` on the shop,
adds what people and an agent would have done since (``seed``), serves a
refine session on the survey, and drives the web view with Playwright to
each state ``shots.py`` names. Run it with ``make screenshots``; see
docs/project/screenshots.md.
"""

import argparse
import contextlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path

import model
import shots
from PIL import Image, ImageDraw, ImageFont
from playwright.sync_api import Page, sync_playwright

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
IMAGE = "postgres:18-trixie@sha256:e3d24f6906d0760bf4da0dae872415391ededefad23fd471c47dc53b0ddf3c42"
OWNER = "ana"
WIDTH = 1440
HEIGHT = 900
CODE_HOME = Path("/tmp/datadouble-demo")
"""Where the demo's code base is, a short path the Code area shows; emptied before and after."""

SPEC = """\
name: shop
sources:
  app:
    engine: postgres
    connection:
      dsn:
        env: SHOP_DSN
survey:
  model: demo-judge
hooks:
  after_transform:
    - name: tidy events
      sql: |
        UPDATE events SET user_agent = 'ExampleBrowser/1.0';
        UPDATE events SET ip_address = '0.0.0.0';
      rewrites: [shop.public.events.user_agent]
"""

CODE = {
    "app/store.py": '''\
"""The shop's queries."""

CUSTOMER = "SELECT id, name, email FROM customers WHERE id = %s"
ORDERS = """
    SELECT o.id, o.status, o.created_at, i.quantity
    FROM orders o JOIN order_items i ON i.order_id = o.id
    WHERE o.customer_id = %s
"""
CATALOG = """
    SELECT p.name, p.description, c.name
    FROM products p JOIN categories c ON c.id = p.category_id
"""
REVIEW = "INSERT INTO reviews (product_id, customer_id, body) VALUES (%s, %s, %s)"
''',
    "jobs/import.sql": """\
INSERT INTO orders (id, customer_id, status, created_at)
SELECT line, line, 'placed', now() FROM tmp_import_0412;
""",
}

# Colors of annotations: one strong accent, with white behind label text.
ACCENT = (217, 70, 239)
LABEL_TEXT = (255, 255, 255)
PAD = 4
GUTTER = 14


# Services


def run(
    *command: str,
    cwd: Path | None = None,
    env: Mapping[str, str] | None = None,
    stdin: str | None = None,
) -> str:
    """Run a command and return its output; stop with its output if it fails."""
    done = subprocess.run(
        command, check=False, capture_output=True, text=True, cwd=cwd, env=env, input=stdin
    )
    if done.returncode != 0:
        sys.exit(f"{' '.join(command[:3])}... failed:\n{done.stdout}\n{done.stderr}")
    return done.stdout


@contextlib.contextmanager
def database() -> Iterator[str]:
    """A throwaway PostgreSQL server holding the shop; yields its DSN."""
    name = f"datadouble-screenshots-{os.getpid()}"
    run(
        "docker",
        "run",
        "-d",
        "--rm",
        "--name",
        name,
        "-e",
        "POSTGRES_PASSWORD=demo",
        "-e",
        "POSTGRES_DB=shop",
        "-p",
        "127.0.0.1::5432",
        IMAGE,
    )
    try:
        for _ in range(60):
            ready = subprocess.run(
                ["docker", "exec", name, "pg_isready", "-U", "postgres", "-h", "127.0.0.1"],
                check=False,
                capture_output=True,
            )
            if ready.returncode == 0:
                break
            time.sleep(1)
        run(
            "docker",
            "exec",
            "-i",
            name,
            "psql",
            "-q",
            "-U",
            "postgres",
            "-d",
            "shop",
            "-v",
            "ON_ERROR_STOP=1",
            stdin=(HERE / "shop.sql").read_text(),
        )
        port = run("docker", "port", name, "5432").splitlines()[0].rsplit(":", 1)[1]
        yield f"postgresql://postgres:demo@127.0.0.1:{port}/shop"
    finally:
        subprocess.run(["docker", "rm", "-f", name], check=False, capture_output=True)


def code_base(path: Path) -> None:
    """A small git repository of the shop's application, committed at a fixed time."""
    for name, text in CODE.items():
        (path / name).parent.mkdir(parents=True, exist_ok=True)
        (path / name).write_text(text)
    when = "2026-01-01T00:00:00+00:00"
    env = {**os.environ, "GIT_AUTHOR_DATE": when, "GIT_COMMITTER_DATE": when}
    git = ("git", "-C", str(path), "-c", "user.name=Demo", "-c", "user.email=demo@example.com")
    run(*git, "init", "-q", "-b", "main")
    run(*git, "add", ".")
    run(*git, "commit", "-q", "-m", "The shop's queries", env=env)


@dataclass
class Session:
    """A refine session the generator started, and how to reach it."""

    url: str
    token: str

    def call(
        self, method: str, path: str, body: object = None, token: str | None = None
    ) -> dict[str, object]:
        """The session's JSON answer to one API request."""
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(  # the session listens on loopback
            f"{self.url}{path}",
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {token or self.token}",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(request) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as error:
            sys.exit(f"{method} {path} failed: {error.code} {error.read().decode()}")

    def version(self, key: str) -> int:
        """A subject's version, for ``if_version``."""
        return int(str(self.call("GET", f"/subjects/{key}")["version"]))

    def current(self, key: str) -> str | None:
        """The method of a column's handling now, or None when nobody decided it."""
        for decision in self.call("GET", f"/subjects/{key}")["decisions"]:
            if decision["status"] == "accepted" and decision["channel"] == "handling":
                return decision["choice"]["method"]
        return None


@contextlib.contextmanager
def session(work: Path, env: Mapping[str, str]) -> Iterator[Session]:
    """``datadouble refine serve`` on the survey, with real preview allowed."""
    process = subprocess.Popen(
        [
            datadouble(),
            "refine",
            "serve",
            "--state",
            str(work / "surveys/shop"),
            "--spec",
            str(work / "specs/shop-all.yml"),
            "--listen",
            "127.0.0.1:0",
            "--allow-real-preview",
            "--owner",
            OWNER,
        ],
        cwd=work,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    try:
        for line in process.stdout or ():
            found = re.search(r"(http://[^/ ]+)/\?token=(\S+)", line)
            if found:
                threading.Thread(target=process.stdout.read, daemon=True).start()
                yield Session(found[1], found[2])
                break
        else:
            sys.exit("the refine session stopped before it printed its owner URL")
    finally:
        process.terminate()
        process.wait(timeout=30)


def datadouble() -> str:
    """The ``datadouble`` command of the environment this script runs in."""
    return str(Path(sys.executable).parent / "datadouble")


# What happened since the survey


def seed(s: Session, code: str) -> None:
    """Add a code base, an agent's proposals, and some changes by the owner."""
    s.call(
        "POST",
        "/code",
        {
            "name": "shop-web",
            "location": code,
            "paths": ["app/", "jobs/"],
            "if_version": 0,
            "reasoning": "the shop's web application and its import job",
        },
    )
    agent = s.call("POST", "/tokens", {"holder": "helper", "kind": "agent", "model": model.MODEL})[
        "token"
    ]
    agent = str(agent)
    proposals = [
        (
            "shop.public.customers",
            {"channel": "disposition", "disposition": "keep"},
            "the application reads customers on every page",
        ),
        (
            "shop.public.customers.id",
            {"channel": "handling", "method": "keep_real"},
            "a surrogate key that identifies no one outside the database",
        ),
        (
            "shop.public.customers.created_at",
            {"channel": "handling", "method": "keep_real"},
            "sign-up dates, which the customers-30d size selects rows by",
        ),
        (
            "shop.public.vendors",
            {"channel": "disposition", "disposition": "keep"},
            "product pages show each vendor",
        ),
        (
            "shop.public.events.payload:$.user.email",
            {"channel": "handling", "method": "fake", "rule": {"faker": "email", "unique": False}},
            "the PII scan finds an email address in every payload, under $.user.email",
        ),
    ]
    for key, choice, why in proposals:
        s.call(
            "POST",
            "/decisions",
            {"subject": key, "choice": choice, "reasoning": why, "if_version": s.version(key)},
            token=agent,
        )
    changes = [
        ("shop.public.events", {"channel": "disposition", "disposition": "keep"}),
        ("shop.public.categories", {"channel": "disposition", "disposition": "keep"}),
        ("shop.public.products", {"channel": "disposition", "disposition": "keep"}),
        ("shop.public.products.name", {"channel": "handling", "method": "keep_real"}),
        ("shop.public.products.description", {"channel": "handling", "method": "keep_real"}),
        (
            "shop.public.products.description",
            {"channel": "handling", "method": "null", "rule": {"null": {}}},
        ),
    ]
    for key, choice in changes:
        s.call("POST", "/changes", {"subject": key, "choice": choice, "if_version": s.version(key)})


# Shooting


def act(page: Page, step: tuple[str, ...], base: str) -> None:
    """Run one step of a shot on the page."""
    match step:
        case ("open", where):
            page.goto("about:blank")
            page.goto(f"{base}/#{where}")
            page.wait_for_selector(".shell")
        case ("click", selector):
            page.locator(selector).first.click()
        case ("fill", selector, text):
            page.locator(selector).first.fill(text)
        case ("type", selector, text):
            page.locator(selector).first.press_sequentially(text, delay=40)
        case ("press", selector, key):
            page.locator(selector).first.press(key)
        case ("wait", selector):
            page.locator(selector).first.wait_for()
        case ("gone", selector):
            page.locator(selector).first.wait_for(state="hidden")
        case _:
            sys.exit(f"unknown step {step}")
    page.wait_for_timeout(150)


Box = tuple[float, float, float, float]


def box_of(page: Page, selector: str) -> Box:
    """An element's box on the page, as left, top, right, bottom."""
    found = page.locator(selector).first.bounding_box()
    if found is None:
        sys.exit(f"nothing on the page matches {selector!r}")
    return (found["x"], found["y"], found["x"] + found["width"], found["y"] + found["height"])


def boxes_of(page: Page, selector: str) -> list[Box]:
    """The boxes of every element on the page that matches, as left, top, right, bottom."""
    found = [each.bounding_box() for each in page.locator(selector).all()]
    return [(b["x"], b["y"], b["x"] + b["width"], b["y"] + b["height"]) for b in found if b]


def union(boxes: list[Box]) -> Box:
    """The smallest box holding all of them."""
    return (
        min(b[0] for b in boxes),
        min(b[1] for b in boxes),
        max(b[2] for b in boxes),
        max(b[3] for b in boxes),
    )


def font(size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    """A sans-serif font for labels."""
    for name in ("DejaVuSans-Bold.ttf", "Arial Bold.ttf", "Helvetica.ttc"):
        with contextlib.suppress(OSError):
            return ImageFont.truetype(name, size)
    return ImageFont.load_default(size)


LABEL_FONT = font(15)


@dataclass
class Placed:
    """A mark measured on the page: its box, and its label's text and side."""

    box: Box
    label: str | None
    side: str
    gutter: bool


def measure(page: Page, marks: list[shots.Mark]) -> list[Placed]:
    """Each mark's box on the page; a ``span`` mark covers its box through another's."""
    placed = []
    for mark in marks:
        box = box_of(page, mark["box"])
        if "span" in mark:
            box = union([box, box_of(page, mark["span"])])
        pad = mark.get("pad", PAD)
        box = (box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad)
        placed.append(
            Placed(box, mark.get("label"), mark.get("side", "right"), bool(mark.get("gutter")))
        )
    return placed


def label_size(text: str) -> tuple[int, int]:
    """A label's width and height, with its padding."""
    left, top, right, bottom = LABEL_FONT.getbbox(text)
    return int(right - left) + 16, int(bottom - top) + 12


def margins(marks: list[Placed]) -> dict[str, int]:
    """How much room each side's gutter needs for the labels placed in it."""
    room = {"left": 0, "right": 0, "top": 0, "bottom": 0}
    for mark in marks:
        if mark.gutter and mark.label:
            width, height = label_size(mark.label)
            need = width if mark.side in {"left", "right"} else height
            room[mark.side] = max(room[mark.side], need + 2 * GUTTER)
    return room


def annotate(shot: Image.Image, crop: Box, marks: list[Placed]) -> Image.Image:
    """The cropped screenshot with gutters added, and each mark drawn on it."""
    room = margins(marks)
    left, top = crop[0], crop[1]
    canvas = Image.new(
        "RGB",
        (shot.width + room["left"] + room["right"], shot.height + room["top"] + room["bottom"]),
        "white",
    )
    canvas.paste(shot, (room["left"], room["top"]))
    draw = ImageDraw.Draw(canvas)
    for mark in marks:
        x0 = mark.box[0] - left + room["left"]
        y0 = mark.box[1] - top + room["top"]
        x1 = mark.box[2] - left + room["left"]
        y1 = mark.box[3] - top + room["top"]
        x0, y0 = max(x0, room["left"] + 1), max(y0, room["top"] + 1)
        x1 = min(x1, canvas.width - room["right"] - 2)
        y1 = min(y1, canvas.height - room["bottom"] - 2)
        draw.rounded_rectangle((x0, y0, x1, y1), radius=6, outline=ACCENT, width=3)
        if mark.label:
            label(draw, mark, (x0, y0, x1, y1), canvas.size, room)
    return canvas


def label(
    draw: ImageDraw.ImageDraw, mark: Placed, box: Box, size: tuple[int, int], room: dict[str, int]
) -> None:
    """A mark's label beside its box, or in the gutter, with a line to the box."""
    text = mark.label or ""
    width, height = label_size(text)
    x0, y0, x1, y1 = box
    middle_x, middle_y = (x0 + x1) / 2, (y0 + y1) / 2
    if mark.side == "left":
        lx = GUTTER if mark.gutter else x0 - width - 10
        ly, anchor = middle_y - height / 2, (x0, middle_y)
        end = (lx + width, middle_y)
    elif mark.side == "right":
        lx = size[0] - room["right"] + GUTTER if mark.gutter else x1 + 10
        ly, anchor = middle_y - height / 2, (x1, middle_y)
        end = (lx, middle_y)
    elif mark.side == "top":
        ly = GUTTER if mark.gutter else y0 - height - 10
        lx, anchor = min(max(middle_x - width / 2, 4), size[0] - width - 4), (middle_x, y0)
        end = (middle_x, ly + height)
    else:
        ly = size[1] - room["bottom"] + GUTTER if mark.gutter else y1 + 10
        lx, anchor = min(max(middle_x - width / 2, 4), size[0] - width - 4), (middle_x, y1)
        end = (middle_x, ly)
    draw.line((anchor, end), fill=ACCENT, width=3)
    draw.rounded_rectangle((lx, ly, lx + width, ly + height), radius=height / 2, fill=ACCENT)
    draw.text((lx + 8, ly + 5), text, font=LABEL_FONT, fill=LABEL_TEXT)


def cut(page: Page, shot: shots.Shot, *, snap: bool = True) -> Box:
    """The part of the page a shot keeps, as it is now; with ``snap``, ending on a whole row."""
    crop = union([box_of(page, selector) for selector in shot["crop"]])
    viewport = page.viewport_size or {"width": WIDTH, "height": HEIGHT}
    height = shot.get("height")
    bottom = min(crop[3] if height is None else crop[1] + height, viewport["height"])
    rows = shot.get("rows")
    if snap and height is not None and rows is not None:
        ends = [b[3] for b in boxes_of(page, rows) if crop[1] < b[3] <= bottom]
        bottom = max(ends, default=bottom)
    return (max(crop[0], 0), max(crop[1], 0), min(crop[2], viewport["width"]), bottom)


def grab(page: Page, clip: Box) -> Image.Image:
    """A screenshot of one part of the page."""
    raw = page.screenshot(
        clip={"x": clip[0], "y": clip[1], "width": clip[2] - clip[0], "height": clip[3] - clip[1]}
    )
    return Image.open(io.BytesIO(raw)).convert("RGB")


def frame(page: Page, shot: shots.Shot, marks: list[shots.Mark]) -> Image.Image:
    """One annotated picture of the page as it is now."""
    clip = cut(page, shot)
    return annotate(grab(page, clip), clip, measure(page, marks))


def take(page: Page, shot: shots.Shot, base: str, out: Path) -> None:
    """Drive the page to a shot's state and write its image.

    A GIF's frames all end at the same place: the lowest whole-row cut of any
    frame, so a frame whose rows end higher shows what is below them rather
    than a band of padding.
    """
    page.set_viewport_size({"width": WIDTH, "height": shot.get("viewport", HEIGHT)})
    for step in shot["steps"]:
        act(page, step, base)
    page.mouse.move(0, 0)
    if "frames" not in shot:
        frame(page, shot, shot.get("marks", [])).save(out / shot["name"], optimize=True)
        return
    taken: list[tuple[Image.Image, Box, float, list[Placed]]] = []
    holds: list[int] = []
    for each in shot["frames"]:
        for step in each["steps"]:
            act(page, step, base)
        page.mouse.move(0, 0)
        page.wait_for_timeout(300)
        full = cut(page, shot, snap=False)
        taken.append(
            (grab(page, full), full, cut(page, shot)[3], measure(page, each.get("marks", [])))
        )
        holds.append(each["hold"])
    bottom = max(snapped for _, _, snapped, _ in taken)
    pictures: list[Image.Image] = []
    for raw, full, _, measured in taken:
        clip = (full[0], full[1], full[2], min(bottom, full[3]))
        pictures.append(
            annotate(raw.crop((0, 0, raw.width, int(clip[3] - clip[1]))), clip, measured)
        )
    size = (max(p.width for p in pictures), max(p.height for p in pictures))
    padded = []
    for picture in pictures:
        blank = Image.new("RGB", size, "white")
        blank.paste(picture, (0, 0))
        padded.append(blank.quantize(colors=128, method=Image.Quantize.MEDIANCUT))
    padded[0].save(
        out / shot["name"],
        save_all=True,
        append_images=padded[1:],
        duration=holds,
        loop=0,
        optimize=True,
    )


@contextlib.contextmanager
def signed_in(s: Session) -> Iterator[Page]:
    """A browser page signed in as the owner.

    ``PLAYWRIGHT_SERVER`` names a Playwright server to use instead of a
    browser on this machine, for a machine that lacks a browser's libraries.
    """
    with sync_playwright() as playwright:
        server = os.environ.get("PLAYWRIGHT_SERVER")
        browser = playwright.chromium.connect(server) if server else playwright.chromium.launch()
        context = browser.new_context(
            viewport={"width": WIDTH, "height": HEIGHT}, color_scheme="light", device_scale_factor=1
        )
        page = context.new_page()
        page.goto(f"{s.url}/?token={s.token}")
        page.wait_for_selector(".shell")
        yield page
        browser.close()


def shoot(s: Session, out: Path, only: set[str]) -> None:
    """Every shot, or the ones named, on one page signed in as the owner."""
    with signed_in(s) as page:
        for shot in shots.SHOTS:
            if only and shot["name"] not in only:
                continue
            print(f"screenshots: {shot['name']}", flush=True)
            take(page, shot, s.url, out)


@contextlib.contextmanager
def demo() -> Iterator[Session]:
    """A refine session over a survey of the invented shop, with what happened since."""
    judge, url = model.serve()
    with tempfile.TemporaryDirectory(prefix="datadouble-screenshots-") as temp, database() as dsn:
        work = Path(temp)
        (work / "specs").mkdir()
        (work / "specs/shop.yml").write_text(SPEC)
        (work / "models.yml").write_text(
            f"- name: demo-judge\n  kind: openai\n  url: {url}\n  model: {model.MODEL}\n"
        )
        shutil.rmtree(CODE_HOME, ignore_errors=True)
        (CODE_HOME / "shop-web").mkdir(parents=True)
        code_base(CODE_HOME / "shop-web")
        # A clean environment, as the nightly run gives its own runner: datadouble refuses
        # to survey on a CI vendor's machine, to keep production data off it, and the only
        # source this reads is the invented shop in the container started above.
        env = {
            "HOME": os.environ["HOME"],
            "PATH": os.environ["PATH"],
            "SHOP_DSN": dsn,
            "DATADOUBLE_BOUNDARY": "inside",
            "DATADOUBLE_MODELS": str(work / "models.yml"),
        }
        print("screenshots: surveying the demo shop", flush=True)
        run(
            datadouble(),
            "survey",
            "--spec",
            "specs/shop.yml",
            "--state",
            "surveys/shop",
            "--pipeline",
            "shop",
            "--owner",
            OWNER,
            cwd=work,
            env=env,
        )
        with session(work, env) as s:
            seed(s, str(CODE_HOME / "shop-web"))
            yield s
    judge.shutdown()
    shutil.rmtree(CODE_HOME, ignore_errors=True)


def main() -> None:
    """Build the demo, serve it, and write the screenshots."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--out", type=Path, default=ROOT / "docs/assets/refine")
    parser.add_argument("names", nargs="*", help="only these shots, by file name")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    with demo() as s:
        shoot(s, args.out, set(args.names))


if __name__ == "__main__":
    main()
