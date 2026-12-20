"""Hermetic gate tests. The native unsigned check is a separate Windows probe."""
from __future__ import annotations

import ctypes
import hashlib
import json
import sqlite3
import subprocess
import zipfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, nullcontext
from dataclasses import replace

import pytest

from tools import desktop_artifacts
from tools import msix_lifecycle_check as check

NAME = "OPEN201.UpdateFixture"
PUBLISHER = "CN=Fixture"


def _package(tmp_path, letter, version):
    path = tmp_path / (letter + ".msix")
    manifest = f"""
    <Package xmlns="http://schemas.microsoft.com/appx/manifest/foundation/windows10">
      <Identity Name="{NAME}" Publisher="{PUBLISHER}" ProcessorArchitecture="x64" Version="{version}"/>
      <Applications>
        <Application Id="Desktop" Executable="desktop.exe" EntryPoint="Windows.FullTrustApplication"/>
      </Applications>
    </Package>
    """
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("AppxManifest.xml", manifest)
        archive.writestr("desktop.exe", b"fixture")
        archive.writestr("ocean-runtime/" + desktop_artifacts.INDEX, json.dumps({
            "schema": desktop_artifacts.INDEX_SCHEMA, "host_commit": letter * 40,
        }))
    return check._inspect(path, hashlib.sha256(path.read_bytes()).hexdigest())


def test_unsigned_pair_reports_both_native_results_without_appx(tmp_path, monkeypatch):
    a = _package(tmp_path, "a", "0.0.1.0")
    b = _package(tmp_path, "b", "0.0.2.0")
    tool = tmp_path / "signtool.exe"
    tool.touch()
    commands = []

    def signature(command, **_):
        commands.append(command)
        return subprocess.CompletedProcess(command, 1)

    monkeypatch.setattr(check.subprocess, "run", signature)
    monkeypatch.setattr(check.win, "registrations", lambda *_: pytest.fail("read-only probe touched Appx"))
    report = check.preflight(a, b, name=NAME, publisher=PUBLISHER, signtool=tool)
    assert commands == [[str(tool), "verify", "/pa", "/all", str(p.path)] for p in (a, b)]
    assert report["status"] == "held" and report["os_registration_mutated"] is False
    assert report["signatures"] == {label: {"package_signature_member": False, "trusted": False, "signtool_exit": 1}
                                    for label in ("A", "B")}


def test_external_hash_and_family_or_version_gate(tmp_path, monkeypatch):
    a = _package(tmp_path, "a", "0.0.1.0")
    b = _package(tmp_path, "b", "0.0.2.0")
    tool = tmp_path / "signtool.exe"
    tool.touch()
    monkeypatch.setattr(check, "_signtool", lambda *_: pytest.fail("invalid inputs reached SignTool"))
    with pytest.raises(check.CycleError, match="SHA-256-Pin"):
        check._inspect(a.path, "0" * 64)
    with pytest.raises(check.CycleError, match="Familie"):
        check.preflight(a, replace(b, publisher="CN=Another"), name=NAME, publisher=PUBLISHER, signtool=tool)
    with pytest.raises(check.CycleError, match="höher"):
        check.preflight(b, a, name=NAME, publisher=PUBLISHER, signtool=tool)


def test_preflight_names_the_windows_edition_and_whether_the_runtime_changes(tmp_path, monkeypatch):
    a = _package(tmp_path, "a", "0.0.1.0")
    b = _package(tmp_path, "b", "0.0.2.0")
    tool = tmp_path / "signtool.exe"
    tool.touch()
    monkeypatch.setattr(check, "_signtool", lambda *_: {"trusted": True})
    monkeypatch.setattr(check.platform, "win32_edition", lambda: "ServerDatacenter")
    report = check.preflight(a, b, name=NAME, publisher=PUBLISHER, signtool=tool)
    assert report["status"] == "verified" and report["runtime_generation_changes"] is True
    assert report["windows"]["edition"] == "ServerDatacenter"
    same = check.preflight(a, replace(b, index_sha256=a.index_sha256), name=NAME, publisher=PUBLISHER, signtool=tool)
    assert same["runtime_generation_changes"] is False


