# SPDX-License-Identifier: MIT
"""Offline review of the source combination before building the Windows shell or staging an MSIX."""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

from tools import desktop_msix_inputs as inputs
from tools import gui_consumer, source_pins
from tools.resolve_bundles import canonical_hash

GUI = "ellmos-system-gui"
GUI_REPO = "open201miles/201miles-universal-gui"
BUNDLES = "open201miles/201miles-bundles"
FEATURE = "windows-integrated-runtime"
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


def shell_source(repo, pin):
    import tomllib  # Python 3.11+, like the MSIX recipe reader

    require(pin["repository"] == GUI_REPO and pin["feature"] == FEATURE, "Windows shell pin")
    commit = revision(repo, pin["commit"])
    cargo = tomllib.loads(blob(repo, commit, "src-tauri/Cargo.toml").decode())
    lock = tomllib.loads(blob(repo, commit, "src-tauri/Cargo.lock").decode())
    package = cargo["package"]
    conf = read(blob(repo, commit, "src-tauri/tauri.conf.json"))
    require(package["name"] == "ellmos-system-gui-desktop" and package["version"] == conf["version"]
            and gui_consumer.VERSION.fullmatch(conf["version"]) and isinstance(cargo["features"][FEATURE], list)
            and [p["version"] for p in lock["package"] if p["name"] == package["name"]] == [conf["version"]],
            "Windows shell feature or version")
    return {"commit": commit, "repository": GUI_REPO, "feature": FEATURE, "version": conf["version"], "tree": git(repo, "rev-parse", commit + ":src-tauri").decode().strip()}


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
    require(inputs.HOST in modules and GUI not in modules and len({m.lower() for m in modules}) == len(modules)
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
    return {"commit": commit, "modules": modules, "python_lock_sha256": sha256(lock).hexdigest(),
            "overlay_hash": overlay["content_hash"], "gui_release": web}


def inspect(bundles: Path, gui: Path, archive: Path):
    origin(bundles, BUNDLES)
    origin(gui, GUI_REPO)
    desktop = read(inputs.PINS.read_bytes())
    marker = read(source_pins.MARKER_SOURCE_PINS.read_bytes())
    consumer = read(inputs.GUI_PIN.read_bytes())
    require(set(desktop["python"]) == {"url", "sha256"} and re.fullmatch(
        r"https://www\.python\.org/ftp/python/(3\.12\.\d+)/python-\1-embed-amd64\.zip", desktop["python"]["url"]),
        "Windows embedded Python source")
    require(set(desktop) == {"schema", "recipe", "shell", "python"} and desktop["schema"] == "mile201.desktop-msix-pins.v1" and desktop["recipe"]["repository"] == BUNDLES
            and marker["recipe"]["repository"] == GITHUB + BUNDLES
            and marker == source_pins._load_contract(source_pins.MARKER_SOURCE_PINS)
            and consumer == gui_consumer._read_pin(inputs.GUI_PIN), "source contracts")
    shell = shell_source(gui, desktop["shell"])
    require(git(gui, "rev-parse", "HEAD").decode().strip() == shell["commit"]
            and not git(gui, "-c", "core.fsmonitor=false", "status", "--porcelain", "--ignored", "--untracked-files=normal"),
            "use a fresh shell checkout at the pinned commit before the build")
    package = recipe(bundles, desktop["recipe"]["commit"])
    regular = recipe(bundles, marker["recipe"]["commit"], marker)
    pin = consumer["source"]
    commit = revision(gui, pin["commit"])
    web_package = read(blob(gui, commit, "package.json"))
    require(web_package["name"] == GUI and web_package["version"] == consumer["version"], "GUI version")
    release = gui_consumer.verify_gui_archive(archive, commit, digest(pin["archive_sha256"]))
    manifest = release.payload[gui_consumer.MANIFEST]
    read(manifest)  # Reject ambiguous JSON even if a parser would accept the last value.
    web = {"tag": "v" + consumer["version"], "source_commit": commit, "archive_sha256": release.archive_sha256,
           "dist_manifest_sha256": sha256(manifest).hexdigest()}
    for item in (regular, package):
        declared = item["gui_release"]
        if declared["source_commit"] == commit or declared["archive_sha256"] == web["archive_sha256"]:
            require(declared == web, "same GUI source or archive with conflicting release metadata")
    changed = sorted(name for name in set(package["modules"]) | set(regular["modules"])
                     if package["modules"].get(name) != regular["modules"].get(name))
    gui_tree = digest(git(gui, "rev-parse", commit + ":src-tauri").decode().strip(), 40)
    return {"schema": "mile201.desktop-msix-review.v1", "shell": shell, "msix_recipe": package,
            "marker": regular, "marker_contract": marker["content_hash"], "gui_archive": web,
            "pins_sha256": canonical_hash(desktop), "python_sha256": digest(desktop["python"]["sha256"]), "different_modules": changed,
            "shell_matches_gui_tree": shell["tree"] == gui_tree, "gui_tauri_tree": gui_tree,
            "marker_matches_gui": regular["gui_release"] == web, "msix_recipe_matches_gui": package["gui_release"] == web}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bundles", type=Path, required=True)
    parser.add_argument("--gui", type=Path, required=True)
    parser.add_argument("--gui-archive", type=Path, required=True)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--inspect", action="store_true", help="Print an unapproved candidate only (exit 3)")
    mode.add_argument("--expected-sha256", help="Independent digest of the reviewed source combination")
    args = parser.parse_args(argv)
    try:
        if sys.version_info < (3, 11):
            raise Mismatch("Python 3.11+ required")
        report = inspect(args.bundles, args.gui, args.gui_archive)
        fingerprint = sha256(json.dumps(report, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        approved = not args.inspect and digest(args.expected_sha256) == fingerprint
        print(json.dumps({"matches_review": approved, "sha256": fingerprint, "sources": report}, sort_keys=True))
        return 0 if approved else 3 if args.inspect else 1
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError,
            subprocess.SubprocessError, source_pins.ResolveError) as exc:
        # Never echo Git diagnostics, local paths, origin credentials or arbitrary input fields.
        reason = str(exc) if isinstance(exc, Mismatch) else type(exc).__name__
        print("MSIX source check failed: " + reason, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
