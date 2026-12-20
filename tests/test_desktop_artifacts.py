"""Public Desktop input admission and Git-free preparation contracts."""
from __future__ import annotations

import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from test_gui_consumer import COMMIT as GUI_COMMIT, fixture as gui_fixture
from tools import desktop_artifacts, desktop_backend, ocean_lifecycle, package_desktop_runtime

HOST_COMMIT = "b" * 40


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _resources(resources: Path, *, bad_member: str | None = None):
    (resources / "composition").mkdir(parents=True)
    interpreter = resources / "python" / "python.exe"
    interpreter.parent.mkdir()
    interpreter.touch()
    host = resources / desktop_artifacts.HOST_ARCHIVE
    with zipfile.ZipFile(host, "w") as archive:
        archive.comment = HOST_COMMIT.encode("ascii")
        archive.writestr("ellmos-module.v2.json", json.dumps({
            "schema": "ellmos.module.v2", "id": "mile201", "kind": "runtime", "visibility": "public",
            "package": "mile201", "provides": ["runtime.host"], "entrypoints": {"service": "mile201 serve"},
            "source_of_truth": {"repository": desktop_artifacts.PUBLIC_HOST},
        }))
        for name in ("__init__.py", "__main__.py", "cli.py"):
            archive.writestr("src/mile201/" + name, b"# exact synthetic source\n")
        archive.writestr("README.md", b"unneeded payload")
        if bad_member:
            archive.writestr(bad_member, b"unsafe")
    gui, _, payload, manifest = gui_fixture(resources)
    gui = gui.rename(resources / desktop_artifacts.GUI_ARCHIVE)
    roles = resources / desktop_artifacts.ROLE_LIBRARY
    roles.write_bytes(b"synthetic roles, only the host reads them")
    index = resources / desktop_artifacts.INDEX
    index.write_text(json.dumps({
        "schema": desktop_artifacts.INDEX_SCHEMA, "host_commit": HOST_COMMIT, "host_archive_sha256": _sha(host),
        "gui_commit": GUI_COMMIT, "gui_archive_sha256": _sha(gui),
        "role_library_sha256": _sha(roles),
    }), encoding="utf-8")
    return index, host, gui, payload, manifest


def test_prepare_and_materialize_git_free(tmp_path):
    resources = tmp_path / "resources"
    index, host, gui, payload, manifest = _resources(resources)
    pin = _sha(index)
    prepared = package_desktop_runtime.prepare_public_resources(resources, index_sha256=pin)
    assert prepared["host_commit"] == HOST_COMMIT
    assert (resources / "desktop_backend.py").read_bytes() == Path(desktop_backend.__file__).read_bytes()
    assert _sha(index) == pin
    assert not list(resources.rglob(".git"))

    owned = desktop_artifacts.verify(index, host, gui, resources / desktop_artifacts.ROLE_LIBRARY, index_sha256=pin)
    # Stage from the already verified snapshot even if portable input changes subsequently.
    host.write_bytes(b"changed")
    stage = tmp_path / "stage"
    stage.mkdir()
    source, dist, dist_pin = owned.materialize(stage)
    assert set(p.name for p in (source / "mile201").iterdir()) == {"__main__.py", "__init__.py", "cli.py"}
    assert (dist / "index.html").read_bytes() == payload["index.html"]
    assert dist_pin == hashlib.sha256(manifest).hexdigest()
    assert not list(stage.rglob(".git"))
    with pytest.raises(desktop_artifacts.DesktopArtifactError, match="SHA-256"):
        desktop_artifacts.verify(index, host, gui, resources / desktop_artifacts.ROLE_LIBRARY, index_sha256=pin)


@pytest.mark.parametrize("member", ["../escape.py", "src/mile201/.git/config", "src/mile201/CON.py",
                                    "src/mile201/ocean?.py", "src/mile201/CLI.py"])
def test_pinned_host_still_refuses_unsafe_archive_members(tmp_path, member):
    resources = tmp_path / "resources"
    index, host, gui, _, _ = _resources(resources, bad_member=member)
    with pytest.raises(desktop_artifacts.DesktopArtifactError, match="ungültigen Pfad"):
        desktop_artifacts.verify(index, host, gui, resources / desktop_artifacts.ROLE_LIBRARY, index_sha256=_sha(index))


def _packaged_module(monkeypatch, resources):
    tools = resources / "tools"
    tools.mkdir()
    packaged = tools / "desktop_artifacts.py"
    packaged.touch()
    monkeypatch.setattr(desktop_artifacts, "__file__", str(packaged))
    monkeypatch.setattr(desktop_backend, "__file__", str(resources / "desktop_backend.py"))
    monkeypatch.setattr(desktop_backend.sys, "executable", str(resources / "python" / "python.exe"))


