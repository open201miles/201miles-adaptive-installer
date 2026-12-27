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
        (workspace / lifecycle.RUNTIME_SPEC).write_text(
            json.dumps({"bind": {"host": host, "port": port}, "install_binding": install_binding}), encoding="utf-8")
        (workspace / lifecycle.RUNTIME_STATE).write_text(json.dumps(state), encoding="utf-8")
        events.append(f"start {version} {port}")
        die(f"{version} started")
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

    def packages(target, _lock_path, _lock_sha256, *, python):
        events.append("packages")
        if broken == "packages":
            raise pyenv.PyenvError("package index unreachable")
        target.mkdir()
        return target

    def environment(workspace, *, lock_path, lock_sha256, python, wheelhouse, apply=False):
        assert (wheelhouse is not None and wheelhouse.is_dir()) is apply  # nothing is fetched after the stop
        pyenv.module_sources(workspace)
        events.append("environment" if apply else "environment check")
        if apply:
            _fake_environment(workspace / "pyenv", "new")
            die("environment")
            if broken == "environment":
                raise pyenv.PyenvError("a module does not build")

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
    setter(update, "download_wheels", packages)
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


def _skill_download(monkeypatch, revision="a", *, selected=True):
    """Use a candidate just like the transaction subprocess, without fetching a module."""
    import hashlib

    def download(*, modules_catalog, transaction_options):
        ws = transaction_options["workspace"]
        tx = _transaction(ws, "new")
        if selected:
            dest = ws / "skills" / "pingpong"
            dest.mkdir(parents=True)
            hashes = {}
            for name in ("SKILL.md", "SKILL.en.md"):
                data = (name + revision).encode()
                (dest / name).write_bytes(data)
                hashes[name] = hashlib.sha256(data).hexdigest()
            commit = revision * 40
            path = "skills/infrastructure/pingpong/SKILL.md"
            identity = "protocol:infrastructure:pingpong"
            proof = {
                "schema": "mile201.installed-skill-roles.v1", "repository": "https://github.com/open201miles/skills",
                "commit": commit, "path": path, "component_id": identity, "sha256": hashes["SKILL.md"],
                "roles": [{"id": "pingpong", "label": "PingPong", "request": "Read the instructions.",
                           "modes": ["Read"], "providers": ["test"],
                           "prompt": path.replace("SKILL.md", "SKILL.en.md"),
                           "prompt_sha256": hashes["SKILL.en.md"]}],
            }
            tx["composition"]["skill_profile"] = "roles-pingpong"
            tx.update(schema="ellmos.open-ocean-up-report.v1", apply=True, verify={"all_ok": True},
                      skills_dir=str(ws / "skills"), activate=[{
                          "ref": "skill:pingpong", "action": "activated", "skill_name": "pingpong",
                          "detail": {"dest": str(dest)},
                      }],
                      source_pins={"status": "verified", "skills_registry": {
                          "uri": f"repo://open201miles/skills@{commit}/registry/components.json", "sha256": "0" * 64}})
            tx["components"].append({
                "kind": "skill", "status": "resolved", "ref": "skill:pingpong", "requirement": "optional",
                "detail": {"path": path, "registry_id": identity, "category": "infrastructure",
                           "status": "active", "role_binding": proof},
            })
        return tx, {}, ""
    monkeypatch.setattr(lifecycle, "_run_transaction_with_catalog_capture", download)


def test_pinned_skill_update_requires_choice_and_preserves_neighbors(installed, monkeypatch):
    ws, events = installed
    other = ws / "skills" / "other"
    other.mkdir(parents=True)
    (other / "notes").write_bytes(b"keep")
    prompt = ws / "skills" / "pingpong" / "SKILL.en.md"
    _skill_download(monkeypatch)
    with pytest.raises(lifecycle.LifecycleError, match="skill-selection"):
        _update(ws)
    assert "stop" not in events and not prompt.exists()
    assert _update(ws, skill_selection="pingpong")["status"] == "updated"
    assert prompt.read_bytes() == b"SKILL.en.mda"
    assert _update(ws)["status"] == "updated"
    _skill_download(monkeypatch, "b")
    with pytest.raises(lifecycle.LifecycleError, match="skill-selection"):
        _update(ws)
    assert _update(ws, skill_selection="pingpong")["status"] == "updated"
    assert prompt.read_bytes() == b"SKILL.en.mdb"
    _skill_download(monkeypatch, selected=False)
    with pytest.raises(lifecycle.LifecycleError, match="skill-selection"):
        _update(ws)
    assert _update(ws, skill_selection="none")["status"] == "updated"
    assert not prompt.parent.exists() and (other / "notes").read_bytes() == b"keep"


