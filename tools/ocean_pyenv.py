"""Workspace Python environment for the OCEAN host runtime (``ocean env``).

``ocean up`` installs no Python packages, yet the mile201 host needs FastAPI,
Pydantic and Uvicorn in the interpreter it is started with. This module builds
``<workspace>/pyenv`` (stdlib ``venv``) from a **hash-locked** requirements file:

* the lock is plain data -- ``name==version --hash=sha256:...`` lines, flat for the
  target platform, no URLs, no index options, no environment markers;
* the lock file itself is bound to an expected SHA-256 given on the command line;
* pip runs with ``--require-hashes --only-binary=:all:`` -- nothing is built from source;
* the default is a dry run; only ``--apply`` creates the environment and may touch the network
  (or, with ``--wheelhouse``, a local directory only);
* an environment that was not created here is never modified or deleted, and a failed run
  removes only the directory it created itself.

``up``/``start`` use the environment only when its receipt is present and consistent
(:func:`workspace_python`); otherwise they keep using the interpreter that runs the installer.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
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
RECEIPT_SCHEMA = "open-ocean.pyenv-receipt.v1"
INSTALL_TIMEOUT_SECONDS = 1800
# Present in a fresh venv without being part of a lock.
_TOOLING = {"pip", "setuptools", "wheel"}

_SHA256 = re.compile(r"[0-9a-f]{64}")
_REQUIREMENT = re.compile(
    r"(?P<name>[A-Za-z0-9][A-Za-z0-9._-]*)==(?P<version>[A-Za-z0-9._+!-]+)"
    r"(?P<hashes>(?:\s+--hash=sha256:[0-9a-f]{64})+)"
)
_PYTHON_HEADER = re.compile(r"#\s*ocean-python:\s*(\d+\.\d+)\s*")


class PyenvError(RuntimeError):
    """Exit code 2: unusable input, 3: refused, 4: install or verification failed."""

    def __init__(self, message: str, *, exit_code: int = 3) -> None:
        super().__init__(message)
        self.exit_code = exit_code


@dataclass(frozen=True)
class Lock:
    sha256: str
    data: bytes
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
    if actual != expected:
        raise PyenvError(f"Der SHA-256 der Lock-Datei stimmt nicht (erwartet {expected}, gefunden {actual}).")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PyenvError("Die Lock-Datei ist kein UTF-8-Text.", exit_code=2) from exc

    python = None
    requirements: dict[str, str] = {}
    for logical in text.replace("\\\r\n", " ").replace("\\\n", " ").splitlines():
        line = logical.strip()
        header = _PYTHON_HEADER.fullmatch(line)
        if header:
            python = header.group(1)
        if not line or line.startswith("#"):
            continue
        match = _REQUIREMENT.fullmatch(line.split(" #", 1)[0].strip())
        if match is None:
            raise PyenvError(
                f"Ungültige Lock-Zeile {line[:80]!r}: erlaubt sind nur 'name==version --hash=sha256:<hex>' "
                "(ohne URLs, Index-Optionen und Umgebungsmarker).",
                exit_code=2,
            )
        requirements[_normalize(match["name"])] = match["version"]
    if not requirements:
        raise PyenvError("Die Lock-Datei enthält keine Pakete.", exit_code=2)
    return Lock(actual, data, requirements, python)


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


def _installed(python: Path) -> dict[str, str]:
    code = (
        "import importlib.metadata as m, json; "
        "print(json.dumps({d.metadata['Name']: d.version for d in m.distributions()}))"
    )
    try:
        done = subprocess.run([str(python), "-I", "-c", code], capture_output=True, text=True, timeout=60)
        found = json.loads(done.stdout)
    except (OSError, subprocess.TimeoutExpired, ValueError) as exc:
        raise PyenvError("Die installierten Pakete der Umgebung sind nicht lesbar.", exit_code=4) from exc
    if done.returncode != 0 or not isinstance(found, dict):
        raise PyenvError("Die installierten Pakete der Umgebung sind nicht lesbar.", exit_code=4)
    return {_normalize(name): version for name, version in found.items()}


def _deviations(lock: Lock, installed: dict[str, str]) -> list[str]:
    problems = [f"fehlt: {name}=={version}" for name, version in lock.requirements.items() if name not in installed]
    problems += [
        f"Version abweichend: {name} {installed[name]} statt {version}"
        for name, version in lock.requirements.items()
        if name in installed and installed[name] != version
    ]
    problems += [
        f"nicht im Lock: {name}=={version}"
        for name, version in installed.items()
        if name not in lock.requirements and name not in _TOOLING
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
    env_dir = Path(workspace).absolute() / ENV_DIR
    if _read_receipt(env_dir) is None:
        return None
    python = _env_python(env_dir)
    return python if python.is_file() else None


def env_command(workspace: Path) -> str:
    return f"ocean env --workspace {workspace} --lock <lock-datei> --lock-sha256 <sha256> --apply"


def _run(command: list[str], timeout: int, what: str) -> subprocess.CompletedProcess:
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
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
    base = Path(python) if python is not None else Path(sys.executable)
    version = _probe_version(base)
    if lock.python is not None and lock.python != version:
        raise PyenvError(f"Der Lock gilt für Python {lock.python}, der Interpreter ist Python {version}.")
    if wheelhouse is not None and not Path(wheelhouse).is_dir():
        raise PyenvError(f"Das Wheelhouse existiert nicht: {wheelhouse}", exit_code=2)

    workspace = Path(workspace).absolute()
    env_dir = workspace / ENV_DIR
    receipt = _read_receipt(env_dir)
    if env_dir.is_symlink() or (os.path.lexists(env_dir) and receipt is None):
        raise PyenvError(
            f"{env_dir} existiert und stammt nicht von 'ocean env'; es wird nichts verändert oder gelöscht."
        )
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
        if receipt is None:
            raise PyenvError(f"Unter {env_dir} gibt es keine mit 'ocean env' angelegte Umgebung.")
        if receipt["lock_sha256"] != lock.sha256:
            raise PyenvError("Die Umgebung wurde aus einem anderen Lock angelegt.")
        problems = _deviations(lock, _installed(_env_python(env_dir)))
        if problems:
            raise PyenvError("Die Umgebung weicht vom Lock ab: " + "; ".join(problems), exit_code=4)
        _write_receipt(env_dir, lock, _env_python(env_dir), version, created=receipt.get("created_at"))
        return {**report, "status": "verified"}

    if receipt is not None:
        raise PyenvError(
            f"{env_dir} ist bereits angelegt; mit --verify prüfen. Eine bestehende Umgebung wird nie überschrieben."
        )
    if not apply:
        return {**report, "status": "dry-run"}

    workspace.mkdir(parents=True, exist_ok=True)
    try:
        env_dir.mkdir()  # fails if it appeared meanwhile: we only ever remove what we made
    except FileExistsError as exc:
        raise PyenvError(f"{env_dir} ist inzwischen entstanden; nichts verändert.") from exc
    try:
        _run([str(base), "-m", "venv", str(env_dir)], 300, "venv")
        lock_copy = env_dir / LOCK_COPY
        lock_copy.write_bytes(lock.data)  # pip reads exactly the bytes that were hash-checked
        inner = _env_python(env_dir)
        _install(inner, lock_copy, Path(wheelhouse) if wheelhouse is not None else None)
        problems = _deviations(lock, _installed(inner))
        if problems:
            raise PyenvError("Die Umgebung weicht nach der Installation vom Lock ab: " + "; ".join(problems), exit_code=4)
        _write_receipt(env_dir, lock, inner, version)
    except BaseException:
        shutil.rmtree(env_dir, ignore_errors=True)
        raise
    return {**report, "status": "created"}
