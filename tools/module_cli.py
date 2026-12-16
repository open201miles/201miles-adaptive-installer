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
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid
import contextlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from tools.fetch_place import (
    FetchError,
    _safe_catalog_id,
    force_rmtree,
    plan_and_fetch,
    resolve_pin_for_module,
    verify_fetched_workspace_module,
)
from tools.ocean_lifecycle import LifecycleError, _start_lock
from tools.ocean_pyenv import workspace_python
from tools.resolve_bundles import (
    DEFAULT_COMPONENT_BINDINGS,
    DEFAULT_SKILLS_REGISTRY,
    ResolvedComponent,
    load_component_bindings,
    load_system_manifest,
    read_json,
    resolve_module,
)
from tools.source_pins import DEFAULT_SOURCE_PINS, verify_source_pins


RECEIPT_SCHEMA = "ellmos.open-ocean.module-install-receipt.v1"
RECEIPT_DIRNAME = ".ocean-module-receipts"
_REPARSE_FLAG = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)


class ModuleCommandError(RuntimeError):
    def __init__(self, message: str, *, exit_code: int, result: str = "failed") -> None:
        super().__init__(message)
        self.exit_code = exit_code
        self.result = result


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
    target: Path,
    receipt_path: Path,
    *,
    pin: str | None = None,
    result: str = "failed",
    changes: list[dict[str, str]] | None = None,
    env_required: bool | None = None,
    message: str | None = None,
    foreign_content: bool = False,
) -> dict[str, Any]:
    return {
        "schema": RECEIPT_SCHEMA,
        "module": {"id": module_id},
        "pin": {"kind": "git-commit", "value": pin} if pin else None,
        "target": str(target),
        "action": action,
        "result": result,
        "receipt_path": str(receipt_path),
        "env_required": env_required,
        "env_hint": "ocean env --apply" if env_required else None,
        "changes": changes or [],
        "foreign_content": foreign_content,
        "message": message,
    }