def test_pinned_skill_preview_shows_revision_without_activation(installed, monkeypatch):
    ws, events = installed
    _skill_download(monkeypatch)
    download = lifecycle._run_transaction_with_catalog_capture
    tx, _, _ = download(modules_catalog=None, transaction_options={"workspace": ws.parent / "fixture"})
    plan = lifecycle.lifecycle_plan(tx)
    tx.update(apply=False, activate=[])
    del tx["components"][-1]["detail"]["role_binding"]
    monkeypatch.setattr(lifecycle, "plan_from_paths", lambda **kw: plan)
    result = _update(ws, apply=False)
    assert result["skill_change"] == {"previous": None, "next": "a" * 40, "confirm": "pingpong"}
    assert "skill:pingpong" in result["changed"] and not (ws / "skills").exists() and "stop" not in events


def test_pinned_skill_existing_folder_is_not_adopted(installed, monkeypatch):
    ws, events = installed
    dest = ws / "skills" / "pingpong"
    dest.mkdir(parents=True)
    (dest / "notes").write_bytes(b"mine")
    _skill_download(monkeypatch)
    with pytest.raises(lifecycle.LifecycleError, match="pingpong"):
        _update(ws, skill_selection="pingpong")
    assert (dest / "notes").read_bytes() == b"mine" and "stop" not in events


def test_pinned_skill_failed_start_rolls_back(installed, monkeypatch):
    ws, events = installed
    _patch(monkeypatch.setattr, events=events, broken="start")
    _skill_download(monkeypatch)
    result = _update(ws, skill_selection="pingpong")
    assert result["status"] == "rolled-back"
    assert not (ws / "skills" / "pingpong").exists()
    assert _version(ws) == "old"



def test_pinned_skill_absent_proof_blocks_switch(installed, monkeypatch):
    ws, events = installed
    _skill_download(monkeypatch)
    download = lifecycle._run_transaction_with_catalog_capture

    def incomplete(**kwargs):
        tx, catalog, digest = download(**kwargs)
        del tx["components"][-1]["detail"]["role_binding"]
        return tx, catalog, digest

    monkeypatch.setattr(lifecycle, "_run_transaction_with_catalog_capture", incomplete)
    with pytest.raises(lifecycle.LifecycleError, match="pingpong"):
        _update(ws, skill_selection="pingpong")
    assert "stop" not in events and not (ws / "skills").exists()


def test_pinned_skill_edit_blocks_deselection_before_stop(installed, monkeypatch):
    ws, events = installed
    _skill_download(monkeypatch)
    _update(ws, skill_selection="pingpong")
    target = ws / "skills/pingpong/SKILL.en.md"
    target.write_bytes(b"edited")
    _skill_download(monkeypatch, selected=False)
    events.clear()
    with pytest.raises(lifecycle.LifecycleError, match="pingpong"):
        _update(ws, skill_selection="none")
    assert target.read_bytes() == b"edited" and "stop" not in events


@pytest.mark.parametrize("selected", [True, False])
def test_pinned_skill_crash_after_swap_restores_old_role_and_receipt(installed, monkeypatch, selected):
    ws, _events = installed
    _skill_download(monkeypatch)
    _update(ws, skill_selection="pingpong")
    receipt = (ws / lifecycle.INSTALL_STATE).read_bytes()
    child = subprocess.run(
        [sys.executable, "-c",
         "import sys, types; from pathlib import Path; from tests import test_mile201_update as t; "
         "t._patch(setattr, events=[], kill_at='promoted'); "
         "t._skill_download(types.SimpleNamespace(setattr=setattr), 'b', selected=sys.argv[2]=='pingpong'); "
         "t._update(Path(sys.argv[1]), skill_selection=sys.argv[2])",
         str(ws), "pingpong" if selected else "none"],
        cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True,
    )
    assert child.returncode == 9, child.stderr
    target = ws / "skills/pingpong/SKILL.en.md"
    if selected:
        assert target.read_bytes() == b"SKILL.en.mdb"
    else:
        assert not target.exists()
    lifecycle.start_installed_runtime(ws)
    assert (ws / lifecycle.INSTALL_STATE).read_bytes() == receipt
    assert target.read_bytes() == b"SKILL.en.mda" and not _journal(ws).exists()


def test_update_switches_the_recipe_and_keeps_data_port_and_chat(installed):
    workspace, events = installed
    data = _user_data(workspace)
    report = _update(workspace)
    assert report["status"] == "updated" and report["changed"] == ["module:mile201"]
    # Everything that can fail early runs before the old host stops.
    assert events == ["download", "environment check", "packages", "stop", "environment", f"start new {USED_PORT}"]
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


