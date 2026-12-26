"""An isolated tray attaches to one local host. No real keyring or desktop access."""

import json
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from tools import desktop_tray as tray
from tools.install_binding import INSTALL_SCHEMA, RUNTIME_SCHEMA, binding_for_runtime, new_install_binding, validated_host_id


@pytest.fixture
def desktop(tmp_path, monkeypatch):
    if not validated_host_id():
        monkeypatch.setattr("platform.node", lambda: "tray-fixture")
    root = tmp_path.resolve()
    module = root / "modules" / tray.TRAY
    package = module / "src" / "ellmos_tray"
    package.mkdir(parents=True)
    (package / "__init__.py").touch()
    (package / "__main__.py").write_text(
        "import json,os,sys,time\n"
        "with open('started.json','w') as f: json.dump([sys.argv[1:],os.getenv('OCEAN_RUNTIME_TOKEN')],f)\n"
        "if os.path.exists('stay'): time.sleep(20)\n", encoding="utf-8")
    (module / "ellmos-module.v2.json").write_text(json.dumps({
        "schema": "ellmos.module.v2", "id": tray.TRAY, "provides": ["system-tray"],
    }), encoding="utf-8")

    def git(*args):
        return subprocess.check_output(["git", *args], cwd=module, text=True).strip()

    git("init", "-q")
    git("remote", "add", "origin", tray.REPOSITORY)
    git("add", ".")
    git("-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "--no-gpg-sign", "-qm", "test")
    binding = {
        "catalog_id": tray.TRAY, "placement_id": tray.TRAY, "provider_manifest": "ellmos-module.v2.json",
        "repository": tray.REPOSITORY, "commit": git("rev-parse", "HEAD"), "provider_verified": True,
        "required_provides": ["system-tray"],
    }
    binding["verification"] = tray.verify_bound_provider(module, binding)
    component = {
        "ref": "module:ellmos-tray", "kind": "module", "status": "resolved", "requirement": "optional",
        "detail": {"catalog_id": tray.TRAY, "local_path": str(module), "binding": binding},
    }
    install = {
        "schema": INSTALL_SCHEMA, "workspace": str(root), "binding": new_install_binding(),
        "plan": {"runtime": {"id": "mile201"}, "transaction": {"components": [component]}},
    }
    raw = json.dumps(install).encode()
    (root / tray.INSTALL_STATE).write_bytes(raw)
    origin = "http://127.0.0.1:49123"
    spec = {
        "schema": "ellmos.open-ocean-runtime-spec.v1",
        "runtime_id": "mile201", "instance_id": str(uuid.uuid4()), "install_binding": binding_for_runtime(install, raw, root),
        "runtime_url": origin, "health_url": origin + "/health", "bind": {"host": "127.0.0.1", "port": 49123},
    }
    (root / tray.RUNTIME_SPEC).write_text(json.dumps(spec), encoding="utf-8")
    state = {**spec, "schema": RUNTIME_SCHEMA, "status": "running", "child_pid": 123,
             "control": {"host": "127.0.0.1", "port": 49000, "token": "dummy"}}
    (root / tray.RUNTIME_STATE).write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr(tray, "workspace_python", lambda _: Path(sys.executable))
    monkeypatch.setattr(tray, "_desktop", lambda: True)
    monkeypatch.setenv("OCEAN_RUNTIME_TOKEN", "test")
    original = subprocess.run

    def run(command, **kw):
        if command[0] == sys.executable and command[-1].startswith("import pystray"):
            return subprocess.CompletedProcess(command, 0)
        return original(command, **kw)

    monkeypatch.setattr(subprocess, "run", run)

    def local(port, path, headers):
        if path == "/health":
            assert port == 49123 and headers == {}
            return {"status": "ok", "service": "mile201"}
        assert port == 49000 and path == "/status" and headers == {"Authorization": "Bearer dummy"}
        return {"status": "running", "child_pid": 123, "returncode": None}

    monkeypatch.setattr(tray, "_local_json", local)
    return root


def test_preflight_then_attach_only_to_the_verified_port(desktop):
    assert tray.attach(desktop, start=False) == 0
    assert not (desktop / "started.json").exists()
    assert tray.attach(desktop, start=True) == 0
    assert json.loads((desktop / "started.json").read_text()) == [
        ["--brand", "mile201", "--mile201-origin", "http://127.0.0.1:49123", "--idle-worker", "off"], None,
    ]


def test_replaced_instance_ends_only_the_owned_child(desktop, monkeypatch):
    (desktop / "stay").touch()
    original = tray._running
    children = []
    popen = subprocess.Popen

    def observe(command, **kw):
        child = popen(command, **kw)
        if tray.ENTRY in command:
            children.append(child)
        return child

    def replaced(workspace, state):
        if children:
            (workspace / tray.RUNTIME_STATE).write_text(json.dumps({**state, "instance_id": str(uuid.uuid4())}))
        return original(workspace, state)

    monkeypatch.setattr(subprocess, "Popen", observe)
    monkeypatch.setattr(tray, "_running", replaced)
    assert tray.attach(desktop, start=True) == 0
    assert len(children) == 1 and children[0].poll() is not None
    assert (desktop / "started.json").is_file()


def test_missing_optional_component_cannot_fall_back_to_another_installation(desktop):
    data = json.loads((desktop / tray.INSTALL_STATE).read_bytes())
    data["plan"]["transaction"]["components"] = []
    with pytest.raises(tray.TrayUnavailable):
        tray._source(desktop, data)


@pytest.mark.parametrize("reason", ["headless", "environment", "generation", "provider", "origin", "process"])
def test_failed_checks_never_start_the_tray(desktop, monkeypatch, reason):
    if reason == "headless":
        monkeypatch.setattr(tray, "_desktop", lambda: False)
    elif reason == "environment":
        monkeypatch.setattr(tray, "workspace_python", lambda _: None)
    elif reason == "generation":
        receipt = desktop / tray.INSTALL_STATE
        receipt.write_bytes(receipt.read_bytes() + b" ")
    elif reason == "provider":
        (desktop / "modules" / tray.TRAY / "extra").touch()
    elif reason == "origin":
        path = desktop / tray.RUNTIME_STATE
        path.write_text(path.read_text().replace("127.0.0.1", "example.invalid"))
    else:
        monkeypatch.setattr(tray, "_running", lambda *_: False)
    with pytest.raises((tray.TrayUnavailable, tray.FetchError)):
        tray.attach(desktop, start=True)
    assert not (desktop / "started.json").exists()
