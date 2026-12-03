# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""Cut a release in two steps.

``main`` only accepts pull requests, so a release is a pull request followed by
a tag:

    uv run scripts/make_tag.py prepare 0.1.0   # from an up-to-date main
    uv run scripts/make_tag.py tag 0.1.0       # after the release PR merges

The tag is the version (decision 165). Every package reads it from Git when it
is built, and the release workflow gives it to the image and the Helm chart, so
no package file changes. ``prepare`` refuses to run while ``[Unreleased]`` in
``CHANGELOG.md`` has no entries, runs ``make check``, moves the unreleased
entries into a dated section, sets the Claude Code plugin's version (Claude
Code reads the plugin from the repository, not from a release), and opens the
release pull request. ``tag`` checks the merged result and pushes the
``v<version>`` tag, which starts the release workflow.
"""

import json
import re
import subprocess
import sys
from collections.abc import Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Protocol

from pydantic import TypeAdapter

from datadouble.programs import run_program

_SEMVER = re.compile(r"^\d+\.\d+\.\d+$")
_UNRELEASED = "## [Unreleased]"
_PLUGIN = Path(".claude-plugin/plugin.json")
_OBJECT = TypeAdapter(dict[str, object])


class ReleaseError(Exception):
    """A release precondition that does not hold."""


class Runner(Protocol):
    """Runs a command and returns its standard output."""

    def __call__(self, *command: str) -> str:
        """Run ``command``; raise on a non-zero exit."""
        ...


def run(*command: str) -> str:
    """Run a command in the current directory and return its standard output."""
    done = run_program(command[0], command[1:])
    if done.status != 0:
        raise subprocess.CalledProcessError(done.status, command, done.stdout, done.stderr)
    return done.stdout


def validate_version(version: str) -> str:
    """Return ``version`` if it is ``MAJOR.MINOR.PATCH``."""
    if not _SEMVER.match(version):
        message = f"version must look like 1.2.3, not {version!r}"
        raise ReleaseError(message)
    return version


def _unreleased_block(changelog: str) -> tuple[int, int]:
    start = changelog.find(_UNRELEASED)
    if start < 0:
        message = f"CHANGELOG.md has no {_UNRELEASED} section"
        raise ReleaseError(message)
    body = start + len(_UNRELEASED)
    following = changelog.find("\n## [", body)
    return body, len(changelog) if following < 0 else following + 1


def unreleased_entries(changelog: str) -> list[str]:
    """The entry lines under ``[Unreleased]``, ignoring blank lines and headings."""
    body, end = _unreleased_block(changelog)
    return [
        line
        for line in changelog[body:end].splitlines()
        if line.strip() and not line.startswith("#")
    ]


def release_changelog(changelog: str, version: str, day: date) -> str:
    """Move the unreleased entries into a dated ``[version]`` section."""
    if not unreleased_entries(changelog):
        message = f"{_UNRELEASED} in CHANGELOG.md has no entries; nothing to release"
        raise ReleaseError(message)
    body, end = _unreleased_block(changelog)
    entries = changelog[body:end].strip("\n")
    section = f"\n\n## [{version}] - {day.isoformat()}\n\n{entries}\n"
    rest = changelog[end:]
    return changelog[:body] + section + ("\n" + rest if rest else "")


def has_release_section(changelog: str, version: str) -> bool:
    """Whether the changelog has a dated section for ``version``."""
    return (
        re.search(
            rf"^## \[{re.escape(version)}\] - \d{{4}}-\d{{2}}-\d{{2}}$", changelog, re.MULTILINE
        )
        is not None
    )


def set_plugin_version(root: Path, version: str) -> Path | None:
    """Set the Claude Code plugin's version, if there is a plugin; return its manifest."""
    plugin = root / _PLUGIN
    if not plugin.exists():
        return None
    manifest = _OBJECT.validate_json(plugin.read_text(encoding="utf-8"))
    manifest["version"] = version
    plugin.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return plugin