def test_windows_unsigned_package_cannot_apply_even_to_requested_host(tmp_path, monkeypatch, capsys):
    if check.os.name != "nt":
        pytest.skip("local Windows command guard")
    a = _package(tmp_path, "a", "0.0.1.0")
    b = _package(tmp_path, "b", "0.0.2.0")
    tool = tmp_path / "signtool.exe"
    tool.touch()
    monkeypatch.setattr(check, "_signtool", lambda *_: {"package_signature_member": False,
                                                       "trusted": False, "signtool_exit": 1})
    monkeypatch.setattr(check, "apply_cycle", lambda *args, **kwargs: pytest.fail("unsigned package reached apply"))
    exit_code = check.main(["--package-a", str(a.path), "--sha256-a", a.sha256, "--package-b", str(b.path),
                            "--sha256-b", b.sha256, "--fixture-name", NAME, "--publisher", PUBLISHER,
                            "--signtool", str(tool), "--apply", "--target-host", check.platform.node()])
    assert exit_code == 2 and json.loads(capsys.readouterr().out)["os_registration_mutated"] is False


def test_existing_registration_stops_before_any_appx_write(tmp_path, monkeypatch):
    if check.os.name != "nt":
        pytest.skip("local Windows apply guard")
    a = _package(tmp_path, "a", "0.0.1.0")
    b = _package(tmp_path, "b", "0.0.2.0")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    monkeypatch.setattr(check.win, "registrations", lambda *_: [{"name": NAME}])
    monkeypatch.setattr(check.win, "add", lambda *_: pytest.fail("existing fixture was modified"))
    monkeypatch.setattr(check.win, "remove", lambda *_: pytest.fail("existing fixture was removed"))
    with pytest.raises(check.CycleError, match="bereits"):
        check.apply_cycle(a, b, target=check.platform.node(), signtool=tmp_path / "signtool.exe", timeout=1, report={})


@pytest.mark.parametrize("left_over", [check.APP_DATA, "Packages/" + NAME + "_fixturefamily"])
def test_existing_app_data_stops_before_any_appx_call(tmp_path, monkeypatch, left_over):
    if check.os.name != "nt":
        pytest.skip("local Windows apply guard")
    a = _package(tmp_path, "a", "0.0.1.0")
    b = _package(tmp_path, "b", "0.0.2.0")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    (tmp_path / left_over).mkdir(parents=True)
    monkeypatch.setattr(check.win, "registrations", lambda *_, **__: pytest.fail("Windows was asked despite old data"))
    with pytest.raises(check.CycleError, match="frisches"):
        check.apply_cycle(a, b, target=check.platform.node(), signtool=tmp_path / "signtool.exe", timeout=1, report={})


@pytest.mark.parametrize("location", ["package", "redirected", "profile"])
def test_ready_finds_the_data_where_windows_really_put_it(tmp_path, monkeypatch, location):
    package = _package(tmp_path, "b", "0.0.2.0")
    family = NAME + "_fixturefamily"
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    workspace = check._workspaces(family)[location]
    (workspace / "state").mkdir(parents=True)
    (workspace / "state" / "mile201.db").touch()
    (workspace / check.PUBLIC_MARKER).write_text(json.dumps({
        "schema": check.PUBLIC_WORKSPACE, "package_version": package.version,
        "index_sha256": package.index_sha256, "host_commit": package.host_commit,
    }))
    (workspace / "ocean.runtime.json").write_text(json.dumps({
        "runtime_id": "mile201", "status": "running", "instance_id": "owned",
        "runtime_url": "http://127.0.0.1:8081", "control": {"host": "127.0.0.1", "port": 9970, "token": "control-secret"},
    }))
    (workspace / "logs").mkdir()
    (workspace / "logs" / "runtime.log").write_text(
        'Traceback (most recent call last):\n  File "C:\\Users\\private-name\\src\\db.py", line 33, in open\n'
        "    connect(path)\nsqlite3.OperationalError: C:\\Users\\private-name on port 8081 control-secret\n", encoding="utf-8")
    monkeypatch.setattr(check, "_tcp_open", lambda _: True)
    monkeypatch.setattr(check, "_health", lambda origin: origin == "http://127.0.0.1:8081")
    monkeypatch.setattr(check, "STEADY_SECONDS", 0)
    shell = type("Owned", (), {"closed": lambda self: False})()
    ready = check._read_ready(package, family, shell, 1)
    assert (ready["instance_id"], ready["ports"], ready["location"], ready["workspace"]) == (
        "owned", (8081, 9970), location, workspace)
    with pytest.raises(check.CycleError, match="Health") as caught:
        check._read_ready(replace(package, index_sha256="0" * 64), family, shell, 1)
    assert '"marker_differs_in": ["index_sha256"]' in str(caught.value) and '"runtime_status": "running"' in str(caught.value)
    assert '"trace": ["db.py:33 open", "OperationalError"]' in str(caught.value)
    assert not any(private in str(caught.value) for private in ("control-secret", "private-name", "8081"))


