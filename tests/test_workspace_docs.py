"""An installed manual uses bounded, local documentation evidence."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools import workspace_docs as docs


def put(path, data):
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def work(tmp_path: Path):
    root = tmp_path / "example"
    root.mkdir()
    module = root / "modules" / "demo"
    module.mkdir(parents=True)
    (module / "README.md").write_text("# Do not embed this", encoding="utf-8")
    (module / "README_de.md").write_text("# Einführung", encoding="utf-8")
    put(module / "ellmos-module.v2.json", {
        "id": "demo", "version": "0.5.0", "schema": "ellmos.module.v2",
        "languages": ["en", "de"], "docs": {"readme": "README.md", "doc_de": "README_de.md"},
    })
    composition = {"id": "fixture", "mode": "system-manifest", "schema": "ellmos.system.v1"}
    put(root / "ocean.install.json", {
        "schema": "ellmos.open-ocean-install-state.v1", "workspace": str(root),
        "plan": {"composition": composition, "transaction": {
            "schema": "ellmos.open-ocean-up-report.v1", "composition": composition,
            "components": [{"ref": "module:demo", "kind": "module", "from_bundles": ["pack"]}],
            "fetch": [{"ref": "module:demo", "action": "fetched", "detail": {
                "head": "b" * 40, "placement_id": "demo", "provider_id": "demo",
                "dest": str(module), "repository": "https://irrelevant.example/private",
            }}],
        }},
    })
    return root


def test_separate_check_regeneration_and_no_op(work):
    out = work / docs.DOCUMENT
    assert docs.refresh(work)["state"] == "missing"
    assert not out.exists()
    written = docs.refresh(work, write=True)
    assert written["state"] == "created"
    assert written["declared"] == written["bilingual"] == written["modules"] == 1
    content = out.read_text(encoding="utf-8")
    assert all(v in content for v in ("demo", "pack", "fixture", "0.5.0", "b" * 12,
                                    "README_de.md", "README.md"))
    assert not any(v in content for v in ("Do not embed", "irrelevant.example", str(work)))
    stamp = out.stat().st_mtime_ns
    result = docs.refresh(work, write=True)
    assert result["state"] == "current" and result["sha256"] == written["sha256"]
    assert out.stat().st_mtime_ns == stamp
    (work / "modules/demo/README_de.md").unlink()
    assert docs.refresh(work)["state"] == "outdated"
    changed = docs.refresh(work, write=True)
    assert changed["state"] == "updated" and changed["bilingual"] == 0
    assert changed["previous_sha256"] == written["sha256"]
    assert "(modules/demo/README_de.md)" not in out.read_text(encoding="utf-8")
    assert docs.refresh(work)["state"] == "current"


def test_changes_to_the_source_are_visible_even_when_its_name_is_stable(work):
    before = docs.refresh(work, write=True)
    (work / "modules/demo/README.md").write_text("# New material", encoding="utf-8")
    after = docs.refresh(work, write=True)
    assert after["state"] == "updated" and after["sha256"] != before["sha256"]
    assert "New material" not in (work / docs.DOCUMENT).read_text(encoding="utf-8")


def test_manual_notes_survive(work):
    out = work / docs.DOCUMENT
    docs.refresh(work, write=True)
    text = out.read_text(encoding="utf-8") + "\nManual edits\n"
    out.write_text(text, encoding="utf-8")
    assert docs.refresh(work, write=True)["state"] == "conflict"
    assert out.read_text(encoding="utf-8") == text


def test_fallback_is_not_a_manifest_declaration(work):
    put(work / "modules/demo/ellmos-module.v2.json", {"id": "demo", "schema": "ellmos.module.v2"})
    result = docs.refresh(work, write=True)
    assert result["declared"] == 0 and result["bilingual"] == 1


def test_do_not_follow_links_or_target_non_receipt_modules(work):
    hidden = work / "modules/not-registered"
    hidden.mkdir()
    (hidden / "ellmos-module.v2.json").write_text("{}", encoding="utf-8")
    src = work / "modules/demo/README_de.md"
    src.unlink()
    outside = work.parent / "outside.md"
    outside.write_text("unchanged", encoding="utf-8")
    try:
        src.symlink_to(outside)
    except OSError:
        pytest.skip("symlink support required")
    result = docs.refresh(work, write=True)
    assert result["bilingual"] == 0
    out = work / docs.DOCUMENT
    assert "not-registered" not in out.read_text(encoding="utf-8")
    out.unlink()
    out.symlink_to(outside)
    assert docs.refresh(work, write=True)["state"] == "conflict"
    assert outside.read_text(encoding="utf-8") == "unchanged"


@pytest.mark.parametrize("bad_ref", ["module:../else", "module:C:/windows", "module:demo|foo", "module:.."])
def test_untrusted_receipt_does_not_replace_a_fresh_guide(work, bad_ref):
    expected = docs.refresh(work, write=True)
    receipt = work / "ocean.install.json"
    data = json.loads(receipt.read_text(encoding="utf-8"))
    data["plan"]["transaction"]["components"][0]["ref"] = bad_ref
    put(receipt, data)
    with pytest.raises(ValueError):
        docs.refresh(work, write=True)
    assert docs.digest((work / docs.DOCUMENT).read_bytes()) == expected["sha256"]


def test_desktop_release_is_not_a_source_checkout(work):
    out = work / docs.DOCUMENT
    path = work / "ocean.install.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    tx = data["plan"]["transaction"]
    tx["components"].append({"kind": "module", "ref": "module:ellmos-system-gui", "from_bundles": ["pack"]})
    tx["fetch"].append({"ref": "module:ellmos-system-gui", "action": "placed",
                        "detail": {"source_commit": "a" * 40, "archive_sha256": "d" * 64}})
    put(path, data)
    result = docs.refresh(work, write=True)
    assert result["modules"] == 2 and result["release"] == result["declared"] == 1
    assert "a" * 12 in out.read_text(encoding="utf-8")
    assert "ellmos-system-gui/README" not in out.read_text(encoding="utf-8")


def test_lifecycle_does_not_interfere_with_manual_edits_or_keep_old_success(work, monkeypatch):
    from tools.ocean_lifecycle import _refresh_documentation

    out = work / docs.DOCUMENT
    monkeypatch.delenv("MILE201_DOC_REFRESH", raising=False)
    assert _refresh_documentation(work) == {}
    assert not out.exists()
    monkeypatch.setenv("MILE201_DOC_REFRESH", "1")
    assert _refresh_documentation(work)["documentation"]["state"] == "created"
    assert _refresh_documentation(work)["documentation"]["state"] == "current"
    out.write_text("manual", encoding="utf-8")
    assert _refresh_documentation(work)["documentation"]["state"] == "conflict"
    assert out.read_text(encoding="utf-8") == "manual"
    (work / "ocean.install.json").write_text("private", encoding="utf-8")
    assert _refresh_documentation(work) == {"documentation": {"state": "unavailable"}}

def test_cli_and_checked_start_use_the_same_lock_and_report(work, monkeypatch, capsys):
    from tools import ocean_lifecycle as lifecycle

    assert docs.main(["--workspace", str(work)]) == 2
    assert json.loads(capsys.readouterr().out)["state"] == "missing"
    assert docs.main(["--workspace", str(work), "--write"]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "created"
    assert docs.main(["--workspace", str(work)]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "current"
    monkeypatch.setattr(lifecycle, "finish_interrupted_update", lambda *_: None)
    monkeypatch.setattr(lifecycle, "_start_installed_runtime_locked",
                        lambda *_, **kw: {"reused": True, "runtime": {"health": "ok"}})
    monkeypatch.setenv("MILE201_DOC_REFRESH", "1")
    (work / "modules/demo/README.md").write_text("new", encoding="utf-8")
    report = lifecycle.start_installed_runtime(work)
    assert report["documentation"]["state"] == "updated"
    assert report["runtime"]["health"] == "ok" and report["reused"]
    assert lifecycle.start_installed_runtime(work)["documentation"]["state"] == "current"


def test_recheck_inputs_and_leave_a_replaced_note_alone(work, monkeypatch):
    docs.refresh(work, write=True)
    (work / "modules/demo/README.md").write_text("other", encoding="utf-8")
    real_read = docs._read_output
    attempts = []

    def competing_edit(path):
        attempts.append(path)
        if len(attempts) == 2:
            path.write_text("manual", encoding="utf-8")
        return real_read(path)

    monkeypatch.setattr(docs, "_read_output", competing_edit)
    assert docs.refresh(work, write=True)["state"] == "conflict"
    assert (work / docs.DOCUMENT).read_text(encoding="utf-8") == "manual"
    assert not list(work.glob(".mile201-doc-*"))


def test_unknown_reference_cannot_fabricate_an_installation(work):
    receipt = work / "ocean.install.json"
    data = json.loads(receipt.read_text(encoding="utf-8"))
    data["plan"]["transaction"]["fetch"] = []
    put(receipt, data)
    result = docs.refresh(work, write=True)
    assert result["unconfirmed"] == 1 and result["bilingual"] == 0
    assert "README.md" not in (work / docs.DOCUMENT).read_text(encoding="utf-8")

def test_already_verified_checkout_and_release_have_a_shorter_receipt(work):
    path = work / "ocean.install.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    tx = data["plan"]["transaction"]
    row = tx["fetch"][0]
    row["action"] = "present-pinned-provider"
    del row["detail"]["placement_id"]
    tx["components"].append({"kind": "module", "ref": "module:ellmos-system-gui"})
    tx["fetch"].append({"ref": "module:ellmos-system-gui", "action": "present-pinned-provider",
                        "detail": {"source_commit": "a" * 40, "archive_sha256": "d" * 64}})
    put(path, data)
    result = docs.refresh(work, write=True)
    assert result["modules"] == 2 and result["release"] == result["declared"] == result["bilingual"] == 1
    assert result["unconfirmed"] == 0
    row["detail"]["placement_id"] = "another"
    put(path, data)
    with pytest.raises(ValueError):
        docs.refresh(work, write=True)