def plugin_version(root: Path) -> str | None:
    """The Claude Code plugin's version, if there is a plugin."""
    plugin = root / _PLUGIN
    if not plugin.exists():
        return None
    return str(_OBJECT.validate_json(plugin.read_text(encoding="utf-8")).get("version"))


def _require_clean_main(runner: Runner) -> None:
    branch = runner("git", "rev-parse", "--abbrev-ref", "HEAD").strip()
    if branch != "main":
        message = f"run this on main, not {branch!r}"
        raise ReleaseError(message)
    if runner("git", "status", "--porcelain").strip():
        message = "the working tree has uncommitted changes"
        raise ReleaseError(message)
    runner("git", "pull", "--ff-only")


def _require_new_tag(runner: Runner, tag: str) -> None:
    if runner("git", "tag", "--list", tag).strip():
        message = f"tag {tag} already exists"
        raise ReleaseError(message)


def prepare(version: str, root: Path, runner: Runner, day: date) -> str:
    """Open the release pull request for ``version``; return its URL."""
    tag = f"v{version}"
    _require_clean_main(runner)
    _require_new_tag(runner, tag)
    changelog_path = root / "CHANGELOG.md"
    changelog = release_changelog(changelog_path.read_text(encoding="utf-8"), version, day)
    runner("make", "check")
    branch = f"release/{tag}"
    runner("git", "switch", "--create", branch)
    changelog_path.write_text(changelog, encoding="utf-8")
    runner("git", "add", str(changelog_path))
    plugin = set_plugin_version(root, version)
    if plugin is not None:
        runner("git", "add", str(plugin))
    runner(
        "git",
        "commit",
        "--message",
        f"Release {tag}\n\nMove the unreleased changelog entries into the {version} section\n"
        f"and set the plugin's version.",
    )
    runner("git", "push", "--set-upstream", "origin", branch)
    return runner(
        "gh",
        "pr",
        "create",
        "--title",
        f"Release {tag}",
        "--body",
        f"Dates the changelog section for {version} and sets the plugin's version. "
        f"After this merges, run `uv run scripts/make_tag.py tag {version}`.",
    ).strip()


def check_release(root: Path, version: str) -> None:
    """Raise unless the changelog has a dated section for ``version`` and the plugin is at it.

    ``tag`` checks this before tagging, and the release workflow again for the tag.
    """
    if not has_release_section((root / "CHANGELOG.md").read_text(encoding="utf-8"), version):
        message = f"CHANGELOG.md has no dated [{version}] section; has the release PR merged?"
        raise ReleaseError(message)
    found_plugin = plugin_version(root)
    if found_plugin not in {None, version}:
        message = f"{_PLUGIN} is at {found_plugin}, not {version}; has the release PR merged?"
        raise ReleaseError(message)


def tag(version: str, root: Path, runner: Runner) -> str:
    """Tag the merged release on main and push the tag; return the tag."""
    name = f"v{version}"
    _require_clean_main(runner)
    _require_new_tag(runner, name)
    check_release(root, version)
    runner("git", "tag", "--annotate", name, "--message", f"Release {version}")
    runner("git", "push", "origin", name)
    return name


def main(
    argv: Sequence[str],
    *,
    root: Path | None = None,
    runner: Runner = run,
    day: date | None = None,
) -> int:
    """Run ``prepare`` or ``tag``; report the outcome; return the exit code."""
    match list(argv):
        case [("prepare" | "tag") as step, raw_version]:
            pass
        case _:
            sys.stdout.write(f"{__doc__}\n")
            return 2
    root = root or Path.cwd()
    try:
        version = validate_version(raw_version)
        if step == "prepare":
            url = prepare(version, root, runner, day or datetime.now(tz=UTC).date())
            sys.stdout.write(
                f"Opened {url}. When it merges: uv run scripts/make_tag.py tag {version}\n"
            )
        else:
            pushed = tag(version, root, runner)
            sys.stdout.write(f"Pushed {pushed}; the release workflow takes it from here.\n")
    except (ReleaseError, subprocess.CalledProcessError) as error:
        sys.stderr.write(f"error: {error}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
