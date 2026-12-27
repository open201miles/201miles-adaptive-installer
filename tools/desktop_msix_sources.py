# SPDX-License-Identifier: MIT
"""Offline review of the source combination before building the Windows shell or staging an MSIX."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from hashlib import sha256
from pathlib import Path

from tools import desktop_msix_inputs as inputs
from tools import gui_consumer, source_pins
from tools.desktop_msix_recipe import (
    BUNDLES, GITHUB, GUI, GUI_REPO, Mismatch, blob, digest, git, origin, read, recipe, require, revision,
)
from tools.resolve_bundles import canonical_hash

FEATURE = "windows-integrated-runtime"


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
