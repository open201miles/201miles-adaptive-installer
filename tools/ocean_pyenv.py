"""Workspace Python environment for the OCEAN host runtime (``ocean env``).

``ocean up`` installs no Python packages, yet the mile201 host needs FastAPI,
Pydantic and Uvicorn in the interpreter it is started with. This module builds
``<workspace>/pyenv`` (stdlib ``venv``) from a **hash-locked** requirements file:

* the lock is plain data -- ``name==version --hash=sha256:...`` lines, flat for the
  target platform, no URLs, no index options, no environment markers; anything else is
  an error with its line number;
* the lock file itself is bound to an expected SHA-256 given on the command line, and pip
  never reads it: it reads a canonical copy written from the parsed entries only;
* pip runs with ``--require-hashes --only-binary=:all:`` and without any pip configuration
  or ``PIP_*`` variables of the caller -- nothing is built from source;
* the default is a dry run; only ``--apply`` creates the environment and may touch the network
  (or, with ``--wheelhouse``, a local directory only);
* an environment that was not created here is never modified or deleted, and a failed run
  removes only the directory it created itself; a build that was killed leaves its own
  marker, so the next ``--apply`` rebuilds it, while a directory without that marker stays
  untouched.

``up``/``start`` use the environment only when its receipt is present and consistent
(:func:`workspace_python`); otherwise they keep using the interpreter that runs the installer.
They check the receipt only: ``--verify`` alone compares the installed distributions (names and versions,
not their files) and the lock; a name installed twice is a deviation, and pip, setuptools and wheel are
compared only if the lock lists them.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ENV_DIR = "pyenv"
RECEIPT = "ocean-pyenv.receipt.json"
LOCK_COPY = "ocean-pyenv.lock.txt"
# Written first by --apply: marks a directory as this tool's own build until the receipt exists.
BUILDING = "ocean-pyenv.building.json"
RECEIPT_SCHEMA = "open-ocean.pyenv-receipt.v1"
BUILDING_SCHEMA = "open-ocean.pyenv-building.v1"
INSTALL_TIMEOUT_SECONDS = 1800
# Present in a fresh venv without being part of a lock.
_TOOLING = {"pip", "setuptools", "wheel"}

_SHA256 = re.compile(r"[0-9a-f]{64}")
_REQUIREMENT = re.compile(
    r"(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)==(?P<version>[A-Za-z0-9._+!-]+)"
    r"(?P<hashes>(?:[ \t]+--hash=sha256:[0-9a-f]{64})+)"
)
_HASH = re.compile(r"--hash=sha256:([0-9a-f]{64})")
_PYTHON_HEADER = re.compile(r"#\s*ocean-python:\s*(\d+\.\d+)\s*")
# What str.splitlines() splits on besides LF/CR (CR is refused earlier): VT, FF, FS, GS, RS, NEL, LS, PS.
_FOREIGN_BREAKS = re.compile("[\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029]")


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
    entries, python = _parse_lock(text)
    requirements = {_normalize(name): version for name, version, _hashes in entries}
    return Lock(actual, _canonical_lock(entries), requirements, python)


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
        pending.append(line[:-1].strip() if continued else line)
        if continued:
            continue
        match = _REQUIREMENT.fullmatch(" ".join(pending))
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


def _deviations(lock: Lock, installed: dict[str, list[str]]) -> list[str]:
    problems = [f"fehlt: {name}=={version}" for name, version in lock.requirements.items() if name not in installed]
    problems += [
        f"Version abweichend: {name} {installed[name][0]} statt {version}"
        for name, version in lock.requirements.items()
        if name in installed and len(installed[name]) == 1 and installed[name] != [version]
    ]
    problems += [
        f"nicht im Lock: {name}=={versions[0]}"
        for name, versions in installed.items()
        if name not in lock.requirements and name not in _TOOLING and len(versions) == 1
    ]
    problems += [
        f"mehrfach installiert: {name} {', '.join(versions)}" for name, versions in installed.items() if len(versions) > 1
    ]
    return problems


def _write_receipt(env_dir: Path, lock: Lock, python: Path, version: str, *, created: str | None = None) -> dict[str, Any]:
    receipt = {
        "schema": RECEIPT_SCHEMA,
        "lock_sha256": lock.sha256,
        "interpreter": str(python),
        "python_version": version,
        "packages": len(lock.requirements),
        "created_at": created or _now(),
        "verified_at": _now(),
    }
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


def _install(python: Path, lock_copy: Path, wheelhouse: Path | None) -> None:
    offline = ["--no-index", "--find-links", str(wheelhouse)] if wheelhouse is not None else []
    _run(
        [
            str(python), "-I", "-m", "pip", "--isolated", "--disable-pip-version-check", "--no-input",
            "install", *offline, "--require-hashes", "--only-binary=:all:", "--no-deps", "-r", str(lock_copy),
        ],
        INSTALL_TIMEOUT_SECONDS,
        "pip",
        _pip_environment(),
    )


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
    receipt = _read_receipt(env_dir)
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
    else:
        base = Path(python) if python is not None else Path(sys.executable)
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
    }

    if verify:
        problems = _deviations(lock, _installed(base))
        if problems:
            raise PyenvError("Die Umgebung weicht vom Lock ab: " + "; ".join(problems), exit_code=4)
        _write_receipt(env_dir, lock, base, version, created=receipt.get("created_at"))
        return {**report, "status": "verified"}

    if receipt is not None:
        raise PyenvError(
            f"{env_dir} ist bereits angelegt; mit --verify prüfen. Eine bestehende Umgebung wird nie überschrieben."
        )
    if leftover:
        report["replaces_incomplete"] = True  # an interrupted build of this tool
    if not apply:
        return {**report, "status": "dry-run"}

    workspace.mkdir(parents=True, exist_ok=True)
    try:
        if leftover:
            shutil.rmtree(env_dir)  # only our own marked, receipt-less build
        env_dir.mkdir()  # fails if it appeared meanwhile: we only ever remove what we made
    except FileExistsError as exc:
        raise PyenvError(f"{env_dir} ist inzwischen entstanden; nichts verändert.") from exc
    except OSError as exc:
        raise PyenvError(f"Der abgebrochene Aufbau unter {env_dir} ist nicht entfernbar: {exc}", exit_code=4) from exc
    try:
        marker = env_dir / BUILDING
        marker.write_text(json.dumps({"schema": BUILDING_SCHEMA, "started_at": _now()}) + "\n", encoding="utf-8")
        # -I: the caller's folder is first on sys.path for -m; a venv.py there must not replace the stdlib module.
        _run([str(base), "-I", "-m", "venv", str(env_dir)], 300, "venv")
        lock_copy = env_dir / LOCK_COPY
        lock_copy.write_bytes(lock.canonical)  # pip reads only the parsed requirements, never the raw file
        inner = _env_python(env_dir)
        _install(inner, lock_copy, Path(wheelhouse) if wheelhouse is not None else None)
        problems = _deviations(lock, _installed(inner))
        if problems:
            raise PyenvError("Die Umgebung weicht nach der Installation vom Lock ab: " + "; ".join(problems), exit_code=4)
        _write_receipt(env_dir, lock, inner, version)
        marker.unlink(missing_ok=True)
    except BaseException:
        shutil.rmtree(env_dir, ignore_errors=True)
        raise
    return {**report, "status": "created"}
