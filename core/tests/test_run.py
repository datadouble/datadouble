# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

import datetime as dt
import errno
import fcntl
import json
import os
import re
import time
import uuid
from collections.abc import Callable
from pathlib import Path, PurePosixPath

import pytest

import datadouble.run as run_module
from datadouble import images
from datadouble.anonymize import AnonymizeError, Anonymizer
from datadouble.boundary import BoundaryError
from datadouble.catalog import (
    Catalog,
    CatalogLock,
    ColumnKind,
    LimitUnit,
    Requirement,
    RequirementKind,
)
from datadouble.engine import Account, EngineError, RequirementError, Tooling, one_extract
from datadouble.images import Digest, ImageSummary, unpack
from datadouble.names import (
    ColumnName,
    ColumnRef,
    EngineName,
    FileDigest,
    Generation,
    GroupName,
    SpecName,
    TableName,
)
from datadouble.planner import (
    AccountNames,
    Capabilities,
    Plan,
    PlannedRule,
    PlanOptions,
    TypeLimit,
)
from datadouble.registry import Registry
from datadouble.run import (
    Run,
    RunError,
    RunOptions,
    RunRecord,
    RunResult,
    Stage,
    StageStatus,
    fingerprint,
    value_mapper,
)
from datadouble.runtime import Container, ContainerError, NoRuntime
from datadouble.secrets import SecretError
from datadouble.spec import (
    CHUNK_ROWS,
    AccountPrivileges,
    HashOptions,
    HashRule,
    ImageFormat,
    Layout,
    NullOptions,
    NullRule,
    PathsRule,
    SpecLayer,
    Strategy,
    parse_spec,
)
from datadouble.storage import FilesystemStore, filesystem_store
from datadouble.verify import CheckKind
from datadouble.versions import newest
from fake_engine import FakeEngine, FakeRuntime, FakeServer, check_protocols
from fakes import FakeSource, catalog, shop, table

ALL = tuple(Stage)
T = TableName.of


def dataset() -> FakeSource:
    return FakeSource(
        rows={
            T("public", "users"): [
                {
                    "id": i,
                    "email": f"user{i}@realmail.net",
                    "name": f"Name {i}",
                    "created": i,
                    "note": None,
                }
                for i in range(1, 6)
            ],
            T("public", "categories"): [{"id": 1, "name": "news"}, {"id": 2, "name": "misc"}],
            T("public", "posts"): [
                {"id": 10, "user_id": 1, "category_id": 1, "title": "a"},
                {"id": 11, "user_id": 2, "category_id": None, "title": "b"},
                {"id": 12, "user_id": 4, "category_id": 2, "title": "c"},
            ],
            T("public", "comments"): [
                {"id": 100, "post_id": 10, "author_id": 3, "editor_id": None, "body": "hi"},
                {
                    "id": 101,
                    "post_id": 12,
                    "author_id": 5,
                    "editor_id": 1,
                    "body": "call 617-222-3344",
                },
            ],
        }
    )


SPEC = """
name: shop
sources:
  app:
    engine: fake
    connection:
      where: here
    image: vendor/fake:1
runtime:
  fake: {}
exclude:
  tables: ["store", "staff", "dba_*", "audit.*", "events", "film_actor"]
subset:
  seeds:
    users: "id <= 2"
    comments: "id = 101"
  follow:
    down: ["users -> posts", "posts -> comments"]
  edges:
    comments.author_id -> users:
      on_missing: null
    comments.editor_id -> users:
      on_missing: null
anonymize:
  users:
    email:
      faker: email
      unique: true
    name:
      faker: name
  comments:
    body:
      expression: "'redacted'"
store:
  - filesystem:
      path: STORE
"""


@pytest.fixture
def engine() -> FakeEngine:
    return FakeEngine(catalog=shop(), source=dataset())


@pytest.fixture
def runtime() -> FakeRuntime:
    return FakeRuntime()


@pytest.fixture
def registry(engine: FakeEngine, runtime: FakeRuntime) -> Registry:
    return Registry(
        engines={"fake": lambda: check_protocols(engine)},
        stores={"filesystem": filesystem_store},
        runtimes={"fake": lambda _settings: runtime},
    )


def _clock() -> dt.datetime:
    return dt.datetime(2026, 11, 11, 9, 0, tzinfo=dt.UTC)


def run(
    tmp_path: Path,
    registry: Registry,
    *,
    spec: str = SPEC,
    stages: tuple[Stage, ...] = ALL,
    resume: Generation | None = None,
    lock: bool | Catalog = True,
    plan: PlanOptions | None = None,
) -> RunResult:
    parsed = parse_spec(spec.replace("STORE", str(tmp_path / "store")))
    options = RunOptions(
        stages=stages, work=tmp_path / "work", resume=resume, plan=plan or PlanOptions()
    )
    locked = lock if isinstance(lock, Catalog) else shop()
    lock_value = CatalogLock.of(locked) if lock else None
    return Run(parsed, lock_value, registry, options, _clock).execute()


def statuses(result: RunResult) -> dict[str, str]:
    return {f"{r.stage}{'/' + r.group if r.group else ''}": r.status.value for r in result.stages}


def stored_rows(
    tmp_path: Path, result: RunResult, group: str = "all"
) -> dict[str, list[dict[str, object]]]:
    (summary,) = [s for s in result.images if s.identity.group == group]
    archive = next(a for a in summary.archives if a.format is ImageFormat.LOGICAL)
    image, manifest = unpack(tmp_path / "store" / archive.key, tmp_path / "unpacked" / group)
    assert json.loads(manifest)["identity"]["group"] == group
    rows: dict[str, list[dict[str, object]]] = json.loads((image / "logical.json").read_text())
    return rows


def test_a_whole_build(tmp_path: Path, registry: Registry, engine: FakeEngine) -> None:
    result = run(tmp_path, registry)
    assert not result.failed()
    assert set(statuses(result).values()) == {"ran"}
    assert result.warnings == ()
    assert engine.connections == [{"where": "here"}]
    assert engine.snapshots == 1
    (report,) = result.verification
    assert report.passed()
    kinds = {check.kind for check in report.checks()}
    assert kinds == {
        CheckKind.RESTORE,
        CheckKind.ROW_COUNTS,
        CheckKind.REFERENCES,
        CheckKind.PII_SCAN,
    }
    # Both formats hold the same rows, so only the first is scanned.
    scanned = {
        r.format: any(c.kind is CheckKind.PII_SCAN for c in r.checks) for r in report.formats
    }
    assert scanned == {ImageFormat.PHYSICAL: True, ImageFormat.LOGICAL: False}
    (summary,) = result.images
    assert summary.identity.engine_version == "1"
    assert summary.server_version == "1.0"
    assert summary.verification.passed
    assert [a.format for a in summary.archives] == [ImageFormat.PHYSICAL, ImageFormat.LOGICAL]
    store = FilesystemStore(tmp_path / "store")
    keys = store.list("shop/all/fake-1/")
    assert keys == sorted(
        [a.key for a in summary.archives]
        + [
            summary.identity.summary_key(),
            summary.identity.summary_key().replace("summary", "verify"),
        ]
    )
    assert (
        ImageSummary.model_validate_json(store.get_bytes(summary.identity.summary_key()) or b"")
        == summary
    )
    assert result.stored == (f"filesystem:{tmp_path / 'store'}/{summary.identity.summary_key()}",)
    rows = stored_rows(tmp_path, result)
    # Comment 101 is seeded, so its post (12) and that post's author (4) come too;
    # comment authors are not followed, so their references are nulled.
    assert sorted(int(str(u["id"])) for u in rows["public.users"]) == [1, 2, 4]
    assert {c["id"]: c["author_id"] for c in rows["public.comments"]} == {100: None, 101: None}
    assert all(
        str(u["email"]).endswith(("example.com", "example.net", "example.org"))
        for u in rows["public.users"]
    )
    assert {c["body"] for c in rows["public.comments"]} == {"redacted"}
    assert (Path(result.work) / "key").stat().st_mode & 0o777 == 0o600


