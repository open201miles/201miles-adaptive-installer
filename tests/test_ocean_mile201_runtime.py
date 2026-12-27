"""Exercise the mile201 adapter against the native lifecycle and GUI contracts."""

from __future__ import annotations

import json
import subprocess
import sys
import zipfile
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

import pytest

import ocean
from tools import ocean_lifecycle as lifecycle
from tools.fetch_place import place_gui_release
from tools.gui_consumer import MANIFEST, verify_gui_archive
from tools.runtime_supervisor import _child_environment


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    workspace = tmp_path.resolve()
    root = workspace / "modules" / "mile201"
    source = root / "src" / "mile201"
    source.mkdir(parents=True)
    (source / "__main__.py").write_text("", encoding="utf-8")
    (source / "cli.py").write_text(
        "import argparse\n\n"
        "def main():\n    return None\n\n"
        "def build_parser():\n"
        "    parser = argparse.ArgumentParser()\n"
        "    commands = parser.add_subparsers(dest='command')\n"
        "    serve = commands.add_parser('serve')\n"
        "    serve.add_argument('--profile', default=None)\n"
        "    return parser\n",
        encoding="utf-8",
    )
    proof = {
        "head": "b" * 40,
        "provider_id": "mile201",
        "repository": lifecycle.MILE201_REPOSITORY,
        "manifest": str(root / "ellmos-module.v2.json"),
        "verified_provides": ["runtime.host"],
    }
    binding = {
        "catalog_id": "mile201",
        "placement_id": "mile201",
        "repository": lifecycle.MILE201_REPOSITORY,
        "commit": proof["head"],
        "provider_manifest": "ellmos-module.v2.json",
        "required_provides": ["runtime.host"],
        "provider_verified": True,
        "verification": proof.copy(),
    }
    component = {
        "kind": "module",
        "ref": "module:mile201",
        "status": "resolved",
        "from_bundles": ["bundle:marker"],
        "detail": {
            "catalog_id": "mile201",
            "local_path": str(root),
            "entrypoints": {"service": "mile201 serve"},
            "provides": ["runtime.host"],
            "package": "mile201",
            "source_type": "git-repository",
            "catalog_repository_matches_binding": True,
            "binding": binding,
        },
    }

    def observe_provider(path, candidate_binding):
        # Installed starts read the same binding back from the JSON snapshot.
        assert path == root and candidate_binding == binding
        return proof.copy()

    monkeypatch.setattr(lifecycle, "verify_bound_provider", observe_provider)
    return workspace, component


@pytest.fixture
def installed_gui(tmp_path):
    commit = "a" * 40
    content = b"<html>verified kit</html>"
    manifest = json.dumps({
        "schema": "ellmos-system-gui.dist.v1",
        "source_commit": commit,
        "files": {"index.html": sha256(content).hexdigest()},
    }).encode("utf-8")
    archive = tmp_path / "gui.zip"
    with zipfile.ZipFile(archive, "w") as file:
        file.writestr("LICENSE", b"MIT")
        file.writestr(MANIFEST, manifest)
        file.writestr("dist/index.html", content)
    digest = sha256(archive.read_bytes()).hexdigest()
    release = verify_gui_archive(archive, commit, digest)
    installed = place_gui_release(release, tmp_path, apply=True)
    component = {
        "kind": "module",
        "ref": "module:ellmos-system-gui",
        "status": "resolved",
        "detail": {
            "catalog_id": "ellmos-system-gui",
            "local_path": installed.detail["dest"],
            "provides": ["shared-gui.host"],
            "source_commit": commit,
            "archive_sha256": digest,
        },
    }
    return component, manifest


def build_spec(runtime, extra=(), *, host="127.0.0.1"):
    workspace, component = runtime
    components = [component, *extra]
    return lifecycle._runtime_spec_for_provider(
        lifecycle.select_runtime_provider(components),
        components, workspace, workspace / "sovereign.manifest.json", host, 8765,
    )


def test_mile201_runtime_uses_workspace_paths_and_no_inherited_gui_or_credentials(runtime, monkeypatch):
    workspace, _ = runtime
    monkeypatch.setattr(lifecycle, "_validate_mile201_dependencies", lambda *_args: None)
    for key in ("MILE201_GUI_DIST", "MILE201_GUI_MANIFEST_SHA256", "MILE201_DB_PATH",
                "MILE201_AUTH_TOKEN", "PYTHONPATH", "OneDrive"):
        monkeypatch.setenv(key, "must-not-be-inherited")
    spec = build_spec(runtime)
    args = spec["command"]
    assert spec["runtime_id"] == "mile201"
    assert spec["bind"] == {"host": "127.0.0.1", "port": 8765}
    assert spec["health_url"] == "http://127.0.0.1:8765/health"
    assert spec["cwd"] == str(workspace)
    assert "-I" in args
    assert args[args.index("--workspace") + 1] == str(workspace)
    assert args[args.index("--db") + 1] == str(workspace / "state" / "mile201.db")
    assert args[args.index("--control-port") + 1] == "0"
    assert "--gui-dist" not in args and "--gui-manifest-sha256" not in args
    env = _child_environment(spec)
    assert env["HOME"] == str(workspace / "state" / "home")
    assert "must-not-be-inherited" not in env.values()


