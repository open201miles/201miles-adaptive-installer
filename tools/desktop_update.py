"""Journaled promotion of a fully composed runtime generation.

This module deliberately accepts a separately composed candidate workspace. It
does not fetch or trust package inputs itself; desktop_backend owns that step,
and tools/mile201_update.py does for workspaces set up with ``ocean up``
(``mile201=True``).
The active workspace is changed only while its lifecycle start lock is held.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Callable

JOURNAL_SCHEMA = "ellmos.ocean-desktop-update-transaction.v1"
JOURNAL_NAME = ".desktop-update-transaction.json"
_WORKSPACE_FILES = (
    "ocean.install.json",
    "sovereign.manifest.json",
    "sovereign.lock.json",
    "ocean.gui-bridge.json",
    "ocean-dev.activation-log.json",
)
_PROFILE_FILES = ("package.gitconfig", "modules.catalog.json", "component-bindings.json")
_RUNTIME_FILES = ("ocean.runtime.json", "ocean.runtime-spec.json")
_CATALOG_REL = Path("state/data/catalog/.MODULES/modules.catalog.json")
_GENERATION_HISTORY = ".previous-generations"
MILE201_PROFILE = ".mile201-updates"


class DesktopUpdateError(RuntimeError):
    """A packaged generation could not be promoted or safely recovered."""


def validate_existing_owner(workspace: Path, expected_receipt_sha256: str) -> None:
    """Prove that a prior install belongs here and is stopped before staging work."""
    from tools import ocean_lifecycle as lifecycle
    from tools.install_binding import binding_for_runtime

    workspace = workspace.resolve(strict=True)
    install, raw = _read_json_snapshot(workspace / lifecycle.INSTALL_STATE)
    if hashlib.sha256(raw).hexdigest() != expected_receipt_sha256:
        raise DesktopUpdateError("Der aktive Installationsbeleg änderte sich vor dem Update.")
    if binding_for_runtime(install, raw, workspace) is None:
        raise DesktopUpdateError("Die vorhandene Installation gehört nicht nachweislich diesem Host-Workspace.")
    runtime = lifecycle._read_json(workspace / lifecycle.RUNTIME_STATE, missing={})
    if runtime and runtime.get("status") != "stopped":
        raise DesktopUpdateError("Ein vorhandener Runtime-Owner ist aktiv oder nicht nachweislich gestoppt.")
    if runtime and lifecycle._runtime_endpoint_open(runtime):
        raise DesktopUpdateError("Der gespeicherte Runtime-Endpunkt ist aktiv; Paketupdate abgebrochen.")
    launch = install.get("runtime_launch")
    if isinstance(launch, dict):
        host, port = launch.get("host"), launch.get("port")
        if host in {"127.0.0.1", "localhost"} and isinstance(port, int):
            if lifecycle._tcp_endpoint_open(host, port):
                raise DesktopUpdateError("Der Installationsendpunkt ist belegt; Eigentümer nicht verifiziert.")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()  # hashlib.file_digest needs Python 3.11; we support 3.10
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _when_free(action: Callable[..., Any], *args: Any) -> None:
    """Windows denies a rename or removal while a virus scanner or a backup reads the file: wait for it, bounded."""
    from tools.runtime_supervisor import ATOMIC_REPLACE_ATTEMPTS, ATOMIC_REPLACE_RETRY_SECONDS

    for attempt in range(ATOMIC_REPLACE_ATTEMPTS):
        try:
            action(*args)
            return
        except PermissionError:
            if attempt == ATOMIC_REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(ATOMIC_REPLACE_RETRY_SECONDS)


def _write_json_atomic(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    payload = (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n").encode("utf-8")
    try:
        with temporary.open("xb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        _when_free(os.replace, temporary, path)
    except OSError:
        temporary.unlink(missing_ok=True)
        raise


def _read_json_snapshot(path: Path) -> tuple[dict[str, Any], bytes]:
    raw = path.read_bytes()
    value = json.loads(raw.decode("utf-8"))
    if not isinstance(value, dict):
        raise DesktopUpdateError(f"Update-Metadaten sind kein JSON-Objekt: {path.name}")
    return value, raw


def _physical_directory(path: Path, *, must_exist: bool) -> Path:
    if path.is_symlink():
        raise DesktopUpdateError(f"Update-Pfad ist umgeleitet: {path}")
    try:
        resolved = path.resolve(strict=must_exist)
    except OSError as exc:
        raise DesktopUpdateError(f"Update-Pfad ist nicht lesbar: {path}") from exc
    if resolved != path.absolute():
        raise DesktopUpdateError(f"Update-Pfad ist nicht physisch kanonisch: {path}")
    if must_exist and not path.is_dir():
        raise DesktopUpdateError(f"Update-Pfad ist kein Verzeichnis: {path}")
    return resolved


def _safe_tree(root: Path) -> None:
    """Reject redirects and special files before copying or replacing user state."""
    _physical_directory(root, must_exist=True)
    for path in root.rglob("*"):
        if path.is_symlink() or not (path.is_dir() or path.is_file()):
            raise DesktopUpdateError(f"Update-Baum enthält einen umgeleiteten oder speziellen Pfad: {path}")


def _copy_state_snapshot(source: Path, destination: Path) -> None:
    if source.exists():
        _safe_tree(source)
        shutil.copytree(source, destination, copy_function=shutil.copy2)
    else:
        destination.mkdir(parents=True)


def _tree_sha256(root: Path) -> str | None:
    if not root.exists():
        return None
    _safe_tree(root)
    digest = hashlib.sha256()
    for path in sorted(root.rglob("*"), key=lambda item: item.relative_to(root).as_posix()):
        relative = path.relative_to(root).as_posix().encode("utf-8")
        if path.is_dir():
            digest.update(b"D\0" + relative + b"\0")
        else:
            digest.update(b"F\0" + relative + b"\0" + bytes.fromhex(_sha256(path)))
    return digest.hexdigest()


def _assert_runtime_stopped(
    workspace: Path,
    expected_receipt_sha256: str | set[str],
    *, known_launches: tuple[dict[str, Any], ...] = (),
) -> None:
    """Require lifecycle acknowledgement and a fresh closed-endpoint readback."""
    from tools import ocean_lifecycle as lifecycle
    from tools.install_binding import runtime_binding_matches
    install_path = workspace / lifecycle.INSTALL_STATE
    accepted = {expected_receipt_sha256} if isinstance(expected_receipt_sha256, str) else expected_receipt_sha256
    install = None
    raw = None
    if install_path.is_file():
        install, raw = _read_json_snapshot(install_path)
        if hashlib.sha256(raw).hexdigest() not in accepted:
            raise DesktopUpdateError("Der Runtime-Beleg änderte sich vor dem Stop-Nachweis.")
    runtime = lifecycle._read_json(workspace / lifecycle.RUNTIME_STATE, missing={})
    if runtime.get("status") == "running":
        if install is None or raw is None or not runtime_binding_matches(install, raw, runtime, workspace):
            raise DesktopUpdateError("Eine nicht gebundene Runtime ist aktiv; Generation bleibt unangetastet.")
        stopped = lifecycle.down_for_workspace(workspace)
        if not isinstance(stopped, dict) or stopped.get("stopped") is not True:
            raise DesktopUpdateError("mile201 bestätigte den Runtime-Stop nicht; Generation bleibt erhalten.")
        runtime = lifecycle._read_json(workspace / lifecycle.RUNTIME_STATE, missing={})
    if runtime and runtime.get("status") != "stopped":
        raise DesktopUpdateError("Runtime-Status ist nach Stop nicht nachweislich gestoppt.")
    if runtime:
        try:
            if lifecycle._runtime_endpoint_open(runtime):
                raise DesktopUpdateError("Runtime-Endpunkt antwortet nach Stop weiterhin.")
        except lifecycle.LifecycleError as exc:
            raise DesktopUpdateError("Runtime-Endpunkt lässt sich nach Stop nicht verifizieren.") from exc
    launches = list(known_launches)
    if isinstance(install, dict) and isinstance(install.get("runtime_launch"), dict):
        launches.append(install["runtime_launch"])
    for launch in launches:
        host, port = launch.get("host"), launch.get("port")
        if host in {"127.0.0.1", "localhost"} and isinstance(port, int):
            if lifecycle._tcp_endpoint_open(host, port):
                raise DesktopUpdateError("Installationsendpunkt ist nach Stop weiterhin geöffnet.")


def _archive_previous_generation(backup: Path, profile: Path, journal: dict[str, Any]) -> None:
    """Keep the replaced generation with a verifiable manifest instead of discarding unknown local content."""
    for index, item in enumerate(journal["items"]):
        if item["kind"] == "environment" and (backup / f"item-{index}").exists():
            shutil.rmtree(backup / f"item-{index}")  # rebuilt from its lock at any time, and its symlinks cannot be archived
    history = profile / _GENERATION_HISTORY
    history.mkdir(exist_ok=True)
    _physical_directory(history, must_exist=True)
    entries = []
    for path in sorted(backup.iterdir(), key=lambda item: item.name):
        if path.name == "previous-generation.json":
            continue
        digest = _tree_sha256(path) if path.is_dir() else _sha256(path)
        entries.append({"name": path.name, "sha256": digest, "kind": "directory" if path.is_dir() else "file"})
    _write_json_atomic(backup / "previous-generation.json", {
        "schema": "ellmos.ocean-desktop-previous-generation.v1",
        "workspace": journal["workspace"],
        "replaced_by_receipt_sha256": journal["candidate_receipt_sha256"],
        "previous_receipt_sha256": journal["old_receipt_sha256"],
        "entries": entries,
    })
    # Short, because Windows may stop at 260 characters.
    _when_free(os.replace, backup, history / f"generation-{uuid.uuid4().hex[:8]}")


def discard(path: Path) -> None:
    """Remove an update's own leftover. One that cannot be removed is named; it never stops an update or a start."""
    try:
        _cleanup_owned(path, path.parent)
    except (OSError, DesktopUpdateError) as exc:
        print(f"Ein Rest des Updates blieb liegen: {path} ({exc})", file=sys.stderr)


