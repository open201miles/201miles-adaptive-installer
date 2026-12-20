"""Assemble an unsigned Windows package from separately bound public inputs."""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import unquote
from xml.etree import ElementTree

from tools import desktop_artifacts
from tools.desktop_backend import DesktopRuntimeError, _package_child, _sha256
from tools.gui_consumer import HEX_64, _safe_name

SCHEMA = "mile201.desktop-msix-inputs.v1"
MANIFEST = "AppxManifest.xml"
RUNTIME = "ocean-runtime/"
PYTHON_ROOT = RUNTIME + "python/"
TOOLS = PYTHON_ROOT + "Lib/site-packages/tools/"
ARCHITECTURES = {"x86": 0x014C, "x64": 0x8664, "arm64": 0xAA64}
NATIVE_SUFFIXES = {".exe", ".dll", ".pyd"}
RUNTIME_ARTIFACTS = {RUNTIME + path for path in (
    desktop_artifacts.INDEX, desktop_artifacts.HOST_ARCHIVE, desktop_artifacts.GUI_ARCHIVE, desktop_artifacts.ROLE_LIBRARY,
)}
# Every module the packaged backend loads; a test keeps the list in step with the real imports.
TRUSTED_BACKEND = tuple(name + ".py" for name in (
    "__init__", "bach_catalog_handoff", "desktop_artifacts", "desktop_backend", "desktop_update", "fetch_place",
    "gui_consumer", "gui_release", "install_binding", "module_binding", "ocean_lifecycle", "ocean_pyenv",
    "repository_renames", "resolve_bundles", "runtime_supervisor", "source_pins", "windows_job",
))
MANIFEST_NS = "{http://schemas.microsoft.com/appx/manifest/foundation/windows10}"
VISUAL_NS = "{http://schemas.microsoft.com/appx/manifest/uap/windows10}"
PACKAGE_METADATA = {"AppxBlockMap.xml", "[Content_Types].xml"}
MAX_FILES = 12000
MAX_PAYLOAD = 512 * 1024 * 1024


def _fail(message: str) -> None:
    raise DesktopRuntimeError(message)


def _directory(path: Path) -> Path:
    if not path.is_absolute() or path.drive.startswith("\\\\") or path.resolve(strict=True) != path or not path.is_dir():
        _fail("MSIX-Eingabe und -Ausgabe benötigen einen absoluten, lokalen Ordner ohne Umleitung.")
    return path


def _file(path: Path) -> Path:
    _directory(path.parent)
    path = _package_child(path.parent, path.name)
    metadata = path.stat()
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_nlink != 1:
        _fail("MSIX-Eingaben müssen reguläre Einzeldateien sein.")
    return path


def _small(path: Path, limit: int) -> bytes:
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        _fail("MSIX-Metadaten überschreiten das Größenlimit.")
    return raw


def _inventory(path: Path, sha256: str) -> tuple[str, dict[str, str]]:
    raw = _small(_file(path), 2 * 1024 * 1024)
    if not HEX_64.fullmatch(sha256) or hashlib.sha256(raw).hexdigest() != sha256:
        _fail("Der externe SHA-256-Pin des MSIX-Dateiinventars stimmt nicht.")
    value = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=desktop_artifacts._json_object)
    if (not isinstance(value, dict) or set(value) != {"schema", "architecture", "files"}
            or value["schema"] != SCHEMA or not isinstance(value["architecture"], str)
            or value["architecture"] not in ARCHITECTURES
            or not isinstance(value["files"], dict) or not 1 <= len(value["files"]) <= MAX_FILES):
        _fail("Das MSIX-Dateiinventar ist ungültig.")
    files = value["files"]
    if len({name.casefold() for name in files}) != len(files):
        _fail("Das MSIX-Dateiinventar enthält kollidierende Dateinamen.")
    shell = {name for name in files if "/" not in name and name.lower().endswith(".exe")}
    if (len(shell) != 1 or not {MANIFEST, PYTHON_ROOT + "python.exe", *RUNTIME_ARTIFACTS,
                               *(TOOLS + tool for tool in TRUSTED_BACKEND)} <= files.keys()):
        _fail("Das MSIX-Dateiinventar enthält nicht alle Pflichtdateien.")
    for name, digest in files.items():
        parts = name.casefold().split("/")
        if (not _safe_name(name) or any(char in name for char in '<>"|?*')
                or any(part in {"git", ".git", "bach", "module-mirrors"} for part in parts)
                or parts[-1] in {"git.exe", "git.cmd", "git.bat"} or parts[-1].endswith(".pth")
                or not isinstance(digest, str) or not HEX_64.fullmatch(digest)
                or not (name == MANIFEST or name in shell or name in RUNTIME_ARTIFACTS
                        or name.startswith(PYTHON_ROOT)
                        or name.startswith("Assets/") and name.lower().endswith(".png"))):
            _fail("Das MSIX-Dateiinventar enthält eine unzulässige Datei oder Prüfsumme.")
    names = {name.casefold() for name in files}
    for name in names:
        parents = PurePosixPath(name).parents
        if any(str(part) in names for part in parents):
            _fail("Das MSIX-Dateiinventar enthält einen Datei-Verzeichnis-Konflikt.")
    return value["architecture"], files


