"""A newer version of the installed Windows app takes over the data of the older one, or leaves it as it was."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from test_desktop_artifacts import _packaged_module, _resources, _sha
from tools import desktop_artifacts, desktop_backend as backend, desktop_update, ocean_lifecycle, windows_job

MARKER, RECORD = backend.PUBLIC_MARKER, backend.UPDATE_BACKUP


class Killed(BaseException):
    """The process ends at this point; nothing in it can clean up any more."""


class App:
    """Versions of the app that share a workspace. The host only appends its version to the database."""

    def __init__(self, root: Path, monkeypatch):
        self.root, self.patch, self.workspace = root, monkeypatch, root / "LocalState" / "mile201"
        self.database = self.workspace / "state" / "mile201.db"
        self.answered, self.host, self.url = [], lambda: None, "http://127.0.0.1:8765"
        monkeypatch.setattr(windows_job, "loopback_listener_pids", lambda _port: {2})
        monkeypatch.setattr(backend, "_configure_environment",
                            lambda _resources, state, **_options: state.mkdir(parents=True, exist_ok=True))
        for name in ("_end_descendants_with_this_process", "_stop_owned_runtime"):
            monkeypatch.setattr(backend, name, lambda *_args: None)
        # Ends a process that hangs while it stops. This process is pytest itself.
        monkeypatch.setattr(backend.threading, "Timer", lambda *_args: SimpleNamespace(start=lambda: None))
        monkeypatch.setattr(backend, "_reply_and_wait", lambda _stream, origin, *_args: self.answered.append(origin))
        monkeypatch.setattr(ocean_lifecycle, "_mile201_source_runtime_spec", lambda *_args, **_options: {})

    def start(self, version: str | None, *, resources: str = "") -> None:
        root = self.root / (resources or str(version))
        package = root / "ocean-runtime"
        if not package.exists():
            index, *_ = _resources(package)
            roles = package / desktop_artifacts.ROLE_LIBRARY
            roles.write_bytes(root.name.encode())  # every version has an index of its own
            index.write_text(json.dumps({**json.loads(index.read_text(encoding="utf-8")),
                                         "role_library_sha256": _sha(roles)}), encoding="utf-8")
        tools = package / "tools"
        if tools.exists():
            (tools / "desktop_artifacts.py").unlink()
            tools.rmdir()
        _packaged_module(self.patch, package)
        self.patch.setattr(backend, "_current_package_root", lambda: root)
        self.patch.setattr(backend, "_current_package_version", lambda: version)

        def launch(_launch, workspace, **_options):
            self.database.parent.mkdir(exist_ok=True)
            with self.database.open("a", encoding="utf-8") as stream:
                stream.write(f"|{version}")
            self.host()
            return {"instance_id": "x", "runtime_url": self.url, "status": "running", "supervisor_pid": 1, "child_pid": 2}

        self.patch.setattr(ocean_lifecycle, "_start_runtime_launch_locked", launch)
        backend._serve(self.workspace, package, lambda: False)

    @property
    def data(self) -> str:
        return self.database.read_text(encoding="utf-8")

    def rest(self) -> list[str]:
        return sorted(path.name for path in self.workspace.iterdir()
                      if path.name.startswith(backend.REPLACED_STATE) or path.name == RECORD)


@pytest.fixture
def app(tmp_path, monkeypatch):
    app = App(tmp_path, monkeypatch)
    app.start("1.0.0.0")
    assert app.data == "|1.0.0.0" and len(app.answered) == 1
    return app


def test_a_newer_version_takes_over_the_data(app):
    app.start("1.0.0.0")
    inode = app.database.stat().st_ino
    app.start("1.0.10.0")  # 10 is newer than 9, although it sorts before it as text
    assert app.data == "|1.0.0.0|1.0.0.0|1.0.10.0" and app.database.stat().st_ino == inode
    assert json.loads((app.workspace / MARKER).read_text(encoding="utf-8"))["package_version"] == "1.0.10.0"
    assert app.rest() == [] and len(app.answered) == 3
    with pytest.raises(backend.DesktopRuntimeError, match="neueren Version 1.0.10.0"):
        app.start("1.0.9.0")
    assert app.data.endswith("|1.0.10.0")


@pytest.mark.parametrize("version", ["1.0.0.0", None])
def test_another_package_without_a_higher_version_is_refused(app, version):
    with pytest.raises(backend.DesktopRuntimeError, match="anderes öffentliches Desktop-Paket"):
        app.start(version, resources="rebuilt")
    assert app.data == "|1.0.0.0"


def test_the_backup_of_an_older_update_is_never_taken_back(app, monkeypatch):
    with monkeypatch.context() as locked:
        locked.setattr(backend, "_discard_backups", lambda _workspace: None)  # a virus scanner holds every file
        app.start("2.0.0.0")
    assert len(app.rest()) == 2
    app.start("2.0.0.0")
    assert app.data == "|1.0.0.0|2.0.0.0|2.0.0.0" and app.rest() == []


def _kill(step, app, patch):
    """Let the process end at one point of the update from 1.0.0.0 to 2.0.0.0."""
    def die(*_args, **_options):
        raise Killed

    def dies_after(target, name, when):
        original = getattr(target, name)

        def call(*args, **options):
            result = original(*args, **options)
            if when(*args):
                raise Killed
            return result
        patch.setattr(target, name, call)

    if step == "while copying":
        dies_after(backend, "_copy_to_disk", lambda *_args: True)
    elif step == "before the backup is recorded":
        patch.setattr(desktop_update, "_write_json_atomic", die)
    elif step == "after the backup":
        dies_after(backend, "_back_up_state", lambda *_args: True)
    elif step == "while the host starts":
        patch.setattr(app, "host", die)
    elif step == "before the marker":
        patch.setattr(backend, "_ready_origin", die)
    elif step == "after the marker":
        dies_after(desktop_update, "_write_json_atomic", lambda path, _value: path.name == MARKER)


BEFORE = ["while copying", "before the backup is recorded", "after the backup", "while the host starts", "before the marker"]


@pytest.mark.parametrize("following", ["1.0.0.0", "2.0.0.0", "3.0.0.0"])
@pytest.mark.parametrize("step", BEFORE)
def test_an_update_that_was_cut_off_starts_again_from_the_old_data(app, monkeypatch, step, following):
    with monkeypatch.context() as patch:
        _kill(step, app, patch)
        with pytest.raises(Killed):
            app.start("2.0.0.0")
    assert len(app.answered) == 1
    app.start(following)
    assert app.data == f"|1.0.0.0|{following}" and app.rest() == []
    app.start(following)
    assert app.data == f"|1.0.0.0|{following}|{following}"


def test_after_the_marker_the_data_of_the_new_version_stays(app, monkeypatch):
    with monkeypatch.context() as patch:
        _kill("after the marker", app, patch)
        with pytest.raises(Killed):
            app.start("2.0.0.0")
    app.start("2.0.0.0")
    assert app.data == "|1.0.0.0|2.0.0.0|2.0.0.0" and app.rest() == []


@pytest.mark.parametrize("renames", [1, 2])
def test_taking_the_old_data_back_can_be_cut_off_too(app, monkeypatch, renames):
    def broken_host():
        raise ocean_lifecycle.LifecycleError("the new host does not start")

    app.host = broken_host
    with pytest.raises(ocean_lifecycle.LifecycleError, match="does not start"):
        app.start("2.0.0.0")
    app.host = lambda: None
    with monkeypatch.context() as patch:
        when_free, seen = desktop_update._when_free, []

        def cut_off(action, *args):
            when_free(action, *args)
            seen.append(action)
            if len(seen) == renames:
                raise Killed
        patch.setattr(desktop_update, "_when_free", cut_off)
        with pytest.raises(Killed):
            app.start("2.0.0.0")
    app.start("2.0.0.0")
    assert app.data == "|1.0.0.0|2.0.0.0" and app.rest() == []


def test_without_room_for_a_backup_the_new_version_does_not_touch_the_data(app, monkeypatch):
    def full(_source, target):
        Path(target).write_bytes(b"half")
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(backend, "_copy_to_disk", full)
        with pytest.raises(backend.DesktopRuntimeError, match="keine Sicherung anlegen") as refused:
            app.start("2.0.0.0")
    assert "disk full" not in str(refused.value) and "disk full" in str(refused.value.__cause__)
    assert app.data == "|1.0.0.0" and app.rest() == [] and len(app.answered) == 1
