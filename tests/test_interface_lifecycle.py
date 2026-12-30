"""Contract and lifecycle of optional module interfaces."""

import json
from copy import deepcopy

import pytest

from tools.agent_library import discover_module_interface_slots
from tools.persona_routing import (
    ModuleDeliveryCatalog,
    project_module_library_and_routines,
    resolve_role_execution_target,
    validate_module_delivery_manifest,
    validate_persona_routing_manifest,
)

KEY = "connectors:private_inbox"
FALLBACK = {"backend": "ollama", "model": "second"}


def manifest(version="1.2.2", **changes):
    return {
        "id": "connectors",
        "version": version,
        "interface_slots": [{
            "id": "private_inbox",
            "label": "Private inbox",
            "surface": "connector",
            "default_integrated_roles": [],
            "allow_unassigned": True,
            "supports_fallbacks": False,
            **changes,
        }],
    }


def discover(tmp_path, source):
    directory = tmp_path / "connectors"
    directory.mkdir()
    (directory / "ellmos-module.v2.json").write_text(json.dumps(source), encoding="utf-8")
    return [s for s in discover_module_interface_slots(tmp_path) if s.get("module_id") == "connectors"]


def offer(catalog):
    return project_module_library_and_routines(catalog)["interface_slots"][0]


def selected(source=None):
    catalog = ModuleDeliveryCatalog()
    catalog.install_or_update_module(source or manifest())
    catalog.occupy_interface_slot(KEY, backend="ollama", model="first")
    return catalog


def route(slot, catalog=None):
    return resolve_role_execution_target(
        "ticket-master", living_agents=[], active_interface_slot=slot, catalog=catalog,
    )


def test_declared_no_fallback_is_enforced_without_existing_selection_loss():
    catalog = selected()
    previous = deepcopy(catalog.interface_slots)
    with pytest.raises(ValueError):
        catalog.occupy_interface_slot(KEY, backend="api", model="other", model_fallbacks=[FALLBACK])
    assert catalog.interface_slots == previous
    assert route({**offer(catalog), "model_fallbacks": [FALLBACK]}, catalog)["model_fallbacks"] == []


def test_explicit_empty_roles_are_not_default_roles(tmp_path):
    source = manifest()
    catalog = selected(source)
    assert discover(tmp_path, source)[0]["default_integrated_roles"] == []
    assert offer(catalog)["default_integrated_roles"] == []
    assert not route(offer(catalog), catalog)["integrated_in_interface"]


def test_identical_reinstall_preserves_choice_and_does_not_alias_mutable_values():
    source = manifest(supports_fallbacks=True, default_integrated_roles=["ticket-master"])
    catalog = selected(source)
    extra = [FALLBACK.copy()]
    catalog.occupy_interface_slot(KEY, backend="ollama", model="first", model_fallbacks=extra)
    catalog.install_or_update_module(deepcopy(source))
    source["interface_slots"][0]["default_integrated_roles"].clear()
    extra[0]["model"] = "changed"
    displayed = offer(catalog)
    assert displayed["occupied"] and displayed["origin_version"] == "1.2.2"
    assert displayed["model_fallbacks"] == [FALLBACK]
    displayed["model_fallbacks"][0]["model"] = "different"
    assert offer(catalog)["model_fallbacks"] == [FALLBACK]
    assert route(offer(catalog), catalog)["integrated_in_interface"]


@pytest.mark.parametrize("changes", [
    {"version": "1.2.3"}, {"label": "New"}, {"surface": "chat"},
    {"supports_fallbacks": False}, {"default_integrated_roles": ["ticket-master"]},
])
def test_changed_contract_pauses_until_a_new_choice(changes):
    catalog = selected(manifest(supports_fallbacks=True))
    old = catalog.occupy_interface_slot(KEY, backend="ollama", model="first", model_fallbacks=[FALLBACK])
    new = manifest(**{"supports_fallbacks": True, **changes})
    catalog.install_or_update_module(new)
    catalog.install_or_update_module(deepcopy(new))
    current = offer(catalog)
    assert not current["occupied"] and not current["model"] and not current["model_fallbacks"]
    assert current["requires_confirmation"] and "bestätigen" in current["status_badge"]
    assert route(current, catalog)["active"] is False
    assert route(old)["active"] is False
    previous = catalog.paused_interface_assignments[KEY]
    assert previous["model"] == "first" and previous["model_fallbacks"] == [FALLBACK]
    assert previous["origin_version"] == "1.2.2"
    assert route(previous, catalog)["active"] is False
    catalog.occupy_interface_slot(KEY, backend="ollama", model="confirmed")
    assert route(offer(catalog), catalog)["model"] == "confirmed"
    assert KEY not in catalog.paused_interface_assignments


