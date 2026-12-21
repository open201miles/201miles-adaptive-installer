from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from tools import ocean_lifecycle
from tools.bach_catalog_handoff import (
    CatalogHandoffError,
    capture_selected_catalog,
    public_catalog_snapshot,
)
from tools.resolve_bundles import ResolvedComponent, resolve_module


def _row(module_id: str, *, visibility: str = "public", repository: str = "https://github.com/acme/widget.git"):
    return {
        "id": module_id,
        "display_name": f"Display {module_id}",
        "description": "Safe public description",
        "version": "2.3.4",
        "category": "infrastructure",
        "status": "active",
        "visibility": visibility,
        "commit_sha": "a" * 40,
        "source_of_truth": {"repository": repository, "local_path": "private/path"},
        "provides": ["example.api"],
        "requires": ["python>=3.11"],
        "optional": ["gui"],
        "repo_aliases": ["widget"],
        "private_profile": {"token": "must-not-copy"},
    }


def test_public_snapshot_keeps_public_definitions_and_exact_safe_pins(tmp_path: Path):
    selected = {
        "schema": "input-schema-is-not-copied",
        "secret": "must-not-copy",
        "modules": [_row("public-one"), _row("private-one", visibility="private")],
    }
    original = json.dumps(selected, ensure_ascii=False).encode("utf-8")
    source = tmp_path / "modules.catalog.json"
    source.write_bytes(original)
    _, captured, digest = capture_selected_catalog(source)

    projected = public_catalog_snapshot(captured, digest)
    assert projected["schema"] == "ocean.bach-public-module-catalog.v1"
    assert projected["source_catalog_sha256"] == hashlib.sha256(original).hexdigest()
    assert [row["id"] for row in projected["modules"]] == ["public-one"]
    row = projected["modules"][0]
    assert row["commit_sha"] == "a" * 40
    assert row["source_of_truth"] == {"repository": "https://github.com/acme/widget.git"}
    assert "private_profile" not in row
    assert "local_path" not in row["source_of_truth"]
    assert "secret" not in json.dumps(projected)


def test_local_mirror_row_keeps_identity_and_pin_without_leaking_path():
    local_path = r"C:\Users\User\AppData\Local\Temp\private-mirror\bach.git"
    projected = public_catalog_snapshot({"modules": [_row("bach", repository=f"file:///{local_path}") ]}, "b" * 64)
    assert len(projected["modules"]) == 1
    row = projected["modules"][0]
    assert row["id"] == "bach"
    assert row["commit_sha"] == "a" * 40
    assert "source_of_truth" not in row
    assert local_path.casefold() not in json.dumps(projected).casefold()


def test_embedded_repository_credentials_are_never_projected():
    for repository in (
        "https://user:secret@example.com/acme/repo.git",
        "https://example.com/acme/repo.git?token=secret",
        "https://example.com/acme/repo.git#secret",
        "https://[malformed/acme/repo.git",
    ):
        projected = public_catalog_snapshot({
            "modules": [_row("credentialed", repository=repository)],
        }, "d" * 64)
        row = projected["modules"][0]
        assert row["id"] == "credentialed"
        assert row["commit_sha"] == "a" * 40
        assert "source_of_truth" not in row
        assert "secret" not in json.dumps(projected)


def test_nested_metadata_is_not_projected():
    row = _row("nested")
    row["description"] = {"private": "do-not-copy"}
    row["provides"] = [{"secret": "do-not-copy"}]
    projected = public_catalog_snapshot({"modules": [row]}, "e" * 64)
    projected_row = projected["modules"][0]
    assert "description" not in projected_row
    assert "provides" not in projected_row
    assert "do-not-copy" not in json.dumps(projected)


def test_no_bach_row_is_synthesized_from_other_public_rows():
    projected = public_catalog_snapshot({"modules": [_row("some-other-module")]}, "c" * 64)
    assert [row["id"] for row in projected["modules"]] == ["some-other-module"]


def test_catalog_snapshot_preserves_relative_source_resolution(tmp_path: Path):
    source_dir = tmp_path / "selected"
    source_dir.mkdir()
    source = source_dir / "modules.catalog.json"
    module_dir = tmp_path / "modules" / "bach"
    module_dir.mkdir(parents=True)
    data = {"modules": [{
        "id": "bach",
        "resolved_source": "../modules/bach",
        "source_of_truth": {"repository": "https://github.com/acme/bach.git"},
        "commit_sha": "a" * 40,
        "visibility": "public",
    }]}
    source.write_text(json.dumps(data), encoding="utf-8")
    _, captured, _ = capture_selected_catalog(source)
    source.unlink()
    component = ResolvedComponent(ref="module:bach", kind="module")
    resolve_module(component, source, catalog=captured)
    assert component.status == "resolved"
    assert Path(component.detail["local_path"]) == module_dir.resolve()


