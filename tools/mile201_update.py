"""``ocean update``: move an existing mile201 workspace to another recipe, or leave it as it was.

The new generation and its Python packages are fetched and checked while the old host keeps running.
Only then the host stops, ``tools/desktop_update.py`` swaps the generations under its journal, the
Python environment is rebuilt and the new host starts. Any failure puts everything back.
"""
from __future__ import annotations

import hashlib
import math
import os
import tempfile
from pathlib import Path
from typing import Any

from tools import desktop_update as promotion
from tools import ocean_lifecycle as lifecycle
from tools.fetch_place import is_git_sha
from tools.skill_role_receipt import PING, pingpong_revision, verify_pingpong_tree
from tools.install_binding import INSTALL_SCHEMA, binding_for_runtime
from tools.ocean_pyenv import (
    ENV_DIR, PyenvError, _base_python, _own_leftover, _read_receipt, download_wheels, ensure_env, module_sources,
    read_lock,
)


class OptionalModuleLoss(lifecycle.LifecycleError):
    """The candidate would drop an installed module before promotion."""

    def __init__(self, lost: list[str], unavailable: list[str], changed: list[str]) -> None:
        super().__init__("Update gestoppt. Bisher verfügbare Module würden fehlen: " + ", ".join(lost))
        self.report = {"status": "blocked", "changed": changed, "optional_unavailable": unavailable,
                       "would_lose": lost}


def _optional_state(plan: dict[str, Any], *, preview: bool = False) -> tuple[set[str], set[str]]:
    transaction = plan.get("transaction") or {}
    components = transaction.get("components", [])
    optional = {item["ref"] for item in components if item.get("requirement") == "optional"}
    resolved = {item["ref"] for item in components if item.get("status") == "resolved"}
    missing = set(transaction.get("optional_unavailable") or [])
    missing.update(item["ref"] for item in transaction.get("fetch", [])
                   if item.get("action") == "optional-unavailable")
    # A planned checkout has not yet been attempted. Only apply can establish
    # loss or recovery when the plan has no definitive availability signal.
    if not preview:
        missing.update(optional - resolved)
    return resolved, missing & {item["ref"] for item in components}


def _composition(plan: dict[str, Any]) -> tuple[Any, bool, dict[str, Any]]:
    """Composition id, whether it carries the shared GUI, and the pinned commit of every module."""
    components = plan["transaction"]["components"]
    revision = pingpong_revision(plan["transaction"])
    if (plan.get("runtime") or {}).get("id") != "mile201" or any(
        item.get("kind") not in {"module", "skill"} for item in components
    ):
        raise lifecycle.LifecycleError("'ocean update' gibt es nur für mile201-Zusammenstellungen, die aus Modulen und optional der PingPong-Rolle bestehen.")
    details = {item["ref"]: item.get("detail") or {} for item in components}
    # As in ocean_pyenv.module_sources, an unbound Git module can carry
    # its only commit pin in the first matching fetch record.
    fetches = plan["transaction"].get("fetch", [])
    pins = {}
    for ref, item in details.items():
        if ref == PING and revision:
            pins[ref] = revision
            continue
        pin = (item.get("binding") or {}).get("commit") or item.get("source_commit")
        if not pin and item.get("binding") is None:
            sha = next((
                entry["detail"].get("sha") for entry in fetches
                if isinstance(entry, dict) and entry.get("ref") == ref and isinstance(entry.get("detail"), dict)
            ), None)
            if is_git_sha(sha):
                pin = sha
        pins[ref] = pin
    return plan["composition"]["id"], any("archive_sha256" in item for item in details.values()), pins


def _verify_installed(workspace: Path, install: dict[str, Any], raw: bytes) -> None:
    """The workspace is ours and modules/ holds exactly the pinned content, so nothing foreign is replaced."""
    if binding_for_runtime(install, raw, workspace) is None or install.get("desktop_package") is not None:
        raise lifecycle.LifecycleError("Dieser Ordner ist keine auf diesem Rechner mit 'ocean up' eingerichtete Installation.")
    module_sources(workspace)
    components = install["plan"]["transaction"]["components"]
    pingpong_revision(install["plan"]["transaction"], workspace)
    bound = {Path(item["detail"]["local_path"]).name for item in components
             if item["kind"] == "module" and item.get("status") == "resolved"}
    foreign = sorted(entry.name for entry in (workspace / "modules").iterdir() if entry.name not in bound)
    if foreign:
        raise lifecycle.LifecycleError(
            f"In {workspace / 'modules'} liegt Inhalt, der nicht zur Installation gehört: {', '.join(foreign)}. "
            "Verschiebe ihn; es wurde nichts verändert."
        )