def test_an_app_that_drops_its_ready_runtime_fails(tmp_path, monkeypatch):
    evidence = {"instance_id": "owned", "workspace": tmp_path, "seconds": 1.0}
    state = tmp_path / check.RUNTIME_STATE
    shell = type("Owned", (), {"closed": lambda self: False})()
    monkeypatch.setattr(check, "STEADY_SECONDS", 1)
    state.write_text(json.dumps({"status": "running", "instance_id": "owned"}))
    assert check._stay_up(evidence, shell) is evidence
    for changed in ({"status": "stopped", "instance_id": "owned"}, {"status": "running", "instance_id": "other"}):
        state.write_text(json.dumps(changed))
        with pytest.raises(check.CycleError, match="kurz darauf beendet"):
            check._stay_up(evidence, shell)
    state.unlink()
    monkeypatch.setattr(check, "STEADY_SECONDS", -5)
    with pytest.raises(check.CycleError, match="nicht mehr lesbar"):
        check._stay_up(evidence, shell)


def test_close_continues_until_the_start_page_is_closed_too():
    windows = ["start page", "app"]
    shell = type("Shell", (), {"request_close": lambda self: windows.pop(), "closed": lambda self: not windows})()
    check._close(shell, None, 5)
    assert not windows


def test_failed_close_keeps_the_first_error():
    with pytest.raises(check.CycleError) as caught:
        try:
            raise check.CycleError("not ready.")
        finally:
            check._close(type("Shell", (), {"request_close": lambda self: None, "closed": lambda self: False})(), None, 0)
    assert check._message(caught.value).startswith("not ready. Shell-Ende")


def test_only_real_windows_are_asked_to_close():
    if check.os.name != "nt":
        pytest.skip("native Windows messages")

    def asked():
        user, w = ctypes.WinDLL("user32", use_last_error=True), check.win.w
        api = check.win._api
        # Windows of this thread live on a desktop of their own, so nobody sees them.
        desktop = api(user, "CreateDesktopW", w.HANDLE, w.LPCWSTR, w.LPCWSTR, w.LPVOID, w.DWORD, w.DWORD, w.LPVOID)(
            "mile201-test", None, None, 0, 0x10000000, None)
        assert desktop and api(user, "SetThreadDesktop", w.BOOL, w.HANDLE)(desktop)
        create = api(user, "CreateWindowExW", w.HWND, w.DWORD, w.LPCWSTR, w.LPCWSTR, w.DWORD, *[ctypes.c_int] * 4,
                     w.HWND, w.HMENU, w.HINSTANCE, w.LPVOID)
        peek = api(user, "PeekMessageW", w.BOOL, ctypes.POINTER(w.MSG), w.HWND, w.UINT, w.UINT, w.UINT)
        made = {name: create(extended, "STATIC", name, style, 0, 0, 9, 9, None, None, None, None) for name, extended, style in (
            ("app", 0, 0x10CF0000), ("internal", 0x80, 0x90000000), ("hidden", 0, 0x00CF0000))}
        shell = object.__new__(check.win.OwnedShell)
        shell.pid, shell.closed = check.os.getpid(), lambda: False
        assert all(made.values()) and shell.request_close()
        return [name for name, window in made.items() if peek(ctypes.byref(w.MSG()), window, 0x10, 0x10, 1)]

    with ThreadPoolExecutor(1) as thread:
        assert thread.submit(asked).result(30) == ["app"]