@pytest.fixture
def running(runtime, monkeypatch):
    """A running host; records the command instead of starting it."""
    workspace, _component = runtime
    monkeypatch.setattr(lifecycle, "_validate_mile201_dependencies", lambda *_args: None)
    spec = build_spec(runtime)
    (workspace / lifecycle.RUNTIME_SPEC).write_text(json.dumps(spec), encoding="utf-8")
    live = {"id": "mile201", "control": "running", "health": "ok", "url": "http://127.0.0.1:8765"}
    calls = []

    def run(command, **options):
        calls.append((command, options))
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(lifecycle, "status_for_workspace", lambda _workspace: {"runtime": live})
    monkeypatch.setattr(lifecycle.subprocess, "run", run)
    monkeypatch.setattr(lifecycle.sys.stdout, "isatty", lambda: True, raising=False)
    return workspace, spec, live, calls


def test_pair_uses_the_interpreter_sources_and_database_of_the_running_host(running):
    workspace, spec, _live, calls = running
    assert lifecycle.pair_device_for_workspace(workspace) == "http://127.0.0.1:8765/token-dashboard"
    [(command, options)] = calls
    serve = spec["command"].index("serve")
    assert command == [
        *spec["command"][:serve], "devices", "pair", "--db", str(workspace / "state" / "mile201.db"),
    ]
    assert options["env"]["HOME"] == spec["env"]["HOME"]
    # The one-time code must reach the terminal only, never this process.
    assert not {"capture_output", "stdout", "stderr"} & set(options)


@pytest.mark.parametrize("change, message", [
    ({"control": "stopped", "health": "unavailable"}, "ocean start"),
    ({"id": "bach"}, "nur für den mile201-Host"),
])
def test_pair_needs_a_running_mile201_host(running, change, message):
    workspace, _spec, live, calls = running
    live.update(change)
    with pytest.raises(lifecycle.LifecycleError, match=message):
        lifecycle.pair_device_for_workspace(workspace)
    assert not calls


def test_pair_shows_no_code_outside_a_terminal(running, monkeypatch):
    workspace, _spec, _live, calls = running
    monkeypatch.setattr(lifecycle.sys.stdout, "isatty", lambda: False, raising=False)
    with pytest.raises(lifecycle.LifecycleError, match="interaktiven Terminal"):
        lifecycle.pair_device_for_workspace(workspace)
    assert not calls


@pytest.mark.parametrize("product,check", [
    ("mile201", lambda folder: lifecycle._validate_mile201_dependencies([sys.executable], folder, folder, {})),
    ("mile200", lambda folder: lifecycle._validate_bach_dependencies(lifecycle.Path(sys.executable), folder, {})),
])
def test_a_slow_package_check_is_not_reported_as_a_broken_interpreter(tmp_path, monkeypatch, product, check):
    assert lifecycle.DEPENDENCY_CHECK_TIMEOUT >= 60  # 15 seconds were too short for a cold first start
    monkeypatch.setattr(lifecycle, "DEPENDENCY_CHECK_TIMEOUT", 0.001)
    with pytest.raises(lifecycle.LifecycleError, match=f"{product} ließen sich nicht innerhalb von 0.001 Sekunden laden"):
        check(tmp_path)


def test_up_resolves_a_relative_workspace_before_the_transaction(tmp_path, monkeypatch):
    """A relative path used to fail after the whole download: proof and placement differed."""
    seen = []

    def stop(*, transaction_options, **_options):
        seen.append(transaction_options["workspace"])
        if not transaction_options["apply"]:
            assert not transaction_options["workspace"].exists()
            return {}, {}, ""
        raise lifecycle.LifecycleError("stop here")

    monkeypatch.setattr(lifecycle, "_run_transaction_with_catalog_capture", stop)
    monkeypatch.setattr(lifecycle, "_assert_runtime_start_available", lambda workspace, **_options: seen.append(workspace))
    monkeypatch.chdir(tmp_path)
    unused = tmp_path / "unused.json"
    with pytest.raises(lifecycle.LifecycleError, match="stop here"):
        lifecycle.up_from_paths(
            bundles_root=tmp_path, system_manifest=unused, modules_catalog=unused, skills_registry=unused,
            source_pins=unused, workspace=lifecycle.Path("new") / ".." / "workspace", host="127.0.0.1", port=8871,
        )
    assert seen == [(tmp_path / "workspace").resolve()] * 3


