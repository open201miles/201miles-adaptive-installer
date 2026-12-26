"""Safe single-module install/remove operations for the Ocean CLI.

Resolve, pin verification, and Fetch/Place are delegated to the existing
Open Ocean transaction helpers. This module owns only the per-module receipt,
workspace lock gate, and atomic promotion/removal boundary.
"""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import uuid
import contextlib
from unittest import mock
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tools.bach_catalog_handoff import UNPINNED_CATALOG_WARNING, CatalogHandoffError, parse_catalog, read_catalog_bytes
from tools.fetch_place import (
    FetchError,
    _run_git_workspace_proof,
    _safe_catalog_id,
    checkout_failure_message,
    force_rmtree,
    plan_and_fetch,
    preserves_checkout,
    resolve_pin_for_module,
    verify_fetched_workspace_module,
)
from tools.ocean_lifecycle import INSTALL_STATE, RUNTIME_SPEC, RUNTIME_STATE, START_LOCK, LifecycleError, _start_lock
from tools.ocean_pyenv import workspace_python
from tools.resolve_bundles import (
    ResolvedComponent,
    load_component_bindings,
    load_system_manifest,
    resolve_module,
)
from tools.source_pins import verify_source_pins


CLI_SCHEMA = "ellmos.open-ocean.module-command.v1"
LIST_SCHEMA = "ellmos.open-ocean.module-list.v1"
RECEIPT_SCHEMA = "ellmos.open-ocean.module-install-receipt.v1"
RECEIPT_DIRNAME = ".ocean-module-receipts"
PENDING_EXIT_CODE = 9
COMMIT_MISMATCH_EXIT_CODE = 10
_REPARSE_FLAG = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


class ModuleCommandError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        exit_code: int,
        result: str = "failed",
        quarantine_path: Path | None = None,
    ) -> None:
        super().__init__(message)
        self.exit_code = exit_code
        self.result = result
        self.quarantine_path = quarantine_path


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _canonical_hash(value: dict[str, Any]) -> str:
    unsigned = dict(value)
    unsigned.pop("content_hash", None)
    payload = json.dumps(unsigned, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _report(
    module_id: str,
    action: str,
    target: Path | None,
    receipt_path: Path | None,
    *,
    pin: str | None = None,
    repository: str | None = None,
    result: str = "failed",
    changes: list[dict[str, str]] | None = None,
    env_required: bool | None = None,
    message: str | None = None,
    foreign_content: bool = False,
    quarantine_path: Path | None = None,
) -> dict[str, Any]:
    return {
        "schema": CLI_SCHEMA,
        "module": {"id": module_id},
        "pin": {"kind": "git-commit", "value": pin} if pin else None,
        "source": {"repository": repository, "pin": pin} if repository and pin else None,
        "target": str(target) if target is not None else None,
        "action": action,
        "result": result,
        "receipt_path": str(receipt_path) if receipt_path is not None else None,
        "env_required": env_required,
        "env_hint": "ocean env --apply" if env_required else None,
        "changes": changes or [],
        "foreign_content": foreign_content,
        "message": message,
        "quarantine_path": str(quarantine_path) if quarantine_path is not None else None,
    }


def _receipt_payload(
    module_id: str,
    pin: str,
    repository: str,
    target_relative: str,
    identity: tuple[int, int],
    tree_sha256: str,
    git_meta_sha256: str,
    *,
    result: str = "installed",
    created_at: str | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "schema": RECEIPT_SCHEMA,
        "module_id": module_id,
        "pin": {"kind": "git-commit", "value": pin},
        "repository": repository,
        "target": target_relative,
        "placement_identity": {"device": identity[0], "inode": identity[1]},
        "tree_sha256": tree_sha256,
        "git_meta_sha256": git_meta_sha256,
        "action": "install",
        "result": result,
        "created_at": created_at or _now(),
    }
    payload["content_hash"] = _canonical_hash(payload)
    return payload


def _unredirected_directory(path: Path, *, allow_missing: bool = False) -> tuple[int, int] | None:
    try:
        info = path.lstat()
    except FileNotFoundError:
        if allow_missing:
            return None
        raise ModuleCommandError(f"Verzeichnis fehlt: {path}", exit_code=7)
    except OSError as exc:
        raise ModuleCommandError(f"Pfad kann nicht sicher geprüft werden: {path}: {exc}", exit_code=7) from exc
    if (
        not stat.S_ISDIR(info.st_mode)
        or path.is_symlink()
        or getattr(info, "st_file_attributes", 0) & _REPARSE_FLAG
    ):
        raise ModuleCommandError(f"Symlink oder Reparse-Point am Workspace-Pfad: {path}", exit_code=7)
    return info.st_dev, info.st_ino


def _resolve_workspace_once(argument: Path) -> Path:
    try:
        return Path(argument).resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ModuleCommandError(f"Workspace-Pfad kann nicht aufgelöst werden: {exc}", exit_code=7) from exc


def _assert_resolved_workspace(workspace: Path) -> None:
    """Check the canonical workspace and its parents without resolving it again."""
    if not workspace.is_absolute() or Path(os.path.abspath(workspace)) != workspace:
        raise ModuleCommandError("Workspace-Pfad ist nicht kanonisch aufgelöst.", exit_code=7)
    chain = list(reversed((workspace, *workspace.parents)))
    for item in chain:
        _unredirected_directory(item)


def _assert_tree_has_no_reparse_points(root: Path) -> None:
    _unredirected_directory(root)
    for current, directories, filenames in os.walk(root, followlinks=False):
        base = Path(current)
        for name in [*directories, *filenames]:
            path = base / name
            try:
                info = path.lstat()
            except OSError as exc:
                raise ModuleCommandError(f"Modulbaum kann nicht sicher gelesen werden: {path}: {exc}", exit_code=7) from exc
            expected_kind = stat.S_ISDIR(info.st_mode) if name in directories else stat.S_ISREG(info.st_mode)
            if (
                not expected_kind
                or path.is_symlink()
                or getattr(info, "st_file_attributes", 0) & _REPARSE_FLAG
            ):
                raise ModuleCommandError(f"Symlink oder Reparse-Point im Modulbaum: {path}", exit_code=7)


def _tree_sha256(root: Path) -> str:
    """Hash the complete checked-out tree, excluding mutable Git metadata."""
    digest = hashlib.sha256()
    for current, directories, filenames in os.walk(root, followlinks=False):
        base = Path(current)
        if base == root:
            directories[:] = [name for name in directories if name != ".git"]
        directories.sort()
        filenames.sort()
        for name in directories:
            relative = (base / name).relative_to(root).as_posix()
            digest.update(b"D\0" + relative.encode("utf-8") + b"\0")
        for name in filenames:
            path = base / name
            relative = path.relative_to(root).as_posix()
            before = path.lstat()
            data = path.read_bytes()
            after = path.lstat()
            if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
                after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns
            ) or len(data) != after.st_size:
                raise ModuleCommandError(f"Datei änderte sich während der Prüfung: {path}", exit_code=7)
            digest.update(b"F\0" + relative.encode("utf-8") + b"\0" + data + b"\0")
    return digest.hexdigest()


