"""Exercise the actual recipe resolver, source-pin checks, role publisher and lifecycle boundary."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from tools import ocean_lifecycle as lifecycle
from tools.resolve_bundles import canonical_hash
from tools.skill_role_receipt import FILES, PING, PROFILE, REPO, ROOT, pingpong_revision
from test_source_pins import _fixture, _git, _rewrite_contract, _sha256, _write_json


def _json_pin(path: Path) -> str:
    # Source pins refer to LF-normalized JSON even when the checkout uses CRLF.
    return _sha256(path.read_bytes().replace(b"\r\n", b"\n"))


def _recipe(root: Path, checkout: Path | None = None, *, profile=PROFILE, default="server", crlf=False) -> dict:
    fixture = _fixture(root)
    recipe = fixture["recipe"]
    registry = fixture["registry"]
    if checkout:
        registry = checkout / "registry/components.json"
    else:
        checkout = registry.parent.parent
        _write_json(registry, {"components": [{"name": "pingpong", "id": "protocol:infrastructure:pingpong",
                                             "status": "active", "category": "infrastructure",
                                             "path": ROOT + FILES[0]}]})
        skill = checkout / ROOT
        skill.mkdir(parents=True)
        (skill / FILES[0]).write_text(f"""---
name: pingpong
type: protocol
category: infrastructure
visibility: public
status: active
roles:
  - id: pingpong
    label: PingPong
    request: Read the instructions.
    prompt: {ROOT}{FILES[1]}
    modes: [Read]
    providers: [test]