@pytest.fixture
def installed(runtime, monkeypatch):
    """An installed, stopped workspace whose start only records the built launch command."""
    workspace, component = runtime
    monkeypatch.setattr(lifecycle, "_validate_mile201_dependencies", lambda *_args: None)
    (workspace / "sovereign.manifest.json").write_text("{}", encoding="utf-8")
    (workspace / lifecycle.INSTALL_STATE).write_text(json.dumps({
        "schema": "ellmos.open-ocean-install-state.v1", "plan": {"transaction": {"components": [component]}},
    }), encoding="utf-8")
    (workspace / lifecycle.RUNTIME_SPEC).write_text(
        json.dumps({"bind": {"host": "127.0.0.1", "port": 8765}}), encoding="utf-8")
    live = {"control": "stopped", "health": "unavailable", "id": "mile201", "url": "http://127.0.0.1:8765"}
    commands = []

    def fake_start(launch, _workspace, **_options):
        commands.append(launch["command"])
        return {"status": "running", "runtime_url": live["url"], "instance_id": "test"}

    monkeypatch.setattr(lifecycle, "status_for_workspace", lambda _workspace: {"runtime": live})
    monkeypatch.setattr(lifecycle, "_tcp_endpoint_open", lambda *_args: False)
    monkeypatch.setattr(lifecycle, "_start_runtime_launch_locked", fake_start)
    return workspace, live, commands


@pytest.mark.parametrize("fault", ["logs-file", "log-directory", "hard-link", "permission"])
def test_cli_start_log_error_precedes_chat_and_launch(installed, monkeypatch, capsys, fault):
    workspace, _live, commands = installed
    log = workspace / "logs" / "runtime.log"
    if fault == "logs-file":
        log.parent.write_bytes(b"keep")
    elif fault == "log-directory":
        log.mkdir(parents=True)
    elif fault == "hard-link":
        log.parent.mkdir()
        log.hardlink_to(workspace / lifecycle.INSTALL_STATE)
        original = log.read_bytes()
    else:
        original_open = Path.open

        def deny_log(path, *args, **kwargs):
            if path == log:
                raise PermissionError("private-token")
            return original_open(path, *args, **kwargs)

        monkeypatch.setattr(Path, "open", deny_log)
    assert ocean.main(["start", "--workspace", str(workspace), "--chat-model", "new", "--json"]) == 4
    output = capsys.readouterr()
    assert not output.out and "logs/runtime.log" in output.err
    assert "private-token" not in output.err and "Traceback" not in output.err
    assert not commands and not (workspace / lifecycle.MILE201_CHAT_CONFIG).exists()
    if fault == "logs-file":
        assert log.parent.read_bytes() == b"keep"
    elif fault == "hard-link":
        assert log.read_bytes() == original
    with lifecycle._start_lock(workspace):
        pass


def test_cli_start_log_only_for_a_new_admitted_launch(installed, monkeypatch, capsys):
    workspace, live, commands = installed
    args = ["start", "--workspace", str(workspace), "--json"]
    log = workspace / "logs" / "runtime.log"
    live.update(control="running", health="ok")
    assert ocean.main(args) == 0 and json.loads(capsys.readouterr().out)["reused"]
    live.update(control="stopped", health="unavailable")
    monkeypatch.setattr(lifecycle, "_tcp_endpoint_open", lambda *_args: True)
    assert ocean.main(args) == 4 and "belegt" in capsys.readouterr().err
    assert not log.parent.exists() and not commands
    monkeypatch.setattr(lifecycle, "_tcp_endpoint_open", lambda *_args: False)
    log.parent.mkdir()
    log.write_bytes(b"earlier start")
    stderr = sys.stderr
    assert ocean.main(args) == 0 and sys.stderr is stderr
    assert not json.loads(capsys.readouterr().out)["reused"] and len(commands) == 1
    contents = log.read_bytes()
    assert contents.startswith(b"earlier start") and contents.count(b"ocean.py start stderr") == 1


@pytest.mark.parametrize("reused", [False, True])
@pytest.mark.parametrize("headless", [False, True])
def test_cli_start_only_prints_the_url_to_stdout(installed, monkeypatch, capsys, reused, headless):
    workspace, live, commands = installed
    if reused:
        live.update(control="running", health="ok")
    if headless:
        monkeypatch.setattr(sys, "stderr", None)
    assert ocean.main(["start", "--workspace", str(workspace)]) == 0
    output = capsys.readouterr()
    assert output.out == f"{live['url']}\n"
    assert ("ocean pair --workspace" in output.err) is (not headless)
    assert len(commands) == (0 if reused else 1)


@pytest.mark.parametrize("headless", [False, True])
def test_cli_start_log_preserves_launch_diagnostics_and_exit_code(installed, monkeypatch, capsys, headless):
    workspace, _live, commands = installed

    def fail(*args, **kwargs):
        raise lifecycle.LifecycleError("Start fehlgeschlagen", exit_code=5)

    monkeypatch.setattr(lifecycle, "_start_runtime_launch_locked", fail)
    if headless:
        monkeypatch.setattr(sys, "stderr", None)
    stderr = sys.stderr
    assert ocean.main(["start", "--workspace", str(workspace), "--json"]) == 5
    assert sys.stderr is stderr and not commands
    output = capsys.readouterr()
    assert not output.out and output.err.count("Start fehlgeschlagen") == (0 if headless else 1)
    assert (workspace / "logs" / "runtime.log").read_text(encoding="utf-8").count("Start fehlgeschlagen") == 1