def _settle(journal_path: Path, *leftovers: Path) -> None:
    """The workspace holds one whole generation again, so nothing from here on may keep it from starting."""
    for path in leftovers:
        discard(path)
    try:
        _when_free(journal_path.unlink, True)
    except OSError as exc:
        print(f"Das Update ist beendet, sein Journal blieb liegen: {journal_path} ({exc})", file=sys.stderr)


def _complete(journal_path: Path, journal: dict[str, Any], backup: Path, stage_root: Path) -> None:
    """The new generation is the installed one: archive the replaced one where it can be archived."""
    profile = journal_path.parent
    if backup.parent == profile and backup.exists():  # otherwise it was archived before the update was killed
        try:
            _archive_previous_generation(backup, profile, journal)
        except (OSError, DesktopUpdateError) as exc:
            print(f"Die ersetzte Version ließ sich nicht archivieren und bleibt in {backup}: {exc}", file=sys.stderr)
    _settle(journal_path, stage_root)


def _restore_state(profile: Path, journal: dict[str, Any]) -> None:
    """Put back the data from before the update; what the new host left is kept, people may have worked with it."""
    state, snapshot = Path(journal["workspace"]) / "state", Path(journal["state_snapshot"])
    try:
        if _tree_sha256(state) == journal["state_before_sha256"]:
            return
    except (OSError, DesktopUpdateError):
        pass  # for example a link the new host created
    if journal["state_was_present"] and _tree_sha256(snapshot) != journal["state_before_sha256"]:
        raise DesktopUpdateError("Die Datensicherung des Updates fehlt oder ist beschädigt; der jetzige Stand bleibt.")
    if os.path.lexists(state):
        kept = profile / f"discarded-state-{uuid.uuid4().hex[:8]}"
        _when_free(os.replace, state, kept)  # needs no disk space and cannot stop halfway
        print(f"Der Datenstand der neuen Version wurde aufgehoben: {kept}", file=sys.stderr)
    if journal["state_was_present"]:
        _when_free(os.replace, snapshot, state)


