"""Workspace Python environment for the OCEAN host runtime (``ocean env``).

``ocean up`` installs no Python packages, yet the mile201 host needs FastAPI,
Pydantic and Uvicorn in the interpreter it is started with. This module builds
``<workspace>/pyenv`` (stdlib ``venv``) from a **hash-locked** requirements file:

* the lock is plain data -- ``name==version --hash=sha256:...`` lines, flat for the
  target platform, no URLs, no index options, no environment markers; anything else is
  an error with its line number;
* the lock file itself is bound to an expected SHA-256 given on the command line, and pip
  never reads it: it reads a canonical copy written from the parsed entries only;
* locked host requirements install with ``--require-hashes --only-binary=:all:`` and without
  caller pip configuration; resolved Python modules build from tracked-file copies with the
  hash-locked backends, then install from local hashed wheels with no dependencies or index;
  build markers use the selected base interpreter, local ``backend-path`` values are refused,
  and build HOME/TEMP stay in the workspace;
* apply and verify run an offline dependency check in the target interpreter before
  accepting an environment or writing a receipt. Normal runtime lookups do not run pip;
* the default is a dry run; only ``--apply`` creates the environment and may touch the network
  (or, with ``--wheelhouse``, a local directory only);
* an environment that was not created here is never modified or deleted, and a failed run
  removes only the directory it created itself; a build that was killed leaves its own
  marker, so the next ``--apply`` rebuilds it, while a directory without that marker stays
  untouched.

``up``/``start`` use the environment only when its receipt is present and consistent
(:func:`workspace_python`); otherwise they keep using the interpreter that runs the installer.
They check the receipt only: ``--verify`` compares locked distributions by names and versions, and
composition modules by placement commit, wheel hash, distribution metadata, installed version and
the installed bytes for each file in the recorded wheel; a name installed twice is a deviation, and
pip, setuptools and wheel are compared only if the lock lists them.

Every interpreter call runs with ``-I``. That isolates the caller's environment variables and user site, but not
what the base interpreter itself loads at start-up: its ``sitecustomize``/``usercustomize``, ``.pth`` files, the
``._pth`` file of an embeddable Python and the ``pyvenv.cfg`` of a venv. A base interpreter that is not trusted
is therefore outside what this module protects against.
"""

from __future__ import annotations

import codecs
import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from dataclasses import dataclass
from datetime import datetime, timezone
from email.parser import Parser
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import urlsplit

from tools.fetch_place import FetchError, verify_bound_provider, verify_fetched_workspace_module
from tools.gui_release import GuiReleaseError, verify_installed_gui
from tools.install_binding import INSTALL_SCHEMA, binding_for_runtime
from tools.module_binding import bound_module_dir

ENV_DIR = "pyenv"
RECEIPT = "ocean-pyenv.receipt.json"
LOCK_COPY = "ocean-pyenv.lock.txt"
# Written first by --apply: marks a directory as this tool's own build until the receipt exists.
BUILDING = "ocean-pyenv.building.json"
RECEIPT_SCHEMA = "open-ocean.pyenv-receipt.v1"
BUILDING_SCHEMA = "open-ocean.pyenv-building.v1"
INSTALL_STATE = "ocean.install.json"
MODULE_LOCK = "ocean-pyenv.modules.lock.txt"
MODULE_WHEELS = "ocean-module-wheels"
MODULE_BUILD = "ocean-module-build"
INSTALL_TIMEOUT_SECONDS = 1800
# Present in a fresh venv without being part of a lock.
_TOOLING = {"pip", "setuptools", "wheel"}

_SHA256 = re.compile(r"[0-9a-f]{64}")
# pip (25.0.1, measured): a name ending in "-" or "." and a version ending in anything but a letter or digit are
# invalid requirements; a tab before the first --hash is no separator (the requirement is split at spaces only),
# while a tab between two hashes is (that part goes through shlex).
_REQUIREMENT = re.compile(
    r"(?P<name>[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9_])?)==(?P<version>[A-Za-z0-9](?:[A-Za-z0-9._+!-]*[A-Za-z0-9])?)"
    r"(?P<hashes> +--hash=sha256:[0-9a-f]{64}(?:[ \t]+--hash=sha256:[0-9a-f]{64})*)"
)
_HASH = re.compile(r"--hash=sha256:([0-9a-f]{64})")
_PYTHON_HEADER = re.compile(r"#\s*ocean-python:\s*(\d+\.\d+)\s*")
# What str.splitlines() splits on besides LF/CR (CR is refused earlier): VT, FF, FS, GS, RS, NEL, LS, PS.
_FOREIGN_BREAKS = re.compile("[\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029]")
# pip decodes a file with the encoding named by `coding[:=]<name>` in a comment on line 1 or 2 (pip/_internal/req/req_file.py).
_PEP263_CODING = re.compile(rb"coding[:=]\s*([-\w.]+)")


class PyenvError(RuntimeError):
    """Exit code 2: unusable input, 3: refused, 4: install or verification failed."""

    def __init__(self, message: str, *, exit_code: int = 3) -> None:
        super().__init__(message)
        self.exit_code = exit_code


@dataclass(frozen=True)
class Lock:
    sha256: str  # of the raw lock file: the binding to the caller
    canonical: bytes  # what pip reads: only the parsed requirements
    requirements: dict[str, str]  # normalized name -> version
    python: str | None  # "3.12" from an optional "# ocean-python: 3.12" header


@dataclass(frozen=True)
class ModuleSource:
    catalog_id: str
    path: Path
    source_commit: str
    repository: str
    placement_method: str
    build_requirements: tuple[str, ...]