def test_both_strategies_store_the_same_rows(tmp_path: Path, registry: Registry) -> None:
    nested = run(tmp_path / "a", registry, plan=PlanOptions(strategy=Strategy.NESTED))
    keys = run(tmp_path / "b", registry, plan=PlanOptions(strategy=Strategy.KEYS))
    rows_a = stored_rows(tmp_path / "a", nested)
    rows_b = stored_rows(tmp_path / "b", keys)
    assert {t: sorted(str(r["id"]) for r in rows) for t, rows in rows_a.items()} == {
        t: sorted(str(r["id"]) for r in rows) for t, rows in rows_b.items()
    }


def test_resume_after_a_failure(
    tmp_path: Path, registry: Registry, engine: FakeEngine, runtime: FakeRuntime
) -> None:
    engine.fail_load = True
    with pytest.raises(EngineError, match="told to fail"):
        run(tmp_path, registry)
    # A failed build still closes its working databases.
    assert engine.closed == 1
    (generation,) = [p.name for p in (tmp_path / "work" / "shop").iterdir()]
    engine.fail_load = False
    resumed = run(tmp_path, registry, resume=Generation(generation))
    assert engine.closed == 2
    assert resumed.generation == generation
    assert statuses(resumed)["plan"] == "reused"
    assert statuses(resumed)["extract"] == "reused"
    assert statuses(resumed)["load/all"] == "ran"
    assert runtime.released == ["all", generation]
    assert engine.snapshots == 1
    assert not resumed.failed()


def test_one_process_runs_a_generation(tmp_path: Path, registry: Registry) -> None:
    first = run(tmp_path, registry, stages=(Stage.PLAN,))
    root = Path(first.work)
    with run_module.running(root) as held:
        assert held
        with pytest.raises(RunError, match=r"generation \w+ of shop is already running"):
            run(tmp_path, registry, resume=first.generation)
    parsed = parse_spec(SPEC.replace("STORE", str(tmp_path / "store")))
    options = RunOptions(stages=ALL, work=tmp_path / "work", resume=first.generation)
    # prune removes it after the run reads its record, but before it starts.
    started = Run(parsed, CatalogLock.of(shop()), registry, options, _clock)
    renamed = Run(parsed, CatalogLock.of(shop()), registry, options, _clock)
    (root / "run.json").unlink()
    with pytest.raises(RunError, match="was removed by prune"):
        started.execute()
    root.rename(root.with_name("gone"))
    with pytest.raises(RunError, match="was removed by prune"):
        renamed.execute()


def again_record(base: Path, generation: Generation) -> RunRecord:
    return RunRecord.model_validate_json((base / generation / "run.json").read_bytes())


