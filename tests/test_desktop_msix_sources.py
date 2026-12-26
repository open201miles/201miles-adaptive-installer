"""MSIX source preflight on two synthetic Git histories and a local ZIP. No build or network."""
import json
import subprocess
import sys
import zipfile
from hashlib import sha256
from pathlib import Path

import pytest

from tools import desktop_msix_sources as check

pytestmark = pytest.mark.skipif(sys.version_info < (3, 11), reason="TOML support for Windows build inputs")


def git(path, *args):
    return subprocess.check_output(["git", "-C", str(path), "-c", "core.autocrlf=false",
                                    "-c", "commit.gpgsign=false", *args], text=True).strip()


def repository(path, name):
    path.mkdir()
    git(path, "init", "--quiet")
    git(path, "remote", "add", "origin", check.GITHUB + name + ".git")
    return path


def commit(path, folder):
    git(path, "add", "--", folder)
    git(path, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "snapshot")
    return git(path, "rev-parse", "HEAD")


def save(path, data):
    path.write_bytes(json.dumps(data).encode())


def checksum(data):
    return sha256(data).hexdigest()


def stamp(data):
    data["content_hash"] = check.canonical_hash(data)
    return data


@pytest.fixture
def candidate(tmp_path, monkeypatch):
    shell = repository(tmp_path / "shell", check.GUI_REPO)
    tauri = shell / "src-tauri"
    tauri.mkdir()
    package = 'name = "ellmos-system-gui-desktop"\nversion = "1.0.0"\n'
    (tauri / "Cargo.toml").write_bytes(("[package]\n" + package + "[features]\nwindows-integrated-runtime = []\n").encode())
    (tauri / "Cargo.lock").write_bytes(("[[package]]\n" + package).encode())
    save(tauri / "tauri.conf.json", {"version": "1.0.0"})
    save(shell / "package.json", {"name": check.GUI, "version": "1.0.1"})
    git(shell, "add", "--", "package.json")
    web = commit(shell, "src-tauri")
    (tauri / "build.rs").write_bytes(b"fn main() {}")
    native = commit(shell, "src-tauri")
    manifest = json.dumps({"schema": check.gui_consumer.DIST_SCHEMA, "source_commit": web,
                           "files": {"index.html": checksum(b"local")}}).encode()
    archive = tmp_path / "gui.zip"
    with zipfile.ZipFile(archive, "w") as out:
        out.writestr("dist/index.html", b"local")
        out.writestr(check.gui_consumer.MANIFEST, manifest)
        out.writestr("LICENSE", b"MIT")
    consumer = check.read(check.inputs.GUI_PIN.read_bytes())
    consumer.update(version="1.0.1")
    consumer["source"].update(commit=web, archive_sha256=checksum(archive.read_bytes()))
    monkeypatch.setattr(check.inputs, "GUI_PIN", tmp_path / "gui.json")
    save(check.inputs.GUI_PIN, consumer)
    bundles = repository(tmp_path / "bundles", check.BUNDLES)
    marker = bundles / "marker"
    marker.mkdir()
    (marker / "python-lock.txt").write_bytes(b"fixture==1")
    (marker / "skills-crosswalk.json").write_bytes(b"{}")
    contract = check.read(check.source_pins.MARKER_SOURCE_PINS.read_bytes())
    pins = contract["recipe"]
    pins["skills_crosswalk"]["sha256"] = checksum(b"{}")
    registry = stamp({"sources": {"registry:skills-components": contract["skills_registry"],
                                  "crosswalk:skills": {"sha256": checksum(b"{}")}}})
    save(marker / "registry-bindings.json", registry)
    pins["component_bindings"]["content_hash"] = registry["content_hash"]
    desktop = check.read(check.inputs.PINS.read_bytes())
    desktop["shell"]["commit"] = native
    for host, source in [("a" * 40, "b" * 40), ("c" * 40, web)]:
        provider = {"id": "mile201", "commit": host, "repository": check.GITHUB + "open201miles/mile201",
                    "manifest_path": "ellmos-module.v2.json"}
        overlay = {"module:mile201": {"component_type": "module", "catalog_id": "mile201", "placement_id": "mile201",
                                      "provider_manifest": provider["manifest_path"], "repository": provider["repository"],
                                      "commit": host}}
        save(marker / "component-bindings.json", stamp({"schema": "ellmos.open-ocean-component-bindings.v1", "bindings": overlay}))
        release = {"tag": "v1.0.1", "source_commit": source, "dist_manifest_sha256": checksum(manifest),
                   "archive_sha256": consumer["source"]["archive_sha256"] if source == web else "b" * 64}
        save(marker / "provider-pins.v1.json", {"schema": "ellmos.marker-provider-pins.v1", "gui_release": release,
             "providers": [provider, {"id": check.GUI, "commit": source, "repository": check.GITHUB + check.GUI_REPO}]})
        catalog = marker / "modules.catalog.json"
        save(catalog, {"modules": [{"id": "mile201", "commit_sha": host},
                                   {"id": check.GUI, "version": "1.0.1", "commit_sha": source}]})
        pins["modules_catalog"]["sha256"] = checksum(catalog.read_bytes())
        target = pins if source == web else desktop["recipe"]
        target["commit"] = commit(bundles, "marker")
    monkeypatch.setattr(check.source_pins, "MARKER_SOURCE_PINS", tmp_path / "marker.json")
    monkeypatch.setattr(check.inputs, "PINS", tmp_path / "desktop.json")
    save(check.source_pins.MARKER_SOURCE_PINS, stamp(contract))
    save(check.inputs.PINS, desktop)
    return ["--gui", str(shell), "--bundles", str(bundles), "--gui-archive", str(archive)]