@pytest.mark.parametrize("broken", ["download", "pin", "packages"])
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
    _patch(setattr, events=[], kill_at=point, broken="start" if point in {"rolled-back", "old started"} else "")
    _update(workspace)


def _kill_update(workspace: Path, point: str) -> None:
    child = subprocess.run(
        [sys.executable, "-c", "import sys; from pathlib import Path; from tests import test_mile201_update as t; "
         "t._killed_update(Path(sys.argv[1]), sys.argv[2])", str(workspace), point],
        cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True,
    )
    assert child.returncode == 9, child.stderr


def _add_task(workspace: Path) -> None:
    database = workspace / "state" / "mile201.db"
    database.write_bytes(database.read_bytes() + b"|later task")


def _journal(workspace: Path) -> Path:
    return workspace / promotion.MILE201_PROFILE / promotion.JOURNAL_NAME


@pytest.mark.parametrize("point", ["download", "prepared", "moving", "promoted", "environment", "rolled-back", "committed"])
def test_a_killed_update_is_taken_back_by_start_and_can_be_repeated(installed, point):
    workspace, events = installed
    data = _user_data(workspace)
    _kill_update(workspace, point)
    lifecycle.start_installed_runtime(workspace)
    if point == "committed":  # the new host was already healthy: the update is completed, not taken back
        assert events[-1] == f"start new {USED_PORT}" and _version(workspace) == "new"
    else:
        assert json.loads((workspace / lifecycle.RUNTIME_STATE).read_text(encoding="utf-8"))["status"] == "running"
        if point != "download":
            _assert_old_state(workspace, data)
    assert _update(workspace)["status"] == "updated"
    assert _version(workspace) == "new" and not list(workspace.parent.glob(".ocean-update-*"))


@pytest.mark.parametrize("host", ["running", "stopped"])
@pytest.mark.parametrize("point", ["new started", "old started"])
def test_data_entered_after_the_updater_died_survives_the_next_start(installed, point, host):
    """The host has its own session: it outlives the updater, and the user goes on working."""
    workspace, _events = installed
    _kill_update(workspace, point)
    _add_task(workspace)
    if host == "stopped":
        lifecycle.down_for_workspace(workspace)
    for _again in range(2):
        lifecycle.start_installed_runtime(workspace)
        assert f"{_version(workspace)} started" == point and not _journal(workspace).exists()
        assert b"|later task" in (workspace / "state" / "mile201.db").read_bytes()
    assert _update(workspace)["status"] == "updated"
    assert b"|later task" in (workspace / "state" / "mile201.db").read_bytes()


def test_data_of_a_new_host_that_no_longer_starts_is_kept_aside(installed, monkeypatch, capsys):
    workspace, events = installed
    data = _user_data(workspace)
    _kill_update(workspace, "new started")
    _add_task(workspace)
    (workspace / "state" / "home" / "added").write_bytes(b"new file")
    lifecycle.down_for_workspace(workspace)
    _patch(monkeypatch.setattr, events=events, broken="start")
    lifecycle.start_installed_runtime(workspace)
    _assert_old_state(workspace, data)
    assert not (workspace / "state" / "home" / "added").exists()
    (kept,) = (workspace / promotion.MILE201_PROFILE).glob("discarded-state-*")
    assert b"|later task" in (kept / "mile201.db").read_bytes() and (kept / "home" / "added").read_bytes() == b"new file"
    assert str(kept) in capsys.readouterr().err


@pytest.mark.parametrize("point", ["environment", "new started"])
def test_a_way_back_killed_between_any_two_moves_is_continued(installed, monkeypatch, point):
    """Every start gets one rename further and dies."""
    workspace, events = installed
    data = _user_data(workspace)
    _kill_update(workspace, point)
    later = b""
    if point == "new started":
        _add_task(workspace)
        later = (workspace / "state" / "mile201.db").read_bytes()
        lifecycle.down_for_workspace(workspace)
    _patch(monkeypatch.setattr, events=events, broken="start")
    replace, left = os.replace, []

    def limited_replace(source, target):
        if not left:
            raise KeyboardInterrupt
        left.pop()
        replace(source, target)

    monkeypatch.setattr(os, "replace", limited_replace)
    for attempt in range(40):
        left[:] = [None]
        try:
            lifecycle.start_installed_runtime(workspace)
            break
        except KeyboardInterrupt:
            pass
    monkeypatch.setattr(os, "replace", replace)
    assert attempt > 5
    _assert_old_state(workspace, data)
    assert any(later in path.read_bytes() for path in workspace.rglob("mile201.db"))


