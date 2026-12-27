"""Verify an externally signed, explicitly owned Windows MSIX A/B fixture."""
from __future__ import annotations

import argparse
import contextlib
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit
from xml.etree import ElementTree

from tools import desktop_artifacts, msix_lifecycle_win32 as win
from tools.desktop_backend import PUBLIC_MARKER, PUBLIC_WORKSPACE, DesktopRuntimeError, _package_child
from tools.desktop_msix import ARCHITECTURES, MANIFEST_NS, _file
from tools.gui_consumer import HEX_40, HEX_64
from tools.ocean_lifecycle import RUNTIME_STATE

SCHEMA = "mile201.desktop-msix-lifecycle-check.v1"
MAX_PACKAGE = 512 * 1024 * 1024
FIXTURE = re.compile(r"OPEN201\.[A-Za-z0-9.-]*Fixture[A-Za-z0-9.-]*")
APP_ID = re.compile(r"[A-Za-z][A-Za-z0-9.]{0,62}")
MAX_METADATA = 64 * 1024
# Where the Desktop shell asks for its data: Tauri identifier, then the workspace folder.
APP_DATA = "ai.ellmos.system-gui.desktop"
WORKSPACE = "mile201"
DATABASE = "state/mile201.db"
# After the runtime is ready, the shell asks it once more and stops it when the answer does not suit it.
STEADY_SECONDS = 15


class CycleError(RuntimeError):
    """The test could not justify the next owned operation."""


def _require(ok, message):
    if not ok:
        raise CycleError(message)


def _version(value: str) -> tuple[int, ...]:
    _require(bool(re.fullmatch(r"[0-9]{1,5}(?:\.[0-9]{1,5}){3}", value)), "Ungültige MSIX-Paketversion.")
    parts = tuple(map(int, value.split(".")))
    _require(all(part <= 65535 for part in parts), "MSIX-Paketversion außerhalb des Windows-Wertebereichs.")
    return parts


@dataclass(frozen=True)
class FixturePackage:
    path: Path
    sha256: str
    name: str
    publisher: str
    version: str
    architecture: str
    app_id: str
    executable: str
    index_sha256: str
    host_commit: str
    signature_member: bool

    def summary(self):
        return {"sha256": self.sha256, "version": self.version, "architecture": self.architecture,
                "runtime_index_sha256": self.index_sha256, "host_commit": self.host_commit}


def _member(archive: zipfile.ZipFile, name: str) -> bytes:
    info = archive.getinfo(name)
    _require(0 < info.file_size <= MAX_METADATA, "MSIX-Metadaten fehlen oder sind zu groß.")
    return archive.read(info)