def _take_back(workspace: Path, journal_path: Path, journal: dict[str, Any]) -> None:
    """Restore the old generation with its data. Once the phase is saved, nothing is restored a second time."""
    from tools import ocean_lifecycle as lifecycle

    _rollback_items(journal["items"])
    _restore_state(journal_path.parent, journal)
    if _sha256(workspace / lifecycle.INSTALL_STATE) != journal["old_receipt_sha256"]:
        raise DesktopUpdateError("Recovery konnte die frühere Installationsquittung nicht bestätigen.")
    journal["phase"] = "rolled-back"
    _save_journal(journal_path, journal)


def _candidate_starts(workspace: Path, journal: dict[str, Any]) -> bool:
    """Whether the new host, once launched, is healthy, if need be after one more start.

    It has its own session and outlives a killed update. Its data is then newer than the snapshot, also if it was
    stopped in the meantime or went down with the machine.
    """
    from tools import ocean_lifecycle as lifecycle
    from tools.install_binding import install_binding_matches, runtime_binding_matches

    try:
        install, raw = _read_json_snapshot(workspace / lifecycle.INSTALL_STATE)
        spec = lifecycle._read_json(workspace / lifecycle.RUNTIME_SPEC, missing={})
        if any(item.get("kind") == "skill" for item in journal["items"]):
            from tools.skill_role_receipt import pingpong_revision
            pingpong_revision(install["plan"]["transaction"], workspace)
        receipt = hashlib.sha256(raw).hexdigest()
        if receipt != journal["candidate_receipt_sha256"] or not install_binding_matches(
            install, raw, spec.get("install_binding"), workspace,
        ):
            return False  # killed before the launch, or while the old generation was being restored
        for _attempt in range(100):  # a supervisor launched just now cannot be controlled before it has reported
            if (workspace / lifecycle.RUNTIME_STATE).exists():
                break
            time.sleep(0.1)
        if lifecycle.status_for_workspace(workspace)["runtime"]["health"] != "ok":
            _assert_runtime_stopped(workspace, receipt)
        lifecycle._start_installed_runtime_locked(
            workspace, health_timeout=max(journal.get("health_timeout", 0), lifecycle.DEFAULT_HEALTH_TIMEOUT),
        )
        return runtime_binding_matches(install, raw, lifecycle._read_json(workspace / lifecycle.RUNTIME_STATE), workspace)
    except (RuntimeError, OSError, ValueError, KeyError, TypeError):
        return False