def test_a_completion_killed_after_archiving_is_continued(installed, monkeypatch):
    workspace, _events = installed
    _kill_update(workspace, "committed")
    with monkeypatch.context() as killed:
        killed.setattr(promotion, "_settle", lambda *_args: (_ for _ in ()).throw(KeyboardInterrupt))
        with pytest.raises(KeyboardInterrupt):
            lifecycle.start_installed_runtime(workspace)
    lifecycle.start_installed_runtime(workspace)
    assert _version(workspace) == "new" and not _journal(workspace).exists()
    (_previous,) = (workspace / promotion.MILE201_PROFILE / ".previous-generations").iterdir()


def test_a_failed_archive_never_keeps_the_new_version_from_starting(installed, capsys):
    workspace, _events = installed
    data = _user_data(workspace)
    profile = workspace / promotion.MILE201_PROFILE
    profile.mkdir()
    (profile / ".previous-generations").write_text("in the way", encoding="utf-8")
    assert _update(workspace)["status"] == "updated"
    for _again in range(2):
        lifecycle.start_installed_runtime(workspace)
        assert _version(workspace) == "new" and not _journal(workspace).exists()
    # The replaced version stays where it is, also through the next update.
    (backup,) = profile.glob(".update-backup-*")
    assert str(backup) in capsys.readouterr().err
    assert _update(workspace)["status"] == "updated"
    assert (backup / "state-snapshot" / "mile201.db").read_bytes() == data["state/mile201.db"]


@pytest.mark.parametrize("locked", ["for a moment", "for good"])
def test_a_program_that_reads_the_journal_does_not_undo_the_update(installed, monkeypatch, locked):
    """Windows denies the replacement of a file that a virus scanner or a backup has open."""
    workspace, _events = installed
    replace, save, denied = os.replace, promotion._save_journal, []

    def denying_replace(source, target):
        if Path(target).name == promotion.JOURNAL_NAME and (locked == "for good" and final or len(denied) % 4 != 3):
            denied.append(target)
            raise PermissionError(13, "open in another program")
        denied.append(None)
        replace(source, target)

    final = False

    def save_journal(path, journal):
        nonlocal final
        final = journal["phase"] == "committed"
        save(path, journal)

    monkeypatch.setattr(os, "replace", denying_replace)
    monkeypatch.setattr(promotion, "_save_journal", save_journal)
    assert _update(workspace)["status"] == "updated"
    monkeypatch.setattr(os, "replace", replace)
    assert any(denied) and not list((workspace / promotion.MILE201_PROFILE).glob("*.tmp"))
    _add_task(workspace)
    lifecycle.start_installed_runtime(workspace)
    assert _version(workspace) == "new" and b"|later task" in (workspace / "state" / "mile201.db").read_bytes()


def test_a_journal_nobody_could_write_or_remove_never_takes_back_an_archived_update(installed, monkeypatch):
    """Held open the whole time, it still says 'starting' after the old version went to the archive."""
    workspace, events = installed
    save = promotion._save_journal

    def save_journal(path, journal):
        if journal["phase"] == "committed":
            raise PermissionError(13, "open in another program")
        save(path, journal)

    with monkeypatch.context() as held:
        held.setattr(promotion, "_save_journal", save_journal)
        held.setattr(promotion, "_settle", lambda *_args: None)
        assert _update(workspace)["status"] == "updated"
    assert json.loads(_journal(workspace).read_text(encoding="utf-8"))["phase"] == "starting"
    _add_task(workspace)
    lifecycle.down_for_workspace(workspace)
    with monkeypatch.context() as once:  # for example because another program uses the port
        _patch(once.setattr, events=events, broken="start")
        with pytest.raises(lifecycle.LifecycleError, match="does not become healthy"):
            lifecycle.start_installed_runtime(workspace)
    lifecycle.start_installed_runtime(workspace)
    assert _version(workspace) == "new" and not _journal(workspace).exists()
    assert b"|later task" in (workspace / "state" / "mile201.db").read_bytes()


def _limit_path_length(monkeypatch) -> None:
    """Windows without long paths: a file whose path has 260 characters or more cannot be read."""
    tree_sha256 = promotion._tree_sha256

    def limited(root):
        if any(len(str(path)) >= 260 for path in root.rglob("*")):
            raise promotion.DesktopUpdateError("unreadable path")
        return tree_sha256(root)

    monkeypatch.setattr(promotion, "_tree_sha256", limited)


def test_archive_names_are_short(installed, monkeypatch):
    workspace, _events = installed
    old_name = workspace / promotion.MILE201_PROFILE / ".previous-generations" / f"generation-{'0' * 32}" / "item-0"
    ignored = workspace / "modules" / "mile201" / ".git" / ("x" * (259 - len(str(old_name / "mile201" / ".git"))))
    ignored.write_text("git data", encoding="utf-8")
    _limit_path_length(monkeypatch)
    assert _update(workspace)["status"] == "updated"
    (previous,) = old_name.parents[1].iterdir()
    assert (previous / "previous-generation.json").is_file()
    assert (previous / "item-0" / "mile201" / ".git" / ignored.name).read_text(encoding="utf-8") == "git data"


