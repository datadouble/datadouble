# Copyright (c) 2026- Tight Line LLC
# SPDX-License-Identifier: MIT

"""The Kubernetes container runtime, with a stand-in kubectl that runs pods as local processes.

The stand-in keeps each pod's manifest beside it, runs the pod's command under
a small supervisor that records its exit code, answers readiness probes by
running them, and treats ``kill -TERM 1`` as a signal to the supervisor.
"""

import json
import os
import secrets
import sys
import tempfile
from pathlib import Path

import pytest
from pydantic import JsonValue

import datadouble_kubernetes as kubernetes_module
from datadouble.runtime import Container, ContainerError, server_name
from datadouble.secrets import SecretError
from datadouble.settings import SettingsError
from datadouble_kubernetes import Kubectl
from datadouble_kubernetes.runtime import (
    KubernetesRuntime,
    KubernetesRuntimeSettings,
    kubernetes_runtime,
)

SUPERVISOR = """
import signal, subprocess, sys
from pathlib import Path
pod = Path(sys.argv[1])
manifest = __import__("json").loads((pod / "manifest.json").read_text())
env = {"PATH": "/usr/bin:/bin"}
for item in manifest["spec"]["containers"][0]["env"]:
    if "value" in item:
        env[item["name"]] = item["value"]
    else:
        ref = item["valueFrom"]["secretKeyRef"]
        secret_file = pod.parent / ("secret-" + ref["name"] + ".json")
        secret = __import__("json").loads(secret_file.read_text())
        env[item["name"]] = secret["stringData"][ref["key"]]
with open(pod / "log", "w") as log:
    command = manifest["spec"]["containers"][0]["command"]
    child = subprocess.Popen(command, env=env, stdout=log, stderr=log)
    signal.signal(signal.SIGTERM, lambda *_: child.send_signal(signal.SIGTERM))
    code = child.wait()
# Renamed into place, so nobody reads it between its creation and its writing.
(pod / "exiting").write_text(str(code))
(pod / "exiting").rename(pod / "exit")
"""