def _inspect(path: Path, expected_sha256: str) -> FixturePackage:
    path = _file(path)
    _require(path.suffix.casefold() == ".msix" and bool(HEX_64.fullmatch(expected_sha256)),
             "Ein einzelnes, SHA-256-gepinntes MSIX ist erforderlich.")
    with path.open("rb") as stream:
        digest = hashlib.sha256()
        size = 0
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            size += len(block)
            _require(size <= MAX_PACKAGE, "Das MSIX überschreitet das Prüfgrößenlimit.")
            digest.update(block)
        _require(digest.hexdigest() == expected_sha256, "MSIX stimmt nicht mit seinem externen SHA-256-Pin überein.")
        stream.seek(0)
        with zipfile.ZipFile(stream) as archive:
            names = archive.namelist()
            _require(len(names) <= 12004 and len({name.casefold() for name in names}) == len(names),
                     "Das MSIX enthält doppelte oder zu viele Paketdateien.")
            manifest = _member(archive, "AppxManifest.xml").decode("utf-8-sig")
            _require("<!doctype" not in manifest.casefold(), "Unzulässige Dokumenttypdeklaration im AppxManifest.")
            root = ElementTree.fromstring(manifest)
            identities = root.findall(MANIFEST_NS + "Identity")
            apps = root.findall(MANIFEST_NS + "Applications/" + MANIFEST_NS + "Application")
            _require(root.tag == MANIFEST_NS + "Package" and len(identities) == len(apps) == 1,
                     "Das MSIX benötigt eine Paketidentität und eine Desktopanwendung.")
            identity, app = identities[0].attrib, apps[0].attrib
            _require(app.get("EntryPoint") == "Windows.FullTrustApplication"
                     and bool(APP_ID.fullmatch(app.get("Id", "")))
                     and "/" not in app.get("Executable", "") and "\\" not in app.get("Executable", "")
                     and app.get("Executable", "").casefold().endswith(".exe")
                     and app.get("Executable") in names,
                     "Das MSIX benennt keinen passenden Shell-Einstieg.")
            _require(identity.get("ProcessorArchitecture") in ARCHITECTURES and not identity.get("ResourceId"),
                     "Die Fixture benötigt das native Hauptpaket zur gewählten Architektur.")
            _version(identity["Version"])
            index = _member(archive, "ocean-runtime/" + desktop_artifacts.INDEX)
            parsed = json.loads(index, object_pairs_hook=desktop_artifacts._json_object)
            _require(isinstance(parsed, dict) and parsed.get("schema") == desktop_artifacts.INDEX_SCHEMA
                     and isinstance(parsed.get("host_commit"), str) and bool(HEX_40.fullmatch(parsed["host_commit"])),
                     "Der öffentliche Runtime-Index ist ungültig.")
            signed = "AppxSignature.p7x" in names and archive.getinfo("AppxSignature.p7x").file_size > 0
            return FixturePackage(path, expected_sha256, identity["Name"], identity["Publisher"], identity["Version"],
                                  identity["ProcessorArchitecture"], app["Id"], app["Executable"],
                                  hashlib.sha256(index).hexdigest(),
                                  parsed["host_commit"], signed)


def _signtool(executable: Path, package: FixturePackage) -> dict:
    result = subprocess.run(
        [str(executable), "verify", "/pa", "/all", str(package.path)],
        stdin=subprocess.DEVNULL, capture_output=True, timeout=90,
    )
    return {"package_signature_member": package.signature_member, "signtool_exit": result.returncode,
            "trusted": package.signature_member and result.returncode == 0}


def preflight(a: FixturePackage, b: FixturePackage, *, name: str, publisher: str, signtool: Path) -> dict:
    _require(a.path != b.path and a.sha256 != b.sha256, "Zwei unterschiedliche MSIX-Dateien sind erforderlich.")
    _require((a.name, a.publisher) == (b.name, b.publisher) == (name, publisher)
             and a.architecture == b.architecture and a.app_id == b.app_id,
             "Das Paar stimmt nicht mit der freigegebenen Fixture-Familie und Anwendung überein.")
    _require(_version(b.version) > _version(a.version), "Version B muss höher sein als Version A.")
    tool = _file(signtool)
    _require(tool.name.casefold() == "signtool.exe", "Ein absolutes Windows-SDK-SignTool.exe ist erforderlich.")
    signatures = {label: _signtool(tool, package) for label, package in (("A", a), ("B", b))}
    return {"schema": SCHEMA, "phase": "preflight", "fixture": name,
            "status": "verified" if all(row["trusted"] for row in signatures.values()) else "held",
            "packages": {"A": a.summary(), "B": b.summary()}, "signatures": signatures,
            "runtime_generation_changes": a.index_sha256 != b.index_sha256,
            "windows": {"version": platform.version(), "edition": platform.win32_edition()},
            "os_registration_mutated": False}


def _loopback_port(origin: str) -> int:
    parsed = urlsplit(origin)
    _require(parsed.scheme == "http" and parsed.hostname == "127.0.0.1" and bool(parsed.port)
             and parsed.netloc == f"127.0.0.1:{parsed.port}" and not (parsed.path or parsed.query or parsed.fragment),
             "Desktop-Laufzeit meldet keinen exakten Loopback-Origin.")
    return parsed.port


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def _health(origin: str) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
    with opener.open(origin + "/health", timeout=1) as response:
        body = json.loads(response.read(MAX_METADATA + 1))
        return response.status == 200 and isinstance(body, dict) and (
            body.get("status"), body.get("service")) == ("ok", "mile201")