@pytest.mark.parametrize("phase", ["committed-retaining", "archived"])
def test_a_workspace_stuck_on_a_long_archive_name_starts_again(installed, monkeypatch, phase):
    """What the first version of the desktop update left behind when it could not read its own archive."""
    workspace, _events = installed
    _kill_update(workspace, "committed")
    profile = workspace / promotion.MILE201_PROFILE
    journal = json.loads(_journal(workspace).read_text(encoding="utf-8"))
    backup = Path(journal["backup_root"])
    retained = profile / ".previous-generations" / f"generation-{uuid.uuid4().hex}"
    retained.parent.mkdir()
    descriptor = {"schema": "ellmos.ocean-desktop-previous-generation.v1", "entries": [{"name": "item-0", "sha256": "unreadable"}]}
    (backup / "previous-generation.json").write_text(json.dumps(descriptor), encoding="utf-8")
    os.replace(backup, retained)
    journal.update(phase=phase, retained_generation_path=str(retained), original_backup_name=backup.name)
    if phase == "archived":
        journal["backup_root"] = str(retained)
    _journal(workspace).write_text(json.dumps(journal), encoding="utf-8")
    for _again in range(2):
        lifecycle.start_installed_runtime(workspace)
        assert _version(workspace) == "new" and not _journal(workspace).exists()
    assert (retained / "item-0" / "mile201" / "version.txt").read_text(encoding="utf-8") == "old"


def test_a_restart_of_the_machine_may_renumber_its_devices(installed):
    workspace, _events = installed
    data = _user_data(workspace)
    _kill_update(workspace, "promoted")
    journal = json.loads(_journal(workspace).read_text(encoding="utf-8"))
    for item in journal["items"]:
        if item["candidate_identity"]:
            item["candidate_identity"]["device"] += 1
    _journal(workspace).write_text(json.dumps(journal), encoding="utf-8")
    lifecycle.start_installed_runtime(workspace)
    _assert_old_state(workspace, data)


def test_a_link_created_by_the_new_host_does_not_block_the_way_back(installed, monkeypatch):
    workspace, events = installed
    data = _user_data(workspace)
    _kill_update(workspace, "new started")
    try:
        (workspace / "state" / "link").symlink_to(workspace / "state" / "home")
    except OSError:
        pytest.skip("this account may not create symlinks")
    _patch(monkeypatch.setattr, events=events, broken="start")
    lifecycle.down_for_workspace(workspace)
    lifecycle.start_installed_runtime(workspace)
    _assert_old_state(workspace, data)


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