def _normalize(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def read_lock(path: Path, expected_sha256: str) -> Lock:
    expected = expected_sha256.strip().lower()
    if not _SHA256.fullmatch(expected):
        raise PyenvError("--lock-sha256 muss ein SHA-256 aus 64 Hexzeichen sein.", exit_code=2)
    try:
        data = Path(path).read_bytes()
    except OSError as exc:
        raise PyenvError(f"Die Lock-Datei ist nicht lesbar: {path}", exit_code=2) from exc
    actual = hashlib.sha256(data).hexdigest()
    crlf = b"\r\n" in data
    if actual != expected:
        hint = " Die Datei hat CRLF-Zeilenenden; ein Checkout mit Zeilenend-Umwandlung ändert die Bytes." if crlf else ""
        raise PyenvError(f"Der SHA-256 der Lock-Datei stimmt nicht (erwartet {expected}, gefunden {actual}).{hint}")
    if b"\r" in data:
        first = data.index(b"\r")
        number = data.count(b"\n", 0, first) + 1
        what = "CRLF-Zeilenenden" if data[first + 1 : first + 2] == b"\n" else "einen einzelnen Wagenrücklauf (CR) ohne LF"
        raise PyenvError(
            f"Die Lock-Datei hat {what}; erlaubt sind nur LF-Zeilenenden (erster Wagenrücklauf in Zeile {number}).",
            exit_code=2,
        )
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PyenvError("Die Lock-Datei ist kein UTF-8-Text.", exit_code=2) from exc
    _refuse_foreign_coding(data)
    entries, python = _parse_lock(text)
    requirements = {_normalize(name): version for name, version, _hashes in entries}
    return Lock(actual, _canonical_lock(entries), requirements, python)


def _refuse_foreign_coding(data: bytes) -> None:
    """pip would decode the file with a declared encoding other than UTF-8; this reader never does."""
    for number, line in enumerate(data.split(b"\n")[:2], start=1):
        found = _PEP263_CODING.search(line) if line[:1] == b"#" else None
        if found is None:
            continue
        declared = found.group(1).decode("ascii")
        try:
            known = codecs.lookup(declared).name
        except LookupError:
            known = None
        if known != "utf-8":
            raise PyenvError(
                f"Lock-Datei Zeile {number}: die Kodierungszeile {declared!r} (PEP 263) wird von pip anders "
                "gelesen; erlaubt ist nur utf-8, sonst keine Kodierungsangabe.",
                exit_code=2,
            )


def _read_install_state(workspace: Path) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    path = Path(workspace) / INSTALL_STATE
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return [], []
    except OSError as exc:
        raise PyenvError(f"Der installierte Komponentenstand ist nicht lesbar: {path}") from exc
    try:
        install = json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise PyenvError("Der installierte Komponentenstand ist kein gültiges UTF-8-JSON.") from exc
    if not isinstance(install, dict) or install.get("schema") != INSTALL_SCHEMA:
        raise PyenvError("Der installierte Komponentenstand hat ein unbekanntes Schema.")
    if install.get("workspace") != str(Path(workspace).resolve()):
        raise PyenvError("Der installierte Komponentenstand gehört zu einem anderen Workspace.")
    if binding_for_runtime(install, raw, workspace) is None:
        raise PyenvError("Der installierte Komponentenstand ist nicht an diesen Host und Workspace gebunden.")
    transaction = (install.get("plan") or {}).get("transaction") or {}
    components, fetches = transaction.get("components"), transaction.get("fetch", [])
    if not isinstance(components, list) or not isinstance(fetches, list):
        raise PyenvError("Der installierte Komponentenstand enthält keine lesbare Auflösung.")
    return components, fetches


def _build_requirements(pyproject: Path) -> tuple[str, ...]:
    try:
        try:
            import tomllib
        except ImportError:  # Python 3.10; pip vendors TOML for its own PEP 517 reader.
            from pip._vendor import tomli as tomllib
        document = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (ImportError, OSError, UnicodeError, ValueError) as exc:
        raise PyenvError(f"Die Build-Konfiguration ist nicht lesbar: {pyproject.name}.") from exc
    build_system = document.get("build-system") if isinstance(document, dict) else None
    requires = build_system.get("requires") if isinstance(build_system, dict) else None
    if not isinstance(requires, list) or any(not isinstance(item, str) for item in requires):
        raise PyenvError(f"{pyproject.name} muss build-system.requires als Stringliste deklarieren.")
    backend_path = build_system.get("backend-path", [])
    if not isinstance(backend_path, list) or any(not isinstance(item, str) or not item for item in backend_path):
        raise PyenvError(f"{pyproject.name} muss build-system.backend-path als Stringliste deklarieren.")
    if backend_path:
        raise PyenvError(f"{pyproject.name} verwendet backend-path; lokale Build-Backends sind nicht zugelassen.")
    return tuple(requires)


def module_sources(
    workspace: Path, components: list[dict[str, Any]] | None = None,
) -> list[ModuleSource]:
    """Return Python checkouts from the bound composition after rechecking their placement pins."""
    workspace = Path(workspace).resolve()
    fetches: list[dict[str, Any]] = []
    if components is None:
        components, fetches = _read_install_state(workspace)
    else:
        _installed_components, fetches = _read_install_state(workspace)
    sources: list[ModuleSource] = []
    seen: set[str] = set()
    for component in components:
        if not isinstance(component, dict) or component.get("kind") != "module":
            continue
        if component.get("status") != "resolved":
            if component.get("requirement") != "optional":
                ref = component.get("ref") or "unbekannt"
                raise PyenvError(f"Pflichtmodul {ref} ist nicht aufgelöst.")
            continue
        detail = component.get("detail")
        if not isinstance(detail, dict):
            raise PyenvError("Ein aufgelöstes Modul hat keine Komponentenbelege.")
        ref = component.get("ref")
        catalog_id = detail.get("catalog_id")
        if not isinstance(catalog_id, str) or not catalog_id:
            catalog_id = ref.split(":", 1)[-1] if isinstance(ref, str) else ""
        if not catalog_id or catalog_id in seen:
            raise PyenvError("Der installierte Komponentenstand enthält eine fehlende oder doppelte Modul-ID.")
        seen.add(catalog_id)
        raw_path = detail.get("local_path")
        archive_component = "archive_sha256" in detail
        binding = detail.get("binding")
        fetch_detail = next((
            item.get("detail") for item in fetches
            if isinstance(item, dict) and item.get("ref") == ref and isinstance(item.get("detail"), dict)
        ), {})
        if archive_component:
            source_commit = detail.get("source_commit")
            archive_sha256 = detail.get("archive_sha256")
            if not isinstance(raw_path, str) or not raw_path:
                raise PyenvError(f"Das Nicht-Python-Archiv {catalog_id} hat kein verifiziertes Placement-Verzeichnis.")
            if (
                not isinstance(source_commit, str) or not _is_sha(source_commit)
                or not isinstance(archive_sha256, str) or not _SHA256.fullmatch(archive_sha256)
            ):
                raise PyenvError(f"Das Nicht-Python-Archiv {catalog_id} hat keinen gültigen Commit- und Archiv-Pin.")
            if (
                not isinstance(fetch_detail, dict)
                or fetch_detail.get("dest") != raw_path
                or fetch_detail.get("source_commit") != source_commit
                or fetch_detail.get("archive_sha256") != archive_sha256
            ):
                raise PyenvError(f"Das Nicht-Python-Archiv {catalog_id} weicht vom Fetch-Placement-Beleg ab.")
            try:
                verify_installed_gui(Path(raw_path), source_commit, archive_sha256)
            except (GuiReleaseError, OSError, TypeError, ValueError) as exc:
                raise PyenvError(
                    f"Das Nicht-Python-Archiv {catalog_id} ist nicht mehr am verifizierten Placement-Pin: {exc}"
                ) from exc
            continue

        if binding is not None and not isinstance(binding, dict):
            raise PyenvError(f"Das Modul {catalog_id} hat einen ungültigen Provider-Beleg.")
        if not isinstance(raw_path, str) or not raw_path:
            raise PyenvError(f"Das aufgelöste Modul {catalog_id} hat kein verifiziertes Placement-Verzeichnis.")
        candidate = Path(raw_path)
        try:
            if isinstance(binding, dict):
                placement_method = "bound-provider-v2"
                path = bound_module_dir(component, catalog_id, workspace / "modules")
                proof = verify_bound_provider(path, binding)
                if proof != binding.get("verification"):
                    raise FetchError("the placement proof differs from the pinned provider binding")
                commit = proof.get("head")
                repository = proof.get("repository")
            else:
                placement_method = "workspace-module-fetch"
                commit = detail.get("source_commit") or fetch_detail.get("sha")
                repository = detail.get("repository") or fetch_detail.get("repository")
                if not isinstance(commit, str) or not isinstance(repository, str):
                    raise FetchError("the placement has no pinned repository and source commit")
                path = candidate.resolve(strict=True)
                proof = verify_fetched_workspace_module(path, workspace, catalog_id, repository, commit)
                recorded = detail.get("verification") or fetch_detail.get("verification")
                if recorded is not None and proof != recorded:
                    raise FetchError("the placement proof differs from the installed component record")
            if not isinstance(commit, str) or not _is_sha(commit):
                raise FetchError("the placement source commit is not a full SHA")
            if not (path / "pyproject.toml").is_file():
                raise PyenvError(
                    f"Das Modul {catalog_id} hat kein installierbares pyproject.toml und keinen verifizierten Archivbeleg."
                )
            requirements = _build_requirements(path / "pyproject.toml")
        except PyenvError:
            raise
        except (FetchError, OSError, ValueError, TypeError) as exc:
            raise PyenvError(f"Das Python-Modul {catalog_id} ist nicht mehr am verifizierten Placement-Pin: {exc}") from exc
        sources.append(ModuleSource(catalog_id, path, commit, str(repository), placement_method, requirements))
    return sources


def _is_sha(value: str) -> bool:
    return re.fullmatch(r"[0-9a-f]{40}", value) is not None


def _python_marker_environment(python: Path) -> dict[str, str]:
    code = (
        "from pip._vendor.packaging.markers import default_environment; import json; "
        "print(json.dumps(default_environment()))"
    )
    try:
        done = subprocess.run(
            [str(python), "-I", "-c", code], capture_output=True, text=True, timeout=60,
        )
        environment = json.loads(done.stdout)
        if done.returncode != 0 or not isinstance(environment, dict) or not all(
            isinstance(key, str) and isinstance(value, str) for key, value in environment.items()
        ):
            raise ValueError("unexpected marker environment")
        return environment
    except (OSError, subprocess.TimeoutExpired, ValueError, TypeError) as exc:
        raise PyenvError("Die Marker-Umgebung des Ziel-Python ist nicht lesbar.") from exc


def _validate_tray_lock(lock: Lock, modules: list[ModuleSource], platform: str) -> None:
    """Reject the server lock before a desktop install downloads wheels or replaces an environment."""
    if not any(item.catalog_id == "ellmos-tray" for item in modules):
        return
    try:
        from pip._vendor.packaging.requirements import Requirement
    except ImportError as exc:
        raise PyenvError("pip kann die Desktop-Anforderungen nicht lesen.") from exc
    backends = {
        "win32": ("pywin32-ctypes",),
        "darwin": ("pyobjc-core", "pyobjc-framework-cocoa", "pyobjc-framework-quartz"),
        "linux": ("jeepney", "secretstorage", "python-xlib"),
    }
    if platform not in backends:
        raise PyenvError(f"Kein Desktop-Profil für {platform}.", exit_code=3)
    missing = []
    for spec in ("keyring>=25,<26", "pillow>=10", "pystray>=0.19.5", *backends[platform]):
        requirement = Requirement(spec)
        version = lock.requirements.get(_normalize(requirement.name))
        if version is None or not requirement.specifier.contains(version):
            missing.append(spec)
    if missing:
        raise PyenvError(
            f"Der Desktop-Lock für {platform} fehlt oder ist unvollständig. Benötigt werden "
            + ", ".join(missing) + ".", exit_code=3,
        )


def _missing_build_requirements(
    lock: Lock, modules: list[ModuleSource], python: Path,
) -> list[str]:
    try:
        from pip._vendor.packaging.requirements import Requirement
        from pip._vendor.packaging.version import Version
    except ImportError as exc:  # pragma: no cover - pip is required to create the environment
        raise PyenvError("pip kann seine PEP 508 Build-Anforderungen nicht lesen.") from exc
    marker_environment = _python_marker_environment(python) if modules else {}
    missing: set[str] = set()
    for module in modules:
        for raw in module.build_requirements:
            try:
                requirement = Requirement(raw)
            except Exception as exc:
                raise PyenvError(f"Build-Anforderung des Moduls {module.catalog_id} ist ungültig: {raw!r}.") from exc
            if requirement.marker is not None and not requirement.marker.evaluate(environment=marker_environment):
                continue
            name = _normalize(requirement.name)
            version = lock.requirements.get(name)
            if version is None:
                missing.add(f"{requirement}")
            elif requirement.specifier and not requirement.specifier.contains(Version(version), prereleases=True):
                missing.add(f"{requirement} (Lock pinnt {requirement.name}=={version})")
    return sorted(missing)


def _lock_error(number: int, reason: str, line: str) -> PyenvError:
    return PyenvError(f"Lock-Datei Zeile {number}: {reason}: {line.strip()[:80]!r}", exit_code=2)


def _parse_lock(text: str) -> tuple[list[tuple[str, str, tuple[str, ...]]], str | None]:
    """Strict: blank lines, comments, and `name==version --hash=sha256:<hex>...`; a backslash as the
    last character of a line may continue a requirement only. Options, URLs, -r/-c, markers, foreign
    line separators and a backslash followed by white space are errors."""
    entries: list[tuple[str, str, tuple[str, ...]]] = []
    seen: set[str] = set()
    python = None
    pending: list[str] = []
    start = first = 0
    lines = text.split("\n")
    if lines[-1] == "":
        lines.pop()
    for number, raw in enumerate(lines, start=1):
        # pip splits lines with str.splitlines(): these characters would end a line for pip but not for us.
        if _FOREIGN_BREAKS.search(raw):
            raise _lock_error(number, "unzulässiges Zeilentrennzeichen (nur LF trennt Zeilen)", raw)
        line = raw.strip()
        # A continuation is a backslash as the very last character, as in pip; a backslash followed by
        # white space is not one for pip, so it is refused instead of being read as one.
        if raw != raw.rstrip() and raw.rstrip().endswith("\\"):
            raise _lock_error(number, "Backslash gefolgt von Leerraum am Zeilenende", raw)
        continued = raw.endswith("\\")
        if pending:
            if not line or line.startswith("#"):
                raise _lock_error(number, "die Fortsetzungszeile setzt die Anforderung nicht fort", raw)
        elif not line:
            continue
        elif line.startswith("#"):
            if continued:
                raise _lock_error(number, "Fortsetzung an einer Kommentarzeile", raw)
            header = _PYTHON_HEADER.fullmatch(line)
            if header:
                python = header.group(1)
            continue
        else:
            start, first = number, raw
        # pip joins the pieces as they are (only the backslash goes): "foo==1.0\\" + "--hash=..." is one word for pip.
        pending.append(raw[:-1] if continued else raw)
        if continued:
            continue
        match = _REQUIREMENT.fullmatch("".join(pending).strip())
        pending = []
        if match is None:
            raise _lock_error(
                start,
                "erlaubt sind nur 'name==version --hash=sha256:<hex>' (keine Optionen, URLs, -r/-c oder Marker)",
                first,
            )
        if _normalize(match["name"]) in seen:
            raise _lock_error(start, "Paket doppelt", first)
        seen.add(_normalize(match["name"]))
        entries.append((match["name"], match["version"], tuple(_HASH.findall(match["hashes"]))))
    if pending:
        raise _lock_error(start, "Fortsetzung ohne Folgezeile", first)
    if not entries:
        raise PyenvError("Die Lock-Datei enthält keine Pakete.", exit_code=2)
    return entries, python


def _canonical_lock(entries: list[tuple[str, str, tuple[str, ...]]]) -> bytes:
    """The only lock pip reads: one requirement per line, nothing else."""
    lines = []
    for name, version, hashes in entries:
        line = f"{name}=={version} " + " ".join(f"--hash=sha256:{digest}" for digest in hashes)
        if not _REQUIREMENT.fullmatch(line):
            raise PyenvError(f"Kein gültiger Lock-Eintrag: {line[:80]!r}", exit_code=2)
        lines.append(line)
    return ("\n".join(lines) + "\n").encode("ascii")


def _env_python(env_dir: Path) -> Path:
    return env_dir / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def _base_python(env_dir: Path) -> Path:
    """Recover the original interpreter from this owned venv before a safe rebuild."""
    try:
        values = {}
        for line in (env_dir / "pyvenv.cfg").read_text(encoding="utf-8").splitlines():
            key, separator, value = line.partition("=")
            if separator:
                values[key.strip().lower()] = value.strip()
    except OSError as exc:
        raise PyenvError(f"Die Basis-Python-Version von {env_dir} ist nicht lesbar: {exc}", exit_code=4) from exc
    executable = values.get("executable")
    if executable:
        candidate = Path(executable)
        if candidate.is_file():
            return candidate
    home = values.get("home")
    if home:
        directory = Path(home)
        names = ("python.exe", "python", "python3") if os.name == "nt" else ("python3", "python")
        for name in names:
            candidate = directory / name
            if candidate.is_file():
                return candidate
    raise PyenvError(f"Die Basis-Python-Version von {env_dir} ist nicht mehr ausführbar.", exit_code=4)


def _probe_version(python: Path) -> str:
    try:
        done = subprocess.run(
            [str(python), "-I", "-c", "import sys; print('%d.%d' % sys.version_info[:2])"],
            capture_output=True, text=True, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PyenvError(f"Der Python-Interpreter ist nicht ausführbar: {python}", exit_code=2) from exc
    if done.returncode != 0 or not re.fullmatch(r"\d+\.\d+", done.stdout.strip()):
        raise PyenvError(f"Der Python-Interpreter liefert keine Version: {python}", exit_code=2)
    return done.stdout.strip()


def _installed(python: Path) -> dict[str, list[str]]:
    """Normalized name -> every installed version of it (two dist-info of one name are two entries)."""
    code = (
        "import importlib.metadata as m, json, os, sys; "
        # A link can put one folder on sys.path twice (platlibdir=lib64: lib64 -> lib); that is no duplicate.
        "folders = list(dict.fromkeys(os.path.realpath(p) for p in sys.path)); "
        "print(json.dumps([[str(d.metadata['Name']), d.version] for d in m.distributions(path=folders)]))"
    )
    installed: dict[str, list[str]] = {}
    try:
        done = subprocess.run([str(python), "-I", "-c", code], capture_output=True, text=True, timeout=60)
        found = json.loads(done.stdout)
        if done.returncode != 0 or not isinstance(found, list):
            raise ValueError("unexpected output")
        for name, version in found:  # a malformed pair ends in the message below, not in a traceback
            installed.setdefault(_normalize(name), []).append(version)
        return {name: sorted(versions) for name, versions in installed.items()}
    except (OSError, subprocess.TimeoutExpired, ValueError, TypeError) as exc:
        raise PyenvError("Die installierten Pakete der Umgebung sind nicht lesbar.", exit_code=4) from exc


def _installed_details(python: Path) -> dict[str, list[dict[str, Any]]]:
    code = (
        "import importlib.metadata as m, json, os, sys; "
        "folders = list(dict.fromkeys(os.path.realpath(p) for p in sys.path)); "
        "print(json.dumps([[str(d.metadata['Name']), d.version] for d in m.distributions(path=folders)]))"
    )
    found: dict[str, list[dict[str, Any]]] = {}
    try:
        done = subprocess.run([str(python), "-I", "-c", code], capture_output=True, text=True, timeout=60)
        rows = json.loads(done.stdout)
        if done.returncode != 0 or not isinstance(rows, list):
            raise ValueError("unexpected output")
        for name, version in rows:
            found.setdefault(_normalize(name), []).append({"name": name, "version": version})
        return found
    except (OSError, subprocess.TimeoutExpired, ValueError, TypeError) as exc:
        raise PyenvError("Die Herkunft installierter Modul-Distributionen ist nicht lesbar.", exit_code=4) from exc


def _deviations(
    lock: Lock, installed: dict[str, list[str]], *, additional: set[str] | None = None,
) -> list[str]:
    allowed = _TOOLING | {_normalize(item) for item in (additional or set())}
    problems = [f"fehlt: {name}=={version}" for name, version in lock.requirements.items() if name not in installed]
    problems += [
        f"Version abweichend: {name} {installed[name][0]} statt {version}"
        for name, version in lock.requirements.items()
        if name in installed and len(installed[name]) == 1 and installed[name] != [version]
    ]
    problems += [
        f"nicht im Lock: {name}=={versions[0]}"
        for name, versions in installed.items()
        if name not in lock.requirements and name not in allowed and len(versions) == 1
    ]
    problems += [
        f"mehrfach installiert: {name} {', '.join(versions)}" for name, versions in installed.items() if len(versions) > 1
    ]
    return problems


def _copy_checkout(source: Path, destination: Path) -> None:
    """Copy tracked files from a clean placement so PEP 517 can only write into the copy."""
    try:
        listed = subprocess.run(
            ["git", "-C", str(source), "ls-files", "-z"], capture_output=True, text=False, timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PyenvError(f"Die getrackten Dateien des Python-Moduls sind nicht lesbar: {source.name}.") from exc
    if listed.returncode != 0 or not listed.stdout:
        raise PyenvError(f"Das verifizierte Python-Modul {source.name} enthält keine getrackten Dateien.")
    root = source.resolve(strict=True)
    for raw in listed.stdout.split(b"\0"):
        if not raw:
            continue
        try:
            relative = Path(raw.decode("utf-8"))
        except UnicodeDecodeError as exc:
            raise PyenvError(f"Ein Dateiname in {source.name} ist kein UTF-8-Text.") from exc
        if relative.is_absolute() or ".." in relative.parts:
            raise PyenvError(f"Das Python-Modul {source.name} enthält einen ungültigen Dateipfad.")
        original = source / relative
        current = original
        while current != source:
            if current.is_symlink():
                raise PyenvError(f"Ein symbolischer Link im Python-Modul {source.name} wird nicht gebaut.")
            current = current.parent
        try:
            original.resolve(strict=True).relative_to(root)
        except (OSError, ValueError) as exc:
            raise PyenvError(f"Eine Datei im Python-Modul {source.name} verlässt den Checkout.") from exc
        if not original.is_file():
            raise PyenvError(f"Eine getrackte Datei des Python-Moduls {source.name} fehlt.")
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(original, target)


def _wheel_metadata(path: Path) -> tuple[str, str]:
    try:
        with zipfile.ZipFile(path) as archive:
            metadata_files = [name for name in archive.namelist() if name.endswith(".dist-info/METADATA")]
            if len(metadata_files) != 1:
                raise ValueError("wheel must contain exactly one METADATA")
            metadata = Parser().parsestr(archive.read(metadata_files[0]).decode("utf-8"))
    except (OSError, UnicodeError, ValueError, zipfile.BadZipFile) as exc:
        raise PyenvError(f"Das gebaute Modul-Wheel hat keine lesbaren Metadaten: {path.name}.", exit_code=4) from exc
    name, version = metadata.get("Name"), metadata.get("Version")
    if not name or not version or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name):
        raise PyenvError(f"Das gebaute Modul-Wheel hat keine gültige Distribution: {path.name}.", exit_code=4)
    if not re.fullmatch(r"[A-Za-z0-9._+!-]+", version):
        raise PyenvError(f"Das gebaute Modul-Wheel hat keine gültige Version: {path.name}.", exit_code=4)
    return name, version


def _repository_id(value: str) -> str:
    parsed = urlsplit(value)
    host = parsed.hostname.lower() if parsed.hostname else None
    path = parsed.path
    if host is None:
        scp_style = re.fullmatch(r"(?:[^@/]+@)?([^:/]+):(.+)", value)
        if scp_style is None:
            return ""
        host, path = scp_style.groups()
        host = host.lower()
    path = path.strip("/").removesuffix(".git")
    return f"{host}/{path}" if path else host


def _interpreter_install_paths(python: Path) -> dict[str, str]:
    code = "import json, sysconfig; print(json.dumps(sysconfig.get_paths()))"
    try:
        done = subprocess.run([str(python), "-I", "-c", code], capture_output=True, text=True, timeout=60)
        paths = json.loads(done.stdout)
        if done.returncode != 0 or not isinstance(paths, dict) or not all(
            isinstance(key, str) and isinstance(value, str) for key, value in paths.items()
        ) or not isinstance(paths.get("purelib"), str) or not paths["purelib"]:
            raise ValueError("unexpected install paths")
        return paths
    except (OSError, subprocess.TimeoutExpired, ValueError, TypeError) as exc:
        raise PyenvError("Die Installationspfade des Workspace-Python sind nicht lesbar.", exit_code=4) from exc


def _sha256_stream(stream: Any) -> str:
    digest = hashlib.sha256()
    while chunk := stream.read(1024 * 1024):
        digest.update(chunk)
    return digest.hexdigest()


def _installed_wheel_files_match(wheel: Path, install_paths: dict[str, str]) -> bool:
    """Check every original wheel payload byte at its PEP 427 install target."""
    try:
        with zipfile.ZipFile(wheel) as archive:
            entries = [item for item in archive.infolist() if not item.is_dir()]
            names = [item.filename for item in entries]
            if not entries or len(names) != len(set(names)):
                return False
            checked = 0
            for item in entries:
                name = item.filename
                parts = PurePosixPath(name).parts
                if (
                    "\\" in name or ":" in name or not parts or PurePosixPath(name).is_absolute()
                    or any(part in {"", ".", ".."} for part in name.split("/"))
                ):
                    return False
                if parts[-1] == "RECORD" and len(parts) >= 2 and parts[-2].endswith(".dist-info"):
                    continue  # pip regenerates RECORD for the installed layout
                root_value = install_paths.get("purelib")
                if not isinstance(root_value, str) or not root_value:
                    return False
                root = Path(root_value)
                relative_parts = parts
                if len(parts) >= 3 and parts[0].endswith(".data"):
                    scheme = parts[1]
                    if scheme not in {"purelib", "platlib", "data", "scripts", "headers"}:
                        return False
                    root_value = install_paths.get(scheme)
                    if not isinstance(root_value, str) or not root_value:
                        return False
                    root = Path(root_value)
                    relative_parts = parts[2:]
                if not str(root) or not relative_parts:
                    return False
                target = root.joinpath(*relative_parts)
                resolved_root = root.resolve(strict=True)
                resolved_target = target.resolve(strict=True)
                if target.is_symlink() or not resolved_target.is_relative_to(resolved_root) or not resolved_target.is_file():
                    return False
                with archive.open(item) as source, resolved_target.open("rb") as installed:
                    if _sha256_stream(source) != _sha256_stream(installed):
                        return False
                checked += 1
            return checked > 0
    except (OSError, RuntimeError, ValueError, zipfile.BadZipFile, zipfile.LargeZipFile):
        return False


def _module_build_environment(env_dir: Path) -> tuple[Path, dict[str, str]]:
    isolation = Path(tempfile.mkdtemp(prefix="ocean-module-isolation-", dir=env_dir))
    home = isolation / "home"
    temporary = isolation / "temp"
    home.mkdir()
    temporary.mkdir()
    environment = _pip_environment()
    environment.update({
        "HOME": str(home),
        "TEMP": str(temporary),
        "TMP": str(temporary),
        "TMPDIR": str(temporary),
        "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local" / "share"),
    })
    for key in ("XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        Path(environment[key]).mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        (home / "AppData" / "Roaming").mkdir(parents=True)
        (home / "AppData" / "Local").mkdir(parents=True)
        environment.update({
            "USERPROFILE": str(home),
            "APPDATA": str(home / "AppData" / "Roaming"),
            "LOCALAPPDATA": str(home / "AppData" / "Local"),
        })
        drive, tail = os.path.splitdrive(str(home))
        if drive:
            environment["HOMEDRIVE"] = drive
            environment["HOMEPATH"] = tail or "\\"
    return isolation, environment


def _build_module_wheels(python: Path, env_dir: Path, modules: list[ModuleSource]) -> list[dict[str, Any]]:
    if not modules:
        return []
    isolation, environment = _module_build_environment(env_dir)
    try:
        return _build_module_wheels_isolated(python, env_dir, modules, environment)
    finally:
        shutil.rmtree(isolation, ignore_errors=True)


def _build_module_wheels_isolated(
    python: Path, env_dir: Path, modules: list[ModuleSource], environment: dict[str, str],
) -> list[dict[str, Any]]:
    build_root = env_dir / MODULE_BUILD
    wheelhouse = env_dir / MODULE_WHEELS
    build_root.mkdir()
    wheelhouse.mkdir()
    records: list[dict[str, Any]] = []
    seen_distributions: set[str] = set()
    lock_entries: list[tuple[str, str, tuple[str, ...]]] = []
    for module in modules:
        module_build = build_root / module.catalog_id
        source_copy = module_build / "source"
        output = module_build / "wheels"
        source_copy.mkdir(parents=True)
        output.mkdir()
        _copy_checkout(module.path, source_copy)
        _run(
            [
                str(python), "-I", "-m", "pip", "--isolated", "--disable-pip-version-check", "--no-input",
                "wheel", "--no-deps", "--no-index", "--no-build-isolation", "--wheel-dir", str(output),
                str(source_copy),
            ],
            INSTALL_TIMEOUT_SECONDS,
            f"Wheel-Bau für {module.catalog_id}",
            environment,
        )
        wheels = list(output.glob("*.whl"))
        if len(wheels) != 1:
            raise PyenvError(f"Der Wheel-Bau für {module.catalog_id} hat nicht genau ein Wheel erzeugt.", exit_code=4)
        wheel = wheels[0]
        distribution, version = _wheel_metadata(wheel)
        normalized = _normalize(distribution)
        if normalized in seen_distributions:
            raise PyenvError(f"Mehrere aufgelöste Module bauen dieselbe Distribution: {distribution}.", exit_code=4)
        seen_distributions.add(normalized)
        digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
        stored_wheel = wheelhouse / wheel.name
        shutil.move(str(wheel), stored_wheel)
        lock_entries.append((distribution, version, (digest,)))
        records.append({
            "catalog_id": module.catalog_id,
            "distribution": distribution,
            "version": version,
            "source_commit": module.source_commit,
            "repository": _repository_id(module.repository),
            "placement_verification": module.placement_method,
            "wheel_file": stored_wheel.relative_to(env_dir).as_posix(),
            "wheel_sha256": digest,
        })
    (env_dir / MODULE_LOCK).write_bytes(_canonical_lock(lock_entries))
    _run(
        [
            str(python), "-I", "-m", "pip", "--isolated", "--disable-pip-version-check", "--no-input",
            "install", "--no-index", "--find-links", str(wheelhouse), "--require-hashes",
            "--only-binary=:all:", "--no-deps", "--no-build-isolation", "-r", str(env_dir / MODULE_LOCK),
        ],
        INSTALL_TIMEOUT_SECONDS,
        "Offline-Installation der Modul-Wheels",
        environment,
    )
    shutil.rmtree(build_root)
    return records


def _module_receipt_problems(
    env_dir: Path,
    python: Path,
    expected: list[ModuleSource],
    recorded: Any,
    *,
    exact_set: bool,
) -> list[str]:
    if not isinstance(recorded, list):
        return ["Modulbeleg fehlt"] if expected else []
    by_id = {item.get("catalog_id"): item for item in recorded if isinstance(item, dict)}
    expected_ids = {item.catalog_id for item in expected}
    problems: list[str] = []
    if len(by_id) != len(recorded):
        problems.append("Modulbeleg enthält doppelte oder ungültige Einträge")
    if exact_set and set(by_id) != expected_ids:
        problems.append("Modulliste im Beleg stimmt nicht mit der aktuellen Komposition überein")
    details = _installed_details(python) if expected else {}
    install_paths = _interpreter_install_paths(python) if expected else {}
    for module in expected:
        item = by_id.get(module.catalog_id)
        if item is None:
            problems.append(f"Modulbeleg fehlt: {module.catalog_id}")
            continue
        if item.get("source_commit") != module.source_commit:
            problems.append(f"Source-Commit weicht ab: {module.catalog_id}")
            continue
        if (
            item.get("repository") != _repository_id(module.repository)
            or item.get("placement_verification") != module.placement_method
        ):
            problems.append(f"Placement-Herkunft weicht ab: {module.catalog_id}")
            continue
        relative = item.get("wheel_file")
        if not isinstance(relative, str) or Path(relative).is_absolute() or ".." in Path(relative).parts:
            problems.append(f"Wheel-Pfad ist ungültig: {module.catalog_id}")
            continue
        wheel = env_dir / relative
        try:
            wheel.resolve(strict=True).relative_to(env_dir.resolve(strict=True))
            digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
        except (OSError, ValueError):
            problems.append(f"Modul-Wheel fehlt: {module.catalog_id}")
            continue
        if digest != item.get("wheel_sha256"):
            problems.append(f"Wheel-Hash weicht ab: {module.catalog_id}")
            continue
        distribution = item.get("distribution")
        version = item.get("version")
        if not isinstance(distribution, str) or not isinstance(version, str):
            problems.append(f"Distributionsbeleg ist unvollständig: {module.catalog_id}")
            continue
        try:
            wheel_distribution, wheel_version = _wheel_metadata(wheel)
        except PyenvError:
            problems.append(f"Modul-Wheel-Metadaten sind ungültig: {module.catalog_id}")
            continue
        if _normalize(wheel_distribution) != _normalize(distribution) or wheel_version != version:
            problems.append(f"Wheel-Metadaten weichen vom Distributionsbeleg ab: {module.catalog_id}")
            continue
        installed = details.get(_normalize(distribution), [])
        if len(installed) != 1 or installed[0].get("version") != version:
            problems.append(f"Installierte Distribution fehlt oder weicht ab: {distribution}=={version}")
            continue
        if not _installed_wheel_files_match(wheel, install_paths):
            problems.append(f"Installierte Dateien stimmen nicht mit dem belegten Modul-Wheel überein: {distribution}")
    return problems


def _module_receipt_matches_sources(expected: list[ModuleSource], recorded: Any) -> bool:
    """Whether an existing receipt names exactly the current module pins and placement methods."""
    if not isinstance(recorded, list):
        return not expected
    if not expected:
        return not recorded
    by_id = {item.get("catalog_id"): item for item in recorded if isinstance(item, dict)}
    if len(by_id) != len(recorded) or set(by_id) != {item.catalog_id for item in expected}:
        return False
    return all(
        by_id[module.catalog_id].get("source_commit") == module.source_commit
        and by_id[module.catalog_id].get("repository") == _repository_id(module.repository)
        and by_id[module.catalog_id].get("placement_verification") == module.placement_method
        for module in expected
    )


def required_module_install_problems(
    workspace: Path, python: Path, components: list[dict[str, Any]],
) -> list[str]:
    """Check receipt, source pin, wheel hash, and installed distribution for required profile modules."""
    if not components:
        return []
    required_components = [
        item for item in components if isinstance(item, dict) and item.get("kind") == "module"
        and item.get("requirement") != "optional"
    ]
    unresolved = [
        str(item.get("ref") or (
            item.get("detail", {}).get("catalog_id") if isinstance(item.get("detail"), dict) else None
        ) or "unbekannt")
        for item in required_components if item.get("status") != "resolved"
    ]
    if unresolved:
        return [f"Pflichtmodul {catalog_id} ist nicht aufgelöst." for catalog_id in unresolved]
    try:
        expected = module_sources(workspace, components)
    except PyenvError as exc:
        return [str(exc)]
    required_component_ids = {
        str(
            (item.get("detail", {}).get("catalog_id") if isinstance(item.get("detail"), dict) else None)
            or item.get("ref", "").split(":", 1)[-1]
        )
        for item in required_components if item.get("status") == "resolved"
        and "archive_sha256" not in (item.get("detail") if isinstance(item.get("detail"), dict) else {})
    }
    required_ids = required_component_ids & {item.catalog_id for item in expected}
    if not required_ids:
        return []
    problems: list[str] = []
    env_dir = Path(workspace).resolve() / ENV_DIR
    receipt = _read_receipt(env_dir)
    if receipt is None:
        return problems + ["Workspace-Python-Umgebung oder Modulbeleg fehlt"]
    required = [item for item in expected if item.catalog_id in required_ids]
    return problems + _module_receipt_problems(env_dir, python, required, receipt.get("modules"), exact_set=False)


def _write_receipt(
    env_dir: Path, lock: Lock, python: Path, version: str, *, created: str | None = None,
    modules: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    receipt = {
        "schema": RECEIPT_SCHEMA,
        "lock_sha256": lock.sha256,
        "interpreter": str(python),
        "python_version": version,
        "packages": len(lock.requirements),
        "created_at": created or _now(),
        "verified_at": _now(),
    }
    if modules is not None:
        receipt["modules"] = modules
    target = env_dir / RECEIPT
    temporary = target.with_name(target.name + ".tmp")
    payload = (json.dumps(receipt, indent=2) + "\n").encode("utf-8")
    temporary.write_bytes(payload)
    os.replace(temporary, target)
    return receipt


def _read_receipt(env_dir: Path) -> dict[str, Any] | None:
    """The receipt of an environment created here, or None."""
    if env_dir.is_symlink() or not env_dir.is_dir():
        return None
    try:
        receipt = json.loads((env_dir / RECEIPT).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if (
        not isinstance(receipt, dict)
        or receipt.get("schema") != RECEIPT_SCHEMA
        or not _SHA256.fullmatch(str(receipt.get("lock_sha256", "")))
        or os.path.normcase(str(receipt.get("interpreter", ""))) != os.path.normcase(str(_env_python(env_dir)))
    ):
        return None
    return receipt


def workspace_python(workspace: Path) -> Path | None:
    """Interpreter of the workspace environment, only when its receipt is valid; else None."""
    env_dir = Path(workspace).resolve() / ENV_DIR
    if _read_receipt(env_dir) is None:
        return None
    python = _env_python(env_dir)
    return python if python.is_file() else None


def _quote(text: str, windows: bool = os.name == "nt") -> str:
    """Always quoted: cmd would run what follows an unquoted `&`. A Windows path has no double quote.
    Backslashes right before the closing quote are doubled, else they would escape it (`D:\\` -> `"D:\\\\"`).
    Not covered: `%name%` expansion inside quotes (cmd) and `$`/backtick (PowerShell)."""
    if not windows:
        return shlex.quote(text)
    trailing = "\\" * (len(text) - len(text.rstrip("\\")))
    return f'"{text}{trailing}"'


def env_command(workspace: Path) -> str:
    path = _quote(str(workspace))
    return f"ocean env --workspace {path} --lock <lock-datei> --lock-sha256 <sha256> --apply"


def _pip_environment() -> dict[str, str]:
    """The caller's environment without any pip configuration (files or PIP_* variables)."""
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith("PIP_")}
    env["PIP_CONFIG_FILE"] = os.devnull
    return env


def _own_leftover(env_dir: Path) -> bool:
    """A directory left by an interrupted --apply of this tool (its marker, no receipt yet)."""
    if env_dir.is_symlink() or not env_dir.is_dir():
        return False
    try:
        marker = json.loads((env_dir / BUILDING).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return isinstance(marker, dict) and marker.get("schema") == BUILDING_SCHEMA


REBUILD_PREFIX = ".pyenv-rebuild-"


def _age(path: Path) -> str:
    try:
        seconds = max(0, int(time.time() - path.stat().st_mtime))
    except OSError:
        return "unbekannt"
    if seconds >= 86400:
        return f"{seconds // 86400} Tage"
    return f"{seconds // 3600} Std." if seconds >= 3600 else f"{seconds // 60} Min."


def _complete_previous(previous: Path) -> bool:
    """A moved-away environment that was complete: its receipt, no build marker, an interpreter."""
    if previous.is_symlink() or not previous.is_dir() or (previous / BUILDING).exists():
        return False
    try:
        receipt = json.loads((previous / RECEIPT).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (
        isinstance(receipt, dict)
        and receipt.get("schema") == RECEIPT_SCHEMA
        and _SHA256.fullmatch(str(receipt.get("lock_sha256", ""))) is not None
        and _env_python(previous).is_file()
    )


def _restore_interrupted_rebuild(workspace: Path, env_dir: Path, apply: bool) -> Path | None:
    """A module rebuild moves the old environment to `.pyenv-rebuild-*/previous`; a hard kill (no
    exception handler runs) leaves it there. Put it back when the environment is missing or is an
    unfinished build of this tool and the saved one is complete; every other case is reported, never
    guessed at, and nothing is deleted except the unfinished build that ``--apply`` replaces anyway."""
    roots = sorted(item for item in workspace.glob(REBUILD_PREFIX + "*") if item.is_dir() and not item.is_symlink())
    if not roots:
        return None
    env_free = not os.path.lexists(env_dir) or _own_leftover(env_dir)
    restorable = [item for item in roots if _complete_previous(item / "previous")]
    if env_free and len(restorable) == 1 and len(roots) == 1:
        root = restorable[0]
        if not apply:
            raise PyenvError(
                f"Ein unterbrochener Neuaufbau hat die bisherige Umgebung nach {root / 'previous'} verschoben "
                f"(Alter {_age(root)}); {env_dir} fehlt oder ist unvollständig. Mit --apply wird sie zurückgespielt."
            )
        try:
            if os.path.lexists(env_dir):
                shutil.rmtree(env_dir)  # only our own marked, receipt-less build (checked above)
            os.replace(root / "previous", env_dir)
        except OSError as exc:
            raise PyenvError(
                f"Die bisherige Umgebung unter {root / 'previous'} ließ sich nicht zurückspielen: {exc}", exit_code=4,
            ) from exc
        try:
            root.rmdir()  # empty now; rmdir refuses anything else
        except OSError:
            pass
        return root
    found = "; ".join(
        f"{item} (Alter {_age(item)}, Sicherung {'vollständig' if item in restorable else 'unvollständig oder nicht lesbar'})"
        for item in roots
    )
    raise PyenvError(
        f"Von einem unterbrochenen Neuaufbau ist liegengeblieben: {found}. Die Umgebung {env_dir} "
        + ("ist vorhanden" if not env_free else "fehlt oder ist unvollständig")
        + ", daher wird nichts automatisch zurückgespielt oder gelöscht. Prüfe den Inhalt und entferne oder "
        "verschiebe den Ordner selbst, dann läuft 'ocean env' weiter."
    )


def _run(
    command: list[str], timeout: int, what: str, env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess:
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=timeout, env=env)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PyenvError(f"{what} ist nicht ausführbar: {exc}", exit_code=4) from exc
    if done.returncode != 0:
        tail = (done.stderr.strip() or done.stdout.strip())[-1000:]
        raise PyenvError(f"{what} ist fehlgeschlagen: {tail}", exit_code=4)
    return done


def _pip(python: Path, lock_copy: Path, *command: str) -> None:
    _run(
        [
            str(python), "-I", "-m", "pip", "--isolated", "--disable-pip-version-check", "--no-input",
            *command, "--require-hashes", "--only-binary=:all:", "--no-deps", "-r", str(lock_copy),
        ],
        INSTALL_TIMEOUT_SECONDS,
        "pip",
        _pip_environment(),
    )


def _check_dependencies(python: Path) -> None:
    """Check declared runtime dependencies after both the lock and module wheels are installed."""
    try:
        _run(
            [str(python), "-I", "-B", "-m", "pip", "--isolated", "--disable-pip-version-check", "--no-input", "check"],
            300, "pip check", _pip_environment(),
        )
    except (PyenvError, UnicodeError):
        # Package metadata and pip diagnostics can contain private paths or direct URLs.
        raise PyenvError(
            "pip check konnte die Paketabhängigkeiten nicht bestätigen. "
            "Prüfe pip, den vollständigen Lock und die Versionen der Modulabhängigkeiten.",
            exit_code=4,
        ) from None


def _install(python: Path, lock_copy: Path, wheelhouse: Path | None) -> None:
    offline = ["--no-index", "--find-links", str(wheelhouse)] if wheelhouse is not None else []
    _pip(python, lock_copy, "install", *offline)


def download_wheels(target: Path, lock_path: Path, lock_sha256: str, *, python: Path | None = None) -> Path:
    """Fetch every package of the lock into the new folder ``target``; ``ensure_env`` installs from there offline."""
    lock = read_lock(lock_path, lock_sha256)
    target.mkdir()
    with tempfile.TemporaryDirectory(dir=target, prefix=".pip-") as scratch:
        # The base interpreter may have no pip of its own, and the pip of a venv picks the same wheels later.
        _run([str(python or sys.executable), "-I", "-m", "venv", scratch], 300, "venv")
        lock_copy = Path(scratch) / LOCK_COPY
        lock_copy.write_bytes(lock.canonical)
        _pip(_env_python(Path(scratch)), lock_copy, "download", "--dest", str(target))
    return target


def ensure_env(
    workspace: Path,
    lock_path: Path,
    lock_sha256: str,
    *,
    python: Path | None = None,
    wheelhouse: Path | None = None,
    apply: bool = False,
    verify: bool = False,
) -> dict[str, Any]:
    lock = read_lock(lock_path, lock_sha256)
    if wheelhouse is not None and not Path(wheelhouse).is_dir():
        raise PyenvError(f"Das Wheelhouse existiert nicht: {wheelhouse}", exit_code=2)

    workspace = Path(workspace).resolve()  # the start resolves the workspace too
    env_dir = workspace / ENV_DIR
    restored = _restore_interrupted_rebuild(workspace, env_dir, apply)
    receipt = _read_receipt(env_dir)
    modules = module_sources(workspace)
    _validate_tray_lock(lock, modules, sys.platform)
    rebuild_stale_modules = bool(
        receipt is not None and not verify and not _module_receipt_matches_sources(modules, receipt.get("modules"))
    )
    if rebuild_stale_modules and receipt["lock_sha256"] != lock.sha256:
        raise PyenvError("Die veraltete Modul-Umgebung wurde aus einem anderen Lock angelegt.")
    if python is not None:
        base_python = Path(python)
    elif rebuild_stale_modules:
        base_python = _base_python(env_dir)
    else:
        base_python = Path(sys.executable)
    marker_python = _env_python(env_dir) if receipt is not None and (verify or not rebuild_stale_modules) else base_python
    missing_backends = _missing_build_requirements(lock, modules, marker_python)
    if missing_backends:
        raise PyenvError(
            "Build-Anforderungen fehlen im gehashten Lock: " + "; ".join(missing_backends)
            + ". Ergänze die exakt gepinnten Backend-Distributionen im Bundles-Lock.",
            exit_code=3,
        )
    leftover = receipt is None and _own_leftover(env_dir)
    if env_dir.is_symlink() or (os.path.lexists(env_dir) and receipt is None and not leftover):
        raise PyenvError(
            f"{env_dir} existiert und stammt nicht von 'ocean env' (keine Kennzeichnung); es wird nichts "
            "verändert oder gelöscht. Wird der Ordner nicht mehr gebraucht, ihn selbst entfernen."
        )
    if verify:
        if receipt is None:
            raise PyenvError(
                f"Unter {env_dir} gibt es keine vollständige mit 'ocean env' angelegte Umgebung"
                + ("; der abgebrochene Aufbau wird mit --apply neu angelegt." if leftover else ".")
            )
        if receipt["lock_sha256"] != lock.sha256:
            raise PyenvError("Die Umgebung wurde aus einem anderen Lock angelegt.")
        base = _env_python(env_dir)
    elif receipt is not None and apply and not rebuild_stale_modules:
        if receipt["lock_sha256"] != lock.sha256:
            raise PyenvError("Die Umgebung wurde aus einem anderen Lock angelegt.")
        base = _env_python(env_dir)
    else:
        base = base_python
    version = _probe_version(base)
    if lock.python is not None and lock.python != version:
        raise PyenvError(f"Der Lock gilt für Python {lock.python}, der Interpreter ist Python {version}.")
    report: dict[str, Any] = {
        "schema": "open-ocean.pyenv-report.v1",
        "environment": str(env_dir),
        "lock_sha256": lock.sha256,
        "packages": len(lock.requirements),
        "interpreter": str(base),
        "python_version": version,
        "source": f"wheelhouse {wheelhouse}" if wheelhouse is not None else "Paketindex (Netzwerk, nur mit --apply)",
        "modules": [
            {
                "catalog_id": item.catalog_id,
                "source_commit": item.source_commit,
                "repository": _repository_id(item.repository),
                "placement_verification": item.placement_method,
                "status": "planned",
            }
            for item in modules
        ],
    }
    if rebuild_stale_modules:
        report["rebuilds_previous_module_state"] = True
    if restored is not None:
        report["restored_interrupted_rebuild"] = str(restored)

    if verify or (apply and receipt is not None and not rebuild_stale_modules):
        module_receipt = receipt.get("modules", [])
        allowed = {
            str(item.get("distribution")) for item in module_receipt
            if isinstance(item, dict) and isinstance(item.get("distribution"), str)
        }
        problems = _deviations(lock, _installed(base), additional=allowed)
        problems += _module_receipt_problems(env_dir, base, modules, module_receipt, exact_set=True)
        if problems:
            raise PyenvError("Die Umgebung weicht vom Lock ab: " + "; ".join(problems), exit_code=4)
        _check_dependencies(base)
        if verify:
            _write_receipt(env_dir, lock, base, version, created=receipt.get("created_at"), modules=module_receipt)
        verified_modules = module_receipt if isinstance(module_receipt, list) else []
        return {
            **report,
            "modules": [{**item, "status": "verified"} for item in verified_modules if isinstance(item, dict)],
            "status": "verified",
        }

    if receipt is not None and not rebuild_stale_modules:
        raise PyenvError(
            f"{env_dir} ist bereits angelegt; mit --verify prüfen. Eine bestehende Umgebung wird nie überschrieben."
        )
    if leftover:
        report["replaces_incomplete"] = True  # an interrupted build of this tool
    if not apply:
        return {**report, "status": "dry-run"}

    workspace.mkdir(parents=True, exist_ok=True)
    backup_root: Path | None = None
    backup_dir: Path | None = None
    created_env = False
    try:
        if rebuild_stale_modules:
            try:
                backup_root = Path(tempfile.mkdtemp(prefix=".pyenv-rebuild-", dir=workspace))
            except OSError as exc:
                raise PyenvError(f"Die alte Modul-Umgebung konnte nicht gesichert werden: {exc}", exit_code=4) from exc
            backup_dir = backup_root / "previous"
            try:
                os.replace(env_dir, backup_dir)
            except OSError as exc:
                raise PyenvError(f"Die alte Modul-Umgebung konnte nicht sicher verschoben werden: {exc}", exit_code=4) from exc
        if leftover:
            try:
                shutil.rmtree(env_dir)  # only our own marked, receipt-less build
            except OSError as exc:
                raise PyenvError(f"Der abgebrochene Aufbau unter {env_dir} ist nicht entfernbar: {exc}", exit_code=4) from exc
        try:
            env_dir.mkdir()  # fails if it appeared meanwhile: we only ever remove what we made
        except FileExistsError as exc:
            raise PyenvError(f"{env_dir} ist inzwischen entstanden; nichts verändert.") from exc
        except OSError as exc:
            raise PyenvError(f"Die Umgebung unter {env_dir} lässt sich nicht neu anlegen: {exc}", exit_code=4) from exc
        created_env = True
        marker = env_dir / BUILDING
        marker.write_text(json.dumps({"schema": BUILDING_SCHEMA, "started_at": _now()}) + "\n", encoding="utf-8")
        # -I: the caller's folder is first on sys.path for -m; a venv.py there must not replace the stdlib module.
        _run([str(base), "-I", "-m", "venv", str(env_dir)], 300, "venv")
        lock_copy = env_dir / LOCK_COPY
        lock_copy.write_bytes(lock.canonical)  # pip reads only the parsed requirements, never the raw file
        inner = _env_python(env_dir)
        _install(inner, lock_copy, Path(wheelhouse) if wheelhouse is not None else None)
        module_receipt = _build_module_wheels(inner, env_dir, modules)
        problems = _deviations(
            lock, _installed(inner),
            additional={item["distribution"] for item in module_receipt},
        )
        problems += _module_receipt_problems(env_dir, inner, modules, module_receipt, exact_set=True)
        if problems:
            raise PyenvError("Die Umgebung weicht nach der Installation vom Lock ab: " + "; ".join(problems), exit_code=4)
        _check_dependencies(inner)
        _write_receipt(env_dir, lock, inner, version, modules=module_receipt)
        marker.unlink(missing_ok=True)
    except BaseException as exc:
        if created_env:
            shutil.rmtree(env_dir, ignore_errors=True)
        if backup_dir is not None and backup_dir.exists():
            if os.path.lexists(env_dir):
                raise PyenvError(
                    f"Der Neuaufbau schlug fehl; die bisherige Umgebung bleibt erhalten unter {backup_dir}."
                ) from exc
            try:
                os.replace(backup_dir, env_dir)
            except OSError as restore_exc:
                raise PyenvError(
                    f"Der Neuaufbau schlug fehl; die bisherige Umgebung bleibt erhalten unter {backup_dir}: {restore_exc}"
                ) from exc
        if backup_root is not None and backup_root.exists():
            shutil.rmtree(backup_root, ignore_errors=True)
        raise
    if backup_root is not None:
        try:
            shutil.rmtree(backup_root)
        except OSError as exc:
            raise PyenvError(
                f"Die neue Umgebung ist bereit; die alte Umgebung konnte unter {backup_dir} nicht entfernt werden: {exc}",
                exit_code=4,
            ) from exc
    return {
        **report,
        "modules": [
            {**item, "status": "installed"}
            for item in module_receipt
        ],
        "status": "created",
    }
