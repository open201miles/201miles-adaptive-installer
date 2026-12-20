"""Verify the public Desktop host and GUI before creating a user workspace."""
from __future__ import annotations

import io
import json
import stat
import zipfile
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from tools.gui_consumer import (
    HEX_40, HEX_64, MANIFEST, MAX_ARCHIVE_BYTES, MAX_MEMBER_BYTES, GuiReleaseError,
    VerifiedGuiRelease, _read_small_member, _safe_name, _verify_installed_payload, verify_gui_archive,
)

INDEX = "composition/desktop-public-runtime.json"
HOST_ARCHIVE = "composition/mile201.zip"
GUI_ARCHIVE = "composition/gui.zip"
ROLE_LIBRARY = "composition/roles.json"
INDEX_SCHEMA = "mile201.desktop-public-artifacts.v1"
PUBLIC_HOST = "https://github.com/open201miles/mile201"
HOST_MANIFEST = "ellmos-module.v2.json"
MAX_HOST_ENTRIES = 2000


class DesktopArtifactError(ValueError):
    """Public Desktop artifacts do not meet their externally authorized pins."""


def _json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise DesktopArtifactError("Das öffentliche Desktoppaket enthält doppelte JSON-Schlüssel.")
        result[key] = value
    return result


def _bounded(path: Path, limit: int) -> bytes:
    if not path.is_file() or path.stat().st_nlink != 1:
        raise DesktopArtifactError("Die öffentliche Desktop-Ressource muss eine reguläre Einzeldatei sein.")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise DesktopArtifactError("Die öffentliche Desktop-Ressource ist zu groß.")
    return raw


def _host_package(path: Path, *, commit: str, archive_sha256: str) -> dict[str, bytes]:
    raw = _bounded(path, MAX_ARCHIVE_BYTES)
    if sha256(raw).hexdigest() != archive_sha256:
        raise DesktopArtifactError("Die SHA-256-Prüfsumme des öffentlichen mile201-Archivs stimmt nicht.")
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            entries = archive.infolist()
            if (archive.comment != commit.encode("ascii") or len(entries) > MAX_HOST_ENTRIES
                    or sum(member.file_size for member in entries) > MAX_ARCHIVE_BYTES):
                raise DesktopArtifactError("Archivcommit oder Größenlimit für mile201 stimmt nicht.")
            seen = set()
            selected = {}
            for entry in entries:
                name = entry.orig_filename.removesuffix("/")
                mode = stat.S_IFMT(entry.external_attr >> 16)
                if (not _safe_name(name) or any(char in name for char in '<>"|?*')
                        or ".git" in name.casefold().split("/")
                        or name.casefold() in seen or entry.flag_bits & 1
                        or mode not in {0, stat.S_IFDIR if entry.is_dir() else stat.S_IFREG}):
                    raise DesktopArtifactError("Das öffentliche mile201-Archiv enthält einen ungültigen Pfad.")
                seen.add(name.casefold())
                if not entry.is_dir() and (name == HOST_MANIFEST or name.startswith("src/mile201/")):
                    selected[name] = _read_small_member(archive, entry, MAX_MEMBER_BYTES)
    except (OSError, zipfile.BadZipFile, GuiReleaseError) as exc:
        raise DesktopArtifactError("Das öffentliche mile201-Archiv ist nicht lesbar.") from exc
    try:
        manifest = json.loads(selected.pop(HOST_MANIFEST).decode("utf-8"), object_pairs_hook=_json_object)
        if not (
            manifest["schema"] == "ellmos.module.v2" and manifest["id"] == "mile201"
            and manifest["kind"] == "runtime" and manifest["visibility"] == "public"
            and manifest["package"] == "mile201" and "runtime.host" in manifest["provides"]
            and manifest["entrypoints"]["service"] == "mile201 serve"
            and manifest["source_of_truth"]["repository"] == PUBLIC_HOST
            and {"src/mile201/__init__.py", "src/mile201/__main__.py", "src/mile201/cli.py"} <= selected.keys()
        ):
            raise DesktopArtifactError("Das mile201-Modulmanifest weist keinen öffentlichen Laufzeiteinstieg aus.")
    except (KeyError, TypeError, UnicodeError, json.JSONDecodeError) as exc:
        raise DesktopArtifactError("Das öffentliche mile201-Modulmanifest ist ungültig.") from exc
    # Detect file/parent collisions, including Windows case aliases, before writing any file.
    paths = {path.casefold() for path in selected}
    for name in paths:
        parts = name.split("/")
        if any("/".join(parts[:index]) in paths for index in range(1, len(parts))):
            raise DesktopArtifactError("Das mile201-Archiv enthält kollidierende Dateipfade.")
    return {path.removeprefix("src/"): data for path, data in selected.items()}