def _stage(
    stage: Path, *, modules_catalog: Path, options: dict[str, Any], launch: dict[str, Any], previous_bridge: dict[str, Any],
) -> tuple[Path, dict[str, Any]]:
    """Compose the new generation with the checks of ``up``, without starting it."""
    candidate = stage / "workspace"
    (stage / "profile").mkdir()
    transaction, _catalog, _digest = lifecycle._run_transaction_with_catalog_capture(
        modules_catalog=modules_catalog, transaction_options={
            **options, "workspace": candidate, "apply": True, "update_guard": stage / ".checkout-pending",
        },
    )
    pingpong_revision(transaction, candidate)
    plan = lifecycle.lifecycle_plan(transaction)
    lifecycle._assert_composition_complete(plan, candidate)
    manifest, lock = lifecycle.write_runtime_projection(candidate, transaction)
    if options["gui_archive"] is not None:
        paths = {name: str(options[name]) for name in
                 ("bundles_root", "system_manifest", "skills_registry", "source_pins", "component_bindings")
                 if options[name] is not None}
        registry, cache = (Path(previous_bridge[name]) if previous_bridge.get(name) else None
                           for name in ("policy_registry", "lock_cache"))
        bridge = lifecycle.build_bridge_config(
            {**paths, "modules_catalog": str(modules_catalog)}, transaction["components"], candidate, registry,
            lock_cache=cache,
        )
        lifecycle._write_json_private(candidate / "ocean.gui-bridge.json", bridge)
    lifecycle._write_json_atomic(candidate / lifecycle.INSTALL_STATE, {
        "schema": INSTALL_SCHEMA,
        "recorded_at": lifecycle._now(),
        "workspace": str(candidate.resolve(strict=True)),
        "binding": lifecycle.new_install_binding(),
        "runtime_launch": launch,
        "plan": plan,
        "projection": {"manifest": str(manifest), "lock": str(lock)},
    })
    return candidate, plan


def update_from_paths(
    *, workspace: Path, bundles_root: Path, system_manifest: Path, modules_catalog: Path,
    skills_registry: Path, source_pins: Path, component_bindings: Path | None = None,
    gui_archive: Path | None = None, gui_source_commit: str | None = None, gui_archive_sha256: str | None = None,
    lock: Path | None = None, lock_sha256: str | None = None, python: Path | None = None,
    skill_selection: str | None = None,
    wheelhouse: Path | None = None, health_timeout: float = lifecycle.DEFAULT_HEALTH_TIMEOUT, apply: bool = False,
) -> dict[str, Any]:
    if not (math.isfinite(health_timeout) and health_timeout > 0):
        raise lifecycle.LifecycleError("--health-timeout muss eine positive, endliche Zahl sein.", exit_code=2)
    if (lock is None) != (lock_sha256 is None):
        raise lifecycle.LifecycleError("--lock und --lock-sha256 gehören zusammen.", exit_code=2)
    workspace = workspace.resolve(strict=False)
    if not (workspace / lifecycle.INSTALL_STATE).is_file() and not (workspace / promotion.MILE201_PROFILE).is_dir():
        raise lifecycle.LifecycleError(f"In {workspace} ist nichts installiert; neu einrichten mit 'ocean up'.", exit_code=3)
    options = {
        "bundles_root": bundles_root, "system_manifest": system_manifest, "skills_registry": skills_registry,
        "source_pins": source_pins, "component_bindings": component_bindings, "gui_archive": gui_archive,
        "gui_source_commit": gui_source_commit, "gui_archive_sha256": gui_archive_sha256,
    }
    environment = {"lock_path": lock, "lock_sha256": lock_sha256, "python": python, "wheelhouse": wheelhouse}
    try:
        if not apply:
            return _update(workspace, modules_catalog, options, environment, health_timeout, apply=False, skill_selection=skill_selection)
        profile = workspace / promotion.MILE201_PROFILE
        profile.mkdir(mode=0o700, exist_ok=True)  # will hold a copy of the database
        promotion._physical_directory(profile, must_exist=True)
        with lifecycle._start_lock(profile):  # one update at a time, from the download to the last cleanup
            lifecycle.finish_interrupted_update(workspace)
            return _update(workspace, modules_catalog, options, environment, health_timeout, apply=True, skill_selection=skill_selection)
    except (promotion.DesktopUpdateError, PyenvError, OSError, KeyError, TypeError, ValueError) as exc:
        raise lifecycle.LifecycleError(f"Update nicht möglich: {exc}", exit_code=getattr(exc, "exit_code", 4)) from exc