def test_start_saves_the_chat_model_for_every_later_start(installed):
    workspace, _live, commands = installed
    lifecycle.start_installed_runtime(workspace)
    assert not any(arg.startswith("--gui-chat") for arg in commands[-1])
    lifecycle.start_installed_runtime(workspace, chat_model="qwen3.8:27b")
    expected = ["--gui-chat-base-url=http://127.0.0.1:11434/v1", "--gui-chat-model=qwen3.8:27b"]
    assert [arg for arg in commands[-1] if arg.startswith("--gui-chat")] == expected
    lifecycle.start_installed_runtime(workspace)
    assert [arg for arg in commands[-1] if arg.startswith("--gui-chat")] == expected
    lifecycle.start_installed_runtime(workspace, chat_base_url="http://127.0.0.1:1234/v1")
    assert commands[-1][-2:] == ["--gui-chat-base-url=http://127.0.0.1:1234/v1", "--gui-chat-model=qwen3.8:27b"]


def test_busy_workspace_preserves_chat_settings_and_does_not_start(installed):
    workspace, _live, commands = installed
    settings = workspace / lifecycle.MILE201_CHAT_CONFIG
    original = json.dumps({"model": "one", "base_url": lifecycle.DEFAULT_CHAT_BASE_URL}).encode()
    settings.write_bytes(original)
    with lifecycle._start_lock(workspace), pytest.raises(lifecycle.LifecycleError, match="läuft bereits"):
        lifecycle.start_installed_runtime(workspace, chat_model="two")
    assert settings.read_bytes() == original and not commands
    lifecycle.start_installed_runtime(workspace, chat_model="two")
    assert json.loads(settings.read_bytes())["model"] == "two"


@pytest.mark.parametrize("command", ["up", "start"])
@pytest.mark.parametrize("operation", ["mkdir", "open"])
def test_lock_permission_failure_precedes_running_host_reuse_or_apply(installed, monkeypatch, command, operation):
    workspace, live, commands = installed
    live.update(control="running", health="ok")
    lock = workspace / lifecycle.START_LOCK
    lock.touch()
    original = getattr(Path, operation)

    def deny_lock(path, *args, **kwargs):
        if path == (workspace if operation == "mkdir" else lock):
            raise PermissionError("access denied")
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, operation, deny_lock)
    monkeypatch.setattr(lifecycle, "run_transaction", lambda **kw: pytest.fail("unexpected transaction"))
    with pytest.raises(lifecycle.LifecycleError, match="Startsperre") as caught:
        if command == "start":
            lifecycle.start_installed_runtime(workspace)
        else:
            lifecycle.up_from_paths(
                bundles_root=workspace, system_manifest=workspace, modules_catalog=workspace,
                skills_registry=workspace, source_pins=workspace, workspace=workspace, host="127.0.0.1", port=8765,
            )
    assert caught.value.exit_code == 4 and isinstance(caught.value.__cause__, PermissionError)
    assert not commands and not (workspace / lifecycle.MILE201_CHAT_CONFIG).exists()


@pytest.mark.parametrize("command", ["up", "start"])
def test_new_journal_after_recovery_blocks_writes_under_the_lock(installed, monkeypatch, command):
    from tools import desktop_update

    workspace, _live, commands = installed
    journal = workspace / desktop_update.MILE201_PROFILE / desktop_update.JOURNAL_NAME
    lock = lifecycle._start_lock

    def recover(path):
        # Recovery itself takes the workspace lock. It must finish before the
        # normal start path tries to acquire it.
        with lock(path):
            journal.parent.mkdir()

    @contextmanager
    def lock_after_interrupted_update(path):
        with lock(path):
            journal.write_bytes(b"{}")
            yield

    monkeypatch.setattr(lifecycle, "finish_interrupted_update", recover)
    monkeypatch.setattr(lifecycle, "_start_lock", lock_after_interrupted_update)
    monkeypatch.setattr(lifecycle, "_assert_runtime_start_available", lambda *a, **kw: pytest.fail("late check"))
    with pytest.raises(lifecycle.LifecycleError, match="unterbrochene mile201-Aktualisierung"):
        if command == "start":
            lifecycle.start_installed_runtime(workspace, chat_model="new")
        else:
            lifecycle.up_from_paths(
                bundles_root=workspace, system_manifest=workspace, modules_catalog=workspace,
                skills_registry=workspace, source_pins=workspace, workspace=workspace, host="127.0.0.1", port=8765,
            )
    assert not commands and not (workspace / lifecycle.MILE201_CHAT_CONFIG).exists()
    with lock(workspace):
        assert journal.read_bytes() == b"{}"