def store_version(version: str) -> str:
    """Microsoft Store: four numbers, the first is not 0, the last stays 0."""
    parts = version.split(".")
    if (len(parts) != 4 or any(not re.fullmatch(r"0|[1-9][0-9]{0,4}", part) or int(part) > 65535 for part in parts)
            or parts[0] == "0" or parts[3] != "0"):
        _fail(f"Der Microsoft Store nimmt die Paketversion {version} nicht an (Beispiel: 1.0.0.0).")
    return version


def _appx_identity(path: Path, architecture: str, expected: dict[str, str]) -> dict[str, str]:
    text = _small(path, 64 * 1024).decode("utf-8-sig")
    if "<!doctype" in text.casefold():
        _fail("Das AppxManifest darf keine Dokumenttypdefinition enthalten.")
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError as exc:
        raise DesktopRuntimeError("Das AppxManifest ist ungültig.") from exc
    identity = root.findall(MANIFEST_NS + "Identity")
    apps = root.findall(MANIFEST_NS + "Applications/" + MANIFEST_NS + "Application")
    if root.tag != MANIFEST_NS + "Package" or len(identity) != 1 or len(apps) != 1:
        _fail("Das AppxManifest benötigt eine Identität und genau eine Desktopanwendung.")
    attrs, application = identity[0].attrib, apps[0].attrib
    executable = application.get("Executable")
    shell = {name for name in expected if "/" not in name and name.lower().endswith(".exe")}
    if (attrs.get("ProcessorArchitecture") != architecture or not attrs.get("Name") or not attrs.get("Publisher")
            or application.get("EntryPoint") != "Windows.FullTrustApplication" or executable not in shell):
        _fail("AppxManifest, Shell-EXE und die gewählte Paketarchitektur stimmen nicht überein.")
    store_version(attrs.get("Version", ""))
    logo = root.findtext(MANIFEST_NS + "Properties/" + MANIFEST_NS + "Logo")
    visual = apps[0].find(VISUAL_NS + "VisualElements")
    assets = [logo, *[visual.get(name) if visual is not None else None
                      for name in ("Square150x150Logo", "Square44x44Logo")]]
    if any(not isinstance(item, str) or not item.replace("\\", "/").startswith("Assets/")
           or item.replace("\\", "/") not in expected for item in assets):
        _fail("Das AppxManifest verweist auf ein nicht gepinntes Logo.")
    return {"name": attrs["Name"], "publisher": attrs["Publisher"], "version": attrs["Version"],
            "architecture": architecture, "executable": executable}


def _check_machine(path: Path, architecture: str) -> None:
    with path.open("rb") as stream:
        dos_header = stream.read(64)
        if len(dos_header) != 64 or dos_header[:2] != b"MZ":
            _fail(f"Die native MSIX-Datei ist keine PE-Datei: {path.name}.")
        offset = int.from_bytes(dos_header[60:64], "little")
        if not 64 <= offset <= 1024 * 1024:
            _fail(f"Die native MSIX-Datei enthält keinen gültigen PE-Header: {path.name}.")
        stream.seek(offset)
        header = stream.read(6)
    if len(header) != 6 or header[:4] != b"PE\0\0" or int.from_bytes(header[4:6], "little") != ARCHITECTURES[architecture]:
        _fail(f"Die native MSIX-Datei passt nicht zur Paketarchitektur: {path.name}.")


def _embedded_paths(path: Path) -> None:
    for line in _small(path, 4096).decode("utf-8-sig").splitlines():
        entry = line.strip().replace("\\", "/")
        if (entry and not entry.startswith("#") and entry not in {".", "import site"}
                and (entry.startswith("import ") or not _safe_name(entry))):
            _fail("Der eingebettete Python-Suchpfad enthält eine externe oder ungültige Quelle.")


