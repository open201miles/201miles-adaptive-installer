"""Local-fixture tests for the per-module Ocean lifecycle command."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

import ocean
import tools.module_cli as module_cli
import tools.ocean_lifecycle as lifecycle
import tools.source_pins as source_pins
from tools.ocean_dev import main as ocean_dev_main
from tools.resolve_bundles import canonical_hash
from tools.source_pins import MARKER_SOURCE_PINS


REPO_ROOT = Path(__file__).resolve().parents[1]
REQUIRED_JSON_FIELDS = {
    "schema", "module", "pin", "source", "target", "action", "result", "receipt_path",
    "env_required", "env_hint", "changes", "foreign_content", "message", "quarantine_path",
}


def _git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args], cwd=cwd, capture_output=True, text=True, encoding="utf-8", check=True,
    )
    return result.stdout.strip()


def _commit_repo(root: Path, remote: str) -> str:
    _git(root, "init", "--initial-branch=main")
    _git(root, "config", "user.name", "Ocean Test")
    _git(root, "config", "user.email", "ocean-test@example.invalid")
    _git(root, "remote", "add", "origin", remote)
    _git(root, "add", ".")
    _git(root, "commit", "--no-gpg-sign", "-m", "seal local fixture")
    return _git(root, "rev-parse", "HEAD")


@pytest.fixture
def fixture(tmp_path: Path, request: pytest.FixtureRequest) -> dict[str, Path | str]:
    include_new_module = getattr(request, "param", False)
    recipe = tmp_path / "recipe"
    bindings_path = recipe / "manifests" / "component.registry.bindings.v1.json"
    crosswalk_path = recipe / "manifests" / "skills.registry.crosswalk.v1.json"
    bindings_path.parent.mkdir(parents=True)
    crosswalk_path.write_text(json.dumps({"skills": []}), encoding="utf-8")
    skills_registry = tmp_path / "skills-registry.json"
    skills_registry.write_text(json.dumps({"components": []}), encoding="utf-8")
    skills_uri = f"repo://open201miles/skills@{'a' * 40}/registry/components.json"
    bindings = {
        "schema": "ellmos.open-ocean-component-bindings.v1",
        "id": "fixture-bindings",
        "version": "1.0.0",
        "authority": {"kind": "integration-overlay", "runtime_authority": False},
        "bindings": {},
        "sources": {
            "registry:skills-components": {
                "uri": skills_uri,
                "sha256": hashlib.sha256(skills_registry.read_bytes()).hexdigest(),
            },
            "crosswalk:skills": {
                "uri": "repo://manifests/skills.registry.crosswalk.v1.json",
                "sha256": hashlib.sha256(crosswalk_path.read_bytes()).hexdigest(),
            },
        },
    }
    bindings["content_hash"] = canonical_hash(bindings)
    bindings_path.write_text(json.dumps(bindings), encoding="utf-8")
    bundle_dir = recipe / "manifests" / "bundles" / "fixture-bundle"
    bundle_dir.mkdir(parents=True)
    bundle = {
        "schema": "ellmos.bundle.v1",
        "id": "fixture-bundle",
        "version": "1.0.0",
        "components": [{
            "type": "module",
            "ref": {"ref": "module:fixture-module", "version": "0.1.0"},
            "role": "library",
            "requirement": "required",
            "provides": [],
            "consumes": [],
        }],
        "choice_groups": [],
    }
    if include_new_module:
        bundle["components"].append({
            **bundle["components"][0], "ref": {"ref": "module:new-module", "version": "0.1.0"},
            "requirement": "optional",
        })
    bundle["content_hash"] = canonical_hash(bundle)
    (bundle_dir / "bundle.v1.json").write_text(json.dumps(bundle), encoding="utf-8")
    recipe_origin = "https://example.invalid/installer-recipe.git"
    recipe_commit = _commit_repo(recipe, recipe_origin)

    system = tmp_path / "system.v1.json"
    system.write_text(json.dumps({
        "schema": "ellmos.system.v1",
        "id": "fixture-system",
        "authority": {"runtime_authority": False},
        "bundle_refs": [{"ref": "fixture-bundle", "content_hash": bundle["content_hash"]}],
    }), encoding="utf-8")
    source_pins = tmp_path / "source-pins.json"
    contract = {
        "schema": "ellmos.open-ocean-source-pins.v1",
        "id": "fixture-source-pins",
        "version": "1.0.0",
        "authority": {"kind": "integration-pin", "runtime_authority": False},
        "recipe": {
            "repository": recipe_origin,
            "commit": recipe_commit,
            "component_bindings": {
                "path": "manifests/component.registry.bindings.v1.json",
                "content_hash": bindings["content_hash"],
            },
            "skills_crosswalk": {
                "path": "manifests/skills.registry.crosswalk.v1.json",
                "sha256": hashlib.sha256(crosswalk_path.read_bytes()).hexdigest(),
            },
        },
        "skills_registry": {
            "uri": skills_uri,
            "sha256": hashlib.sha256(skills_registry.read_bytes()).hexdigest(),
        },
    }
    contract["content_hash"] = canonical_hash(contract)
    source_pins.write_text(json.dumps(contract), encoding="utf-8")

    module_source = tmp_path / "local-module"
    module_source.mkdir()
    (module_source / "pyproject.toml").write_text(
        "[build-system]\nrequires = ['fixture-build-backend>=1']\nbuild-backend = 'fixture_backend'\n"
        "[project]\nname = 'fixture-module'\nversion = '0.1.0'\n"
        "dependencies = ['fixture-runtime-dependency>=1']\n",
        encoding="utf-8",
    )
    (module_source / "module.py").write_text("VALUE = 'fixture'\n", encoding="utf-8")
    (module_source / "ellmos-module.v2.json").write_text(json.dumps({
        "schema": "ellmos.module.v2",
        "id": "fixture-module",
        "provides": ["fixture.capability"],
    }), encoding="utf-8")
    module_remote = tmp_path / "module-remote.git"
    module_repository = module_remote.as_uri()
    module_pin = _commit_repo(module_source, module_repository)
    _git(tmp_path, "clone", "--bare", str(module_source), str(module_remote))
    catalog = tmp_path / "modules.catalog.json"
    module = {
        "id": "fixture-module",
        "kind": "library",
        "package": "fixture-module",
        "provides": [],
        "requires": [],
        "entrypoints": {"service": "fixture-module serve"},
        "version": "0.1.0",
        "commit_sha": module_pin,
        "source_of_truth": {"type": "git-repository", "repository": module_repository},
    }
    modules = [module]
    if include_new_module:
        modules.append({**module, "id": "new-module"})
    catalog.write_text(json.dumps({"modules": modules}), encoding="utf-8")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    return {
        "recipe": recipe,
        "system": system,
        "skills_registry": skills_registry,
        "bindings": bindings_path,
        "source_pins": source_pins,
        "catalog": catalog,
        "workspace": workspace,
        "module_source": module_source,
        "module_pin": module_pin,
        "module_repository": module_repository,
    }


def _invoke(fixture: dict[str, Path | str], action: str = "install", *, apply: bool = False,
            module_id: str = "fixture-module", json_output: bool = True, **overrides) -> tuple[int, dict]:
    args = ["module", action]
    if action != "list":
        args.append(module_id)
    args.extend(_composition_args(fixture))
    if apply:
        args.append("--apply")
    if json_output:
        args.append("--json")
    for option, value in overrides.items():
        args.extend([f"--{option.replace('_', '-')}", str(value)])
    code = ocean.main(args)
    # CLI JSON is the sole stdout product in JSON mode; caller captures it with capsys.
    return code, {}


def _composition_args(fixture):
    return [
        "--bundles-root", str(fixture["recipe"]),
        "--system-manifest", str(fixture["system"]),
        "--modules-catalog", str(fixture["catalog"]),
        "--component-bindings", str(fixture["bindings"]),
        "--source-pins", str(fixture["source_pins"]),
        "--skills-registry", str(fixture["skills_registry"]),
        "--workspace", str(fixture["workspace"]),
    ]


def _invoke_json(fixture, capsys, action="install", *, apply=False, module_id="fixture-module", **overrides):
    code, _ = _invoke(fixture, action, apply=apply, module_id=module_id, **overrides)
    captured = capsys.readouterr()
    return code, json.loads(captured.out)


def _pin_catalog(fixture) -> str:
    catalog = Path(fixture["catalog"])
    original = catalog.read_bytes() + b"\n"
    expected = hashlib.sha256(original).hexdigest()
    catalog.write_bytes(original.replace(b"\n", b"\r\n"))
    path = Path(fixture["source_pins"])
    contract = json.loads(path.read_text(encoding="utf-8"))
    contract["recipe"]["modules_catalog"] = {"path": "marker/modules.catalog.json", "sha256": expected}
    contract["content_hash"] = canonical_hash(contract)
    path.write_text(json.dumps(contract), encoding="utf-8")
    return expected


@pytest.mark.parametrize("case", ["valid", "outside", "rehashed", "untracked", "registry"])
def test_marker_module_overlay_is_bound_to_recipe_commit(fixture, capsys, monkeypatch, case):
    recipe = Path(fixture["recipe"])
    marker = recipe / "marker"
    marker.mkdir()
    overlay = marker / "component-bindings.json"
    original = Path(fixture["bindings"])
    overlay.write_bytes(original.read_bytes())
    registry = marker / "registry-bindings.json"
    document = {
        "schema": "ellmos.component-registry-bindings.v1",
        "sources": json.loads(original.read_bytes())["sources"],
    }
    document["content_hash"] = canonical_hash(document)
    registry.write_text(json.dumps(document), encoding="utf-8")
    catalog = marker / "modules.catalog.json"
    catalog.write_bytes(Path(fixture["catalog"]).read_bytes())
    fixture.update(bindings=overlay, catalog=catalog)
    repository = "https://github.com/open201miles/201miles-bundles"
    _git(recipe, "remote", "set-url", "origin", repository)
    if case == "untracked":
        (recipe / ".gitignore").write_text("marker/component-bindings.json\n", encoding="utf-8")
    _git(recipe, "add", ".")
    _git(recipe, "commit", "-m", "Separate registry and module overlay")
    path = Path(fixture["source_pins"])
    pins = json.loads(path.read_bytes())
    pins["recipe"].update(
        repository=repository, commit=_git(recipe, "rev-parse", "HEAD"),
        component_bindings={"path": "marker/registry-bindings.json", "content_hash": document["content_hash"]},
        modules_catalog={"path": "marker/modules.catalog.json", "sha256": hashlib.sha256(catalog.read_bytes()).hexdigest()},
    )
    pins["content_hash"] = canonical_hash(pins)
    path.write_text(json.dumps(pins), encoding="utf-8")
    monkeypatch.setattr(source_pins, "MARKER_SOURCE_PINS", path)
    if case == "outside":
        external = path.parent / "external.json"
        external.write_bytes(overlay.read_bytes())
        fixture["bindings"] = external
    elif case == "registry":
        fixture["bindings"] = registry
    elif case == "rehashed":
        _git(recipe, "update-index", "--assume-unchanged", "marker/component-bindings.json")
        altered = json.loads(overlay.read_bytes())
        altered["id"] = "different-overlay"
        altered["content_hash"] = canonical_hash(altered)
        overlay.write_text(json.dumps(altered), encoding="utf-8")
    assert not _git(recipe, "status", "--porcelain")
    code, report = _invoke_json(fixture, capsys, "list")
    if case == "valid":
        assert code == 0, report
        assert report["modules"][0]["state"] == "absent"
        code, preview = _invoke_json(fixture, capsys)
        assert code == 0 and preview["pin"]["value"] == fixture["module_pin"]
    else:
        assert code == 3, report
        assert not report["modules"]
        assert {
            "rehashed": "Component-Bindings stimmen nicht",
            "outside": "Expected module bindings",
            "untracked": "Cannot read pinned module bindings",
            "registry": "unsupported component-binding schema",
        }[case] in report["message"]
    assert list(Path(fixture["workspace"]).iterdir()) == []


@pytest.mark.parametrize("command", ["plan", "up", "install", "remove"])
def test_public_contract_requires_catalog_pin(fixture, capsys, monkeypatch, command):
    path = Path(fixture["source_pins"])
    contract = json.loads(path.read_text(encoding="utf-8"))
    repository = "git@github.com:open201miles/201miles-bundles.git"
    _git(fixture["recipe"], "remote", "set-url", "origin", repository)
    contract["recipe"]["repository"] = repository
    contract["content_hash"] = canonical_hash(contract)
    path.write_text(json.dumps(contract), encoding="utf-8")

    if command in {"install", "remove"}:
        code, report = _invoke_json(fixture, capsys, command)
        message = report["message"]
    else:
        monkeypatch.setattr(lifecycle, "_assert_runtime_start_available", lambda *args, **kwargs: None)
        options = ["--apply"] if command == "up" else []
        code = ocean.main([command, *_composition_args(fixture), "--json", *options])
        message = capsys.readouterr().err
    assert code == 3
    assert "Im Quellenvertrag für marker fehlt der Modulkatalog-Pin (modules_catalog.sha256)." in message
    assert list(Path(fixture["workspace"]).iterdir()) == []


@pytest.mark.parametrize("command", ["plan", "up", "install"])
def test_public_contract_with_recomputed_hash_is_rejected(fixture, capsys, monkeypatch, command):
    contract = json.loads(MARKER_SOURCE_PINS.read_text(encoding="utf-8"))
    catalog = Path(fixture["catalog"])
    contract["recipe"]["modules_catalog"]["sha256"] = hashlib.sha256(catalog.read_bytes()).hexdigest()
    contract["content_hash"] = canonical_hash(contract)
    Path(fixture["source_pins"]).write_text(json.dumps(contract), encoding="utf-8")

    if command == "install":
        code, report = _invoke_json(fixture, capsys)
        message = report["message"]
    else:
        monkeypatch.setattr(lifecycle, "_assert_runtime_start_available", lambda *args, **kwargs: None)
        options = ["--apply"] if command == "up" else []
        code = ocean.main([command, *_composition_args(fixture), "--json", *options])
        message = capsys.readouterr().err
    assert code == 3
    assert "weicht vom mit diesem Installer mitgelieferten Vertrag" in message
    assert "Aktualisiere den Installer" in message
    assert "--repin ... --write" in message
    assert list(Path(fixture["workspace"]).iterdir()) == []


def test_plan_with_unpinned_missing_catalog_reports_path(fixture, capsys):
    catalog = Path(fixture["catalog"])
    catalog.unlink()

    assert ocean.main(["plan", *_composition_args(fixture), "--json"]) == 3
    assert f"Modulkatalog {catalog} fehlt." in capsys.readouterr().err
    assert list(Path(fixture["workspace"]).iterdir()) == []


@pytest.mark.parametrize("command", ["plan", "up", "install", "remove"])
@pytest.mark.parametrize("reason", ["fehlt", "ist keine reguläre Datei", "konnte nicht gelesen werden"])
def test_catalog_read_failure_reports_path_and_reason(fixture, capsys, monkeypatch, command, reason):
    _pin_catalog(fixture)
    catalog = Path(fixture["catalog"])
    open_path = Path.open

    def deny_catalog(path, *args, **kwargs):
        if path == catalog:
            raise PermissionError("Zugriff verweigert")
        return open_path(path, *args, **kwargs)

    if reason == "fehlt":
        catalog.unlink()
    elif reason == "ist keine reguläre Datei":
        catalog.unlink()
        catalog.mkdir()
    else:
        monkeypatch.setattr(Path, "open", deny_catalog)
    if command in {"install", "remove"}:
        code, report = _invoke_json(fixture, capsys, command)
        message = report["message"]
    elif command == "plan" and reason == "konnte nicht gelesen werden":
        # The plan transaction normally runs in a child process.
        code = ocean_dev_main([*_composition_args(fixture), "--json"])
        message = capsys.readouterr().err
    else:
        monkeypatch.setattr(lifecycle, "_assert_runtime_start_available", lambda *args, **kwargs: None)
        options = ["--apply"] if command == "up" else []
        code = ocean.main([command, *_composition_args(fixture), "--json", *options])
        message = capsys.readouterr().err
    assert code == 3
    assert f"Modulkatalog {catalog} {reason}" in message
    assert list(Path(fixture["workspace"]).iterdir()) == []


@pytest.mark.parametrize("command", ["plan", "up", "install", "remove"])
def test_changed_pinned_catalog_is_rejected(fixture, capsys, monkeypatch, command):
    expected = _pin_catalog(fixture)
    catalog = Path(fixture["catalog"])
    modified = catalog.read_bytes() + b" "
    catalog.write_bytes(modified)
    actual = hashlib.sha256(modified.replace(b"\r\n", b"\n")).hexdigest()
    if command in {"install", "remove"}:
        code, report = _invoke_json(fixture, capsys, command)
        message = report["message"]
    else:
        monkeypatch.setattr(lifecycle, "_assert_runtime_start_available", lambda *args, **kwargs: None)
        options = ["--apply"] if command == "up" else []
        code = ocean.main([command, *_composition_args(fixture), "--json", *options])
        message = capsys.readouterr().err
    assert code == 3
    assert f"SHA-256 des Modulkatalogs weicht ab ({catalog})" in message
    assert f"erwartet {expected}" in message
    assert f"tatsächlich {actual}" in message
    assert "Verwende mit --modules-catalog" in message
    assert list(Path(fixture["workspace"]).iterdir()) == []


@pytest.mark.parametrize("command", ["plan", "install"])
def test_resolution_and_fetch_use_the_verified_catalog_snapshot(fixture, capsys, monkeypatch, command):
    _pin_catalog(fixture)
    catalog = Path(fixture["catalog"])
    if command == "plan":
        from tools import ocean_dev as consumer
    else:
        consumer = module_cli
    verify = consumer.verify_source_pins

    def replace_after_verification(*args, **kwargs):
        result = verify(*args, **kwargs)
        catalog.write_bytes(b'{"modules": []}')
        return result

    monkeypatch.setattr(consumer, "verify_source_pins", replace_after_verification)
    if command == "plan":
        assert ocean_dev_main([*_composition_args(fixture), "--json"]) == 0
        outcome = json.loads(capsys.readouterr().out)["fetch"][0]
        assert outcome["action"] == "planned"
        assert outcome["detail"]["sha"] == fixture["module_pin"]
    else:
        code, report = _invoke_json(fixture, capsys, apply=True)
        assert code == 0
        assert report["result"] == "installed"
        assert report["pin"]["value"] == fixture["module_pin"]


@pytest.mark.parametrize("fixture", [True], indirect=True)
@pytest.mark.parametrize("pinned", [False, True])
def test_up_resolves_single_installed_module_and_rollback_preserves_it(fixture, capsys, monkeypatch, pinned):
    if pinned:
        _pin_catalog(fixture)
    else:
        path = Path(fixture["source_pins"])
        contract = json.loads(path.read_text(encoding="utf-8"))
        full_dev_path = REPO_ROOT / "architecture" / "ocean-full-dev.source-pins.v1.json"
        full_dev = json.loads(full_dev_path.read_text(encoding="utf-8"))
        assert "modules_catalog" not in full_dev["recipe"]
        contract["id"] = full_dev["id"]
        contract["recipe"]["repository"] = full_dev["recipe"]["repository"]
        _git(fixture["recipe"], "remote", "set-url", "origin", contract["recipe"]["repository"])
        contract["content_hash"] = canonical_hash(contract)
        path.write_text(json.dumps(contract), encoding="utf-8")
    warning = "Warnung: Der Modulkatalog ist im Quellenvertrag nicht gepinnt."
    for action, apply in (("install", True), ("remove", False)):
        code, _ = _invoke(fixture, action, apply=apply)
        assert code == 0
        assert capsys.readouterr().err.count(warning) == int(not pinned)
    workspace = fixture["workspace"]
    installed = workspace / "modules" / "fixture-module"
    log_path = workspace / "ocean-dev.activation-log.json"

    # Exercise the actual plan/up transaction without requiring a runtime provider or process.
    provider = lifecycle.RuntimeProvider("fixture", "module:runtime", workspace, {}, None, {})
    monkeypatch.setattr(lifecycle, "select_runtime_provider", lambda components: provider)
    monkeypatch.setattr(lifecycle, "_assert_runtime_start_available", lambda *args, **kwargs: None)
    monkeypatch.setattr(lifecycle, "_start_runtime_locked", lambda *args, **kwargs: {
        "status": "running", "runtime_url": "http://127.0.0.1", "instance_id": "fixture",
    })
    args = _composition_args(fixture)
    assert ocean.main(["plan", *args, "--json"]) == 0
    captured = capsys.readouterr()
    assert warning not in captured.err
    preview = json.loads(captured.out)
    assert preview["readiness"]["full_composition"]
    assert not log_path.exists()

    if pinned:
        run_transaction = lifecycle.run_transaction
        catalog = Path(fixture["catalog"])

        def replace_after_capture(**kwargs):
            catalog.write_bytes(b'{"modules": []}')
            return run_transaction(**kwargs)

        monkeypatch.setattr(lifecycle, "run_transaction", replace_after_capture)
    assert ocean.main(["up", *args, "--apply", "--json"]) == 0
    captured = capsys.readouterr()
    assert captured.err.count(warning) == int(not pinned)
    assert json.loads(captured.out)["readiness"]["full_composition"]
    state = json.loads((workspace / lifecycle.INSTALL_STATE).read_text(encoding="utf-8"))
    for plan in (preview, state["plan"]):
        transaction = plan["transaction"]
        component = next(row for row in transaction["components"] if row["ref"] == "module:fixture-module")
        outcome = next(row for row in transaction["fetch"] if row["ref"] == component["ref"])
        assert component["status"] == "resolved"
        assert component["detail"]["present_locally"] is True
        assert outcome["action"] == "present-in-workspace"
        assert outcome["detail"]["verification"]["head"] == fixture["module_pin"]

    entries = json.loads(log_path.read_text(encoding="utf-8"))["entries"]
    assert [entry["ref"] for entry in entries] == ["module:new-module"]
    assert (workspace / "modules" / "new-module" / ".git").is_dir()
    assert ocean_dev_main(["--rollback", str(log_path), "--workspace", str(workspace)]) == 0
    assert not (workspace / "modules" / "new-module").exists()
    assert installed.is_dir()
    assert (installed / ".git").is_dir()
    assert _git(installed, "rev-parse", "HEAD") == fixture["module_pin"]


@pytest.mark.parametrize("apply", [False, True])
def test_up_transaction_preserves_checkout_at_wrong_commit(fixture, capsys, apply):
    assert _invoke_json(fixture, capsys, apply=True)[0] == 0
    workspace = fixture["workspace"]
    installed = workspace / "modules" / "fixture-module"
    _git(installed, "-c", "user.name=Ocean Test", "-c", "user.email=ocean-test@example.invalid",
         "commit", "--allow-empty", "--no-gpg-sign", "-m", "different local commit")
    wrong_head = _git(installed, "rev-parse", "HEAD")

    args = [*_composition_args(fixture), "--json"]
    if apply:
        args.append("--apply")
    assert ocean_dev_main(args) == (4 if apply else 0)
    report = json.loads(capsys.readouterr().out)
    assert report["preflight"]["state"] == "blocked"
    assert report["components"][0]["status"] == "unresolved"
    outcome = report["fetch"][0]
    assert outcome["action"] == "skipped-present-in-workspace"
    assert "HEAD does not match the catalog commit pin" in outcome["detail"]["reason"]
    assert not (workspace / "ocean-dev.activation-log.json").exists()
    assert _git(installed, "rev-parse", "HEAD") == wrong_head


@pytest.mark.parametrize("command", ["up", "update"])
@pytest.mark.parametrize("phase", ["fetch", "init", "checkout", "head", "identity", "provider-verification"])
def test_failed_checkout_reaches_lifecycle_caller(tmp_path, monkeypatch, command, phase):
    from tools import fetch_place, mile201_update

    path = tmp_path
    (path / lifecycle.START_LOCK).touch()  # exercise the apply failure, not the initial source preview
    dest = path / "stage" / "modules" / "fixture-module"
    error = fetch_place.SourceUnavailable("sensitive stderr") if phase == "fetch" else fetch_place._CheckoutFailure(phase)
    outcome = fetch_place._checkout_failure("module:fixture-module", dest, error)
    if phase == "fetch":
        assert "git fetch" in outcome.detail["error"]
    else:
        outcome.detail["error"] = "sensitive stderr"
    payload = {"fetch": [outcome.as_dict(), {"ref": "module:other", "action": "planned",
                                            "detail": {"dest": "unrelated-workspace"}}],
               "activate": [], "preflight": {"blocking_required_components": [
                   {"ref": outcome.ref, "reason": "fetch-failed"}]}}
    monkeypatch.setattr(lifecycle, "finish_interrupted_update", lambda *_: None)
    monkeypatch.setattr(lifecycle, "_assert_runtime_start_available", lambda *a, **kw: None)
    monkeypatch.setattr(lifecycle, "_other_recipe_hint", lambda *_: None)
    monkeypatch.setattr(lifecycle, "read_catalog_bytes", lambda *_: b'{"modules":[]}')
    monkeypatch.setattr(lifecycle.subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(
        args, 4, json.dumps(payload).encode(), b"sensitive stderr"))
    options = dict(bundles_root=path, system_manifest=path, skills_registry=path, source_pins=path, gui_archive=None)
    pattern = "module:fixture-module.*git fetch" if phase == "fetch" else "module:fixture-module"
    with pytest.raises(lifecycle.LifecycleError, match=pattern) as stopped:
        if command == "update":
            mile201_update._stage(path, modules_catalog=path, options=options, launch={}, previous_bridge={})
        else:
            lifecycle.up_from_paths(**options, workspace=path, modules_catalog=path, host="localhost", port=8810)
    message = str(stopped.value)
    assert stopped.value.exit_code == 4
    assert "module:fixture-module" in message and str(dest) in message
    assert "unrelated-workspace" not in message and "sensitive stderr" not in message
    expected = {"fetch": "git fetch", "head": "HEAD"}.get(phase, phase)
    assert expected in message and "Keine Bereinigung" in message


def test_nonretained_failure_keeps_original_reason_and_omits_other_modules():
    report = {"fetch": [
        {"ref": "module:mile201", "action": "failed", "detail": {"error": "does not match pinned commit"}},
        {"ref": "module:other", "action": "planned", "detail": {"dest": "unrelated-workspace"}},
    ], "activate": []}
    proc = subprocess.CompletedProcess([], 4, json.dumps(report), "unrelated stderr")
    assert lifecycle._transaction_failure(proc).strip() == "- module:mile201: does not match pinned commit"


def test_optional_retained_checkout_is_visible_without_failing_transaction(monkeypatch, capsys):
    path = Path("synthetic")
    payload = {"optional_unavailable": ["module:demo"], "fetch": [
        {"ref": "module:demo", "action": "optional-unavailable",
         "detail": {"cleanup": "preserved-checkout", "phase": "fetch", "dest": "fixture-stage",
                    "error": "sensitive stderr"}}]}
    monkeypatch.setattr(lifecycle.subprocess, "run", lambda args, **kw: subprocess.CompletedProcess(
        args, 0, json.dumps(payload).encode(), f"other\n{lifecycle.STAGE_LEFT_WARNING}left-stage\n".encode()))
    assert lifecycle.run_transaction(bundles_root=path, system_manifest=path, skills_registry=path, source_pins=path,
                                     workspace=path, modules_catalog=path, apply=True) == payload
    message = capsys.readouterr().err
    assert "git fetch" in message and "fixture-stage" in message and "sensitive stderr" not in message
    assert f"{lifecycle.STAGE_LEFT_WARNING}left-stage" in message.splitlines() and "other" not in message


def test_update_candidate_stops_on_required_fetch_failure(fixture, tmp_path):
    from tools import mile201_update

    # Real update staging, subprocess and file:// Git remote, with a syntactically
    # correct pin that is absent from the source repository.
    stage = tmp_path / "stage"
    stage.mkdir()
    original = fixture["workspace"] / "existing"
    original.write_bytes(b"old")
    catalog = fixture["catalog"]
    catalog.write_bytes(catalog.read_bytes().replace(fixture["module_pin"].encode(), b"a" * 40))
    options = dict(bundles_root=fixture["recipe"], system_manifest=fixture["system"],
                   skills_registry=fixture["skills_registry"], source_pins=fixture["source_pins"],
                   component_bindings=fixture["bindings"], gui_archive=None)
    with pytest.raises(lifecycle.LifecycleError, match="module:fixture-module.*git fetch") as stopped:
        mile201_update._stage(stage, modules_catalog=catalog, options=options, launch={}, previous_bridge={})
    assert stopped.value.exit_code == 4
    assert not (stage / "workspace").exists()
    assert original.read_bytes() == b"old"


def _bind_fixture_to_provider(fixture):
    bindings_path = Path(fixture["bindings"])
    bindings = json.loads(bindings_path.read_text(encoding="utf-8"))
    bindings["bindings"] = {
        "module:fixture-module": {
            "component_type": "module",
            "catalog_id": "fixture-module",
            "repository": fixture["module_repository"],
            "commit": fixture["module_pin"],
            "placement_id": "fixture-module",
            "required_provides": ["fixture.capability"],
            "provider_manifest": "ellmos-module.v2.json",
        },
    }
    bindings["content_hash"] = canonical_hash(bindings)
    bindings_path.write_text(json.dumps(bindings), encoding="utf-8")
    _git(Path(fixture["recipe"]), "add", "manifests/component.registry.bindings.v1.json")
    _git(Path(fixture["recipe"]), "commit", "--no-gpg-sign", "-m", "add fixture provider binding")

    pins_path = Path(fixture["source_pins"])
    pins = json.loads(pins_path.read_text(encoding="utf-8"))
    pins["recipe"]["commit"] = _git(Path(fixture["recipe"]), "rev-parse", "HEAD")
    pins["recipe"]["component_bindings"]["content_hash"] = bindings["content_hash"]
    pins["content_hash"] = canonical_hash(pins)
    pins_path.write_text(json.dumps(pins), encoding="utf-8")


def test_module_list_reports_absent_and_is_read_only(fixture, capsys, monkeypatch):
    monkeypatch.delenv("GIT_NO_LAZY_FETCH", raising=False)
    workspace = fixture["workspace"]
    catalog_path = fixture["catalog"]
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    catalog["modules"][0]["display_name"] = "Prüfmodul"
    catalog["modules"].append({"id": "unsupported-module"})
    catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
    (workspace / "LOCK.txt").write_text("active", encoding="utf-8")

    def snapshot():
        return {
            path.relative_to(workspace.parent): None if path.is_dir() else path.read_bytes()
            for path in workspace.parent.rglob("*")
        }

    def unexpected_call(*args, **kwargs):
        pytest.fail("module list must not enter the write-lock path")

    plan_and_fetch = module_cli.plan_and_fetch

    def preview_only(*args, **kwargs):
        assert kwargs["apply"] is False
        assert (os.environ["GIT_OPTIONAL_LOCKS"], os.environ["GIT_NO_LAZY_FETCH"]) == ("0", "1")
        return plan_and_fetch(*args, **kwargs)

    monkeypatch.setattr(module_cli, "_module_write_lock", unexpected_call)
    monkeypatch.setattr(module_cli, "plan_and_fetch", preview_only)
    before = snapshot()

    code, report = _invoke_json(fixture, capsys, "list")

    assert code == 0
    assert "GIT_NO_LAZY_FETCH" not in os.environ
    assert report.pop("blocked")["reason"] == "workspace-locked"
    assert report == {
        "schema": "ellmos.open-ocean.module-list.v1",
        "workspace": str(workspace.resolve()),
        "modules": [{
            "id": "fixture-module", "name": "Prüfmodul", "state": "absent",
            "target": "modules/fixture-module",
            "pin": {"kind": "git-commit", "value": fixture["module_pin"]},
        }],
    }
    assert snapshot() == before
    assert ocean.main(["module", "list", *_composition_args(fixture)]) == 0
    assert "fixture-module (Prüfmodul) — fehlt — modules/fixture-module" in capsys.readouterr().out
    assert snapshot() == before


@pytest.mark.parametrize("with_foreign_receipt", [False, True])
def test_module_list_reports_unmanaged(fixture, capsys, with_foreign_receipt):
    workspace = fixture["workspace"]
    target = workspace / "modules" / "fixture-module"
    if with_foreign_receipt:
        code, installed = _invoke_json(fixture, capsys, apply=True)
        assert code == 0
        receipt_path = Path(installed["receipt_path"])
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        receipt["module_id"] = "other-module"
        receipt["content_hash"] = canonical_hash(receipt)
        receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
    else:
        target.mkdir(parents=True)

    code, report = _invoke_json(fixture, capsys, "list")

    assert code == 0
    assert report["modules"][0]["state"] == "unmanaged"
    assert "name" not in report["modules"][0]


def test_module_list_rejects_invalid_inputs(fixture, capsys):
    fixture["source_pins"].write_text("{}", encoding="utf-8")
    code, report = _invoke_json(fixture, capsys, "list")
    assert code == 3
    assert report["modules"] == []
    assert report["message"]

    with pytest.raises(SystemExit) as exc:
        ocean.main(["module", "list", "fixture-module", *_composition_args(fixture)])
    assert exc.value.code == 2


@pytest.mark.parametrize("foreign", [False, True])
def test_module_list_blocks_invalid_receipt_without_target(fixture, capsys, foreign):
    _, preview = _invoke_json(fixture, capsys)
    receipt_path = Path(preview["receipt_path"])
    receipt_path.parent.mkdir()
    if foreign:
        receipt = module_cli._receipt_payload(
            "other-module", fixture["module_pin"], fixture["module_repository"],
            "modules/fixture-module", (1, 2), "a" * 64, "b" * 64,
        )
        receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
    else:
        receipt_path.write_text("{", encoding="utf-8")

    code, listed = _invoke_json(fixture, capsys, "list")
    assert code == 0
    assert listed["modules"][0]["state"] == "blocked"
    assert listed["modules"][0]["reason"] == "invalid-receipt"
    code, install = _invoke_json(fixture, capsys, apply=True)
    assert code == 5
    assert install["result"] == "preserved"
    assert not Path(install["target"]).exists()


@pytest.mark.parametrize("change", ["contents", "git-metadata", "legacy-receipt"])
def test_module_list_checks_remove_placement(fixture, capsys, change):
    code, installed = _invoke_json(fixture, capsys, apply=True)
    assert code == 0
    target = Path(installed["target"])
    if change == "contents":
        (target / "module.py").write_text("changed\n", encoding="utf-8")
    elif change == "git-metadata":
        with (target / ".git" / "config").open("a", encoding="utf-8") as config:
            config.write("\n[fixture]\n\tchanged = true\n")
    else:
        receipt_path = Path(installed["receipt_path"])
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        del receipt["git_meta_sha256"]
        receipt["content_hash"] = canonical_hash(receipt)
        receipt_path.write_text(json.dumps(receipt), encoding="utf-8")

    code, listed = _invoke_json(fixture, capsys, "list")
    assert code == 0
    assert listed["modules"][0]["state"] == "modified"
    assert listed["modules"][0]["reason"] == "placement-verification-failed"
    code, removal = _invoke_json(fixture, capsys, "remove")
    assert code == 5
    assert removal["result"] == "preserved"


def test_module_list_isolates_catalog_resolution_error(fixture, capsys):
    catalog_path = fixture["catalog"]
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    catalog["modules"].insert(0, {"id": "invalid-source", "source_of_truth": None})
    catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
    code, listed = _invoke_json(fixture, capsys, "list")
    assert code == 0
    assert [(row["id"], row["state"]) for row in listed["modules"]] == [("fixture-module", "absent")]
    code, install = _invoke_json(fixture, capsys)
    assert code == 0
    assert install["result"] == "planned"


def test_module_list_keeps_receipt_backed_runtime_provider(fixture, capsys):
    code, installed = _invoke_json(fixture, capsys, apply=True)
    assert code == 0
    catalog_path = fixture["catalog"]
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    catalog["modules"][0]["provides"] = ["runtime.host"]
    catalog_path.write_text(json.dumps(catalog), encoding="utf-8")

    code, listed = _invoke_json(fixture, capsys, "list")
    assert code == 0
    assert listed["modules"][0]["state"] == "installed"
    assert listed["modules"][0]["pin"] == installed["pin"]
    code, removal = _invoke_json(fixture, capsys, "remove", apply=True)
    assert code == 0
    assert removal["result"] == "removed"
    code, listed = _invoke_json(fixture, capsys, "list")
    assert code == 0
    assert listed["modules"] == []


def _composition(workspace, component):
    return {"schema": "ellmos.open-ocean-install-state.v1", "workspace": str(workspace.resolve()),
            "plan": {"transaction": {"components": [component]}}}


@pytest.mark.parametrize("defect", [
    "empty", "prefix", "no-prefix", "whitespace", "foreign", "runtime-only", "missing-workspace",
    "wrong-kind", "wrong-catalog", "wrong-placement", "duplicate-keys", "unsafe-name",
])
def test_bad_composition_preserves_the_individual_module(fixture, capsys, defect):
    assert _invoke_json(fixture, capsys, apply=True)[0] == 0
    workspace = fixture["workspace"]
    installed = workspace / "modules" / "fixture-module" / "module.py"
    original = installed.read_bytes()
    item = {"kind": "module", "ref": "module:fixture-module", "requirement": "required",
            "detail": {"catalog_id": "fixture-module"}}
    state = _composition(workspace, item)
    if defect == "runtime-only":
        (workspace / lifecycle.RUNTIME_STATE).write_text("{}", encoding="utf-8")
    else:
        (workspace / lifecycle.RUNTIME_SPEC).write_text("{}", encoding="utf-8")
        item["ref"] = {"empty": "", "prefix": "module:", "no-prefix": "fixture-module",
                       "whitespace": "module:fixture-module ", "wrong-kind": "skill:fixture-module",
                       "wrong-catalog": "module:other", "unsafe-name": "module:../fixture-module"}.get(defect, item["ref"])
        if defect == "wrong-placement":
            item["detail"]["binding"] = {"catalog_id": "fixture-module", "placement_id": "other"}
        if defect in {"foreign", "missing-workspace"}:
            item["requirement"] = "optional"
            if defect == "foreign":
                state["workspace"] = str(workspace.parent / "other")
            else:
                del state["workspace"]
        content = json.dumps(state)
        if defect == "duplicate-keys":
            content = content.replace('"required"', '"required", "requirement": "optional"')
        (workspace / lifecycle.INSTALL_STATE).write_text(content, encoding="utf-8")
    codes = [_invoke_json(fixture, capsys, command, apply=apply)[0]
             for command, apply in [("list", False), ("remove", False), ("remove", True)]]
    assert codes == [3, 3, 3]
    assert installed.read_bytes() == original


def test_composition_keeps_explicit_aliases_and_other_kinds_distinct(tmp_path):
    module = {"kind": "module", "ref": "module:local-name", "requirement": "required", "detail": {
        "catalog_id": "catalog-name", "binding": {"catalog_id": "catalog-name", "placement_id": "local-name"},
    }}
    state = _composition(tmp_path, module)
    state["plan"]["transaction"]["components"].extend([
        {"kind": "skill", "ref": "skill:foreign"},
        {"kind": "access_surface", "ref": "access_surface:desktop"},
        {"kind": "module", "ref": "module:temporary", "requirement": "optional"},
        {"kind": "module", "ref": "module:Mile201", "requirement": "optional"},
    ])
    (tmp_path / lifecycle.INSTALL_STATE).write_text(json.dumps(state), encoding="utf-8")
    assert module_cli._required_module_ids(tmp_path) == {"local-name", "catalog-name", "mile201"}


def test_installation_becomes_required_before_removal(fixture, capsys, monkeypatch):
    assert _invoke_json(fixture, capsys, apply=True)[0] == 0
    workspace = fixture["workspace"]
    remove = module_cli._remove_apply

    def change_composition(*args, **kwargs):
        item = {"kind": "module", "ref": "module:fixture-module", "requirement": "required"}
        (workspace / lifecycle.INSTALL_STATE).write_text(json.dumps(_composition(workspace, item)), encoding="utf-8")
        return remove(*args, **kwargs)

    monkeypatch.setattr(module_cli, "_remove_apply", change_composition)
    assert _invoke_json(fixture, capsys, "remove", apply=True)[0] == 7
    assert (workspace / "modules" / "fixture-module" / "module.py").is_file()
    assert _invoke_json(fixture, capsys, "list")[1]["modules"][0]["reason"] == "required-by-installation"


def test_required_placement_is_protected_even_with_a_valid_individual_receipt(fixture, capsys):
    assert _invoke_json(fixture, capsys, apply=True)[0] == 0
    workspace = fixture["workspace"]
    path = workspace / lifecycle.INSTALL_STATE
    component = {"ref": "module:fixture-module", "kind": "module", "requirement": "required"}
    state = _composition(workspace, component)
    path.write_text(json.dumps(state), encoding="utf-8")
    code, listed = _invoke_json(fixture, capsys, "list")
    assert code == 0
    assert listed["modules"][0]["state"] == "blocked"
    assert listed["modules"][0]["reason"] == "required-by-installation"
    for apply in (False, True):
        assert _invoke_json(fixture, capsys, "remove", apply=apply)[0] == 7
    assert (workspace / "modules" / "fixture-module" / "module.py").is_file()
    path.write_text("{}", encoding="utf-8")
    assert _invoke_json(fixture, capsys, "remove", apply=True)[0] == 3
    path.unlink()
    (workspace / lifecycle.RUNTIME_SPEC).write_text("{}", encoding="utf-8")
    assert _invoke_json(fixture, capsys, "remove", apply=True)[0] == 3
    component["requirement"] = "optional"
    path.write_text(json.dumps(state), encoding="utf-8")
    assert _invoke_json(fixture, capsys, "remove", apply=True)[0] == 0


def test_module_list_allows_reinstall_after_removal(fixture, capsys):
    assert _invoke_json(fixture, capsys, apply=True)[0] == 0
    assert _invoke_json(fixture, capsys, "remove", apply=True)[0] == 0
    code, listed = _invoke_json(fixture, capsys, "list")
    assert code == 0
    assert listed["modules"][0]["state"] == "absent"
    assert _invoke_json(fixture, capsys, apply=True)[0] == 0


def test_preview_is_read_only_and_returns_stable_json(fixture, capsys):
    code, report = _invoke_json(fixture, capsys)

    assert code == 0
    assert set(report) == REQUIRED_JSON_FIELDS | {"expected_commit"}
    assert report["expected_commit"] is None
    assert report["schema"] == module_cli.CLI_SCHEMA
    assert report["module"] == {"id": "fixture-module"}
    assert report["pin"] == {"kind": "git-commit", "value": fixture["module_pin"]}
    assert report["source"] == {"repository": fixture["module_repository"], "pin": fixture["module_pin"]}
    assert report["action"] == "install" and report["result"] == "planned"
    receipt_path = Path(report["receipt_path"])
    assert receipt_path.parent.name == ".ocean-module-receipts"
    assert receipt_path.name == "fixture-module.json"
    assert report["changes"] == [{"kind": "directory", "path": report["target"], "change": "create"}]
    assert not Path(report["target"]).exists()
    assert not Path(report["receipt_path"]).exists()


def test_malformed_unrelated_catalog_rows_do_not_block_a_valid_module(fixture, capsys):
    catalog_path = Path(fixture["catalog"])
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    catalog["modules"] = [
        "broken", {}, {"id": 7}, {"resolved_source": 42}, {"id": "other", "resolved_source": 42}, *catalog["modules"],
    ]
    catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
    for action, result in (("install", "installed"), ("remove", "removed")):
        code, report = _invoke_json(fixture, capsys, action, apply=True)
        assert (code, report["result"]) == (0, result)


def test_invalid_resolved_source_of_the_requested_module_is_reported(fixture, capsys):
    catalog_path = Path(fixture["catalog"])
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    catalog["modules"][0]["resolved_source"] = 42
    catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
    code, report = _invoke_json(fixture, capsys)
    assert code == 3
    assert "resolved_source" in report["message"] and str(catalog_path) in report["message"]


def test_apply_installs_pinned_module_and_writes_receipt(fixture, capsys):
    pin = fixture["module_pin"]
    preview_code, preview = _invoke_json(fixture, capsys, expect_commit=pin)
    assert preview_code == 0
    assert preview["expected_commit"] == pin
    code, report = _invoke_json(fixture, capsys, apply=True, expect_commit=pin)

    target = Path(report["target"])
    receipt_path = Path(report["receipt_path"])
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert code == 0
    assert report["result"] == "installed"
    assert report["expected_commit"] == pin
    assert target.is_dir()
    assert _git(target, "rev-parse", "HEAD") == fixture["module_pin"]
    assert receipt["module_id"] == "fixture-module"
    assert receipt["schema"] == module_cli.RECEIPT_SCHEMA
    assert receipt["pin"]["value"] == fixture["module_pin"]
    assert receipt["result"] == "installed"
    assert len(receipt["git_meta_sha256"]) == 64
    assert report["env_required"] is True
    assert report["env_hint"] == "ocean env --apply"
    assert not list(Path(fixture["workspace"]).glob("modules/.ocean-module-stage-*"))
    catalog_path = fixture["catalog"]
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    catalog["modules"][0]["commit_sha"] = "f" * 40
    catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
    list_code, listed = _invoke_json(fixture, capsys, "list")
    assert list_code == 0
    assert listed["modules"][0]["state"] == "installed"
    assert listed["modules"][0]["pin"] == receipt["pin"]


@pytest.mark.parametrize("apply", [False, True])
def test_install_expected_commit_mismatch_leaves_workspace_unchanged(fixture, capsys, apply):
    workspace = Path(fixture["workspace"])
    journal = workspace / ".mile201-updates" / ".desktop-update-transaction.json"
    journal.parent.mkdir()
    journal.write_bytes(b"existing journal")
    expected = "0" * 40

    code, report = _invoke_json(fixture, capsys, apply=apply, expect_commit=expected)

    assert code == 10
    assert set(report) == REQUIRED_JSON_FIELDS | {"expected_commit", "actual_commit"}
    assert report["result"] == "failed"
    assert report["expected_commit"] == expected
    assert report["actual_commit"] == fixture["module_pin"]
    assert report["changes"] == []
    assert not (workspace / "modules").exists()
    assert not (workspace / module_cli.RECEIPT_DIRNAME).exists()
    assert journal.read_bytes() == b"existing journal"
    module_cli._check_start_lock_readonly(workspace)


def test_install_fetches_locked_pin_after_catalog_changes(fixture, capsys, monkeypatch):
    workspace = Path(fixture["workspace"])
    catalog_path = Path(fixture["catalog"])
    pin = fixture["module_pin"]
    resolve_module = module_cli.resolve_module
    resolutions = 0

    def resolve_then_change_catalog(component, path, bindings, **kwargs):
        nonlocal resolutions
        resolutions += 1
        resolve_module(component, path, bindings, **kwargs)
        if resolutions == 1:
            catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
            catalog["modules"][0]["commit_sha"] = "0" * 40
            catalog_path.write_text(json.dumps(catalog), encoding="utf-8")

    monkeypatch.setattr(module_cli, "resolve_module", resolve_then_change_catalog)
    code, report = _invoke_json(fixture, capsys, apply=True, expect_commit=pin)

    assert code == 0, report
    assert resolutions == 1
    assert report["result"] == "installed"
    assert _git(Path(report["target"]), "rev-parse", "HEAD") == pin
    assert not list(workspace.glob("modules/.ocean-module-stage-*"))


def test_unknown_catalog_id_is_rejected(fixture, capsys):
    code, report = _invoke_json(fixture, capsys, module_id="missing-module")

    assert code == 2
    assert report["result"] == "failed"
    assert "nicht eindeutig" in report["message"]
    assert not (Path(fixture["workspace"]) / "modules").exists()


def test_wrong_commit_pin_is_rejected_without_leaving_placement(fixture, capsys):
    catalog_path = Path(fixture["catalog"])
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    catalog["modules"][0]["commit_sha"] = "0" * 40
    catalog_path.write_text(json.dumps(catalog), encoding="utf-8")

    code, report = _invoke_json(fixture, capsys, apply=True)

    assert code == 5
    assert report["result"] == "preserved"
    assert not (Path(fixture["workspace"]) / "modules" / "fixture-module").exists()
    stage, = Path(fixture["workspace"]).glob("modules/.ocean-module-stage-*")
    assert str(stage) in report["message"]


def test_component_binding_pin_is_used_for_install(fixture, capsys):
    _bind_fixture_to_provider(fixture)
    catalog_path = Path(fixture["catalog"])
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    catalog["modules"][0]["commit_sha"] = "0" * 40
    catalog_path.write_text(json.dumps(catalog), encoding="utf-8")

    code, report = _invoke_json(fixture, capsys, apply=True)

    assert code == 0
    assert report["result"] == "installed"
    assert report["pin"]["value"] == fixture["module_pin"]
    assert report["source"]["repository"] == fixture["module_repository"]
    target = Path(report["target"])
    assert _git(target, "rev-parse", "HEAD") == fixture["module_pin"]


def test_false_source_pin_hash_is_rejected_before_writing(fixture, capsys):
    pins_path = Path(fixture["source_pins"])
    pins = json.loads(pins_path.read_text(encoding="utf-8"))
    pins["content_hash"] = "0" * 64
    pins_path.write_text(json.dumps(pins), encoding="utf-8")

    code, report = _invoke_json(fixture, capsys, apply=True)

    assert code == 3
    assert report["result"] == "failed"
    assert not (Path(fixture["workspace"]) / "modules").exists()


def test_path_traversal_catalog_id_is_rejected(fixture, capsys):
    code, report = _invoke_json(fixture, capsys, module_id="../outside")

    assert code == 2
    assert report["result"] == "failed"
    assert not (Path(fixture["workspace"]).parent / "outside").exists()


def test_symlink_destination_is_rejected_and_target_is_preserved(fixture, capsys):
    outside = Path(fixture["workspace"]).parent / "outside"
    outside.mkdir()
    modules = Path(fixture["workspace"]) / "modules"
    modules.mkdir()
    link = modules / "fixture-module"
    try:
        link.symlink_to(outside, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"Symlink-Erstellung nicht verfügbar: {exc}")

    code, report = _invoke_json(fixture, capsys, apply=True)

    assert code == 7
    assert report["result"] == "failed"
    assert link.is_symlink()
    assert outside.is_dir()


def test_workspace_lock_active_or_unknown_blocks_apply(fixture, capsys):
    (Path(fixture["workspace"]) / "LOCK.user.unknown.txt").write_text("unlesbare Regel", encoding="utf-8")

    code, report = _invoke_json(fixture, capsys, apply=True)

    assert code == 6
    assert report["result"] == "blocked"
    assert not (Path(fixture["workspace"]) / "modules").exists()


def test_real_start_lock_and_lock_file_created_during_transaction_block_apply(fixture, capsys, monkeypatch):
    real_verify_inputs = module_cli._verify_inputs

    def create_workspace_lock_after_initial_check(args, module_id):
        result = real_verify_inputs(args, module_id)
        (Path(args.workspace) / "LOCK.generated-during-transaction.txt").write_text("hold", encoding="utf-8")
        return result

    monkeypatch.setattr(module_cli, "_verify_inputs", create_workspace_lock_after_initial_check)
    code, report = _invoke_json(fixture, capsys, apply=True)

    assert code == 6
    assert report["result"] == "blocked"
    assert not (Path(fixture["workspace"]) / "modules").exists()


def test_parallel_module_install_is_blocked_until_failed_up_releases_the_workspace(fixture, capsys, monkeypatch):
    workspace = fixture["workspace"]
    composing = threading.Event()
    resume = threading.Event()

    def transaction(*, transaction_options, **_kwargs):
        if not transaction_options["apply"]:
            return {}, {}, ""
        composing.set()
        assert resume.wait(10)
        raise lifecycle.LifecycleError("interrupted composition")

    monkeypatch.setattr(lifecycle, "_assert_runtime_start_available", lambda *args, **kwargs: None)
    monkeypatch.setattr(lifecycle, "_run_transaction_with_catalog_capture", transaction)
    with ThreadPoolExecutor(max_workers=1) as pool:
        up = pool.submit(
            lifecycle.up_from_paths, workspace=workspace, host="127.0.0.1", port=8810,
            bundles_root=fixture["recipe"], system_manifest=fixture["system"], modules_catalog=fixture["catalog"],
            skills_registry=fixture["skills_registry"], source_pins=fixture["source_pins"],
        )
        try:
            assert composing.wait(5)
            code, report = _invoke_json(fixture, capsys, apply=True)
            assert code == 6 and report["result"] == "blocked"
            assert not (workspace / "modules").exists()
            assert not (workspace / module_cli.RECEIPT_DIRNAME).exists()
        finally:
            resume.set()
        with pytest.raises(lifecycle.LifecycleError, match="interrupted composition"):
            up.result(timeout=5)
    assert _invoke_json(fixture, capsys, apply=True)[0] == 0


def test_module_write_lock_blocks_up_before_composition(fixture, capsys, monkeypatch):
    workspace = fixture["workspace"]
    monkeypatch.setattr(lifecycle, "_assert_runtime_start_available", lambda *a, **kw: pytest.fail("late lock"))
    with module_cli._module_write_lock(workspace):
        assert ocean.main(["up", *_composition_args(fixture), "--apply", "--json"]) == 4
    assert "läuft bereits ein mile201-Start" in capsys.readouterr().err
    assert {path.name for path in workspace.iterdir()} == {lifecycle.START_LOCK}


def test_preview_is_blocked_by_a_real_start_lock_without_writes(fixture, capsys):
    workspace = Path(fixture["workspace"])
    with module_cli._start_lock(workspace):
        code, report = _invoke_json(fixture, capsys)

    assert code == 6
    assert report["result"] == "blocked"
    assert not (workspace / "modules").exists()


def test_failed_atomic_promotion_rolls_back_stage(fixture, capsys, monkeypatch):
    real_replace = os.replace
    promotion_calls = []

    def fail_final_promotion(source, destination):
        source_path = Path(source)
        destination_path = Path(destination)
        if ".ocean-module-stage-" in str(source_path) and destination_path.name == "fixture-module":
            promotion_calls.append((source_path, destination_path))
            raise OSError("synthetic promotion failure")
        return real_replace(source, destination)

    monkeypatch.setattr(module_cli.os, "replace", fail_final_promotion)
    code, report = _invoke_json(fixture, capsys, apply=True)

    assert code == 4
    assert report["result"] == "failed"
    assert not (Path(fixture["workspace"]) / "modules" / "fixture-module").exists()
    assert not list(Path(fixture["workspace"]).glob("modules/.ocean-module-stage-*"))
    assert not Path(report["receipt_path"]).exists()
    assert len(promotion_calls) == 1


def test_promotion_identity_change_is_preserved_and_never_deleted(fixture, capsys, monkeypatch):
    real_replace = os.replace
    displaced = Path(fixture["workspace"]) / "modules" / "original-after-promotion"

    def replace_with_foreign_target(source, destination):
        source_path = Path(source)
        destination_path = Path(destination)
        if ".ocean-module-stage-" in str(source_path) and destination_path.name == "fixture-module":
            real_replace(source, destination)
            real_replace(destination, displaced)
            destination_path.mkdir()
            (destination_path / "foreign.txt").write_text("preserve", encoding="utf-8")
            return
        return real_replace(source, destination)

    monkeypatch.setattr(module_cli.os, "replace", replace_with_foreign_target)
    code, report = _invoke_json(fixture, capsys, apply=True)

    assert code == 5
    assert report["result"] == "preserved"
    assert "Fundort:" in report["message"]
    assert displaced.is_dir() and (displaced / "module.py").is_file()
    assert (Path(report["target"]) / "foreign.txt").read_text(encoding="utf-8") == "preserve"
    assert not Path(report["receipt_path"]).exists()


def test_missing_outcome_sha_is_rejected_even_when_head_matches(fixture, capsys, monkeypatch):
    monkeypatch.setattr(
        module_cli,
        "plan_and_fetch",
        lambda *_args, **_kwargs: [SimpleNamespace(
            action="fetched", detail={"sha": None, "head": fixture["module_pin"]},
        )],
    )

    code, report = _invoke_json(fixture, capsys, apply=True)

    assert code == 3
    assert report["result"] == "failed"
    assert "Commit-Pin" in report["message"]
    assert not (Path(fixture["workspace"]) / "modules" / "fixture-module").exists()


def test_resolved_source_is_rejected_consistently_in_preview_and_apply(fixture, capsys):
    catalog_path = Path(fixture["catalog"])
    catalog = json.loads(catalog_path.read_text(encoding="utf-8"))
    catalog["modules"][0]["resolved_source"] = "local-module"
    catalog_path.write_text(json.dumps(catalog), encoding="utf-8")

    for apply in (False, True):
        code, report = _invoke_json(fixture, capsys, apply=apply)
        assert code == 3
        assert report["result"] == "failed"
        assert "resolved_source" in report["message"]
    assert not (Path(fixture["workspace"]) / "modules").exists()


def test_remove_deletes_only_receipt_owned_module(fixture, capsys):
    installed_code, installed = _invoke_json(fixture, capsys, apply=True)
    assert installed_code == 0
    pin = installed["pin"]["value"]
    preview_code, preview = _invoke_json(fixture, capsys, "remove", expect_commit=pin)
    assert preview_code == 0
    assert preview["expected_commit"] == pin
    code, report = _invoke_json(fixture, capsys, "remove", apply=True, expect_commit=pin)

    assert code == 0
    assert report["result"] == "removed"
    assert report["expected_commit"] == pin
    assert not Path(report["target"]).exists()
    receipt = json.loads(Path(report["receipt_path"]).read_text(encoding="utf-8"))
    assert receipt["result"] == "removed"


def test_remove_expected_commit_rechecks_receipt_under_write_lock(fixture, capsys, monkeypatch):
    code, installed = _invoke_json(fixture, capsys, apply=True)
    assert code == 0
    workspace = Path(fixture["workspace"])
    target = Path(installed["target"])
    receipt_path = Path(installed["receipt_path"])
    pin = installed["pin"]["value"]
    code, preview = _invoke_json(fixture, capsys, "remove", expect_commit=pin)
    assert code == 0
    assert preview["expected_commit"] == pin
    tree_hash = module_cli._tree_sha256(target)

    replacement_pin = "0" * 40
    replacement = json.loads(receipt_path.read_text(encoding="utf-8"))
    replacement["pin"]["value"] = replacement_pin
    replacement["content_hash"] = canonical_hash(replacement)
    replacement_bytes = json.dumps(replacement).encode("utf-8")
    journal = workspace / ".mile201-updates" / ".desktop-update-transaction.json"
    journal.parent.mkdir()
    journal.write_bytes(b"existing journal")

    write_lock = module_cli._module_write_lock

    @contextmanager
    def replace_before_lock(lock_workspace):
        receipt_path.write_bytes(replacement_bytes)
        with write_lock(lock_workspace):
            yield

    monkeypatch.setattr(module_cli, "_module_write_lock", replace_before_lock)
    code, report = _invoke_json(fixture, capsys, "remove", apply=True, expect_commit=pin)

    assert code == 10
    assert report["result"] == "failed"
    assert report["expected_commit"] == pin
    assert report["actual_commit"] == replacement_pin
    assert report["pin"]["value"] == replacement_pin
    assert report["changes"] == []
    assert module_cli._tree_sha256(target) == tree_hash
    assert receipt_path.read_bytes() == replacement_bytes
    assert journal.read_bytes() == b"existing journal"
    assert not list(target.parent.glob(".ocean-module-remove-*"))
    module_cli._check_start_lock_readonly(workspace)

    code, preview = _invoke_json(fixture, capsys, "remove", expect_commit=pin)
    assert code == 10
    assert preview == report


def test_remove_preserves_module_with_foreign_changes(fixture, capsys):
    _invoke_json(fixture, capsys, apply=True)
    target = Path(fixture["workspace"]) / "modules" / "fixture-module"
    (target / "foreign.txt").write_text("preserve me", encoding="utf-8")

    code, report = _invoke_json(fixture, capsys, "remove", apply=True)

    assert code == 5
    assert report["result"] == "preserved"
    assert report["foreign_content"] is True
    assert (target / "foreign.txt").read_text(encoding="utf-8") == "preserve me"


def test_remove_preserves_local_git_refs_at_original_target(fixture, capsys):
    _invoke_json(fixture, capsys, apply=True)
    target = Path(fixture["workspace"]) / "modules" / "fixture-module"
    _git(target, "branch", "user-saved", "HEAD")

    code, report = _invoke_json(fixture, capsys, "remove", apply=True)

    assert code == 5
    assert report["result"] == "preserved"
    assert "Git-Daten" in report["message"]
    assert target.is_dir()
    assert _git(target, "show-ref", "--verify", "refs/heads/user-saved")


def test_remove_preserves_stash_even_though_tree_hash_is_unchanged(fixture, capsys):
    _invoke_json(fixture, capsys, apply=True)
    target = Path(fixture["workspace"]) / "modules" / "fixture-module"
    tracked = target / "module.py"
    original = tracked.read_text(encoding="utf-8")
    tracked.write_text(original + "# local edit\n", encoding="utf-8")
    _git(target, "stash", "push", "--message", "user data")
    assert tracked.read_text(encoding="utf-8") == original

    code, report = _invoke_json(fixture, capsys, "remove", apply=True)

    assert code == 5
    assert report["result"] == "preserved"
    assert "Git-Daten" in report["message"]
    assert target.is_dir()
    assert "user data" in _git(target, "stash", "list")


def test_remove_preserves_a_commit_only_in_the_head_reflog(fixture, capsys):
    _invoke_json(fixture, capsys, apply=True)
    target = Path(fixture["workspace"]) / "modules" / "fixture-module"
    (target / "reflog-only.txt").write_text("local commit\n", encoding="utf-8")
    _git(target, "add", "reflog-only.txt")
    _git(target, "-c", "user.name=Ocean Test", "-c", "user.email=ocean-test@example.invalid",
         "commit", "--no-gpg-sign", "-m", "reflog only")
    _git(target, "reset", "--hard", fixture["module_pin"])
    assert not (target / "reflog-only.txt").exists()
    assert not _git(target, "status", "--porcelain=v1", "--untracked-files=all")

    code, report = _invoke_json(fixture, capsys, "remove", apply=True)

    assert code == 5
    assert report["result"] == "preserved"
    assert "Git-Daten" in report["message"]
    assert target.is_dir()
    assert _git(target, "rev-list", "--all", "--reflog", "--not", fixture["module_pin"])


def test_remove_preserves_changed_local_git_config(fixture, capsys):
    _invoke_json(fixture, capsys, apply=True)
    target = Path(fixture["workspace"]) / "modules" / "fixture-module"
    _git(target, "config", "--local", "ocean.test-marker", "changed")

    code, report = _invoke_json(fixture, capsys, "remove", apply=True)

    assert code == 5
    assert report["result"] == "preserved"
    assert "Git-Daten" in report["message"]
    assert target.is_dir()
    assert _git(target, "config", "--local", "--get", "ocean.test-marker") == "changed"


def test_remove_preserves_changed_git_info_exclude(fixture, capsys):
    _invoke_json(fixture, capsys, apply=True)
    target = Path(fixture["workspace"]) / "modules" / "fixture-module"
    exclude = target / ".git" / "info" / "exclude"
    exclude.write_text(exclude.read_text(encoding="utf-8") + "\noperator-only.txt\n", encoding="utf-8")

    code, report = _invoke_json(fixture, capsys, "remove", apply=True)

    assert code == 5
    assert report["result"] == "preserved"
    assert str(target / ".git") in report["message"]
    assert exclude.is_file()


def test_remove_preserves_new_local_git_hook(fixture, capsys):
    _invoke_json(fixture, capsys, apply=True)
    target = Path(fixture["workspace"]) / "modules" / "fixture-module"
    hook = target / ".git" / "hooks" / "operator-hook"
    hook.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")

    code, report = _invoke_json(fixture, capsys, "remove", apply=True)

    assert code == 5
    assert report["result"] == "preserved"
    assert str(target / ".git") in report["message"]
    assert hook.is_file()


def test_remove_preserves_changed_fetch_head(fixture, capsys):
    _invoke_json(fixture, capsys, apply=True)
    target = Path(fixture["workspace"]) / "modules" / "fixture-module"
    fetch_head = target / ".git" / "FETCH_HEAD"
    fetch_head.write_text("0" * 40 + " branch 'work' of elsewhere" + chr(10), encoding="utf-8")

    code, report = _invoke_json(fixture, capsys, "remove", apply=True)

    assert code == 5
    assert report["result"] == "preserved"
    assert fetch_head.is_file()


@pytest.mark.parametrize("phase", ["init", "fetch", "checkout"])
def test_fetch_failure_preserves_module_cli_stage(monkeypatch, phase):
    from tools import fetch_place

    workspace = Path("workspace")
    target, receipt = module_cli._module_paths(workspace, "sample")
    stage = workspace / "modules" / "stage"
    pin = "a" * 40
    repository = "https://example.invalid/sample"
    component = SimpleNamespace(ref="module:sample", kind="module", status="unresolved", detail={
        "catalog_id": "sample", "source_type": "git-repository", "repository": repository,
    })
    catalog = {"modules": [{"id": "sample", "commit_sha": pin, "source_of_truth": {
        "type": "git-repository", "repository": repository,
    }}]}
    monkeypatch.setattr(module_cli, "_check_workspace_locks", lambda path: None)
    monkeypatch.setattr(module_cli, "_read_receipt", lambda *a: None)
    monkeypatch.setattr(module_cli, "_unredirected_directory", lambda path: (1, 2))
    monkeypatch.setattr(module_cli.tempfile, "mkdtemp", lambda **kw: str(stage))
    monkeypatch.setattr(Path, "mkdir", lambda *a, **kw: None)
    monkeypatch.setattr(Path, "resolve", lambda path, **kw: path)
    monkeypatch.setattr(Path, "exists", lambda path: path == stage)
    monkeypatch.setattr(Path, "is_symlink", lambda path: False)
    monkeypatch.setattr(fetch_place, "_unredirected_directory_identity", lambda path: (1, 3))
    monkeypatch.setattr(fetch_place, "_run_git", lambda args, cwd: subprocess.CompletedProcess(
        args, int(args[0] == phase), "", "sensitive stderr"))
    for module in (module_cli, fetch_place):
        monkeypatch.setattr(module, "force_rmtree", lambda path: pytest.fail("cleanup attempted"))
    with pytest.raises(module_cli.ModuleCommandError) as caught:
        module_cli._install_apply(SimpleNamespace(workspace=workspace), "sample", target, receipt, pin,
                                  repository, component, catalog)
    assert caught.value.result == "preserved"
    assert f"git {phase}" in str(caught.value) and str(stage / "modules" / "sample") in str(caught.value)
    assert "sensitive stderr" not in str(caught.value)


@pytest.mark.parametrize("failure", ["proof", "tree", "meta", "reparse", "identity", "pin"])
def test_secondary_checkout_failure_reports_preserved_location(monkeypatch, failure):
    from contextlib import nullcontext
    from unittest.mock import Mock

    workspace = Path("workspace")
    stage = workspace / "modules" / "stage"
    checkout = stage / "modules" / "sample"
    pin = "a" * 40
    args = SimpleNamespace(catalog_id="sample", module_action="install", workspace=workspace, apply=True)
    for name in ("_assert_resolved_workspace", "_check_workspace_locks", "_assert_start_lock_path"):
        monkeypatch.setattr(module_cli, name, lambda path: None)
    monkeypatch.setattr(module_cli, "_resolve_workspace_once", lambda p: p)
    monkeypatch.setattr(module_cli, "_module_write_lock", lambda p: nullcontext())
    monkeypatch.setattr(module_cli, "_read_receipt", lambda *a: None)
    monkeypatch.setattr(module_cli, "_verify_inputs", lambda *a: ({}, pin, "fixture", object()))
    monkeypatch.setattr(module_cli.tempfile, "mkdtemp", lambda **kw: str(stage))
    monkeypatch.setattr(Path, "mkdir", lambda *a, **kw: None)
    monkeypatch.setattr(Path, "exists", lambda path: path in (stage, checkout))
    monkeypatch.setattr(Path, "is_symlink", lambda path: False)
    def stage_lstat(path):
        if path in {workspace / name for name in (
            module_cli.INSTALL_STATE, module_cli.RUNTIME_SPEC, module_cli.RUNTIME_STATE,
        )}:
            raise FileNotFoundError(path)
        return SimpleNamespace()

    monkeypatch.setattr(Path, "lstat", stage_lstat)
    result = SimpleNamespace(action="fetched", detail={"sha": pin, "head": None if failure == "pin" else pin},
                             created_identity=(1, 2))
    monkeypatch.setattr(module_cli, "plan_and_fetch", lambda *a, **kw: [result])
    monkeypatch.setattr(module_cli, "_unredirected_directory",
                        lambda path, **kw: (1, 3) if failure == "identity" and path == checkout else (1, 2))
    for phase, name, error in (
        ("proof", "verify_fetched_workspace_module", module_cli.FetchError("private stderr")),
        ("tree", "_tree_sha256", OSError("private stderr")),
        ("meta", "_git_meta_sha256", module_cli.ModuleCommandError("private stderr", exit_code=5, result="preserved")),
        ("reparse", "_assert_tree_has_no_reparse_points", module_cli.ModuleCommandError("private stderr", exit_code=7)),
    ):
        monkeypatch.setattr(module_cli, name, Mock(side_effect=error if phase == failure else None))
    monkeypatch.setattr(module_cli, "force_rmtree", lambda path: pytest.fail("cleanup attempted"))
    monkeypatch.setattr(module_cli.os, "replace", lambda *a: pytest.fail("promotion attempted"))
    report, code = module_cli.execute_module_command(args)
    assert code == 5 and report["result"] == "preserved"
    assert str(checkout) in report["message"] and "private stderr" not in report["message"]
    assert report["changes"] == []


@pytest.mark.parametrize("failure", ["unknown", "changed", "rejected"])
def test_failed_provider_proof_protects_real_stage(tmp_path, monkeypatch, failure):
    from tools import fetch_place

    module_id = "fixture-module"
    workspace = tmp_path.resolve()
    target, receipt = module_cli._module_paths(workspace, module_id)
    pin = "a" * 40
    repository = "https://example.invalid/fixture"
    component = SimpleNamespace(ref="module:" + module_id, kind="module", status="unresolved", detail={
        "catalog_id": module_id, "source_type": "git-repository", "repository": repository,
        "binding": {"commit": pin, "placement_id": module_id, "repository": repository},
    })
    placed = []

    def place(ref, repo, sha, dest, **kwargs):
        dest.mkdir(parents=True)
        placed.append(dest)
        identity = fetch_place._unredirected_directory_identity(dest)
        if failure == "unknown":
            identity = None
        elif failure == "changed":
            identity = (identity[0], identity[1] + 1)
        return fetch_place.FetchOutcome(ref, "fetched", created_identity=identity)

    def verify(*args):
        assert failure == "rejected"
        raise fetch_place.FetchError("synthetic proof failure")

    monkeypatch.setattr(fetch_place, "_place_checkout", place)
    monkeypatch.setattr(fetch_place, "verify_bound_provider", verify)
    monkeypatch.setattr(module_cli, "force_rmtree", lambda path: pytest.fail("staging cleanup attempted"))
    with pytest.raises(module_cli.ModuleCommandError) as caught:
        module_cli._install_apply(SimpleNamespace(workspace=workspace), module_id, target, receipt, pin,
                                  repository, component, {"modules": [{"id": module_id}]})
    assert caught.value.exit_code == 5 and caught.value.result == "preserved"
    assert placed[0].is_dir() and str(placed[0].parent.parent) in str(caught.value)
    assert not target.exists() and not receipt.exists()


def test_install_preserves_staging_checkout_when_fetch_place_marks_it_retained(
    fixture, capsys, monkeypatch,
):
    stage_roots = []

    def retain_checkout(_components, _catalog, workspace, *, apply):
        assert apply is True
        stage = Path(workspace)
        stage_roots.append(stage)
        retained = stage / "modules" / "fixture-module"
        retained.mkdir(parents=True)
        (retained / "operator-report.txt").write_text("keep", encoding="utf-8")
        return [SimpleNamespace(
            action="failed", detail={"never_overwritten": True, "dest": str(retained)},
        )]

    monkeypatch.setattr(module_cli, "plan_and_fetch", retain_checkout)

    code, report = _invoke_json(fixture, capsys, apply=True)

    assert code == 5
    assert report["result"] == "preserved"
    assert "Fundort:" in report["message"]
    assert stage_roots[0].is_dir()
    assert (stage_roots[0] / "modules" / "fixture-module" / "operator-report.txt").is_file()


def test_install_rollback_preserves_a_local_ref_created_after_promotion(fixture, capsys, monkeypatch):
    real_check = module_cli._assert_no_local_git_state
    created = False

    def create_local_ref_then_check(repository_root, pinned_sha):
        nonlocal created
        if not created:
            created = True
            _git(repository_root, "branch", "operator-saved", pinned_sha)
        return real_check(repository_root, pinned_sha)

    monkeypatch.setattr(module_cli, "_assert_no_local_git_state", create_local_ref_then_check)

    code, report = _invoke_json(fixture, capsys, apply=True)

    target = Path(fixture["workspace"]) / "modules" / "fixture-module"
    assert code == 5
    assert report["result"] == "preserved"
    assert "Fundort:" in report["message"]
    assert target.is_dir()
    assert _git(target, "show-ref", "--verify", "refs/heads/operator-saved")


def test_remove_partial_delete_then_retry_reports_pending(fixture, capsys, monkeypatch):
    _invoke_json(fixture, capsys, apply=True)
    real_remove = module_cli.force_rmtree

    def fail_quarantine_delete(path):
        if ".ocean-module-remove-" in str(path):
            (Path(path) / "module.py").unlink()
            raise OSError("synthetic quarantine delete failure")
        return real_remove(path)

    monkeypatch.setattr(module_cli, "force_rmtree", fail_quarantine_delete)
    code, report = _invoke_json(fixture, capsys, "remove", apply=True)

    assert code == module_cli.PENDING_EXIT_CODE
    assert report["result"] == "pending"
    quarantine_target = Path(report["quarantine_path"])
    assert quarantine_target.is_dir()
    assert not (quarantine_target / "module.py").exists()
    receipt = json.loads(Path(report["receipt_path"]).read_text(encoding="utf-8"))
    assert receipt["result"] == "removing"
    assert receipt["quarantine_path"] == str(quarantine_target)

    retry_code, retry = _invoke_json(fixture, capsys, "remove", apply=True)

    assert retry_code == module_cli.PENDING_EXIT_CODE
    assert retry["result"] == "pending"
    assert Path(retry["quarantine_path"]) == quarantine_target
    assert not Path(retry["target"]).exists()
    code, listed = _invoke_json(fixture, capsys, "list")
    assert code == 0
    assert listed["modules"][0]["state"] == "pending"
    assert listed["modules"][0]["reason"] == "removal-pending"
    code, install = _invoke_json(fixture, capsys, apply=True)
    assert code == module_cli.PENDING_EXIT_CODE
    assert install["result"] == "pending"


def test_remove_content_change_after_quarantine_is_reported_with_location(fixture, capsys, monkeypatch):
    _invoke_json(fixture, capsys, apply=True)
    real_replace = os.replace

    def modify_after_quarantine(source, destination):
        source_path = Path(source)
        destination_path = Path(destination)
        real_replace(source, destination)
        if source_path.name == "fixture-module" and ".ocean-module-remove-" in str(destination_path):
            (destination_path / "module.py").write_text("# changed during move\n", encoding="utf-8")

    monkeypatch.setattr(module_cli.os, "replace", modify_after_quarantine)
    code, report = _invoke_json(fixture, capsys, "remove", apply=True)

    assert code == module_cli.PENDING_EXIT_CODE
    assert report["result"] == "pending"
    quarantine_target = Path(report["quarantine_path"])
    assert "Quarantäne" in report["message"]
    assert quarantine_target.is_dir()
    assert not (Path(fixture["workspace"]) / "modules" / "fixture-module").exists()


def test_workspace_argument_with_parent_segment_uses_one_resolved_path(fixture, capsys):
    workspace = Path(fixture["workspace"])
    (workspace.parent / "ignored").mkdir()
    argument = workspace.parent / "ignored" / ".." / workspace.name

    code, report = _invoke_json(fixture, capsys, workspace=argument)

    assert code == 0
    assert Path(report["target"]) == workspace / "modules" / "fixture-module"
    assert Path(report["receipt_path"]) == workspace / ".ocean-module-receipts" / "fixture-module.json"


def test_workspace_symlink_argument_uses_resolved_workspace(fixture, capsys):
    workspace = Path(fixture["workspace"])
    alias = workspace.parent / "workspace-alias"
    try:
        alias.symlink_to(workspace, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"Workspace-Symlink nicht verfügbar: {exc}")

    code, report = _invoke_json(fixture, capsys, workspace=alias)

    assert code == 0
    assert Path(report["target"]) == workspace / "modules" / "fixture-module"


def test_workspace_symlink_argument_uses_resolved_workspace_for_apply(fixture, capsys):
    workspace = Path(fixture["workspace"])
    alias = workspace.parent / "workspace-alias"
    try:
        alias.symlink_to(workspace, target_is_directory=True)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"Workspace-Symlink nicht verfügbar: {exc}")

    code, report = _invoke_json(fixture, capsys, workspace=alias, apply=True)

    assert code == 0
    assert report["result"] == "installed"
    assert Path(report["target"]) == workspace / "modules" / "fixture-module"


def test_start_lock_symlink_is_blocked_before_open(fixture, capsys):
    workspace = Path(fixture["workspace"])
    outside = workspace.parent / "outside-start-lock"
    outside.write_bytes(b"outside")
    lock_path = workspace / module_cli.START_LOCK
    try:
        lock_path.symlink_to(outside)
    except (OSError, NotImplementedError) as exc:
        pytest.skip(f"Symlink-Erstellung nicht verfügbar: {exc}")

    code, report = _invoke_json(fixture, capsys, apply=True)

    assert code == 6
    assert report["result"] == "blocked"
    assert outside.read_bytes() == b"outside"
    assert not (workspace / "modules").exists()


def test_workspace_lock_scan_error_is_blocked(fixture, capsys, monkeypatch):
    def fail_scan(_workspace):
        raise module_cli.ModuleCommandError("synthetic lock scan failure", exit_code=6, result="blocked")

    monkeypatch.setattr(module_cli, "_workspace_locks", fail_scan)

    code, report = _invoke_json(fixture, capsys, apply=True)

    assert code == 6
    assert report["result"] == "blocked"


def test_repeat_install_at_same_pin_is_noop(fixture, capsys):
    first_code, first = _invoke_json(fixture, capsys, apply=True)
    second_code, second = _invoke_json(fixture, capsys, apply=True)

    assert first_code == second_code == 0
    assert first["result"] == "installed"
    assert second["result"] == "noop"
    assert second["source"] == first["source"]
    assert Path(first["target"]).is_dir()


def test_module_command_gets_the_workspace_path_as_given(monkeypatch):
    # abspath would fold "a/../b" before a link in "a" is resolved; module_cli must see the original.
    seen = {}

    def capture(args):
        seen["workspace"] = args.workspace
        return {"module": {"id": "x"}, "result": "planned"}, 0

    monkeypatch.setattr(ocean, "execute_module_command", capture)
    given = Path("link") / ".." / "ws"
    assert ocean.main([
        "module", "install", "x", "--bundles-root", "b", "--system-manifest", "s",
        "--modules-catalog", "c", "--workspace", str(given),
        "--source-pins", "pins", "--skills-registry", "registry", "--component-bindings", "bindings",
    ]) == 0
    assert seen["workspace"] == given


def test_up_no_apply_guard_remains_unchanged(fixture, capsys):
    workspace = Path(fixture["workspace"]).parent / "up-workspace"
    code = ocean.main([
        "up",
        "--bundles-root", str(fixture["recipe"]),
        "--system-manifest", str(fixture["system"]),
        "--modules-catalog", str(fixture["catalog"]),
        "--skills-registry", str(fixture["skills_registry"]),
        "--source-pins", str(fixture["source_pins"]),
        "--workspace", str(workspace),
    ])
    output = capsys.readouterr()

    assert code == 3
    assert "benötigt --apply" in output.err
    assert not workspace.exists()


MODULE_PATH_OPTIONS = (
    "--bundles-root", "--system-manifest", "--modules-catalog", "--component-bindings",
    "--source-pins", "--skills-registry", "--workspace",
)


@pytest.mark.parametrize("action", ["list", "install", "remove"])
@pytest.mark.parametrize("option", MODULE_PATH_OPTIONS)
@pytest.mark.parametrize("value", [None, "", " \t "])
def test_module_requires_explicit_nonblank_paths(tmp_path, monkeypatch, capsys, action, option, value):
    def unexpected_execution(*args, **kwargs):
        pytest.fail("invalid paths must fail before module execution")

    monkeypatch.setattr(ocean, "execute_module_command", unexpected_execution)
    monkeypatch.setattr(ocean, "execute_module_list", unexpected_execution)
    args = ["module", action]
    if action != "list":
        args.extend(["fixture-module", "--apply"])
    for flag in MODULE_PATH_OPTIONS:
        if flag != option:
            args.extend([flag, str(tmp_path / flag[2:])])
        elif value is not None:
            args.append(f"{flag}={value}")
    with pytest.raises(SystemExit) as exc:
        ocean.main([*args, "--json"])
    output = capsys.readouterr()
    report = json.loads(output.out)
    assert exc.value.code == 2 and output.err == ""
    assert report["schema"] == module_cli.CLI_SCHEMA
    assert report["action"] == action and report["result"] == "failed"
    assert option in report["message"] and report["changes"] == []
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("action", ["list", "install", "remove"])
def test_module_parser_preserves_explicit_profile_paths(action):
    parser = ocean.build_parser()
    args = ["module", action]
    if action != "list":
        args.append("fixture-module")
    paths = {
        "--bundles-root": ".", "--system-manifest": "fixture/system.json",
        "--modules-catalog": "fixture/catalog.json", "--skills-registry": "fixture/skills.json",
        "--component-bindings": "architecture/ocean-full-dev.component-bindings.v1.json",
        "--source-pins": "architecture/ocean-full-dev.source-pins.v1.json",
        "--workspace": "fixture workspace",
    }
    for flag, path in paths.items():
        args.extend([flag, path])
    parsed = parser.parse_args(args)
    for flag, path in paths.items():
        assert getattr(parsed, flag[2:].replace("-", "_")) == Path(path)


def test_module_parser_error_with_json_returns_command_receipt(capsys):
    with pytest.raises(SystemExit) as exc_info:
        ocean.main(["module", "install", "fixture-module", "--json"])

    output = capsys.readouterr()
    report = json.loads(output.out)
    assert exc_info.value.code == 2
    assert set(report) == REQUIRED_JSON_FIELDS
    assert report["schema"] == module_cli.CLI_SCHEMA
    assert report["module"] == {"id": "fixture-module"}
    assert report["action"] == "install"
    assert report["result"] == "failed"
    assert report["message"].startswith("Argumente ungültig:")
    assert output.err == ""


@pytest.mark.parametrize("action", ["install", "remove"])
@pytest.mark.parametrize("value", ["a" * 39, "A" * 40, "g" * 40, "a" * 40 + "\n"])
def test_invalid_expected_commit_is_rejected_by_parser(action, value, capsys):
    with pytest.raises(SystemExit) as exc_info:
        ocean.main(["module", action, "fixture-module", "--json", "--expect-commit", value])

    assert exc_info.value.code == 2
    report = json.loads(capsys.readouterr().out)
    assert report["result"] == "failed"
    assert "--expect-commit" in report["message"]


def test_start_lock_waits_out_a_short_probe(tmp_path):
    held = threading.Event()

    def probe():
        with module_cli._start_lock(tmp_path):
            held.set()
            time.sleep(0.1)

    holder = threading.Thread(target=probe)
    holder.start()
    assert held.wait(5)
    with module_cli._start_lock(tmp_path):
        pass
    holder.join()
    with module_cli._start_lock(tmp_path), pytest.raises(module_cli.LifecycleError):
        with module_cli._start_lock(tmp_path):
            pass


def test_module_list_runs_no_fsmonitor_program(fixture, capsys, monkeypatch):
    assert _invoke_json(fixture, capsys, apply=True)[0] == 0
    marker = fixture["workspace"].parent / "fsmonitor-ran"
    checkouts = [Path(fixture["recipe"]), fixture["workspace"] / "modules" / "fixture-module"]
    for checkout in checkouts:
        _git(checkout, "config", "core.fsmonitor", f'touch "{marker.as_posix()}"; :')
        _git(checkout, "status")  # control: plain Git does run the configured program
        assert marker.exists()
        marker.unlink()
    parameters = f"""'core.fsmonitor=touch "{marker.as_posix()}"; :'"""
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", parameters)

    code, report = _invoke_json(fixture, capsys, "list")

    assert os.environ["GIT_CONFIG_PARAMETERS"] == parameters

    # The edited .git/config counts as a local change, but its program must not run.
    assert (code, report["modules"][0]["state"]) == (0, "modified")
    assert not marker.exists()


def test_workspace_proof_keeps_git_offline_setting(monkeypatch, tmp_path):
    from tools import fetch_place
    seen = {}
    monkeypatch.setenv("GIT_NO_LAZY_FETCH", "1")
    monkeypatch.setattr(fetch_place.subprocess, "run", lambda *a, **k: seen.update(k["env"]))
    fetch_place._run_git_workspace_proof(["status"], cwd=tmp_path)
    assert (seen["GIT_NO_LAZY_FETCH"], seen["GIT_OPTIONAL_LOCKS"]) == ("1", "0")