def _rewrite_paths(value: Any, pairs: tuple[tuple[str, str], ...]) -> Any:
    if isinstance(value, dict):
        return {key: _rewrite_paths(item, pairs) for key, item in value.items()}
    if isinstance(value, list):
        return [_rewrite_paths(item, pairs) for item in value]
    if not isinstance(value, str):
        return value
    for old, new in pairs:
        old_norm = os.path.normcase(os.path.normpath(old))
        value_norm = os.path.normcase(os.path.normpath(value))
        if value_norm == old_norm:
            return new
        prefix = old_norm.rstrip("\\/") + os.sep
        if value_norm.startswith(prefix):
            suffix = value[len(old.rstrip("\\/")):]
            return new.rstrip("\\/") + suffix
    return value


def _rewrite_candidate_metadata(candidate_workspace: Path, candidate_profile: Path,
                                workspace: Path, profile: Path, *, mile201: bool = False) -> None:
    pairs = ((str(candidate_workspace), str(workspace)), (str(candidate_profile), str(profile)))
    paths = [candidate_workspace / name for name in _WORKSPACE_FILES]
    if not mile201:
        paths += [candidate_workspace / "state" / "data" / "catalog" / ".MODULES" / "modules.catalog.json"]
        paths += [candidate_profile / name for name in _PROFILE_FILES if name.endswith(".json")]
    for path in paths:
        if not path.is_file():
            if path.name in {"ocean.gui-bridge.json", "ocean-dev.activation-log.json"}:
                continue
            raise DesktopUpdateError(f"Kandidat-Metadaten fehlen: {path.name}")
        value, _raw = _read_json_snapshot(path)
        rewritten = _rewrite_paths(value, pairs)
        if path.name == "ocean.install.json":
            rewritten["workspace"] = str(workspace.resolve(strict=True))
        _write_json_atomic(path, rewritten)


def _same_volume(left: Path, right: Path) -> bool:
    return os.stat(left).st_dev == os.stat(right).st_dev


def _candidate_identity(path: Path) -> dict[str, int]:
    stat = path.lstat()
    return {"device": int(stat.st_dev), "inode": int(stat.st_ino), "mode": int(stat.st_mode)}


def _matches_identity(path: Path, identity: dict[str, int]) -> bool:
    try:  # the device number may change when the machine restarts
        return {**_candidate_identity(path), "device": identity["device"]} == identity
    except OSError:
        return False


def _promotion_paths(workspace: Path, candidate_workspace: Path, profile: Path,
                     candidate_profile: Path, *, mile201: bool,
                     pingpong: bool = False) -> list[tuple[Path, Path | None, str]]:
    """Everything one update replaces, in journal order. A kind without candidate is only moved away.

    The runtime files come last, so a way back removes them first: without them no recovery takes the new host,
    whose files are then partly gone, for one that can be started.
    """
    pairs: list[tuple[Path, Path | None, str]] = [(workspace / "modules", candidate_workspace / "modules", "directory")]
    if not mile201:
        pairs.append((workspace / "skills", candidate_workspace / "skills", "directory"))
        pairs.append((workspace / _CATALOG_REL, candidate_workspace / _CATALOG_REL, "file"))
    if mile201 and pingpong:
        pairs.append((workspace / "skills/pingpong", candidate_workspace / "skills/pingpong", "skill"))
    for name in _WORKSPACE_FILES:
        pairs.append((workspace / name, candidate_workspace / name, "file"))
    if not mile201:
        for name in _PROFILE_FILES:
            pairs.append((profile / name, candidate_profile / name, "file"))
    if mile201:
        # A venv cannot be moved into place: the new one is built at its final path before the start.
        pairs.append((workspace / "pyenv", None, "environment"))
    for name in _RUNTIME_FILES:
        pairs.append((workspace / name, None, "backup-only"))
    return pairs


def _promotion_items(workspace: Path, candidate_workspace: Path,
                     profile: Path, candidate_profile: Path, backup: Path, *,
                     mile201: bool = False, skill_before: dict | None = None,
                     skill_after: dict | None = None) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    pairs = _promotion_paths(workspace, candidate_workspace, profile, candidate_profile, mile201=mile201,
                             pingpong=bool(skill_before or skill_after))
    for index, (active, staged, kind) in enumerate(pairs):
        if kind == "skill":
            _check_skill(active, skill_before)
            _check_skill(staged, skill_after)
            if skill_after is None:
                staged = None
        if staged is not None and (not staged.exists() or staged.is_symlink()):
            if active.name in {"ocean.gui-bridge.json", "ocean-dev.activation-log.json", "skills"} and not staged.exists():
                kind, staged = "remove", None
            else:
                raise DesktopUpdateError(f"Update-Kandidat fehlt oder ist umgeleitet: {staged}")
        if active.is_symlink():
            raise DesktopUpdateError(f"Aktiver Update-Pfad ist umgeleitet: {active}")
        if kind in {"directory", "environment", "skill"} and active.exists() and not active.is_dir():
            raise DesktopUpdateError(f"Aktiver Modulpfad ist kein Verzeichnis: {active}")
        if kind not in {"directory", "environment", "skill"} and active.exists() and not active.is_file():
            raise DesktopUpdateError(f"Aktive Metadaten sind keine Datei: {active}")
        items.append({
            "active": str(active),
            "candidate": str(staged) if staged is not None else None,
            "backup": str(backup / f"item-{index}"),
            "kind": kind,
            "old_exists": active.exists(),
            "candidate_identity": _candidate_identity(staged) if staged is not None else None,
        })
        if kind == "skill":
            items[-1].update(skill_before=skill_before, skill_after=skill_after)
    return items


