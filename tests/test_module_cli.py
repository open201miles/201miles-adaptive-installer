"""Local-fixture tests for the per-module Ocean lifecycle command."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

import ocean
import tools.module_cli as module_cli
from tools.resolve_bundles import canonical_hash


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
def fixture(tmp_path: Path) -> dict[str, Path | str]:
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
    recipe_origin = "https://example.invalid/installer-recipe.git"
    recipe_commit = _commit_repo(recipe, recipe_origin)

    system = tmp_path / "system.v1.json"
    system.write_text(json.dumps({
        "schema": "ellmos.system.v1",
        "id": "fixture-system",
        "authority": {"runtime_authority": False},
        "bundle_refs": [{"ref": "fixture-bundle", "content_hash": "a" * 64}],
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
    module_repository = module_source.as_uri()
    module_pin = _commit_repo(module_source, module_repository)
    catalog = tmp_path / "modules.catalog.json"
    catalog.write_text(json.dumps({"modules": [{
        "id": "fixture-module",
        "kind": "library",
        "package": "fixture-module",
        "provides": [],
        "requires": [],
        "version": "0.1.0",
        "commit_sha": module_pin,
        "source_of_truth": {"type": "git-repository", "repository": module_repository},
    }]}), encoding="utf-8")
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
    args = [
        "module", action, module_id,
        "--bundles-root", str(fixture["recipe"]),
        "--system-manifest", str(fixture["system"]),
        "--modules-catalog", str(fixture["catalog"]),
        "--component-bindings", str(fixture["bindings"]),
        "--source-pins", str(fixture["source_pins"]),
        "--skills-registry", str(fixture["skills_registry"]),
        "--workspace", str(fixture["workspace"]),
    ]
    if apply:
        args.append("--apply")
    if json_output:
        args.append("--json")
    for option, value in overrides.items():
        args.extend([f"--{option.replace('_', '-')}", str(value)])
    code = ocean.main(args)
    # CLI JSON is the sole stdout product in JSON mode; caller captures it with capsys.
    return code, {}


def _invoke_json(fixture, capsys, action="install", *, apply=False, module_id="fixture-module", **overrides):
    code, _ = _invoke(fixture, action, apply=apply, module_id=module_id, **overrides)
    captured = capsys.readouterr()
    return code, json.loads(captured.out)


def test_preview_is_read_only_and_returns_stable_json(fixture, capsys):
    code, report = _invoke_json(fixture, capsys)

    assert code == 0
    assert set(report) == REQUIRED_JSON_FIELDS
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


def test_apply_installs_pinned_module_and_writes_receipt(fixture, capsys):
    code, report = _invoke_json(fixture, capsys, apply=True)

    target = Path(report["target"])
    receipt_path = Path(report["receipt_path"])
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    assert code == 0
    assert report["result"] == "installed"
    assert target.is_dir()
    assert _git(target, "rev-parse", "HEAD") == fixture["module_pin"]
    assert receipt["module_id"] == "fixture-module"
    assert receipt["schema"] == module_cli.RECEIPT_SCHEMA
    assert receipt["pin"]["value"] == fixture["module_pin"]
    assert receipt["result"] == "installed"
    assert report["env_required"] is True
    assert report["env_hint"] == "ocean env --apply"
    assert not list(Path(fixture["workspace"]).glob("modules/.ocean-module-stage-*"))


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

    assert code == 4
    assert report["result"] == "failed"
    assert not (Path(fixture["workspace"]) / "modules" / "fixture-module").exists()
    assert not list(Path(fixture["workspace"]).glob("modules/.ocean-module-stage-*"))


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
    code, report = _invoke_json(fixture, capsys, "remove", apply=True)

    assert code == 0
    assert report["result"] == "removed"
    assert not Path(report["target"]).exists()
    receipt = json.loads(Path(report["receipt_path"]).read_text(encoding="utf-8"))
    assert receipt["result"] == "removed"


def test_remove_preserves_module_with_foreign_changes(fixture, capsys):
    _invoke_json(fixture, capsys, apply=True)
    target = Path(fixture["workspace"]) / "modules" / "fixture-module"
    (target / "foreign.txt").write_text("preserve me", encoding="utf-8")

    code, report = _invoke_json(fixture, capsys, "remove", apply=True)

    assert code == 5
    assert report["result"] == "preserved"
    assert report["foreign_content"] is True
    assert (target / "foreign.txt").read_text(encoding="utf-8") == "preserve me"


def test_remove_preserves_local_git_refs_and_reports_quarantine(fixture, capsys):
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


def test_remove_delete_failure_keeps_quarantine_and_does_not_write_removed_receipt(fixture, capsys, monkeypatch):
    _invoke_json(fixture, capsys, apply=True)
    real_remove = module_cli.force_rmtree

    def fail_quarantine_delete(path):
        if ".ocean-module-remove-" in str(path):
            raise OSError("synthetic quarantine delete failure")
        return real_remove(path)

    monkeypatch.setattr(module_cli, "force_rmtree", fail_quarantine_delete)
    code, report = _invoke_json(fixture, capsys, "remove", apply=True)

    assert code == 8
    assert report["result"] == "preserved"
    quarantine_target = Path(report["quarantine_path"])
    assert quarantine_target.is_dir()
    assert (quarantine_target / "module.py").is_file()
    receipt = json.loads(Path(report["receipt_path"]).read_text(encoding="utf-8"))
    assert receipt["result"] == "installed"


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

    assert code == 8
    assert report["result"] == "preserved"
    quarantine_target = Path(report["quarantine_path"])
    assert "Quarantäne" in report["message"]
    assert quarantine_target.is_dir()
    assert not (Path(fixture["workspace"]) / "modules" / "fixture-module").exists()


def test_workspace_argument_with_parent_segment_uses_one_resolved_path(fixture, capsys):
    workspace = Path(fixture["workspace"])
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


def test_repeat_install_at_same_pin_is_noop(fixture, capsys):
    first_code, first = _invoke_json(fixture, capsys, apply=True)
    second_code, second = _invoke_json(fixture, capsys, apply=True)

    assert first_code == second_code == 0
    assert first["result"] == "installed"
    assert second["result"] == "noop"
    assert Path(first["target"]).is_dir()


def test_up_no_apply_guard_remains_unchanged(fixture, capsys):
    workspace = Path(fixture["workspace"]).parent / "up-workspace"
    code = ocean.main([
        "up",
        "--bundles-root", str(fixture["recipe"]),
        "--system-manifest", str(fixture["system"]),
        "--modules-catalog", str(fixture["catalog"]),
        "--skills-registry", str(fixture["skills_registry"]),
        "--workspace", str(workspace),
    ])
    output = capsys.readouterr()

    assert code == 3
    assert "benötigt --apply" in output.err
    assert not workspace.exists()