FAKE_KUBECTL = """
import json, os, signal, subprocess, sys, time
from pathlib import Path
root = Path(sys.argv[0]).parent / "cluster"
root.mkdir(exist_ok=True)
options = [a for a in sys.argv[1:] if a.startswith(("--kubeconfig=", "--context="))]
args = [a for a in sys.argv[1:] if not a.startswith("--namespace") and a not in options]
call = {"verb": args[0]}
for option in options:
    name, value = option[2:].split("=", 1)
    call[name] = Path(value).read_text() if name == "kubeconfig" else value
with (root.parent / "calls.jsonl").open("a") as calls:
    calls.write(json.dumps(call) + "\\n")
if (root / "fail").exists():
    sys.stderr.write("error: the server is on fire\\n")
    sys.exit(1)
verb = args[0]
if verb == "config":
    print(os.environ.get("FAKE_KUBECONFIG_NAMESPACE", ""))
elif verb == "create":
    obj = json.load(sys.stdin)
    name = obj["metadata"]["name"]
    taken = root / ("secret-" + name + ".json") if obj["kind"] == "Secret" else root / name
    if taken.exists():
        kind = obj["kind"].lower() + "s"
        sys.stderr.write(f'Error from server (AlreadyExists): {kind} "{name}" already exists\\n')
        sys.exit(1)
    if obj["kind"] == "Secret":
        (root / ("secret-" + name + ".json")).write_text(json.dumps(obj))
    else:
        pod = root / name
        pod.mkdir()
        (pod / "manifest.json").write_text(json.dumps(obj))
        image = obj["spec"]["containers"][0]["image"]
        if image not in ("missing", "pending"):
            process = subprocess.Popen(
                [sys.executable, str(root.parent / "supervisor.py"), str(pod)],
                start_new_session=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            (pod / "pid").write_text(str(process.pid))
    print(obj["kind"].lower() + "/" + name + " created")
elif verb == "get" and args[1] == "pod":
    pod = root / args[2]
    manifest = json.loads((pod / "manifest.json").read_text())
    main = manifest["spec"]["containers"][0]
    status = {"podIP": "127.0.0.1"}
    if main["image"] == "pending" and not (pod / "seen").exists():
        (pod / "seen").write_text("")
    elif main["image"] in ("missing", "pending"):
        waiting = {"waiting": {"reason": "ErrImagePull"}}
        status["containerStatuses"] = [{"state": waiting, "ready": False}]
    elif (pod / "exit").exists():
        code = int((pod / "exit").read_text())
        terminated = {"terminated": {"exitCode": code}}
        status["containerStatuses"] = [{"state": terminated, "ready": False}]
    else:
        probe = main.get("readinessProbe", {}).get("exec", {}).get("command")
        ready = bool(probe) and subprocess.run(probe).returncode == 0
        status["containerStatuses"] = [{"state": {"running": {}}, "ready": ready}]
    print(json.dumps({"status": status}))
elif verb == "get" and args[1] == "pods":
    found = [p / "manifest.json" for p in root.iterdir()]
    items = [json.loads(m.read_text()) for m in found if m.exists()]
    print(json.dumps({"items": items}))
elif verb == "exec":
    pod = root / args[1]
    command = args[args.index("--") + 1:]
    if command == ["sh", "-c", "kill -TERM 1"]:
        if (pod / "pid").exists():
            os.kill(int((pod / "pid").read_text()), signal.SIGTERM)
    else:
        result = subprocess.run(command, capture_output=True, text=True)
        sys.stdout.write(result.stdout)
        sys.stderr.write(result.stderr)
        sys.exit(result.returncode)
elif verb == "delete":
    kind, name = args[1], args[2]
    with (root.parent / "deletes.jsonl").open("a") as deletes:
        deletes.write(json.dumps(args) + "\\n")
    if kind == "secret":
        (root / ("secret-" + name + ".json")).unlink(missing_ok=True)
    else:
        pod = root / name
        if (pod / "pid").exists():
            try:
                os.killpg(int((pod / "pid").read_text()), signal.SIGKILL)
            except ProcessLookupError:
                pass
        if pod.exists():
            for item in pod.iterdir():
                item.unlink()
            pod.rmdir()
elif verb == "logs":
    log = root / args[1] / "log"
    print(log.read_text() if log.exists() else "", end="")
elif verb == "port-forward":
    name = args[1].split("/")[1]
    if (root / "no-forward").exists():
        print("error: no", flush=True)
        sys.exit(1)
    print("Forwarding from 127.0.0.1:" + args[2][1:] + " -> " + args[2][1:], flush=True)
    time.sleep(3600)
"""

LOOP = "trap 'exit 0' TERM; touch {ready}; while :; do sleep 0.1; done"