def _check_skill(path: Path, hashes: dict | None) -> None:
    from tools.skill_role_receipt import verify_pingpong_tree
    try:
        verify_pingpong_tree(path, hashes)
    except (OSError, ValueError, TypeError) as exc:
        raise DesktopUpdateError(f"Unerwarteter Inhalt für skill:pingpong: {path}") from exc


def _save_journal(path: Path, journal: dict[str, Any]) -> None:
    _write_json_atomic(path, journal)


def _move_forward(items: list[dict[str, Any]], journal: dict[str, Any], journal_path: Path) -> None:
    for index, item in enumerate(items):
        active = Path(item["active"])
        backup = Path(item["backup"])
        candidate = Path(item["candidate"]) if item.get("candidate") else None
        backup.parent.mkdir(parents=True, exist_ok=True)
        journal["current_item"] = index
        journal["phase"] = "moving"
        _save_journal(journal_path, journal)
        if item["kind"] == "skill":
            _check_skill(active, item["skill_before"])
        if item["old_exists"]:
            _when_free(os.replace, active, backup)
        journal["items"][index]["old_moved"] = bool(item["old_exists"])
        _save_journal(journal_path, journal)
        if candidate is not None:
            active.parent.mkdir(parents=True, exist_ok=True)
            if item["kind"] == "skill":
                _check_skill(active, None)
                _check_skill(candidate, item["skill_after"])
            _when_free(os.replace, candidate, active)
        journal["items"][index]["candidate_moved"] = candidate is not None
        _save_journal(journal_path, journal)
    journal["phase"] = "promoted"
    _save_journal(journal_path, journal)


def _rollback_items(items: list[dict[str, Any]]) -> None:
    errors = []
    for item in reversed(items):
        active = Path(item["active"])
        backup = Path(item["backup"])
        candidate = Path(item["candidate"]) if item.get("candidate") else None
        try:
            if item.get("kind") == "skill":
                if os.path.lexists(backup):
                    _check_skill(backup, item["skill_before"])
                if backup.exists() or not item["old_exists"]:
                    _check_skill(active, item["skill_after"] if os.path.lexists(active) else None)
                    if candidate and active.exists():
                        _check_skill(candidate, None)
                else:
                    _check_skill(active, item["skill_before"])
            if active.exists() and (backup.exists() or not item["old_exists"]):
                if candidate is not None and not _matches_identity(active, item["candidate_identity"]):
                    raise DesktopUpdateError(f"Rollback-Ziel änderte sich unerwartet: {active}")
                if candidate is not None and active.is_dir():
                    candidate.parent.mkdir(parents=True, exist_ok=True)
                    _when_free(os.replace, active, candidate)  # holds read-only git files; the stage cleanup removes them
                elif active.is_dir():
                    shutil.rmtree(active)
                else:
                    active.unlink()
            if backup.exists():
                active.parent.mkdir(parents=True, exist_ok=True)
                _when_free(os.replace, backup, active)
        except (OSError, DesktopUpdateError) as exc:
            errors.append(str(exc))
    if errors:
        raise DesktopUpdateError("Rollback unvollständig; Backup und Journal bleiben erhalten: " + "; ".join(errors))


def _cleanup_owned(path: Path, owner_root: Path) -> None:
    from tools.fetch_place import force_rmtree

    if not path.exists():
        return
    if path.is_symlink() or path.parent.resolve(strict=True) != owner_root.resolve(strict=True):
        raise DesktopUpdateError(f"Update-Aufräumpfad liegt außerhalb seines Eigentümers: {path}")
    if path.is_dir():
        _safe_tree(path)
        force_rmtree(path)  # a module checkout holds read-only git files
    else:
        path.unlink()


