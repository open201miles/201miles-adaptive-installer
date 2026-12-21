"""Regression tests for the recipe and Skills Registry source-pin gate."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

import pytest

from tools import source_pins
from tools.resolve_bundles import canonical_hash
from tools.source_pins import REPO_ROOT, SourcePinError, _load_contract, repin_source_pins, verify_source_pins


def _sha256(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def _git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    return proc.stdout.strip()


def _write_json(path: Path, value: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")


_PUBLIC_REPOSITORY_VARIANTS = [
    "git@github.com:open201miles/201miles-bundles.git",
    "git@github.com:open201miles/201miles-bundles/",
    "GIT@GITHUB.COM:Open201Miles/201miles-Bundles.GIT/",
    "ssh://git@github.com/open201miles/201miles-bundles",
    "ssh://git@ssh.github.com:443/open201miles/201miles-bundles.git",
    "ssh://git@ssh.github.com:443/open201miles/201miles-bundles",
    "git@ssh.github.com:open201miles/201miles-bundles",
    "https://github.com./open201miles/201miles-bundles",
    "ssh://git@ssh.github.com.:443/open201miles/201miles-bundles",
    "git@github.com.:open201miles/201miles-bundles.git",
    "SSH://GIT@GITHUB.COM/Open201Miles/201miles-Bundles.GIT/",
    "HTTPS://GITHUB.COM/Open201Miles/201miles-Bundles.GIT/",
    "https://github.com:443/open201miles/201miles-bundles",
    "https://user:password@GITHUB.COM:443/Open201Miles/201miles-Bundles.git///",
    "http://github.com:80/open201miles/201miles-bundles",
    "ssh://other-user@github.com:22/open201miles/201miles-bundles",
    "git://github.com:9418/open201miles/201miles-bundles.git/",
    "https://github.com/%6fpen201miles/201miles-bundles",
]


@pytest.mark.parametrize("repository", _PUBLIC_REPOSITORY_VARIANTS)
def test_public_repository_url_variants_require_the_shipped_contract(tmp_path: Path, repository: str):
    contract = json.loads(source_pins.MARKER_SOURCE_PINS.read_text(encoding="utf-8"))
    contract["recipe"]["repository"] = repository
    contract_path = tmp_path / "source-pins.json"
    contract["content_hash"] = canonical_hash(contract)
    _write_json(contract_path, contract)
    with pytest.raises(SourcePinError, match="weicht vom mit diesem Installer mitgelieferten Vertrag"):
        _load_contract(contract_path)

    del contract["recipe"]["modules_catalog"]
    contract["content_hash"] = canonical_hash(contract)
    _write_json(contract_path, contract)
    with pytest.raises(SourcePinError, match=r"fehlt der Modulkatalog-Pin \(modules_catalog\.sha256\)"):
        _load_contract(contract_path)


@pytest.mark.parametrize(("repository", "key"), [
    ("https://other.invalid/open201miles/201miles-bundles", ("other.invalid", "open201miles", "201miles-bundles")),
    ("https://github.com/other/201miles-bundles", ("github.com", "other", "201miles-bundles")),
    ("https://github.com/open201miles/other", ("github.com", "open201miles", "other")),
    ("https://github.com:8443/open201miles/201miles-bundles", ("github.com:8443", "open201miles", "201miles-bundles")),
    ("ssh://git@github.com:443/open201miles/201miles-bundles", ("github.com:443", "open201miles", "201miles-bundles")),
    ("ssh://git@ssh.github.com:22/open201miles/201miles-bundles", ("ssh.github.com:22", "open201miles", "201miles-bundles")),
    ("https://ssh.github.com/open201miles/201miles-bundles", ("ssh.github.com", "open201miles", "201miles-bundles")),
    ("ssh://git@OTHER.invalid:22/Owner/Repo.git/", ("other.invalid", "Owner", "Repo")),
    ("https://github.com/open201miles/201miles-bundles/../x", None),
    ("git@github.com:open201miles/../201miles-bundles", None),
    ("https://github.com/open201miles/%2e%2e.git", None),
    ("https://github.com/open201miles/201miles-bundles%2F..", None),
])
def test_repository_urls_keep_distinct_origins_separate(repository, key):
    assert source_pins._normalized_repository(repository) == key
    assert not source_pins._is_public_recipe(repository)


def _fixture(root: Path, *, registry_repo: str = "open201miles/skills") -> dict[str, Path | dict]:
    recipe = root / "recipe"
    recipe.mkdir()
    registry = root / "skills" / "registry" / "components.json"
    registry.parent.mkdir(parents=True)
    registry.write_bytes(b'{"components": []}\n')
    crosswalk = recipe / "manifests" / "skills.registry.crosswalk.v1.json"
    crosswalk.parent.mkdir(parents=True)
    crosswalk.write_bytes(b'{"skills": []}\n')

    registry_uri = (
        f"repo://{registry_repo}@"
        "08e1fe212d58075bc00e2f8403c104a507857c05/registry/components.json"
    )
    bindings = {
        "schema": "ellmos.component-registry-bindings.v1",
        "sources": {
            "registry:skills-components": {
                "kind": "skill-registry",
                "uri": registry_uri,
                "record_collection": "components",
                "record_id_field": "id",
                "sha256": _sha256(registry.read_bytes()),
            },
            "crosswalk:skills": {
                "kind": "skill-crosswalk",
                "uri": "repo://manifests/skills.registry.crosswalk.v1.json",
                "record_collection": "skills",
                "record_id_field": "registry_component_id",
                "sha256": _sha256(crosswalk.read_bytes()),
            },
        },
    }
    bindings["content_hash"] = canonical_hash(bindings)
    bindings_path = recipe / "manifests" / "component.registry.bindings.v1.json"
    _write_json(bindings_path, bindings)

    _git(recipe, "init", "--initial-branch=main")
    _git(recipe, "config", "user.name", "OCEAN Test")
    _git(recipe, "config", "user.email", "ocean-test@example.invalid")
    _git(recipe, "remote", "add", "origin", "https://example.invalid/recipe.git")
    _git(recipe, "add", ".")
    _git(recipe, "commit", "-m", "fixture recipe")
    commit = _git(recipe, "rev-parse", "HEAD")

    contract = {
        "schema": "ellmos.open-ocean-source-pins.v1",
        "id": "fixture-source-pins",
        "version": "1.0.0",
        "authority": {"kind": "integration-pin", "runtime_authority": False},
        "recipe": {
            "repository": "https://example.invalid/recipe.git",
            "commit": commit,
            "component_bindings": {
                "path": "manifests/component.registry.bindings.v1.json",
                "content_hash": bindings["content_hash"],
            },
            "skills_crosswalk": {
                "path": "manifests/skills.registry.crosswalk.v1.json",
                "sha256": _sha256(crosswalk.read_bytes()),
            },
        },
        "skills_registry": {
            "uri": registry_uri,
            "sha256": _sha256(registry.read_bytes()),
        },
    }
    contract["content_hash"] = canonical_hash(contract)
    contract_path = root / "source-pins.json"
    _write_json(contract_path, contract)
    return {
        "recipe": recipe,
        "registry": registry,
        "contract": contract,
        "contract_path": contract_path,
    }


def _rewrite_contract(fixture: dict[str, Path | dict]) -> None:
    contract = fixture["contract"]
    assert isinstance(contract, dict)
    contract["content_hash"] = canonical_hash(contract)
    path = fixture["contract_path"]
    assert isinstance(path, Path)
    _write_json(path, contract)


def test_exact_source_pins_return_a_portable_verification_receipt(tmp_path: Path):
    fixture = _fixture(tmp_path)
    recipe = fixture["recipe"]
    assert isinstance(recipe, Path)
    tracked = recipe / "manifests" / "skills.registry.crosswalk.v1.json"
    previous_time = tracked.stat()
    os.utime(tracked, ns=(previous_time.st_atime_ns, previous_time.st_mtime_ns - 10_000_000_000))
    index = recipe / ".git/index"
    index_snapshot = index.read_bytes()

    verification = verify_source_pins(
        fixture["contract_path"], recipe, fixture["registry"],
    )
    assert index.read_bytes() == index_snapshot
    receipt = verification.receipt

    contract = fixture["contract"]
    assert isinstance(contract, dict)
    assert receipt == {
        "status": "verified",
        "contract": str(fixture["contract_path"].resolve()),
        "content_hash": contract["content_hash"],
        "recipe": {
            "repository": "https://example.invalid/recipe.git",
            "commit": contract["recipe"]["commit"],
            "component_bindings_content_hash": contract["recipe"]["component_bindings"]["content_hash"],
            "skills_crosswalk_sha256": contract["recipe"]["skills_crosswalk"]["sha256"],
        },
        "skills_registry": {
            "uri": contract["skills_registry"]["uri"],
            "sha256": contract["skills_registry"]["sha256"],
        },
    }
    assert verification.skills_registry == {"components": []}


@pytest.mark.parametrize("difference", [None, "repository", "commit", "path"])
def test_skills_repository_rename_preserves_the_pinned_object_and_path(tmp_path: Path, difference):
    fixture = _fixture(tmp_path, registry_repo="ellmos-ai/skills")
    registry = fixture["contract"]["skills_registry"]
    old_repo, source = registry["uri"].split("@")
    commit, path = source.split("/", 1)
    assert old_repo == "repo://ellmos-ai/skills"
    repository = "open201miles/skills"
    if difference == "repository":
        repository = "open201miles/another-registry"
    elif difference == "commit":
        commit = "b" * 40
    elif difference == "path":
        path = "other/components.json"
    registry["uri"] = f"repo://{repository}@{commit}/{path}"
    _rewrite_contract(fixture)

    if difference is not None:
        with pytest.raises(SourcePinError, match="provider binding Skills Registry URI mismatch"):
            verify_source_pins(fixture["contract_path"], fixture["recipe"], fixture["registry"])
        return

    receipt = verify_source_pins(fixture["contract_path"], fixture["recipe"], fixture["registry"]).receipt
    assert receipt["status"] == "verified"
    assert receipt["skills_registry"] == registry

    fixture["registry"].write_bytes(b'{"components": [{"id": "changed"}]}\n')
    with pytest.raises(SourcePinError, match="Skills Registry SHA-256 mismatch"):
        verify_source_pins(fixture["contract_path"], fixture["recipe"], fixture["registry"])


def test_changed_skills_registry_fails_closed(tmp_path: Path):
    fixture = _fixture(tmp_path)
    registry = fixture["registry"]
    assert isinstance(registry, Path)
    registry.write_bytes(b'{"components": [{"id": "changed"}]}\n')

    with pytest.raises(SourcePinError, match="Skills Registry SHA-256 mismatch"):
        verify_source_pins(fixture["contract_path"], fixture["recipe"], registry)


def test_skills_registry_from_a_windows_checkout_matches_its_pin(tmp_path: Path):
    fixture = _fixture(tmp_path)
    registry = fixture["registry"]
    assert isinstance(registry, Path)
    registry.write_bytes(registry.read_bytes().replace(b"\n", b"\r\n"))

    verified = verify_source_pins(fixture["contract_path"], fixture["recipe"], registry)
    assert verified.receipt["skills_registry"]["sha256"] == fixture["contract"]["skills_registry"]["sha256"]
    report = repin_source_pins(fixture["contract_path"], fixture["recipe"], registry)
    assert report["status"] == "unchanged"


def test_marker_quickstart_names_the_pinned_sources(tmp_path: Path):
    """The public quickstart must keep matching the contract it tells people to use."""
    contract = _load_contract(REPO_ROOT / "architecture" / "marker.source-pins.v1.json")
    copy = tmp_path / "source-pins.json"
    copy.write_text(json.dumps(contract), encoding="utf-8")
    assert _load_contract(copy) == contract
    assert contract["recipe"]["repository"] == "https://github.com/open201miles/201miles-bundles"
    catalog_path = contract["recipe"]["modules_catalog"]["path"]
    assert catalog_path == "marker/modules.catalog.json"
    skills_commit = contract["skills_registry"]["uri"].split("@")[1].split("/")[0]
    for name in ("README.md", "README_de.md"):
        text = (REPO_ROOT / name).read_text(encoding="utf-8")
        for expected in (
            contract["recipe"]["commit"], skills_commit, f"--modules-catalog ../bundles/{catalog_path}",
            "architecture/marker.source-pins.v1.json",
        ):
            assert expected in text, f"{name} does not name {expected}"


@pytest.mark.parametrize(("origin", "matches"), [
    ("https://example.invalid:443/recipe/", True),
    ("ssh://git@EXAMPLE.INVALID:22/recipe.git", True),
    ("git@example.invalid:recipe", True),
    ("git://example.invalid:9418/recipe.git", True),
    ("https://example.invalid:8443/recipe", False),
    ("https://example.invalid/namespace/repo/../recipe", False),
])
def test_origin_verification_uses_the_canonical_repository_key(tmp_path: Path, origin, matches):
    fixture = _fixture(tmp_path)
    recipe = fixture["recipe"]
    _git(recipe, "remote", "set-url", "origin", origin)
    args = fixture["contract_path"], recipe, fixture["registry"]
    if matches:
        assert verify_source_pins(*args).receipt["status"] == "verified"
    else:
        with pytest.raises(SourcePinError, match="recipe origin mismatch"):
            verify_source_pins(*args)


def test_local_path_never_matches_the_public_recipe(tmp_path: Path):
    local_repo = tmp_path / "github.com" / "open201miles" / "201miles-bundles"
    expected = os.path.normcase(str(local_repo.resolve()))
    for origin in (str(local_repo), local_repo.as_uri()):
        assert source_pins._normalized_repository(origin) == expected
        assert not source_pins._is_public_recipe(origin)


@pytest.mark.parametrize("origin_form", ["absolute", "relative", "file"])
def test_custom_recipe_accepts_matching_local_origin(tmp_path: Path, origin_form: str):
    fixture = _fixture(tmp_path)
    recipe = fixture["recipe"]
    contract = fixture["contract"]
    local_repo = tmp_path / "local recipe.git"
    _git(tmp_path, "clone", "--bare", str(recipe), str(local_repo))
    origin = {
        "absolute": str(local_repo),
        "relative": "../local recipe.git",
        "file": local_repo.as_uri(),
    }[origin_form]
    _git(recipe, "remote", "set-url", "origin", origin)
    contract["recipe"]["repository"] = str(local_repo) if origin_form == "file" else local_repo.as_uri()
    _rewrite_contract(fixture)

    verification = verify_source_pins(fixture["contract_path"], recipe, fixture["registry"])
    assert verification.receipt["status"] == "verified"


def test_dirty_or_wrong_recipe_checkout_fails_closed(tmp_path: Path):
    fixture = _fixture(tmp_path)
    recipe = fixture["recipe"]
    assert isinstance(recipe, Path)
    (recipe / "uncommitted.txt").write_text("foreign\n", encoding="utf-8")

    with pytest.raises(SourcePinError, match="not clean"):
        verify_source_pins(fixture["contract_path"], recipe, fixture["registry"])

    (recipe / "uncommitted.txt").unlink()
    _git(recipe, "commit", "--allow-empty", "-m", "new head")
    with pytest.raises(SourcePinError, match="recipe commit mismatch"):
        verify_source_pins(fixture["contract_path"], recipe, fixture["registry"])


def test_provider_binding_pin_is_checked_independently(tmp_path: Path):
    fixture = _fixture(tmp_path)
    contract = fixture["contract"]
    assert isinstance(contract, dict)
    contract["recipe"]["component_bindings"]["content_hash"] = "0" * 64
    _rewrite_contract(fixture)

    with pytest.raises(SourcePinError, match="provider binding content_hash mismatch"):
        verify_source_pins(
            fixture["contract_path"],
            fixture["recipe"],
            fixture["registry"],
        )


def test_missing_recipe_path_is_a_controlled_source_pin_failure(tmp_path: Path):
    fixture = _fixture(tmp_path)
    contract = fixture["contract"]
    assert isinstance(contract, dict)
    contract["recipe"]["component_bindings"]["path"] = "manifests/missing.json"
    _rewrite_contract(fixture)

    with pytest.raises(SourcePinError, match="component_bindings path is unavailable"):
        verify_source_pins(
            fixture["contract_path"],
            fixture["recipe"],
            fixture["registry"],
        )

def _advance_fixture(fixture: dict[str, Path | dict]) -> str:
    """Move the recipe one commit forward with a new registry, like a real re-pin trigger."""
    recipe = fixture["recipe"]
    registry = fixture["registry"]
    assert isinstance(recipe, Path) and isinstance(registry, Path)
    registry.write_bytes(b'{"components": [{"id": "skill:new"}]}\n')
    bindings_path = recipe / "manifests" / "component.registry.bindings.v1.json"
    bindings = json.loads(bindings_path.read_text(encoding="utf-8"))
    source = bindings["sources"]["registry:skills-components"]
    source["uri"] = "repo://open201miles/skills@" + "1" * 40 + "/registry/components.json"
    source["sha256"] = _sha256(registry.read_bytes())
    bindings.pop("content_hash", None)
    bindings["content_hash"] = canonical_hash(bindings)
    _write_json(bindings_path, bindings)
    _git(recipe, "add", ".")
    _git(recipe, "commit", "-m", "fixture recipe: registry moved")
    return _git(recipe, "rev-parse", "HEAD")


def test_repin_is_check_only_by_default_and_reports_the_move(tmp_path: Path):
    fixture = _fixture(tmp_path)
    new_commit = _advance_fixture(fixture)
    contract_path = fixture["contract_path"]
    assert isinstance(contract_path, Path)
    before = contract_path.read_bytes()

    report = repin_source_pins(contract_path, fixture["recipe"], fixture["registry"])

    assert report["status"] == "would-update"
    assert report["written"] is False
    assert report["current"]["recipe_commit"] == new_commit
    assert report["current"]["skills_registry"]["uri"].endswith("@" + "1" * 40 + "/registry/components.json")
    assert contract_path.read_bytes() == before
    with pytest.raises(SourcePinError, match="recipe commit mismatch"):
        verify_source_pins(contract_path, fixture["recipe"], fixture["registry"])


def test_repin_write_rewrites_the_contract_and_the_gate_accepts_it(tmp_path: Path):
    fixture = _fixture(tmp_path)
    new_commit = _advance_fixture(fixture)
    contract_path = fixture["contract_path"]
    assert isinstance(contract_path, Path)

    report = repin_source_pins(contract_path, fixture["recipe"], fixture["registry"], write=True)

    assert report["status"] == "updated" and report["written"] is True
    contract = json.loads(contract_path.read_text(encoding="utf-8"))
    assert contract["recipe"]["commit"] == new_commit
    assert contract["content_hash"] == canonical_hash(contract)
    assert contract["skills_registry"]["sha256"] == _sha256(fixture["registry"].read_bytes())
    verification = verify_source_pins(contract_path, fixture["recipe"], fixture["registry"])
    assert verification.receipt["status"] == "verified"
    again = repin_source_pins(contract_path, fixture["recipe"], fixture["registry"])
    assert again["status"] == "unchanged"


@pytest.mark.parametrize("public", [False, True])
def test_repin_reads_catalog_from_the_new_recipe_commit(tmp_path: Path, monkeypatch, public):
    fixture = _fixture(tmp_path)
    recipe = fixture["recipe"]
    contract = fixture["contract"]
    path = fixture["contract_path"]
    if public:
        repository = "https://github.com/open201miles/201miles-bundles"
        _git(recipe, "remote", "set-url", "origin", repository)
        contract["recipe"]["repository"] = repository
        monkeypatch.setattr(source_pins, "MARKER_SOURCE_PINS", path)
    catalog = recipe / "marker" / "modules.catalog.json"
    catalog.parent.mkdir()
    original = b'{"modules": []}\n'
    catalog.write_bytes(original)
    _git(recipe, "add", ".")
    _git(recipe, "commit", "-m", "add catalog")
    contract["recipe"]["commit"] = _git(recipe, "rev-parse", "HEAD")
    contract["recipe"]["modules_catalog"] = {
        "path": "marker/modules.catalog.json", "sha256": _sha256(original),
    }
    _rewrite_contract(fixture)

    updated = b'{"modules": [{"id": "new-module"}]}\n\n'
    catalog.write_bytes(updated)
    new_commit = _advance_fixture(fixture)
    # A clean status can hide working-tree edits. Re-pin must hash the commit blob.
    _git(recipe, "update-index", "--skip-worktree", "marker/modules.catalog.json")
    catalog.write_bytes(b'{"modules": [{"id": "working-tree-only"}]}\n')
    expected = {"path": "marker/modules.catalog.json", "sha256": _sha256(updated)}
    report = repin_source_pins(path, recipe, fixture["registry"], write=True)

    assert report["previous"]["modules_catalog"]["sha256"] == _sha256(original)
    assert report["current"]["recipe_commit"] == new_commit
    assert report["current"]["modules_catalog"] == expected
    assert _load_contract(path)["recipe"]["modules_catalog"] == expected
    verification = verify_source_pins(
        path, recipe, fixture["registry"], catalog_bytes=updated.replace(b"\n", b"\r\n"),
    )
    assert verification.receipt["recipe"]["modules_catalog"] == expected


def test_repin_refuses_a_dirty_recipe_and_registry_bytes_that_disagree_with_the_binding(tmp_path: Path):
    fixture = _fixture(tmp_path)
    recipe = fixture["recipe"]
    registry = fixture["registry"]
    assert isinstance(recipe, Path) and isinstance(registry, Path)
    (recipe / "manifests" / "scratch.json").write_text("{}\n", encoding="utf-8")
    with pytest.raises(SourcePinError, match="not clean"):
        repin_source_pins(fixture["contract_path"], recipe, registry)
    (recipe / "manifests" / "scratch.json").unlink()

    registry.write_bytes(b'{"components": ["drift"]}\n')
    with pytest.raises(SourcePinError, match="differ from the provider binding pin"):
        repin_source_pins(fixture["contract_path"], recipe, registry)


@pytest.mark.parametrize("value", ["https://./a/b", "https://../a/b", "https://github.com../open201miles/201miles-bundles", "git@github.com..:open201miles/201miles-bundles"])
def test_malformed_dot_hosts_are_rejected(value):
    assert source_pins._normalized_repository(value) is None