def _receipt_payload(
    module_id: str,
    pin: str,
    repository: str,
    target_relative: str,
    identity: tuple[int, int],
    tree_sha256: str,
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


def _assert_directory_chain(path: Path, *, allow_leaf_missing: bool = False) -> None:
    absolute = Path(os.path.abspath(path))
    chain = list(reversed((absolute, *absolute.parents)))
    for index, item in enumerate(chain):
        missing_ok = allow_leaf_missing and index == len(chain) - 1
        _unredirected_directory(item, allow_missing=missing_ok)
    try:
        resolved = absolute.resolve(strict=not allow_leaf_missing)
    except OSError as exc:
        raise ModuleCommandError(f"Workspace-Pfad kann nicht aufgelöst werden: {absolute}: {exc}", exit_code=7) from exc
    if os.path.normcase(str(resolved)) != os.path.normcase(str(absolute)):
        raise ModuleCommandError(f"Workspace-Pfad wird umgeleitet: {absolute}", exit_code=7)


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


def _write_receipt(path: Path, value: dict[str, Any]) -> None:
    parent = path.parent
    parent.mkdir(parents=True, exist_ok=True)
    _unredirected_directory(parent)
    temporary = parent / f".{path.name}.{uuid.uuid4().hex}.tmp"
    encoded = (json.dumps(value, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
    try:
        with temporary.open("xb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except OSError:
        try:
            temporary.unlink()
        except OSError:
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
        or value.get("result") not in {"installed", "removed"}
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
    return value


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
    return identity


def _workspace_locks(workspace: Path) -> list[Path]:
    try:
        entries = list(workspace.iterdir())
    except OSError as exc:
        raise ModuleCommandError(f"Workspace-Locks können nicht gelesen werden: {exc}", exit_code=6) from exc
    return sorted(
        (path for path in entries if path.name.casefold().startswith("lock") and path.suffix.casefold() == ".txt"),
        key=lambda item: item.name.casefold(),
    )


@contextlib.contextmanager
def _module_write_lock(workspace: Path):
    try:
        with _start_lock(workspace):
            yield
    except LifecycleError as exc:
        raise ModuleCommandError(f"Workspace ist durch einen laufenden up/start belegt: {exc}",
                                 exit_code=6, result="blocked") from exc
    except OSError as exc:
        raise ModuleCommandError(f"Workspace-Start-Lock-Status ist unbestimmt: {exc}",
                                 exit_code=6, result="blocked") from exc


def _check_workspace_locks(workspace: Path) -> None:
    locks = _workspace_locks(workspace)
    if locks:
        names = ", ".join(path.name for path in locks)
        raise ModuleCommandError(
            f"Workspace-Lock aktiv oder Status unbestimmt ({names}); Modulaktion abgebrochen.",
            exit_code=6,
            result="blocked",
        )


def _catalog_entry(modules_catalog: Path, module_id: str) -> dict[str, Any]:
    if not _safe_catalog_id(module_id):
        raise ModuleCommandError("Ungültige Katalog-ID.", exit_code=2)
    try:
        catalog = read_json(modules_catalog)
    except Exception as exc:
        raise ModuleCommandError(f"Modulkatalog ist nicht lesbar: {exc}", exit_code=3) from exc
    rows = catalog.get("modules")
    if not isinstance(rows, list):
        raise ModuleCommandError("Modulkatalog enthält keine Modulliste.", exit_code=3)
    matches = [row for row in rows if isinstance(row, dict) and row.get("id") == module_id]
    if len(matches) != 1:
        raise ModuleCommandError(f"Katalog-ID ist nicht eindeutig im gepinnten Modulkatalog: {module_id}",
                                 exit_code=2)
    return matches[0]


def _verify_inputs(args: Any, module_id: str) -> tuple[dict[str, Any], str, str, dict[str, Any]]:
    entry = _catalog_entry(args.modules_catalog, module_id)
    try:
        load_system_manifest(args.system_manifest)
        source_verification = verify_source_pins(args.source_pins, args.bundles_root, args.skills_registry)
        bindings = load_component_bindings(args.component_bindings)
    except Exception as exc:
        raise ModuleCommandError(f"Quellen oder Pins sind ungültig: {exc}", exit_code=3) from exc
    binding_hash = source_verification.receipt["recipe"]["component_bindings_content_hash"]
    if bindings.get("content_hash") != binding_hash:
        raise ModuleCommandError("Component-Bindings stimmen nicht mit dem geprüften Source-Pin überein.",
                                 exit_code=3)

    component = ResolvedComponent(ref=f"module:{module_id}", kind="module", requirement="optional")
    resolve_module(component, args.modules_catalog, bindings)
    if component.detail.get("catalog_id") != module_id:
        reason = component.detail.get("reason", "Modul ist nicht aufgelöst.")
        raise ModuleCommandError(f"Modul kann nicht aufgelöst werden: {reason}", exit_code=3)
    detail = component.detail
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
    return entry, pin, repository, bindings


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
) -> tuple[dict[str, Any], int]:
    if target.exists() or target.is_symlink():
        try:
            receipt = _read_receipt(receipt_path, module_id, f"modules/{module_id}")
            if action == "install" and receipt is not None:
                if (receipt.get("result") == "installed" and receipt["pin"]["value"] == pin
                        and receipt["repository"] == repository):
                    _validate_owned_placement(target=target, workspace=args.workspace, module_id=module_id,
                                              receipt=receipt)
                    return _report(module_id, action, target, receipt_path, pin=pin, result="noop",
                                   env_required=_env_required(target, args.workspace),
                                   message="Modul ist bereits am selben Pin installiert."), 0
            raise ModuleCommandError("Ziel enthält fremde, unbekannte oder abweichende Inhalte; nichts wird geändert.",
                                     exit_code=5, result="preserved")
        except ModuleCommandError as exc:
            return _report(module_id, action, target, receipt_path, pin=pin, result=exc.result,
                           message=str(exc), foreign_content=True), exc.exit_code

    if action == "remove":
        return _report(module_id, action, target, receipt_path, pin=pin, result="noop",
                       message="Zielverzeichnis ist nicht vorhanden."), 0

    component = ResolvedComponent(ref=f"module:{module_id}", kind="module", requirement="optional")
    resolve_module(component, args.modules_catalog, load_component_bindings(args.component_bindings))
    outcomes = plan_and_fetch([component], args.modules_catalog, args.workspace, apply=False)
    outcome = outcomes[0] if outcomes else None
    if outcome is None or outcome.action != "planned":
        detail = outcome.detail if outcome is not None else {}
        reason = detail.get("reason") or detail.get("error") or outcome.action if outcome else "Fetch/Place lieferte kein Ergebnis"
        raise ModuleCommandError(f"Vorschau konnte nicht verifiziert werden: {reason}", exit_code=3)
    return _report(
        module_id, action, target, receipt_path, pin=pin, result="planned",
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
) -> tuple[dict[str, Any], int]:
    workspace = args.workspace
    modules_root = workspace / "modules"
    if modules_root.exists() or modules_root.is_symlink():
        _unredirected_directory(modules_root)
    else:
        modules_root.mkdir()
        _unredirected_directory(modules_root)
    prior_receipt = _read_receipt(receipt_path, module_id, f"modules/{module_id}")
    if (receipt_path.exists() or receipt_path.is_symlink()) and prior_receipt is None:
        raise ModuleCommandError("Vorhandenes Modul-Receipt ist fremd oder ungültig; es wird nicht überschrieben.",
                                 exit_code=5, result="preserved")
    if target.exists() or target.is_symlink():
        existing = _read_receipt(receipt_path, module_id, f"modules/{module_id}")
        if (existing and existing.get("result") == "installed" and existing["pin"]["value"] == pin
                and existing["repository"] == repository):
            _validate_owned_placement(target=target, workspace=workspace, module_id=module_id, receipt=existing)
            return _report(module_id, "install", target, receipt_path, pin=pin, result="noop",
            env_required=_env_required(target, workspace),
                           message="Modul ist bereits am selben Pin installiert."), 0
        raise ModuleCommandError("Ziel enthält fremde, unbekannte oder abweichende Inhalte; nichts wird überschrieben.",
                                 exit_code=5, result="preserved")

    stage_root = Path(tempfile.mkdtemp(prefix=".ocean-module-stage-", dir=modules_root))
    stage_identity = _unredirected_directory(stage_root)
    promoted_identity: tuple[int, int] | None = None
    stage_target = stage_root / "modules" / module_id
    try:
        component = ResolvedComponent(ref=f"module:{module_id}", kind="module", requirement="optional")
        resolve_module(component, args.modules_catalog, load_component_bindings(args.component_bindings))
        outcomes = plan_and_fetch([component], args.modules_catalog, stage_root, apply=True)
        outcome = outcomes[0] if outcomes else None
        if outcome is None or outcome.action != "fetched":
            detail = outcome.detail if outcome is not None else {}
            reason = detail.get("reason") or detail.get("error") or outcome.action if outcome else "Fetch/Place lieferte kein Ergebnis"
            raise ModuleCommandError(f"Fetch/Place fehlgeschlagen: {reason}", exit_code=4)
        if outcome.detail.get("sha") not in (None, pin) and outcome.detail.get("head") != pin:
            raise ModuleCommandError("Fetch/Place lieferte einen abweichenden Commit-Pin.", exit_code=3)
        _unredirected_directory(stage_target)
        _assert_tree_has_no_reparse_points(stage_target)
        verify_fetched_workspace_module(stage_target, stage_root, module_id, repository, pin)
        tree_sha256 = _tree_sha256(stage_target)
        identity = _unredirected_directory(stage_target)
        if identity is None:
            raise ModuleCommandError("Temporäres Modulverzeichnis ist verschwunden.", exit_code=4)
        if target.exists() or target.is_symlink():
            raise ModuleCommandError("Ziel ist während der Installation entstanden; fremde Inhalte bleiben erhalten.",
                                     exit_code=5, result="preserved")
        os.replace(stage_target, target)
        promoted_identity = _unredirected_directory(target)
        if promoted_identity != identity:
            raise ModuleCommandError("Modulverzeichnis änderte sich während der atomaren Übernahme.", exit_code=7)
        verify_fetched_workspace_module(target, workspace, module_id, repository, pin)
        _assert_tree_has_no_reparse_points(target)
        receipt = _receipt_payload(module_id, pin, repository, f"modules/{module_id}", identity, tree_sha256)
        try:
            _write_receipt(receipt_path, receipt)
        except OSError as exc:
            raise ModuleCommandError(f"Installations-Receipt konnte nicht geschrieben werden: {exc}", exit_code=4) from exc
        env_required = _env_required(target, workspace)
        return _report(module_id, "install", target, receipt_path, pin=pin, result="installed",
                       changes=[{"kind": "directory", "path": str(target), "change": "created"}],
                       env_required=env_required), 0
    except (ModuleCommandError, FetchError, OSError) as exc:
        # Roll back only the exact checkout this transaction promoted.
        if promoted_identity is not None:
            try:
                current = _unredirected_directory(target)
                if current == promoted_identity:
                    verify_fetched_workspace_module(target, workspace, module_id, repository, pin)
                    if _tree_sha256(target) == tree_sha256:
                        force_rmtree(target)
            except (ModuleCommandError, FetchError, OSError):
                pass  # The changed or unverifiable tree is preserved for inspection.
        if isinstance(exc, ModuleCommandError):
            raise
        raise ModuleCommandError(f"Installation fehlgeschlagen: {exc}", exit_code=4) from exc
    finally:
        try:
            if _unredirected_directory(stage_root) == stage_identity:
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
    quarantine = Path(tempfile.mkdtemp(prefix=".ocean-module-remove-", dir=modules_root))
    quarantine_identity = _unredirected_directory(quarantine)
    quarantine_target = quarantine / "modules" / module_id
    (quarantine / "modules").mkdir()
    moved = False
    receipt_written = False
    try:
        if target.exists() or target.is_symlink():
            _validate_owned_placement(target=target, workspace=workspace, module_id=module_id, receipt=receipt)
            os.replace(target, quarantine_target)
            moved = True
        _unredirected_directory(quarantine_target)
        if _unredirected_directory(quarantine_target) != (
            receipt["placement_identity"]["device"], receipt["placement_identity"]["inode"]
        ):
            raise ModuleCommandError("Modul änderte sich während des Verschiebens; Inhalte bleiben erhalten.",
                                     exit_code=5, result="preserved")
        _assert_tree_has_no_reparse_points(quarantine_target)
        if _tree_sha256(quarantine_target) != receipt["tree_sha256"]:
            raise ModuleCommandError("Modul änderte sich während des Verschiebens; Inhalte bleiben erhalten.",
                                     exit_code=5, result="preserved")
        verify_fetched_workspace_module(
            quarantine_target, quarantine, module_id, repository, pin,
        )
        removed = dict(receipt)
        removed.pop("content_hash", None)
        removed["result"] = "removed"
        removed["removed_at"] = _now()
        removed["content_hash"] = _canonical_hash(removed)
        _write_receipt(receipt_path, removed)
        receipt_written = True
        force_rmtree(quarantine_target)
        return _report(module_id, "remove", target, receipt_path, pin=pin, result="removed",
                       changes=[{"kind": "directory", "path": str(target), "change": "removed"}]), 0
    except (ModuleCommandError, FetchError, OSError) as exc:
        if moved and quarantine_target.exists() and not target.exists():
            try:
                if _tree_sha256(quarantine_target) == receipt["tree_sha256"]:
                    os.replace(quarantine_target, target)
                    if receipt_written:
                        _write_receipt(receipt_path, receipt)
            except OSError:
                pass
        if isinstance(exc, ModuleCommandError):
            raise
        raise ModuleCommandError(f"Entfernen fehlgeschlagen: {exc}", exit_code=4) from exc
    finally:
        try:
            if not quarantine_target.exists() and _unredirected_directory(quarantine) == quarantine_identity:
                force_rmtree(quarantine)
        except (ModuleCommandError, OSError):
            pass


def execute_module_command(args: Any) -> tuple[dict[str, Any], int]:
    module_id = args.catalog_id
    action = args.module_action
    workspace_path = Path(os.path.abspath(args.workspace))
    safe_target_id = module_id if _safe_catalog_id(module_id) else "__invalid_catalog_id__"
    target = workspace_path / "modules" / safe_target_id
    receipt_path = workspace_path / RECEIPT_DIRNAME / f"{safe_target_id}.json"
    try:
        if action not in {"install", "remove"}:
            raise ModuleCommandError("Aktion muss install oder remove sein.", exit_code=2)
        if not _safe_catalog_id(module_id):
            raise ModuleCommandError("Ungültige Katalog-ID.", exit_code=2)
        workspace = workspace_path
        _assert_directory_chain(workspace)
        modules_root = workspace / "modules"
        _unredirected_directory(modules_root, allow_missing=True)
        receipt_root = workspace / RECEIPT_DIRNAME
        _unredirected_directory(receipt_root, allow_missing=True)
        if target.exists() or target.is_symlink():
            if target.is_symlink():
                raise ModuleCommandError("Modulziel ist ein Symlink oder Reparse-Point.", exit_code=7)
            _unredirected_directory(target)
        entry, pin, repository, _bindings = _verify_inputs(args, module_id)
        _check_workspace_locks(workspace)
        receipt = _read_receipt(receipt_path, module_id, f"modules/{module_id}")
        if action == "remove":
            if not (target.exists() or target.is_symlink()):
                if receipt is not None and receipt.get("result") == "removed":
                    return _report(module_id, action, target, receipt_path, pin=receipt["pin"]["value"],
                                   result="noop", message="Modul wurde bereits entfernt."), 0
                return _report(module_id, action, target, receipt_path, pin=pin, result="noop",
                               message="Zielverzeichnis ist nicht vorhanden."), 0
            if receipt is None or receipt.get("result") != "installed":
                return _report(module_id, action, target, receipt_path, pin=pin, result="preserved",
                               message="Kein gültiges eigenes Receipt; Inhalte bleiben erhalten.",
                               foreign_content=True), 5
            if _validate_owned_placement(target=target, workspace=workspace, module_id=module_id,
                                         receipt=receipt) is None:
                raise ModuleCommandError("Eigenes Placement konnte nicht bestätigt werden.", exit_code=5,
                                         result="preserved")
            if not args.apply:
                return _report(module_id, action, target, receipt_path, pin=receipt["pin"]["value"],
                               result="planned", changes=[{"kind": "directory", "path": str(target),
                                                           "change": "remove"}]), 0
            with _module_write_lock(workspace):
                _check_workspace_locks(workspace)
                report, code = _remove_apply(args, module_id, target, receipt_path, receipt)
                return report, code

        if not (target.exists() or target.is_symlink()):
            _unredirected_directory(workspace / "modules", allow_missing=True)
        if not args.apply:
            return _resolve_preview(args, module_id, action, target, receipt_path, pin, repository)
        with _module_write_lock(workspace):
            _check_workspace_locks(workspace)
            report, code = _install_apply(args, module_id, target, receipt_path, pin, repository)
            return report, code
    except ModuleCommandError as exc:
        return _report(module_id, action, target, receipt_path, pin=locals().get("pin"), result=exc.result,
                       message=str(exc), foreign_content=exc.result == "preserved"), exc.exit_code
    except Exception as exc:
        return _report(module_id, action, target, receipt_path, pin=locals().get("pin"), result="failed",
                       message=f"Modulaktion fail-closed abgebrochen: {type(exc).__name__}: {exc}"), 4


def module_input_defaults() -> dict[str, Path]:
    return {
        "component_bindings": DEFAULT_COMPONENT_BINDINGS,
        "source_pins": DEFAULT_SOURCE_PINS,
        "skills_registry": DEFAULT_SKILLS_REGISTRY,
    }
