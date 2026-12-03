# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Write, or check, the workflows the nightly hosted run drives.

The nightly run (.github/workflows/nightly.yml) runs the jobs `datadouble ci
init --system github-actions` writes for tests/nightly/nightly.yml, on a
self-hosted runner it starts for the night. GitHub runs only workflows in the
repository, so they are committed, adapted in three ways: they use this
checkout's action rather than a release's, they name no Datadouble version,
and they have no schedules, since the nightly run starts each one itself while
its runner is up. Naming no version keeps them current across commits and
releases: a checkout's version changes with every commit (decision 165).

    uv run python scripts/nightly.py write   # after changing the spec or ci init
    uv run python scripts/nightly.py check   # fails if the committed ones differ
"""

import json
import re
import shutil
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path, PurePosixPath

from datadouble import api
from datadouble.outcome import Outcome
from datadouble.spec import load_spec

ROOT = Path(__file__).resolve().parents[1]
SPEC = Path("tests/nightly/nightly.yml")
WORKFLOWS = Path(".github/workflows")
IMAGE = "datadouble:nightly"
RUNNER = "datadouble-nightly"
_USES = re.compile(r"uses: datadouble/datadouble/ci/github-actions@\S+")
_SCHEDULE = re.compile(r"  schedule:\n(    - cron: [^\n]+\n)+")
_VERSION = re.compile(r"\(Datadouble [^)]+\)")
_RELEASED = re.compile(r"^## \[(\d+\.\d+\.\d+)\] - \d{4}-\d{2}-\d{2}$", re.MULTILINE)


def latest_release(root: Path = ROOT) -> str:
    """The newest release in ``CHANGELOG.md``, for ``ci init`` to pin.

    :func:`adapt` replaces every pin with this checkout's action, and the jobs run
    this checkout's image, so no release's pieces are used; but a development
    version needs a real release named (decision 165).
    """
    found = _RELEASED.search((root / "CHANGELOG.md").read_text(encoding="utf-8"))
    if found is None:
        message = "CHANGELOG.md has no dated release section"
        raise RuntimeError(message)
    return found.group(1)


# zizmor suggests GitHub's `$/` self-repository syntax for a local action, a
# style note that actionlint does not accept yet, so the path form stays.
_LOCAL = "uses: ./ci/github-actions # zizmor: ignore[self-repository]"


_HEADER = "# Copyright (c) 2026- Tight Line LLC\n# SPDX-License-Identifier: MIT\n\n"


def adapt(workflow: str) -> str:
    """A generated workflow, using this checkout's action, with no version or schedule."""
    local = _VERSION.sub("(this checkout)", _USES.sub(_LOCAL, workflow), count=1)
    return _HEADER + _SCHEDULE.sub("", local)


def _work(spec: Path) -> str:
    """The build's work directory: beside the spec's store."""
    store = load_spec(spec).store[0]["filesystem"]["path"]
    return str(PurePosixPath(str(store)).parent / "work")


def generate(root: Path = ROOT) -> dict[str, str]:
    """The nightly workflows, by file name."""
    sides: tuple[dict[str, str | list[str]], ...] = (
        {"jobs": ["build", "promote", "prune"], "work": _work(root / SPEC)},
        {"jobs": ["fetch", "provision", "prune"]},
    )
    with tempfile.TemporaryDirectory(prefix="dd-nightly-") as scratch:
        repository = Path(scratch)
        shutil.copytree(root / SPEC.parent, repository / SPEC.parent)
        for side in sides:
            request = {
                "command": "ci.init",
                "system": "github-actions",
                "spec": str(repository / SPEC),
                "output": str(repository),
                "runner": RUNNER,
                "image": IMAGE,
                "release": latest_release(root),
                **side,
            }
            response = api.handle_json(json.dumps(request))
            if response.outcome is not Outcome.SUCCESS:
                message = f"ci init failed: {response.model_dump_json()}"
                raise RuntimeError(message)
        generated = sorted((repository / WORKFLOWS).glob("datadouble-nightly-*.yml"))
        return {path.name: adapt(path.read_text(encoding="utf-8")) for path in generated}


def differences(root: Path = ROOT) -> list[str]:
    """Workflows that are missing, stale or left over in ``root``."""
    expected = generate(root)
    committed = {
        path.name: path.read_text(encoding="utf-8")
        for path in (root / WORKFLOWS).glob("datadouble-nightly-*.yml")
    }
    names = sorted(set(expected) | set(committed))
    return [name for name in names if expected.get(name) != committed.get(name)]


def write(root: Path = ROOT) -> None:
    """Replace the committed nightly workflows with freshly generated ones."""
    for path in (root / WORKFLOWS).glob("datadouble-nightly-*.yml"):
        path.unlink()
    for name, text in generate(root).items():
        (root / WORKFLOWS / name).write_text(text, encoding="utf-8")


def main(argv: Sequence[str] | None = None) -> int:
    """``write`` or ``check``."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    if arguments == ["write"]:
        write()
        return 0
    if arguments == ["check"]:
        stale = differences()
        for name in stale:
            sys.stdout.write(f"{WORKFLOWS / name} differs from what scripts/nightly.py writes\n")
        return 1 if stale else 0
    sys.stderr.write(__doc__ or "")
    return 2


if __name__ == "__main__":
    sys.exit(main())
