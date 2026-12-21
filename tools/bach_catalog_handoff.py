"""Capture the selected Ocean module catalog for the isolated BACH runtime."""

from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

# Here, not in source_pins, so the packaged desktop backend can match it without loading source_pins.
UNPINNED_CATALOG_WARNING = "Warnung: Der Modulkatalog ist im Quellenvertrag nicht gepinnt."


class CatalogHandoffError(ValueError):
    """The selected catalog cannot be safely captured for BACH."""


_PUBLIC_TEXT_FIELDS = (
    "display_name", "description", "version", "category", "status", "visibility", "commit_sha",
)
_PUBLIC_STRING_LIST_FIELDS = ("provides", "requires", "optional", "repo_aliases")


def capture_selected_catalog(path: Path) -> tuple[bytes, dict[str, Any], str]:
    """Read one stable regular-file snapshot and validate Ocean's module catalog shape."""
    raw = read_catalog_bytes(path)
    return raw, parse_catalog(raw, path), hashlib.sha256(raw).hexdigest()


def read_catalog_bytes(path: Path) -> bytes:
    """Capture a stable snapshot without parsing it before source-pin verification."""
    path = Path(path)
    try:
        before = path.lstat()
        if not stat.S_ISREG(before.st_mode):
            raise CatalogHandoffError(f"Modulkatalog {path} ist keine reguläre Datei.")
        with path.open("rb") as stream:
            opened = os.fstat(stream.fileno())
            if not stat.S_ISREG(opened.st_mode):
                raise CatalogHandoffError(f"Modulkatalog {path} ist beim Öffnen keine reguläre Datei mehr.")
            raw = stream.read()
            after = os.fstat(stream.fileno())
    except FileNotFoundError as exc:
        raise CatalogHandoffError(f"Modulkatalog {path} fehlt.") from exc
    except OSError as exc:
        raise CatalogHandoffError(f"Modulkatalog {path} konnte nicht gelesen werden: {exc}") from exc
    def identity(info: os.stat_result) -> tuple[int, int, int, int]:
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns

    if identity(before) != identity(opened) or identity(opened) != identity(after) or len(raw) != after.st_size:
        raise CatalogHandoffError(f"Modulkatalog {path} hat sich beim Lesen geändert.")
    return raw


def parse_catalog(raw: bytes, path: Path | str) -> dict[str, Any]:
    try:
        data = json.loads(raw.decode("utf-8"))
    except UnicodeDecodeError as exc:
        raise CatalogHandoffError(f"Modulkatalog {path} enthält ungültiges UTF-8.") from exc
    except json.JSONDecodeError as exc:
        raise CatalogHandoffError(
            f"Modulkatalog {path} enthält ungültiges JSON (Zeile {exc.lineno}, Spalte {exc.colno})."
        ) from exc
    if not isinstance(data, dict) or not isinstance(data.get("modules"), list):
        raise CatalogHandoffError(f"Modulkatalog {path} enthält keine Liste im Feld modules.")
    for entry in data["modules"]:
        if not isinstance(entry, dict):
            continue
        source = entry.get("resolved_source")
        if source is None or source == "":
            continue
        if not isinstance(source, str):
            raise CatalogHandoffError(f"Modulkatalog {path} enthält einen ungültigen Pfadwert in resolved_source.")
    return data


def public_catalog_snapshot(data: dict[str, Any], source_sha256: str) -> dict[str, Any]:
    """Return a minimal BACH-readable projection of declared public rows only."""
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for entry in data["modules"]:
        if not isinstance(entry, dict) or entry.get("visibility") != "public":
            continue
        module_id = entry.get("id")
        if not isinstance(module_id, str) or not module_id.strip():
            raise CatalogHandoffError("public module row has no valid id")
        if module_id in seen:
            raise CatalogHandoffError("selected public catalog contains duplicate module IDs")
        seen.add(module_id)
        source_of_truth = entry.get("source_of_truth")
        if source_of_truth is not None and not isinstance(source_of_truth, dict):
            raise CatalogHandoffError(f"public module {module_id!r} has an invalid source_of_truth object")
        repository = source_of_truth.get("repository") if isinstance(source_of_truth, dict) else None
        if repository is not None and not isinstance(repository, str):
            raise CatalogHandoffError(f"public module {module_id!r} has an invalid repository value")
        row: dict[str, Any] = {"id": module_id}
        for key in _PUBLIC_TEXT_FIELDS:
            value = entry.get(key)
            if key in entry and (value is None or isinstance(value, (str, int, float, bool))):
                row[key] = value
        for key in _PUBLIC_STRING_LIST_FIELDS:
            value = entry.get(key)
            if isinstance(value, list) and all(isinstance(item, str) for item in value):
                row[key] = list(value)
        if isinstance(repository, str) and repository and _safe_public_repository(repository):
            row["source_of_truth"] = {"repository": repository}
        # A local mirror or userinfo-bearing URL is an execution detail, not public catalog data.
        rows.append(row)
    return {
        "schema": "ocean.bach-public-module-catalog.v1",
        "source_catalog_sha256": source_sha256,
        "modules": rows,
    }


def _safe_public_repository(repository: str) -> bool:
    try:
        parsed = urlsplit(repository)
    except ValueError:
        return False
    if parsed.scheme.casefold() == "file" or not parsed.netloc:
        return False
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        return False
    if parsed.query or parsed.fragment:
        return False
    return parsed.scheme.casefold() in {"http", "https", "ssh", "git", "git+https"}