@pytest.mark.parametrize("suffix", ["", "/control/"])
def test_start_reuses_only_the_exact_running_port(installed, suffix):
    workspace, live, commands = installed
    live.update(control="running", health="ok", url=f"http://127.0.0.1:8810{suffix}")
    with pytest.raises(lifecycle.LifecycleError, match="anderen Endpunkt"):
        lifecycle.start_installed_runtime(workspace, port=881)
    result = lifecycle.start_installed_runtime(workspace, port=8810)
    assert result["reused"] is True and result["runtime"]["url"] == live["url"]
    assert not commands


def test_start_rejects_a_malformed_running_url(installed):
    workspace, live, commands = installed
    live.update(control="running", health="ok", url="http://[invalid")
    with pytest.raises(lifecycle.LifecycleError, match="gültigen öffentlichen Endpunkt"):
        lifecycle.start_installed_runtime(workspace)
    assert not commands


def test_a_running_host_keeps_its_chat_settings(installed):
    workspace, live, _commands = installed
    lifecycle.start_installed_runtime(workspace, chat_model="one")
    live.update(control="running", health="ok")
    assert lifecycle.start_installed_runtime(workspace, chat_model="one")["reused"] is True
    with pytest.raises(lifecycle.LifecycleError, match="ocean down"):
        lifecycle.start_installed_runtime(workspace, chat_model="two")
    assert json.loads((workspace / lifecycle.MILE201_CHAT_CONFIG).read_text(encoding="utf-8"))["model"] == "one"


@pytest.mark.parametrize("settings", [
    {"chat_model": "m", "chat_base_url": "https://api.example.com/v1"},
    {"chat_model": "m", "chat_base_url": "http://127.0.0.1:11434"},
    {"chat_model": "m", "chat_base_url": "http://user:pw@127.0.0.1:11434/v1"},
    {"chat_model": "m", "chat_base_url": "http://127.0.0.1:99999/v1"},
    {"chat_model": "m", "chat_base_url": "http://localhost:11434/v1"},
    {"chat_model": "m", "chat_base_url": "http://@127.0.0.1:11434/v1"},
    {"chat_model": " "},
    {"chat_model": "a\nb"},
    {"chat_base_url": "http://127.0.0.1:11434/v1"},
])
def test_invalid_chat_settings_are_refused_before_writing(installed, settings):
    workspace, _live, commands = installed
    with pytest.raises(lifecycle.LifecycleError) as caught:
        lifecycle.start_installed_runtime(workspace, **settings)
    assert caught.value.exit_code == 2
    assert not commands and not (workspace / lifecycle.MILE201_CHAT_CONFIG).exists()


def test_mile201_requires_loopback_and_an_exact_public_binding(runtime):
    with pytest.raises(lifecycle.LifecycleError, match="127.0.0.1"):
        build_spec(runtime, host="0.0.0.0")
    _, component = runtime
    binding = component["detail"]["binding"]
    binding["repository"] = "https://example.invalid/wrong-package"
    with pytest.raises(lifecycle.LifecycleError, match="öffentliches Quellrepository"):
        build_spec(runtime)
    binding["provider_verified"] = False
    with pytest.raises(lifecycle.LifecycleError, match="verifizierten v2-Provider-Pin"):
        build_spec(runtime)


def test_a_plan_without_a_binding_names_the_missing_option(runtime):
    workspace, component = runtime
    component["status"] = "unresolved"
    del component["detail"]["binding"]
    with pytest.raises(lifecycle.LifecycleError, match="--component-bindings"):
        lifecycle._planned_bound_runtime({"components": [component]}, workspace)


def test_mile201_passes_manifest_digest_from_verified_installed_release(runtime, installed_gui, monkeypatch):
    gui, manifest = installed_gui
    monkeypatch.setattr(lifecycle, "_validate_mile201_dependencies", lambda *_args: None)
    command = build_spec(runtime, [gui])["command"]
    root = Path(gui["detail"]["local_path"])
    assert command[command.index("--gui-dist") + 1] == str(root / "dist")
    assert command[command.index("--gui-manifest-sha256") + 1] == sha256(manifest).hexdigest()
    assert gui["detail"]["archive_sha256"] not in command