def promote_staged_generation(
    *,
    workspace: Path,
    candidate_workspace: Path,
    profile: Path,
    candidate_profile: Path,
    expected_previous_receipt_sha256: str,
    start_previous_after_rollback: Callable[[], dict[str, Any]],
    health_timeout: float,
    parent_closed: Callable[[], bool] = lambda: False,
    mile201: bool = False,
    before_start: Callable[[], Any] = lambda: None,
) -> dict[str, Any]:
    """Promote a composed candidate and restore the old exact generation on failure.

    The candidate must already have passed resolve/fetch/place, pinned-GUI
    validation, and composition completeness checks. No runtime is started in
    the staging workspace. A live candidate is started only after the active
    generation switch, while the lifecycle start lock remains held.
    ``before_start`` runs between switch and start; its failure rolls back too.
    """
    from tools import ocean_lifecycle as lifecycle
    from tools.install_binding import binding_for_runtime

    workspace = workspace.resolve(strict=True)
    candidate_workspace = candidate_workspace.resolve(strict=True)
    profile.parent.mkdir(parents=True, exist_ok=True)
    profile = profile.resolve(strict=False)
    candidate_profile = candidate_profile.resolve(strict=True)
    if not _same_volume(workspace.parent, candidate_workspace.parent):
        raise DesktopUpdateError("Kandidat und Workspace liegen nicht auf demselben Volume.")
    if (workspace / "state").exists() and not _same_volume(workspace / "state", candidate_workspace.parent):
        raise DesktopUpdateError("Die Daten in 'state' liegen auf einem anderen Volume als der Workspace.")
    if candidate_workspace.parent == workspace.parent and not candidate_workspace.name.startswith(".ocean-update-"):
        raise DesktopUpdateError("Kandidat liegt nicht in einem eigenen mile201-Update-Stagingordner.")
    if candidate_workspace.is_relative_to(workspace) or workspace.is_relative_to(candidate_workspace):
        raise DesktopUpdateError("Kandidat und aktiver Workspace dürfen einander nicht enthalten.")
    stage_root = candidate_workspace.parent
    expected_profile = workspace / MILE201_PROFILE if mile201 else workspace.with_name(workspace.name + "-desktop")
    if (
        stage_root.parent != workspace.parent
        or not stage_root.name.startswith(".ocean-update-")
        or candidate_profile.parent != stage_root
        or profile != expected_profile
        or profile.is_symlink()
    ):
        raise DesktopUpdateError("Update-Staging- oder Profilpfad stimmt nicht mit dem Desktop-Vertrag überein.")
    if _sha256(workspace / lifecycle.INSTALL_STATE) != expected_previous_receipt_sha256:
        raise DesktopUpdateError("Der aktive Installationsstand änderte sich während der Paketprüfung.")

    old_install, old_receipt_bytes = _read_json_snapshot(workspace / lifecycle.INSTALL_STATE)
    if binding_for_runtime(old_install, old_receipt_bytes, workspace) is None:
        raise DesktopUpdateError("Die vorhandene Installation ist nicht an diesen Host und Workspace gebunden.")
    old_runtime = lifecycle._read_json(workspace / lifecycle.RUNTIME_STATE, missing={})
    if old_runtime and old_runtime.get("status") != "stopped":
        raise DesktopUpdateError("Ein vorhandener Runtime-Owner ist aktiv oder nicht nachweislich gestoppt.")
    if old_runtime and lifecycle._runtime_endpoint_open(old_runtime):
        raise DesktopUpdateError("Der gespeicherte Runtime-Endpunkt ist noch aktiv; Update abgebrochen.")

    candidate_install_path = candidate_workspace / lifecycle.INSTALL_STATE
    candidate_install, _candidate_bytes = _read_json_snapshot(candidate_install_path)
    readiness = (candidate_install.get("plan") or {}).get("readiness") or {}
    if readiness.get("full_composition") is not True or readiness.get("required_components_missing"):
        raise DesktopUpdateError("Die neue Paketkomposition ist nicht vollständig.")
    if not mile201 and candidate_install.get("desktop_package", {}).get("schema") != "ellmos.ocean-desktop-package.v1":
        raise DesktopUpdateError("Dem Paketkandidaten fehlt die geprüfte Ressourcenidentität.")

    _rewrite_candidate_metadata(candidate_workspace, candidate_profile, workspace, profile, mile201=mile201)
    candidate_install, candidate_bytes = _read_json_snapshot(candidate_install_path)
    if binding_for_runtime(candidate_install, candidate_bytes, workspace) is None:
        raise DesktopUpdateError("Die neue Installationsquittung lässt sich nicht an den Zielworkspace binden.")

    backup = profile / f".update-backup-{uuid.uuid4().hex[:8]}"
    journal_path = profile / JOURNAL_NAME
    if journal_path.exists():
        raise DesktopUpdateError("Eine frühere Desktop-Update-Transaktion muss zuerst wiederhergestellt werden.")
    _safe_tree(candidate_workspace / "modules")
    _safe_tree(candidate_workspace / "skills") if (candidate_workspace / "skills").exists() else None
    journal: dict[str, Any] | None = None
    try:
        with lifecycle._start_lock(workspace):
            if parent_closed():
                raise DesktopUpdateError("Die Desktop-App wurde vor der Generationserneuerung geschlossen.")
            if _sha256(workspace / lifecycle.INSTALL_STATE) != expected_previous_receipt_sha256:
                raise DesktopUpdateError("Die vorhandene Installation änderte sich vor der Aktivierung.")
            _assert_runtime_stopped(workspace, expected_previous_receipt_sha256)
            live = lifecycle._read_json(workspace / lifecycle.RUNTIME_STATE, missing={})
            if live and live.get("status") != "stopped":
                raise DesktopUpdateError("Eine fremde Runtime wurde vor der Aktivierung gestartet.")
            if live and lifecycle._runtime_endpoint_open(live):
                raise DesktopUpdateError("Der gespeicherte Runtime-Endpunkt wurde vor der Aktivierung aktiv.")
            old_launch = old_install.get("runtime_launch")
            if isinstance(old_launch, dict):
                old_host, old_port = old_launch.get("host"), old_launch.get("port")
                if (
                    old_host in {"127.0.0.1", "localhost"}
                    and isinstance(old_port, int)
                    and lifecycle._tcp_endpoint_open(old_host, old_port)
                ):
                    raise DesktopUpdateError("Ein Runtime-Endpunkt wurde vor der Aktivierung belegt.")
            _safe_tree(workspace / "modules")
            if (workspace / "skills").exists():
                _safe_tree(workspace / "skills")
            state_was_present = (workspace / "state").exists()
            state_before = _tree_sha256(workspace / "state")
            backup.mkdir(parents=True)
            try:
                _copy_state_snapshot(workspace / "state", backup / "state-snapshot")
                from tools.skill_role_receipt import pingpong_hashes
                items = _promotion_items(
                    workspace, candidate_workspace, profile, candidate_profile, backup, mile201=mile201,
                    skill_before=pingpong_hashes(old_install) if mile201 else None,
                    skill_after=pingpong_hashes(candidate_install) if mile201 else None,
                )
            except BaseException:
                _cleanup_owned(backup, profile)
                raise
            journal = {
                "schema": JOURNAL_SCHEMA,
                "phase": "prepared",
                "workspace": str(workspace),
                "candidate_root": str(stage_root),
                "backup_root": str(backup),
                "old_receipt_sha256": expected_previous_receipt_sha256,
                "candidate_receipt_sha256": _sha256(candidate_install_path),
                "old_runtime_launch": old_install.get("runtime_launch") or {},
                "candidate_runtime_launch": candidate_install.get("runtime_launch") or {},
                "state_snapshot": str(backup / "state-snapshot"),
                "state_was_present": state_was_present,
                "state_before_sha256": state_before,
                "health_timeout": health_timeout,
                "items": items,
            }
            _save_journal(journal_path, journal)
            try:
                _move_forward(items, journal, journal_path)
                if parent_closed():
                    raise DesktopUpdateError("Die Desktop-App wurde während der Generationserneuerung geschlossen.")
            except BaseException as promote_error:
                _assert_runtime_stopped(
                    workspace, {journal["old_receipt_sha256"], journal["candidate_receipt_sha256"]},
                    known_launches=(journal["old_runtime_launch"], journal["candidate_runtime_launch"]),
                )
                _take_back(workspace, journal_path, journal)
                if parent_closed():
                    _settle(journal_path, backup, stage_root)
                    return {"closed": True, "reused": False}
                previous = start_previous_after_rollback()
                previous["update_rolled_back"] = True
                previous["update_error"] = str(promote_error)
                _settle(journal_path, backup, stage_root)
                return previous
            journal["phase"] = "starting"
            _save_journal(journal_path, journal)
            try:
                before_start()
                started = lifecycle._start_installed_runtime_locked(workspace, health_timeout=health_timeout)
                if mile201 and (skill_target := next((item for item in items if item["kind"] == "skill"), None)):
                    _check_skill(workspace / "skills/pingpong", skill_target["skill_after"])
                if started.get("reused") is not False:
                    raise DesktopUpdateError("Die Desktop-App hat keine eigene neue Runtime-Instanz erhalten.")
            except BaseException as start_error:
                _assert_runtime_stopped(workspace, journal["candidate_receipt_sha256"])
                _take_back(workspace, journal_path, journal)
                if parent_closed():
                    _settle(journal_path, backup, stage_root)
                    return {"closed": True, "reused": False}
                try:
                    previous = start_previous_after_rollback()
                except BaseException as old_error:
                    raise DesktopUpdateError(
                        f"Neuer Start fehlgeschlagen ({start_error}); alter Stand wurde restauriert, "
                        f"aber seine Startprüfung schlug fehl ({old_error})."
                    ) from old_error
                previous["update_rolled_back"] = True
                previous["update_error"] = str(start_error)
                _settle(journal_path, backup, stage_root)
                return previous
            journal["phase"] = "committed"
            try:
                _save_journal(journal_path, journal)
            except OSError:
                pass  # a full disk or a locked file: the new host runs, and a later recovery finds it healthy
            _complete(journal_path, journal, backup, stage_root)
            return started
    except BaseException:
        if journal is not None and journal.get("phase") not in {"committed", "rolled-back", "archived"}:
            # Preserve the journal and backups for the next guardian's recovery.
            raise
        raise


