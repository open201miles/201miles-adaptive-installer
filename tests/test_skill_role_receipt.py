"""A declaration is not an installation. Exercise the real activation adapter."""
from __future__ import annotations

import hashlib
import json
import subprocess
from types import SimpleNamespace

import pytest

from tools.host_adapters import ClaudeCodeHostAdapter
from tools.ocean_dev import activate_skills
from tools.skill_role_receipt import REPO, bind_skill_roles

HEADER = """---
name: sample
type: protocol
category: general
visibility: public
status: active
roles:
  - id: reviewer
    label: Prüfen
    request: Read the instructions.
    prompt: skills/general/sample/SKILL.en.md
    modes: [Review]
    providers: [testprovider]
---
Skill description.
"""


def _git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], text=True, stderr=subprocess.PIPE).strip()


def _fixture(tmp_path, header=HEADER):
    workspace = tmp_path / "workspace"
    repo = tmp_path / "repo"
    skill = repo / "skills/general/sample"
    skill.mkdir(parents=True)
    (skill / "SKILL.md").write_bytes(header.encode())
    (skill / "SKILL.en.md").write_bytes(b"Inspect the sample.\n")
    _git(repo, "init", "-q")
    _git(repo, "remote", "add", "origin", REPO + ".git")
    _git(repo, "add", ".")
    _git(repo, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid", "commit", "-qm", "Fixture")
    revision = _git(repo, "rev-parse", "HEAD")
    component = SimpleNamespace(ref="skill:sample", kind="skill", status="resolved", detail={
        "registry_id": "protocol:general:sample", "path": "skills/general/sample/SKILL.md",
        "category": "general", "status": "active",
    })
    adapter = ClaudeCodeHostAdapter(workspace / "skills")
    actions = activate_skills([component], adapter, repo, apply=True)
    assert actions[0]["action"] == "activated"
    pins = {"status": "verified", "skills_registry": {
        "uri": f"repo://open201miles/skills@{revision}/registry/components.json",
    }}
    return component, actions, repo, workspace, pins


def test_proof_is_a_projection_of_installed_committed_sources_only(tmp_path):
    component, actions, repo, workspace, pins = _fixture(tmp_path)
    journal = json.dumps(actions)
    bind_skill_roles([component], actions, repo, workspace / "skills", workspace, pins)
    proof = component.detail["role_binding"]
    assert proof["sha256"] == hashlib.sha256(HEADER.encode()).hexdigest()
    assert proof["commit"] == _git(repo, "rev-parse", "HEAD")
    assert proof["component_id"] == "protocol:general:sample"
    role, = proof["roles"]
    assert role["label"] == "Prüfen" and role["modes"] == ["Review"] and role["providers"] == ["testprovider"]
    assert role["prompt_sha256"] == hashlib.sha256(b"Inspect the sample.\n").hexdigest()
    assert str(tmp_path) not in json.dumps(proof) and json.dumps(actions) == journal
    assert "starter" not in role and "prompt_text" not in role


@pytest.mark.parametrize("old,new", [
    ("visibility: public", "visibility: private"), ("status: active", "status: old"),
    ("name: sample", "name: different"), ("label: Prüfen", "label: Other\n    label: Prüfen"),
    ("modes: [Review]", "modes: [Review, Review]"), ("modes: [Review]", "modes: &meta [Review]"),
    ("skills/general/sample/SKILL.en.md", "skills/general/sample/../sample/SKILL.en.md"),
    ("skills/general/sample/SKILL.en.md", "skills/general/other/SKILL.en.md"),
    ("skills/general/sample/SKILL.en.md", "skills/general/sample/hidden.md"),
    ("request: Read the instructions.", "starter: ../run.sh"),
])
def test_bad_role_declarations_never_gain_a_proof(tmp_path, old, new):
    component, actions, repo, workspace, pins = _fixture(tmp_path, HEADER.replace(old, new))
    bind_skill_roles([component], actions, repo, workspace / "skills", workspace, pins)
    assert "role_binding" not in component.detail
    assert component.detail["role_binding_status"] == "unavailable"


@pytest.mark.parametrize("change", ["header", "prompt", "origin", "ref", "pins", "dry-run", "catalog", "not-activated"])
def test_failed_or_unverified_activations_have_no_roles(tmp_path, change):
    component, actions, repo, workspace, pins = _fixture(tmp_path)
    if change in {"header", "prompt"}:
        file = "SKILL.md" if change == "header" else "SKILL.en.md"
        (workspace / "skills/sample" / file).write_text("Local edit", encoding="utf-8")
    elif change == "origin":
        _git(repo, "remote", "set-url", "origin", "https://example.invalid/skills")
    elif change == "ref":
        pins["skills_registry"]["uri"] = "repo://open201miles/skills@" + "0" * 40 + "/registry/components.json"
    elif change == "catalog":
        component.detail["registry_id"] = "protocol:general:other"
    elif change == "pins":
        pins["status"] = "unknown"
    elif change == "dry-run":
        actions[0]["action"] = "planned"
    else:
        actions.clear()
    bind_skill_roles([component], actions, repo, workspace / "skills", workspace, pins)
    assert "role_binding" not in component.detail