def _git_meta_sha256(repository_root: Path) -> str:
    """Hash stable local Git metadata by relative path and file content."""
    git_dir = repository_root / ".git"
    # FETCH_HEAD/ORIG_HEAD stay in the hash: after a later fetch or reset they can hold
    # the only pointer to local work, so any change to them must block deletion.
    excluded_files = {"index"}
    excluded_dirs = {"objects", "logs"}
    digest = hashlib.sha256()
    try:
        for current, directories, filenames in os.walk(git_dir, followlinks=False):
            base = Path(current)
            directories[:] = sorted(
                name for name in directories
                if name not in excluded_dirs and not name.endswith(".lock")
            )
            for name in sorted(filenames):
                if name in excluded_files or name.endswith(".lock"):
                    continue
                path = base / name
                before = path.lstat()
                if (not stat.S_ISREG(before.st_mode) or path.is_symlink()
                        or getattr(before, "st_file_attributes", 0) & _REPARSE_FLAG):
                    raise OSError(f"Git-Metadatendatei ist kein regulärer lokaler Inhalt: {path}")
                data = path.read_bytes()
                after = path.lstat()
                if ((before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns)
                        != (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns)
                        or len(data) != after.st_size):
                    raise OSError(f"Git-Metadatendatei änderte sich während der Prüfung: {path}")
                relative = path.relative_to(git_dir).as_posix()
                digest.update(relative.encode("utf-8") + b"\0" + data + b"\0")
    except OSError as exc:
        raise ModuleCommandError(
            f"Lokale Git-Daten können nicht sicher geprüft werden: {exc}",
            exit_code=5,
            result="preserved",
        ) from exc
    return digest.hexdigest()