def recover_interrupted_update(workspace: Path, *, mile201: bool = False) -> bool:
    """Complete an interrupted update whose new host works, take back any other, before normal startup."""
    from tools import ocean_lifecycle as lifecycle

    workspace = workspace.resolve(strict=True)
    profile = workspace / MILE201_PROFILE if mile201 else workspace.with_name(workspace.name + "-desktop")
    journal_path = profile / JOURNAL_NAME
    if not journal_path.exists():
        return False
    if journal_path.is_symlink():
        raise DesktopUpdateError("Update-Journal ist umgeleitet.")
    journal, _raw = _read_json_snapshot(journal_path)
    if journal.get("schema") != JOURNAL_SCHEMA or journal.get("workspace") != str(workspace):
        raise DesktopUpdateError("Vorhandenes Update-Journal ist nicht diesem Workspace zugeordnet.")
    backup = Path(str(journal.get("backup_root", "")))
    phase = journal.get("phase")
    if phase in {"committed-retaining", "archived"}:
        retained = Path(str(journal.get("retained_generation_path", "")))
        original_backup = profile / str(journal.get("original_backup_name", ""))
        if retained.parent != profile / _GENERATION_HISTORY or backup not in {original_backup, retained}:
            raise DesktopUpdateError("Update-Journal verweist auf ein ungültiges Vorversionsarchiv.")
        if backup.is_symlink() or retained.is_symlink():
            raise DesktopUpdateError("Update-Backup ist umgeleitet.")
    elif backup.parent != profile or not backup.name.startswith(".update-backup-") or backup.is_symlink():
        raise DesktopUpdateError("Update-Journal verweist auf ein ungültiges Backupziel.")
    items = journal.get("items")
    if not isinstance(items, list):
        raise DesktopUpdateError("Update-Journal enthält keine gültige Dateiliste.")
    with lifecycle._start_lock(workspace):
        if mile201 and (not journal_path.exists() or journal_path.read_bytes() != _raw):
            raise DesktopUpdateError("Ein anderes Update hat diesen Workspace gerade verändert; bitte erneut aufrufen.")
        candidate_root = Path(str(journal.get("candidate_root", "")))
        if candidate_root.parent != workspace.parent or not candidate_root.name.startswith(".ocean-update-"):
            raise DesktopUpdateError("Update-Journal verweist auf ein ungültiges Stagingziel.")
        # The archive is made once the new host is healthy: without a backup only the journal is out of date.
        if phase == "starting" and (not backup.exists() or _candidate_starts(workspace, journal)):
            phase = journal["phase"] = "committed"
            _save_journal(journal_path, journal)
        if phase in {"committed", "rolled-back", "committed-retaining", "archived"}:
            receipt = journal.get("old_receipt_sha256" if phase == "rolled-back" else "candidate_receipt_sha256")
            if _sha256(workspace / lifecycle.INSTALL_STATE) != receipt:
                raise DesktopUpdateError("Der abgeschlossene Update-Stand stimmt nicht mit seinem Journal überein.")
            _assert_runtime_stopped(workspace, receipt)  # stops a host of exactly this receipt, refuses any other
            if phase == "rolled-back":
                _settle(journal_path, backup, candidate_root)
                print("Ein unterbrochenes Update wurde zurückgenommen.", file=sys.stderr)
            else:
                _complete(journal_path, journal, backup, candidate_root)
                print("Ein unterbrochenes Update wurde abgeschlossen.", file=sys.stderr)
            return True
        expected = _promotion_paths(
            workspace, candidate_root / "workspace", profile, candidate_root / "profile", mile201=mile201,
            pingpong=any(item.get("kind") == "skill" for item in items),
        )
        if len(items) != len(expected):
            raise DesktopUpdateError("Update-Journal hat eine unerwartete Anzahl an Zielen.")
        for index, (item, (active_expected, candidate_expected, _kind)) in enumerate(zip(items, expected, strict=True)):
            if item.get("active") != str(active_expected) or item.get("backup") != str(backup / f"item-{index}"):
                raise DesktopUpdateError("Update-Journal enthält einen fremden aktiven oder Backup-Pfad.")
            if _kind == "skill" and (item.get("kind") != "skill" or not (item.get("skill_before") or item.get("skill_after"))
                                     or bool(item.get("candidate")) != bool(item.get("skill_after"))
                                     or bool(item.get("old_exists")) != bool(item.get("skill_before"))):
                raise DesktopUpdateError("Ungültiges Update-Journal für skill:pingpong.")
            candidate_value = item.get("candidate")
            allowed_candidates = {None, str(candidate_expected)} if candidate_expected is not None else {None}
            if candidate_value not in allowed_candidates:
                raise DesktopUpdateError("Update-Journal enthält einen fremden Kandidatenpfad.")
        if journal.get("state_snapshot") != str(backup / "state-snapshot"):
            raise DesktopUpdateError("Update-Journal enthält einen fremden state-Snapshotpfad.")
        _assert_runtime_stopped(
            workspace, {journal["candidate_receipt_sha256"], journal["old_receipt_sha256"]},
            known_launches=(journal.get("old_runtime_launch") or {}, journal.get("candidate_runtime_launch") or {}),
        )
        _take_back(workspace, journal_path, journal)
        _settle(journal_path, backup, candidate_root)
        print("Ein unterbrochenes Update wurde zurückgenommen.", file=sys.stderr)
    return True