@pytest.mark.parametrize("remove", ["omit", "empty", "uninstall"])
def test_removed_interface_disappears_without_forgetting_user_settings(remove):
    catalog = selected()
    unrelated = {**manifest(), "id": "another"}
    catalog.install_or_update_module(unrelated)
    if remove == "uninstall":
        assert catalog.uninstall_module("connectors")["removed_interface_slots"] == [KEY]
    else:
        source = {"id": "connectors", "version": "1.2.3"}
        if remove == "empty":
            source["interface_slots"] = []
        catalog.install_or_update_module(source)
    assert set(catalog.interface_slots) == {"another:private_inbox"}
    assert len(project_module_library_and_routines(catalog)["interface_slots"]) == 1
    assert catalog.paused_interface_assignments[KEY]["model"] == "first"
    with pytest.raises(KeyError):
        catalog.occupy_interface_slot(KEY, backend="api", model="premature")
    catalog.install_or_update_module(manifest())
    assert not catalog.interface_slots[KEY]["occupied"]
    assert route(catalog.interface_slots[KEY], catalog)["active"] is False
    catalog.unassign_interface_slot(KEY)
    assert KEY not in catalog.paused_interface_assignments


def test_unoccupied_update_and_removal_do_not_create_saved_settings():
    catalog = ModuleDeliveryCatalog()
    catalog.install_or_update_module(manifest(preoccupied_on_install=True))
    catalog.install_or_update_module(manifest("1.2.3"))
    assert not offer(catalog)["requires_confirmation"]
    catalog.install_or_update_module({"id": "connectors"})
    assert not catalog.paused_interface_assignments


def test_legacy_opt_out_and_role_list_are_respected(tmp_path):
    source = manifest()
    slot = source["interface_slots"][0]
    slot["supports_model_fallbacks"] = slot.pop("supports_fallbacks")
    slot["required_on_install"] = not slot.pop("allow_unassigned")
    slot["integrated_roles"] = slot.pop("default_integrated_roles")
    catalog = selected(source)
    assert not offer(catalog)["supports_fallbacks"]
    assert not discover(tmp_path, source)[0]["supports_fallbacks"]
    assert not route(offer(catalog), catalog)["integrated_in_interface"]


@pytest.mark.parametrize("bad", [
    {"supports_fallbacks": "false"}, {"allow_unassigned": 1}, {"preoccupied_on_install": "yes"},
    {"supports_model_fallbacks": True}, {"required_on_install": True},
    {"default_integrated_roles": "boss"}, {"integrated_roles": ["boss"]},
    {"default_integrated_roles": ["boss", "boss"]}, {"default_integrated_roles": [{}]},
    {"id": "bad:inbox"}, {"id": 14}, {"surface": []}, {"label": []},
])
def test_invalid_contract_is_never_projected_or_partly_applied(tmp_path, bad):
    source = manifest(**bad)
    assert not validate_persona_routing_manifest(source)["valid"]
    assert validate_module_delivery_manifest(source)
    assert not discover(tmp_path, source)
    catalog = selected()
    previous = deepcopy(catalog)
    with pytest.raises(ValueError):
        catalog.install_or_update_module(source)
    assert catalog == previous


@pytest.mark.parametrize("event", ["update", "clear", "change", "again", "remove", "return"])
def test_stale_card_cannot_route_even_to_a_pinned_agent(event):
    catalog = selected()
    old = offer(catalog)
    before = catalog.interface_slots[KEY]
    if event == "update":
        catalog.install_or_update_module(manifest("1.2.3"))
    elif event == "clear":
        catalog.unassign_interface_slot(KEY)
    elif event in ("remove", "return"):
        catalog.uninstall_module("connectors")
        if event == "return":
            catalog.install_or_update_module(manifest())
            catalog.occupy_interface_slot(KEY, backend="ollama", model="first")
    else:
        catalog.occupy_interface_slot(KEY, backend="ollama", model="new" if event == "change" else "first")
    assert route(old).get("active") is False
    assert route(before).get("active") is False
    for snapshot in (before, old):
        reply = resolve_role_execution_target(
            "ticket-master",
            living_agents=[{"id": "pinned", "role_id": "ticket-master", "model": "other"}],
            active_interface_slot=snapshot, catalog=catalog,
        )
        assert reply["active"] is False
        assert "model" not in reply


def test_card_requires_its_live_catalog_and_cannot_override_the_actual_selection():
    catalog = selected()
    displayed = offer(catalog)
    assert route(displayed)["active"] is False
    assert route(displayed, selected())["active"] is False
    assert route({**displayed, "assignment_id": ""}, catalog)["active"] is False
    assert route({**displayed, "enabled": False}, catalog)["active"] is False
    modified = {**displayed, "model": "unconfirmed", "default_integrated_roles": ["ticket-master"]}
    reply = route(modified, catalog)
    assert reply["model"] == "first"
    assert not reply["integrated_in_interface"]
    pinned = resolve_role_execution_target(
        "ticket-master",
        living_agents=[{"id": "pinned", "role_id": "ticket-master", "model": "second", "model_fallbacks": [FALLBACK]}],
        active_interface_slot=displayed,
        catalog=catalog,
    )
    assert pinned["agent_id"] == "pinned"
    assert not pinned["model_fallbacks"]
    catalog.install_or_update_module(manifest())
    assert route(displayed, catalog)["model"] == "first"
