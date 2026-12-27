# -*- coding: utf-8 -*-
"""Contract tests for PB-17 (Doku-Claim-Test, Frische-Test & Sprachfeld in open-ocean).

Verifies:
1. Doku-Claim-Test: All documented file paths, JSON contracts, CLI entrypoints, and module imports
   referenced in README.md, llms.txt, and architecture/doc-freshness-and-claims.v1.json physically exist and resolve.
2. Frische-Test: architecture/doc-freshness-and-claims.v1.json hashes match current files on disk,
   translations exist, match target hashes, and are not stale relative to sources.
3. Manifest-Sprachfeld-Test: Verifies that component-bindings and doc-freshness schemas enforce
   languages (non-empty list with at least 'de' and 'en') and docs metadata for all 13 core Ocean bundles.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
DOC_CLAIMS_PATH = ROOT / "architecture" / "doc-freshness-and-claims.v1.json"
COMPONENT_BINDINGS_PATH = ROOT / "architecture" / "component-bindings.v1.json"


def sha256_file(path: Path) -> str:
    """Compute LF-normalized sha256 hex digest for a file."""
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


# ---------------------------------------------------------------------------
# Suite 1: Doku-Claim-Test
# ---------------------------------------------------------------------------


_DOCUMENTED_TOOLS = {
    "tools/ocean_dev.py": ("tools/ocean_dev.py",),
    "tools/desktop_tray.py": ("-m", "tools.desktop_tray"),
    "tools/workspace_docs.py": ("-m", "tools.workspace_docs"),
}


@pytest.mark.parametrize("argv", _DOCUMENTED_TOOLS.values())
def test_pb17_known_tool_help(argv: tuple[str, ...]) -> None:
    """Exercise only fixed, reviewed entry points. Never execute manifest text."""
    result = subprocess.run(
        [sys.executable, "-B", *argv, "--help"],
        cwd=ROOT, capture_output=True, timeout=30, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert b"--help" in result.stdout


def _valid_cli_claim(command: str, root_parser: argparse.ArgumentParser) -> bool:
    """Check declared CLI prefixes without running commands from the manifest."""
    parts = command.split()
    if not parts or not all(re.fullmatch(r"[a-zA-Z0-9_./-]+", part) for part in parts):
        return False

    if parts[0] in ("python", "python3"):
        parts = parts[1:]
        if parts[:1] == ["-m"] and len(parts) >= 2:
            if not re.fullmatch(r"tools\.[a-z_][a-z0-9_]*", parts[1]):
                return False
            parts = [parts[1].replace(".", "/") + ".py", *parts[2:]]
        if not parts:
            return False
        if parts[0] != "ocean.py":
            script = ROOT / parts[0]
            return (
                parts[0] in _DOCUMENTED_TOOLS
                and parts[1:] in ([], ["--help"])
                and script.is_file()
                and script.resolve().is_relative_to(ROOT)
            )
    elif parts[0] != "ocean":
        return False
    if not (ROOT / "ocean.py").is_file():
        return False

    # taskplan handles the remainder externally. Only its documented list prefix is tracked here.
    if parts[1:] == ["task", "list"]:
        return True
    parser = root_parser
    for index, word in enumerate(parts[1:], 1):
        if word.startswith("-"):
            option = parser._option_string_actions.get(word)
            if option is None or option.nargs != 0 or (word == "--help" and index != len(parts) - 1):
                return False
        else:
            actions = (action for action in parser._actions if isinstance(action, argparse._SubParsersAction))
            child = next((action.choices[word] for action in actions if word in action.choices), None)
            if child is None:
                return False
            parser = child
    return True


def test_pb17_doku_claims_from_freshness_manifest() -> None:
    """Verify all relative paths, module imports, and CLI entrypoints claimed in doc-freshness-and-claims.v1.json."""
    assert DOC_CLAIMS_PATH.is_file(), "doc-freshness-and-claims.v1.json must exist"
    manifest = json.loads(DOC_CLAIMS_PATH.read_text(encoding="utf-8"))

    assert manifest.get("schema") == "open-ocean.doc-freshness-and-claims.v1"
    documents = manifest.get("documents", [])
    assert len(documents) >= 5, "Must track at least 5 document sets"

    from ocean import build_parser

    root_parser = build_parser()
    for doc in documents:
        claims = doc.get("verified_claims", {})

        # 1. Relative repo paths
        for rel_path in claims.get("relative_repo_paths", []):
            target = ROOT / rel_path
            assert target.exists(), f"Document claim failed: '{rel_path}' does not exist on disk (claimed in {doc['document_id']})"

        # 2. Module imports / entrypoints
        for mod_name in claims.get("module_imports", []):
            # Check either importable via importlib or file exists in repo
            try:
                mod = importlib.import_module(mod_name)
                assert mod is not None
            except ImportError:
                # Check path mapping
                mod_file = ROOT / (mod_name.replace(".", "/") + ".py")
                assert mod_file.is_file(), f"Module claim failed: neither importable nor exists as file '{mod_file}'"

        # 3. CLI commands
        for cmd in claims.get("cli_commands", []):
            assert _valid_cli_claim(cmd, root_parser), f"Invalid CLI claim in {doc['document_id']}: {cmd!r}"


@pytest.mark.parametrize(
    "command",
    [
        "",
        "python tools/missing_script.py --help",
        "python -m missing.a --help",
        "python -m tools.workspace_docs --missing",
        "python tools/ocean_dev.py --help && ocean status",
        "python ../ocean.py --help",
        "undeclared-executable",
        "ocean missing",
        "ocean authority gaps",
        "ocean module installl --help",
        "ocean up --unknown",
        "ocean status --place-only",
        "ocean plan --help extra",
        "ocean task nonexistent",
    ],
)
def test_pb17_rejects_unverified_cli_claim(command: str, tmp_path: Path, monkeypatch) -> None:
    manifest = json.loads(DOC_CLAIMS_PATH.read_text(encoding="utf-8"))
    manifest["documents"][0]["verified_claims"]["cli_commands"] = [command]
    path = tmp_path / "claims.json"
    path.write_text(json.dumps(manifest), encoding="utf-8")
    monkeypatch.setitem(globals(), "DOC_CLAIMS_PATH", path)
    with pytest.raises(AssertionError, match="CLI claim"):
        test_pb17_doku_claims_from_freshness_manifest()


def test_pb17_doku_claims_markdown_references_in_readme_and_llms() -> None:
    """Verify that relative links in README.md and llms.txt resolve to real files."""
    for filename in ("README.md", "README_de.md", "llms.txt"):
        doc_path = ROOT / filename
        assert doc_path.is_file(), f"{filename} must exist"
        content = doc_path.read_text(encoding="utf-8")

        # Match markdown links: [text](path)
        links = re.findall(r"\[([^\]]+)\]\(([^)]+)\)", content)
        for _, link in links:
            # Skip external web URLs, anchors, mailto
            if link.startswith(("http://", "https://", "mailto:", "#")):
                continue
            # Strip anchors within relative links (e.g. 'file.md#anchor')
            clean_link = link.split("#")[0]
            if not clean_link:
                continue
            resolved = ROOT / clean_link
            assert resolved.exists(), f"Broken relative link '{link}' in {filename} (resolved to {resolved})"


# ---------------------------------------------------------------------------
# Suite 2: Frische-Test
# ---------------------------------------------------------------------------


def test_pb17_frische_manifest_hashes_match_disk() -> None:
    """Verify all source and translation hashes in doc-freshness-and-claims.v1.json match disk."""
    assert DOC_CLAIMS_PATH.is_file()
    manifest = json.loads(DOC_CLAIMS_PATH.read_text(encoding="utf-8"))

    for doc in manifest.get("documents", []):
        source_rel = doc.get("source_path")
        source_file = ROOT / source_rel
        assert source_file.is_file(), f"Source document '{source_rel}' does not exist"

        disk_source_sha = sha256_file(source_file)
        claimed_source_sha = doc.get("source_sha256")
        assert claimed_source_sha == disk_source_sha, (
            f"Freshness mismatch for source '{source_rel}': claimed {claimed_source_sha}, actual {disk_source_sha}"
        )

        for lang, trans_info in doc.get("translations", {}).items():
            target_rel = trans_info.get("target_path")
            target_file = ROOT / target_rel
            assert target_file.is_file(), f"Translation '{target_rel}' ({lang}) does not exist"

            disk_target_sha = sha256_file(target_file)
            claimed_target_sha = trans_info.get("target_sha256")
            assert claimed_target_sha == disk_target_sha, (
                f"Freshness mismatch for translation '{target_rel}' ({lang}): "
                f"claimed {claimed_target_sha}, actual {disk_target_sha}"
            )
            assert trans_info.get("verified_not_older_than_source") is True, (
                f"Translation '{target_rel}' must have verified_not_older_than_source: true"
            )


def test_pb17_frische_bilingual_docs_presence() -> None:
    """Verify docs/README.de.md and docs/README.en.md exist, are non-empty, and cross-reference each other."""
    readme_de = ROOT / "docs" / "README.de.md"
    readme_en = ROOT / "docs" / "README.en.md"

    assert readme_de.is_file(), "docs/README.de.md must exist"
    assert readme_en.is_file(), "docs/README.en.md must exist"

    content_de = readme_de.read_text(encoding="utf-8")
    content_en = readme_en.read_text(encoding="utf-8")

    assert len(content_de) > 200, "docs/README.de.md is too short"
    assert len(content_en) > 200, "docs/README.en.md is too short"

    assert "README.en.md" in content_de, "docs/README.de.md must link to English version"
    assert "README.de.md" in content_en, "docs/README.en.md must link to German version"


# ---------------------------------------------------------------------------
# Suite 3: Manifest-Sprachfeld-Test
# ---------------------------------------------------------------------------


def test_pb17_manifest_sprachfeld_contract() -> None:
    """Verify that all 13 core Ocean bundles in component-bindings.v1.json specify languages and docs."""
    assert COMPONENT_BINDINGS_PATH.is_file()
    bindings_data = json.loads(COMPONENT_BINDINGS_PATH.read_text(encoding="utf-8"))

    bindings = bindings_data.get("bindings", [])
    assert len(bindings) == 13, f"Expected 13 core Ocean bundles, got {len(bindings)}"

    for item in bindings:
        bundle_ref = item.get("bundle_ref")
        assert "languages" in item, f"Bundle '{bundle_ref}' missing 'languages' field"
        langs = item["languages"]
        assert isinstance(langs, list), f"Bundle '{bundle_ref}' languages must be a list"
        assert len(langs) >= 2, f"Bundle '{bundle_ref}' must support at least 2 languages"
        assert "de" in langs, f"Bundle '{bundle_ref}' languages must contain 'de'"
        assert "en" in langs, f"Bundle '{bundle_ref}' languages must contain 'en'"

        assert "docs" in item, f"Bundle '{bundle_ref}' missing 'docs' metadata"
        docs = item["docs"]
        assert isinstance(docs, dict), f"Bundle '{bundle_ref}' docs must be an object"
        assert "readme" in docs, f"Bundle '{bundle_ref}' docs missing 'readme'"
        assert "doc_de" in docs, f"Bundle '{bundle_ref}' docs missing 'doc_de'"


def test_pb17_doc_freshness_languages_and_world_set_schema() -> None:
    """Verify doc-freshness-and-claims.v1.json and ellmos-module.v2.json enforce required and 11-language world set languages."""
    manifest = json.loads(DOC_CLAIMS_PATH.read_text(encoding="utf-8"))
    expected_world_set = ["de", "en", "es", "fr", "pt", "ru", "zh", "ja", "ar", "hi", "bn"]

    assert manifest.get("default_source_language") == "de"
    assert manifest.get("required_languages") == ["de", "en"]
    assert manifest.get("world_set_languages") == expected_world_set

    module_schema = manifest.get("module_doc_schema", {})
    assert "required_manifest_fields" in module_schema
    assert "languages" in module_schema["required_manifest_fields"]
    assert "docs" in module_schema["required_manifest_fields"]
    assert module_schema.get("minimum_languages") == ["de", "en"]
    assert len(module_schema.get("core_bundles", [])) == 13

    root_mod = json.loads((ROOT / "ellmos-module.v2.json").read_text(encoding="utf-8"))
    assert root_mod.get("languages") == expected_world_set
    assert isinstance(root_mod.get("docs"), dict)
    assert root_mod["docs"].get("readme") == "README.md"
    assert root_mod["docs"].get("doc_de") == "README_de.md"
    assert root_mod["docs"].get("languages") == expected_world_set
