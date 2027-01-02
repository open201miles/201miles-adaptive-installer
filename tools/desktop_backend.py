"""Own the bundled Windows Ocean runtime for the lifetime of the desktop application.

The native desktop shell opens this packaged entry point with a private workspace
and holds its stdin pipe. It consumes one readiness message from stdout.
"""
from __future__ import annotations

import argparse
import contextlib
import ctypes
import hashlib
import json
import os
import re
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import stat
import types
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

SCHEMA = "ellmos.ocean-desktop-runtime.v1"
DEVICE_CODE_REQUEST = b"P"
SIGN_IN_VARIABLE = "MILE201_DESKTOP_SIGN_IN"  # set by an app that understands "device_token" in the readiness message
DEVICE_FILE = "state/desktop-device.json"
DATABASE = "state/mile201.db"
PUBLIC_MARKER = "mile201.desktop-artifacts.json"
PUBLIC_WORKSPACE = "mile201.desktop-artifact-workspace.v1"
UPDATE_BACKUP = "mile201.desktop-update-backup.json"
REPLACED_STATE = "state.old-"  # short, because Windows may stop at 260 characters
RESOURCE_SCHEMA = "ellmos.ocean-desktop-resources.v1"
INPUT_FILES = (
    "bindings.template.json",
    "gui.zip",
    "modules.template.json",
    "skills/registry/components.json",
    "source-pins.json",
    "system.json",
)
HEALTH_TIMEOUT = 120.0
WATCH_INTERVAL = 0.5
SHUTDOWN_LIMIT = 60.0
ERROR_INSUFFICIENT_BUFFER = 122
APPMODEL_ERROR_NO_PACKAGE = 15700
FILE_ATTRIBUTE_REPARSE_POINT = 0x400


class DesktopRuntimeError(RuntimeError):
    """An installed desktop runtime could not be safely started or stopped."""


def _read_package_value(get_value: Callable[..., int]) -> str | None:
    """Read the OS package identity for this process; never infer it from a path."""
    length = ctypes.c_uint32(0)
    status = int(get_value(ctypes.byref(length), None))
    if status == APPMODEL_ERROR_NO_PACKAGE:
        return None
    if status != ERROR_INSUFFICIENT_BUFFER or length.value < 2:
        raise DesktopRuntimeError("Die Windows-App-Paketidentität konnte nicht sicher gelesen werden.")
    value = ctypes.create_unicode_buffer(length.value)
    status = int(get_value(ctypes.byref(length), value))
    if status != 0 or not value.value:
        raise DesktopRuntimeError("Die Windows-App-Paketidentität konnte nicht sicher gelesen werden.")
    return value.value


def _current_package(function: str) -> str | None:
    """Return a value only when Windows identifies this process as packaged."""
    if os.name != "nt":
        return None
    try:
        get_value = getattr(ctypes.WinDLL("kernel32", use_last_error=True), function)
        get_value.argtypes = [ctypes.POINTER(ctypes.c_uint32), ctypes.c_wchar_p]
        get_value.restype = ctypes.c_long
    except (AttributeError, OSError) as exc:
        raise DesktopRuntimeError("Die Windows-App-Paketidentität konnte nicht geprüft werden.") from exc
    return _read_package_value(get_value)


def _current_package_root() -> Path | None:
    root = _current_package("GetCurrentPackagePath")
    return None if root is None else Path(root)


def _current_package_version() -> str | None:
    full_name = _current_package("GetCurrentPackageFullName")  # Name_Version_Architecture_Resource_Publisher
    return None if full_name is None else full_name.split("_")[1]