@pytest.fixture
def cluster(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    script = tmp_path / "kubectl"
    script.write_text(f"#!{sys.executable}\n{FAKE_KUBECTL}", encoding="utf-8")
    script.chmod(0o755)
    (tmp_path / "supervisor.py").write_text(SUPERVISOR, encoding="utf-8")
    monkeypatch.setenv("DATADOUBLE_KUBECTL", str(script))
    return tmp_path / "cluster"


def runtime(tmp_path: Path, **settings: JsonValue) -> KubernetesRuntime:
    made = kubernetes_runtime({"claim": "work", "mount": str(tmp_path), **settings})
    assert isinstance(made, KubernetesRuntime)
    return made


def server(tmp_path: Path, script: str | None = None, image: str = "postgres:18") -> Container:
    ready = tmp_path / "ready"
    ready.unlink(missing_ok=True)
    return Container(
        image=image,
        command=("sh", "-c", script or LOOP.format(ready=ready)),
        owner=tmp_path / "load",
        mounts=(tmp_path / "load",),
        port=5432,
        ready=("test", "-f", str(ready)),
    )


def manifests(cluster: Path) -> list[dict[str, dict[str, str]]]:
    return [
        json.loads((pod / "manifest.json").read_text())
        for pod in cluster.iterdir()
        if (pod / "manifest.json").exists()
    ]


def images(cluster: Path) -> list[tuple[str, str]]:
    """Each pod's name and image."""
    found: list[tuple[str, str]] = []
    for pod in cluster.iterdir():
        if (pod / "manifest.json").exists():
            manifest = json.loads((pod / "manifest.json").read_text())
            found.append((manifest["metadata"]["name"], manifest["spec"]["containers"][0]["image"]))
    return found


def test_jobs(tmp_path: Path, cluster: Path) -> None:
    made = runtime(tmp_path, node="worker-1", image_pull_secrets=["registry"])
    done = made.run(
        Container(
            image="postgres:18",
            command=("sh", "-c", 'echo "$MODE $TOKEN"; echo warn >&2; exit 3'),
            owner=tmp_path / "extract",
            mounts=(tmp_path / "extract",),
            env={"MODE": "plain"},
            secrets={"TOKEN": "s3cret"},
        )
    )
    assert (done.status, done.stdout, done.stderr) == (3, "plain s3cret\n", "warn\n")
    assert list(cluster.iterdir()) == []
    assert not (tmp_path / "extract").exists() or not any((tmp_path / "extract").iterdir())


def test_the_namespace_is_kubectl_s_when_left_out(
    tmp_path: Path, cluster: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    container = Container(image="postgres:18", command=("true",), owner=tmp_path)
    account = tmp_path / "namespace"
    account.write_text("shop-staging\n", encoding="utf-8")
    monkeypatch.setattr(kubernetes_module, "SERVICE_ACCOUNT_NAMESPACE", account)
    monkeypatch.delenv("KUBECONFIG", raising=False)
    inside = runtime(tmp_path)
    metadata = inside.manifest("p", container, ["run"])["metadata"]
    assert isinstance(metadata, dict)
    assert metadata["namespace"] == "shop-staging"
    assert inside.namespace == "shop-staging"
    # kubectl treats an empty KUBECONFIG as unset.
    monkeypatch.setenv("KUBECONFIG", "")
    assert runtime(tmp_path).namespace == "shop-staging"
    monkeypatch.setenv("KUBECONFIG", str(tmp_path / "config"))
    monkeypatch.setenv("FAKE_KUBECONFIG_NAMESPACE", "team")
    assert runtime(tmp_path).namespace == "team"
    monkeypatch.setenv("FAKE_KUBECONFIG_NAMESPACE", "")
    assert runtime(tmp_path).namespace == "default"
    cluster.mkdir(exist_ok=True)
    (cluster / "fail").write_text("", encoding="utf-8")
    with pytest.raises(ContainerError, match="current context of the kubeconfig KUBECONFIG names"):
        _ = runtime(tmp_path).namespace
    assert runtime(tmp_path, namespace="dd").namespace == "dd"
    (cluster / "fail").unlink()
    # A kubeconfig in the settings drives another cluster: its context names the
    # namespace, never the pod's own service account.
    monkeypatch.delenv("KUBECONFIG")
    monkeypatch.setenv("FAKE_KUBECONFIG_NAMESPACE", "elsewhere")
    monkeypatch.setenv("SHOP_KUBECONFIG", "apiVersion: v1\nkind: Config")
    remote = runtime(tmp_path, kubeconfig={"env": "SHOP_KUBECONFIG"})
    assert remote.namespace == "elsewhere"
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.delenv("DATADOUBLE_KUBECTL")
    monkeypatch.setenv("PATH", str(empty))
    with pytest.raises(ContainerError, match="kubectl was not found"):
        _ = runtime(tmp_path, kubeconfig={"env": "SHOP_KUBECONFIG"}).namespace


def test_manifests(tmp_path: Path) -> None:
    made = runtime(tmp_path, node="worker-1", image_pull_secrets=["registry"], namespace="dd")
    container = Container(
        image="postgres:18", command=("true",), owner=tmp_path, env={"A": "b"}, secrets={"K": "v"}
    )
    pod = made.manifest("p", container, ["run"])
    assert pod["metadata"] == {
        "name": "p",
        "namespace": "dd",
        "labels": {"datadouble.dev/runtime": "true"},
        "annotations": {"datadouble.dev/owner": str(tmp_path)},
    }
    assert pod["spec"] == {
        "restartPolicy": "Never",
        "terminationGracePeriodSeconds": 300,
        "securityContext": {"runAsUser": os.getuid(), "runAsGroup": os.getgid()},
        "volumes": [{"name": "work", "persistentVolumeClaim": {"claimName": "work"}}],
        "containers": [
            {
                "name": "main",
                "image": "postgres:18",
                "command": ["run"],
                "env": [
                    {"name": "A", "value": "b"},
                    {"name": "K", "valueFrom": {"secretKeyRef": {"name": "p", "key": "K"}}},
                ],
                "volumeMounts": [{"name": "work", "mountPath": str(tmp_path)}],
            }
        ],
        "imagePullSecrets": [{"name": "registry"}],
        "nodeSelector": {"kubernetes.io/hostname": "worker-1"},
    }


def test_placement(tmp_path: Path) -> None:
    tolerations: JsonValue = [
        {"key": "pool", "operator": "Equal", "value": "batch", "effect": "NoSchedule"},
        {"key": "node.kubernetes.io/unreachable", "effect": "NoExecute", "tolerationSeconds": 30},
    ]
    made = runtime(
        tmp_path,
        namespace="dd",
        node="worker-3",
        node_selector={"pool": "batch"},
        tolerations=tolerations,
    )
    container = Container(image="postgres:18", command=("true",), owner=tmp_path)
    spec = made.manifest("p", container, ["run"])["spec"]
    assert isinstance(spec, dict)
    assert spec["nodeSelector"] == {"kubernetes.io/hostname": "worker-3", "pool": "batch"}
    assert spec["tolerations"] == tolerations
    bare = runtime(tmp_path, namespace="dd").manifest("p", container, ["run"])["spec"]
    assert isinstance(bare, dict)
    assert "nodeSelector" not in bare
    assert "tolerations" not in bare
    with pytest.raises(SettingsError, match="node is worker-3, but node_selector's"):
        runtime(tmp_path, node="worker-3", node_selector={"kubernetes.io/hostname": "worker-4"})
    with pytest.raises(SettingsError, match=r"tolerations\.0\.effect: Input should be"):
        runtime(tmp_path, tolerations=[{"key": "pool", "effect": "Sometimes"}])


def test_other_claims_are_only_for_ci_init(tmp_path: Path) -> None:
    claims: JsonValue = [{"claim": "shop-export", "mount": "/export"}]
    made = runtime(tmp_path, namespace="dd", claims=claims)
    container = Container(image="postgres:18", command=("true",), owner=tmp_path)
    pod = made.manifest("p", container, ["run"])
    spec = pod["spec"]
    assert isinstance(spec, dict)
    assert spec["volumes"] == [{"name": "work", "persistentVolumeClaim": {"claimName": "work"}}]
    with pytest.raises(SettingsError, match=r"claims\.0\.claim: Field required"):
        runtime(tmp_path, claims=[{"mount": "/export"}])


def test_job_failures(tmp_path: Path, cluster: Path) -> None:
    made = runtime(tmp_path)
    with pytest.raises(ContainerError, match="missing could not start: ErrImagePull"):
        made.run(Container(image="missing", command=("true",), owner=tmp_path))
    with pytest.raises(ContainerError, match="pending could not start"):
        made.run(Container(image="pending", command=("true",), owner=tmp_path))
    with pytest.raises(ContainerError, match="is not on the work claim"):
        made.run(Container(image="x", command=("true",), owner=tmp_path, mounts=(Path("/etc"),)))
    cluster.mkdir(exist_ok=True)
    (cluster / "fail").write_text("")
    with pytest.raises(ContainerError, match=r"starting x: kubectl create failed: .*on fire"):
        made.run(Container(image="x", command=("true",), owner=tmp_path))


def test_servers(tmp_path: Path, cluster: Path) -> None:
    with runtime(tmp_path).serve(server(tmp_path)) as running:
        assert (running.endpoint.host, running.endpoint.port) == ("127.0.0.1", 5432)
        done = running.execute(["sh", "-c", 'echo "$WORD"'], {"WORD": "inside"})
        assert done.stdout.strip() == "inside"
        assert running.execute(["true"]).status == 0
    assert manifests(cluster) == []
    forwarded = runtime(tmp_path, access="port-forward")
    with forwarded.serve(server(tmp_path)) as running:
        assert (running.endpoint.host, running.endpoint.port) == ("127.0.0.1", 5432)


def test_server_failures(tmp_path: Path, cluster: Path) -> None:
    made = runtime(tmp_path)
    with (
        pytest.raises(ContainerError, match="stopped while starting: going away"),
        made.serve(server(tmp_path, "echo going away; exit 3")),
    ):
        pass
    never = server(tmp_path, "trap 'exit 0' TERM; while :; do sleep 0.1; done")
    with (
        pytest.raises(ContainerError, match="was not ready after 1 seconds"),
        runtime(tmp_path, ready_seconds=1).serve(never),
    ):
        pass
    with (
        pytest.raises(ContainerError, match="missing could not start"),
        made.serve(server(tmp_path, image="missing")),
    ):
        pass
    ready = tmp_path / "ready"
    unclean = server(
        tmp_path, f"trap 'echo bye; exit 4' TERM; touch {ready}; while :; do sleep 0.1; done"
    )
    with pytest.raises(ContainerError, match="exited with status 4: bye"), made.serve(unclean):
        pass
    stubborn = server(tmp_path, f"trap '' TERM; touch {ready}; while :; do sleep 0.1; done")
    with (
        pytest.raises(ContainerError, match="did not stop within 1 seconds"),
        runtime(tmp_path, stop_seconds=1).serve(stubborn),
    ):
        pass
    portless = Container(image="x", command=("true",), owner=tmp_path)
    with pytest.raises(ContainerError, match="needs a port"), made.serve(portless):
        pass
    (cluster / "no-forward").write_text("")
    with (
        pytest.raises(ContainerError, match=r"port-forward to .* failed"),
        runtime(tmp_path, access="port-forward").serve(server(tmp_path)),
    ):
        pass


@pytest.mark.usefixtures("cluster")
def test_server_logs_name_the_exception(tmp_path: Path) -> None:
    script = "echo starting; echo 'java.lang.IllegalStateException: locked' >&2; echo died; exit 1"
    with (
        pytest.raises(
            ContainerError, match=r"stopped while starting: .*IllegalStateException: locked"
        ),
        runtime(tmp_path).serve(server(tmp_path, script)),
    ):
        pass


def late(tmp_path: Path) -> Container:
    """What a killed attempt asked for just before it died: the same paths, another start."""
    return Container(
        image="late",
        command=("sh", "-c", "sleep 30"),
        owner=tmp_path / "load",
        mounts=(tmp_path / "load",),
        secrets={"PASSWORD": "earlier"},
        port=5432,
    )


def test_a_killed_attempts_late_server_is_replaced(tmp_path: Path, cluster: Path) -> None:
    """A pod a killed attempt made under the server's name is deleted before the server starts."""
    made = runtime(tmp_path)
    serving = server(tmp_path)
    with server_name(serving, "work") as name:
        pass
    made.create(name, late(tmp_path), late(tmp_path).command)
    with made.serve(serving) as running:
        assert running.execute(["true"]).status == 0
        assert images(cluster) == [(name, "postgres:18")]
        assert not (cluster / f"secret-{name}.json").exists()
    assert manifests(cluster) == []
    deletes = [json.loads(line) for line in (tmp_path / "deletes.jsonl").read_text().splitlines()]
    assert [
        "delete",
        "pod",
        name,
        "--ignore-not-found",
        "--grace-period=1",
        "--wait=true",
        "--timeout=300s",
    ] in deletes


def test_a_late_server_appearing_while_starting_is_replaced(
    tmp_path: Path, cluster: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The killed attempt's pod may appear between the deletion and the creation."""
    made = runtime(tmp_path)
    serving = server(tmp_path)
    delete = made.delete
    appearances = [1]

    def racing(name: str, *, wait: bool = False) -> None:
        delete(name, wait=wait)
        if wait and appearances:
            appearances.pop()
            made.create(name, late(tmp_path), late(tmp_path).command)

    monkeypatch.setattr(made, "delete", racing)
    with made.serve(serving) as running:
        assert running.execute(["true"]).status == 0
        assert [image for _, image in images(cluster)] == ["postgres:18"]
    # A pod that keeps appearing is not the killed attempt's, so the server fails.
    appearances[:] = [1, 1]
    with (
        pytest.raises(ContainerError, match=r"starting postgres:18: .*AlreadyExists"),
        made.serve(serving),
    ):
        pass
    assert manifests(cluster) == []


def test_release(tmp_path: Path, cluster: Path) -> None:
    made = runtime(tmp_path)
    left = made.serve(server(tmp_path))
    left.__enter__()
    elsewhere = Container(
        image="x",
        command=("sh", "-c", "sleep 30"),
        owner=tmp_path / "other",
        port=1,
        ready=("false",),
    )
    made.create("datadouble-other", elsewhere, elsewhere.command)
    made.release(tmp_path / "load")
    names = [str(m["metadata"]["name"]) for m in manifests(cluster)]
    assert names == ["datadouble-other"]
    with pytest.raises(ContainerError, match="reading the pod"):
        left.__exit__(None, None, None)
    made.delete("datadouble-other")


@pytest.mark.usefixtures("cluster")
def test_kubeconfig_and_context(
    tmp_path: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    private = tmp_path_factory.mktemp("private")  # outside the mount, tmp_path
    monkeypatch.setattr(tempfile, "tempdir", str(private))
    content = f"apiVersion: v1\nkind: Config\ncurrent-context: {secrets.token_hex(8)}"
    monkeypatch.setenv("BUILD_KUBECONFIG", content)
    settings: dict[str, JsonValue] = {"kubeconfig": {"env": "BUILD_KUBECONFIG"}, "context": "ci"}
    done = runtime(tmp_path, **settings).run(
        Container(image="postgres:18", command=("true",), owner=tmp_path / "job")
    )
    assert done.status == 0
    with runtime(tmp_path, access="port-forward", **settings).serve(server(tmp_path)) as running:
        assert running.execute(["true"]).status == 0
        (forwarding,) = private.iterdir()  # port-forward's, while it runs
        assert forwarding.stat().st_mode & 0o777 == 0o700
        assert (forwarding / "kubeconfig").stat().st_mode & 0o777 == 0o600
    made = [json.loads(line) for line in (tmp_path / "calls.jsonl").read_text().splitlines()]
    assert {call["verb"] for call in made} >= {"create", "get", "port-forward", "exec", "delete"}
    assert all(call == {**call, "kubeconfig": content + "\n", "context": "ci"} for call in made)
    assert list(private.iterdir()) == []
    monkeypatch.delenv("BUILD_KUBECONFIG")
    unresolved = runtime(tmp_path, **settings)
    with pytest.raises(SecretError, match="BUILD_KUBECONFIG is not set"):
        unresolved.run(Container(image="x", command=("true",), owner=tmp_path / "again"))
    with (
        pytest.raises(SecretError, match="BUILD_KUBECONFIG is not set"),
        unresolved.serve(server(tmp_path)),
    ):
        pass
    with pytest.raises(SecretError, match="BUILD_KUBECONFIG is not set"):
        unresolved.release(tmp_path)
    assert not (tmp_path / "again").exists()


def test_kubectl_must_be_installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATADOUBLE_KUBECTL", raising=False)
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(ContainerError, match="kubectl was not found"):
        KubernetesRuntime(KubernetesRuntimeSettings(claim="w", mount=tmp_path)).invoke(["version"])


def test_unreadable_statuses() -> None:
    assert KubernetesRuntime.container_state({}) == (None, None, False)
    assert KubernetesRuntime.container_state({"containerStatuses": [1]}) == (None, None, False)


IMAGE = "postgres:18-trixie@sha256:e3d24f6906d0760bf4da0dae872415391ededefad23fd471c47dc53b0ddf3c42"


@pytest.mark.k8s
def test_against_k3s(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Jobs and servers in k3s, sharing files through a claim on the work volume."""
    if not os.environ.get("KUBECONFIG"):
        pytest.skip("no cluster; run with the k8s Compose profile")
    volume = {
        "apiVersion": "v1",
        "kind": "PersistentVolume",
        "metadata": {"name": "datadouble-work"},
        "spec": {
            "storageClassName": "work",
            "capacity": {"storage": "1Gi"},
            "accessModes": ["ReadWriteOnce"],
            "hostPath": {"path": "/work"},
        },
    }
    claim = {
        "apiVersion": "v1",
        "kind": "PersistentVolumeClaim",
        "metadata": {"name": "datadouble-work", "namespace": "default"},
        "spec": {
            "storageClassName": "work",
            "volumeName": "datadouble-work",
            "accessModes": ["ReadWriteOnce"],
            "resources": {"requests": {"storage": "1Gi"}},
        },
    }
    ambient = Kubectl()
    for item in (volume, claim):
        ambient(["apply", "--filename=-"], stdin=json.dumps(item))
    # The runtime reaches the cluster only through its kubeconfig setting.
    context = ambient(["config", "current-context"]).strip()
    monkeypatch.setenv("K3S_KUBECONFIG", Path(os.environ["KUBECONFIG"]).read_text("utf-8"))
    monkeypatch.delenv("KUBECONFIG")
    made = kubernetes_runtime(
        {
            "claim": "datadouble-work",
            "mount": "/work",
            "access": "port-forward",
            "node": "k3s",
            # Placement as the API server takes it: k3s's node is Linux and untainted.
            "node_selector": {"kubernetes.io/os": "linux"},
            "tolerations": [
                {"key": "datadouble.dev/test", "operator": "Exists", "effect": "NoSchedule"}
            ],
            "kubeconfig": {"env": "K3S_KUBECONFIG"},
            "context": context,
        }
    )
    shared = tmp_path / "shared"
    shared.mkdir()
    done = made.run(
        Container(
            image=IMAGE,
            command=("sh", "-c", f'id -u; echo "$TOKEN" > {shared}/out'),
            owner=tmp_path,
            mounts=(shared,),
            secrets={"TOKEN": "s3cret"},
        )
    )
    assert (done.status, done.stdout.strip()) == (0, str(os.getuid()))
    assert (shared / "out").read_text("utf-8") == "s3cret\n"
    ready = shared / "ready"
    serving = Container(
        image=IMAGE,
        command=("sh", "-c", LOOP.format(ready=ready)),
        owner=tmp_path,
        mounts=(shared,),
        port=5432,
        ready=("test", "-f", str(ready)),
    )
    with made.serve(serving) as running:
        assert running.endpoint.host == "127.0.0.1"
        assert running.execute(["sh", "-c", "echo inside"]).stdout.strip() == "inside"