def _local_json(path: Path) -> dict:
    with _file(path).open("rb") as stream:
        raw = stream.read(MAX_METADATA + 1)
    _require(len(raw) <= MAX_METADATA, "Laufzeitstatus überschreitet das Prüfgrößenlimit.")
    return json.loads(raw, object_pairs_hook=desktop_artifacts._json_object)


def _ports(runtime: dict) -> tuple[int, int]:
    frontend = _loopback_port(runtime["runtime_url"])
    control = runtime["control"]
    _require(control["host"] == "127.0.0.1" and type(control["port"]) is int
             and 1 <= control["port"] <= 65535 and control["port"] != frontend,
             "Der Runtime-Supervisor ist nicht sauber auf Loopback gebunden.")
    return frontend, control["port"]


def _tcp_open(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.3)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def _registration(package: FixturePackage, family: str | None = None) -> dict:
    rows = win.registrations(package.name)
    _require(len(rows) == 1, "Die Fixture ist nicht genau einmal für den aktuellen Benutzer registriert.")
    row = rows[0]
    _require((row["name"], row["publisher"], row["version"], row["architecture"].casefold())
             == (package.name, package.publisher, package.version, package.architecture)
             and row["family"].casefold().startswith(package.name.casefold() + "_")
             and (family is None or row["family"] == family)
             and row["full_name"].casefold().startswith(package.name.casefold() + "_" + package.version + "_"),
             "Die tatsächliche Registrierung passt nicht zur freigegebenen Fixture.")
    return row


def _local_app_data() -> Path:
    return Path(os.environ["LOCALAPPDATA"]).resolve()


def _workspaces(family: str) -> dict[str, Path]:
    """The package folder the shell uses, and the two places where an older shell or a redirection would put the data."""
    local = _local_app_data()
    package = local / "Packages" / family
    return {"package": package / "LocalState" / WORKSPACE,
            "redirected": package / "LocalCache" / "Local" / APP_DATA / WORKSPACE,
            "profile": local / APP_DATA / WORKSPACE}


def _log_trace(text: str) -> list[str]:
    """Where a logged error happened and its type. Messages are left out: they can hold paths, ports or a token."""
    frames = re.findall(r'^\s*File "(?:[^"\n]*[\\/])?([\w.-]+)", line (\d+), in ([\w<>]+)|^(?:\w+\.)*(\w+(?:Error|Exception|Expired))\b',
                        text, re.MULTILINE)
    return [error or f"{name}:{line} {function}" for name, line, function, error in frames][-12:]


def _observed(workspace: Path, expected: dict) -> dict:
    """Names and states only: the runtime file holds a control token, and the protocol is public."""
    found = {}
    for key, name in (("marker", PUBLIC_MARKER), ("runtime", RUNTIME_STATE)):
        try:
            found[key] = _local_json(workspace / name)
        except (OSError, ValueError, DesktopRuntimeError):
            found[key] = {}
    logs = {}
    for path in sorted((workspace / "logs").glob("*.log")):
        with contextlib.suppress(OSError):
            logs[path.name] = {"bytes": path.stat().st_size, "trace": _log_trace(path.read_text(encoding="utf-8", errors="replace"))}
    return {"entries": sorted(path.name for path in workspace.iterdir()), "runtime_status": found["runtime"].get("status"), "logs": logs,
            "marker_differs_in": sorted(key for key in expected if found["marker"].get(key) != expected[key])}


def _schema_version(database: Path) -> int | None:
    """The version mile201 writes into its database. An update has to raise it when the format changes."""
    with contextlib.suppress(sqlite3.Error), contextlib.closing(
            sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=5)) as connection:
        return connection.execute("PRAGMA user_version").fetchone()[0]
    return None


