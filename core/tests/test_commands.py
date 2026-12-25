# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The lock, plan, run and schema commands, through the CLI and the JSON API."""

import hashlib
import io
import json
from pathlib import Path

import pytest
import yaml
from test_jailer import MODEL, model_files
from test_run import SPEC, dataset

from datadouble import api, cli
from datadouble.api import ErrorCode
from datadouble.catalog import CatalogLock, read_lock, write_lock
from datadouble.engine import EngineError
from datadouble.images import unpack
from datadouble.names import TableName
from datadouble.outcome import ExitCode
from datadouble.registry import Registry, RegistryError, installed
from datadouble.run import Run, RunError, RunOptions, Stage
from datadouble.spec import parse_spec
from datadouble.storage import StoreError, filesystem_store
from fake_engine import FakeEngine, FakeRuntime, FakeServer, check_protocols
from fakes import FakeSource, catalog, shop, table


@pytest.fixture
def engine() -> FakeEngine:
    return FakeEngine(catalog=shop(), source=dataset())


@pytest.fixture
def spec_file(tmp_path: Path) -> Path:
    path = tmp_path / "shop.yml"
    path.write_text(SPEC.replace("STORE", str(tmp_path / "store")), encoding="utf-8")
    return path


@pytest.fixture(autouse=True)
def adapters(engine: FakeEngine, monkeypatch: pytest.MonkeyPatch) -> Registry:
    registry = Registry(
        engines={"fake": lambda: check_protocols(engine)},
        stores={"filesystem": filesystem_store},
        runtimes={"fake": lambda _settings: FakeRuntime()},
    )
    monkeypatch.setattr(api, "installed", lambda: registry)
    return registry


def cli_run(*argv: str, stdin: str = "") -> tuple[int, str]:
    out = io.StringIO()
    code = cli.main(list(argv), stdin=io.StringIO(stdin), stdout=out)
    return code, out.getvalue()


def test_schema() -> None:
    code, out = cli_run("schema")
    assert code == ExitCode.SUCCESS
    assert json.loads(out)["title"] == "Datadouble spec"
    code, out = cli_run("--json", "schema")
    assert json.loads(out)["schema"]["title"] == "Datadouble spec"


def test_lock_then_plan_then_run(spec_file: Path, tmp_path: Path) -> None:
    code, out = cli_run("lock", "--spec", str(spec_file))
    assert code == ExitCode.SUCCESS
    assert out.startswith(f"wrote {tmp_path / 'shop.lock'}: 10 tables (sha256:")

    code, out = cli_run("plan", "--spec", str(spec_file))
    assert code == ExitCode.SUCCESS
    assert out.splitlines()[0].startswith("plan for shop: 4 tables, 6 excluded, strategy nested")
    assert out.splitlines()[1] == "  image all: 4 tables"

    work = tmp_path / "work"
    code, out = cli_run("run", "plan,extract", "--spec", str(spec_file), "--work", str(work))
    assert code == ExitCode.SUCCESS
    generation = out.split()[1]
    assert "  plan: ran in" in out

    code, out = cli_run(
        "--json",
        "run",
        ",".join(Stage),
        "--spec",
        str(spec_file),
        "--work",
        str(work),
        "--resume",
        generation,
    )
    response = json.loads(out)
    assert code == ExitCode.SUCCESS
    assert response["result"]["generation"] == generation
    code, out = cli_run(
        "run",
        ",".join(Stage),
        "--spec",
        str(spec_file),
        "--work",
        str(work),
        "--resume",
        generation,
    )
    assert "  verify [all]: passed (locale packs: us)" in out
    assert "  stored filesystem:" in out