def _checkout_pending(stage: Path) -> bool:
    """Only a definitely absent guard permits cleanup of an unfinished transaction."""
    try:
        (stage / ".checkout-pending").lstat()
    except FileNotFoundError:
        return False
    except OSError:
        return True
    return True


def _update(
    workspace: Path, modules_catalog: Path, options: dict[str, Any], environment: dict[str, Any],
    health_timeout: float, *, apply: bool, skill_selection: str | None = None,
) -> dict[str, Any]:
    profile = workspace / promotion.MILE201_PROFILE
    journal = profile / promotion.JOURNAL_NAME
    if journal.exists():
        raise lifecycle.LifecycleError("Ein unterbrochenes Update ist offen; 'ocean start' oder 'ocean update --apply' bereinigt es.")
    install, raw = lifecycle._read_json_snapshot(workspace / lifecycle.INSTALL_STATE)
    composition_id, has_gui, old_pins = _composition(install["plan"])
    _verify_installed(workspace, install, raw)
    if has_gui != (options["gui_archive"] is not None):
        raise lifecycle.LifecycleError(
            "Die Installation hat eine Oberfläche; gib --gui-archive, --gui-source-commit und --gui-archive-sha256 an."
            if has_gui else "Die Installation hat keine Oberfläche; 'ocean update' fügt keine hinzu.", exit_code=3,
        )
    env_dir = workspace / ENV_DIR
    if os.path.lexists(env_dir):
        if environment["lock_path"] is None:
            raise lifecycle.LifecycleError(
                "Die Installation hat eine eigene Python-Umgebung; gib --lock und --lock-sha256 des neuen Rezepts an.", exit_code=3,
            )
        if _read_receipt(env_dir) is None and not _own_leftover(env_dir):
            raise lifecycle.LifecycleError(f"{env_dir} stammt nicht von 'ocean env'; es wurde nichts verändert.")
        if environment["python"] is None and _read_receipt(env_dir) is not None:
            environment = {**environment, "python": _base_python(env_dir)}
    if environment["lock_path"] is not None:
        read_lock(environment["lock_path"], environment["lock_sha256"])

    prefix = f".ocean-update-{hashlib.sha256(str(workspace).encode('utf-8')).hexdigest()[:12]}-"

    available, old_missing = _optional_state(install["plan"])
    # The installed modules passed _verify_installed. A stale warning in
    # their report cannot authorize dropping a verified checkout.
    old_missing -= available

    def changes(plan: dict[str, Any]) -> dict[str, Any]:
        new_id, _gui, new_pins = _composition(plan)
        if new_id != composition_id:
            raise lifecycle.LifecycleError(f"Das Rezept beschreibt '{new_id}', installiert ist '{composition_id}'.")
        resolved, missing = _optional_state(plan, preview=not apply)
        difference = old_pins.keys() ^ new_pins.keys()
        difference.update(ref for ref in old_pins.keys() & new_pins.keys() if old_pins[ref] != new_pins[ref])
        # Removed declarations are recipe changes, not failed fetches.
        lost = available & missing
        recovered = (resolved - missing) & old_missing
        changed = sorted(difference | lost | recovered)
        if apply and lost:
            raise OptionalModuleLoss(sorted(lost), sorted(missing | lost), changed)
        report: dict[str, Any] = {"changed": changed}
        old, new = old_pins.get(PING), new_pins.get(PING)
        expected = "pingpong" if new else "none"
        if new and not old:
            try:
                verify_pingpong_tree(workspace / "skills" / "pingpong", None)
            except (OSError, ValueError) as exc:
                raise lifecycle.LifecycleError("Fremdes oder umgeleitetes Ziel für skill:pingpong.") from exc
        if old != new:
            report["skill_change"] = {"previous": old, "next": new, "confirm": expected}
        if (skill_selection is not None or (apply and old != new)) and skill_selection != expected:
            raise lifecycle.LifecycleError(
                f"Prüfe die Vorschau für skill:pingpong und bestätige mit --skill-selection {expected}.", exit_code=3,
            )
        if missing:
            report["optional_unavailable"] = sorted(missing)
        return report

    if not apply:
        plan = lifecycle.plan_from_paths(
            modules_catalog=modules_catalog, workspace=workspace.parent / f"{prefix}plan", **options,
        )
        return {"status": "planned", "workspace": str(workspace), **changes(plan), "plan": plan}

    # Left behind by a kill before the journal existed. A backup with items is a replaced version nobody could archive.
    for leftover in [*workspace.parent.glob(prefix + "*"), *profile.glob(".update-backup-*")]:
        # The child may have left an unverified checkout. Never rely on
        # successfully writing a retention notice after the failure.
        if _checkout_pending(leftover):
            continue
        if not any(leftover.glob("item-*")):
            promotion.discard(leftover)
    bridge = lifecycle._read_json(workspace / "ocean.gui-bridge.json", missing={})
    # A later 'ocean start --port' is the endpoint in use; its record moves away with the old generation.
    launch = lifecycle._read_json(workspace / lifecycle.RUNTIME_SPEC, missing={}).get("bind") or install["runtime_launch"]
    receipt_sha256 = hashlib.sha256(raw).hexdigest()

    def build_environment() -> None:
        current = lifecycle._read_json(workspace / lifecycle.INSTALL_STATE)
        pingpong_revision(current["plan"]["transaction"], workspace)
        if environment["lock_path"] is not None:
            ensure_env(workspace, apply=True, **environment)

    stage = Path(tempfile.mkdtemp(prefix=prefix, dir=workspace.parent))
    candidate_ready = False
    preserve_stage = False
    try:
        candidate, plan = _stage(
            stage, modules_catalog=modules_catalog, options=options, launch=launch, previous_bridge=bridge,
        )
        # Only _stage's successful return proves the report, composition,
        # projection and install record were all accepted.
        candidate_ready = True
        difference = changes(plan)
        if environment["lock_path"] is not None:
            ensure_env(candidate, **environment)  # dry run: lock, build requirements, interpreter, module pins
            if environment["wheelhouse"] is None:
                environment = {**environment, "wheelhouse": download_wheels(
                    stage / "wheels", environment["lock_path"], environment["lock_sha256"], python=environment["python"],
                )}
        else:
            module_sources(candidate)
        was_running = lifecycle.status_for_workspace(workspace)["runtime"]["control"] == "running"
        try:
            with lifecycle._start_lock(workspace):
                promotion._assert_runtime_stopped(workspace, receipt_sha256)
            _verify_installed(workspace, install, raw)
            result = promotion.promote_staged_generation(
                workspace=workspace, candidate_workspace=candidate, profile=profile,
                candidate_profile=stage / "profile", expected_previous_receipt_sha256=receipt_sha256,
                health_timeout=health_timeout, mile201=True,
                before_start=build_environment,
                # A deadline too short for the new host must not keep the old one from coming back.
                start_previous_after_rollback=lambda: lifecycle._start_installed_runtime_locked(
                    workspace, health_timeout=max(health_timeout, lifecycle.DEFAULT_HEALTH_TIMEOUT),
                ),
            )
        except BaseException:
            if was_running and not journal.exists():  # stopped, but nothing moved
                lifecycle.start_installed_runtime(workspace)
            raise
        status = "rolled-back" if result.get("update_rolled_back") else "updated"
        if status == "rolled-back":
            difference = {"changed": []}
            if old_missing:
                difference["optional_unavailable"] = sorted(old_missing)
        return {**result, "status": status, **difference}
    except lifecycle.LifecycleError as exc:
        preserve_stage = exc.preserve_workspace
        if not candidate_ready and not preserve_stage and _checkout_pending(stage):
            preserve_stage = True
            raise lifecycle.LifecycleError(
                f"{exc}\nUpdate-Kandidat zur Prüfung erhalten. Fundort: {stage}",
                exit_code=exc.exit_code, preserve_workspace=True,
            ) from exc
        raise
    finally:
        # Interrupts, I/O errors and incomplete child output need no parsed
        # report to protect an armed candidate.
        if (not preserve_stage and (candidate_ready or not _checkout_pending(stage))
                and stage.exists() and not journal.exists()):
            promotion.discard(stage)
