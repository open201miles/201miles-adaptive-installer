# SPDX-License-Identifier: MIT
"""Read the pinned MSIX server composition from Git objects for both review and staging."""
from __future__ import annotations

import json
import os
import re
import subprocess
from hashlib import sha256

from tools import gui_consumer, source_pins
from tools.resolve_bundles import ResolveError, canonical_hash, expand_components

HOST = "mile201"
GUI = "ellmos-system-gui"
GUI_REPO = "open201miles/201miles-universal-gui"
BUNDLES = "open201miles/201miles-bundles"
GITHUB = "https://github.com/"


class Mismatch(ValueError):
    pass


def require(condition, label):
    if not condition:
        raise Mismatch(label)


def digest(value: str, length=64):
    require(isinstance(value, str) and re.fullmatch(r"[a-f0-9]+", value)
            and len(value) == length and value != "0" * length, "invalid digest")
    return value


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate key")
        result[key] = value
    return result


def read(raw):
    return json.loads(raw.decode("utf-8"), object_pairs_hook=unique)


def git(repo, *args):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    env.update(GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="", GIT_TERMINAL_PROMPT="0",
               GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")
    return subprocess.check_output(
        ["git", "--no-replace-objects", "--no-optional-locks", "-C", str(repo), *args],
        env=env, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
    )


def origin(repo, name):
    url = git(repo, "config", "--local", "--get-all", "remote.origin.url").decode().rstrip("\r\n")
    require(url.removesuffix(".git") == GITHUB + name, "wrong origin: " + name)


def revision(repo, commit):
    digest(commit, 40)
    require(git(repo, "cat-file", "-t", commit).strip() == b"commit", "commit required")
    return commit


def blob(repo, commit, path):
    obj = commit + ":" + path
    entry = git(repo, "ls-tree", "-l", commit, "--", path).split()
    require(len(entry) == 5 and entry[:2] == [b"100644", b"blob"] and entry[4] == path.encode(),
            "missing regular file: " + path)
    require(int(entry[3]) <= 8 * 1024 * 1024, "oversized source")
    return git(repo, "cat-file", "blob", obj)


def _server(repo, commit, modules):
    """Select the fixed server manifest. Older releases predate the optional profiles."""
    raw = blob(repo, commit, "marker/system.v1.json")
    system = read(raw)
    bundle = read(blob(repo, commit, "manifests/bundles/marker/bundle.v1.json"))
    require(system["schema"] == "ellmos.system.v1" and system["id"] == "marker"
            and ("content_hash" not in system or system["content_hash"] == canonical_hash(system))
            and system["authority"]["runtime_authority"] is False
            and isinstance(system["bundle_refs"], list) and len(system["bundle_refs"]) == 1, "marker system")
    ref = system["bundle_refs"][0]
    require(ref["ref"] == "marker" and set(ref) <= {"ref", "content_hash", "profile"}
            and bundle["schema"] == "ellmos.bundle.v1" and bundle["id"] == "marker"
            and bundle["authority"]["runtime_authority"] is False
            and canonical_hash(bundle) == bundle["content_hash"] == ref["content_hash"], "marker bundle")
    profiles = bundle["profiles"]
    require(isinstance(profiles, dict) and not bundle.get("choice_groups"), "marker profiles")
    legacy = "profile" not in ref and "default_profile" not in bundle and set(profiles) == {"full"}
    if legacy:
        require(profiles["full"] == {"include": [], "exclude": [], "overrides": {}}, "legacy profile")
    else:
        require(ref.get("profile") == bundle.get("default_profile") == "server", "server profile")

    declared = {}
    for item in bundle["components"]:
        key = item["ref"]["ref"]
        require(isinstance(key, str) and ((key.startswith("module:") and item["type"] == "module")
                                         or (key == "skill:pingpong" and item["type"] == "skill"))
                and item["requirement"] in ("required", "optional") and key not in declared,
                "invalid or duplicate marker component")
        declared[key] = item["requirement"]
    require({k.removeprefix("module:") for k in declared if k.startswith("module:")} == set(modules) | {GUI}
            and all(declared.get("module:" + name) == "required" for name in (HOST, GUI)),
            "incomplete marker declarations")
    try:
        selected = expand_components(bundle, "marker", profile=ref.get("profile"))
    except ResolveError as exc:
        raise Mismatch("invalid server exclusions") from exc

    # These are opt-ins even if a future manifest accidentally omits its exclusions.
    extras = {"ellmos-tray", "201miles-tray", "agents-heart", "clutch", "skills", "pingpong"}
    chosen = {}
    for component in selected:
        name = component.ref.removeprefix("module:")
        require(component.kind == "module" and name.lower() not in extras, "non-server component")
        if name != GUI:
            source = modules[name]
            require(source["repository"].rsplit("/", 1)[-1].lower() not in extras, "non-server repository")
            chosen[name] = source
    return chosen, {"profile": "legacy" if legacy else "server", "system_sha256": sha256(raw).hexdigest(),
                    "bundle_hash": bundle["content_hash"],
                    "excluded": sorted(set(declared) - {item.ref for item in selected})}


def recipe(repo, commit, marker=None):
    revision(repo, commit)

    def get(name):
        return blob(repo, commit, "marker/" + name)

    overlay = read(get("component-bindings.json"))
    providers = read(get("provider-pins.v1.json"))
    catalog = get("modules.catalog.json")
    lock = get("python-lock.txt")
    require(lock.strip() and overlay["schema"] == "ellmos.open-ocean-component-bindings.v1"
            and canonical_hash(overlay) == overlay["content_hash"]
            and providers["schema"] == "ellmos.marker-provider-pins.v1", "recipe overlay")
    by_id = unique((p["id"], p) for p in providers["providers"])
    entries = unique((p["id"], p) for p in read(catalog)["modules"])
    modules = {}
    for ref, binding in overlay["bindings"].items():
        name = binding["catalog_id"]
        provider = by_id[name]
        url = binding["repository"]
        require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", name) and ref == "module:" + name
                and binding["component_type"] == "module" and binding["placement_id"] == name
                and binding["provider_manifest"] == provider["manifest_path"] == "ellmos-module.v2.json"
                and url == provider["repository"] and re.fullmatch(
                    r"https://github\.com/(?:open201miles/[A-Za-z0-9_-]+|13upto200/llm-note)", url)
                and binding["commit"] == provider["commit"] == entries[name]["commit_sha"], "module binding")
        modules[name] = {"repository": url, "commit": digest(binding["commit"], 40)}
    require(HOST in modules and GUI not in modules and len({m.lower() for m in modules}) == len(modules)
            and set(entries) == set(by_id) == set(modules) | {GUI}, "recipe membership")
    web = providers["gui_release"]
    require(set(web) == {"tag", "source_commit", "archive_sha256", "dist_manifest_sha256"}, "GUI fields")
    require(by_id[GUI]["repository"] == GITHUB + GUI_REPO
            and by_id[GUI]["commit"] == entries[GUI]["commit_sha"] == digest(web["source_commit"], 40)
            and web["tag"] == "v" + entries[GUI]["version"] and gui_consumer.VERSION.fullmatch(entries[GUI]["version"]),
            "recipe GUI")
    for key in ("archive_sha256", "dist_manifest_sha256"):
        digest(web[key])
    if marker:
        pins = marker["recipe"]
        registry = read(get("registry-bindings.json"))
        require(pins["component_bindings"] == {"path": "marker/registry-bindings.json", "content_hash": canonical_hash(registry)}
                and registry["content_hash"] == canonical_hash(registry)
                and marker["skills_registry"] == registry["sources"]["registry:skills-components"]
                and registry["sources"]["crosswalk:skills"]["sha256"] == pins["skills_crosswalk"]["sha256"], "marker registry")
        for key, filename, data in (("skills_crosswalk", "skills-crosswalk.json", get("skills-crosswalk.json")),
                                    ("modules_catalog", "modules.catalog.json", catalog)):
            require(pins[key] == {"path": "marker/" + filename, "sha256": source_pins.lf_normalized_sha256(data)}, key)
    modules, selection = _server(repo, commit, modules)
    return {"commit": commit, "selection": selection, "modules": modules, "python_lock_sha256": sha256(lock).hexdigest(),
            "overlay_hash": overlay["content_hash"], "gui_release": web}