def _stay_up(evidence: dict, shell) -> dict:
    """Ready for a moment is not enough: the app must keep its runtime."""
    deadline = time.monotonic() + STEADY_SECONDS
    while True:
        _require(not shell.closed(), "Die aktivierte Fixture-Shell hat sich nach dem Start beendet.")
        runtime = None
        with contextlib.suppress(OSError, ValueError, DesktopRuntimeError):  # The file may be replaced right now.
            runtime = _local_json(evidence["workspace"] / RUNTIME_STATE)
        _require(runtime is None or (runtime.get("status"), runtime.get("instance_id")) == ("running", evidence["instance_id"]),
                 f"Die Laufzeit war nach {evidence['seconds']} s bereit und wurde kurz darauf beendet.")
        if runtime is not None and time.monotonic() >= deadline:
            return evidence
        _require(time.monotonic() < deadline + 5, "Der Laufzeitstatus ist nach dem Start nicht mehr lesbar.")
        time.sleep(0.25)


def _read_ready(package: FixturePackage, family: str, shell, timeout: int) -> dict:
    expected = {"schema": PUBLIC_WORKSPACE, "package_version": package.version,
                "index_sha256": package.index_sha256, "host_commit": package.host_commit}
    started = time.monotonic()
    while time.monotonic() < started + timeout:
        _require(not shell.closed(), "Die aktivierte Fixture-Shell hat sich vor Readiness beendet.")
        for location, workspace in _workspaces(family).items():
            try:
                marker = _local_json(workspace / PUBLIC_MARKER)
                runtime = _local_json(workspace / RUNTIME_STATE)
                if marker == expected and runtime.get("status") == "running" and runtime.get("runtime_id") == "mile201":
                    ports = _ports(runtime)
                    if all(_tcp_open(port) for port in ports) and _health(runtime["runtime_url"]):
                        _require(isinstance(runtime.get("instance_id"), str) and bool(runtime["instance_id"]),
                                 "Der Runtime-Instanzbeleg fehlt.")
                        return _stay_up({
                            "instance_id": runtime["instance_id"], "ports": ports, "workspace": workspace,
                            "location": location, "database": os.stat(workspace / DATABASE).st_ino,
                            "seconds": round(time.monotonic() - started, 1)}, shell)
            except (OSError, ValueError, DesktopRuntimeError):
                pass
        time.sleep(0.25)
    observed = {name: _observed(path, expected) for name, path in _workspaces(family).items() if path.is_dir()}
    raise CycleError("Die aktivierte Shell lieferte keinen bestätigten Health- und Generationsbeleg. "
                     f"Gefunden: {json.dumps(observed)}.")


def _close(shell, evidence: dict | None, timeout: int):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        # Closing the app window leads back to the start page. Only closing that one ends the app.
        shell.request_close()
        if shell.closed():
            if evidence is None:
                # Without an admitted generation the attached shell's exit
                # can be confirmed, but a different runtime must not be stopped.
                return
            state = _local_json(evidence["workspace"] / RUNTIME_STATE)
            if (state.get("instance_id") == evidence["instance_id"] and state.get("status") == "stopped"
                    and not any(_tcp_open(port) for port in evidence["ports"])):
                return
        time.sleep(0.25)
    raise CycleError("Shell-Ende und geschlossene Fixture-Ports konnten nicht bestätigt werden.")


# Run only after an owned fixture has stopped. Use the same public host API and
# dependencies as the package, without pairing a device or running migrations.
# The app has already started through Windows, served its own backend and closed.
# This separate client reads only the installed host's storage API. Importing the
# web application here would depend on its native packages and its architecture.
_RECORD_CHECK = """
import hashlib, json, sys, types
from pathlib import Path
archive, database, action, inode, expected = sys.argv[1:]
source = Path(archive)
if source.resolve(strict=True) != source or hashlib.sha256(source.read_bytes()).hexdigest() != expected:
    sys.exit(6)
package = types.ModuleType("mile201")
package.__path__ = [str(source / "src/mile201")]
sys.modules["mile201"] = package
from mile201.db import Mile201DB
for name, module in tuple(sys.modules.items()):
    if name.startswith("mile201.") and Path(module.__file__) != source / "src" / (name.replace(".", "/") + ".py"):
        sys.exit(4)
target = Path(database)
if target.resolve(strict=True) != target or target.stat().st_nlink != 1 or target.stat().st_ino != int(inode):
    sys.exit(5)
key, value = json.load(sys.stdin)
db = Mile201DB(db_path=database)
if action == 'seed':
    if db.get_kv(key) is not None:
        sys.exit(2)
    db.set_kv(key, value)
if db.get_kv(key) != value:
    sys.exit(3)
print('record-ok')
"""


