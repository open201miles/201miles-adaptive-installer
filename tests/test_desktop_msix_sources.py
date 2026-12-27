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
    # A legacy, profile-free bundle remains a complete server recipe.
    bundle = stamp({"schema": "ellmos.bundle.v1", "id": "marker", "authority": {"runtime_authority": False},
                    "components": [{"type": "module", "ref": {"ref": f"module:{name}"}, "requirement": "required"}
                                   for name in ("mile201", check.GUI)],
                    "profiles": {"full": {"include": [], "exclude": [], "overrides": {}}}})
    path = bundles / "manifests/bundles/marker/bundle.v1.json"
    path.parent.mkdir(parents=True)
    save(path, bundle)
    git(bundles, "add", "manifests")
    save(marker / "system.v1.json", {"schema": "ellmos.system.v1", "id": "marker",
                                    "authority": {"runtime_authority": False},
                                    "bundle_refs": [{"ref": "marker", "content_hash": bundle["content_hash"]}]})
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




def _server_fixture(bundles, problem):
    marker = bundles / "marker"
    path = bundles / "manifests/bundles/marker/bundle.v1.json"
    bundle = check.read(path.read_bytes())
    system = check.read((marker / "system.v1.json").read_bytes())
    providers = check.read((marker / "provider-pins.v1.json").read_bytes())
    catalog = check.read((marker / "modules.catalog.json").read_bytes())
    overlay = check.read((marker / "component-bindings.json").read_bytes())
    exclude = ["skill:pingpong"]
    bundle["components"].append({"type": "skill", "ref": {"ref": "skill:pingpong"}, "requirement": "optional"})
    for name in ("ellmos-tray", "agents-heart", "clutch", "llm-note"):
        ref = "module:" + name
        if name != "llm-note":
            exclude.append(ref)
        bundle["components"].append({"type": "module", "ref": {"ref": ref}, "requirement": "optional"})
        source = check.GITHUB + "open201miles/" + name
        overlay["bindings"][ref] = dict(overlay["bindings"]["module:mile201"],
                                        placement_id=name, catalog_id=name, repository=source)
        providers["providers"].append(dict(providers["providers"][0], id=name, repository=source))
        catalog["modules"].append({"id": name, "commit_sha": overlay["bindings"][ref]["commit"]})
    ref = system["bundle_refs"][0]
    ref["profile"] = bundle["default_profile"] = "server"
    bundle["profiles"]["server"] = {"include": [], "exclude": exclude, "overrides": {}}
    if problem == "system-hash":
        system["content_hash"] = "0" * 64
    if problem == "wrong-kind":
        bundle["components"][0]["type"] = "skill"
    if problem == "alias":
        alias = check.GITHUB + "open201miles/agents-heart"
        overlay["bindings"]["module:llm-note"]["repository"] = alias
        providers["providers"][-1]["repository"] = alias
    if problem == "missing":
        bundle["components"].append({"type": "module", "ref": {"ref": "module:missing"}, "requirement": "required"})
    if problem == "unbound":
        del overlay["bindings"]["module:mile201"]
    if problem == "duplicate":
        bundle["components"].append(bundle["components"][0])
    if problem == "excluded-required":
        exclude.append("module:mile201")
    if problem == "wrong-profile":
        ref["profile"] = "full"
    if problem == "hidden-profile":
        del ref["profile"]
    if problem == "unbound-host":
        bundle["components"][0]["requirement"] = "optional"
    if problem == "bad-overlay":
        overlay["bindings"]["module:clutch"]["commit"] = "a" * 40
    if problem == "other-bundle":
        system["bundle_refs"].append(dict(ref, ref="other"))
    if problem.startswith("leaked-"):
        exclude.remove(problem.removeprefix("leaked-"))
    ref["content_hash"] = stamp(bundle)["content_hash"]
    if problem == "bad-hash":
        ref["content_hash"] = "f" * 64
    if problem == "stale-bundle":
        bundle["components"].pop()
    save(path, bundle)
    save(marker / "system.v1.json", system)
    save(marker / "component-bindings.json", stamp(overlay))
    save(marker / "provider-pins.v1.json", providers)
    save(marker / "modules.catalog.json", catalog)
    git(bundles, "add", "manifests")
    return commit(bundles, "marker")


@pytest.mark.parametrize("problem", [
    "missing", "unbound", "duplicate", "excluded-required", "wrong-profile", "hidden-profile",
    "alias", "system-hash", "wrong-kind",
    "unbound-host", "bad-overlay", "other-bundle", "bad-hash", "stale-bundle",
    "leaked-module:ellmos-tray", "leaked-module:clutch", "leaked-module:agents-heart", "leaked-skill:pingpong",
])
def test_bad_server_selection_blocks_review_and_staging(candidate, tmp_path, monkeypatch, problem):
    bundles = Path(candidate[3])
    revision = _server_fixture(bundles, problem)
    with pytest.raises((ValueError, KeyError)):
        check.recipe(bundles, revision)
    calls = []

    def checkout(target, _url, _commit):
        calls.append(target)
        assert len(calls) == 1
        return bundles

    monkeypatch.setattr(check.inputs, "_checkout", checkout)
    with pytest.raises((ValueError, KeyError)):
        check.inputs._recipe(tmp_path, tmp_path / "packages", {"repository": check.BUNDLES, "commit": revision},
                             tmp_path / "roles")
    assert len(calls) == 1


def test_server_scope_is_identical_in_review_and_staging(candidate, tmp_path, monkeypatch):
    bundles = Path(candidate[3])
    revision = _server_fixture(bundles, "")
    # Local edits must never supply the committed profile or overlay.
    (bundles / "marker/system.v1.json").write_bytes(b"{}")
    reviewed = check.recipe(bundles, revision)
    assert set(reviewed["modules"]) == {"mile201", "llm-note"}
    assert reviewed["selection"]["profile"] == "server"
    assert reviewed["selection"]["excluded"] == [
        "module:agents-heart", "module:clutch", "module:ellmos-tray", "skill:pingpong",
    ]
    calls = []
    exports = []

    def checkout(target, url, commit):
        if target.name == "recipe":
            return bundles
        calls.append((target.name, url, commit))
        target.mkdir(parents=True)
        (target / "pyproject.toml").write_text('[project]\ndependencies = []\n', encoding="utf-8")
        return target

    monkeypatch.setattr(check.inputs, "_checkout", checkout)
    monkeypatch.setattr(check.inputs, "_pip", lambda *args: None)
    monkeypatch.setattr(check.inputs, "_export_roles", lambda *args: exports.append(args[-1]))
    check.inputs._recipe(tmp_path, tmp_path / "packages", {"repository": check.BUNDLES, "commit": revision},
                         tmp_path / "roles")
    assert calls == [(name, item["repository"], item["commit"]) for name, item in reviewed["modules"].items()]
    assert exports == [{name: item["commit"] for name, item in reviewed["modules"].items()}]


def test_independent_inputs_need_a_separate_review(candidate, capsys):
    assert check.main([*candidate, "--inspect"]) == 3
    data = json.loads(capsys.readouterr().out)
    result = data["sources"]
    assert not data["matches_review"] and result["different_modules"] == ["mile201"]
    assert result["msix_recipe"]["selection"]["profile"] == "legacy"
    assert result["marker"]["selection"]["excluded"] == []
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