def test_run_reports_progress_on_stderr_only(
    spec_file: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cli_run("lock", "--spec", str(spec_file))
    work = str(tmp_path / "work")
    stages = ",".join(Stage)
    code, out = cli_run("--json", "run", stages, "--spec", str(spec_file), "--work", work)
    assert code == ExitCode.SUCCESS
    generation = json.loads(out)["result"]["generation"]
    lines = capsys.readouterr().err.splitlines()
    assert all(line.startswith("[datadouble ") for line in lines)
    text = [line.split("] ", 1)[1] for line in lines]
    assert text[0] == f"shop generation {generation}: started, stages {stages}"
    assert text[-1].startswith(f"shop generation {generation}: finished in ")
    assert text[-1].endswith(", success")
    for label in ("plan", "extract", "load [all]", "transform [all]", "package [all]"):
        assert f"{label}: started" in text
        assert any(t.startswith(f"{label}: finished in ") for t in text)
    assert "package [all]: archiving the physical format" in text
    assert "verify [all]: restoring the logical format" in text
    assert "verify [all]: scanning for personal data, table 1 of 4, public.users" in text

    code, out = cli_run(
        "--json", "run", stages, "--spec", str(spec_file), "--work", work, "--resume", generation
    )
    assert json.loads(out)["result"]["generation"] == generation
    text = [line.split("] ", 1)[1] for line in capsys.readouterr().err.splitlines()]
    assert text[0] == f"shop generation {generation}: started, resumed, stages {stages}"
    assert "load [all]: reused, its inputs are unchanged" in text

    code, out = cli_run("run", "plan", "--spec", str(spec_file), "--work", work, "--quiet")
    assert code == ExitCode.SUCCESS
    assert capsys.readouterr().err == ""
    code, out = cli_run("--dry-run", "run", "plan", "--spec", "s.yml", "--quiet")
    assert json.loads(out)["progress"] is False

    # The JSON API writes progress only when the request asks for it.
    request = {"command": "run", "spec": str(spec_file), "stages": ["plan"], "work": work}
    code, out = cli_run("api", stdin=json.dumps(request))
    assert json.loads(out)["outcome"] == "success"
    assert capsys.readouterr().err == ""
    code, out = cli_run("api", stdin=json.dumps({**request, "progress": True}))
    assert "plan: started" in capsys.readouterr().err


def test_plan_warnings(spec_file: Path) -> None:
    code, out = cli_run("plan", "--spec", str(spec_file), "--strict", "data=off")
    assert code == ExitCode.WARNING
    assert "warning: no catalog lock" in out
    code, out = cli_run(
        "--json",
        "plan",
        "--spec",
        str(spec_file),
        "--strict",
        "data=off",
        "--strategy",
        "keys",
        "--format",
        "logical",
    )
    plan = json.loads(out)["plan"]
    assert (plan["strategy"], plan["formats"]) == ("keys", ["logical"])


def test_run_warnings_and_failures(spec_file: Path, tmp_path: Path) -> None:
    work = str(tmp_path / "work")
    code, out = cli_run(
        "run",
        "plan,extract,load,transform,package,verify,store",
        "--spec",
        str(spec_file),
        "--work",
        work,
        "--strict",
        "data=off",
    )
    assert code == ExitCode.WARNING
    assert "warning: no catalog lock" in out
    spec_file.write_text(spec_file.read_text().replace("anonymize:", "anon_off:"), encoding="utf-8")
    code, out = cli_run("run", "plan,verify", "--spec", str(spec_file), "--work", work)
    assert code == ExitCode.FAILURE
    assert "invalid_spec" not in out


def test_verification_failure_summary(spec_file: Path, tmp_path: Path) -> None:
    text = spec_file.read_text()
    text = text.replace(text[text.index("anonymize:\n") : text.index("store:\n")], "")
    spec_file.write_text(text, encoding="utf-8")
    write_lock(CatalogLock.of(shop()), tmp_path / "shop.lock")
    code, out = cli_run(
        "run", ",".join(Stage), "--spec", str(spec_file), "--work", str(tmp_path / "w")
    )
    assert code == ExitCode.FAILURE
    assert "  verify [all]: FAILED" in out
    assert "    pii-scan public.users.email: 3 value(s) look like email" in out


def test_verification_warnings_are_listed(
    spec_file: Path, tmp_path: Path, engine: FakeEngine
) -> None:
    users = engine.source.rows[TableName.of("public", "users")]
    users[:] = [{**user, "note": json.dumps({"zip": "60601"})} for user in users]
    write_lock(CatalogLock.of(shop()), tmp_path / "shop.lock")
    code, out = cli_run(
        "run", ",".join(Stage), "--spec", str(spec_file), "--work", str(tmp_path / "w")
    )
    assert "  verify [all]: passed (locale packs: us)" in out
    assert "    pii-scan public.users.note$.*: warning: 1 value(s) look like postcode" in out
    assert code != ExitCode.FAILURE


def test_strict_failures_explain_how_to_resolve(
    spec_file: Path, tmp_path: Path, engine: FakeEngine
) -> None:
    write_lock(CatalogLock.of(shop()), tmp_path / "shop.lock")
    engine.catalog = catalog(*shop().tables, table("secrets", ["id"]))
    code, out = cli_run("plan", "--spec", str(spec_file))
    assert code == ExitCode.FAILURE
    assert "error: the plan has 1 problem" in out
    assert "  to resolve public.secrets:" in out
    assert "    - exclude it" in out
    response = api.handle_json(json.dumps({"command": "plan", "spec": str(spec_file)}))
    assert isinstance(response, api.ErrorResponse)
    assert response.strict is not None


def test_dry_run_builds_complete_requests() -> None:
    code, out = cli_run(
        "--dry-run",
        "run",
        "plan, extract",
        "--spec",
        "s.yml",
        "--lock",
        "l.lock",
        "--strict",
        "data=tables",
        "--strict",
        "functions=fail",
        "--strategy",
        "nested",
        "--format",
        "physical",
        "--work",
        "w",
        "--resume",
        "g",
    )
    assert code == ExitCode.SUCCESS
    assert json.loads(out) == {
        "command": "run",
        "spec": "s.yml",
        "lock": "l.lock",
        "strict": {"data": "tables", "functions": "fail"},
        "strategy": "nested",
        "formats": ["physical"],
        "stages": ["plan", "extract"],
        "work": "w",
        "resume": "g",
        "progress": True,
    }
    assert isinstance(api.parse_request(out), api.RunRequest)


def test_minimal_dry_run() -> None:
    _, out = cli_run("--dry-run", "run", "plan", "--spec", "s.yml")
    assert json.loads(out) == {
        "command": "run",
        "spec": "s.yml",
        "stages": ["plan"],
        "progress": True,
    }


def test_removed_tables_have_no_resolutions(spec_file: Path, tmp_path: Path) -> None:
    write_lock(
        CatalogLock.of(catalog(*shop().tables, table("gone", ["id"]))), tmp_path / "shop.lock"
    )
    code, out = cli_run("plan", "--spec", str(spec_file))
    assert code == ExitCode.FAILURE
    assert "table-removed public.gone" in out
    assert "to resolve" not in out


def test_bad_stage_lists_are_usage_errors() -> None:
    for stages in ("plan,nope", ","):
        with pytest.raises(SystemExit) as caught:
            cli_run("run", stages, "--spec", "x")
        assert caught.value.code == ExitCode.USAGE


@pytest.mark.parametrize("setting", ["off", "data=warn", "functions=tables", "rules=off"])
def test_strict_takes_kind_and_level(setting: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        cli_run("plan", "--spec", "x", "--strict", setting)
    assert caught.value.code == ExitCode.USAGE
    assert "give KIND=LEVEL: data=off|tables|columns" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("raw", "location"),
    [
        ('{"command": "run", "spec": "x", "stages": []}', "stages"),
        ('{"command": "plan", "spec": "x", "formats": []}', "formats"),
        ('{"command": "lock"}', "spec"),
    ],
)
def test_request_validation(raw: str, location: str) -> None:
    response = api.handle_json(raw)
    assert isinstance(response, api.ErrorResponse)
    assert [d.location for d in response.details] == [location]


def test_errors_map_to_codes(spec_file: Path, tmp_path: Path) -> None:
    missing = api.handle_json(json.dumps({"command": "plan", "spec": str(tmp_path / "nope.yml")}))
    assert isinstance(missing, api.ErrorResponse)
    assert missing.error is ErrorCode.INVALID_SPEC
    bad = tmp_path / "bad.yml"
    bad.write_text("name: shop\nsources: {app: {engine: nope}}\n", encoding="utf-8")
    response = api.handle_json(json.dumps({"command": "lock", "spec": str(bad)}))
    assert isinstance(response, api.ErrorResponse)
    assert response.error is ErrorCode.ADAPTER_MISSING
    lock = tmp_path / "broken.lock"
    lock.write_text("{}", encoding="utf-8")
    response = api.handle_json(
        json.dumps({"command": "plan", "spec": str(spec_file), "lock": str(lock)})
    )
    assert isinstance(response, api.ErrorResponse)
    assert response.error is ErrorCode.CATALOG_LOCK
    invalid = api.handle_json(json.dumps({"command": "version", "x": 1}))
    assert isinstance(invalid, api.ErrorResponse)
    assert "Extra inputs" in cli.summarize(invalid)


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (EngineError("x"), ErrorCode.ENGINE_FAILED),
        (StoreError("x"), ErrorCode.STORE_FAILED),
        (RunError("x"), ErrorCode.RUN_FAILED),
        (RegistryError("x"), ErrorCode.ADAPTER_MISSING),
    ],
)
def test_run_errors(
    error: Exception,
    code: ErrorCode,
    spec_file: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def explode(_self: Run) -> None:
        raise error

    monkeypatch.setattr(Run, "execute", explode)
    request = {
        "command": "run",
        "spec": str(spec_file),
        "stages": ["plan"],
        "work": str(tmp_path / "work"),
    }
    response = api.handle_json(json.dumps(request))
    assert isinstance(response, api.ErrorResponse)
    assert response.error is code
    assert response.message == "x"


def test_settings_errors(spec_file: Path, tmp_path: Path) -> None:
    write_lock(CatalogLock.of(shop()), tmp_path / "shop.lock")
    spec_file.write_text(
        spec_file.read_text().replace("      path: ", "      route: "), encoding="utf-8"
    )
    response = api.handle_json(
        json.dumps(
            {
                "command": "run",
                "spec": str(spec_file),
                "stages": list(Stage),
                "work": str(tmp_path / "w"),
            }
        )
    )
    assert isinstance(response, api.ErrorResponse)
    assert response.error is ErrorCode.INVALID_SETTINGS
    assert "path: Field required" in response.message


def test_installed_registry() -> None:
    registry = installed()
    assert "filesystem" in registry.stores
    with pytest.raises(RegistryError, match="no engine adapter named 'nope'"):
        Registry(engines={}, stores={}).engine("nope")
    with pytest.raises(RegistryError, match="no store adapter named 'nope'"):
        Registry(engines={}, stores={}).store("nope", {})


def test_required_stage(tmp_path: Path, adapters: Registry) -> None:
    run = Run(parse_spec(SPEC), None, adapters, RunOptions(stages=(Stage.PLAN,), work=tmp_path))
    with pytest.raises(RunError, match="stage verify has not completed"):
        run.required(Stage.VERIFY, None)


def test_import_jailer(spec_file: Path, tmp_path: Path) -> None:
    jm, datamodel = model_files(tmp_path / "jailer")
    output = tmp_path / "subset.yml"
    arguments = ["--model", str(jm), "--datamodel", str(datamodel), "--output", str(output)]
    code, out = cli_run("import-jailer", "--spec", str(spec_file), *arguments)
    assert code == ExitCode.WARNING
    assert out.splitlines()[0] == f"wrote {output} and {tmp_path / 'shop.lock'}"
    assert "  ignored the layout block, which does not choose rows" in out.splitlines()
    written = yaml.safe_load(output.read_text("utf-8"))
    assert written["exclude"] == {"tables": ["public.categories"]}
    assert written["subset"]["seeds"]["public.users"].startswith("(id <= 2")
    # Jailer exports nothing from tables it doesn't reach; the import says so.
    assert written["subset"]["unselected"] == "none"
    plain = MODEL.split("#! block filters")[0]
    jm.write_text(plain, "utf-8")
    code, out = cli_run("import-jailer", "--spec", str(spec_file), *arguments)
    assert code == ExitCode.SUCCESS
    jm.write_text(plain.replace("T.id = 9; ;", "T.id = 9; 5;"), "utf-8")
    code, out = cli_run("--json", "import-jailer", "--spec", str(spec_file), *arguments)
    assert code == ExitCode.FAILURE
    assert json.loads(out)["error"] == ErrorCode.INVALID_SUBSET


def test_unmarked_machines_cannot_read_the_source(
    spec_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("DATADOUBLE_BOUNDARY")
    for command in ("lock", "plan"):
        response = api.handle_json(json.dumps({"command": command, "spec": str(spec_file)}))
        assert isinstance(response, api.ErrorResponse)
        assert response.error is ErrorCode.OUTSIDE_BOUNDARY
        assert "DATADOUBLE_BOUNDARY=inside" in response.message
    monkeypatch.setenv("DATADOUBLE_BOUNDARY", "yes")
    response = api.handle_json(json.dumps({"command": "plan", "spec": str(spec_file)}))
    assert isinstance(response, api.ErrorResponse)
    assert response.error is ErrorCode.OUTSIDE_BOUNDARY


def test_lock_lists_changes(spec_file: Path, tmp_path: Path, engine: FakeEngine) -> None:
    code, out = cli_run("lock", "--spec", str(spec_file))
    assert code == ExitCode.SUCCESS
    assert out.splitlines()[1].startswith("no earlier lock to compare with")
    code, out = cli_run("--json", "lock", "--spec", str(spec_file))
    assert json.loads(out)["changes"] == []
    assert json.loads(out)["changes_file"] is None

    lock = tmp_path / "shop.lock"
    committed = lock.read_bytes()
    engine.catalog = catalog(*shop().tables, table("tags", ["id"]))
    review = tmp_path / "review"
    code, out = cli_run("lock", "--spec", str(spec_file), "--output", str(review))
    assert code == ExitCode.SUCCESS
    assert lock.read_bytes() == committed
    assert out.splitlines()[:5] == [
        out.splitlines()[0],
        f"wrote {review / 'changes.txt'}",
        "3 change(s) from the earlier lock; check new and changed columns for personal data:",
        "  added table public.tags",
        "  added column public.tags.id: integer (integer) not null",
    ]
    assert out.splitlines()[0].startswith(f"wrote {review / 'shop.lock'}: 11 tables")
    assert out.splitlines()[5] == "  added primary-key public.tags: (id)"
    assert (review / "changes.txt").read_text(encoding="utf-8") == "\n".join(
        out.splitlines()[2:6]
    ) + "\n"
    refused = api.handle_json(
        json.dumps({"command": "lock", "spec": str(spec_file), "output": str(tmp_path)})
    )
    assert isinstance(refused, api.ErrorResponse)
    assert refused.error is ErrorCode.CATALOG_LOCK
    assert "holds the current lock" in refused.message
    assert lock.read_bytes() == committed
    assert read_lock(review / "shop.lock").catalog.table(TableName.of("public", "tags"))

    lock.write_text("{}", encoding="utf-8")
    response = api.handle_json(json.dumps({"command": "lock", "spec": str(spec_file)}))
    assert isinstance(response, api.LockResponse)
    assert response.changes is None
    assert response.unreadable is not None
    assert response.unreadable.endswith("is not a valid catalog lock: 2 problem(s)")
    assert "the earlier lock could not be read" in cli.summarize(response)
    assert read_lock(lock).fingerprint == response.fingerprint


def test_lock_output_in_a_dry_run() -> None:
    _, out = cli_run("--dry-run", "lock", "--spec", "s.yml", "--output", "review")
    assert json.loads(out) == {"command": "lock", "spec": "s.yml", "output": "review"}


def test_lock_refuses_sources_sharing_a_database(tmp_path: Path, engine: FakeEngine) -> None:
    engine.servers["empty"] = FakeServer(catalog(), FakeSource(rows={}), namespaces=("public",))
    spec = tmp_path / "two.yml"
    spec.write_text(
        "name: shop\nsources: {app: {engine: fake}, other: {engine: fake,"
        " connection: {server: empty}}}\n",
        encoding="utf-8",
    )
    response = api.handle_json(json.dumps({"command": "lock", "spec": str(spec)}))
    assert isinstance(response, api.ErrorResponse)
    assert response.error is ErrorCode.PLAN_FAILED
    assert response.details[0].problem.startswith("public is in sources app and other;")
    assert not (tmp_path / "two.lock").exists()


def test_an_extending_spec_has_its_own_lock_and_records_its_files(
    spec_file: Path, tmp_path: Path
) -> None:
    micro = tmp_path / "shop-micro.yml"
    micro.write_text(
        "extends: shop.yml\nname: shop-micro\nsubset:\n  seeds:\n    users: id <= 1\n",
        encoding="utf-8",
    )
    code, out = cli_run("lock", "--spec", str(micro))
    assert code == ExitCode.SUCCESS, out
    assert out.startswith(f"wrote {tmp_path / 'shop-micro.lock'}: ")
    assert not (tmp_path / "shop.lock").exists()
    review = tmp_path / "review"
    code, out = cli_run("lock", "--spec", str(micro), "--output", str(review))
    assert code == ExitCode.SUCCESS, out
    assert sorted(p.name for p in review.iterdir()) == ["changes.txt", "shop-micro.lock"]

    layers = [
        {
            "path": "shop.yml",
            "digest": "sha256:" + hashlib.sha256(spec_file.read_bytes()).hexdigest(),
        },
        {
            "path": "shop-micro.yml",
            "digest": "sha256:" + hashlib.sha256(micro.read_bytes()).hexdigest(),
        },
    ]
    code, out = cli_run("--json", "plan", "--spec", str(micro))
    assert code == ExitCode.SUCCESS, out
    planned = json.loads(out)["plan"]
    assert planned["spec"] == "shop-micro"
    assert planned["spec_layers"] == layers
    assert planned["strict"] is not None

    work = tmp_path / "work"
    code, out = cli_run("--json", "run", ",".join(Stage), "--spec", str(micro), "--work", str(work))
    assert code == ExitCode.SUCCESS, out
    result = json.loads(out)["result"]
    plan_file = work / "shop-micro" / result["generation"] / "plan" / "plan.json"
    assert json.loads(plan_file.read_text())["spec_layers"] == layers
    (summary,) = result["images"]
    _, manifest = unpack(tmp_path / "store" / summary["archives"][0]["key"], tmp_path / "unpacked")
    assert json.loads(manifest)["spec_layers"] == layers

    # The base spec doesn't read shop-micro.lock: it needs its own.
    code, out = cli_run("plan", "--spec", str(spec_file))
    assert code == ExitCode.FAILURE
    assert "without a catalog lock" in out
    cli_run("lock", "--spec", str(spec_file))
    code, out = cli_run("--json", "plan", "--spec", str(spec_file))
    assert code == ExitCode.SUCCESS, out
    assert json.loads(out)["plan"]["spec_layers"] == [layers[0]]