def test_independent_inputs_need_a_separate_review(candidate, capsys):
    assert check.main([*candidate, "--inspect"]) == 3
    data = json.loads(capsys.readouterr().out)
    result = data["sources"]
    assert not data["matches_review"] and result["different_modules"] == ["mile201"]
    assert not result["shell_matches_gui_tree"] and result["marker_matches_gui"] and not result["msix_recipe_matches_gui"]
    verify = [*candidate, "--expected-sha256", data["sha256"]]
    assert check.main(verify) == 0
    assert json.loads(capsys.readouterr().out)["matches_review"]
    pins = check.read(check.inputs.PINS.read_bytes())
    pins["recipe"]["commit"] = git(Path(candidate[3]), "rev-parse", "HEAD")
    save(check.inputs.PINS, pins)
    assert check.main(verify) == 1
    assert not json.loads(capsys.readouterr().out)["matches_review"]


def test_ambiguous_or_malformed_sources_fail(candidate, capsys):
    shell, bundles, archive = map(Path, candidate[1::2])
    pin = check.inputs.PINS
    data = check.read(pin.read_bytes())
    args = [*candidate, "--inspect"]
    pin.write_bytes(b'{"shell": {}, "shell": {}}')
    assert check.main(args) == 1
    save(pin, {**data, "shell": {**data["shell"], "feature": "other"}})
    assert check.main(args) == 1
    save(pin, data)
    (shell / "src-tauri/build.rs").write_bytes(b"changed")
    assert check.main(args) == 1
    (shell / "src-tauri/build.rs").write_bytes(b"fn main() {}")
    file = bundles / "marker/component-bindings.json"
    overlay = check.read(file.read_bytes())
    overlay["bindings"]["module:mile201"]["commit"] = "d" * 40
    save(file, stamp(overlay))
    save(pin, {**data, "recipe": {**data["recipe"], "commit": commit(bundles, "marker")}})
    assert check.main(args) == 1
    save(pin, data)
    archive.write_bytes(b"unverified")
    assert check.main(args) == 1
    git(shell, "remote", "set-url", "origin", "https://sensitive.invalid/foreign")
    assert check.main(args) == 1
    streams = capsys.readouterr()
    assert not streams.out and "sensitive" not in streams.err and str(shell) not in streams.err
    assert "module binding" in streams.err and "InspectionError" in streams.err and "fresh shell checkout" in streams.err


def test_marker_and_distribution_have_independent_checks(candidate, capsys):
    bundles = Path(candidate[3])
    args = [*candidate, "--inspect"]
    marker = check.source_pins.MARKER_SOURCE_PINS
    contract = check.read(marker.read_bytes())
    original = contract["recipe"]["modules_catalog"]["sha256"]
    contract["recipe"]["modules_catalog"]["sha256"] = "d" * 64
    save(marker, stamp(contract))
    assert check.main(args) == 1
    assert "modules_catalog" in capsys.readouterr().err
    contract["recipe"]["modules_catalog"]["sha256"] = original
    file = bundles / "marker/provider-pins.v1.json"
    provider = check.read(file.read_bytes())
    provider["gui_release"]["dist_manifest_sha256"] = "f" * 64
    save(file, provider)
    contract["recipe"]["commit"] = commit(bundles, "marker")
    save(marker, stamp(contract))
    assert check.main(args) == 1
    assert "conflicting release metadata" in capsys.readouterr().err
