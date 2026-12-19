"""``ocean update``: real git pins, real journal and file swaps; only the host process and pip are faked."""
from __future__ import annotations

import json
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

from tools import desktop_update as promotion
from tools import mile201_update as update
from tools import ocean_lifecycle as lifecycle
from tools import ocean_pyenv as pyenv
from tools.install_binding import INSTALL_SCHEMA, RUNTIME_SCHEMA

INSTALLED_PORT, USED_PORT = 18761, 18762
ROOT = Path(__file__).resolve().parents[1]


def _git(*args: str, cwd: Path) -> str:
    identity = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "init.defaultBranch=main"]
    return subprocess.run(["git", *identity, *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


def _transaction(workspace: Path, version: str) -> dict:
    """What a successful ``up`` transaction leaves behind: one pinned checkout, the log and the report."""
    root = workspace.resolve() / "modules" / "mile201"
    root.mkdir(parents=True)
    (root / "ellmos-module.v2.json").write_text(
        json.dumps({"schema": "ellmos.module.v2", "id": "mile201", "provides": ["runtime.host"]}), encoding="utf-8")
    (root / "pyproject.toml").write_text('[build-system]\nrequires = ["hatchling"]\n', encoding="utf-8")
    (root / "version.txt").write_text(version, encoding="utf-8")
    _git("init", cwd=root)
    _git("remote", "add", "origin", lifecycle.MILE201_REPOSITORY, cwd=root)
    _git("add", ".", cwd=root)
    _git("commit", "-m", version, cwd=root)
    binding = {
        "catalog_id": "mile201", "placement_id": "mile201", "repository": lifecycle.MILE201_REPOSITORY,
        "commit": _git("rev-parse", "HEAD", cwd=root), "provider_manifest": "ellmos-module.v2.json",
        "required_provides": ["runtime.host"], "provider_verified": True,
    }
    binding["verification"] = lifecycle.verify_bound_provider(root, binding)
    (workspace / "ocean-dev.activation-log.json").write_text(json.dumps({"entries": []}), encoding="utf-8")
    return {
        "composition": {"id": "marker"}, "source_pins": {"content_hash": version}, "fetch": [], "activate": [],
        "components": [{
            "kind": "module", "ref": "module:mile201", "status": "resolved", "requirement": "required",
            "detail": {
                "catalog_id": "mile201", "local_path": str(root), "package": "mile201", "provides": ["runtime.host"],
                "entrypoints": {"service": "mile201 serve"}, "binding": binding,
            },
        }],
    }


def _version(workspace: Path) -> str:
    return (workspace / "modules" / "mile201" / "version.txt").read_text(encoding="utf-8")


def _fake_environment(env_dir: Path, content: str) -> None:
    env_dir.mkdir()
    (env_dir / "pyvenv.cfg").write_text(f"executable = {sys.executable}\n", encoding="utf-8")
    (env_dir / "content.txt").write_text(content, encoding="utf-8")
    (env_dir / pyenv.RECEIPT).write_text(json.dumps({
        "schema": pyenv.RECEIPT_SCHEMA, "lock_sha256": "0" * 64, "interpreter": str(pyenv._env_python(env_dir)),
    }), encoding="utf-8")
    if os.name != "nt":
        (env_dir / "python-link").symlink_to(sys.executable)  # every POSIX venv has one


def _patch(setter, *, events: list[str], broken: str = "", kill_at: str = "") -> None:
    """Replace the host process, the download and pip. ``kill_at`` ends this process without any cleanup."""
    def die(point: str) -> None:
        if point == kill_at:
            os._exit(9)

    def start(provider, _components, workspace, _manifest, *, host, port, install_binding, startup_timeout, **_options):
        version = _version(workspace)
        assert version == "new" or startup_timeout >= lifecycle.DEFAULT_HEALTH_TIMEOUT
        database = workspace / "state" / "mile201.db"
        database.write_bytes(database.read_bytes() + f"|{version} started".encode())
        if broken == "start" and version == "new":
            raise lifecycle.LifecycleError("the new host does not become healthy")
        state = {
            "schema": RUNTIME_SCHEMA, "status": "running", "runtime_id": provider.id, "instance_id": str(uuid.uuid4()),
            "runtime_url": f"http://{host}:{port}", "health_url": f"http://{host}:{port}/health",
            "install_binding": install_binding,
        }
        (workspace / lifecycle.RUNTIME_STATE).write_text(json.dumps(state), encoding="utf-8")
        (workspace / lifecycle.RUNTIME_SPEC).write_text(json.dumps({"bind": {"host": host, "port": port}}), encoding="utf-8")
        events.append(f"start {version} {port}")
        return state

    def control(runtime, action):
        workspace = Path(os.environ["TEST_UPDATE_WORKSPACE"])
        if action == "stop":
            (workspace / lifecycle.RUNTIME_STATE).write_text(json.dumps({**runtime, "status": "stopped"}), encoding="utf-8")
            events.append("stop")
        return {"status": "running"}

    def download(*, modules_catalog, transaction_options):
        events.append("download")
        candidate = transaction_options["workspace"]
        report = _transaction(candidate, "new")
        die("download")
        if broken == "download":
            raise lifecycle.LifecycleError("network unreachable")
        if broken == "pin":
            (candidate / "modules" / "mile201" / "version.txt").write_text("other", encoding="utf-8")
        return report, {}, ""

    def environment(workspace, *, lock_path, lock_sha256, python, wheelhouse, apply=False):
        pyenv.module_sources(workspace)
        events.append("environment" if apply else "environment check")
        if apply:
            _fake_environment(workspace / "pyenv", "new")
            die("environment")
            if broken == "environment":
                raise pyenv.PyenvError("package index unreachable")

    save = promotion._save_journal

    def save_journal(path, journal):
        save(path, journal)
        die(journal["phase"])

    setter(lifecycle, "_start_runtime_locked", start)
    setter(lifecycle, "_control_request", control)
    setter(lifecycle, "_health", lambda _url: True)
    setter(lifecycle, "_tcp_endpoint_open", lambda *_args: False)  # a refused loopback connect takes 2 s on Windows
    setter(lifecycle, "_run_transaction_with_catalog_capture", download)
    setter(update, "ensure_env", environment)
    setter(update, "read_lock", lambda *_args: None)
    setter(promotion, "_save_journal", save_journal)


def _update(workspace: Path, **options):
    unused = workspace.parent / "unused.json"
    return update.update_from_paths(**{
        "workspace": workspace, "bundles_root": workspace.parent, "system_manifest": unused, "modules_catalog": unused,
        "skills_registry": unused, "source_pins": unused, "lock": unused, "lock_sha256": "1" * 64, "apply": True, **options,
    })


def _user_data(workspace: Path) -> dict[str, bytes]:
    return {name: (workspace / name).read_bytes() for name in ("state/mile201.db", "state/home/notes", "mile201.chat.json")}


@pytest.fixture
def installed(tmp_path, monkeypatch):
    """A running 'old' installation that was last started on another port than the installed one."""
    workspace = tmp_path.resolve() / "app"
    monkeypatch.setenv("TEST_UPDATE_WORKSPACE", str(workspace))
    events: list[str] = []
    _patch(monkeypatch.setattr, events=events)
    plan = lifecycle.lifecycle_plan(_transaction(workspace, "old"))
    lifecycle.write_runtime_projection(workspace, plan["transaction"])
    (workspace / lifecycle.INSTALL_STATE).write_text(json.dumps({
        "schema": INSTALL_SCHEMA, "workspace": str(workspace), "binding": lifecycle.new_install_binding(),
        "runtime_launch": {"host": "127.0.0.1", "port": INSTALLED_PORT}, "plan": plan,
    }), encoding="utf-8")
    (workspace / "state" / "home").mkdir(parents=True)
    (workspace / "state" / "mile201.db").write_bytes(b"tasks and devices")
    (workspace / "state" / "home" / "notes").write_bytes(b"module data")
    (workspace / "mile201.chat.json").write_text(
        json.dumps({"base_url": lifecycle.DEFAULT_CHAT_BASE_URL, "model": "local"}), encoding="utf-8")
    _fake_environment(workspace / "pyenv", "old")
    lifecycle.start_installed_runtime(workspace, port=USED_PORT)
    events.clear()
    return workspace, events


def _assert_old_state(workspace: Path, data: dict[str, bytes]) -> None:
    assert _version(workspace) == "old"
    assert (workspace / "pyenv" / "content.txt").read_text(encoding="utf-8") == "old"
    # The old host may have started again since; nothing of the new one may be left.
    assert (workspace / "state" / "mile201.db").read_bytes().removesuffix(b"|old started") in {
        data["state/mile201.db"], data["state/mile201.db"].removesuffix(b"|old started"),
    }
    assert {**_user_data(workspace), "state/mile201.db": b""} == {**data, "state/mile201.db": b""}
    assert not list(workspace.parent.glob(".ocean-update-*"))
    assert not (workspace / promotion.MILE201_PROFILE / promotion.JOURNAL_NAME).exists()


def test_update_switches_the_recipe_and_keeps_data_port_and_chat(installed):
    workspace, events = installed
    data = _user_data(workspace)
    report = _update(workspace)
    assert report["status"] == "updated" and report["changed"] == ["module:mile201"]
    # Everything that can fail early runs before the old host stops.
    assert events == ["download", "environment check", "stop", "environment", f"start new {USED_PORT}"]
    assert _version(workspace) == "new"
    assert (workspace / "pyenv" / "content.txt").read_text(encoding="utf-8") == "new"
    assert _user_data(workspace) == {**data, "state/mile201.db": data["state/mile201.db"] + b"|new started"}
    assert not list(workspace.parent.glob(".ocean-update-*"))
    (previous,) = (workspace / promotion.MILE201_PROFILE / ".previous-generations").iterdir()
    assert (previous / "item-0" / "mile201" / "version.txt").read_text(encoding="utf-8") == "old"
    assert (previous / "state-snapshot" / "mile201.db").read_bytes() == data["state/mile201.db"]
    # The result is an ordinary installation: it passes its own checks and can be updated again.
    assert lifecycle.start_installed_runtime(workspace)["reused"] is True
    pyenv.module_sources(workspace)


@pytest.mark.parametrize("broken", ["download", "pin"])
def test_a_failure_before_the_switch_never_stops_the_old_host(installed, monkeypatch, broken):
    workspace, events = installed
    data = _user_data(workspace)
    _patch(monkeypatch.setattr, events=events, broken=broken)
    with pytest.raises(lifecycle.LifecycleError):
        _update(workspace)
    assert "stop" not in events
    assert _user_data(workspace) == data
    _assert_old_state(workspace, data)


@pytest.mark.parametrize("broken", ["environment", "start"])
def test_a_failure_after_the_switch_restores_and_restarts_the_old_generation(installed, monkeypatch, broken):
    workspace, events = installed
    data = _user_data(workspace)
    _patch(monkeypatch.setattr, events=events, broken=broken)
    report = _update(workspace, health_timeout=0.01)  # the old host still gets its full deadline
    assert report["status"] == "rolled-back" and report["update_error"]
    assert events[-1] == f"start old {USED_PORT}"
    assert (workspace / "state" / "mile201.db").read_bytes() == data["state/mile201.db"] + b"|old started"
    _assert_old_state(workspace, data)


def _killed_update(workspace: Path, point: str) -> None:
    """Run in a child process: the update dies at ``point`` like a power cut would leave it."""
    _patch(setattr, events=[], kill_at=point)
    _update(workspace)


@pytest.mark.parametrize("point", ["download", "prepared", "moving", "promoted", "environment", "committed"])
def test_a_killed_update_is_taken_back_by_start_and_can_be_repeated(installed, point):
    workspace, events = installed
    data = _user_data(workspace)
    child = subprocess.run(
        [sys.executable, "-c", "import sys; from pathlib import Path; from tests import test_mile201_update as t; "
         "t._killed_update(Path(sys.argv[1]), sys.argv[2])", str(workspace), point],
        cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True,
    )
    assert child.returncode == 9, child.stderr
    lifecycle.start_installed_runtime(workspace)
    if point == "committed":  # the new host was already healthy: the update is completed, not taken back
        assert events[-1] == f"start new {USED_PORT}" and _version(workspace) == "new"
    else:
        assert json.loads((workspace / lifecycle.RUNTIME_STATE).read_text(encoding="utf-8"))["status"] == "running"
        if point != "download":
            _assert_old_state(workspace, data)
    assert _update(workspace)["status"] == "updated"
    assert _version(workspace) == "new" and not list(workspace.parent.glob(".ocean-update-*"))


@pytest.mark.parametrize("change", ["foreign module", "edited file", "untracked file"])
def test_foreign_or_changed_module_content_is_refused_by_name(installed, change):
    workspace, events = installed
    modules = workspace / "modules"
    path = {"foreign module": modules / "my-module" / "own.txt", "edited file": modules / "mile201" / "version.txt",
            "untracked file": modules / "mile201" / "own.txt"}[change]
    path.parent.mkdir(exist_ok=True)
    path.write_text("my work", encoding="utf-8")
    for apply in (False, True):
        with pytest.raises(lifecycle.LifecycleError, match="my-module" if change == "foreign module" else "mile201"):
            _update(workspace, apply=apply)
    assert events == [] and path.read_text(encoding="utf-8") == "my work"


def test_the_plan_changes_nothing(installed, monkeypatch):
    workspace, events = installed
    planned = lifecycle.lifecycle_plan(_transaction(workspace.parent / "elsewhere", "new"))
    monkeypatch.setattr(lifecycle, "plan_from_paths", lambda **_options: planned)
    before = sorted(workspace.parent.rglob("*"))
    assert _update(workspace, apply=False)["changed"] == ["module:mile201"]
    assert sorted(workspace.parent.rglob("*")) == before and events == []


def test_an_existing_environment_needs_the_new_lock(installed):
    workspace, events = installed
    with pytest.raises(lifecycle.LifecycleError, match="--lock"):
        _update(workspace, lock=None, lock_sha256=None)
    assert events == []


def test_plan_and_up_name_the_update_command_instead_of_dumping_the_plan(installed, monkeypatch):
    workspace, _events = installed
    failed = {"fetch": [
        {"ref": "module:mile201", "action": "failed", "detail": {"error": "does not match pinned commit"}},
        {"ref": "module:other", "action": "planned", "detail": {"dest": "somewhere"}},
    ], "activate": []}
    monkeypatch.setattr(lifecycle.subprocess, "run", lambda command, **_options: subprocess.CompletedProcess(
        command, 4, json.dumps(failed), ""))
    pins = workspace.parent / "pins.json"
    unused = workspace.parent / "unused.json"
    inputs = {"bundles_root": workspace.parent, "system_manifest": unused, "modules_catalog": unused,
              "skills_registry": unused, "workspace": workspace, "source_pins": pins}

    pins.write_text(json.dumps({"content_hash": "new"}), encoding="utf-8")
    with pytest.raises(lifecycle.LifecycleError) as caught:
        lifecycle.plan_from_paths(**inputs)
    first, *rest = str(caught.value).splitlines()
    assert caught.value.exit_code == 4 and "anderen Rezept" in first and "'ocean update'" in first
    assert rest[-1] == "- module:mile201: does not match pinned commit" and "module:other" not in str(caught.value)
    with pytest.raises(lifecycle.LifecycleError, match="'ocean update'"):  # the running host is named second
        lifecycle.up_from_paths(**inputs, host="127.0.0.1", port=USED_PORT)

    pins.write_text(json.dumps({"content_hash": "old"}), encoding="utf-8")
    with pytest.raises(lifecycle.LifecycleError) as caught:
        lifecycle.plan_from_paths(**inputs)
    assert "ocean update" not in str(caught.value)
