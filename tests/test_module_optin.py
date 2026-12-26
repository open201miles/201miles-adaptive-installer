"""The operator opts in for a single verified workspace launch, including update restarts."""

import hashlib
import json
import shutil
from pathlib import Path

import pytest

import test_mile201_update as updates
import test_module_cli as modules
import test_ocean_mile201_runtime as adapter
from tools import ocean_lifecycle as lifecycle, source_pins
from tools.runtime_supervisor import _child_environment


fixture = modules.fixture
runtime = adapter.runtime
installed = updates.installed
KEY = "MILE201_MODULE_INSTALLER_CONFIG"


@pytest.fixture
def opt_in(fixture, monkeypatch, tmp_path):
    recipe = fixture["recipe"]
    marker = recipe / "marker"
    marker.mkdir()
    for field, name in (("catalog", "modules.catalog.json"), ("system", "system.v1.json"),
                        ("bindings", "component-bindings.json")):
        shutil.copyfile(fixture[field], marker / name)
    modules._git(recipe, "add", "marker")
    modules._git(recipe, "commit", "--no-gpg-sign", "-m", "synthetic marker")
    contract = json.loads(fixture["source_pins"].read_text(encoding="utf-8"))
    contract["recipe"]["commit"] = modules._git(recipe, "rev-parse", "HEAD")
    contract["recipe"]["component_bindings"]["path"] = "marker/component-bindings.json"
    contract["recipe"]["modules_catalog"] = {
        "path": "marker/modules.catalog.json", "sha256": hashlib.sha256(fixture["catalog"].read_bytes()).hexdigest(),
    }
    contract["content_hash"] = modules.canonical_hash(contract)
    fixture["source_pins"].write_text(json.dumps(contract), encoding="utf-8")
    monkeypatch.setattr(source_pins, "MARKER_SOURCE_PINS", fixture["source_pins"])
    config = tmp_path / "module installer.json"
    config.write_text(json.dumps({"installer": str(modules.REPO_ROOT / "ocean.py"),
                                  "bundles_root": str(recipe), "skills_registry": str(fixture["skills_registry"])}),
                      encoding="utf-8")
    monkeypatch.setenv(KEY, str(config))
    return config


def test_workspace_launch_rechecks_sources_and_preserves_isolation(runtime, opt_in, monkeypatch):
    monkeypatch.setattr(lifecycle, "_validate_mile201_dependencies", lambda *_args: None)
    monkeypatch.setenv("MILE201_AUTH_TOKEN", "unrelated")
    launch = adapter.build_spec(runtime)
    assert launch["inherit_env"] is False
    assert _child_environment(launch)[KEY] == str(opt_in.resolve())
    assert "MILE201_AUTH_TOKEN" not in _child_environment(launch)
    config = json.loads(opt_in.read_text(encoding="utf-8"))
    Path(config["skills_registry"]).write_text("{}", encoding="utf-8")
    with pytest.warns(UserWarning, match=KEY):
        assert KEY not in _child_environment(adapter.build_spec(runtime))
    monkeypatch.delenv(KEY)
    assert KEY not in _child_environment(adapter.build_spec(runtime))


def test_invalid_or_foreign_configuration_stays_disabled(opt_in, monkeypatch):
    for value in (opt_in.name, str(opt_in.with_suffix(".missing"))):
        monkeypatch.setenv(KEY, value)
        with pytest.warns(UserWarning, match=KEY):
            assert lifecycle._module_installer_env() == {}
    other = opt_in.parent / "ocean.py"
    other.touch()
    data = json.loads(opt_in.read_text(encoding="utf-8"))
    opt_in.write_text(json.dumps({**data, "installer": str(other)}), encoding="utf-8")
    monkeypatch.setenv(KEY, str(opt_in))
    with pytest.warns(UserWarning, match=KEY):
        assert lifecycle._module_installer_env() == {}


@pytest.mark.parametrize("enabled", [False, True])
def test_update_rebuilds_explicit_environment(installed, opt_in, monkeypatch, enabled):
    workspace, _ = installed
    if not enabled:
        monkeypatch.delenv(KEY)
    fake_start = lifecycle._start_runtime_locked
    launches = []

    def observe(provider, components, root, manifest, **options):
        spec = lifecycle._runtime_spec_for_provider(provider, components, root, manifest, options["host"], options["port"])
        launches.append(_child_environment(spec).get(KEY))
        return fake_start(provider, components, root, manifest, **options)

    # The update fixture uses a manifest-only provider without a Python interpreter.
    monkeypatch.setattr(lifecycle, "_mile201_source_runtime_spec", lambda *a, **kw: {"inherit_env": False, "env": {}})
    monkeypatch.setattr(lifecycle, "_start_runtime_locked", observe)
    assert updates._update(workspace)["status"] == "updated"
    assert launches == [str(opt_in.resolve()) if enabled else None]

def test_workspace_bound_installer_config_is_not_shared(runtime, opt_in, monkeypatch):
    monkeypatch.setattr(lifecycle, "_validate_mile201_dependencies", lambda *_args: None)
    data = json.loads(opt_in.read_text(encoding="utf-8"))
    data["workspace"] = str(runtime[0])
    opt_in.write_text(json.dumps(data), encoding="utf-8")
    assert _child_environment(adapter.build_spec(runtime))[KEY] == str(opt_in.resolve())
    data["workspace"] = str(runtime[0].parent)
    opt_in.write_text(json.dumps(data), encoding="utf-8")
    assert KEY not in _child_environment(adapter.build_spec(runtime))