@pytest.mark.parametrize("failure", ["no pin", "wrong pin", "missing host", "changed gui", "changed roles"])
def test_desktop_rejects_artifacts_before_workspace_writes(tmp_path, monkeypatch, failure):
    resources = tmp_path / "resources"
    index, host, gui, _, _ = _resources(resources)
    _packaged_module(monkeypatch, resources)
    monkeypatch.setattr(desktop_backend, "_current_package_root", lambda: None)
    pin = _sha(index)
    if failure == "no pin":
        pin = None
    elif failure == "wrong pin":
        pin = "0" * 64
    elif failure == "missing host":
        host.unlink()
    elif failure == "changed roles":
        (resources / desktop_artifacts.ROLE_LIBRARY).write_bytes(b"changed")
    else:
        gui.write_bytes(b"changed")
    workspace = tmp_path / "missing-parent" / "workspace"
    with pytest.raises((desktop_backend.DesktopRuntimeError, desktop_artifacts.DesktopArtifactError)):
        desktop_backend._serve(workspace, resources, lambda: False, public_runtime_sha256=pin)
    assert not workspace.parent.exists()


def test_a_first_start_that_failed_before_the_marker_can_be_repeated(tmp_path, monkeypatch):
    resources = tmp_path / "resources"
    index, *_ = _resources(resources)
    _packaged_module(monkeypatch, resources)
    monkeypatch.setattr(desktop_backend, "_current_package_root", lambda: None)
    monkeypatch.setattr(desktop_backend, "_configure_environment",
                        lambda _resources, state, **_options: state.mkdir(parents=True, exist_ok=True))
    monkeypatch.setattr(desktop_backend, "_end_descendants_with_this_process", lambda: None)  # this is pytest itself
    workspace = tmp_path / "workspace"
    marker = workspace / "mile201.desktop-artifacts.json"

    def start():
        desktop_backend._serve(workspace, resources, lambda: False, public_runtime_sha256=_sha(index))

    def killed_while_writing(path, _value):
        path.with_name(f".{path.name}.1234.tmp").write_text("{", encoding="utf-8")
        raise OSError("disk full")

    with monkeypatch.context() as full_disk:
        full_disk.setattr(ocean_lifecycle, "_write_json_private", killed_while_writing)
        with pytest.raises(OSError, match="disk full"):
            start()
    assert (workspace / ocean_lifecycle.START_LOCK).exists() and not marker.exists()

    def reached_the_launch(*args, **_options):
        options = dict(zip(args[-1][::2], args[-1][1::2], strict=True))
        roles = Path(options["--role-library"])
        assert roles.is_relative_to(resources) and options["--role-library-sha256"] == _sha(roles)
        raise RuntimeError("reached the launch")

    monkeypatch.setattr(ocean_lifecycle, "_mile201_source_runtime_spec", reached_the_launch)
    with pytest.raises(RuntimeError, match="reached the launch"):
        start()
    marker.unlink()
    (workspace / "notes.txt").write_text("someone else's file", encoding="utf-8")
    with pytest.raises(desktop_backend.DesktopRuntimeError, match="freien Workspace"):
        start()


def test_os_package_authority_applies_only_to_its_fixed_resource_path(tmp_path, monkeypatch):
    package_root = tmp_path / "app"
    resources = package_root / "ocean-runtime"
    _resources(resources)
    _packaged_module(monkeypatch, resources)
    monkeypatch.setattr(desktop_backend, "_current_package_root", lambda: package_root)
    assert desktop_backend._public_artifacts(resources, None).host_commit == HOST_COMMIT
    other = package_root / "other-resources"
    _resources(other)
    _packaged_module(monkeypatch, other)
    with pytest.raises(desktop_backend.DesktopRuntimeError, match="MSIX-Pakets"):
        desktop_backend._public_artifacts(other, None)


def test_desktop_launch_uses_the_bundled_interpreter_and_no_profile(tmp_path, monkeypatch):
    """A workspace environment made by `ocean env` must never replace the packaged Python."""
    source = tmp_path / "stage" / "source"
    (source / "mile201").mkdir(parents=True)
    (source / "mile201" / "__main__.py").touch()
    bundled = tmp_path / "package" / "python.exe"
    bundled.parent.mkdir()
    bundled.touch()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    seen = []
    monkeypatch.setattr(ocean_lifecycle, "workspace_python", lambda _workspace: pytest.fail("workspace environment used"))
    monkeypatch.setattr(ocean_lifecycle, "_validate_mile201_dependencies",
                        lambda python, *_args: seen.append(python[0]))
    launch = ocean_lifecycle._mile201_source_runtime_spec(
        source, workspace, "mile201", "127.0.0.1", 8812, ["--gui-dist", "gui"], executable=bundled, components=[],
    )
    assert launch["command"][0] == seen[0] == str(bundled)
    assert "--profile" not in launch["command"] and launch["command"][-2:] == ["--gui-dist", "gui"]
    with pytest.raises(ocean_lifecycle.LifecycleError, match="127.0.0.1"):
        ocean_lifecycle._mile201_source_runtime_spec(
            source, workspace, "mile201", "0.0.0.0", 8812, [], executable=bundled, components=[],
        )