@pytest.mark.parametrize("supports_profile", [True, False])
def test_mile201_passes_profile_only_when_the_pinned_cli_supports_it(runtime, monkeypatch, supports_profile):
    workspace, _component = runtime
    cli = workspace / "modules" / "mile201" / "src" / "mile201" / "cli.py"
    option = "    serve.add_argument('--profile', default=None)\n" if supports_profile else ""
    cli.write_text(
        "import argparse\n\ndef main():\n    return None\n\n"
        "def build_parser():\n    parser = argparse.ArgumentParser()\n"
        "    commands = parser.add_subparsers(dest='command')\n"
        "    serve = commands.add_parser('serve')\n" + option + "    return parser\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(lifecycle, "_validate_mile201_dependencies", lambda *_args: None)
    command = build_spec(runtime)["command"]
    assert ("--profile" in command) is supports_profile
    if supports_profile:
        assert command[command.index("--profile") + 1] == "marker"


def test_mile201_does_not_confuse_a_global_profile_option_with_serve_support(runtime, monkeypatch):
    workspace, _component = runtime
    cli = workspace / "modules" / "mile201" / "src" / "mile201" / "cli.py"
    cli.write_text(
        "import argparse\ndef build_parser():\n"
        "    parser = argparse.ArgumentParser()\n"
        "    parser.add_argument('--profile')\n"
        "    commands = parser.add_subparsers(dest='command')\n"
        "    commands.add_parser('serve')\n    return parser\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(lifecycle, "_validate_mile201_dependencies", lambda *_args: None)
    assert "--profile" not in build_spec(runtime)["command"]


def test_mile201_omits_profile_when_composition_has_no_profile_bundle(runtime, monkeypatch):
    _workspace, component = runtime
    component["from_bundles"] = ["bundle:plain"]
    monkeypatch.setattr(lifecycle, "_validate_mile201_dependencies", lambda *_args: None)
    assert "--profile" not in build_spec(runtime)["command"]


def test_mile201_requires_profile_modules_with_one_environment_command(runtime, monkeypatch):
    workspace, component = runtime
    checks = []

    def dependencies_available(args, **kwargs):
        return subprocess.CompletedProcess(args, 0, stdout="", stderr="")

    def missing_modules(root, python, components):
        checks.append((root, python, components))
        return ["fixture-module: installed distribution missing"]

    monkeypatch.setattr(lifecycle.subprocess, "run", dependencies_available)
    monkeypatch.setattr(lifecycle, "required_module_install_problems", missing_modules)
    with pytest.raises(lifecycle.LifecycleError, match="Pflichtmodule") as raised:
        build_spec(runtime)
    assert checks and checks[0][0] == workspace
    assert checks[0][2] == [component]
    assert str(raised.value).count("ocean env") == 1
    assert "ocean env --workspace" in str(raised.value) and "--apply" in str(raised.value)


def test_mile201_without_profile_does_not_require_profile_modules(runtime, monkeypatch):
    workspace, component = runtime
    component["from_bundles"] = ["bundle:plain"]
    monkeypatch.setattr(
        lifecycle.subprocess, "run",
        lambda args, **kwargs: subprocess.CompletedProcess(args, 0, stdout="", stderr=""),
    )
    monkeypatch.setattr(
        lifecycle, "required_module_install_problems",
        lambda *_args: pytest.fail("a composition without a profile must not require profile modules"),
    )
    source_root = workspace / "modules" / "mile201" / "src"
    lifecycle._validate_mile201_dependencies([sys.executable, "-I"], source_root, workspace, {}, [component])


@pytest.mark.parametrize("damage", ["file", "missing-pin", "wrong-pin"])
def test_mile201_rejects_unverified_shared_gui_before_state_creation(runtime, installed_gui, damage):
    workspace, _ = runtime
    gui, _manifest = installed_gui
    detail = gui["detail"]
    if damage == "file":
        (Path(detail["local_path"]) / "dist" / "index.html").write_bytes(b"edited")
    elif damage == "missing-pin":
        del detail["archive_sha256"]
    else:
        detail["archive_sha256"] = "0" * 64
    with pytest.raises(lifecycle.LifecycleError, match="GUI"):
        build_spec(runtime, [gui])
    assert not (workspace / "state").exists()


def test_mile201_does_not_ignore_a_gui_source_without_a_release(runtime):
    gui = {"kind": "module", "ref": "module:201miles-universal-gui", "status": "resolved",
           "detail": {"provides": ["gui.static.distribution"]}}
    with pytest.raises(lifecycle.LifecycleError, match="genau ein aufgelöstes gemeinsames Release"):
        build_spec(runtime, [gui])


def test_mile201_rejects_missing_web_dependencies_before_serving(runtime, monkeypatch):
    workspace, _ = runtime

    def unavailable(args, **kwargs):
        assert "-I" in args and kwargs["cwd"] == workspace
        return subprocess.CompletedProcess(args, 1, stderr="No module named 'fastapi'")

    monkeypatch.setattr(lifecycle.subprocess, "run", unavailable)
    with pytest.raises(lifecycle.LifecycleError, match=r"Python-Pakete nicht laden lassen \(No module named 'fastapi'\)"):
        build_spec(runtime)
    assert not (workspace / "state" / "mile201.db").exists()


def _fake_workspace_environment(workspace: Path, *, receipt: bool) -> Path:
    from tools import ocean_pyenv

    python = ocean_pyenv._env_python(workspace / "pyenv")
    python.parent.mkdir(parents=True)
    python.write_text("", encoding="utf-8")
    if receipt:
        (workspace / "pyenv" / ocean_pyenv.RECEIPT).write_text(json.dumps({
            "schema": ocean_pyenv.RECEIPT_SCHEMA, "lock_sha256": "a" * 64, "interpreter": str(python),
        }), encoding="utf-8")
    return python


def test_mile201_starts_with_the_workspace_interpreter_only_when_its_receipt_is_valid(runtime, monkeypatch):
    workspace, _ = runtime
    seen = []
    monkeypatch.setattr(lifecycle, "_validate_mile201_dependencies", lambda python, *_args: seen.append(python[0]))
    python = _fake_workspace_environment(workspace, receipt=False)
    assert build_spec(runtime)["command"][0] == str(Path(sys.executable).absolute())
    (workspace / "pyenv" / "ocean-pyenv.receipt.json").write_text(json.dumps({
        "schema": "open-ocean.pyenv-receipt.v1", "lock_sha256": "a" * 64, "interpreter": str(python),
    }), encoding="utf-8")
    spec = build_spec(runtime)
    assert spec["command"][:5] == [str(python), "-I", "-B", "-X", "utf8"]
    assert spec["inherit_env"] is False
    assert seen[-1] == str(python)


def test_mile201_dependency_error_names_the_environment_command(runtime, monkeypatch):
    workspace, _ = runtime

    def unavailable(args, **kwargs):
        return subprocess.CompletedProcess(args, 1, stderr="No module named 'fastapi'")

    monkeypatch.setattr(lifecycle.subprocess, "run", unavailable)
    with pytest.raises(lifecycle.LifecycleError, match=r"ocean env --workspace .* --apply"):
        build_spec(runtime)


def test_mile201_bound_preview_does_not_report_unfetched_provider_ready(runtime):
    workspace, component = runtime
    component["status"] = "unresolved"
    binding = component["detail"]["binding"]
    report = {
        "components": [component],
        "fetch": [{
            "ref": "module:mile201", "action": "planned",
            "detail": {
                "pin_source": "component-binding", "catalog_id": "mile201", "placement_id": "mile201",
                "sha": binding["commit"], "repository": binding["repository"],
                "dest": str(workspace / "modules" / "mile201"),
            },
        }],
    }
    plan = lifecycle.lifecycle_plan(report, allow_planned_runtime=True, workspace=workspace)
    assert plan["runtime"]["id"] == "mile201"
    assert plan["runtime"]["source_pin"]["verified"] is False
    assert plan["readiness"]["runtime_host"] is False
    report["fetch"][0]["detail"]["sha"] = "0" * 40
    with pytest.raises(lifecycle.LifecycleError, match="Fetchplan"):
        lifecycle.lifecycle_plan(report, allow_planned_runtime=True, workspace=workspace)

OPERATOR_INPUTS = {
    "MILE201_BACKUP_DIR": "backup",
    "MILE201_BACKUP_DATABASES": "mile201.db,mile201.scheduler.db",
    "MILE201_ROLE_DISPATCH": "installed",
    "MILE201_COUNTS_DEVICE_ID": "1" * 32,
    "MILE201_PERSONAL_DEVICE_ID": "2" * 32,
    "MILE201_TAX_DEVICE_ID": "3" * 32,
    "MILE201_TAX_PROFILE": "separate test profile",
    "MILE201_FINANCE_DEVICE_ID": "4" * 32,
    "MILE201_FINANCE_SNAPSHOT_SHA256": "5" * 64,
}


def _operator_inputs(runtime, monkeypatch, features):
    workspace = runtime[0]
    monkeypatch.setattr(lifecycle, "_validate_mile201_dependencies", lambda *_args: None)
    monkeypatch.setenv("MILE201_OPERATOR_WORKSPACE", str(workspace))
    monkeypatch.setenv("MILE201_OPERATOR_FEATURES", features)
    values = {**OPERATOR_INPUTS, "MILE201_BACKUP_DIR": str(workspace.parent / "receipts")}
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    for name in ("AUTH_TOKEN", "DB_PATH", "GUI_CHAT_MODEL", "LOCK_ROOTS", "GUI_DIST"):
        monkeypatch.setenv(f"MILE201_{name}", "must-not-be-inherited")
    return values


@pytest.mark.parametrize(("features", "forwarded"), [
    ("backups", {"BACKUP_DIR", "BACKUP_DATABASES"}),
    ("roles", {"ROLE_DISPATCH"}),
    ("counts", {"COUNTS_DEVICE_ID"}),
    ("personal", {"PERSONAL_DEVICE_ID"}),
    ("tax", {"TAX_DEVICE_ID", "TAX_PROFILE"}),
    ("finance", {"FINANCE_DEVICE_ID", "FINANCE_SNAPSHOT_SHA256"}),
    ("backups,roles", {"ROLE_DISPATCH", "BACKUP_DIR", "BACKUP_DATABASES"}),
])
def test_operator_settings_are_independent_and_not_serialized(runtime, monkeypatch, features, forwarded):
    values = _operator_inputs(runtime, monkeypatch, features)
    spec = build_spec(runtime)
    assert not any(value in json.dumps(spec) for value in values.values())
    env = _child_environment(spec)
    expected = {"MILE201_" + key for key in forwarded}
    assert {key: env[key] for key in expected} == {key: values[key] for key in expected}
    assert not ((set(values) - expected) & env.keys())
    assert not ({"MILE201_OPERATOR_WORKSPACE", "MILE201_OPERATOR_FEATURES"} & env.keys())
    assert "must-not-be-inherited" not in env.values()
    for changed in ({"cwd": str(runtime[0].parent)}, {"runtime_id": "bach"}, {"runtime_id": "ellmos-core"}):
        assert not (_child_environment({**spec, **changed}).keys() & values.keys())


@pytest.mark.parametrize("scope", ["other", "relative", "absent", "features missing"])
def test_operator_settings_do_not_follow_other_workspaces_or_probes(runtime, monkeypatch, scope):
    values = _operator_inputs(runtime, monkeypatch, "backups,roles,personal,counts,tax,finance")
    if scope == "features missing":
        monkeypatch.delenv("MILE201_OPERATOR_FEATURES")
    elif scope == "absent":
        monkeypatch.delenv("MILE201_OPERATOR_WORKSPACE")
    else:
        monkeypatch.setenv("MILE201_OPERATOR_WORKSPACE", "." if scope == "relative" else str(runtime[0].parent))
    spec = build_spec(runtime)
    for target in (spec, {"inherit_env": False, "env": {}}):
        assert not (_child_environment(target).keys() & values.keys())


@pytest.mark.parametrize(("features", "missing"), [
    ("backups", "MILE201_BACKUP_DIR"),
    ("finance", "MILE201_FINANCE_SNAPSHOT_SHA256"),
    ("tax", "MILE201_TAX_PROFILE"),
    ("roles", "MILE201_ROLE_DISPATCH"),
    ("roles,roles", None),
    ("all", None),
])
def test_incomplete_operator_settings_fail_before_launch(runtime, monkeypatch, features, missing):
    _operator_inputs(runtime, monkeypatch, features)
    if missing:
        monkeypatch.delenv(missing)
    with pytest.raises(lifecycle.LifecycleError, match="MILE201_OPERATOR_FEATURES"):
        build_spec(runtime)

@pytest.mark.parametrize(("feature", "key", "invalid"), [
    ("roles", "MILE201_ROLE_DISPATCH", "other"),
    ("personal", "MILE201_PERSONAL_DEVICE_ID", "human name"),
    ("finance", "MILE201_FINANCE_SNAPSHOT_SHA256", "incomplete"),
    ("tax", "MILE201_TAX_PROFILE", " trailing "),
    ("backups", "MILE201_BACKUP_DIR", "../archive"),
])
def test_operator_settings_are_checked_without_echoing_values(runtime, monkeypatch, feature, key, invalid):
    _operator_inputs(runtime, monkeypatch, feature)
    monkeypatch.setenv(key, invalid)
    with pytest.raises(lifecycle.LifecycleError, match="MILE201_OPERATOR_FEATURES") as exc:
        build_spec(runtime)
    assert invalid not in str(exc.value)


def test_operator_settings_do_not_authorize_another_launch(runtime, monkeypatch):
    inputs = _operator_inputs(runtime, monkeypatch, "personal")
    spec = build_spec(runtime)
    assert _child_environment(spec)["MILE201_PERSONAL_DEVICE_ID"] == inputs["MILE201_PERSONAL_DEVICE_ID"]
    monkeypatch.setenv("MILE201_OPERATOR_FEATURES", "finance")
    assert not (_child_environment(spec).keys() & inputs.keys())
    assert not (_child_environment({"inherit_env": False, "cwd": str(runtime[0]),
                                   "runtime_id": "mile201"}).keys() & inputs.keys())

@pytest.mark.parametrize("names", [
    "other.db", "mile201.db,mile201.db", "mile201.db,../private.db", "mile201.db,other.txt",
])
def test_operator_backup_files_must_belong_to_the_workspace(runtime, monkeypatch, names):
    _operator_inputs(runtime, monkeypatch, "backups")
    monkeypatch.setenv("MILE201_BACKUP_DATABASES", names)
    with pytest.raises(lifecycle.LifecycleError, match="MILE201_OPERATOR_FEATURES"):
        build_spec(runtime)


def test_operator_backup_list_is_optional_and_probes_stay_isolated(runtime, monkeypatch):
    inputs = _operator_inputs(runtime, monkeypatch, "backups")
    monkeypatch.delenv("MILE201_BACKUP_DATABASES")
    spec = build_spec(runtime)
    env = _child_environment(spec)
    assert env["MILE201_BACKUP_DIR"] == inputs["MILE201_BACKUP_DIR"]
    assert "MILE201_BACKUP_DATABASES" not in env
    assert not (_child_environment({"inherit_env": False, "env": spec["env"]}).keys() & inputs.keys())