def _write_receipt(path: Path, value: dict[str, Any], *, before_mutation=None) -> None:
    check = before_mutation or (lambda: None)
    parent = path.parent
    check()
    parent.mkdir(parents=True, exist_ok=True)
    _unredirected_directory(parent)
    temporary = parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
    encoded = (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        check()
        with temporary.open("xb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        check()
        os.replace(temporary, path)
    except (ModuleCommandError, OSError):
        try:
            check()
            temporary.unlink()
        except (ModuleCommandError, OSError):
            pass
        raise


def _read_receipt(path: Path, module_id: str, target_relative: str) -> dict[str, Any] | None:
    try:
        info = path.lstat()
        if (
            not stat.S_ISREG(info.st_mode)
            or path.is_symlink()
            or getattr(info, "st_file_attributes", 0) & _REPARSE_FLAG
        ):
            return None
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return None
    if (
        not isinstance(value, dict)
        or value.get("schema") != RECEIPT_SCHEMA
        or value.get("module_id") != module_id
        or value.get("target") != target_relative
        or value.get("result") not in ("installed", "removing", "removed")
        or value.get("content_hash") != _canonical_hash(value)
        or not isinstance(value.get("pin"), dict)
        or value["pin"].get("kind") != "git-commit"
        or not isinstance(value["pin"].get("value"), str)
        or len(value["pin"]["value"]) != 40
        or any(char not in "0123456789abcdef" for char in value["pin"]["value"])
        or not isinstance(value.get("repository"), str)
        or not isinstance(value.get("placement_identity"), dict)
        or not isinstance(value.get("tree_sha256"), str)
    ):
        return None
    identity = value["placement_identity"]
    if not isinstance(identity.get("device"), int) or not isinstance(identity.get("inode"), int):
        return None
    if len(value["tree_sha256"]) != 64 or any(char not in "0123456789abcdef" for char in value["tree_sha256"]):
        return None
    meta_hash = value.get("git_meta_sha256")
    if meta_hash is not None and (
        not isinstance(meta_hash, str)
        or len(meta_hash) != 64
        or any(char not in "0123456789abcdef" for char in meta_hash)
    ):
        return None
    if value.get("result") == "removing" and not isinstance(value.get("quarantine_path"), str):
        return None
    return value


def _assert_no_local_git_state(repository_root: Path, pinned_sha: str) -> None:
    """Reject Git state that a fresh commit checkout cannot contain."""
    status = _run_git_workspace_proof(
        ["--no-optional-locks", "status", "--porcelain=v1", "--untracked-files=all"], cwd=repository_root,
    )
    stash = _run_git_workspace_proof(["rev-parse", "--verify", "--quiet", "refs/stash"], cwd=repository_root)
    refs = _run_git_workspace_proof(["for-each-ref", "--format=%(refname)"], cwd=repository_root)
    worktrees = _run_git_workspace_proof(["worktree", "list", "--porcelain"], cwd=repository_root)
    extra_commits = _run_git_workspace_proof(
        ["rev-list", "--all", "--reflog", "--not", pinned_sha], cwd=repository_root,
    )
    if (
        any(result.returncode != 0 for result in (status, refs, worktrees, extra_commits))
        or stash.returncode not in {0, 1}
    ):
        raise ModuleCommandError("Lokaler Git-Zustand kann nicht sicher geprüft werden.",
                                 exit_code=5, result="preserved")
    worktree_roots = [line[9:] for line in worktrees.stdout.splitlines() if line.startswith("worktree ")]
    try:
        expected_root = os.path.normcase(str(repository_root.resolve(strict=True)))
        one_expected_worktree = (
            len(worktree_roots) == 1
            and os.path.normcase(str(Path(worktree_roots[0]).resolve(strict=True))) == expected_root
        )
    except (OSError, RuntimeError):
        one_expected_worktree = False
    if (
        status.stdout.strip() or stash.returncode == 0 or refs.stdout.strip()
        or extra_commits.stdout.strip() or not one_expected_worktree
    ):
        raise ModuleCommandError(
            "Lokale Git-Daten (Stash, zusätzliche Refs, weiterer Arbeitsbaum oder Änderungen) bleiben erhalten.",
            exit_code=5,
            result="preserved",
        )


def _validate_owned_placement(
    *,
    target: Path,
    workspace: Path,
    module_id: str,
    receipt: dict[str, Any],
) -> tuple[int, int]:
    identity = _unredirected_directory(target)
    expected_identity = receipt["placement_identity"]
    if identity != (expected_identity["device"], expected_identity["inode"]):
        raise ModuleCommandError("Zielverzeichnis ist nicht mehr das vom Receipt platzierte Modul.", exit_code=5,
                                 result="preserved")
    _assert_tree_has_no_reparse_points(target)
    if _tree_sha256(target) != receipt["tree_sha256"]:
        raise ModuleCommandError("Modulinhalt weicht vom Receipt ab; fremde Änderungen bleiben erhalten.",
                                 exit_code=5, result="preserved")
    try:
        verify_fetched_workspace_module(
            target,
            workspace,
            module_id,
            receipt["repository"],
            receipt["pin"]["value"],
        )
    except FetchError as exc:
        raise ModuleCommandError(f"Modul-Pin oder Repository stimmt nicht mit dem Receipt überein: {exc}",
                                 exit_code=5, result="preserved") from exc
    expected_meta_hash = receipt.get("git_meta_sha256")
    if expected_meta_hash is None:
        raise ModuleCommandError(
            "Altinstallation ohne Git-Metadaten-Hash bleibt erhalten. Fundort: "
            f"{target / '.git'}",
            exit_code=5,
            result="preserved",
        )
    if _git_meta_sha256(target) != expected_meta_hash:
        raise ModuleCommandError(
            f"Lokale Git-Daten weichen vom Installations-Receipt ab. Fundort: {target / '.git'}",
            exit_code=5,
            result="preserved",
        )
    _assert_no_local_git_state(target, receipt["pin"]["value"])
    return identity


def _workspace_locks(workspace: Path) -> list[Path]:
    try:
        entries = list(workspace.iterdir())
    except OSError as exc:
        raise ModuleCommandError(
            f"Workspace-Locks können nicht gelesen werden: {exc}", exit_code=6, result="blocked",
        ) from exc
    return sorted(
        (
            path for path in entries
            if path.name.casefold() != START_LOCK.casefold()
            and path.name.casefold().startswith("lock")
            and path.suffix.casefold() == ".txt"
        ),
        key=lambda item: item.name.casefold(),
    )


@contextlib.contextmanager
def _module_write_lock(workspace: Path):
    lock_context = _start_lock(workspace)
    try:
        lock_context.__enter__()
    except LifecycleError as exc:
        raise ModuleCommandError(f"Workspace ist durch einen laufenden up/start belegt: {exc}",
                                 exit_code=6, result="blocked") from exc
    except OSError as exc:
        raise ModuleCommandError(f"Workspace-Start-Lock-Status ist unbestimmt: {exc}",
                                 exit_code=6, result="blocked") from exc
    try:
        yield
    except BaseException as exc:
        lock_context.__exit__(type(exc), exc, exc.__traceback__)
        raise
    else:
        lock_context.__exit__(None, None, None)


def _check_workspace_locks(workspace: Path) -> None:
    locks = _workspace_locks(workspace)
    if locks:
        names = ", ".join(path.name for path in locks)
        raise ModuleCommandError(
            f"Workspace-Lock aktiv oder Status unbestimmt ({names}); Modulaktion abgebrochen.",
            exit_code=6,
            result="blocked",
        )


def _check_start_lock_readonly(workspace: Path) -> None:
    """Probe the lifecycle lock without creating or changing its lock file."""
    _assert_start_lock_path(workspace)
    lock_path = workspace / START_LOCK
    try:
        handle = lock_path.open("r+b")
    except FileNotFoundError:
        return
    except OSError as exc:
        raise ModuleCommandError(f"Workspace-Start-Lock-Status ist unbestimmt: {exc}",
                                 exit_code=6, result="blocked") from exc
    locked = False
    try:
        handle.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            locked = True
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            locked = False
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            locked = True
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            locked = False
    except OSError as exc:
        raise ModuleCommandError("Workspace ist durch einen laufenden up/start belegt oder der Lock-Status ist unbestimmt.",
                                 exit_code=6, result="blocked") from exc
    finally:
        if locked:
            try:
                if os.name == "nt":
                    import msvcrt

                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
                else:
                    import fcntl

                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        handle.close()


def _assert_start_lock_path(workspace: Path) -> None:
    """Reject redirected or non-file lifecycle lock paths before opening them."""
    lock_path = workspace / START_LOCK
    try:
        info = lock_path.lstat()
    except FileNotFoundError:
        return
    except OSError as exc:
        raise ModuleCommandError(
            f"Workspace-Start-Lock-Pfad kann nicht geprüft werden: {exc}", exit_code=6, result="blocked",
        ) from exc
    if (
        not stat.S_ISREG(info.st_mode)
        or lock_path.is_symlink()
        or getattr(info, "st_file_attributes", 0) & _REPARSE_FLAG
    ):
        raise ModuleCommandError(
            f"Workspace-Start-Lock-Pfad ist kein unredirectetes reguläres File: {lock_path}",
            exit_code=6,
            result="blocked",
        )


def _catalog_entry(catalog: dict[str, Any], module_id: str) -> dict[str, Any]:
    matches = [row for row in catalog["modules"] if isinstance(row, dict) and row.get("id") == module_id]
    if len(matches) != 1:
        raise ModuleCommandError(f"Katalog-ID ist nicht eindeutig im Modulkatalog: {module_id}",
                                 exit_code=2)
    return matches[0]


def _verify_module_sources(args: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    try:
        catalog_bytes = read_catalog_bytes(args.modules_catalog)
    except CatalogHandoffError as exc:
        raise ModuleCommandError(str(exc), exit_code=3) from exc
    try:
        load_system_manifest(args.system_manifest)
        source_verification = verify_source_pins(
            args.source_pins, args.bundles_root, args.skills_registry, catalog_bytes=catalog_bytes,
            catalog_path=args.modules_catalog,
        )
        if "modules_catalog" not in source_verification.receipt["recipe"]:
            print(UNPINNED_CATALOG_WARNING, file=sys.stderr)
        catalog = parse_catalog(catalog_bytes, args.modules_catalog)
        bindings = load_component_bindings(args.component_bindings)
        binding_hash = source_verification.module_binding_hash(args.bundles_root, args.component_bindings)
    except Exception as exc:
        raise ModuleCommandError(f"Quellen oder Pins sind ungültig: {exc}", exit_code=3) from exc
    if bindings.get("content_hash") != binding_hash:
        raise ModuleCommandError("Component-Bindings stimmen nicht mit dem geprüften Source-Pin überein.",
                                 exit_code=3)
    return catalog, bindings


def _resolve_catalog_entry(
    modules_catalog: Path, entry: dict[str, Any], bindings: dict[str, Any],
) -> tuple[str, str, ResolvedComponent]:
    module_id = entry["id"]
    component = ResolvedComponent(ref=f"module:{module_id}", kind="module", requirement="optional")
    resolve_module(component, modules_catalog, bindings, catalog={"modules": [entry]})
    if component.detail.get("catalog_id") != module_id:
        reason = component.detail.get("reason", "Modul ist nicht aufgelöst.")
        raise ModuleCommandError(f"Modul kann nicht aufgelöst werden: {reason}", exit_code=3)
    detail = component.detail
    if detail.get("resolved_source"):
        raise ModuleCommandError(
            "Lokale resolved_source-Katalogeinträge werden von diesem Befehl noch nicht unterstützt.",
            exit_code=3,
        )
    source_type = detail.get("source_type")
    if source_type != "git-repository":
        raise ModuleCommandError("Modulquelle ist nicht als gepinntes Git-Repository deklariert.", exit_code=3)
    if isinstance(detail.get("binding"), dict):
        binding = detail["binding"]
        if binding.get("catalog_id") != module_id:
            raise ModuleCommandError("Component-Binding verweist auf eine andere Katalog-ID.", exit_code=3)
        pin = binding.get("commit")
        repository = binding.get("repository")
    else:
        pin, _raw_version = resolve_pin_for_module(entry)
        repository = detail.get("repository")
    if not isinstance(pin, str) or len(pin) != 40 or any(char not in "0123456789abcdef" for char in pin):
        raise ModuleCommandError("Modul besitzt keinen gültigen vollständigen Commit-Pin.", exit_code=3)
    if not isinstance(repository, str) or not repository.strip():
        raise ModuleCommandError("Modul besitzt keine geprüfte Git-Quelle.", exit_code=3)
    return pin, repository, component


def _verify_inputs(args: Any, module_id: str) -> tuple[dict[str, Any], str, str, ResolvedComponent]:
    catalog, bindings = _verify_module_sources(args)
    entry = _catalog_entry(catalog, module_id)
    pin, repository, component = _resolve_catalog_entry(args.modules_catalog, entry, bindings)
    return catalog, pin, repository, component


def _module_paths(workspace: Path, module_id: str) -> tuple[Path, Path]:
    return workspace / "modules" / module_id, workspace / RECEIPT_DIRNAME / f"{module_id}.json"


def _check_pending_removal(receipt: dict[str, Any] | None) -> None:
    if receipt is not None and receipt["result"] == "removing":
        raise ModuleCommandError(
            "Ein früheres Entfernen ist offen; Quarantäne bitte prüfen.",
            exit_code=PENDING_EXIT_CODE, result="pending",
            quarantine_path=Path(receipt["quarantine_path"]),
        )


def _check_install_receipt(receipt_path: Path, receipt: dict[str, Any] | None) -> None:
    if (receipt_path.exists() or receipt_path.is_symlink()) and receipt is None:
        raise ModuleCommandError("Vorhandenes Modul-Receipt ist fremd oder ungültig; es wird nicht überschrieben.",
                                 exit_code=5, result="preserved")


def _unique_install_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError
        result[key] = value
    return result


def _module_identities(item: dict[str, Any]) -> set[str]:
    """The placement and its catalog provider can differ only through an explicit binding."""
    kind, ref = item["kind"], item["ref"]
    if not isinstance(ref, str) or not isinstance(kind, str) or kind not in {"module", "skill", "access_surface"}:
        raise ValueError
    prefix, separator, name = ref.partition(":")
    if prefix != kind or not separator or not name or name.strip() != name:
        raise ValueError
    detail = item.get("detail", {})
    if not isinstance(detail, dict):
        raise ValueError
    if kind != "module":
        if "catalog_id" in detail or "placement_id" in detail:
            raise ValueError
        return set()
    if not _safe_catalog_id(name) or detail.get("placement_id", name) != name:
        raise ValueError
    binding = detail.get("binding")
    if binding is None:
        catalog = detail.get("catalog_id", name)
        if not isinstance(catalog, str) or catalog.casefold() != name.casefold():
            raise ValueError
    else:
        if not isinstance(binding, dict) or binding.get("placement_id") != name:
            raise ValueError
        catalog = binding["catalog_id"]
        if detail.get("catalog_id", catalog) != catalog:
            raise ValueError
    if not _safe_catalog_id(catalog) or catalog.strip() != catalog:
        raise ValueError
    return {name.casefold(), catalog.casefold()}


def _required_module_ids(workspace: Path) -> set[str]:
    """A single-module receipt never overrides the installed composition."""
    path = workspace / INSTALL_STATE
    try:
        try:
            info = path.lstat()
        except FileNotFoundError:
            for marker in (RUNTIME_SPEC, RUNTIME_STATE):
                try:
                    (workspace / marker).lstat()
                except FileNotFoundError:
                    continue
                raise ValueError from None
            return set()  # Standalone workspace without an installed composition.
        if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & _REPARSE_FLAG:
            raise ValueError
        state = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_install_fields)
        components = state["plan"]["transaction"]["components"]
        if (state["schema"] != "ellmos.open-ocean-install-state.v1"
                or not isinstance(state["workspace"], str) or Path(state["workspace"]) != workspace
                or not isinstance(components, list) or not components):
            raise ValueError
        required = set()
        for item in components:
            identities = _module_identities(item)
            if item.get("requirement") != "optional" or "mile201" in identities:
                required.update(identities)
        return required
    except (OSError, KeyError, ValueError, TypeError, RecursionError) as exc:
        raise ModuleCommandError("Pflichtmodule der Installation sind nicht überprüfbar.", exit_code=3) from exc


def _check_optional_module(workspace: Path, module_id: str) -> None:
    if module_id.casefold() in _required_module_ids(workspace):
        raise ModuleCommandError("Pflichtmodule nur über das Systemupdate ändern.", exit_code=7)


def _list_module_state(
    args: Any, workspace: Path, entry: dict[str, Any], component: ResolvedComponent,
    pin: str, target: Path, receipt_path: Path, target_relative: str,
) -> tuple[str, str, str | None] | None:
    module_id = entry["id"]
    receipt = _read_receipt(receipt_path, module_id, target_relative)
    try:
        _check_pending_removal(receipt)
    except ModuleCommandError:
        return "pending", receipt["pin"]["value"], "removal-pending"
    if target.exists() or target.is_symlink():
        if receipt is None or receipt["result"] != "installed":
            return "unmanaged", pin, "no-installation-receipt"
        receipt_pin = receipt["pin"]["value"]
        try:
            _validate_owned_placement(target=target, workspace=workspace, module_id=module_id, receipt=receipt)
        except Exception:
            # Removal also fails closed when verification cannot finish.
            return "modified", receipt_pin, "placement-verification-failed"
        return "installed", receipt_pin, None
    try:
        _check_install_receipt(receipt_path, receipt)
    except ModuleCommandError:
        return "blocked", pin, "invalid-receipt"
    outcomes = plan_and_fetch(
        [component], {"modules": [entry]}, workspace, apply=False,
    )
    if outcomes and outcomes[0].action == "planned":
        return "absent", pin, None
    return None


def execute_module_list(args: Any) -> tuple[dict[str, Any], int]:
    # Every Git call reachable from list (source-pin checks, placement planning) takes no optional locks, fetches
    # nothing and starts no file system monitor. Clean filters the user configured still run: status needs them.
    # GIT_CONFIG_PARAMETERS (an outer "git -c") would outrank the entry appended here, so it is dropped.
    count = os.environ.get("GIT_CONFIG_COUNT", "")
    index = int(count) if count.isdecimal() else 0
    with mock.patch.dict(os.environ, {
        "GIT_OPTIONAL_LOCKS": "0", "GIT_NO_LAZY_FETCH": "1", "GIT_CONFIG_COUNT": str(index + 1),
        f"GIT_CONFIG_KEY_{index}": "core.fsmonitor", f"GIT_CONFIG_VALUE_{index}": "false",
    }):
        os.environ.pop("GIT_CONFIG_PARAMETERS", None)
        return _list_modules(args)


def _list_modules(args: Any) -> tuple[dict[str, Any], int]:
    report: dict[str, Any] = {"schema": LIST_SCHEMA, "workspace": None, "modules": []}
    try:
        workspace = _resolve_workspace_once(args.workspace)
        report["workspace"] = str(workspace)
        _assert_resolved_workspace(workspace)
        try:
            _check_workspace_locks(workspace)
            _check_start_lock_readonly(workspace)
        except ModuleCommandError as exc:
            # Install and remove would stop with exit 6 now; the states below stay a snapshot.
            report["blocked"] = {"reason": "workspace-locked", "message": str(exc)}
        _unredirected_directory(workspace / "modules", allow_missing=True)
        _unredirected_directory(workspace / RECEIPT_DIRNAME, allow_missing=True)
        catalog, bindings = _verify_module_sources(args)
        required = _required_module_ids(workspace)
        entries = [row for row in catalog["modules"] if isinstance(row, dict) and _safe_catalog_id(row.get("id"))]
        id_counts = Counter(entry["id"] for entry in entries)
        modules = []
        for entry in entries:
            module_id = entry["id"]
            if id_counts[module_id] != 1:
                continue
            try:
                pin, _, component = _resolve_catalog_entry(args.modules_catalog, entry, bindings)
                target, receipt_path = _module_paths(workspace, module_id)
                target_relative = target.relative_to(workspace).as_posix()
                status = _list_module_state(args, workspace, entry, component, pin, target, receipt_path,
                                            target_relative)
            except Exception:
                # A bad catalog record must not hide other modules.
                continue
            if status is None:
                continue
            state, pin, reason = status
            if module_id.casefold() in required:
                state, reason = "blocked", "required-by-installation"
            module = {
                "id": module_id, "state": state, "target": target_relative,
                "pin": {"kind": "git-commit", "value": pin},
            }
            if reason is not None:
                module["reason"] = reason
            name = entry.get("display_name") or entry.get("name")
            if isinstance(name, str) and name:
                module["name"] = name
            modules.append(module)
        report["modules"] = modules
        return report, 0
    except (ModuleCommandError, OSError, TypeError, ValueError, AttributeError) as exc:
        report["message"] = f"Modulliste konnte nicht gelesen werden: {exc}"
        return report, 3


def _env_required(module_path: Path, workspace: Path) -> bool:
    """Check declared packages in the selected runtime interpreter; never install them here."""
    pyproject = module_path / "pyproject.toml"
    if not pyproject.is_file():
        return any((module_path / name).is_file() for name in ("setup.py", "setup.cfg", "requirements.txt"))
    try:
        import tomllib

        document = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (ImportError, OSError, UnicodeError, ValueError):
        return True
    project = document.get("project") if isinstance(document, dict) else None
    build = document.get("build-system") if isinstance(document, dict) else None
    requirements = []
    if isinstance(project, dict) and isinstance(project.get("dependencies"), list):
        requirements.extend(project["dependencies"])
    if isinstance(build, dict) and isinstance(build.get("requires"), list):
        requirements.extend(build["requires"])
    distribution_names = sorted({
        match.group(1)
        for value in requirements if isinstance(value, str)
        if (match := re.match(r"\s*([A-Za-z0-9][A-Za-z0-9._-]*)", value)) is not None
    })
    if not distribution_names:
        return False
    interpreter = workspace_python(workspace) or Path(sys.executable)
    if os.path.normcase(str(interpreter)) == os.path.normcase(str(Path(sys.executable))):
        missing = []
        for name in distribution_names:
            try:
                importlib.metadata.distribution(name)
            except importlib.metadata.PackageNotFoundError:
                missing.append(name)
        return bool(missing)
    code = (
        "import importlib.metadata as m,json,sys; names=json.loads(sys.argv[1]); missing=[]; "
        "exec('for name in names:\\n try:\\n  m.distribution(name)\\n "
        "except m.PackageNotFoundError:\\n  missing.append(name)'); print(json.dumps(missing))"
    )
    try:
        kwargs: dict[str, Any] = {}
        if os.name == "nt":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
        completed = subprocess.run(
            [str(interpreter), "-I", "-c", code, json.dumps(distribution_names)],
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=10, **kwargs,
        )
    except (OSError, subprocess.TimeoutExpired):
        return True
    if completed.returncode != 0:
        return True
    try:
        return bool(json.loads(completed.stdout))
    except json.JSONDecodeError:
        return True


def _resolve_preview(
    args: Any,
    module_id: str,
    action: str,
    target: Path,
    receipt_path: Path,
    pin: str,
    repository: str,
    component: ResolvedComponent,
    catalog: dict[str, Any],
) -> tuple[dict[str, Any], int]:
    if target.exists() or target.is_symlink():
        try:
            receipt = _read_receipt(receipt_path, module_id, f"modules/{module_id}")
            if action == "install" and receipt is not None:
                if (receipt.get("result") == "installed" and receipt["pin"]["value"] == pin
                        and receipt["repository"] == repository):
                    _validate_owned_placement(target=target, workspace=args.workspace, module_id=module_id,
                                              receipt=receipt)
                    return _report(module_id, action, target, receipt_path, pin=pin, repository=repository, result="noop",
                                   env_required=_env_required(target, args.workspace),
                                   message="Modul ist bereits am selben Pin installiert."), 0
            raise ModuleCommandError("Ziel enthält fremde, unbekannte oder abweichende Inhalte; nichts wird geändert.",
                                     exit_code=5, result="preserved")
        except ModuleCommandError as exc:
            return _report(module_id, action, target, receipt_path, pin=pin, repository=repository, result=exc.result,
                           message=str(exc), foreign_content=True), exc.exit_code

    if action == "remove":
        return _report(module_id, action, target, receipt_path, pin=pin, repository=repository, result="noop",
                       message="Zielverzeichnis ist nicht vorhanden."), 0

    outcomes = plan_and_fetch([component], catalog, args.workspace, apply=False)
    outcome = outcomes[0] if outcomes else None
    if outcome is None or outcome.action != "planned":
        detail = outcome.detail if outcome is not None else {}
        reason = detail.get("reason") or detail.get("error") or outcome.action if outcome else "Fetch/Place lieferte kein Ergebnis"
        raise ModuleCommandError(f"Vorschau konnte nicht verifiziert werden: {reason}", exit_code=3)
    return _report(
        module_id, action, target, receipt_path, pin=pin, repository=repository, result="planned",
        changes=[{"kind": "directory", "path": str(target), "change": "create"}],
        message="Nur Vorschau; mit --apply wird das gepinnte Modul installiert.",
    ), 0


def _install_apply(
    args: Any,
    module_id: str,
    target: Path,
    receipt_path: Path,
    pin: str,
    repository: str,
    component: ResolvedComponent,
    catalog: dict[str, Any],
) -> tuple[dict[str, Any], int]:
    workspace = args.workspace
    modules_root = workspace / "modules"
    _check_workspace_locks(workspace)
    if modules_root.exists() or modules_root.is_symlink():
        _unredirected_directory(modules_root)
    else:
        _check_workspace_locks(workspace)
        modules_root.mkdir()
        _unredirected_directory(modules_root)
    prior_receipt = _read_receipt(receipt_path, module_id, f"modules/{module_id}")
    _check_pending_removal(prior_receipt)
    _check_install_receipt(receipt_path, prior_receipt)
    if target.exists() or target.is_symlink():
        existing = _read_receipt(receipt_path, module_id, f"modules/{module_id}")
        if (existing and existing.get("result") == "installed" and existing["pin"]["value"] == pin
                and existing["repository"] == repository):
            _validate_owned_placement(target=target, workspace=workspace, module_id=module_id, receipt=existing)
            return _report(module_id, "install", target, receipt_path, pin=pin, repository=repository,
                           result="noop", env_required=_env_required(target, workspace),
                           message="Modul ist bereits am selben Pin installiert."), 0
        raise ModuleCommandError("Ziel enthält fremde, unbekannte oder abweichende Inhalte; nichts wird überschrieben.",
                                 exit_code=5, result="preserved")

    _check_workspace_locks(workspace)
    stage_root = Path(tempfile.mkdtemp(prefix=".ocean-module-stage-", dir=modules_root))
    stage_identity = _unredirected_directory(stage_root)
    stage_target = stage_root / "modules" / module_id
    module_identity: tuple[int, int] | None = None
    tree_sha256: str | None = None
    git_meta_sha256: str | None = None
    promoted = False
    # Until Fetch/Place returns a usable result, cleanup authority is unknown.
    preserve_staging = True
    checking_checkout = False
    try:
        _check_workspace_locks(workspace)
        outcomes = plan_and_fetch([component], catalog, stage_root, apply=True)
        outcome = outcomes[0] if outcomes else None
        if outcome is None or outcome.action != "fetched":
            detail = outcome.detail if outcome is not None else {}
            reason = detail.get("reason") or detail.get("error") or outcome.action if outcome else "Fetch/Place lieferte kein Ergebnis"
            preserve_staging = outcome is None or outcome.action == "failed" or preserves_checkout(outcome)
            if preserve_staging:
                raise ModuleCommandError(
                    f"{checkout_failure_message(detail.get('phase') or 'staging')}. "
                    f"Keine Bereinigung. Fundort: {detail.get('dest') or stage_root}",
                    exit_code=5, result="preserved",
                )
            raise ModuleCommandError(f"Fetch/Place fehlgeschlagen: {reason}", exit_code=4)
        if outcome.detail.get("sha") != pin or outcome.detail.get("head") != pin:
            try:
                stage_target.lstat()
            except FileNotFoundError:
                raise ModuleCommandError("Fetch/Place lieferte einen abweichenden Commit-Pin.", exit_code=3) from None
            except OSError:
                pass
            raise ModuleCommandError(f"Commit-Pin nicht bestätigt. Fundort: {stage_target}",
                                     exit_code=5, result="preserved")
        # From here through the second proof and both hashes, a checkout
        # exists and every failure leaves it untouched for inspection.
        checking_checkout = True
        created = getattr(outcome, "created_identity", None)
        if not created or not created[1] or _unredirected_directory(stage_target) != created:
            raise ModuleCommandError(f"Staging-Identität unklar. Fundort: {stage_root}",
                                     exit_code=5, result="preserved")
        _assert_tree_has_no_reparse_points(stage_target)
        verify_fetched_workspace_module(stage_target, stage_root, module_id, repository, pin)
        tree_sha256 = _tree_sha256(stage_target)
        git_meta_sha256 = _git_meta_sha256(stage_target)
        module_identity = _unredirected_directory(stage_target)
        if module_identity != created:
            raise ModuleCommandError(f"Staging-Identität verändert. Fundort: {stage_root}",
                                     exit_code=5, result="preserved")
        checking_checkout = False
        if target.exists() or target.is_symlink():
            raise ModuleCommandError(f"Ziel ist während der Installation entstanden. Staging erhalten. Fundort: {stage_target}",
                                     exit_code=5, result="preserved")
        _check_workspace_locks(workspace)
        _check_optional_module(workspace, module_id)
        # Capture the mkdtemp-owned checkout identity before os.replace; never
        # authorize rollback with an identity observed after promotion.
        preserve_staging = False
        os.replace(stage_target, target)
        promoted = True
        current_identity = _unredirected_directory(target)
        if current_identity != module_identity:
            raise ModuleCommandError(
                f"Modulverzeichnis änderte sich während der Übernahme; nichts gelöscht. Fundort: {target}",
                exit_code=5, result="preserved",
            )
        verify_fetched_workspace_module(target, workspace, module_id, repository, pin)
        _assert_tree_has_no_reparse_points(target)
        _assert_no_local_git_state(target, pin)
        if _git_meta_sha256(target) != git_meta_sha256:
            raise ModuleCommandError(
                f"Lokale Git-Daten änderten sich bei der Übernahme. Fundort: {target / '.git'}",
                exit_code=5,
                result="preserved",
            )
        _check_workspace_locks(workspace)
        # mkdtemp created this staging root exclusively for this transaction;
        # its original root identity is therefore sufficient for cleanup.
        if _unredirected_directory(stage_root) != stage_identity:
            raise ModuleCommandError(f"Staging-Verzeichnis änderte sich; Fundort: {stage_root}",
                                     exit_code=8, result="preserved")
        _check_workspace_locks(workspace)
        force_rmtree(stage_root)
        receipt = _receipt_payload(
            module_id, pin, repository, f"modules/{module_id}", module_identity, tree_sha256,
            git_meta_sha256,
        )
        _check_workspace_locks(workspace)
        try:
            _write_receipt(receipt_path, receipt, before_mutation=lambda: _check_workspace_locks(workspace))
        except OSError as exc:
            raise ModuleCommandError(f"Installations-Receipt konnte nicht geschrieben werden: {exc}", exit_code=4) from exc
        env_required = _env_required(target, workspace)
        return _report(module_id, "install", target, receipt_path, pin=pin, repository=repository, result="installed",
                       changes=[{"kind": "directory", "path": str(target), "change": "created"}],
                       env_required=env_required), 0
    except (ModuleCommandError, FetchError, OSError) as exc:
        # Roll back only the exact checkout staged before the atomic promotion.
        if promoted and module_identity is not None:
            try:
                _check_workspace_locks(workspace)
                current = _unredirected_directory(target)
                if current != module_identity:
                    raise ModuleCommandError(
                        f"Rollback verweigert: Identität weicht vom Staging-Verzeichnis ab. Fundort: {target}",
                        exit_code=5, result="preserved",
                    )
                _assert_tree_has_no_reparse_points(target)
                verify_fetched_workspace_module(target, workspace, module_id, repository, pin)
                if tree_sha256 is None or _tree_sha256(target) != tree_sha256:
                    raise ModuleCommandError(
                        f"Rollback verweigert: Inhalt weicht ab. Fundort: {target}",
                        exit_code=5, result="preserved",
                    )
                if git_meta_sha256 is None or _git_meta_sha256(target) != git_meta_sha256:
                    raise ModuleCommandError(
                        f"Rollback verweigert: lokale Git-Daten weichen ab. Fundort: {target / '.git'}",
                        exit_code=5,
                        result="preserved",
                    )
                _assert_no_local_git_state(target, pin)
                _check_workspace_locks(workspace)
                force_rmtree(target)
            except ModuleCommandError as rollback_error:
                if rollback_error.result == "preserved":
                    raise ModuleCommandError(
                        f"{rollback_error}. Fundort: {target}",
                        exit_code=rollback_error.exit_code,
                        result="preserved",
                    ) from exc
                if rollback_error.result == "blocked":
                    raise ModuleCommandError(
                        f"Rollback durch Workspace-Lock blockiert; Modul bleibt erhalten. Fundort: {target}",
                        exit_code=8, result="preserved",
                    ) from exc
                raise ModuleCommandError(
                    f"Rollback-Schutzprüfung fehlgeschlagen; Modul bleibt erhalten: {rollback_error}. "
                    f"Fundort: {target}",
                    exit_code=8,
                    result="preserved",
                ) from exc
            except (FetchError, OSError) as rollback_error:
                raise ModuleCommandError(
                    f"Rollback fehlgeschlagen; Modul bleibt erhalten: {rollback_error}. Fundort: {target}",
                    exit_code=8, result="preserved",
                ) from exc
        if not promoted and preserve_staging and checking_checkout:
            raise ModuleCommandError(
                f"Staging-Prüfung fehlgeschlagen. Keine Bereinigung. Fundort: {stage_target}",
                exit_code=5, result="preserved",
            ) from exc
        if isinstance(exc, ModuleCommandError):
            raise
        raise ModuleCommandError(f"Installation fehlgeschlagen: {exc}", exit_code=4) from exc
    finally:
        try:
            if (not preserve_staging and stage_identity and stage_identity[1] and stage_root.exists()
                    and _unredirected_directory(stage_root) == stage_identity):
                _check_workspace_locks(workspace)
                remaining = _unredirected_directory(stage_target, allow_missing=True)
                if remaining is None or (not promoted and module_identity and remaining == module_identity):
                    force_rmtree(stage_root)
        except (ModuleCommandError, OSError):
            pass


def _remove_apply(
    args: Any,
    module_id: str,
    target: Path,
    receipt_path: Path,
    receipt: dict[str, Any],
) -> tuple[dict[str, Any], int]:
    workspace = args.workspace
    pin = receipt["pin"]["value"]
    repository = receipt["repository"]
    _validate_owned_placement(target=target, workspace=workspace, module_id=module_id, receipt=receipt)
    modules_root = workspace / "modules"
    _check_workspace_locks(workspace)
    _check_optional_module(workspace, module_id)
    quarantine = Path(tempfile.mkdtemp(prefix=".ocean-module-remove-", dir=modules_root))
    quarantine_identity = _unredirected_directory(quarantine)
    quarantine_target = quarantine / "modules" / module_id
    _check_workspace_locks(workspace)
    (quarantine / "modules").mkdir()
    moved = False
    intermediate_written = False
    try:
        removing = dict(receipt)
        removing.pop("content_hash", None)
        removing["action"] = "remove"
        removing["result"] = "removing"
        removing["removing_at"] = _now()
        removing["quarantine_path"] = str(quarantine_target)
        removing["content_hash"] = _canonical_hash(removing)
        _check_workspace_locks(workspace)
        _write_receipt(receipt_path, removing, before_mutation=lambda: _check_workspace_locks(workspace))
        intermediate_written = True
        _check_workspace_locks(workspace)
        if target.exists() or target.is_symlink():
            _validate_owned_placement(target=target, workspace=workspace, module_id=module_id, receipt=receipt)
            _check_workspace_locks(workspace)
            _check_optional_module(workspace, module_id)
            os.replace(target, quarantine_target)
            moved = True
        current_identity = _unredirected_directory(quarantine_target)
        expected_identity = (
            receipt["placement_identity"]["device"], receipt["placement_identity"]["inode"]
        )
        if current_identity != expected_identity:
            raise ModuleCommandError(
                f"Modul änderte seine Identität; Baum bleibt in Quarantäne. Fundort: {quarantine_target}",
                exit_code=8, result="preserved", quarantine_path=quarantine_target,
            )
        _assert_tree_has_no_reparse_points(quarantine_target)
        if _tree_sha256(quarantine_target) != receipt["tree_sha256"]:
            raise ModuleCommandError(
                f"Modulinhalt änderte sich; Baum bleibt in Quarantäne. Fundort: {quarantine_target}",
                exit_code=8, result="preserved", quarantine_path=quarantine_target,
            )
        verify_fetched_workspace_module(
            quarantine_target, quarantine, module_id, repository, pin,
        )
        expected_meta_hash = receipt.get("git_meta_sha256")
        if expected_meta_hash is None or _git_meta_sha256(quarantine_target) != expected_meta_hash:
            raise ModuleCommandError(
                f"Lokale Git-Daten weichen vom Installations-Receipt ab. Fundort: "
                f"{quarantine_target / '.git'}",
                exit_code=5,
                result="preserved",
            )
        _assert_no_local_git_state(quarantine_target, pin)
        _check_workspace_locks(workspace)
        _check_optional_module(workspace, module_id)
        try:
            force_rmtree(quarantine_target)
        except OSError as exc:
            if quarantine_target.exists():
                raise ModuleCommandError(
                    f"Löschen fehlgeschlagen; Baum bleibt in Quarantäne: {exc}. Fundort: {quarantine_target}",
                    exit_code=8, result="preserved", quarantine_path=quarantine_target,
                ) from exc
        if quarantine_target.exists():
            raise ModuleCommandError(
                f"Quarantänebaum wurde nicht vollständig gelöscht. Fundort: {quarantine_target}",
                exit_code=8, result="preserved", quarantine_path=quarantine_target,
            )
        removed = dict(receipt)
        removed.pop("content_hash", None)
        removed.pop("quarantine_path", None)
        removed.pop("removing_at", None)
        removed["action"] = "remove"
        removed["result"] = "removed"
        removed["removed_at"] = _now()
        removed["content_hash"] = _canonical_hash(removed)
        _check_workspace_locks(workspace)
        _write_receipt(receipt_path, removed, before_mutation=lambda: _check_workspace_locks(workspace))
        return _report(module_id, "remove", target, receipt_path, pin=pin, repository=repository, result="removed",
                       changes=[{"kind": "directory", "path": str(target), "change": "removed"}]), 0
    except (ModuleCommandError, FetchError, OSError) as exc:
        if intermediate_written:
            raise ModuleCommandError(
                f"Entfernen bleibt offen; Quarantäne muss erneut geprüft werden: {exc}. "
                f"Fundort: {quarantine_target}",
                exit_code=PENDING_EXIT_CODE,
                result="pending",
                quarantine_path=quarantine_target,
            ) from exc
        if moved and quarantine_target.exists():
            if isinstance(exc, ModuleCommandError) and exc.quarantine_path is not None:
                raise
            if isinstance(exc, ModuleCommandError) and exc.result == "blocked":
                raise ModuleCommandError(
                    f"Entfernen durch Workspace-Lock blockiert; Baum bleibt in Quarantäne. Fundort: {quarantine_target}",
                    exit_code=8, result="preserved", quarantine_path=quarantine_target,
                ) from exc
            raise ModuleCommandError(
                f"Entfernen abgebrochen; Baum bleibt in Quarantäne. Fundort: {quarantine_target}",
                exit_code=8, result="preserved", quarantine_path=quarantine_target,
            ) from exc
        if isinstance(exc, ModuleCommandError):
            raise
        raise ModuleCommandError(f"Entfernen fehlgeschlagen: {exc}", exit_code=4) from exc
    finally:
        try:
            if not quarantine_target.exists() and _unredirected_directory(quarantine) == quarantine_identity:
                _check_workspace_locks(workspace)
                force_rmtree(quarantine)
        except (ModuleCommandError, OSError):
            pass


def execute_module_command(args: Any) -> tuple[dict[str, Any], int]:
    module_id = args.catalog_id
    action = args.module_action
    expected_commit = getattr(args, "expect_commit", None)
    workspace: Path | None = None
    safe_target_id = module_id if _safe_catalog_id(module_id) else "__invalid_catalog_id__"
    target: Path | None = None
    receipt_path: Path | None = None
    pin: str | None = None
    repository: str | None = None
    try:
        if action not in {"install", "remove"}:
            raise ModuleCommandError("Aktion muss install oder remove sein.", exit_code=2)
        if not _safe_catalog_id(module_id):
            raise ModuleCommandError("Ungültige Katalog-ID.", exit_code=2)

        # Resolve exactly once; every later lock, staging, quarantine, receipt,
        # and report path is derived from this canonical workspace.
        workspace = _resolve_workspace_once(args.workspace)
        args.workspace = workspace
        target, receipt_path = _module_paths(workspace, safe_target_id)

        def prepare() -> tuple[dict[str, Any] | None, ResolvedComponent, dict[str, Any]]:
            nonlocal pin, repository
            _assert_resolved_workspace(workspace)
            _check_workspace_locks(workspace)
            _check_optional_module(workspace, module_id)
            modules_root = workspace / "modules"
            receipt_root = workspace / RECEIPT_DIRNAME
            _unredirected_directory(modules_root, allow_missing=True)
            _unredirected_directory(receipt_root, allow_missing=True)
            if target.exists() or target.is_symlink():
                if target.is_symlink():
                    raise ModuleCommandError("Modulziel ist ein Symlink oder Reparse-Point.", exit_code=7)
                _unredirected_directory(target)
            catalog, pin, repository, component = _verify_inputs(args, module_id)
            _check_workspace_locks(workspace)
            receipt = _read_receipt(receipt_path, module_id, f"modules/{module_id}")
            return receipt, component, catalog

        def run_prepared(
            receipt: dict[str, Any] | None, component: ResolvedComponent, catalog: dict[str, Any],
        ) -> tuple[dict[str, Any], int]:
            nonlocal pin, repository
            assert target is not None and receipt_path is not None and workspace is not None
            assert pin is not None and repository is not None
            if expected_commit is not None:
                actual_commit = pin
                actual_repository = repository
                if action == "remove":
                    actual_commit = receipt["pin"]["value"] if receipt is not None else None
                    actual_repository = receipt["repository"] if receipt is not None else None
                if actual_commit != expected_commit:
                    report = _report(
                        module_id, action, target, receipt_path, pin=actual_commit, repository=actual_repository,
                        message="Der tatsächliche Modul-Commit stimmt nicht mit dem erwarteten Commit überein.",
                    )
                    report.update(expected_commit=expected_commit, actual_commit=actual_commit)
                    return report, COMMIT_MISMATCH_EXIT_CODE
            try:
                _check_pending_removal(receipt)
            except ModuleCommandError:
                pin, repository = receipt["pin"]["value"], receipt["repository"]
                raise
            if action == "remove":
                if not (target.exists() or target.is_symlink()):
                    if receipt is not None and receipt.get("result") == "removed":
                        return _report(module_id, action, target, receipt_path, pin=receipt["pin"]["value"],
                                       repository=receipt["repository"], result="noop",
                                       message="Modul wurde bereits entfernt."), 0
                    return _report(module_id, action, target, receipt_path, pin=pin, repository=repository,
                                   result="noop", message="Zielverzeichnis ist nicht vorhanden."), 0
                if receipt is None or receipt.get("result") != "installed":
                    return _report(module_id, action, target, receipt_path, pin=pin, repository=repository,
                                   result="preserved", message="Kein gültiges eigenes Receipt; Inhalte bleiben erhalten.",
                                   foreign_content=True), 5
                _validate_owned_placement(target=target, workspace=workspace, module_id=module_id, receipt=receipt)
                if not args.apply:
                    _check_workspace_locks(workspace)
                    _check_start_lock_readonly(workspace)
                    return _report(module_id, action, target, receipt_path, pin=receipt["pin"]["value"],
                                   repository=receipt["repository"], result="planned",
                                   changes=[{"kind": "directory", "path": str(target), "change": "remove"}]), 0
                return _remove_apply(args, module_id, target, receipt_path, receipt)

            if not (target.exists() or target.is_symlink()):
                _unredirected_directory(workspace / "modules", allow_missing=True)
            if not args.apply:
                report, code = _resolve_preview(
                    args, module_id, action, target, receipt_path, pin, repository, component, catalog,
                )
                _check_workspace_locks(workspace)
                _check_start_lock_readonly(workspace)
                return report, code
            return _install_apply(args, module_id, target, receipt_path, pin, repository, component, catalog)

        if args.apply:
            # The lifecycle lock is held from the first workspace check through
            # placement/removal and the final receipt write.
            _assert_resolved_workspace(workspace)
            _check_workspace_locks(workspace)
            _assert_start_lock_path(workspace)
            with _module_write_lock(workspace):
                _check_workspace_locks(workspace)
                prepared = prepare()
                _check_workspace_locks(workspace)
                report, code = run_prepared(*prepared)
        else:
            # Preview observes both lock mechanisms without creating or changing files.
            _assert_resolved_workspace(workspace)
            _check_workspace_locks(workspace)
            _check_start_lock_readonly(workspace)
            prepared = prepare()
            _check_workspace_locks(workspace)
            _check_start_lock_readonly(workspace)
            report, code = run_prepared(*prepared)
        if code == 0:
            report["expected_commit"] = expected_commit
        return report, code
    except ModuleCommandError as exc:
        return _report(module_id, action, target, receipt_path, pin=pin, repository=repository, result=exc.result,
                       message=str(exc), foreign_content=exc.result == "preserved",
                       quarantine_path=exc.quarantine_path), exc.exit_code
    except Exception as exc:
        return _report(module_id, action, target, receipt_path, pin=pin, repository=repository, result="failed",
                       message=f"Modulaktion fail-closed abgebrochen: {type(exc).__name__}: {exc}"), 4