def _check_record(python: Path, archive: Path, database: Path, record: tuple[str, str], *, seed: bool,
                  host_sha256: str | None = None) -> None:
    before = database.stat()
    digest = hashlib.sha256(archive.read_bytes()).hexdigest() if host_sha256 is None else host_sha256
    try:
        result = subprocess.run(
            [str(python), "-I", "-S", "-B", "-c", _RECORD_CHECK, str(archive), str(database), "seed" if seed else "read",
             str(before.st_ino), digest],
            cwd=python.parent, input=json.dumps(record).encode("ascii"), stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, timeout=30,
            env={key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP") if key in os.environ},
        )
    except subprocess.TimeoutExpired as error:
        raise CycleError("Prüfdatensatz nicht bestätigt. Zeitüberschreitung beim Paketprozess.") from error
    except OSError as error:
        code = getattr(error, "winerror", None)
        reason = f"winerror={code}" if isinstance(code, int) else f"errno={error.errno}"
        raise CycleError(f"Prüfdatensatz nicht bestätigt. Betriebssystemfehler beim Paketprozess ({reason}).") from error
    except subprocess.SubprocessError as error:
        raise CycleError("Prüfdatensatz nicht bestätigt. Paketprozess meldet SubprocessError.") from error
    _require(result.returncode == 0, f"Prüfdatensatz nicht bestätigt. Paketprozess meldet Exit {result.returncode}.")
    _require(result.stdout.strip() == b"record-ok", "Unbekannte Rückmeldung beim Prüfdatensatz.")
    _require(os.path.samestat(before, database.stat()), "Datenbank während der Prüfung des Prüfdatensatzes ersetzt.")


def _probe_fixture(package: FixturePackage, staged: Path, root: Path, owned: dict, evidence: dict,
                   record: tuple[str, str], *, seed: bool) -> None:
    family = owned["family"]
    _require(FIXTURE.fullmatch(package.name) is not None
             and re.fullmatch(re.escape(package.name) + r"_[a-z0-9]+", family, re.I) is not None
             and win.registrations(package.name) == [owned] and root.name.casefold() == owned["full_name"].casefold(),
             "Die Registrierung oder das Paketverzeichnis der Fixture hat gewechselt.")
    workspace = _workspaces(family)["package"]
    _require(evidence["location"] == "package" and evidence["workspace"] == workspace,
             "Die Datenprüfung ist auf LocalState der eigenen Fixture begrenzt.")
    database = _file(_package_child(_local_app_data(), f"Packages/{family}/LocalState/{WORKSPACE}/{DATABASE}"))
    _require(database == workspace / DATABASE and database.stat().st_ino == evidence["database"],
             "Die Datenbank der Fixture hat gewechselt.")
    for suffix in ("-wal", "-shm", "-journal"):
        sidecar = database.with_name(database.name + suffix)
        if os.path.lexists(sidecar):
            _file(sidecar)
    runtime = _package_child(root, "ocean-runtime")
    python = _package_child(runtime, "python/python.exe")
    host = _package_child(runtime, desktop_artifacts.HOST_ARCHIVE)
    index = _package_child(runtime, desktop_artifacts.INDEX).read_bytes()
    _require(hashlib.sha256(index).hexdigest() == package.index_sha256
             and hashlib.sha256(host.read_bytes()).hexdigest() == json.loads(index)["host_archive_sha256"],
             "Der Host der installierten Fixture stimmt nicht mit dem Paket überein.")
    with zipfile.ZipFile(staged) as signed:
        _require(python.read_bytes() == signed.read("ocean-runtime/python/python.exe"),
                 "Der Interpreter stimmt nicht mit dem geprüften Paket überein.")
    _require(database.stat().st_ino == evidence["database"], "Die Fixture-Datenbank ist nicht mehr dieselbe.")
    _check_record(Path(sys.executable), host, database, record, seed=seed,
                  host_sha256=json.loads(index)["host_archive_sha256"])


def apply_cycle(a: FixturePackage, b: FixturePackage, *, target: str, signtool: Path, timeout: int,
                report: dict) -> None:
    _require(os.name == "nt" and target.casefold() == platform.node().casefold(),
             "Das ausdrücklich autorisierte frische Windows-Ziel stimmt nicht mit diesem Host überein.")
    _require(FIXTURE.fullmatch(a.name) is not None, "Installationsprüfungen sind auf OPEN201-Fixture-Identitäten begrenzt.")
    local = _local_app_data()
    _require(not os.path.lexists(local / APP_DATA)
             and not any((local / "Packages").glob(a.name + "_*")),
             "Auf diesem Konto liegen bereits App-Daten. Die Prüfung benötigt ein frisches Windows-Konto.")
    _require(not win.registrations(a.name) and not win.registrations(a.name, all_users=True),
             "Für diese Fixture ist bereits eine Registrierung oder bereitgestellte Paketversion vorhanden.")
    report["phase"] = "cycle"
    report["steps"] = []
    with tempfile.TemporaryDirectory(prefix="mile201-msix-fixture-") as temporary:
        # TEMP can be a short name such as RUNNER~1, which the path check refuses as a detour.
        staged_a, staged_b = (Path(temporary).resolve() / label for label in ("A.msix", "B.msix"))
        for package, target_path in ((a, staged_a), (b, staged_b)):
            shutil.copyfile(package.path, target_path)
        with win.locked_package(staged_a), win.locked_package(staged_b):
            _require(preflight(_inspect(staged_a, a.sha256), _inspect(staged_b, b.sha256),
                               name=a.name, publisher=a.publisher, signtool=signtool)["status"] == "verified",
                     "Die für die Installation kopierten Pakete bestehen die Signaturprüfung nicht.")
            _require(not win.registrations(a.name) and not win.registrations(a.name, all_users=True),
                     "Die Fixture wurde während des Vorchecks bereits registriert.")
            record = ("msix.fixture." + secrets.token_hex(16), secrets.token_hex(32))
            owned = family = previous = first = evidence = None
            safe_to_remove = True
            try:
                for label, package, path in (("A", a, staged_a), ("B", b, staged_b)):
                    if owned is not None:
                        _require(win.registrations(a.name) == [owned], "Die aktive Fixture-Registrierung hat gewechselt.")
                    report["os_registration_mutation_attempted"] = True
                    if report["os_registration_mutated"] is False:
                        report["os_registration_mutated"] = None
                    win.add(path)
                    owned = _registration(package, family)
                    report["os_registration_mutated"] = True
                    family = owned["family"]
                    safe_to_remove = False
                    shell = win.OwnedShell(win.activate(family + "!" + package.app_id), owned["full_name"],
                                           package.executable)
                    evidence = None
                    try:
                        evidence = _read_ready(package, family, shell, timeout)
                        _require(previous != evidence["instance_id"], "Die zweite Generation hat dieselbe Runtime-Instanz gemeldet.")
                        previous = evidence["instance_id"]
                        data = report.setdefault("data", {"location": evidence["location"]})
                    finally:
                        try:
                            _close(shell, evidence, timeout)
                            safe_to_remove = True
                        finally:
                            shell.release()
                    if label == "A":
                        first = evidence
                    else:
                        data["kept_after_update"] = False
                        _require(evidence["workspace"] == first["workspace"] and evidence["database"] == first["database"],
                                 "Das Update hat den Arbeitsbereich oder die Datenbank der Fixture ersetzt.")
                    _probe_fixture(package, path, shell.package_root, owned, evidence, record, seed=label == "A")
                    if label == "B":
                        data["kept_after_update"] = True
                    report["steps"].append({"generation": label, "version": package.version, "health": "ok",
                                            "record_probe": "isolated-client-installed-host-api",
                                            "seconds_to_ready": evidence["seconds"],
                                            "database_schema": _schema_version(evidence["workspace"] / DATABASE),
                                            "native_shell_closed": True, "both_runtime_ports_closed": True})
            finally:
                if family is not None:
                    report["data_locations_seen"] = [name for name, path in _workspaces(family).items() if path.exists()]
                if owned is not None and safe_to_remove:
                    _require(win.registrations(a.name) == [owned], "Fremde oder geänderte Registrierung bleibt unangetastet.")
                    win.remove(owned["full_name"])
                    _require(not win.registrations(a.name),
                             "Die Deinstallation für das aktuelle Fixture-Konto konnte nicht bestätigt werden.")
                    report["fixture_registration_removed"] = True
                    if first is not None:
                        report["data"]["kept_after_uninstall"] = os.path.lexists(first["workspace"] / DATABASE)
                    remaining = win.registrations(a.name, all_users=True)
                    if remaining:
                        report["remaining_all_users_package_states"] = sorted({
                            state for package in remaining for state in package["user_states"]
                        })
                        raise CycleError("Die Benutzerregistrierung wurde entfernt. Der systemweite Paketkatalog "
                                         "meldet noch Einträge zur Fixture.")
                elif owned is not None:
                    report["fixture_cleanup_unconfirmed"] = True


def _message(error: Exception) -> str:
    """A failed close must not hide why the app was closed."""
    earlier = error.__context__
    return f"{earlier} {error}" if isinstance(earlier, CycleError) else str(error)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Prüft ein signiertes A/B-MSIX-Paar für eine frische OPEN201-Fixture.")
    for label in ("a", "b"):
        parser.add_argument(f"--package-{label}", type=Path, required=True)
        parser.add_argument(f"--sha256-{label}", required=True)
    parser.add_argument("--fixture-name", required=True)
    parser.add_argument("--publisher", required=True)
    parser.add_argument("--signtool", type=Path, required=True)
    parser.add_argument("--apply", action="store_true", help="Nur auf einem ausdrücklich autorisierten frischen Windows-Ziel")
    parser.add_argument("--target-host", help="Exakter lokaler Hostname der freigegebenen Testmaschine")
    parser.add_argument("--timeout", type=int, default=120)
    args = parser.parse_args(argv)
    if (args.apply and not args.target_host) or not 1 <= args.timeout <= 300:
        parser.error("--apply benötigt --target-host. --timeout akzeptiert 1 bis 300 Sekunden.")
    report = {"schema": SCHEMA, "phase": "preflight", "status": "held", "os_registration_mutated": False}
    try:
        _require(os.name == "nt", "Die Signaturprüfung benötigt Windows.")
        with win.locked_package(_file(args.package_a)), win.locked_package(_file(args.package_b)):
            a = _inspect(args.package_a, args.sha256_a)
            b = _inspect(args.package_b, args.sha256_b)
            report = preflight(a, b, name=args.fixture_name, publisher=args.publisher, signtool=args.signtool)
        if args.apply and report["status"] == "verified":
            apply_cycle(a, b, target=args.target_host, signtool=args.signtool, timeout=args.timeout, report=report)
            report["status"] = "passed"
    except (CycleError, DesktopRuntimeError, desktop_artifacts.DesktopArtifactError, win.WindowsProbeError) as error:
        report.update(status="held", error=_message(error))
    except (RuntimeError, ValueError, TypeError, OSError, KeyError, zipfile.BadZipFile,
            ElementTree.ParseError, subprocess.SubprocessError) as error:
        report.update(status="held", error=f"Nativer Prüfschritt fehlgeschlagen ({type(error).__name__}).")
    print(json.dumps(report, sort_keys=True))
    return 2 if report["status"] == "held" else 0


if __name__ == "__main__":
    raise SystemExit(main())