@pytest.mark.parametrize("bound", [False, True])
@pytest.mark.parametrize("failure", [
    "verification", "existing", "protected", "copy", "source-swap", "empty", "truncated", "missing-activate",
    "invalid-success", "missing-activate-success", "io", "interrupt", "unreadable-guard", "stage-io", "ready",
])
def test_failed_final_verification_survives_update_and_next_scan(monkeypatch, bound, failure):
    """Run both update layers and the real placement/report code, without filesystem or Git writes."""
    from types import SimpleNamespace
    from unittest.mock import Mock

    from tools import fetch_place as fetch

    workspace = ROOT / "synthetic" / "active"
    stages, retained, discarded = [], set(), []
    pin = "a" * 40
    repository = "https://example.invalid/demo"
    ref = "module:demo"
    catalog = {"modules": [{"id": "demo", "commit_sha": pin, "source_of_truth": {
        "type": "git-repository", "repository": repository,
    }}]}
    options = dict(bundles_root=ROOT, system_manifest=ROOT, skills_registry=ROOT, source_pins=ROOT, gui_archive=None)

    def allocate(prefix, dir):
        stages.append(dir / f"{prefix}{len(stages)}")
        return str(stages[-1])

    def scan(path, pattern):
        if path == workspace.parent:
            return [stage for stage in stages if stage.match(pattern)]
        return []

    def probe(path):
        if failure == "unreadable-guard" and path in retained:
            raise PermissionError()
        if path not in retained:
            raise FileNotFoundError()
        return SimpleNamespace()

    def transaction(args, **kwargs):
        candidate = Path(args[args.index("--workspace") + 1])
        assert candidate.parent / ".checkout-pending" in retained
        detail = {"catalog_id": "demo", "source_type": "git-repository", "repository": repository}
        if bound:
            detail["binding"] = {"commit": pin, "placement_id": "demo", "repository": repository}
        comp = SimpleNamespace(ref=ref, status="unresolved", kind="module", detail=detail)
        prepared = fetch.FetchOutcome(ref, "fetched", {"repository": repository, "sha": pin, "dest": "source"},
                                      created_identity=(1, 2))
        outcome, = fetch.plan_and_fetch([comp], catalog, candidate, apply=True, prepared={ref: prepared})
        if failure in ("existing", "protected"):
            from tools.ocean_dev import required_component_preflight

            comp.requirement = "required"
            assert outcome.detail["never_overwritten"]
            assert "sensitive" not in json.dumps(outcome.as_dict())
            copy.assert_not_called()
            outcome.detail["error"] = "sensitive raw error"
            if failure == "protected":
                payload = {"fetch": [outcome.as_dict()], "activate": []}
                return subprocess.CompletedProcess(args, 0, json.dumps(payload).encode(), b"")
            blocked = required_component_preflight([comp], [outcome], [])
            assert blocked and blocked[0]["ref"] == ref
            payload = {"fetch": [outcome.as_dict()], "activate": [],
                       "preflight": {"blocking_required_components": blocked}}
            return subprocess.CompletedProcess(args, 4, json.dumps(payload).encode(), b"")
        assert outcome.action == "failed"
        if failure == "copy":
            assert "cleanup" not in outcome.detail and "dest" not in outcome.detail
        else:
            assert outcome.detail["cleanup"] == "preserved-checkout"
            if failure == "source-swap":
                assert outcome.detail["phase"] == "prepared-identity" and outcome.detail["dest"] == "source"
                copy.assert_not_called()
            else:
                assert outcome.detail["phase"] == ("provider-verification" if bound else "checkout-verification")
        result = {"fetch": [outcome.as_dict()], "activate": []}
        if failure == "interrupt":
            raise KeyboardInterrupt()
        if failure == "io":
            raise OSError("transaction interrupted")
        if failure in ("missing-activate", "missing-activate-success"):
            result.pop("activate")
        if failure == "missing-activate-success":
            result["fetch"] = []
        outputs = {"empty": b"", "truncated": b'{"fetch":[', "invalid-success": b"not-json"}
        code = 0 if failure.endswith("-success") else 4
        return subprocess.CompletedProcess(args, code, outputs.get(failure, json.dumps(result).encode()), b"")

    monkeypatch.setattr(update, "_verify_installed", lambda *a: None)
    monkeypatch.setattr(update, "_composition", lambda plan: ("demo", False, {}))
    monkeypatch.setattr(lifecycle, "_read_json_snapshot", lambda p: ({"plan": {}, "runtime_launch": {}}, b""))
    monkeypatch.setattr(lifecycle, "_read_json", lambda *a, **kw: {})
    monkeypatch.setattr(lifecycle, "_other_recipe_hint", lambda *a: None)
    monkeypatch.setattr(lifecycle, "read_catalog_bytes", lambda p: b"{}")
    monkeypatch.setattr(lifecycle.subprocess, "run", transaction)
    copy = Mock(return_value=(1, 2), side_effect=OSError("interrupted") if failure == "copy" else None)
    monkeypatch.setattr(fetch, "_copy_exclusive", copy)
    monkeypatch.setattr(fetch, "_unredirected_directory_identity",
                        lambda p: (1, 3) if failure == "source-swap" else (1, 2))
    for name in ("verify_bound_provider", "verify_fetched_workspace_module"):
        reason = "synthetic proof rejection"
        if failure in ("existing", "protected"):
            reason = ("bound provider HEAD sensitive does not match pinned commit" if bound
                      else "fetched module HEAD does not match the catalog commit pin")
        monkeypatch.setattr(fetch, name, Mock(side_effect=fetch.FetchError(reason)))
    monkeypatch.setattr(promotion, "discard", discarded.append)
    monkeypatch.setattr(update.tempfile, "mkdtemp", allocate)
    monkeypatch.setattr(update.os.path, "lexists", lambda path: False)
    monkeypatch.setattr(Path, "resolve", lambda path, **kw: path)
    monkeypatch.setattr(Path, "is_symlink", lambda path: False)
    monkeypatch.setattr(Path, "exists", lambda path: path in stages or (failure in ("existing", "protected") and path.name == "demo"))
    monkeypatch.setattr(Path, "glob", scan)
    monkeypatch.setattr(Path, "lstat", probe)
    monkeypatch.setattr(Path, "mkdir", lambda *a, **kw: None)
    monkeypatch.setattr(Path, "touch", lambda path, **kw: retained.add(path))
    if failure in ("stage-io", "ready"):
        def stage_boundary(stage, **kwargs):
            retained.add(stage / ".checkout-pending")
            if failure == "stage-io":
                raise OSError("interrupted projection")
            return stage / "workspace", {}

        monkeypatch.setattr(update, "_stage", stage_boundary)
        monkeypatch.setattr(update, "module_sources", Mock(side_effect=lifecycle.LifecycleError("after handoff")))

    for attempt in range(2):
        expected = {"interrupt": KeyboardInterrupt, "stage-io": OSError}.get(failure, lifecycle.LifecycleError)
        with pytest.raises(expected) as stopped:
            update._update(workspace, ROOT / "catalog", options, {"lock_path": None}, 1, apply=True)
        target = str(stages[-1] / "workspace" / "modules" / "demo")
        if failure == "ready":
            assert str(stopped.value) == "after handoff"
            assert discarded == [stages[-1]]
            return
        if failure not in ("interrupt", "stage-io"):
            assert stopped.value.preserve_workspace
            assert str(stages[-1]) in str(stopped.value)
        if failure == "missing-activate-success":
            assert "(activate)" in str(stopped.value)
        if failure in ("copy", "source-swap"):
            assert target not in str(stopped.value)
            assert ("Fundort: source" in str(stopped.value)) == (failure == "source-swap")
        if failure in ("verification", "missing-activate", "existing"):
            assert target in str(stopped.value)
        if failure in ("existing", "protected"):
            assert target in str(stopped.value)
            assert "HEAD" in str(stopped.value) and "sensitive" not in str(stopped.value)
        assert stages[-1] / ".checkout-pending" in retained
        if not attempt:
            orphan = stages[0].with_name(stages[0].name + "-orphan")
            stages.append(orphan)
    assert discarded == [orphan]