---
Example
""", encoding="utf-8")
        (skill / FILES[1]).write_bytes(b"Read the instructions.\n")
        (skill / "tool.py").write_bytes(b"raise AssertionError")
        _git(checkout, "init")
        _git(checkout, "remote", "add", "origin", REPO)
        _git(checkout, "add", ".")
        _git(checkout, "-c", "user.name=Test", "-c", "user.email=test@example.invalid", "commit", "-m", "Skill")
    revision = _git(checkout, "rev-parse", "HEAD")
    pin = dict(uri=f"repo://open201miles/skills@{revision}/registry/components.json",
               sha256=_json_pin(registry))
    contract = fixture["contract"]
    contract["skills_registry"] = pin
    binding = contract["recipe"]["component_bindings"]
    path = recipe / binding["path"]
    data = json.loads(path.read_text(encoding="utf-8"))
    data["sources"]["registry:skills-components"].update(pin)
    binding["content_hash"] = data["content_hash"] = canonical_hash(data)
    _write_json(path, data)
    bundle = {"id": "marker", "components": [{"type": "skill", "ref": {"ref": PING}, "requirement": "optional"}],
              "default_profile": default, "profiles": {"server": {"exclude": [PING]}, PROFILE: {"exclude": []}}}
    bundle["content_hash"] = canonical_hash(bundle)
    _write_json(recipe / "manifests/bundles/marker/bundle.v1.json", bundle)
    system = recipe / "system.json"
    ref = {"ref": "marker", "content_hash": bundle["content_hash"]}
    if profile:
        ref["profile"] = profile
    _write_json(system, {"schema": "ellmos.system.v1", "authority": {"runtime_authority": False}, "id": "marker",
                         "bundle_refs": [ref]})
    catalog = recipe / "catalog.json"
    _write_json(catalog, {"modules": []})
    if crlf:
        catalog.write_bytes(catalog.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    contract["recipe"]["modules_catalog"] = {"path": "catalog.json", "sha256": _json_pin(catalog)}
    _git(recipe, "add", ".")
    _git(recipe, "commit", "-m", "Role fixture")
    contract["recipe"]["commit"] = _git(recipe, "rev-parse", "HEAD")
    _rewrite_contract(fixture)
    return dict(bundles_root=recipe, skills_registry=registry, system_manifest=system, modules_catalog=catalog,
                source_pins=fixture["contract_path"], component_bindings=None, workspace=root / "target")


@pytest.mark.parametrize("crlf", [False, True])
def test_role_profile_installs_only_instructions(tmp_path, crlf):
    options = _recipe(tmp_path, crlf=crlf)
    ws = options["workspace"]
    preview = lifecycle.run_transaction(**options, apply=False)
    assert pingpong_revision(preview) and not ws.exists()
    tx = lifecycle.run_transaction(**options, apply=True, update_guard=tmp_path / ".checkout-pending")
    assert pingpong_revision(tx, ws) == pingpong_revision(preview)
    folder = ws / "skills/pingpong"
    assert {p.name for p in folder.iterdir()} == set(FILES)
    (folder / "notes").write_bytes(b"keep")
    with pytest.raises(lifecycle.LifecycleError, match="pingpong"):
        lifecycle.run_transaction(**options, apply=True)
    assert (folder / "notes").read_bytes() == b"keep"


@pytest.mark.parametrize("profile", [None, PROFILE])
def test_role_cannot_be_a_default(tmp_path, profile):
    options = _recipe(tmp_path, profile=profile, default=PROFILE)
    with pytest.raises(lifecycle.LifecycleError, match="roles-pingpong"):
        lifecycle.run_transaction(**options, apply=True)
    assert not options["workspace"].exists()


def test_missing_yaml_is_an_install_error(tmp_path, monkeypatch):
    import sys
    from types import SimpleNamespace
    from tools.skill_role_receipt import prepare_pingpong

    options = _recipe(tmp_path)
    tx = lifecycle.run_transaction(**options, apply=False)
    monkeypatch.setitem(sys.modules, "yaml", None)
    with pytest.raises(ValueError, match="PyYAML"):
        prepare_pingpong(SimpleNamespace(**tx["components"][0]),
                         options["skills_registry"].parent.parent, tx["source_pins"])


def test_dirty_source_never_installs_a_role(tmp_path):
    options = _recipe(tmp_path)
    (options["skills_registry"].parent.parent / ROOT / FILES[1]).write_text("changed", encoding="utf-8")
    with pytest.raises(lifecycle.LifecycleError, match="pingpong"):
        lifecycle.run_transaction(**options, apply=True)
    assert not options["workspace"].exists()


def test_registry_without_checkout_never_installs_a_role(tmp_path):
    options = _recipe(tmp_path)
    registry = tmp_path / "copy.json"
    registry.write_bytes(options["skills_registry"].read_bytes())
    with pytest.raises(lifecycle.LifecycleError, match="pingpong"):
        lifecycle.run_transaction(**{**options, "skills_registry": registry}, apply=True)
    assert not options["workspace"].exists()


def _installed_role_plan(tmp_path):
    options = _recipe(tmp_path)
    ws = options["workspace"]
    tx = lifecycle.run_transaction(**options, apply=True, update_guard=tmp_path / ".checkout-pending")
    tx["components"].append({
        "kind": "module", "ref": "module:demo", "status": "resolved", "requirement": "required",
        "detail": {"catalog_id": "demo", "local_path": str(ws / "modules" / "demo"),
                   "package": "demo", "provides": ["runtime.host"], "entrypoints": {"service": "demo serve"}},
    })
    return ws, lifecycle.lifecycle_plan(tx)


def test_lifecycle_identifies_the_selected_template_profile(tmp_path):
    _, plan = _installed_role_plan(tmp_path)
    assert plan["composition"] == plan["transaction"]["composition"]
    assert plan["composition"]["skill_profile"] == PROFILE


@pytest.mark.parametrize("old_summary", [True, False])
def test_document_actual_role_install_and_preserve_managed_file_on_mismatch(tmp_path, old_summary):
    from tools import workspace_docs as docs

    ws, plan = _installed_role_plan(tmp_path)
    if old_summary:
        plan["composition"].pop("skill_profile", None)
    receipt = {"schema": "ellmos.open-ocean-install-state.v1", "plan": plan}
    path = ws / "ocean.install.json"
    _write_json(path, receipt)
    result = docs.refresh(ws, write=True)
    assert (result["state"], result["modules"], result["skill_templates"]) == ("created", 1, 1)
    target = ws / docs.DOCUMENT
    guide = target.read_text(encoding="utf-8")
    assert "skill:pingpong:pingpong" in guide and "Read the instructions" not in guide
    assert str(tmp_path) not in guide and "tool.py" not in guide
    assert all(f"(skills/pingpong/{name})" in guide for name in FILES)
    assert docs.refresh(ws, write=True)["state"] == "current"
    for field, value in (("id", "other"), ("skill_profile", "unknown"), ("extra", True)):
        previous = plan["transaction"]["composition"].copy()
        plan["transaction"]["composition"][field] = value
        _write_json(path, receipt)
        with pytest.raises(ValueError):
            docs.refresh(ws, write=True)
        plan["transaction"]["composition"] = previous
    _write_json(path, receipt)
    (ws / "skills/pingpong/SKILL.en.md").write_bytes(b"edited")
    with pytest.raises(ValueError):
        docs.refresh(ws, write=True)
    assert target.read_text(encoding="utf-8") == guide


@pytest.mark.parametrize("damage", ["profile", "name", "destination", "activation_only", "duplicate", "missing_detail"])
def test_damaged_activation_preserves_previous_guide(tmp_path, damage):
    from tools import workspace_docs as docs

    ws, plan = _installed_role_plan(tmp_path)
    receipt = {"schema": "ellmos.open-ocean-install-state.v1", "plan": plan}
    path = ws / "ocean.install.json"
    _write_json(path, receipt)
    assert docs.refresh(ws, write=True)["skill_templates"] == 1
    target = ws / docs.DOCUMENT
    guide = target.read_bytes()
    tx = plan["transaction"]
    action, = tx["activate"]
    if damage in {"profile", "activation_only"}:
        del plan["composition"]["skill_profile"]
        del tx["composition"]["skill_profile"]
        if damage == "activation_only":
            tx["components"] = [c for c in tx["components"] if c["ref"] != PING]
    elif damage == "name":
        action["skill_name"] = "other"
    elif damage == "missing_detail":
        del action["detail"]
    elif damage == "destination":
        action["detail"]["dest"] = str(ws / "skills/elsewhere")
    else:
        tx["activate"].append(action.copy())
    _write_json(path, receipt)
    with pytest.raises(ValueError):
        docs.refresh(ws, write=True)
    assert target.read_bytes() == guide
    with pytest.raises(ValueError):
        pingpong_revision(tx, ws)
    with pytest.raises(ValueError):
        pingpong_revision(tx)


def test_docs_keep_ignoring_unrelated_skills(tmp_path):
    from tools import workspace_docs as docs

    ws, plan = _installed_role_plan(tmp_path)
    tx = plan["transaction"]
    del plan["composition"]["skill_profile"]
    del tx["composition"]["skill_profile"]
    tx["components"] = [c for c in tx["components"] if c["ref"] != PING]
    tx["components"].append({"kind": "skill", "ref": "skill:other"})
    tx["activate"] = [{"ref": "skill:other", "skill_name": "other"}]
    _write_json(ws / "ocean.install.json", {"schema": "ellmos.open-ocean-install-state.v1", "plan": plan})
    result = docs.refresh(ws, write=True)
    assert result["state"] == "created" and "skill_templates" not in result
    assert "skill:pingpong" not in (ws / docs.DOCUMENT).read_text(encoding="utf-8")


@pytest.mark.parametrize("interference", ["interrupted", "empty", "manual"])
def test_failed_role_publication_preserves_neighbors_and_allows_clean_retry(tmp_path, monkeypatch, interference):
    from types import SimpleNamespace
    from tools.skill_role_receipt import prepare_pingpong, publish_pingpong

    options = _recipe(tmp_path)
    tx = lifecycle.run_transaction(**options, apply=False)
    component = SimpleNamespace(**tx["components"][0])
    prepared = prepare_pingpong(component, options["skills_registry"].parent.parent, tx["source_pins"])
    ws = options["workspace"]
    dest = ws / "skills/pingpong"
    original = Path.open
    observed = []

    def interrupt(path, *args, **kwargs):
        if path.name == FILES[1] and args == ("xb",):
            observed.append(dest.exists())
            if interference == "interrupted":
                raise OSError("test interrupted role publication")
            dest.mkdir()
            if interference == "manual":
                (dest / FILES[0]).write_bytes(b"edited")
        return original(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", interrupt)
        with pytest.raises(OSError):
            publish_pingpong(component, prepared, ws)
    assert observed == [False]
    assert "role_binding" not in component.detail
    if interference == "interrupted":
        assert not list(dest.parent.iterdir())
        tx = lifecycle.run_transaction(**options, apply=True)
        assert pingpong_revision(tx, ws)
    else:
        entries = {item.name: item.read_bytes() for item in dest.iterdir()}
        assert entries == ({"SKILL.md": b"edited"} if interference == "manual" else {})
        with pytest.raises(lifecycle.LifecycleError, match="pingpong"):
            lifecycle.run_transaction(**options, apply=True)
        assert entries == {item.name: item.read_bytes() for item in dest.iterdir()}