def test_capture_rejects_non_regular_or_changed_catalog(tmp_path: Path, monkeypatch):
    source = tmp_path / "modules.catalog.json"
    source.write_text(json.dumps({"modules": []}), encoding="utf-8")
    _, data, digest = capture_selected_catalog(source)
    assert data == {"modules": []}
    assert len(digest) == 64

    monkeypatch.setattr("tools.bach_catalog_handoff.os.fstat", lambda _fd: type("S", (), {
        "st_dev": 1, "st_ino": 1, "st_size": 0, "st_mtime_ns": 0, "st_mode": 0,
    })())
    with pytest.raises(CatalogHandoffError, match="beim Öffnen keine reguläre Datei mehr") as error:
        capture_selected_catalog(source)
    assert str(source) in str(error.value)


@pytest.mark.parametrize(("payload", "reason"), [
    (b"\xff", "enthält ungültiges UTF-8"),
    (b'{"modules": [}', "enthält ungültiges JSON"),
    (b'{"modules": {}}', "enthält keine Liste im Feld modules"),
    (b'{"modules": [{"resolved_source": 42}]}', "enthält einen ungültigen Pfadwert in resolved_source"),
])
def test_malformed_catalog_reports_selected_path_and_reason(tmp_path: Path, monkeypatch, payload, reason):
    source = tmp_path / "modules.catalog.json"
    source.write_bytes(payload)

    with pytest.raises(CatalogHandoffError) as error:
        capture_selected_catalog(source)
    assert f"Modulkatalog {source} {reason}" in str(error.value)

    monkeypatch.setattr(ocean_lifecycle, "run_transaction", lambda **kwargs: {})
    with pytest.raises(ocean_lifecycle.LifecycleError) as error:
        ocean_lifecycle._run_transaction_with_catalog_capture(modules_catalog=source, transaction_options={})
    assert error.value.exit_code == 3
    assert f"Modulkatalog {source} {reason}" in str(error.value)


def test_changed_catalog_file_does_not_change_transaction_snapshot(tmp_path: Path, monkeypatch):
    selected = tmp_path / "modules.catalog.json"
    original = json.dumps({"modules": [_row("bach")]}).encode("utf-8")
    selected.write_bytes(original)

    def replace_selected_catalog(**kwargs):
        selected.write_text('{"modules":[]}\n', encoding="utf-8")
        assert kwargs["modules_catalog"] == selected
        assert kwargs["catalog_bytes"] == original
        return {"components": []}

    monkeypatch.setattr(ocean_lifecycle, "run_transaction", replace_selected_catalog)
    _, data, digest = ocean_lifecycle._run_transaction_with_catalog_capture(
        modules_catalog=selected,
        transaction_options={},
    )
    assert data == json.loads(original)
    assert digest == hashlib.sha256(original).hexdigest()


def test_catalog_capture_does_not_create_workspace_before_transaction(tmp_path: Path, monkeypatch):
    source = tmp_path / "modules.catalog.json"
    source.write_text(json.dumps({"modules": [_row("bach")]}), encoding="utf-8")
    workspace = tmp_path / "new-workspace"
    read_catalog = ocean_lifecycle.read_catalog_bytes
    captured = []

    def capture_before_workspace_creation(path):
        assert not workspace.exists()
        result = read_catalog(path)
        captured.append(hashlib.sha256(result).hexdigest())
        return result

    def run_transaction(**kwargs):
        assert not workspace.exists()
        assert kwargs["modules_catalog"] == source
        assert kwargs["catalog_bytes"] == source.read_bytes()
        workspace.mkdir()
        return {"components": []}

    monkeypatch.setattr(ocean_lifecycle, "read_catalog_bytes", capture_before_workspace_creation)
    monkeypatch.setattr(ocean_lifecycle, "run_transaction", run_transaction)
    _transaction, selected, digest = ocean_lifecycle._run_transaction_with_catalog_capture(
        modules_catalog=source,
        transaction_options={"workspace": workspace},
    )
    assert workspace.is_dir()
    assert captured == [digest]
    assert selected["modules"][0]["id"] == "bach"