@pytest.mark.parametrize(("staged_remains", "removal_deletes_data"), [(False, True), (False, False), (True, True)])
def test_apply_order_and_current_user_only_removal(tmp_path, monkeypatch, staged_remains, removal_deletes_data):
    if check.os.name != "nt":
        pytest.skip("local Windows apply guard")
    a = _package(tmp_path, "a", "0.0.1.0")
    b = _package(tmp_path, "b", "0.0.2.0")
    assigned = []
    events = []
    family = NAME + "_fixturefamily"
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "local"))
    workspace = check._workspaces(family)["package"]
    records = {label: {"name": NAME, "publisher": PUBLISHER, "version": pkg.version, "architecture": "X64",
                       "family": family, "full_name": f"{NAME}_{pkg.version}_x64__fixturefamily", "user_states": ["Installed"]}
               for label, pkg in (("A", a), ("B", b))}

    def registrations(name, *, all_users=False):
        assert name == NAME
        if all_users and staged_remains and events and events[-1][0] == "remove":
            return [{**records["B"], "user_states": ["Staged"]}]
        return assigned.copy()

    def add(path):
        label = path.stem
        events.append(("add", label, bool(assigned)))
        assigned[:] = [records[label]]

    def remove(full_name):
        assert assigned == [records["B"]]
        events.append(("remove", full_name))
        assigned.clear()
        if removal_deletes_data:
            (workspace / check.DATABASE).unlink()

    def ready(package, active_family, _shell, _timeout):
        assert active_family == family
        events.append(("ready", package.version))
        (workspace / "state").mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(workspace / check.DATABASE)) as database:
            database.execute(f"PRAGMA user_version = {6 if package is a else 7}")
        return {"instance_id": package.version, "ports": (8000, 9000), "workspace": workspace, "location": "package",
                "database": (workspace / check.DATABASE).stat().st_ino, "seconds": 1.0}

    monkeypatch.setattr(check, "preflight", lambda *args, **kwargs: {"status": "verified"})
    monkeypatch.setattr(check.win, "locked_package", lambda _: nullcontext())
    monkeypatch.setattr(check.win, "registrations", registrations)
    monkeypatch.setattr(check.win, "add", add)
    monkeypatch.setattr(check.win, "remove", remove)
    monkeypatch.setattr(check.win, "activate", lambda aumid: events.append(("activate", aumid)) or 1)
    def own_shell(_pid, full_name, executable):
        assert assigned[0]["full_name"] == full_name and executable == "desktop.exe"
        return type("Shell", (), {"release": lambda self: None})()

    monkeypatch.setattr(check.win, "OwnedShell", own_shell)
    monkeypatch.setattr(check, "_read_ready", ready)
    monkeypatch.setattr(check, "_close", lambda _shell, evidence, _timeout:
                        events.append(("closed", evidence["instance_id"])))
    report = {"os_registration_mutated": False}
    expected = pytest.raises(check.CycleError, match="systemweite Paketkatalog") if staged_remains else nullcontext()
    with expected:
        check.apply_cycle(a, b, target=check.platform.node(), signtool=tmp_path / "signtool.exe", timeout=1, report=report)
    assert events == [
        ("add", "A", False), ("activate", family + "!Desktop"), ("ready", a.version), ("closed", a.version),
        ("add", "B", True), ("activate", family + "!Desktop"), ("ready", b.version), ("closed", b.version),
        ("remove", records["B"]["full_name"]),
    ]
    assert report["fixture_registration_removed"] is True
    assert [step["database_schema"] for step in report["steps"]] == [6, 7]
    assert report["data"] == {"location": "package", "kept_after_update": True,
                              "kept_after_uninstall": not removal_deletes_data}
    assert report.get("remaining_all_users_package_states") == (["Staged"] if staged_remains else None)