def _desktop_package_identity(index: dict[str, Any], package_root: Path | None) -> dict[str, str]:
    identity = index if package_root is None else {
        "resource_index": index,
        "msix_package_root": str(package_root.resolve(strict=True)),
    }
    fingerprint = hashlib.sha256(
        json.dumps(identity, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    return {"schema": "ellmos.ocean-desktop-package.v1", "fingerprint": fingerprint}


def _is_reparse_point(path: Path) -> bool:
    metadata = path.lstat()
    return stat.S_ISLNK(metadata.st_mode) or bool(
        getattr(metadata, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT
    )


def _package_child(package_root: Path, relative_path: str) -> Path:
    """Resolve one MSIX child and reject redirects in every component."""
    root = Path(package_root)
    relative = Path(relative_path)
    if not root.is_absolute() or relative.is_absolute() or ".." in relative.parts:
        raise DesktopRuntimeError("Der MSIX-Paketpfad enthält eine ungültige relative Ressource.")
    try:
        cursor = root
        components = [cursor]
        for part in relative.parts:
            cursor = cursor / part
            components.append(cursor)
        for component in components:
            if _is_reparse_point(component):
                raise DesktopRuntimeError("Eine MSIX-Paketressource ist umgeleitet.")
        target = (root / relative).resolve(strict=True)
        resolved_root = root.resolve(strict=True)
    except OSError as exc:
        raise DesktopRuntimeError("Eine MSIX-Paketressource fehlt oder ist nicht lesbar.") from exc
    try:
        target.relative_to(resolved_root)
    except ValueError as exc:
        raise DesktopRuntimeError("Eine MSIX-Paketressource liegt außerhalb des Pakets.") from exc
    return target


def _assert_package_tree_has_no_reparse_points(root: Path) -> None:
    """Reject links and reparse points anywhere in a Git repository shipped in MSIX."""
    pending = [root]
    while pending:
        directory = pending.pop()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    metadata = entry.stat(follow_symlinks=False)
                    if stat.S_ISLNK(metadata.st_mode) or getattr(
                        metadata, "st_file_attributes", 0
                    ) & FILE_ATTRIBUTE_REPARSE_POINT:
                        raise DesktopRuntimeError("Ein MSIX-Git-Repository enthält eine Umleitung.")
                    if stat.S_ISDIR(metadata.st_mode):
                        pending.append(Path(entry.path))
        except OSError as exc:
            raise DesktopRuntimeError("Ein MSIX-Git-Repository ist nicht vollständig lesbar.") from exc


def _msix_git_repositories(
    resources: Path, package_root: Path | None, relative_repositories: list[str],
) -> list[Path]:
    """Validate the precise MSIX resource root and return only package-owned Git roots."""
    if package_root is None:
        return []
    package_root = Path(package_root)
    resources = Path(resources)
    expected_resources = _package_child(package_root, "ocean-runtime")
    try:
        relative_resources = resources.absolute().relative_to(package_root.absolute())
        actual_resources = _package_child(package_root, str(relative_resources))
        if not resources.is_dir() or not os.path.samefile(expected_resources, actual_resources):
            raise DesktopRuntimeError("Der MSIX-Paketpfad stimmt nicht mit mile201-Ressourcen überein.")
    except ValueError as exc:
        raise DesktopRuntimeError("Der MSIX-Paketpfad liegt außerhalb des erwarteten Pakets.") from exc
    except OSError as exc:
        raise DesktopRuntimeError("Der MSIX-Paketpfad konnte nicht sicher verglichen werden.") from exc

    repositories = []
    for relative in relative_repositories:
        if not relative or Path(relative).is_absolute() or ".." in Path(relative).parts:
            raise DesktopRuntimeError("Der MSIX-Paketindex enthält einen ungültigen Git-Pfad.")
        repo = _package_child(package_root, f"ocean-runtime/{relative}")
        git_dir = _package_child(package_root, f"ocean-runtime/{relative}/.git")
        if not repo.is_dir() or not git_dir.is_dir():
            raise DesktopRuntimeError("Ein MSIX-Git-Repository fehlt oder ist unvollständig.")
        _assert_package_tree_has_no_reparse_points(repo)
        if git_dir.resolve(strict=True) != git_dir:
            raise DesktopRuntimeError("Das Git-Verzeichnis im MSIX-Paket ist umgeleitet.")
        objects = git_dir / "objects"
        pack_dir = objects / "pack"
        for redirected_store in (objects / "info" / "alternates", objects / "info" / "http-alternates"):
            if redirected_store.exists():
                raise DesktopRuntimeError("Ein MSIX-Git-Repository verwendet einen externen Objektspeicher.")
        if pack_dir.exists() and any(pack_dir.glob("*.promisor")):
            raise DesktopRuntimeError("Ein MSIX-Git-Repository verwendet unvollständige Promisor-Objekte.")
        repositories.append(repo)
    if len({str(repo).casefold() for repo in repositories}) != len(repositories):
        raise DesktopRuntimeError("Der MSIX-Paketindex enthält doppelte Git-Repositorypfade.")
    return repositories


def _reset_package_gitconfig(
    *, git: Path, resources: Path, state: Path, package_root: Path | None,
    relative_repositories: list[str],
) -> tuple[Path, list[Path]]:
    """Rebuild the private config and allowlist exact repositories only for this MSIX process."""
    config = state / "package.gitconfig"
    if config.resolve(strict=False) != config or config.is_symlink():
        raise DesktopRuntimeError("Der mile201-Paket-Gitpfad darf nicht umgeleitet sein.")
    repositories = _msix_git_repositories(resources, package_root, relative_repositories)
    config.write_text("", encoding="utf-8")
    for repo in repositories:
        _git(git, state, "config", "--file", str(config), "--add", "safe.directory", str(repo))
    if repositories:
        recorded = _git(git, state, "config", "--file", str(config), "--get-all", "safe.directory").splitlines()
        expected = [str(repo) for repo in repositories]
        if recorded != expected:
            raise DesktopRuntimeError("Die MSIX-Git-Allowlist stimmt nicht mit den geprüften Repositories überein.")
    return config, repositories


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()  # hashlib.file_digest needs Python 3.11; we support 3.10
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _package_path(root: Path, relative_path: str) -> Path:
    path = (root / relative_path).resolve(strict=True)
    if not path.is_relative_to(root) or path == root:
        raise DesktopRuntimeError(f"Paketressource liegt außerhalb der Installation: {relative_path}.")
    return path


def _configure_environment(resources: Path, state: Path, *, public_artifacts: bool = False) -> Path | None:
    """Give child processes the package's platform tools and per-user configuration."""
    git = None if public_artifacts else _package_path(resources, "git/cmd/git.exe")
    windows = Path(os.environ["SYSTEMROOT"])
    environment = {
        key: os.environ[key]
        for key in ("SYSTEMROOT", "WINDIR", "USERNAME", "USERDOMAIN", "COMSPEC")
        if key in os.environ
    }
    if os.name == "nt" and "USERNAME" not in environment:
        environment["USERNAME"] = os.getlogin()  # the app passes no user name, but protecting the state files needs it
    folders = {
        "HOME": state / "profile",
        "USERPROFILE": state / "profile",
        "APPDATA": state / "profile" / "AppData" / "Roaming",
        "LOCALAPPDATA": state / "profile" / "AppData" / "Local",
        "TEMP": state / "temp",
        "TMP": state / "temp",
    }
    config = state / "package.gitconfig"
    protected_paths = list(folders.values())
    if git is not None:
        protected_paths.append(config)
    for path in protected_paths:
        if path.resolve(strict=False) != path:
            raise DesktopRuntimeError("Lokaler mile201-Datenpfad darf nicht umgeleitet sein.")
    for path in set(folders.values()):
        path.mkdir(parents=True, exist_ok=True)
    environment.update({key: str(path) for key, path in folders.items()})
    command_paths = [windows / "System32", windows]
    if git is not None:
        command_paths.insert(0, git.parent)
        environment.update({
            "GIT_CONFIG_GLOBAL": str(config),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_ALLOW_PROTOCOL": "file",
            "GIT_TERMINAL_PROMPT": "0",
        })
    environment.update({
        "PATH": os.pathsep.join(map(str, command_paths)),
        "PATHEXT": ".EXE;.COM;.CMD;.BAT",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUTF8": "1",
    })
    os.environ.clear()
    os.environ.update(environment)
    return git


def _git(git: Path, cwd: Path, *args: str) -> str:
    outcome = subprocess.run(
        [str(git), "-C", str(cwd), *args],
        stdin=subprocess.DEVNULL, capture_output=True, check=False, encoding="utf-8",
        errors="replace", timeout=35,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if outcome.returncode:
        raise DesktopRuntimeError(f"Paketquelle konnte nicht geprüft oder vorbereitet werden ({args[0]}).")
    return outcome.stdout.strip()


def _prepare_package(resources: Path, state: Path, git: Path) -> dict:
    from tools.ocean_lifecycle import _read_json

    composition = _package_path(resources, "composition")
    index = _read_json(_package_path(composition, "desktop-runtime.json"))
    if index.get("schema") != RESOURCE_SCHEMA:
        raise DesktopRuntimeError("Das installierte mile201-Paket enthält keinen unterstützten Ressourcenindex.")
    input_hashes = index.get("input_sha256")
    if not isinstance(input_hashes, dict) or set(input_hashes) != set(INPUT_FILES):
        raise DesktopRuntimeError("Der Ressourcenindex enthält keine vollständige Prüfsummenliste.")
    for name in INPUT_FILES:
        if _sha256(_package_path(composition, name)) != input_hashes[name]:
            raise DesktopRuntimeError(f"Prüfsumme der mile201-Paketressource weicht ab: {name}.")

    ocean_repo = _package_path(resources, "ocean")
    recipe = _package_path(composition, "recipe")
    bach = _package_path(composition, "bach")
    catalog = _read_json(composition / "modules.template.json")
    bindings = _read_json(composition / "bindings.template.json")
    entries = catalog.get("modules")
    rows = {item["id"]: item for item in entries} if isinstance(entries, list) else {}
    if not isinstance(entries, list) or len(rows) != len(entries):
        raise DesktopRuntimeError("Der Modulkatalog des mile201-Pakets enthält doppelte oder fehlende Einträge.")
    bach_source = rows["bach"]["source_of_truth"]
    bach_binding = bindings["bindings"]["module:bach"]
    if (
        bach_source.get("repository") != "bundled-source:bach"
        or bach_binding.get("repository") != "bundled-source:bach"
        or bach_binding.get("commit") != index["bach_commit"]
        or rows["bach"].get("commit_sha") != index["bach_commit"]
    ):
        raise DesktopRuntimeError("Der mile200-Modulkatalog stimmt nicht mit der gelieferten Bindung überein.")
    bach_source["repository"] = bach.as_uri()
    bach_binding["repository"] = bach.as_uri()
    bindings.pop("content_hash", None)
    canonical = json.dumps(bindings, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    bindings["content_hash"] = hashlib.sha256(canonical).hexdigest()
    package_root = _current_package_root()
    package_identity = _desktop_package_identity(index, package_root)

    mirrors = index.get("public_module_pins")
    if not isinstance(mirrors, dict) or not mirrors:
        raise DesktopRuntimeError("Der Ressourcenindex enthält keine lokalen Modulquellen.")
    mirror_entries = []
    for module_id, sha in mirrors.items():
        if not isinstance(module_id, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]*", module_id):
            raise DesktopRuntimeError("Ungültige Modulkennung im Paketindex.")
        if not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{40}", sha):
            raise DesktopRuntimeError(f"Ungültiger Commit-Pin im Paketindex: {module_id}.")
        row = rows.get(module_id)
        if not isinstance(row, dict) or row.get("commit_sha") != sha:
            raise DesktopRuntimeError(f"Modulquelle und Paketindex weichen ab: {module_id}.")
        mirror = _package_path(composition, f"module-mirrors/{module_id}")
        source = row.get("source_of_truth")
        remote = source.get("repository") if isinstance(source, dict) else None
        origin = urlsplit(remote) if isinstance(remote, str) else None
        if (
            origin is None or origin.scheme != "https" or origin.netloc != "github.com"
            or origin.query or origin.fragment
            or not re.fullmatch(r"/[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", origin.path)
        ):
            raise DesktopRuntimeError(f"Ungültige öffentliche Modulquelle: {module_id}.")
        mirror_entries.append((module_id, sha, mirror, remote))

    source_entries = [
        (ocean_repo, index.get("ocean_commit")),
        (recipe, index.get("recipe_commit")),
        (bach, index.get("bach_commit")),
        *((mirror, sha) for _, sha, mirror, _ in mirror_entries),
    ]
    if any(not isinstance(sha, str) or not re.fullmatch(r"[a-f0-9]{40}", sha)
           for _, sha in source_entries):
        raise DesktopRuntimeError("Der Ressourcenindex enthält einen ungültigen Quell-Pin.")
    relative_repositories = [
        "ocean", "composition/recipe", "composition/bach",
        *(f"composition/module-mirrors/{module_id}" for module_id, _, _, _ in mirror_entries),
    ]
    local_gitconfig, _ = _reset_package_gitconfig(
        git=git, resources=resources, state=state, package_root=package_root,
        relative_repositories=relative_repositories,
    )
    if any(_git(git, repo, "rev-parse", "HEAD") != sha for repo, sha in source_entries):
        raise DesktopRuntimeError("Eine mile201-Paketquelle weicht vom Ressourcenindex ab.")

    for _, _, mirror, remote in mirror_entries:
        _git(git, state, "config", "--file", str(local_gitconfig), "--add",
             f"url.{mirror.as_uri()}.insteadOf", remote)

    catalog_path = state / "modules.catalog.json"
    bindings_path = state / "component-bindings.json"
    for path, content in ((catalog_path, catalog), (bindings_path, bindings)):
        if path.resolve(strict=False) != path:
            raise DesktopRuntimeError("Die lokale mile201-Komposition darf nicht umgeleitet sein.")
        path.write_text(json.dumps(content, ensure_ascii=False) + "\n", encoding="utf-8")
    # The GUI source commit is independently checked by the existing archive
    # verifier and matched to BACH's pinned kit manifest during up.
    return {
        "bundles_root": recipe,
        "system_manifest": composition / "system.json",
        "modules_catalog": catalog_path,
        "skills_registry": composition / "skills" / "registry" / "components.json",
        "component_bindings": bindings_path,
        "source_pins": composition / "source-pins.json",
        "gui_archive": composition / "gui.zip",
        "gui_source_commit": index["gui_source_commit"],
        "gui_archive_sha256": input_hashes["gui.zip"],
        "desktop_package_identity": package_identity,
    }


def _compose_update_candidate(
    *, candidate_workspace: Path, options: dict[str, Any],
) -> None:
    """Apply and verify a package into a private workspace without starting BACH."""
    from tools import ocean_lifecycle as lifecycle

    candidate_workspace.mkdir(parents=True, exist_ok=False)
    transaction_options = {
        "bundles_root": options["bundles_root"],
        "system_manifest": options["system_manifest"],
        "skills_registry": options["skills_registry"],
        "workspace": candidate_workspace,
        "component_bindings": options["component_bindings"],
        "source_pins": options["source_pins"],
        "apply": True,
        "gui_archive": options["gui_archive"],
        "gui_source_commit": options["gui_source_commit"],
        "gui_archive_sha256": options["gui_archive_sha256"],
    }
    transaction, selected_catalog, catalog_hash = lifecycle._run_transaction_with_catalog_capture(
        modules_catalog=options["modules_catalog"], transaction_options=transaction_options,
    )
    plan = lifecycle.lifecycle_plan(transaction)
    lifecycle._assert_composition_complete(plan, candidate_workspace)
    lifecycle.select_runtime_provider(transaction["components"])
    manifest_path, lock_path = lifecycle.write_runtime_projection(candidate_workspace, transaction)
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        port = reservation.getsockname()[1]
    install = {
        "schema": "ellmos.open-ocean-install-state.v1",
        "recorded_at": lifecycle._now(),
        "workspace": str(candidate_workspace.resolve(strict=True)),
        "binding": lifecycle.new_install_binding(),
        "runtime_launch": {"host": "127.0.0.1", "port": port},
        "plan": plan,
        "projection": {"manifest": str(manifest_path), "lock": str(lock_path)},
        "desktop_package": options["desktop_package_identity"],
    }
    plan_paths = {
        key: str(options[key]) for key in
        ("bundles_root", "system_manifest", "modules_catalog", "skills_registry", "source_pins")
    }
    plan_paths["component_bindings"] = str(options["component_bindings"])
    bridge = lifecycle.build_bridge_config(plan_paths, transaction["components"], candidate_workspace, None)
    lifecycle._write_json_private(candidate_workspace / "ocean.gui-bridge.json", bridge)
    catalog = lifecycle.public_catalog_snapshot(selected_catalog, catalog_hash)
    lifecycle._publish_bach_module_catalog(candidate_workspace, catalog)
    lifecycle._write_json_atomic(candidate_workspace / "ocean.install.json", install)


def _stop_owned_runtime(workspace: Path, instance_id: str) -> None:
    from tools.ocean_lifecycle import RUNTIME_STATE, _read_json, _start_lock, down_for_workspace

    with _start_lock(workspace):
        state = _read_json(workspace / RUNTIME_STATE)
        if state.get("instance_id") != instance_id:
            raise DesktopRuntimeError("Die Desktop-App darf eine fremde mile201-Instanz nicht beenden.")
        if state.get("status") != "stopped" and not down_for_workspace(workspace).get("stopped"):
            raise DesktopRuntimeError("Die eigene mile201-Instanz konnte nicht bestätigt beendet werden.")


def _waiting_bytes() -> int | None:
    """Bytes waiting in the desktop-owned Windows pipe, or None once the app is gone. Never blocks or reads."""
    import ctypes
    import msvcrt
    from ctypes import wintypes

    pipe = msvcrt.get_osfhandle(sys.stdin.fileno())
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    file_type = kernel.GetFileType
    file_type.argtypes = [wintypes.HANDLE]
    file_type.restype = wintypes.DWORD
    if file_type(pipe) != 3:  # FILE_TYPE_PIPE
        return None

    peek = kernel.PeekNamedPipe
    peek.argtypes = [
        wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
        wintypes.LPDWORD, wintypes.LPDWORD, wintypes.LPDWORD,
    ]
    peek.restype = wintypes.BOOL
    waiting = wintypes.DWORD()
    if peek(pipe, None, 0, None, ctypes.byref(waiting), None):
        return waiting.value
    error = ctypes.get_last_error()
    if error in {109, 232, 233}:  # broken pipe, no data, or pipe disconnected
        return None
    raise ctypes.WinError(error)


def _parent_has_exited() -> bool:
    return _waiting_bytes() is None


def _end_descendants_with_this_process() -> None:
    """Whatever ends this process, even a crash, also ends the runtime it started.

    An orphaned runtime would keep the workspace busy and block every later start of the app.
    """
    from tools import windows_job

    job = windows_job.create_kill_on_close_job()  # the handle stays open until this process ends
    windows_job.assign_and_resume(job, types.SimpleNamespace(_handle=-1), resume=False)  # -1: this process


def _ready_origin(origin: str, *, status: str, health: str) -> str:
    parsed = urlsplit(origin)
    if (
        status != "running" or health != "ok"
        or parsed.scheme != "http" or parsed.netloc != f"127.0.0.1:{parsed.port}"
        or not parsed.port or parsed.path or parsed.query or parsed.fragment
    ):
        raise DesktopRuntimeError("mile201 hat keine eigene erreichbare Loopback-Instanz gemeldet.")
    return origin


def _device_code_console(source: str, workspace: str, instance_id: str) -> int:
    """Run the host's own ``devices pair`` in the console that _open_device_code_console created."""
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        return 1
    from tools import ocean_lifecycle as lifecycle

    result = 1
    try:
        if input("Einmalcode für den Zugang zu diesem mile201 anzeigen? [ja/N] ").strip().casefold() != "ja":
            return result
        root = Path(workspace)
        runtime = lifecycle._read_json(_package_child(root, lifecycle.RUNTIME_STATE))
        if (runtime.get("instance_id") != instance_id
                or lifecycle._control_request(runtime, "status", timeout=1.0).get("status") != "running"):
            raise DesktopRuntimeError("mile201 läuft nicht mehr.")
        sys.path.insert(0, source)
        from mile201.cli import main as mile201

        result = mile201(["devices", "pair", "--db", str(_package_child(root, "state/mile201.db"))])
    except (EOFError, KeyboardInterrupt):
        return result
    except (RuntimeError, OSError, ValueError, ImportError):
        print("Der Einmalcode konnte nicht erzeugt werden. Läuft mile201 noch?", file=sys.stderr)
    with contextlib.suppress(EOFError, KeyboardInterrupt):
        input("Eingabetaste drücken, um dieses Fenster zu schließen. ")
    return result


def _open_device_code_console(source: Path, workspace: Path, instance_id: str) -> subprocess.Popen:
    # The new console owns input and output: the code never enters the app's pipes or a log.
    return subprocess.Popen(
        [sys.executable, "-I", "-B", "-X", "utf8", "-c",
         "import sys; from tools.desktop_backend import _device_code_console as run; raise SystemExit(run(*sys.argv[1:]))",
         str(source), str(workspace), instance_id],
        creationflags=subprocess.CREATE_NEW_CONSOLE,
    )


def _reserve_port(previous_url: str) -> int:
    """Prefer the port of the last start: the window keeps the user's settings per address."""
    with contextlib.suppress(OSError, TypeError, ValueError), socket.socket() as reservation:
        reservation.bind(("127.0.0.1", urlsplit(previous_url).port))
        return reservation.getsockname()[1]
    with socket.socket() as reservation:
        reservation.bind(("127.0.0.1", 0))
        return reservation.getsockname()[1]


def _new_device_token() -> tuple[str, str]:
    token = "m201d_" + secrets.token_urlsafe(32)
    return token, hashlib.sha256(token.encode("ascii")).hexdigest()


def _renew_device(workspace: Path) -> str | None:
    """Give the device of the app's own window a new token while no host runs; None if there is no such device.

    Whoever got hold of the previous token, say from a window that outlived its host, can never use it on a host.
    The device keeps its ID, and with it its private chats.
    """
    if not all(os.path.lexists(workspace / name) for name in (DEVICE_FILE, DATABASE)):
        return None
    try:
        device_id = json.loads(_package_child(workspace, DEVICE_FILE).read_text(encoding="utf-8")).get("id")
    except (ValueError, AttributeError):  # a damaged file counts as missing
        return None
    token, digest = _new_device_token()
    with contextlib.closing(sqlite3.connect(_package_child(workspace, DATABASE), timeout=10)) as db, db:
        renewed = db.execute("UPDATE device_credentials SET digest = ? WHERE id = ? AND revoked_at IS NULL",
                             (digest, str(device_id))).rowcount
    return token if renewed else None


def _add_device(source: Path, workspace: Path) -> str:
    """Register the app's own window in the host's database, as the enrollment page would with a code.

    Someone who has just installed the app has no other device that could show a code. Nothing is sent to the
    port of the host, and the token is never written to disk.
    """
    from tools import ocean_lifecycle as lifecycle

    sys.path.insert(0, str(source))
    from mile201.db import Mile201DB
    from mile201.device_auth import create_pairing_code

    db = Mile201DB(db_path=str(_package_child(workspace, DATABASE)))
    code = create_pairing_code(db)
    device_id, (token, digest) = uuid.uuid4().hex, _new_device_token()
    if not db.enroll_device(hashlib.sha256(code.encode("ascii")).hexdigest(), now=int(time.time()),
                            device_id=device_id, label="mile201 Windows-App", digest=digest):
        raise DesktopRuntimeError("mile201 hat das App-Fenster nicht als Gerät angenommen.")
    lifecycle._write_json_private(workspace / DEVICE_FILE, {"id": device_id})
    return token


def _reply_and_wait(reply_stream, origin: str, parent_closed: Callable[[], bool],
                    open_console: Callable[[], subprocess.Popen] | None = None,
                    runtime_alive: Callable[[], bool] = lambda: True, device_token: str | None = None) -> None:
    if parent_closed():
        return
    ready = {"schema": SCHEMA, "status": "ready", "origin": origin}
    if device_token is not None:
        ready["device_token"] = device_token  # this pipe belongs to the app; the token goes nowhere else
    print(json.dumps(ready), file=reply_stream, flush=True)
    console = None
    try:
        # Wait after startup, so the parent pipe cannot overlap
        # with launching a Git or runtime subprocess.
        while (waiting := _waiting_bytes()) is not None:
            if not runtime_alive():
                raise DesktopRuntimeError("mile201 wurde unerwartet beendet.")
            request = os.read(sys.stdin.fileno(), waiting) if waiting else b""
            if not request:
                time.sleep(WATCH_INTERVAL)
            elif (open_console is not None and DEVICE_CODE_REQUEST in request
                    and (console is None or console.poll() is not None)):
                try:
                    console = open_console()
                except OSError:
                    print("Das Fenster für den Einmalcode konnte nicht geöffnet werden.", file=sys.stderr)
    finally:
        if console is not None and console.poll() is None:
            with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                console.terminate()
                console.wait(timeout=3)


def _public_artifacts(resources: Path, expected_sha256: str | None):
    from tools import desktop_artifacts

    if not Path(desktop_artifacts.__file__).resolve(strict=True).is_relative_to(resources):
        raise DesktopRuntimeError("Der öffentliche mile201-Desktop benötigt seine mitgelieferten Laufzeitwerkzeuge.")
    package_root = _current_package_root()
    if package_root is None:
        if expected_sha256 is None:
            raise DesktopRuntimeError("Der öffentliche Desktop-Index benötigt eine externe SHA-256-Prüfsumme.")
    elif _package_child(package_root, "ocean-runtime") != resources:
        raise DesktopRuntimeError("Öffentliche mile201-Ressourcen liegen außerhalb des zugehörigen MSIX-Pakets.")
    return desktop_artifacts.verify(
        _package_child(resources, desktop_artifacts.INDEX),
        _package_child(resources, desktop_artifacts.HOST_ARCHIVE),
        _package_child(resources, desktop_artifacts.GUI_ARCHIVE),
        _package_child(resources, desktop_artifacts.ROLE_LIBRARY),
        index_sha256=expected_sha256,
    )


def _is_package_update(known: dict[str, Any], identity: dict[str, Any]) -> bool:
    """Whether a newer version of the app opens the workspace. Only Windows knows the version of a package."""
    if known == identity:
        return False
    old, new = known.get("package_version"), identity["package_version"]
    if known.get("schema") != PUBLIC_WORKSPACE or old is None or new is None or old == new:
        raise DesktopRuntimeError("Der Workspace ist an ein anderes öffentliches Desktop-Paket gebunden.")
    if [int(part) for part in new.split(".")] < [int(part) for part in old.split(".")]:
        raise DesktopRuntimeError(f"Die Daten gehören zur neueren Version {old} von mile201. Installiert ist {new}.")
    return True


def _copy_to_disk(source: str, target: str) -> None:
    shutil.copyfile(source, target)
    with open(target, "rb+") as stream:
        os.fsync(stream.fileno())  # the new version changes the original next
    shutil.copystat(source, target)


def _back_up_state(workspace: Path, known: dict[str, Any]) -> None:
    """Keep the data as the old version left it until the new one has answered."""
    from tools import desktop_update

    state, copy = workspace / "state", workspace / f"{REPLACED_STATE}{secrets.token_hex(4)}"
    try:
        if state.exists():
            desktop_update._safe_tree(state)
            shutil.copytree(state, copy, copy_function=_copy_to_disk)
        else:
            copy.mkdir()
        desktop_update._write_json_atomic(workspace / UPDATE_BACKUP, {"marker": known, "folder": copy.name})
    except (OSError, desktop_update.DesktopUpdateError) as exc:
        desktop_update.discard(copy)
        raise DesktopRuntimeError("Vor dem Update ließ sich keine Sicherung anlegen. Die Daten sind unverändert.") from exc


def _undo_unfinished_update(workspace: Path, known: dict[str, Any]) -> None:
    """A backup of the version in the marker means that the next version never answered. Take it back.

    Can be interrupted and repeated: once the backup has become the state again, its record names nothing.
    """
    from tools import desktop_update, ocean_lifecycle as lifecycle

    record = lifecycle._read_json(workspace / UPDATE_BACKUP, missing={})
    folder, state = str(record.get("folder")), workspace / "state"
    if (record.get("marker") == known and re.fullmatch(re.escape(REPLACED_STATE) + "[0-9a-f]{8}", folder)
            and (workspace / folder).is_dir()):
        backup = _package_child(workspace, folder)
        if state.exists():
            desktop_update._when_free(os.replace, state, workspace / f"{REPLACED_STATE}{secrets.token_hex(4)}")
        desktop_update._when_free(os.replace, backup, state)
    _discard_backups(workspace)


def _discard_backups(workspace: Path) -> None:
    from tools import desktop_update

    for leftover in [workspace / UPDATE_BACKUP, *workspace.glob(f"{REPLACED_STATE}*")]:
        if os.path.lexists(leftover):
            desktop_update.discard(leftover)


def _serve_public(workspace: Path, resources: Path, state: Path, parent_closed: Callable[[], bool],
                  expected_sha256: str | None) -> None:
    artifacts = _public_artifacts(resources, expected_sha256)
    if parent_closed():
        return
    if state == resources or state.is_relative_to(resources):
        raise DesktopRuntimeError("Der öffentliche Desktop-Zustand gehört außerhalb des Pakets.")
    marker = workspace / PUBLIC_MARKER
    identity = {"schema": PUBLIC_WORKSPACE, "package_version": _current_package_version(),
                "index_sha256": artifacts.index_sha256, "host_commit": artifacts.host_commit}
    if state.exists() and not state.is_dir():
        raise DesktopRuntimeError("Der öffentliche Desktop-Zustand benötigt ein reguläres Verzeichnis.")
    sign_in = os.environ.get(SIGN_IN_VARIABLE) == "1"  # the next line clears the environment
    _configure_environment(resources, state, public_artifacts=True)
    from tools import desktop_artifacts, desktop_update, ocean_lifecycle as lifecycle, windows_job

    _end_descendants_with_this_process()

    reply_stream = sys.stdout
    instance_id = None
    with lifecycle._start_lock(state):
        if any(os.path.lexists(workspace / name) for name in (lifecycle.INSTALL_STATE, ".git")):
            raise DesktopRuntimeError("Dieser Workspace gehört zu einer anderen Installationsart.")
        known, updating = None, False
        if os.path.lexists(marker):
            if _package_child(workspace, marker.name) != marker:
                raise DesktopRuntimeError("Die Kennung des Workspace darf nicht umgeleitet sein.")
            known = lifecycle._read_json(marker)
            updating = _is_package_update(known, identity)
        elif workspace.exists() and (not workspace.is_dir() or any(
            # What a first start leaves behind when it fails before the marker is written.
            path.name != lifecycle.START_LOCK and not path.match(f".{marker.name}.*.tmp") for path in workspace.iterdir()
        )):
            raise DesktopRuntimeError("Das öffentliche Desktop-Paket benötigt einen eigenen freien Workspace.")
        for name in (lifecycle.START_LOCK, lifecycle.RUNTIME_STATE, lifecycle.RUNTIME_SPEC,
                     "logs", "logs/runtime.log", "logs/supervisor.log"):
            if os.path.lexists(workspace / name):
                _package_child(workspace, name)
        if parent_closed():
            return
        workspace.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix="verified-runtime-", dir=state))
        try:
            with lifecycle._start_lock(workspace), contextlib.redirect_stdout(sys.stderr):
                lifecycle.assert_mile201_update_clear(workspace)
                previous = lifecycle._read_json(workspace / lifecycle.RUNTIME_STATE, missing={})
                port = _reserve_port(str(previous.get("runtime_url") or ""))
                lifecycle._assert_runtime_start_available(workspace, host="127.0.0.1", port=port)
                for leftover in state.glob("verified-runtime-*"):  # nothing runs here, so a crash left it behind
                    if leftover != staging:
                        shutil.rmtree(leftover, ignore_errors=True)
                if known is not None:
                    _undo_unfinished_update(workspace, known)
                if updating:
                    _back_up_state(workspace, known)
                else:
                    lifecycle._write_json_private(marker, identity)
                source, gui, manifest_sha256 = artifacts.materialize(staging)
                launch = lifecycle._mile201_source_runtime_spec(
                    source, workspace, "mile201", "127.0.0.1", port,
                    ["--gui-dist", str(gui), "--gui-manifest-sha256", manifest_sha256,
                     "--role-library", str(_package_child(resources, desktop_artifacts.ROLE_LIBRARY)),
                     "--role-library-sha256", artifacts.role_library_sha256],
                    executable=Path(sys.executable).absolute(), components=[],
                )
                device_token = None
                if sign_in:
                    try:
                        device_token = _renew_device(workspace)
                    except Exception as error:  # a second device would not see the private chats of the first
                        sign_in = False
                        print(f"Die App konnte sich nicht selbst anmelden ({type(error).__name__}).", file=sys.stderr)
                runtime = lifecycle._start_runtime_launch_locked(
                    launch, workspace, host="127.0.0.1", port=port, startup_timeout=HEALTH_TIMEOUT,
                )
                instance_id = runtime["instance_id"]
                # Every user of this computer can take a free port. An answer alone does not show who gave it.
                if windows_job.loopback_listener_pids(port) != {runtime["child_pid"]}:
                    raise DesktopRuntimeError(
                        "Ein anderes Programm verwendet die lokale Adresse von mile201. Öffne mile201 bitte noch einmal."
                    )
                origin = _ready_origin(runtime["runtime_url"], status=runtime["status"], health="ok")
                if updating:
                    # From here on the data belongs to this version. Nobody could use the app before.
                    desktop_update._write_json_atomic(marker, identity)
                    _discard_backups(workspace)
                if sign_in and device_token is None:
                    try:
                        device_token = _add_device(source, workspace)
                    except Exception as error:  # the app still opens and offers the code from the menu
                        print(f"Die App konnte sich nicht selbst anmelden ({type(error).__name__}).", file=sys.stderr)
            _reply_and_wait(reply_stream, origin, parent_closed,
                            lambda: _open_device_code_console(source, workspace, instance_id),
                            lambda: windows_job.process_is_alive(runtime["supervisor_pid"]), device_token)
        finally:
            if instance_id is not None:
                # A stop that hangs must not keep the app from starting again.
                limit = threading.Timer(SHUTDOWN_LIMIT, os._exit, (1,))
                limit.daemon = True
                limit.start()
                with contextlib.redirect_stdout(sys.stderr):
                    _stop_owned_runtime(workspace, instance_id)
            shutil.rmtree(staging, ignore_errors=True)  # the next start removes what is still in use


def _serve(workspace: Path, resources: Path, parent_closed: Callable[[], bool],
           *, public_runtime_sha256: str | None = None) -> None:
    if parent_closed():
        return
    if resources != Path(__file__).resolve().parent:
        raise DesktopRuntimeError("mile201 wurde außerhalb seiner installierten Paketressourcen gestartet.")
    if Path(sys.executable).resolve(strict=True) != _package_path(resources, "python/python.exe"):
        raise DesktopRuntimeError("mile201 benötigt seinen mitgelieferten Python-Interpreter.")
    if workspace == resources or workspace.is_relative_to(resources):
        raise DesktopRuntimeError("mile201 benötigt einen eigenen lokalen Benutzerdatenordner.")
    state = workspace.with_name(workspace.name + "-desktop")
    if state.resolve(strict=False) != state:
        raise DesktopRuntimeError("Der lokale mile201-Desktop-Datenpfad darf nicht umgeleitet sein.")
    from tools import desktop_artifacts

    if public_runtime_sha256 is not None or any(
        os.path.lexists(resources / name) for name in (desktop_artifacts.INDEX, desktop_artifacts.HOST_ARCHIVE)
    ):
        _serve_public(workspace, resources, state, parent_closed, public_runtime_sha256)
        return
    workspace.parent.mkdir(parents=True, exist_ok=True)
    # Ocean computes legacy home-based defaults during import. Give it the
    # package profile before any of those defaults are evaluated.
    git = _configure_environment(resources, state)
    from tools import desktop_update, ocean_lifecycle as lifecycle
    INSTALL_STATE = lifecycle.INSTALL_STATE
    start_installed_runtime = lifecycle.start_installed_runtime
    up_from_paths = lifecycle.up_from_paths

    reply_stream = sys.stdout
    instance_id = None
    with lifecycle._start_lock(state):
        try:
            with contextlib.redirect_stdout(sys.stderr):
                if parent_closed():
                    return
                if (state / desktop_update.JOURNAL_NAME).is_file():
                    desktop_update.recover_interrupted_update(workspace)
                if (workspace / INSTALL_STATE).is_file():
                    old_install, old_receipt = lifecycle._read_json_snapshot(workspace / INSTALL_STATE)
                    old_receipt_sha = hashlib.sha256(old_receipt).hexdigest()
                    desktop_update.validate_existing_owner(workspace, old_receipt_sha)
                    update_root = Path(tempfile.mkdtemp(prefix=".ocean-update-", dir=workspace.parent))
                    candidate_workspace = update_root / "workspace"
                    candidate_profile = update_root / "profile"
                    try:
                        candidate_git = _configure_environment(resources, candidate_profile)
                        options = _prepare_package(resources, candidate_profile, candidate_git)
                        package_identity = options["desktop_package_identity"]
                        installed_identity = old_install.get("desktop_package")
                        if installed_identity == package_identity:
                            _configure_environment(resources, state)
                            result = start_installed_runtime(
                                workspace, host="127.0.0.1", health_timeout=HEALTH_TIMEOUT,
                            )
                        else:
                            _compose_update_candidate(
                                candidate_workspace=candidate_workspace, options=options,
                            )
                            if parent_closed():
                                raise DesktopRuntimeError(
                                    "Die Desktop-App wurde während der Paketprüfung geschlossen."
                                )
                            _configure_environment(resources, state)

                            def start_old_after_rollback() -> dict[str, Any]:
                                return lifecycle._start_installed_runtime_locked(
                                    workspace, host="127.0.0.1", health_timeout=HEALTH_TIMEOUT,
                                )

                            result = desktop_update.promote_staged_generation(
                                workspace=workspace,
                                candidate_workspace=candidate_workspace,
                                profile=state,
                                candidate_profile=candidate_profile,
                                expected_previous_receipt_sha256=old_receipt_sha,
                                start_previous_after_rollback=start_old_after_rollback,
                                parent_closed=parent_closed,
                                health_timeout=HEALTH_TIMEOUT,
                            )
                            if result.get("closed"):
                                return
                            if result.get("update_rolled_back"):
                                print("mile201-Desktop: Paketupdate wurde zurückgerollt; alter Stand läuft.",
                                      file=sys.stderr, flush=True)
                        if result.get("reused") is not False:
                            raise DesktopRuntimeError("Dieser mile201-Workspace läuft bereits außerhalb der Desktop-App.")
                    except (DesktopRuntimeError, desktop_update.DesktopUpdateError, RuntimeError, OSError, ValueError,
                            KeyError, TypeError, subprocess.SubprocessError) as update_error:
                        if parent_closed():
                            return
                        _configure_environment(resources, state)
                        # A package-preflight error has not modified the active generation.
                        # Promotion errors fail closed because their journal may require recovery.
                        if (state / desktop_update.JOURNAL_NAME).exists():
                            raise DesktopRuntimeError("mile201-Update benötigt Recovery.") from update_error
                        desktop_update.validate_existing_owner(workspace, old_receipt_sha)
                        print(f"mile201-Desktop: Paketupdate nicht möglich; nutze den vorhandenen Stand: {update_error}",
                              file=sys.stderr, flush=True)
                        result = start_installed_runtime(
                            workspace, host="127.0.0.1", health_timeout=HEALTH_TIMEOUT,
                        )
                    finally:
                        _configure_environment(resources, state)
                        if not (state / desktop_update.JOURNAL_NAME).exists():
                            desktop_update.discard(update_root)
                else:
                    options = _prepare_package(resources, state, git)
                    if parent_closed():
                        return
                    with socket.socket() as reservation:
                        reservation.bind(("127.0.0.1", 0))
                        port = reservation.getsockname()[1]
                    result = up_from_paths(
                        workspace=workspace, host="127.0.0.1", port=port,
                        health_timeout=HEALTH_TIMEOUT, **options,
                    )
                runtime = result["runtime"]
                instance_id = runtime["instance_id"]
                origin = _ready_origin(runtime["url"], status=runtime["status"], health=runtime["health"])
            _reply_and_wait(reply_stream, origin, parent_closed)
        finally:
            if instance_id is not None:
                with contextlib.redirect_stdout(sys.stderr):
                    _stop_owned_runtime(workspace, instance_id)


def main() -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="backslashreplace")
    parser = argparse.ArgumentParser(description="Startet die lokale Laufzeit der mile201-Desktop-App.")
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--resources", type=Path, required=True)
    parser.add_argument("--public-runtime-sha256", help="Externer SHA-256-Pin für ein portables öffentliches Paket")
    args = parser.parse_args()
    try:
        if not args.workspace.is_absolute() or not args.resources.is_absolute():
            raise DesktopRuntimeError("mile201-Desktop-Pfade müssen absolut sein.")
        workspace = args.workspace.resolve(strict=False)
        if workspace != args.workspace:
            raise DesktopRuntimeError("Der mile201-Workspace darf nicht umgeleitet sein.")
        resources = args.resources.resolve(strict=True)
        from tools import desktop_artifacts

        if args.public_runtime_sha256 is None and not any(os.path.lexists(resources / name) for name in (
            desktop_artifacts.INDEX, desktop_artifacts.HOST_ARCHIVE, "composition/desktop-runtime.json",
        )):
            raise DesktopRuntimeError("Das mile201-Paket enthält keinen Desktop-Ressourcenindex.")
        _serve(workspace, resources, _parent_has_exited, public_runtime_sha256=args.public_runtime_sha256)
    except (RuntimeError, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        # The cause can name folders of the user. It stays out of the reason below, which the app shows.
        print(f"mile201-Desktop-Laufzeit: {error}" + (f" ({error.__cause__})" if error.__cause__ else ""), file=sys.stderr)
        if isinstance(error, DesktopRuntimeError):
            # The app shows this line. It reads at most 4096 bytes, and JSON can turn one character into twelve.
            with contextlib.suppress(OSError):
                print(json.dumps({"schema": SCHEMA, "status": "failed", "reason": str(error)[:300]}), flush=True)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