@dataclass(frozen=True)
class DesktopArtifacts:
    index_sha256: str
    host_commit: str
    host: dict[str, bytes]
    gui: VerifiedGuiRelease
    role_library_sha256: str

    def materialize(self, stage: Path) -> tuple[Path, Path, str]:
        source_root, gui_root = stage / "source", stage / "gui"
        dist = {name.removeprefix("dist/"): data for name, data in self.gui.payload.items()
                if name.startswith("dist/")}
        for root, payload in ((source_root, self.host), (gui_root, dist)):
            root.mkdir()
            for name, data in payload.items():
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                with target.open("xb") as stream:
                    stream.write(data)
            _verify_installed_payload(root, payload)
        return source_root, gui_root, sha256(self.gui.payload[MANIFEST]).hexdigest()


def verify(index_path: Path, host_path: Path, gui_path: Path, roles_path: Path, *,
           index_sha256: str | None) -> DesktopArtifacts:
    raw = _bounded(index_path, 16 * 1024)
    actual = sha256(raw).hexdigest()
    if index_sha256 is not None and (not HEX_64.fullmatch(index_sha256) or actual != index_sha256):
        raise DesktopArtifactError("Die externe SHA-256-Prüfsumme des öffentlichen Desktop-Index stimmt nicht.")
    try:
        index = json.loads(raw.decode("utf-8"), object_pairs_hook=_json_object)
    except (UnicodeError, ValueError) as exc:
        raise DesktopArtifactError("Der öffentliche Desktop-Index ist ungültig.") from exc
    expected = {"schema", "host_commit", "host_archive_sha256", "gui_commit", "gui_archive_sha256",
                "role_library_sha256"}
    if (not isinstance(index, dict) or set(index) != expected or index["schema"] != INDEX_SCHEMA
            or any(not isinstance(index[key], str) or not HEX_40.fullmatch(index[key])
                   for key in ("host_commit", "gui_commit"))
            or any(not isinstance(index[key], str) or not HEX_64.fullmatch(index[key])
                   for key in ("host_archive_sha256", "gui_archive_sha256", "role_library_sha256"))):
        raise DesktopArtifactError("Dem öffentlichen Desktop-Index fehlen gültige Archivbindungen.")
    host = _host_package(host_path, commit=index["host_commit"], archive_sha256=index["host_archive_sha256"])
    if sha256(_bounded(roles_path, MAX_MEMBER_BYTES)).hexdigest() != index["role_library_sha256"]:
        raise DesktopArtifactError("Die SHA-256-Prüfsumme der mitgelieferten Rollen stimmt nicht.")
    if not gui_path.is_file() or gui_path.stat().st_nlink != 1:
        raise DesktopArtifactError("Das GUI-Archiv muss eine reguläre Einzeldatei sein.")
    try:
        gui = verify_gui_archive(gui_path, index["gui_commit"], index["gui_archive_sha256"])
    except GuiReleaseError as exc:
        raise DesktopArtifactError(f"Das öffentliche GUI-Archiv ist ungültig ({exc.reason}).") from exc
    return DesktopArtifacts(actual, index["host_commit"], host, gui, index["role_library_sha256"])