def _input_paths(shell: Path, runtime: Path, files: dict[str, str]) -> dict[str, Path]:
    own = Path(__file__).parent
    for name, digest in files.items():
        if name.startswith(TOOLS):
            source = own / name.removeprefix(TOOLS)
            if not source.is_file() or _sha256(source) != digest:
                _fail(f"Die gepinnten Python-Module stammen aus einer anderen Version dieses Werkzeugs: {name}.")
    selected = {}
    total = 0
    for name, digest in files.items():
        root, relative = (runtime, name.removeprefix(RUNTIME)) if name.startswith(RUNTIME) else (shell, name)
        path = _file(_package_child(root, relative))
        total += path.stat().st_size
        if total > MAX_PAYLOAD or _sha256(path) != digest:
            _fail(f"MSIX-Eingabe überschreitet das Limit oder stimmt nicht mit ihrem SHA-256 überein: {name}.")
        selected[name] = path
    return selected


def _verify_unsigned_package(msix: Path, expected: dict[str, str]) -> None:
    with zipfile.ZipFile(msix) as archive:
        # A package stores its file names as URIs: Etc/GMT+0 becomes Etc/GMT%2B0.
        members = {unquote(member.filename): member for member in archive.infolist()}
        if len(members) != len(archive.infolist()) or members.keys() != set(expected) | PACKAGE_METADATA:
            _fail("Das unsignierte MSIX enthält eine abweichende Dateiliste.")
        if any(members[name].file_size == 0 for name in PACKAGE_METADATA):
            _fail("Das MSIX enthält keine vollständigen Paketmetadaten.")
        total = 0
        for name, digest in expected.items():
            total += members[name].file_size
            if total > MAX_PAYLOAD:
                _fail("Das MSIX-Payload überschreitet das Größenlimit.")
            actual = hashlib.sha256()
            with archive.open(members[name]) as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    actual.update(block)
            if actual.hexdigest() != digest:
                _fail(f"Das MSIX enthält abweichende Datei-Bytes: {name}.")


def assemble_public_msix(
    *, resources: Path, public_index_sha256: str, shell_root: Path, inventory: Path, inventory_sha256: str,
    makeappx: Path, output: Path,
) -> dict:
    from tools.package_desktop_runtime import prepare_public_resources

    resources, shell_root = _directory(resources), _directory(shell_root)
    parent = _directory(output.parent)
    makeappx = _file(makeappx)
    if makeappx.name.casefold() != "makeappx.exe":
        _fail("Ein absolutes Windows-SDK-MakeAppx.exe ist erforderlich.")
    if not output.is_absolute() or output.suffix.casefold() != ".msix" or os.path.lexists(output):
        _fail("Die MSIX-Ausgabe benötigt eine neue absolute .msix-Datei.")
    architecture, files = _inventory(inventory, inventory_sha256)
    selected = _input_paths(shell_root, resources, files)
    desktop_artifacts.verify(*(selected[RUNTIME + name] for name in (
        desktop_artifacts.INDEX, desktop_artifacts.HOST_ARCHIVE, desktop_artifacts.GUI_ARCHIVE, desktop_artifacts.ROLE_LIBRARY,
    )), index_sha256=public_index_sha256)
    with tempfile.TemporaryDirectory(prefix=".mile201-msix-", dir=parent) as staging:
        stage = Path(staging)
        payload = stage / "payload"
        for name, original in selected.items():
            target = payload / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(original, target)
            if _sha256(target) != files[name]:
                _fail(f"MSIX-Eingabe wurde während der Bereitstellung geändert: {name}.")
            if target.suffix.casefold() in NATIVE_SUFFIXES:
                _check_machine(target, architecture)
            elif target.name.endswith("._pth"):
                _embedded_paths(target)
        identity = _appx_identity(payload / MANIFEST, architecture, files)
        runtime = prepare_public_resources(payload / "ocean-runtime", index_sha256=public_index_sha256)
        launcher = RUNTIME + "desktop_backend.py"
        expected = {**files, launcher: _sha256(payload / launcher)}
        pkg = stage / "unsigned.msix"
        result = subprocess.run([str(makeappx), "pack", "/d", str(payload), "/p", str(pkg), "/no"],
                                stdin=subprocess.DEVNULL, capture_output=True, timeout=300)
        if result.returncode != 0:
            detail = (result.stdout + result.stderr).decode("utf-8", errors="replace")
            _fail(f"Windows SDK MakeAppx konnte das MSIX nicht erzeugen: {detail.strip()[-1800:]}")
        try:
            _verify_unsigned_package(pkg, expected)
        except zipfile.BadZipFile as exc:
            raise DesktopRuntimeError("MakeAppx hat kein lesbares MSIX ausgegeben.") from exc
        package_sha256 = _sha256(pkg)
        os.link(pkg, output)  # Atomic no-overwrite publication within one volume.
    return {"schema": "mile201.desktop-msix-build.v1", "unsigned": True, "identity": identity,
            "archive_sha256": package_sha256, "inventory_sha256": inventory_sha256,
            "shell_sha256": files[identity["executable"]], "runtime": runtime,
            "launcher_sha256": expected[launcher], "verified_payload_files": len(expected)}