def test_a_retry_whose_generation_prune_removed_starts_afresh(
    tmp_path: Path, registry: Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    parsed = parse_spec(SPEC.replace("STORE", str(tmp_path / "store")))
    options = RunOptions(stages=(Stage.PLAN,), work=tmp_path / "work", retry_key="a")
    first = Run(parsed, CatalogLock.of(shop()), registry, options, _clock).execute()
    root = Path(first.work)
    # prune moves it aside after the retry finds it, but before it starts.
    retry = Run(parsed, CatalogLock.of(shop()), registry, options, _clock)
    assert retry.resumed
    root.rename(root.with_name(f"{root.name}.pruning-1234abcd"))
    again = retry.execute()
    assert again.generation != first.generation
    assert statuses(again) == {"plan": "ran"}
    # A record prune removes while the retry looks, and a generation gone once it is found.
    base = tmp_path / "work" / "shop"
    (base / "ffffffffffffffff").mkdir()
    (base / "ffffffffffffffff" / "run.json").symlink_to(tmp_path / "nowhere")
    assert Run(parsed, CatalogLock.of(shop()), registry, options, _clock).record == again_record(
        base, again.generation
    )

    def retried(_self: Run) -> Generation:
        return Generation("0000000000000002")

    monkeypatch.setattr(Run, "_retried", retried)
    fresh = Run(parsed, CatalogLock.of(shop()), registry, options, _clock)
    assert not fresh.resumed
    assert fresh.record.generation not in {first.generation, again.generation}


def test_runs_need_file_locks(
    tmp_path: Path, registry: Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    def failing(code: int) -> Callable[..., None]:
        def flock(*_arguments: object) -> None:
            raise OSError(code, os.strerror(code))

        return flock

    monkeypatch.setattr(fcntl, "flock", failing(errno.ENOLCK))
    with pytest.raises(RunError, match=r"does not support file locks .*mount the work volume"):
        run(tmp_path, registry, stages=(Stage.PLAN,))
    monkeypatch.setattr(fcntl, "flock", failing(errno.EIO))
    with pytest.raises(OSError, match="Input/output error"):
        run(tmp_path, registry, stages=(Stage.PLAN,))


def test_a_run_beats_while_it_runs(tmp_path: Path) -> None:
    heartbeat = tmp_path / run_module.HEARTBEAT
    with run_module.beating(tmp_path, seconds=0.01):
        os.utime(heartbeat, (0, 0))
        deadline = time.monotonic() + 5
        while heartbeat.stat().st_mtime == 0 and time.monotonic() < deadline:
            time.sleep(0.01)
        assert heartbeat.stat().st_mtime > 0
        # A heartbeat that cannot be written stops nothing.
        heartbeat.unlink()
        tmp_path.chmod(0o500)
        time.sleep(0.05)
    tmp_path.chmod(0o700)


def test_partial_runs_and_resume(tmp_path: Path, registry: Registry) -> None:
    first = run(tmp_path, registry, stages=(Stage.PLAN, Stage.EXTRACT))
    assert statuses(first) == {"plan": "ran", "extract": "ran"}
    assert first.verification == ()
    again = run(tmp_path, registry, resume=first.generation)
    assert statuses(again)["extract"] == "reused"
    assert statuses(again)["store/all"] == "ran"
    same = run(tmp_path, registry, resume=first.generation)
    assert set(statuses(same).values()) == {"reused"}
    assert same.images == again.images


def test_a_changed_rule_reruns_from_transform(
    tmp_path: Path, registry: Registry, engine: FakeEngine
) -> None:
    first = run(tmp_path, registry)
    changed = SPEC.replace("      faker: name\n", "      faker: first_name\n")
    second = run(tmp_path, registry, spec=changed, resume=first.generation)
    status = statuses(second)
    assert status["plan"] == "ran"
    assert status["extract"] == "reused"
    assert status["load/all"] == "reused"
    assert status["transform/all"] == "ran"
    assert engine.transforms == 2
    with pytest.raises(RunError, match="was not requested"):
        run(
            tmp_path, registry, spec=SPEC, resume=first.generation, stages=(Stage.PLAN, Stage.STORE)
        )


def test_stages_need_their_predecessors(tmp_path: Path, registry: Registry) -> None:
    with pytest.raises(RunError, match="has no plan"):
        run(tmp_path, registry, stages=(Stage.EXTRACT,))
    first = run(tmp_path, registry, stages=(Stage.PLAN,))
    with pytest.raises(RunError, match="stage extract has to run"):
        run(tmp_path, registry, stages=(Stage.LOAD,), resume=first.generation)
    with pytest.raises(RunError, match="there is no generation nope"):
        run(tmp_path, registry, resume=Generation("nope"))


def test_two_groups_share_a_generation_and_agree(tmp_path: Path, registry: Registry) -> None:
    spec = (
        SPEC
        + """
images:
  people:
    include:
      tables: ["users"]
  content:
    include:
      tables: ["posts", "comments", "categories", "users"]
"""
    )
    result = run(tmp_path, registry, spec=spec)
    assert not result.failed()
    assert {s.identity.generation for s in result.images} == {result.generation}
    people = {u["id"]: u["email"] for u in stored_rows(tmp_path, result, "people")["public.users"]}
    content = {
        u["id"]: u["email"] for u in stored_rows(tmp_path, result, "content")["public.users"]
    }
    assert people == content


def test_verification_failures_stop_store(
    tmp_path: Path, registry: Registry, engine: FakeEngine
) -> None:
    spec = (
        SPEC.replace(
            "anonymize:\n  users:\n    email:\n      faker: email\n      unique: true\n"
            "    name:\n      faker: name\n  comments:\n    body:\n"
            "      expression: \"'redacted'\"\n",
            "",
        )
        + """
verify:
  pii_scan:
    allow:
      users.name: ["Name %"]
  assertions:
    - name: no early users
      sql: "rows public.users where id <= 1"
"""
    )
    engine.corrupt.add(ImageFormat.PHYSICAL)
    result = run(tmp_path, registry, spec=spec)
    assert result.failed()
    assert result.stored == ()
    (report,) = result.verification
    failed = {(c.kind, c.name): c.detail for c in report.checks() if not c.passed}
    assert failed[(CheckKind.RESTORE, "restore")].startswith("cannot restore")
    assert failed[(CheckKind.PII_SCAN, "public.users.email")] == "3 value(s) look like email"
    assert failed[(CheckKind.PII_SCAN, "public.comments.body")] == "1 value(s) look like phone"
    assert failed[(CheckKind.ASSERTION, "no early users")] == "1 row(s) returned"
    # The physical format didn't restore, so the logical one was scanned.
    logical = next(r for r in report.formats if r.format is ImageFormat.LOGICAL)
    assert any(c.kind is CheckKind.PII_SCAN for c in logical.checks)
    assert not (tmp_path / "store").exists()


PUBLIC_NAMES = """
verify:
  pii_scan:
    allow:
      # public data: the people our product lists, by the names they publish (decision 7)
      comments.body$.author.first_name:
        personal-name:
          - '%'
      # public data: the people our product lists, by the names they publish (decision 8)
      comments.body$.author.last_name:
        personal-name:
          - '%'
"""
"""The allow entries a survey renders for JSON paths of names kept as public data."""


def test_public_names_and_fixed_values_pass_verification(
    tmp_path: Path, registry: Registry, engine: FakeEngine
) -> None:
    users = engine.source.rows[T("public", "users")]
    names = ["Margaret Okonkwo", "Desmond Albrecht"]
    users[:] = [{**u, "name": names[index % 2]} for index, u in enumerate(users)]
    body = json.dumps({"author": {"first_name": "Margaret", "last_name": "Okonkwo"}})
    comments = engine.source.rows[T("public", "comments")]
    comments[:] = [{**c, "body": body} for c in comments]
    spec = SPEC.replace(
        "    email:\n      faker: email\n      unique: true\n    name:\n      faker: name\n",
        '    email:\n      fixed: "nobody@example.com"\n',
    ).replace("  comments:\n    body:\n      expression: \"'redacted'\"\n", "")
    # The scan reads names in JSON by their keys, so kept names fail it without the entries.
    real = run(tmp_path / "real", registry, spec=spec)
    (report,) = real.verification
    failed = {c.name for c in report.checks() if not c.passed}
    assert failed == {"public.comments.body$.*.*", "pii scan"}
    result = run(tmp_path, registry, spec=spec + PUBLIC_NAMES)
    assert not result.failed(), result.verification
    stored = stored_rows(tmp_path, result)
    assert {row["email"] for row in stored["public.users"]} == {"nobody@example.com"}
    assert {row["name"] for row in stored["public.users"]} == set(names)
    assert {row["body"] for row in stored["public.comments"]} == {body}


def test_pii_scan_reads_json_documents(
    tmp_path: Path, registry: Registry, engine: FakeEngine
) -> None:
    body = json.dumps(
        {
            "author": {"first_name": "Ann", "phone": "6172223344", "email": "x@company.com"},
            "client": {"ip": "8.8.8.8"},
        }
    )
    comments = engine.source.rows[T("public", "comments")]
    comments[:] = [{**c, "body": body} if c["id"] == 101 else c for c in comments]
    spec = SPEC.replace("  comments:\n    body:\n      expression: \"'redacted'\"\n", "") + (
        """
verify:
  pii_scan:
    allow:
      comments.body$.author.email: ["%@company.com"]
"""
    )
    engine.scan_limit = 300
    users = engine.source.rows[T("public", "users")]
    users[:] = [{**u, "note": "x" * 400} if u["id"] == 1 else u for u in users]
    users[:] = [{**u, "note": "binary:x"} if u["id"] == 2 else u for u in users]
    result = run(tmp_path, registry, spec=spec)
    (report,) = result.verification
    found = {c.name: (c.passed, c.warning, c.detail) for c in report.checks() if c.detail}
    # One document: no key repeats, so no key is named.
    assert found["public.comments.body$.*.*"] == (
        False,
        False,
        (
            "1 value(s) look like ip-address, 1 value(s) look like personal-name,"
            " 1 value(s) look like phone"
        ),
    )
    # One check per reason, in each format's report.
    notes = {(c.passed, c.warning, c.detail) for c in report.checks() if c.name.endswith(".note")}
    assert sorted(notes) == [
        (True, True, "1 value(s) in a format the scan cannot read"),
        (True, True, "1 value(s) too long to scan"),
    ]
    assert found["pii scan"] == (
        False,
        False,
        "1 location(s) with possible personal data, 2 to review (locale packs: us)",
    )


TICKET = (
    "From ann@realmail.net, call 617-222-3344 or 07911 123456. Card 4111 1111 1111 1111"
    " and 3782-822463-10005 were declined; SSN 123-45-6789, NINO AB 12 34 56 C."
)
"""Free text with each kind ``scrub`` replaces, in the us and gb packs' real formats."""


def test_scrubbed_text_passes_verification(
    tmp_path: Path, registry: Registry, engine: FakeEngine
) -> None:
    comments = engine.source.rows[T("public", "comments")]
    comments[:] = [{**c, "body": TICKET} if c["id"] == 101 else c for c in comments]
    locales = "verify:\n  pii_scan:\n    locales: [us, gb]\n"
    redacted = "      expression: \"'redacted'\"\n"
    unscrubbed = SPEC.replace("  comments:\n    body:\n" + redacted, "") + locales
    (report,) = run(tmp_path / "raw", registry, spec=unscrubbed).verification
    failed = {c.name: c.detail for c in report.checks() if not c.passed}
    assert failed["public.comments.body"] == ", ".join(
        f"1 value(s) look like {kind}"
        for kind in ("email", "gb-nino", "payment-card", "phone", "us-ssn")
    )
    scrub = "      scrub: [email, phone_number, credit_card, national_id]\n"
    result = run(tmp_path, registry, spec=SPEC.replace(redacted, scrub) + locales)
    assert not result.failed(), result.verification
    (body,) = [
        c["body"] for c in stored_rows(tmp_path, result)["public.comments"] if c["id"] == 101
    ]
    assert isinstance(body, str)
    assert re.fullmatch(
        r"From [a-z.]+@example\.(com|net|org), call \d{3}-555-01\d\d or 07700 900\d{3}\."
        r" Card \d{4} \d{4} \d{4} \d{4} and \d{4}-\d{6}-\d{5} were declined;"
        r" SSN 000-\d\d-\d{4}, NINO QQ \d\d \d\d \d\d [A-D]\.",
        body,
    ), body


def test_hooks_and_row_counts(tmp_path: Path, registry: Registry, engine: FakeEngine) -> None:
    spec = (
        SPEC
        + """
hooks:
  before_load:
    - sql: "set things"
  after_transform:
    - sql: "delete public.comments where id = 100"
"""
    )
    result = run(tmp_path, registry, spec=spec)
    assert engine.hooks == ["set things"]
    assert not result.failed()
    assert [c["id"] for c in stored_rows(tmp_path, result)["public.comments"]] == [101]


def test_fixups_and_stubs(tmp_path: Path, registry: Registry) -> None:
    spec = SPEC.replace(
        "comments.author_id -> users:\n      on_missing: null",
        "comments.author_id -> users:\n      on_missing: stub",
    )
    result = run(tmp_path, registry, spec=spec)
    assert not result.failed()
    users = stored_rows(tmp_path, result)["public.users"]
    stubs = [u for u in users if u["email"] is None]
    assert [u["id"] for u in stubs] == [3, 5]


def test_store_problems(tmp_path: Path, registry: Registry) -> None:
    no_stores = SPEC.replace("store:\n  - filesystem:\n      path: STORE\n", "")
    with pytest.raises(RunError, match="lists no stores"):
        run(tmp_path, registry, spec=no_stores)
    built = run(
        tmp_path,
        registry,
        spec=no_stores,
        stages=(
            Stage.PLAN,
            Stage.EXTRACT,
            Stage.LOAD,
            Stage.TRANSFORM,
            Stage.PACKAGE,
            Stage.VERIFY,
        ),
    )
    assert not built.failed()
    assert built.stored == ()


def test_signed_images(tmp_path: Path, registry: Registry) -> None:
    signed = SPEC + "signing: {cosign: {key: {env: COSIGN_KEY}}}\n"
    result = run(tmp_path, registry, spec=signed)
    (summary,) = result.images
    stored = FilesystemStore(tmp_path / "store")
    data = stored.get_bytes(summary.identity.summary_key())
    assert data is not None
    on_disk = ImageSummary.model_validate_json(data)
    signature = summary.identity.summary_key().replace("summary", "sigstore")
    assert on_disk.signature == signature
    assert stored.get_bytes(signature) is not None


def test_a_resumed_build_stores_again_for_changed_signing(
    tmp_path: Path, registry: Registry
) -> None:
    first = run(tmp_path, registry)
    (unsigned,) = first.images
    assert unsigned.signature is None
    signed = SPEC + "signing: {cosign: {key: {env: COSIGN_KEY}}}\n"
    resumed = run(tmp_path, registry, spec=signed, resume=first.generation)
    assert statuses(resumed)["verify/all"] == "reused"
    assert statuses(resumed)["store/all"] == "ran"
    stored = FilesystemStore(tmp_path / "store")
    data = stored.get_bytes(unsigned.identity.summary_key())
    assert data is not None
    assert ImageSummary.model_validate_json(data).signature is not None
    unlogged = signed.replace("COSIGN_KEY}}}", "COSIGN_KEY}, transparency_log: false}}")
    again = run(tmp_path, registry, spec=unlogged, resume=first.generation)
    assert statuses(again)["store/all"] == "ran"
    same = run(tmp_path, registry, spec=unlogged, resume=first.generation)
    assert statuses(same)["store/all"] == "reused"


def test_the_anonymization_key(
    tmp_path: Path, registry: Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    keyed = SPEC + "secrets: {anonymization_key: {env: SHOP_KEY}}\n"
    with pytest.raises(SecretError):
        run(tmp_path, registry, spec=keyed)
    monkeypatch.setenv("SHOP_KEY", "a fixed key")
    one = stored_rows(tmp_path, run(tmp_path, registry, spec=keyed))
    (tmp_path / "unpacked").rename(tmp_path / "first")
    two = stored_rows(tmp_path, run(tmp_path, registry, spec=keyed))
    assert one["public.users"] == two["public.users"]


def test_value_rules_only_reach_the_mapper() -> None:
    mapper = value_mapper(Anonymizer(b"k" * 32))
    column = ColumnRef(table=T("public", "users"), column=ColumnName("note"))
    hashed = PlannedRule(
        column=column, kind=ColumnKind.TEXT, type="text", rule=HashRule(hash=HashOptions())
    )
    assert set(mapper(hashed, ["a", "b"])) == {"a", "b"}
    nulled = PlannedRule(
        column=column, kind=ColumnKind.TEXT, type="text", rule=NullRule(null=NullOptions())
    )
    with pytest.raises(RunError, match="NullRule is applied by the engine"):
        mapper(nulled, ["x"])


def test_mapper_errors_name_the_column() -> None:
    mapper = value_mapper(Anonymizer(b"k" * 32))
    column = ColumnRef(table=T("public", "users"), column=ColumnName("note"))
    rule = PathsRule.model_validate_json('{"paths": {"$.a": {"hash": {}}}}')
    planned_rule = PlannedRule(column=column, kind=ColumnKind.TEXT, type="text", rule=rule)
    with pytest.raises(AnonymizeError, match=r"^public.users.note: JSON path \$.a holds an array"):
        mapper(planned_rule, ['{"a": [1]}'])


def test_cut_replacements_are_reported_by_column(
    tmp_path: Path, registry: Registry, engine: FakeEngine
) -> None:
    limits = (TypeLimit(pattern="text", unit=LimitUnit.CHARACTERS, size=12),)
    engine.capabilities_ = engine.capabilities_.model_copy(update={"limits": limits})
    result = run(tmp_path, registry)
    assert not result.failed()
    rows = stored_rows(tmp_path, result)["public.users"]
    assert all(len(str(row["email"])) <= 12 for row in rows)
    cut = [w for w in result.warnings if "cut them short" in w]
    assert cut[0].startswith(
        "public.users.email: 3 replacement(s) did not fit the column's 12 characters,"
    )
    # A resumed run that reuses the transform still reports what it cut.
    again = run(tmp_path, registry, resume=Generation(result.generation))
    assert statuses(again)["transform/all"] == "reused"
    assert [w for w in again.warnings if "cut them short" in w] == cut


def test_fingerprint_is_canonical() -> None:
    assert fingerprint({"b": 1, "a": [T("x", "y")]}) == fingerprint({"a": [T("x", "y")], "b": 1})
    assert fingerprint({"a": 1}) != fingerprint({"a": 2})


def test_runtime_is_required_from_extract(tmp_path: Path, registry: Registry) -> None:
    bare = SPEC.replace("runtime:\n  fake: {}\n", "")
    planned = run(tmp_path, registry, spec=bare, stages=(Stage.PLAN,))
    assert not planned.failed()
    with pytest.raises(RunError, match="the spec has no `runtime`"):
        run(tmp_path, registry, spec=bare, stages=(Stage.EXTRACT,), resume=planned.generation)


def test_engines_without_containers_need_no_runtime(
    tmp_path: Path, registry: Registry, engine: FakeEngine
) -> None:
    engine.capabilities_ = engine.capabilities_.model_copy(update={"containers": False})
    bare = SPEC.replace("runtime:\n  fake: {}\n", "")
    result = run(tmp_path, registry, spec=bare, stages=(Stage.PLAN, Stage.EXTRACT, Stage.LOAD))
    assert not result.failed()
    toolings = [t for t in engine.source.toolings if isinstance(t, Tooling)]
    assert toolings
    assert all(isinstance(t.runtime, NoRuntime) for t in toolings)
    # Starting anything still fails, saying the spec has no runtime.
    stand_in = NoRuntime()
    stand_in.release(tmp_path)
    container = Container(image="vendor/model:1", command=("serve",), owner=tmp_path)
    with pytest.raises(ContainerError, match=r"can't run vendor/model:1 in a container"):
        stand_in.run(container)
    with pytest.raises(ContainerError, match="the spec has no `runtime`"):
        stand_in.serve(container)


def test_engines_get_the_runtime_and_image(
    tmp_path: Path, registry: Registry, engine: FakeEngine, runtime: FakeRuntime
) -> None:
    run(tmp_path, registry, stages=(Stage.PLAN, Stage.EXTRACT, Stage.LOAD))
    assert engine.source.toolings == [Tooling(runtime=runtime, image="vendor/fake:1")] * 2


def test_builds_run_as_the_serving_user(
    tmp_path: Path, registry: Registry, engine: FakeEngine
) -> None:
    # A user nobody runs the tests as.
    engine.owner_ = "12345:12345"
    with pytest.raises(EngineError, match=r"fake images are served as 12345:12345.*--user 12345"):
        run(tmp_path, registry)
    # Planning alone touches no engine files.
    assert run(tmp_path, registry, stages=(Stage.PLAN,)).stages


FILES_SPEC = (
    SPEC
    + """
files:
  connection:
    root: /srv/uploads
  select:
    avatars: "path <= 'a2'"
  paths_from: posts.title
  cleanup: ["delete files.documents where path = 'b'"]
"""
)


TEXT_PATH = {"path": ColumnKind.TEXT}


def test_files_build_beside_the_source(tmp_path: Path, engine: FakeEngine) -> None:
    tree = FakeEngine(
        catalog=catalog(
            *(
                table(name, ["path"], key=("path",), kinds=TEXT_PATH, namespace="files")
                for name in ("avatars", "documents")
            )
        ),
        source=FakeSource(
            rows={
                T("files", "avatars"): [{"path": "a1"}, {"path": "a3"}],
                T("files", "documents"): [{"path": "a"}, {"path": "b"}, {"path": "z"}],
            }
        ),
        name_=EngineName("files"),
    )
    runtime = FakeRuntime()
    registry = Registry(
        engines={"fake": lambda: engine, "files": lambda: check_protocols(tree)},
        stores={"filesystem": filesystem_store},
        runtimes={"fake": lambda _settings: runtime},
    )
    spec = FILES_SPEC.replace(
        "  select:\n", "  exclude: []\n  select:\n    documents: \"path = 'none'\"\n"
    )
    # The default strategy is nested, whose conditions a projection cannot read alone.
    layers = (SpecLayer(path=PurePosixPath("shop.yml"), digest=FileDigest("sha256:" + "0" * 64)),)
    keys = PlanOptions(layers=layers)
    result = run(tmp_path, registry, spec=spec, plan=keys)
    assert not result.failed(), result.verification
    # The files' build records the spec's files too.
    files_plan = Plan.model_validate_json(
        (Path(result.work) / "files" / "plan" / "plan.json").read_text()
    )
    assert files_plan.spec_layers == layers
    files = [r for r in result.stages if r.engine == "files"]
    assert {r.stage for r in files} == set(Stage)
    assert {s.identity.engine for s in result.images} == {"fake", "files"}
    followed = json.loads((Path(result.work) / "extract" / "paths.json").read_text())
    assert followed == ["a", "b", "c"]
    # The files the chosen posts name, and the avatars the files' own seed selects.
    rows = json.loads(
        (Path(result.work) / "files" / "extract" / "data" / "files" / "rows.json").read_text()
    )
    assert {table: sorted(r["path"] for r in found) for table, found in rows.items()} == {
        "files.avatars": ["a1"],
        "files.documents": ["a", "b"],
    }
    # The cleanup removed document b from the copy.
    transformed = json.loads(
        (Path(result.work) / "files" / "transform" / "all" / "manifest.json").read_text()
    )
    assert {c["table"]["name"]: c["rows"] for c in transformed["outputs"]["counts"]} == {
        "avatars": 1,
        "documents": 1,
    }
    resumed = run(tmp_path, registry, spec=spec, resume=result.generation, plan=keys)
    assert {r.status for r in resumed.stages} == {StageStatus.REUSED}


def test_files_without_paths_from(tmp_path: Path, engine: FakeEngine) -> None:
    tree = FakeEngine(
        catalog=catalog(
            table("avatars", ["path"], key=("path",), kinds=TEXT_PATH, namespace="files")
        ),
        source=FakeSource(rows={T("files", "avatars"): [{"path": "a1"}]}),
        name_=EngineName("files"),
    )
    registry = Registry(
        engines={"fake": lambda: engine, "files": lambda: tree},
        stores={"filesystem": filesystem_store},
        runtimes={"fake": lambda _settings: FakeRuntime()},
    )
    spec = SPEC + "files: {select: {avatars: \"path = 'a1'\"}}\n"
    result = run(tmp_path, registry, spec=spec, plan=PlanOptions(strategy=Strategy.KEYS))
    assert not result.failed(), result.verification
    assert not (Path(result.work) / "extract" / "paths.json").exists()
    assert len(result.images) == 2


def test_files_build_in_their_own_formats(tmp_path: Path, engine: FakeEngine) -> None:
    tree = FakeEngine(
        catalog=catalog(
            table("avatars", ["path"], key=("path",), kinds=TEXT_PATH, namespace="files")
        ),
        source=FakeSource(rows={T("files", "avatars"): [{"path": "a1"}]}),
        capabilities_=Capabilities(formats=(ImageFormat.PHYSICAL,), expressions=True, nested=True),
        name_=EngineName("files"),
    )
    registry = Registry(
        engines={"fake": lambda: engine, "files": lambda: tree},
        stores={"filesystem": filesystem_store},
        runtimes={"fake": lambda _settings: FakeRuntime()},
    )
    # The source's images are logical only; the tree's are physical, all it can make.
    spec = SPEC + "package: {formats: [logical]}\nfiles: {select: {avatars: \"path = 'a1'\"}}\n"
    result = run(tmp_path, registry, spec=spec, plan=PlanOptions(strategy=Strategy.KEYS))
    assert not result.failed(), result.verification
    formats = {s.identity.engine: [a.format for a in s.archives] for s in result.images}
    assert formats == {"fake": [ImageFormat.LOGICAL], "files": [ImageFormat.PHYSICAL]}


def test_files_build_verify_settings(tmp_path: Path, engine: FakeEngine) -> None:
    tree = FakeEngine(
        catalog=catalog(
            table("avatars", ["path"], key=("path",), kinds=TEXT_PATH, namespace="files")
        ),
        source=FakeSource(
            rows={T("files", "avatars"): [{"path": "a1"}, {"path": "call 617-222-3344"}]}
        ),
        name_=EngineName("files"),
    )
    registry = Registry(
        engines={"fake": lambda: engine, "files": lambda: tree},
        stores={"filesystem": filesystem_store},
        runtimes={"fake": lambda _settings: FakeRuntime()},
    )
    spec = SPEC + (
        """
files:
  select:
    avatars: "path <= 'z'"
verify:
  pii_scan:
    allow:
      users.name: ["Name %"]
      files.avatars.path: ["call 617-%"]
  assertions:
    - name: no early users
      sql: "rows public.users where id <= 0"
    - name: no a1
      files: true
      sql: "rows files.avatars where path = 'a1'"
"""
    )
    result = run(tmp_path, registry, spec=spec, plan=PlanOptions(strategy=Strategy.KEYS))
    reports = {
        s.identity.engine: report
        for s, report in zip(result.images, result.verification, strict=True)
    }
    failed = {c.name: c.detail for c in reports[EngineName("files")].checks() if not c.passed}
    # The phone number in a path is allowed; the files' assertion runs on the files only.
    assert failed == {"no a1": "1 row(s) returned"}
    assert {
        c.name for c in reports[EngineName("fake")].checks() if c.kind is CheckKind.ASSERTION
    } == {"no early users"}


def test_files_paths_from_a_pattern(tmp_path: Path, engine: FakeEngine) -> None:
    tree = FakeEngine(
        catalog=catalog(
            table("documents", ["path"], key=("path",), kinds=TEXT_PATH, namespace="files")
        ),
        source=FakeSource(rows={T("files", "documents"): [{"path": "a"}, {"path": "b"}]}),
        name_=EngineName("files"),
    )
    registry = Registry(
        engines={"fake": lambda: engine, "files": lambda: tree},
        stores={"filesystem": filesystem_store},
        runtimes={"fake": lambda _settings: FakeRuntime()},
    )
    # A post with no title names no file, and is not counted as unmatched.
    engine.source.rows[T("public", "posts")].append(
        {"id": 13, "user_id": 1, "category_id": None, "title": None}
    )
    paths_from = (
        "{table: posts, path: 'https://cdn/{title}?v={id}', match: '^https://cdn/([ab])[?]'}"
    )
    spec = SPEC + (
        f"files:\n  select: {{documents: \"path = 'none'\"}}\n  paths_from: {paths_from}\n"
    )
    result = run(tmp_path, registry, spec=spec)
    assert json.loads((Path(result.work) / "extract" / "paths.json").read_text()) == ["a", "b"]
    expected = (
        "files.paths_from: 1 value(s) did not match the pattern, so their files were not"
        " copied; check `match`"
    )
    assert [w for w in result.warnings if "paths_from" in w] == [expected]


def test_runs_need_the_boundary(
    tmp_path: Path, registry: Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DATADOUBLE_BOUNDARY")
    with pytest.raises(BoundaryError, match="reading the source runs only on machines"):
        run(tmp_path, registry)


def test_an_unusable_work_directory(tmp_path: Path, registry: Registry) -> None:
    (tmp_path / "work").write_text("not a directory", encoding="utf-8")
    with pytest.raises(RunError, match=r"cannot start a generation in .*work: Not a directory"):
        run(tmp_path, registry)


def test_the_image_must_provide_the_source_requirements(
    tmp_path: Path, registry: Registry, engine: FakeEngine
) -> None:
    vector = Requirement(kind=RequirementKind.EXTENSION, name="vector", version="0.8.2")
    engine.catalog = shop().model_copy(update={"requirements": (vector,)})
    with pytest.raises(RequirementError) as missing:
        run(tmp_path / "a", registry, lock=engine.catalog)
    assert missing.value.problems == (("app", "extension vector is not in the working image"),)
    # The image is checked before the snapshot opens, by working databases it closes.
    assert engine.snapshots == 0
    assert engine.closed == 1
    engine.available = (vector.model_copy(update={"version": "0.8.7"}),)
    with pytest.raises(RequirementError) as other:
        run(tmp_path / "b", registry, lock=engine.catalog)
    assert other.value.problems == (
        ("app", "extension vector 0.8.2 is not in the working image, which has 0.8.7"),
    )
    engine.available = (vector,)
    assert not run(tmp_path / "c", registry, lock=engine.catalog).failed()
    # Working databases that need no add-ons provide whatever the source uses.
    engine.available = None
    assert not run(tmp_path / "d", registry, lock=engine.catalog).failed()


def test_omitted_requirements_are_not_checked(
    tmp_path: Path, registry: Registry, engine: FakeEngine
) -> None:
    vector = Requirement(kind=RequirementKind.EXTENSION, name="vector", version="0.8.2")
    engine.catalog = shop().model_copy(update={"requirements": (vector,)})
    spec = SPEC.replace("exclude:\n", "exclude:\n  requirements: [vector]\n")
    result = run(tmp_path, registry, spec=spec, lock=engine.catalog)
    assert not result.failed()
    (summary,) = [s for s in result.images if s.identity.group == "all"]
    _, manifest = unpack(tmp_path / "store" / summary.archives[0].key, tmp_path / "unpacked")
    build = json.loads(manifest)
    assert build["omitted"] == [{"kind": "extension", "name": "vector", "version": "0.8.2"}]
    assert build["requirements"] == []
    # The manifest says what each seed chose and which tables nothing selected.
    assert {s["pattern"] for s in build["seeds"]} == {"users", "comments"}
    assert build["unselected"] == []


def test_a_resumed_build_checks_the_image_too(
    tmp_path: Path, registry: Registry, engine: FakeEngine
) -> None:
    vector = Requirement(kind=RequirementKind.EXTENSION, name="vector", version="0.8.2")
    engine.catalog = shop().model_copy(update={"requirements": (vector,)})
    engine.available = (vector,)
    extracted = run(tmp_path, registry, stages=(Stage.PLAN, Stage.EXTRACT), lock=engine.catalog)
    engine.available = ()
    with pytest.raises(RequirementError):
        run(
            tmp_path,
            registry,
            stages=(Stage.LOAD,),
            resume=extracted.generation,
            lock=engine.catalog,
        )


def test_engines_name_their_compatibility_line(
    tmp_path: Path, registry: Registry, engine: FakeEngine
) -> None:
    engine.capabilities_ = engine.capabilities_.model_copy(update={"version_line": 2})
    result = run(tmp_path, registry)
    summary = next(s for s in result.images if s.identity.group == "all")
    assert summary.identity.engine_version == "1.0"
    assert summary.identity.prefix() == "shop/all/fake-1.0"


def test_a_resumed_build_packages_again_for_a_new_line(
    tmp_path: Path, registry: Registry, engine: FakeEngine
) -> None:
    first = run(tmp_path, registry)
    engine.capabilities_ = engine.capabilities_.model_copy(update={"version_line": 2})
    resumed = run(tmp_path, registry, resume=Generation(first.generation))
    assert statuses(resumed)["package/all"] == "ran"
    assert statuses(resumed)["transform/all"] == "reused"
    summary = next(s for s in resumed.images if s.identity.group == "all")
    assert summary.identity.engine_version == "1.0"


ACCOUNTS = """package:
  accounts:
    - user: app
      password:
        env: COPY_PASSWORD
    - user: reporting
      password: PLAIN
      privileges: read
store:"""


def test_physical_images_get_the_accounts(
    tmp_path: Path, registry: Registry, engine: FakeEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine.capabilities_ = engine.capabilities_.model_copy(update={"accounts": AccountNames()})
    value, written = uuid.uuid4().hex, uuid.uuid4().hex
    monkeypatch.setenv("COPY_PASSWORD", value)
    spec = SPEC.replace("store:", ACCOUNTS.replace("PLAIN", written))
    result = run(tmp_path, registry, spec=spec)
    assert not result.failed()
    ((image, accounts),) = engine.accounts
    assert image.name == "physical"
    assert accounts == (
        Account(user="app", password=value),
        Account(user="reporting", password=written, privileges=AccountPrivileges.READ),
    )
    assert value not in repr(accounts)
    summary = next(s for s in result.images if s.identity.group == "all")
    assert summary.accounts == ("app", "reporting")
    _, manifest = unpack(tmp_path / "store" / summary.archives[0].key, tmp_path / "unpacked")
    assert json.loads(manifest)["accounts"] == [
        {"user": "app", "privileges": "all"},
        {"user": "reporting", "privileges": "read"},
    ]
    assert value.encode() not in manifest
    assert written.encode() not in manifest
    package = (tmp_path / "work" / "shop" / result.generation / "package" / "all").glob("*.json")
    for file in package:
        assert value.encode() not in file.read_bytes()
    # Adding the accounts wrote the image, not the transformed database it was linked to.
    transformed = tmp_path / "work" / "shop" / result.generation / "transform" / "all" / "db"
    assert not (transformed / "db.json").read_bytes().endswith(b" ")


def test_images_that_cannot_be_detached_fail(
    tmp_path: Path, registry: Registry, engine: FakeEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine.capabilities_ = engine.capabilities_.model_copy(update={"accounts": AccountNames()})
    monkeypatch.setenv("COPY_PASSWORD", "x")

    def full(_root: Path) -> str:
        return "No space left on device: db"

    monkeypatch.setattr(run_module, "detach_tree", full)
    spec = SPEC.replace("store:", ACCOUNTS.replace("PLAIN", "y"))
    with pytest.raises(RunError, match="before adding accounts: No space left on device"):
        run(tmp_path, registry, spec=spec)
    assert engine.accounts == []


def test_physical_images_without_accounts_link_the_working_files(
    tmp_path: Path, registry: Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    linked: list[int] = []
    original = images.pack

    def pack(source: Path, manifest: bytes, destination: Path) -> Digest:
        linked.extend(file.stat().st_nlink for file in source.iterdir())
        return original(source, manifest, destination)

    monkeypatch.setattr(run_module, "pack", pack)
    assert not run(tmp_path, registry).failed()
    assert 2 in linked


def test_a_changed_password_packages_again(
    tmp_path: Path, registry: Registry, engine: FakeEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine.capabilities_ = engine.capabilities_.model_copy(update={"accounts": AccountNames()})
    spec = SPEC.replace("store:", ACCOUNTS.replace("PLAIN", "unchanged"))
    monkeypatch.setenv("COPY_PASSWORD", uuid.uuid4().hex)
    first = run(tmp_path, registry, spec=spec)
    same = run(tmp_path, registry, spec=spec, resume=first.generation)
    assert set(statuses(same).values()) == {"reused"}
    changed = uuid.uuid4().hex
    monkeypatch.setenv("COPY_PASSWORD", changed)
    again = run(tmp_path, registry, spec=spec, resume=first.generation)
    assert statuses(again)["plan"] == "reused"
    assert statuses(again)["transform/all"] == "reused"
    assert statuses(again)["package/all"] == "ran"
    assert engine.accounts[-1][1][0].password == changed


def test_unresolvable_passwords_fail_before_extract(
    tmp_path: Path, registry: Registry, engine: FakeEngine, monkeypatch: pytest.MonkeyPatch
) -> None:
    engine.capabilities_ = engine.capabilities_.model_copy(update={"accounts": AccountNames()})
    monkeypatch.delenv("COPY_PASSWORD", raising=False)
    spec = SPEC.replace("store:", ACCOUNTS.replace("PLAIN", "x"))
    with pytest.raises(SecretError, match="COPY_PASSWORD is not set"):
        run(tmp_path, registry, spec=spec)
    assert engine.snapshots == 0


def test_working_databases_must_be_able_to_add_accounts(
    tmp_path: Path, registry: Registry, engine: FakeEngine
) -> None:
    engine.capabilities_ = engine.capabilities_.model_copy(update={"accounts": AccountNames()})
    engine.accounts_working = False
    spec = SPEC.replace("store:", "package: {accounts: [{user: app, password: x}]}\nstore:")
    with pytest.raises(EngineError, match="cannot give images accounts"):
        run(tmp_path, registry, spec=spec)


def test_standalone_groups_hold_what_they_pull_in(tmp_path: Path) -> None:
    capable = Capabilities(
        formats=(ImageFormat.PHYSICAL,), expressions=True, nested=True, standalone=True
    )
    engine = FakeEngine(catalog=shop(), source=dataset(), capabilities_=capable)
    registry = Registry(
        engines={"fake": lambda: check_protocols(engine)},
        stores={"filesystem": filesystem_store},
        runtimes={"fake": lambda _settings: FakeRuntime()},
    )
    groups = (
        "images:\n"
        "  people:\n"
        "    include:\n"
        "      tables: [users]\n"
        "  content:\n"
        "    include:\n"
        "      tables: [posts, comments]\n"
        "    standalone: trueROWS\n"
    )

    def loaded(rows: str, strategy: str) -> dict[str, dict[str, list[int]]]:
        spec = SPEC.replace("subset:\n", f"subset:\n  strategy: {strategy}\n", 1)
        work = tmp_path / f"{strategy}-{len(rows)}"
        result = run(work, registry, spec=spec + groups.replace("ROWS", rows))
        assert not result.failed(), result
        found: dict[str, dict[str, list[int]]] = {}
        for db in (work / "work").rglob("db.json"):
            if "load" in db.parts:
                tables = json.loads(db.read_text(encoding="utf-8"))
                found[db.parts[-3]] = {
                    table: sorted(int(r["id"]) for r in rows) for table, rows in tables.items()
                }
        return found

    for strategy in ("keys", "nested"):
        # The users the posts reference come along, so the image works alone.
        assert loaded("", strategy)["content"] == {
            "public.posts": [10, 11, 12],
            "public.comments": [100, 101],
            "public.users": [1, 2, 4],
            "public.categories": [1, 2],
        }
        # Every source row, without changing what the people group holds.
        widened = loaded("\n    rows:\n      users: all", strategy)
        assert widened["content"]["public.users"] == [1, 2, 3, 4, 5]
        assert widened["people"] == {"public.users": [1, 2, 4]}
    # Without rows nothing is read again, and references to such a table are left out.
    groups = groups.replace(
        "  people:\n    include:\n      tables: [users]\n",
        "  posts:\n    include:\n      tables: [posts]\n    standalone: true\n",
    )
    bare = loaded("\n    rows:\n      users: none\n      categories: none", "keys")
    assert bare["content"]["public.users"] == []
    assert bare["posts"]["public.users"] == [1, 2, 4]


TWO_SOURCES = """
name: shop
sources:
  app:
    engine: fake
    connection:
      where: here
  warehouse:
    engine: fake
    connection:
      server: wh
runtime:
  fake: {}
exclude:
  tables: ["store", "staff", "dba_*", "audit.*", "events", "film_actor", "comments", "posts"]
subset:
  seeds:
    facts: "id <= 2"
    categories: "id = 1"
  virtual_fks:
    "facts.user_id -> users": {}
anonymize:
  users:
    email:
      hash: {}
  facts:
    email:
      hash: {}
store:
  - filesystem:
      path: STORE
"""


def test_two_sources_build_one_image(tmp_path: Path) -> None:
    facts = T("warehouse", "facts")
    second = catalog(
        table(
            "facts",
            ["id", "user_id", "email"],
            namespace="warehouse",
            kinds={"email": ColumnKind.TEXT},
        )
    )
    engine = FakeEngine(
        catalog=shop(),
        source=dataset(),
        capabilities_=Capabilities(
            formats=(ImageFormat.LOGICAL,), expressions=True, nested=True, several_sources=True
        ),
        servers={
            "wh": FakeServer(
                second,
                FakeSource(
                    rows={
                        facts: [
                            {"id": i, "user_id": i + 2, "email": f"user{i + 2}@realmail.net"}
                            for i in (1, 2, 3)
                        ]
                    }
                ),
                "1.4",
            )
        },
        working_version="1.4",
    )
    registry = Registry(
        engines={"fake": lambda: check_protocols(engine)},
        stores={"filesystem": filesystem_store},
        runtimes={"fake": lambda _settings: FakeRuntime()},
    )
    merged = Catalog(engine=EngineName("fake"), tables=(*shop().tables, *second.tables))
    result = run(tmp_path, registry, spec=TWO_SOURCES, lock=merged)
    assert not result.failed(), result.verification
    assert engine.connections == [{"where": "here"}, {"server": "wh"}]
    assert engine.snapshots == 2
    # Both snapshots open before any key or row is read through either.
    assert engine.events[:2] == ["snapshot", "snapshot"]
    assert set(engine.events[2:]) == {"read"}
    # The working server runs the newest of the sources' versions.
    assert engine.working_versions == ["1.4"]
    assert engine.extracts == [("app", "warehouse")]
    work = Path(result.work)
    planned = Plan.model_validate_json((work / "plan" / "plan.json").read_bytes())
    assert planned.strategy is Strategy.KEYS
    (crossing,) = planned.between_sources
    assert (crossing.child, crossing.parent) == (facts, T("public", "users"))
    stored = stored_rows(tmp_path, result)
    assert sorted(int(str(r["id"])) for r in stored["warehouse.facts"]) == [1, 2]
    # The facts' users come from the other source, and equal values get equal
    # replacements in both, since the run has one key.
    users = {r["id"]: r["email"] for r in stored["public.users"]}
    assert sorted(int(str(u)) for u in users) == [3, 4]
    assert {r["email"] for r in stored["warehouse.facts"]} == set(users.values())
    (summary,) = result.images
    archive = summary.archives[0]
    _, manifest = unpack(tmp_path / "store" / archive.key, tmp_path / "manifest")
    built = json.loads(manifest)
    assert built["working_server_version"] == "1.0"
    assert sorted(built["sources"]) == ["app", "warehouse"]
    assert built["sources"]["warehouse"]["server_version"] == "1.4"
    assert built["sources"]["app"]["snapshot_at"] == "2026-11-11T09:00:00Z"
    assert built["between_sources"][0]["child_source"] == "warehouse"


def test_a_standalone_group_pulls_rows_from_another_source(tmp_path: Path) -> None:
    facts = T("warehouse", "facts")
    second = catalog(
        table(
            "facts",
            ["id", "user_id", "email"],
            namespace="warehouse",
            kinds={"email": ColumnKind.TEXT},
        )
    )
    warehouse = FakeSource(
        rows={facts: [{"id": i, "user_id": i + 2, "email": f"u{i}@x.example"} for i in (1, 2, 3)]}
    )
    engine = FakeEngine(
        catalog=shop(),
        source=dataset(),
        capabilities_=Capabilities(
            formats=(ImageFormat.LOGICAL,),
            expressions=True,
            nested=True,
            several_sources=True,
            standalone=True,
        ),
        servers={"wh": FakeServer(second, warehouse, "1.4")},
        working_version="1.4",
    )
    registry = Registry(
        engines={"fake": lambda: check_protocols(engine)},
        stores={"filesystem": filesystem_store},
        runtimes={"fake": lambda _settings: FakeRuntime()},
    )
    merged = Catalog(engine=EngineName("fake"), tables=(*shop().tables, *second.tables))
    groups = (
        "images:\n"
        "  people:\n"
        "    include:\n"
        "      tables: [users]\n"
        "  facts:\n"
        "    include:\n"
        "      tables: [facts]\n"
        "    standalone: true\n"
    )
    spec = TWO_SOURCES.replace("subset:\n  seeds:", "subset:\n  seeds:", 1) + groups
    result = run(tmp_path, registry, spec=spec, lock=merged)
    assert not result.failed(), result.verification
    work = Path(result.work)
    # The users the facts reference are read through the app source's snapshot,
    # into that source's extract for the group.
    pulled = work / "extract" / "groups" / "facts"
    assert sorted(path.name for path in pulled.iterdir()) == ["app"]
    loaded = json.loads((work / "load" / "facts" / "db" / "db.json").read_text("utf-8"))
    assert sorted(int(r["id"]) for r in loaded["public.users"]) == [3, 4]
    assert sorted(int(r["id"]) for r in loaded["warehouse.facts"]) == [1, 2]


def test_one_source_engines_load_one_extract(tmp_path: Path) -> None:
    assert one_extract((tmp_path,)) == tmp_path
    with pytest.raises(EngineError, match="loads one source's extract, not 2"):
        one_extract((tmp_path, tmp_path))


def test_the_newest_version_wins() -> None:
    assert newest(("8.4.3", "8.4.10", "8.0.40")) == "8.4.10"
    assert newest(("16.0.4135.4", "16.0.4135.4")) == "16.0.4135.4"
    with pytest.raises(ValueError, match="no versions"):
        newest(())


def test_transform_gets_the_chunks(tmp_path: Path, registry: Registry, engine: FakeEngine) -> None:
    run(tmp_path / "a", registry, spec=SPEC + "transform:\n  chunk_rows: 2\n")
    (chunked,) = engine.transformations
    assert chunked.chunk_rows == 2
    assert dict(chunked.keys) == {T("public", "users"): "id", T("public", "comments"): "id"}
    run(tmp_path / "b", registry)
    assert engine.transformations[1].chunk_rows == CHUNK_ROWS


def test_a_failed_transform_is_never_packaged_and_starts_again(
    tmp_path: Path, registry: Registry, engine: FakeEngine
) -> None:
    engine.fail_transform = True
    with pytest.raises(Exception, match="transform told to fail"):
        run(tmp_path, registry)
    (generation,) = (tmp_path / "work" / "shop").iterdir()
    transformed = generation / "transform" / "all"
    # The adapter wrote part of its copy, but no manifest says the stage finished.
    assert (transformed / "db" / "db.json").is_file()
    assert not (transformed / "manifest.json").exists()
    with pytest.raises(RunError, match="stage transform has to run"):
        run(tmp_path, registry, resume=Generation(generation.name), stages=(Stage.PACKAGE,))
    engine.fail_transform = False
    resumed = run(tmp_path, registry, resume=Generation(generation.name))
    assert statuses(resumed)["load/all"] == "reused"
    assert statuses(resumed)["transform/all"] == "ran"
    users = stored_rows(tmp_path, resumed)["public.users"]
    assert all(
        str(u["email"]).endswith(("example.com", "example.net", "example.org")) for u in users
    )


BEFORE_STORE = (
    Stage.PLAN,
    Stage.EXTRACT,
    Stage.LOAD,
    Stage.TRANSFORM,
    Stage.PACKAGE,
    Stage.VERIFY,
)


def test_store_refuses_a_directory_another_generation_took(
    tmp_path: Path, registry: Registry
) -> None:
    built = run(tmp_path, registry, stages=BEFORE_STORE)
    # Another machine's build started in the same second on the same server and
    # stored first, after this one chose the name.
    done = run(tmp_path / "other", registry)
    (theirs,) = done.images
    values = images.LayoutValues(
        spec=SpecName("shop"),
        group=GroupName("all"),
        engine=EngineName("fake"),
        line="1",
        version="1.0",
        generation=built.generation,
    )
    directory, _ = images.generation_names(Layout(), values, {})
    foreign = theirs.model_copy(
        update={
            "identity": theirs.identity.model_copy(
                update={"generation": Generation("0000000000000002"), "directory": directory}
            )
        }
    )
    store = FilesystemStore(tmp_path / "store")
    store.put_bytes(foreign.identity.summary_key(), foreign.model_dump_json().encode())
    with pytest.raises(RunError, match="already holds generation 0000000000000002 in"):
        run(tmp_path, registry, resume=built.generation)
    assert store.list(f"{foreign.identity.location()}/") == [foreign.identity.summary_key()]


def test_every_name_of_a_generation_shows_its_start_time(
    tmp_path: Path, registry: Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    layout = 'layout:\n  directory: "%{spec}-%{time}-%{version}"\n  file: "%{time}-%{file}"\n'
    built = run(tmp_path, registry, spec=SPEC + layout, stages=BEFORE_STORE)
    started = images.generation_time(built.generation)
    assert started is not None
    stamp = started.strftime("%Y%m%dT%H%M%SZ")
    # Hours pass before the files are stored, and the spec's layout changes:
    # every file still carries the names chosen when the generation was packaged.
    real = time.time_ns
    monkeypatch.setattr(time, "time_ns", lambda: real() + 5 * 3600 * 10**9)
    changed = layout.replace("%{time}-%{file}", "later-%{time}-%{file}")
    done = run(tmp_path, registry, spec=SPEC + changed, resume=built.generation)
    (summary,) = done.images
    assert summary.identity.directory == f"shop-{stamp}-1.0"
    assert summary.identity.file_prefix == f"{stamp}-"
    keys = FilesystemStore(tmp_path / "store").list(f"{summary.identity.location()}/")
    assert [key.rsplit("/", 1)[1] for key in keys] == [
        f"{stamp}-{name}"
        for name in ("logical.tar.gz", "physical.tar.gz", "summary.json", "verify.json")
    ]


def test_a_resumed_build_on_another_server_version_is_refused(
    tmp_path: Path, registry: Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = run(tmp_path, registry)
    (summary,) = first.images

    def newer(_self: object) -> str:
        return "1.1"

    monkeypatch.setattr("fake_engine.FakeWorking.server_version", newer)
    with pytest.raises(RunError, match=f"already stored as {summary.identity.location()}"):
        run(tmp_path, registry, resume=first.generation)