@pytest.mark.parametrize("before,after,expected", [
    ("resolved", "offline", "blocked"),
    ("resolved", "unresolved", "blocked"),
    ("resolved", "removed", "updated"),
    ("resolved", "removed-stale", "updated"),
    ("unresolved", "removed", "updated"),
    ("resolved", "protected", "blocked"),
    ("unresolved", "protected", "blocked"),
    ("unresolved", "internal", "blocked"),
    ("unresolved", "malformed", "blocked"),
    ("unresolved", "hidden", "blocked"),
    ("unresolved", "outside", "blocked"),
    ("unresolved", "placed", "updated"),
    ("unresolved", "fetched", "updated"),
    ("resolved", "conflict", "blocked"),
    ("resolved", "fetch-only", "blocked"),
    ("conflict", "offline", "blocked"),
    ("unresolved", "offline", "updated"),
    ("unresolved", "resolved", "updated"),
    ("resolved", "resolved", "updated"),
    ("resolved", "planned", "planned"),
    ("git", "git-change", "planned"),
    ("git", "git-change", "updated"),
    ("git", "git-same", "planned"),
    ("git", "git-same", "updated"),
    ("git", "offline", "blocked"),
    ("resolved", "bound", "updated"),
    ("source", "source", "planned"),
])
def test_optional_availability_in_update_json(monkeypatch, capsys, before, after, expected):
    from contextlib import nullcontext
    from unittest.mock import Mock

    import ocean

    workspace = ROOT / "synthetic" / "active"
    ref = "module:llm-note"

    def plan(state):
        optional = {"kind": "module", "ref": ref, "requirement": "optional",
                    "status": "resolved" if state in ("resolved", "conflict", "fetch-only", "placed", "fetched") else "unresolved",
                    "detail": {"binding": {"commit": "a" * 40}}}
        transaction = {"components": [] if state.startswith("removed") else [optional]}
        if state in ("git", "git-change", "git-same", "bound", "source"):
            preview = expected == "planned" and state != "git"
            optional["status"] = "unresolved" if preview else "resolved"
            if state != "bound":
                optional["detail"] = {"source_commit": "a" * 40} if state == "source" else {}
            sha = "b" * 40 if state in ("git-change", "bound") or (state == "source" and preview) else "a" * 40
            transaction["fetch"] = [
                {"ref": "module:other", "action": "fetched", "detail": {"sha": "c" * 40}},
                {"ref": ref, "action": "planned" if preview else "fetched", "detail": {"sha": sha}},
            ]
        if state in ("offline", "conflict", "removed-stale"):
            transaction["optional_unavailable"] = [ref]
        if state in ("offline", "fetch-only"):
            transaction["fetch"] = [{"ref": ref, "action": "optional-unavailable"}]
        return {"runtime": {"id": "mile201"}, "composition": {"id": "marker"}, "transaction": transaction}

    installed = {"plan": plan(before), "runtime_launch": {}}
    stop = Mock()
    promote = Mock(return_value={})
    monkeypatch.setattr(lifecycle, "_read_json_snapshot", lambda p: (installed, b""))
    monkeypatch.setattr(lifecycle, "_read_json", lambda *a, **kw: {})
    monkeypatch.setattr(lifecycle, "status_for_workspace", lambda p: {"runtime": {"control": "stopped"}})
    monkeypatch.setattr(lifecycle, "_start_lock", lambda p: nullcontext())
    monkeypatch.setattr(lifecycle, "plan_from_paths", lambda **kw: plan(after))
    monkeypatch.setattr(update, "_verify_installed", lambda *a: None)
    def stage_candidate(stage, **kw):
        candidate = stage / "workspace"
        result = plan(after)
        if after in ("protected", "internal", "malformed", "offline", "hidden", "outside", "placed", "fetched"):
            target = candidate / "modules" / "llm-note"
            if after == "offline":
                target = ROOT / "ocean-fetch-temp" / "modules" / "llm-note"
            detail = {"phase": "fetch", "cleanup": "preserved-checkout", "dest": str(target)}
            action = "optional-unavailable"
            if after == "protected":
                detail = {"dest": str(target), "never_overwritten": True, "error": "sensitive"}
                action = "skipped-present-in-workspace"
            if after in ("placed", "fetched", "hidden", "outside"):
                detail = {"dest": str(target)}
                action = "placed" if after == "placed" else "fetched"
                if after == "hidden":
                    detail["preserved"] = True
                if after == "outside":
                    detail["dest"] = str(ROOT / "outside" / "modules" / "llm-note")
            if after == "malformed":
                detail["dest"] = "https://sensitive.invalid"
            transaction = dict(result["transaction"], fetch=[{"ref": ref, "action": action, "detail": detail}],
                               activate=[])
            monkeypatch.setattr(lifecycle.subprocess, "run", Mock(return_value=subprocess.CompletedProcess(
                [], 0, json.dumps(transaction).encode(), b"")))
            result["transaction"] = lifecycle.run_transaction(
                bundles_root=ROOT, system_manifest=ROOT, modules_catalog=ROOT, skills_registry=ROOT,
                workspace=candidate, source_pins=ROOT, apply=True, update_guard=stage / ".checkout-pending")
        return candidate, result

    monkeypatch.setattr(Path, "touch", Mock())
    monkeypatch.setattr(update, "_stage", stage_candidate)
    monkeypatch.setattr(update, "module_sources", lambda p: None)
    monkeypatch.setattr(update.tempfile, "mkdtemp", lambda **kw: str(ROOT / "synthetic-stage"))
    monkeypatch.setattr(update.os.path, "lexists", lambda path: False)
    monkeypatch.setattr(promotion, "discard", Mock())
    monkeypatch.setattr(promotion, "_assert_runtime_stopped", stop)
    monkeypatch.setattr(promotion, "promote_staged_generation", promote)
    monkeypatch.setattr(Path, "glob", lambda *a: [])
    monkeypatch.setattr(Path, "exists", lambda path: path.name == "synthetic-stage")
    monkeypatch.setattr(update, "update_from_paths", lambda **kw: update._update(
        workspace, ROOT / "catalog", {"gui_archive": None}, {"lock_path": None}, 1, apply=kw["apply"]))
    args = ["update", "--workspace", str(workspace), "--bundles-root", ".", "--system-manifest", "system",
            "--modules-catalog", "catalog", "--skills-registry", "registry", "--source-pins", "pins", "--json"]
    if expected != "planned":
        args.append("--apply")
    code = ocean.main(args)
    output = capsys.readouterr()
    assert "sensitive" not in output.out + output.err
    report = json.loads(output.out)
    assert report["status"] == expected
    assert code == (4 if expected == "blocked" else 0)
    assert stop.called == promote.called == (expected == "updated")
    if after in ("protected", "internal", "malformed", "hidden", "outside"):
        promotion.discard.assert_not_called()
        assert report["preserve_workspace"] is True
        dest = ROOT / "synthetic-stage" / "workspace"
        if after not in ("malformed", "outside"):
            dest = dest / "modules" / "llm-note"
        assert report["dest"] == str(dest) and str(dest) in output.err
        return
    if expected == "blocked":
        assert report["would_lose"] == [ref]
    if expected == "blocked" or after == "offline":
        assert report["optional_unavailable"] == [ref]
    else:
        assert "optional_unavailable" not in report
    changed = expected == "blocked" or after == "git-change" or after.startswith("removed") or (
        before == "unresolved" and after in ("resolved", "placed", "fetched"))
    assert report["changed"] == ([ref] if changed else [])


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
        command, 4, json.dumps(failed).encode("utf-8"), b""))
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
