#!/usr/bin/env python3
"""Single-command entry point chaining Resolve -> Verify -> Fetch/Place ->
Activate for one skeleton ring or a complete system manifest
(architecture/INSTALLER-TARGET.md's four-step model,
plus Roll back as a separate `--rollback` mode). This is the "ocean-dev up"
item of the OCEAN build plan (Section 5; kept in the private recipe repository).

Composition, not re-implementation: Resolve/Verify reuse
tools/resolve_bundles.py's own tested functions directly (load_bundle_selection,
verify_bundle, expand_components, merge_components,
resolve_module, resolve_skill, resolve_access_surface, apply_activation_check)
-- this file does not wrap resolve_bundles.main() or duplicate its logic, it
imports the pieces and owns its own reporting/exit codes on top of them, so a
failed Verify still stops the run before any write, exactly as it does there.

SAFETY -- read before changing defaults:
  - Dry-run is the default. Technical targets remain unchanged unless --apply
    is given. Package measurements coordinate with a target mutex outside the
    environment and consume temporary pinned artifact snapshots, matching the
    pilot installer's own --dry-run-first convention
    (sovereign-private/_dev/pilot/install_sovereign.py) and the explicit
    instruction this was built under.
  - --skills-dir NEVER defaults to a host's real, live skill directory
    (e.g. ~/.claude/skills). The default is <workspace>/skills -- a sandbox
    that starts empty. Activating into a *real* host's live skills directory
    is only possible by passing --skills-dir explicitly; this tool will not
    do it on its own, so a build/test run of this file can never silently
    add or remove skills the running agent actually uses. See
    tools/host_adapters.py's module docstring for the full reasoning.
  - --workspace (module clones, skills sandbox, activation log) defaults to
    ~/ocean-dev -- outside OneDrive on every host that follows the same
    convention as the Mac Studio compute policy (nothing long-lived goes
    into an OneDrive-synced path).
  - Every write this script performs when --apply is given is logged to
    --activation-log (default <workspace>/ocean-dev.activation-log.json).
    `--rollback <that file>` undoes exactly those entries, in reverse order,
    and nothing else -- it does not guess at what else might need undoing.

Usage:
    python tools/ocean_dev.py --bundles-root <path> [--ring 1|2|all]
        [--workspace <dir>] [--skills-dir <dir>] [--skill-host claude-code]
        [--apply] [--json] [--report <path>] [--activation-log <path>]

    python tools/ocean_dev.py --bundles-root <path-to-recipe-projection>
        --system-manifest <path-to-system.v1.json> [--workspace <dir>]

    python tools/ocean_dev.py --rollback <path-to-activation-log.json>
        [--workspace <dir>] [--skills-dir <dir>] [--skill-host claude-code]

Exit codes: 0 = success (including "nothing to do"). 2 = Verify failed
(a bundle hash check did not pass). 3 = skeleton/manifest could not be read.
4 = at least one Fetch or Activate action failed after Verify passed.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import sys
import tempfile
from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

from bach_catalog_handoff import (  # noqa: E402
    STAGE_LEFT_WARNING,
    UNPINNED_CATALOG_WARNING,
    CatalogHandoffError,
    parse_catalog,
    read_catalog_bytes,
)
from fetch_place import (  # noqa: E402
    FetchError, FetchOutcome, _unredirected_directory_identity, force_rmtree, place_gui_release,
    checkout_failure_message, existing_checkout_reason, plan_and_fetch, preserves_checkout,
)
from gui_release import GuiReleaseError, verify_gui_archive  # noqa: E402
from host_adapters import known_adapters  # noqa: E402
from repository_renames import canonical_provider_url  # noqa: E402
from python_packages import (  # noqa: E402
    PackageError,
    apply_package_plan,
    bounded_json,
    inspect_package_recovery,
    package_target_state,
    package_transaction,
    preflight_package_rollback,
    prepare_package_plan,
    reconcile_package_receipt,
    rollback_package_plan,
    validate_package_plan,
    verify_package_receipt,
)
from python_packages import (
    _atomic as package_write_artifact,
)
from python_packages import (
    _json_bytes as package_json_bytes,
)
from python_packages import (
    canonical_hash as package_hash,
)
from resolve_bundles import (  # noqa: E402
    DEFAULT_COMPONENT_BINDINGS,
    DEFAULT_MODULES_CATALOG,
    DEFAULT_SKILLS_REGISTRY,
    ResolvedComponent,
    ResolveError,
    apply_activation_check,
    component_bindings_summary,
    expand_components,
    load_bundle_selection,
    load_component_bindings,
    merge_components,
    resolve_access_surface,
    resolve_module,
    resolve_skill,
    verify_bundle,
)
import skill_role_receipt as role_skill  # noqa: E402
from skill_role_receipt import bind_skill_roles  # noqa: E402
from source_pins import SourcePinError, SourcePinVerification, verify_source_pins  # noqa: E402

DEFAULT_WORKSPACE = Path.home() / "ocean-dev"


class ActivationLogError(RuntimeError):
    """An existing rollback ledger is unreadable or conflicts with new writes."""


def expected_component_scope(value: str | None) -> set[str] | None:
    if value is None:
        return None
    try:
        refs = json.loads(value)
    except ValueError as exc:
        raise ResolveError("expected component scope must be a JSON array") from exc
    if not isinstance(refs, list) or any(not isinstance(ref, str) or ":" not in ref
        or not all(ref.split(":", 1)) or "*" in ref or any(char.isspace() for char in ref) for ref in refs):
        raise ResolveError("expected component scope must contain exact typed references, without wildcards")
    if len(set(refs)) != len(refs):
        raise ResolveError("expected component scope contains duplicate references")
    return set(refs)


def assert_component_scope(components: list[Any], expected: set[str] | None, *, gui_release: bool) -> set[str]:
    observed = {component.ref for component in components}
    if gui_release:
        observed.add("module:ellmos-system-gui")
    if expected is not None and observed != expected:
        raise ResolveError("fresh resolved component scope differs from the approved full selection: "
                           f"unexpected={sorted(observed - expected)}, missing={sorted(expected - observed)}")
    return observed


def _skills_source_root(skills_registry: Path) -> Path:
    """`components.json`'s own `path` field is relative to the registry's
    grandparent directory (verified empirically: entry path
    "skills/assist/buero/SKILL.md" resolves under
    .../.AI/.SKILLS/skills/assist/buero/SKILL.md, i.e. one level above
    the `registry/` directory that components.json itself lives in --
    checked against the real file on disk before writing this, the same
    empirical-first discipline resolve_bundles.py's component-ref nesting
    comment describes)."""
    return skills_registry.parent.parent


def resolve_and_verify(
    args: argparse.Namespace,
    *,
    source_pin_verification: SourcePinVerification | None = None,
    verified_skills_registry: dict[str, Any] | None = None,
    catalog: dict[str, Any] | None = None,
) -> tuple[list[Any], list[Any], str, dict[str, str] | None, dict[str, Any]]:
    """Runs Resolve + Verify via resolve_bundles.py's own functions. Returns
    (verifications, components, selection, composition metadata, component
    bindings). Raises
    ResolveError (caller maps to exit 3) or returns with an unresolved Verify
    (caller checks .ok and exits 2)."""
    refs, selection, composition_metadata = load_bundle_selection(
        skeleton_path=args.skeleton,
        system_path=args.system_manifest,
        ring=args.ring,
    )
    component_bindings = load_component_bindings(args.component_bindings)
    # Private desktop pins describe the registry itself. Only marker supplies
    # a second overlay, and --no-component-bindings consumes no overlay at all.
    if (source_pin_verification is not None and source_pin_verification.separate_marker_overlay
            and args.component_bindings is not None):
        expected = source_pin_verification.module_binding_hash(args.bundles_root, args.component_bindings)
        if component_bindings.get("content_hash") != expected:
            raise ResolveError("Module bindings do not match the pinned marker recipe")

    verifications = []
    component_lists = []
    for bundle_ref in refs:
        result, manifest = verify_bundle(bundle_ref, args.bundles_root)
        verifications.append(result)
        if result.ok and manifest is not None:
            component_lists.append(expand_components(
                manifest, bundle_ref["ref"], profile=bundle_ref.get("profile"),
            ))

    if not all(v.ok for v in verifications):
        return verifications, [], selection, composition_metadata, component_bindings

    components = merge_components(component_lists)
    if composition_metadata and (composition_metadata.get("id") == "marker"
                                 or any(c.ref == "module:mile201" for c in components)):
        skills = [c for c in components if c.kind == "skill"]
        selected = len(refs) == 1 and refs[0].get("profile") == role_skill.PROFILE
        if selected or skills:
            if (not selected or not manifest or manifest.get("default_profile") == role_skill.PROFILE
                    or len(skills) != 1 or skills[0].ref != role_skill.PING or skills[0].requirement != "optional"):
                raise ResolveError("skill:pingpong benötigt die ausdrückliche Profilwahl roles-pingpong.")
            composition_metadata["skill_profile"] = role_skill.PROFILE
    for comp in components:
        if comp.kind == "module":
            resolve_module(comp, args.modules_catalog, component_bindings, catalog=catalog)
        elif comp.kind == "skill":
            resolve_skill(comp, args.skills_registry, verified_skills_registry)
        elif comp.kind == "access_surface":
            resolve_access_surface(comp)
        else:
            comp.status = "unresolved"
            comp.detail = {"reason": f"unknown component kind: {comp.kind!r}"}
    return verifications, components, selection, composition_metadata, component_bindings


def activate_skills(components: list[Any], adapter: Any, skills_source_root: Path, apply: bool) -> list[dict[str, Any]]:
    """Write-side Activate for every skill: Resolve status must be "resolved"
    AND the read-only activation check (apply_activation_check, run by the
    caller before this) must say not-present -- present already means
    "nothing to do", which activate_skill() would independently also decide
    (never overwrite), but skipping here avoids attempting a copy this run
    already knows is a no-op."""
    outcomes: list[dict[str, Any]] = []
    for comp in components:
        if comp.kind != "skill" or comp.status != "resolved":
            continue
        act = comp.detail.get("activation")
        if act and act.get("present"):
            outcomes.append({"ref": comp.ref, "action": "skipped-already-present", "detail": {}})
            continue
        name = comp.ref.split(":", 1)[1]
        rel_path = comp.detail.get("path")
        if not rel_path:
            outcomes.append({"ref": comp.ref, "action": "failed", "detail": {"reason": "no path in registry entry"}})
            continue
        source_dir = (skills_source_root / rel_path).parent
        result = adapter.activate_skill(name, source_dir, apply=apply)
        entry = result.as_dict()
        entry["ref"] = comp.ref
        outcomes.append(entry)
    return outcomes


def required_component_preflight(
    components: list[Any], fetch_outcomes: list[Any], activate_outcomes: list[dict[str, Any]],
    *, package_refs: set[str] | None = None,
) -> list[dict[str, str]]:
    """Reject an apply plan that cannot resolve every required installable component.

    A required module may still have Resolve status ``unresolved`` while its
    pinned Fetch/Place is correctly planned. Access surfaces are declarations
    and are intentionally never fetched.
    """
    package_refs = package_refs or set()
    fetch_by_ref = {outcome.ref: outcome.action for outcome in fetch_outcomes}
    activate_by_ref = {outcome.get("ref"): outcome.get("action") for outcome in activate_outcomes}
    blockers: list[dict[str, str]] = []
    allowed_module_actions = {
        "planned", "present", "present-in-workspace", "present-pinned-provider", "placed",
    }
    allowed_skill_actions = {"planned", "skipped-already-present", "activated", "skipped-exists"}

    for component in components:
        if component.requirement != "required":
            continue
        if component.kind == "module":
            if component.ref in package_refs:
                continue
            action = fetch_by_ref.get(component.ref)
            if action not in allowed_module_actions:
                blockers.append({"ref": component.ref, "kind": "module", "reason": action or "missing-fetch-plan"})
        elif component.kind == "skill":
            action = activate_by_ref.get(component.ref)
            if component.status != "resolved" or action not in allowed_skill_actions:
                blockers.append({
                    "ref": component.ref, "kind": "skill",
                    "reason": action or ("unresolved" if component.status != "resolved" else "missing-activation-plan"),
                })
        elif component.kind != "access_surface":
            blockers.append({"ref": component.ref, "kind": component.kind, "reason": "unsupported-required-kind"})
    return blockers


def _read_activation_log_entries(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ActivationLogError(f"existing activation log is unreadable: {path}: {exc}") from exc
    if not isinstance(value, dict) or value.get("schema") != "ellmos.open-ocean-activation-log.v1":
        raise ActivationLogError(f"existing activation log has an unsupported schema: {path}")
    entries = value.get("entries")
    if not isinstance(entries, list) or any(not isinstance(entry, dict) for entry in entries):
        raise ActivationLogError(f"existing activation log entries are invalid: {path}")
    seen: dict[tuple[Any, Any], str] = {}
    for index, entry in enumerate(entries):
        identity = (entry.get("type"), entry.get("ref"))
        dest = entry.get("dest")
        if (
            identity[0] not in {"module", "skill", "python-packages"}
            or not isinstance(identity[1], str)
            or not isinstance(dest, str)
            or not dest
        ):
            raise ActivationLogError(f"existing activation log entry {index} is invalid: {path}")
        prior = seen.get(identity)
        if prior is not None and prior != dest:
            raise ActivationLogError(
                f"existing activation log has conflicting destinations for {identity[1]}"
            )
        if prior is not None:
            raise ActivationLogError(f"existing activation log duplicates {identity[1]}")
        seen[identity] = dest
    return [dict(entry) for entry in entries]


def _activation_log_entries(
    module_outcomes: list[Any],
    skill_outcomes: list[dict[str, Any]],
    *,
    module_actions: frozenset[str],
    skill_actions: frozenset[str],
) -> list[dict[str, Any]]:
    entries: list[dict[str, Any]] = []
    for o in module_outcomes:
        if o.action in module_actions:
            resolved_dest = Path(o.detail["dest"]).resolve(strict=False)
            entries.append({
                "type": "module",
                "ref": o.ref,
                "id": resolved_dest.name,
                "dest": str(resolved_dest),
            })
    for o in skill_outcomes:
        if o["action"] in skill_actions:
            entries.append({
                "type": "skill",
                "ref": o["ref"],
                "id": o["skill_name"],
                "dest": str(Path(o["detail"]["dest"]).resolve(strict=False)),
            })
    return entries


def _merge_activation_log_entries(
    existing: list[dict[str, Any]],
    entries: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    if not entries:
        return list(existing)
    merged = list(existing)
    by_identity = {(entry["type"], entry["ref"]): entry for entry in merged}
    for entry in entries:
        identity = (entry["type"], entry["ref"])
        prior = by_identity.get(identity)
        if prior is not None:
            prior_dest = Path(str(prior.get("dest"))).resolve(strict=False)
            entry_dest = Path(str(entry.get("dest"))).resolve(strict=False)
            if prior_dest != entry_dest or prior.get("id") != entry.get("id"):
                raise ActivationLogError(
                    f"activation log destination conflicts with prior entry for {entry['ref']}"
                )
            if identity[0] == "python-packages":
                if any(prior.get(key) != entry.get(key) for key in
                       ("package_plan_hash", "component_refs", "receipt")):
                    raise ActivationLogError("package transaction identity conflicts with prior entry")
                prior.update(entry)
            continue
        merged.append(entry)
        by_identity[identity] = entry
    return merged


def preflight_activation_log(
    path: Path,
    module_outcomes: list[Any],
    skill_outcomes: list[dict[str, Any]],
) -> None:
    """Validate prospective receipts before their corresponding writes."""
    existing = _read_activation_log_entries(path)
    prospective = _activation_log_entries(
        module_outcomes,
        skill_outcomes,
        module_actions=frozenset({"planned"}),
        skill_actions=frozenset({"planned"}),
    )
    _merge_activation_log_entries(existing, prospective)


def write_activation_log(path: Path, module_outcomes: list[Any], skill_outcomes: list[dict[str, Any]],
                         package_entry: dict[str, Any] | None = None) -> None:
    existing = _read_activation_log_entries(path)
    entries = _activation_log_entries(
        module_outcomes,
        skill_outcomes,
        # "placed" (fetch_place._place_resolved_module) copies an unbound
        # module into the workspace exactly like a "fetched" one -- it must
        # be rollback-able the same way, or `--rollback` silently leaves
        # those directories behind despite promising to undo every write
        # this ran (T-20260903-113508213 Blocker 2).
        # "present-in-workspace" is verified without taking rollback ownership.
        module_actions=frozenset({"fetched", "placed"}),
        skill_actions=frozenset({"activated"}),
    )
    if package_entry is not None:
        entries.append(package_entry)
    if not entries:
        return
    merged = _merge_activation_log_entries(existing, entries)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(
        json.dumps(
            {"schema": "ellmos.open-ocean-activation-log.v1", "entries": merged},
            indent=2,
            ensure_ascii=False,
        ) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def _safe_leaf_id(value: Any) -> bool:
    return isinstance(value, str) and bool(value) and value not in {".", ".."} and "/" not in value and "\\" not in value


def do_rollback(log_path: Path, adapter: Any, workspace: Path, *, expected_components: set[str] | None = None,
                package_plan: dict[str, Any] | None = None, package_recovery: dict[str, Any] | None = None, emitter=print) -> int:
    if not log_path.is_file():
        emitter(f"ERROR: activation log not found: {log_path}", file=sys.stderr)
        return 3
    try:
        log = json.loads(log_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        emitter(f"ERROR: invalid activation log {log_path}: {exc}", file=sys.stderr)
        return 4
    if not isinstance(log, dict) or log.get("schema") != "ellmos.open-ocean-activation-log.v1":
        emitter(f"ERROR: unsupported or missing activation-log schema in {log_path}", file=sys.stderr)
        return 4
    entries = log.get("entries")
    if not isinstance(entries, list):
        emitter(f"ERROR: activation-log entries must be a list in {log_path}", file=sys.stderr)
        return 4
    if expected_components is not None and any(not isinstance(entry, dict) or not isinstance(entry.get("ref"), str)
                                               or entry["ref"] not in expected_components for entry in entries):
        emitter("ERROR: rollback log contains components outside the approved scope", file=sys.stderr)
        return 4

    # Validate every entry and every target before the first deletion. A
    # malformed or replayed log therefore cannot produce a partial rollback.
    operations: list[tuple[str, str, str, Path]] = []
    for index, entry in enumerate(entries):
        if not isinstance(entry, dict):
            emitter(f"ERROR: activation-log entry {index} is not an object", file=sys.stderr)
            return 4
        entry_type = entry.get("type")
        ref = entry.get("ref")
        raw_dest = entry.get("dest")
        if not isinstance(raw_dest, str) or not raw_dest:
            emitter(f"ERROR: activation-log entry {index} has no valid destination", file=sys.stderr)
            return 4
        logged_dest = Path(raw_dest).resolve(strict=False)
        if entry_type == "skill":
            skill_id = entry.get("id")
            if not _safe_leaf_id(skill_id) or ref != f"skill:{skill_id}":
                emitter(f"ERROR: invalid skill rollback entry {index}: {entry!r}", file=sys.stderr)
                return 4
            configured_dest = (adapter.skills_dir / skill_id).resolve(strict=False)
            if logged_dest != configured_dest:
                emitter(
                    f"ERROR: skill {skill_id} logged destination {logged_dest} does not match configured target {configured_dest}",
                    file=sys.stderr,
                )
                return 4
            operations.append(("skill", ref, skill_id, logged_dest))
        elif entry_type == "module":
            if not isinstance(ref, str) or not ref.startswith("module:"):
                emitter(f"ERROR: invalid module rollback entry {index}: {entry!r}", file=sys.stderr)
                return 4
            ref_module_id = ref.removeprefix("module:")
            logged_module_id = entry.get("id", Path(raw_dest).name)
            if not _safe_leaf_id(ref_module_id) or not _safe_leaf_id(logged_module_id):
                emitter(
                    f"ERROR: unsafe module id in rollback entry {index}: ref={ref_module_id!r}, id={logged_module_id!r}",
                    file=sys.stderr,
                )
                return 4
            if logged_module_id.casefold() != ref_module_id.casefold():
                emitter(
                    f"ERROR: module rollback entry {index} id {logged_module_id!r} does not match ref {ref!r}",
                    file=sys.stderr,
                )
                return 4
            configured_dest = (workspace / "modules" / logged_module_id).resolve(strict=False)
            if logged_dest != configured_dest:
                emitter(
                    f"ERROR: module {ref} logged destination {logged_dest} does not match workspace target {configured_dest}",
                    file=sys.stderr,
                )
                return 4
            operations.append(("module", ref, logged_module_id, logged_dest))
        elif entry_type == "python-packages":
            try:
                _package_receipt_entry(entry, package_plan, log_path, expected_components)
                preflight_package_rollback(package_plan, _package_receipt_path(log_path), expected_components,
                                           recovery=package_recovery)
            except (PackageError, OSError, ValueError, KeyError, TypeError) as exc:
                emitter(f"ERROR: package rollback preflight failed: {type(exc).__name__}", file=sys.stderr)
                return 4
            operations.append(("python-packages", ref, entry["id"], logged_dest))
        else:
            emitter(f"ERROR: unknown activation-log entry type at index {index}: {entry_type!r}", file=sys.stderr)
            return 4

    failures = 0
    for entry_type, ref, component_id, dest in reversed(operations):
        if entry_type == "skill":
            result = adapter.rollback_activate_skill(component_id, expected_dest=dest)
            emitter(f"  [{'OK' if result.action == 'rolled-back' else 'FAIL'}] skill {component_id}: {result.action} ({result.detail})")
            failures += int(result.action != "rolled-back")
        elif entry_type == "python-packages":
            try:
                result = rollback_package_plan(package_plan, _package_receipt_path(log_path), expected_components,
                                               recovery=package_recovery)
                emitter(f"  [OK] python-packages {ref}: {result['status']}")
            except (PackageError, OSError, ValueError, KeyError, TypeError) as exc:
                emitter(f"  [FAIL] python-packages {ref}: {type(exc).__name__}")
                failures += 1
        else:
            if dest.is_symlink():
                emitter(f"  [FAIL] module {ref}: refusing to remove symlink {dest}")
                failures += 1
                continue
            if not dest.is_dir():
                emitter(f"  [FAIL] module {ref}: {dest} not found (already rolled back?)")
                failures += 1
                continue
            try:
                force_rmtree(dest)
            except OSError as exc:
                emitter(f"  [FAIL] module {ref}: could not remove {dest}: {exc}")
                failures += 1
                continue
            if dest.exists() or dest.is_symlink():
                emitter(f"  [FAIL] module {ref}: target remains after rollback: {dest}")
                failures += 1
            else:
                emitter(f"  [OK] module {ref}: removed {dest}")
    return 4 if failures else 0


def _package_receipt_path(log_path: Path) -> Path:
    # One atomic journal owns both legacy placements and the package state.
    return log_path


def _package_entry(plan: dict[str, Any]) -> dict[str, Any]:
    return {"type": "python-packages", "ref": plan["component_refs"][0],
            "id": plan["request"]["profile_id"], "dest": plan["environment"]["venv"],
            "package_plan_hash": plan["content_hash"], "component_refs": plan["component_refs"]}


def _package_receipt_entry(entry, plan, log_path, components) -> None:
    if not isinstance(plan, dict) or components is None:
        raise PackageError("exact package plan and component scope required")
    expected = _package_entry(plan)
    if set(entry) != set(expected) | {"transaction"} \
            or {key: entry[key] for key in expected} != expected \
            or not isinstance(entry.get("transaction"), dict) \
            or not set(plan["component_refs"]).issubset(components):
        raise PackageError("activation log package/receipt binding differs")


def _verify_package_activation(plan, log_path, components) -> dict[str, Any]:
    entries = [entry for entry in _read_activation_log_entries(log_path)
               if entry["type"] == "python-packages"]
    if len(entries) != 1:
        raise PackageError("one exact package activation entry required")
    _package_receipt_entry(entries[0], plan, log_path, components)
    return verify_package_receipt(plan, _package_receipt_path(log_path), components)


def _package_component_bindings(plan, components) -> None:
    by_ref = {component.ref: component for component in components}
    for wheel in plan["wheels"]:
        if wheel["source_kind"] == "distribution-release":
            continue
        component = by_ref.get(wheel["component_ref"])
        binding = component.detail.get("binding") if component is not None else None
        if (not binding or binding.get("commit") != wheel["source_commit"]
                or canonical_provider_url(binding.get("repository", "")).rstrip("/").removesuffix(".git").casefold()
                != canonical_provider_url(wheel["source_repository"]).rstrip("/").removesuffix(".git").casefold()
                or component.detail.get("catalog_repository_matches_binding") is not True):
            raise PackageError("wheel source declaration differs from native exact component binding")


def render_text(report: dict[str, Any]) -> str:
    lines = [f"ocean-dev up -- ring {report['ring']} -- {'APPLY' if report['apply'] else 'DRY-RUN'}", ""]
    if "source_pins" in report:
        source_pins = report["source_pins"]
        lines.extend([
            f"Source pins: {source_pins['status']} "
            f"(recipe {source_pins['recipe']['commit'][:12]}, "
            f"registry {source_pins['skills_registry']['sha256'][:12]})",
            "",
        ])
    if "composition" in report:
        composition = report["composition"]
        lines.extend([
            f"Composition: {composition['mode']} {composition['id']} "
            f"({composition['schema']})",
            "",
        ])
    v = report["verify"]
    lines.append(f"Verify: {v['bundles_checked']} bundle(s), all_ok={v['all_ok']}")
    for r in v["results"]:
        lines.append(f"  [{'OK' if r['ok'] else 'FAIL'}] {r['bundle_ref']}")
    lines.append("")
    lines.append(f"Fetch+Place ({len(report['fetch'])} module component(s)):")
    for o in report["fetch"]:
        reason = None
        if o["detail"].get("never_overwritten") and o["action"] in ("failed", "skipped-present-in-workspace"):
            reason = existing_checkout_reason(o["detail"].get("reason")) + ". No cleanup attempted."
            dest = o["detail"].get("dest")
            if isinstance(dest, str) and dest.isprintable() and "://" not in dest and ".." not in Path(dest).parts:
                reason += f" Inspect {dest} before retrying."
        elif o["action"] == "failed" and o["detail"].get("phase") == "provider-verification":
            reason = "Provider verification failed. No cleanup attempted. Check the target folder before retrying."
        if o["detail"].get("cleanup") == "preserved-checkout":
            phase = o["detail"].get("phase", "staging")
            reason = f"{checkout_failure_message(phase)}. No cleanup attempted."
            if o["detail"].get("dest"):
                reason += f" Inspect {o['detail']['dest']} before retrying."
        elif o["detail"].get("phase") == "staging":
            reason = "Cannot create staging directory."
        lines.append(f"  [{o['action']:>26}] {o['ref']}" + (f" — {reason}" if reason else ""))
    lines.append("")
    lines.append(f"Activate ({len(report['activate'])} skill component(s)), host={report['host']}, target={report['skills_dir']}:")
    for o in report["activate"]:
        lines.append(f"  [{o['action']:>26}] {o['ref']}")
    return "\n".join(lines)


def _check_stage_entries(stage: Path) -> list[Path]:
    """Reject links and Windows reparse points before path-based tree removal. Returns the read-only files."""
    read_only = []
    pending = [stage]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                info = entry.stat(follow_symlinks=False)
                if (stat.S_ISLNK(info.st_mode)
                        or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                    raise FetchError("redirected staging entry")
                if stat.S_ISDIR(info.st_mode):
                    pending.append(Path(entry.path))
                elif getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_READONLY:
                    read_only.append(Path(entry.path))
    return read_only


def _stage_sources(
    stack: ExitStack, components: list[ResolvedComponent], catalog: Path | dict[str, Any],
    prospective: list[FetchOutcome],
) -> dict[str, FetchOutcome]:
    """Fetch once into a disposable workspace. Never give it activation or rollback ownership."""
    pending = {item.ref: item for item in prospective if item.action == "planned" and "sha" in item.detail}
    if not pending:
        return {}
    # A TemporaryDirectory finalizer would also remove retained checkouts.
    try:
        stage = Path(tempfile.mkdtemp(prefix="ocean-fetch-"))
    except OSError:
        for plan in pending.values():
            plan.action = "failed"
            plan.detail.pop("dest", None)
            plan.detail.update({"phase": "staging", "error": "cannot create staging directory"})
        return {}
    try:
        # Canonicalize the temporary parent (e.g. /var on macOS), never a
        # replacement link at the directory we just created.
        stage = stage.parent.resolve(strict=True) / stage.name
        identity = _unredirected_directory_identity(stage)
        if not identity or not identity[1]:
            raise FetchError("unknown staging identity")
    except (OSError, FetchError):
        for plan in pending.values():
            plan.action = "failed"
            plan.detail.update({"error": "staging identity unavailable", "phase": "identity",
                                "cleanup": "preserved-checkout", "dest": str(stage)})
        return {}
    selected = [deepcopy(c) for c in components if c.ref in pending]
    optional = {c.ref for c in selected if c.requirement == "optional"}
    staged = {item.ref: item for item in plan_and_fetch(selected, catalog, stage, apply=True)}

    def cleanup_owned_stage() -> None:
        try:
            if _unredirected_directory_identity(stage) != identity:
                return
            # fd-based rmtree unlinks symlinks without traversing them. On
            # path-based platforms also reject junctions and other reparse points.
            read_only = [] if shutil.rmtree.avoids_symlink_attacks else _check_stage_entries(stage)
            for result in staged.values():
                if preserves_checkout(result):
                    return
                if result.action == "fetched":
                    expected = result.created_identity
                    if (not expected or not expected[1]
                            or _unredirected_directory_identity(Path(result.detail["dest"])) != expected):
                        return
            if _unredirected_directory_identity(stage) != identity:
                return
            # Windows does not delete read-only files, and Git marks its objects
            # read-only. A file with a second hard link stays as it is: the
            # attribute would change outside the staging directory too.
            for path in read_only:
                info = os.lstat(path)
                if (stat.S_ISREG(info.st_mode) and info.st_nlink == 1
                        and not info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT):
                    os.chmod(path, stat.S_IWRITE)
            shutil.rmtree(stage)
        except (OSError, FetchError):
            print(f"{STAGE_LEFT_WARNING}{stage}", file=sys.stderr)

    if staged.keys() == pending.keys() and all(
        o.action == "fetched" and not preserves_checkout(o) for o in staged.values()
    ):
        stack.callback(cleanup_owned_stage)
    for ref, plan in pending.items():
        result = staged.get(ref) or FetchOutcome(ref, "failed", {"error": "missing staged module"})
        if result.action != "fetched":
            # Only a missing optional fetch may be skipped. A failed
            # identity check or an unsafe destination still aborts the transaction.
            skip = ref in optional and result.detail.get("phase") == "fetch"
            plan.action = "optional-unavailable" if skip else "failed"
            # Replace the prospective workspace destination with the real
            # staging location. Never claim a module path we did not observe.
            plan.detail.update({
                "phase": result.detail.get("phase", "staging"),
                "cleanup": "preserved-checkout",
                "dest": result.detail.get("dest") or str(stage),
                "error": "optional-source-unavailable" if skip else result.detail.get("error") or result.action,
            })
    return staged


def _main(argv: list[str] | None = None, *, emitter=print) -> int:
    with ExitStack() as stack:
        return _transaction(argv, emitter=emitter, stack=stack)


def _transaction(argv: list[str] | None, *, emitter, stack: ExitStack) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--bundles-root", type=Path,
                        help="bundle export checkout or private recipe projection (required unless --rollback)")
    parser.add_argument("--ring", help="default: 1 for the skeleton; system manifests always select all refs")
    parser.add_argument("--skeleton", type=Path)
    parser.add_argument("--system-manifest", type=Path,
                        help="ellmos.system.v1 composition; selects every bundle_ref")
    parser.add_argument("--modules-catalog", type=Path, default=DEFAULT_MODULES_CATALOG)
    parser.add_argument("--catalog-stdin", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--skills-registry", type=Path, default=DEFAULT_SKILLS_REGISTRY)
    bindings = parser.add_mutually_exclusive_group()
    bindings.add_argument(
        "--component-bindings",
        type=Path,
        default=DEFAULT_COMPONENT_BINDINGS,
        help="exact mile201 integration overlay for declared component aliases",
    )
    bindings.add_argument(
        "--no-component-bindings", dest="component_bindings", action="store_const", const=None,
        help="resolve without an integration overlay",
    )
    parser.add_argument(
        "--source-pins",
        type=Path,
        default=None,
        help="content-hashed recipe/registry provenance contract checked before Resolve and Fetch",
    )
    parser.add_argument("--workspace", type=Path, default=DEFAULT_WORKSPACE)
    parser.add_argument("--expected-components-json", help="exact full component selection from the approved installer plan")
    parser.add_argument("--gui-archive", type=Path, help="shared GUI release ZIP; requires both immutable pins")
    parser.add_argument("--gui-source-commit")
    parser.add_argument("--gui-archive-sha256")
    parser.add_argument("--skills-dir", type=Path, default=None, help="write target for Activate; default <workspace>/skills, NEVER a live host directory unless given explicitly")
    parser.add_argument("--skill-host", "--host", dest="skill_host", default="claude-code", help="skill-host adapter for Activate (default claude-code); --host is a legacy alias and NOT the loopback bind of `ocean.py up`")
    parser.add_argument("--apply", action="store_true", help="perform real writes (default: dry-run/plan only)")
    parser.add_argument("--activation-log", type=Path, default=None, help="default <workspace>/ocean-dev.activation-log.json")
    parser.add_argument("--rollback", type=Path, default=None, metavar="LOG", help="undo the entries in this activation log instead of running Resolve->Activate")
    parser.add_argument("--python-package-request", type=Path, help="read-only preparation of a closed wheel request")
    parser.add_argument("--python-package-plan-output", type=Path, help="bounded hashed prepared-plan artifact outside target")
    parser.add_argument("--python-package-plan-json", help="complete hashed existing-environment package plan")
    parser.add_argument("--python-package-plan-file", type=Path, help="bounded immutable package-plan byte snapshot")
    parser.add_argument("--python-package-plan-file-sha256", help="required raw snapshot hash")
    parser.add_argument("--python-package-recovery-file", type=Path, help="bounded immutable recovery byte snapshot")
    parser.add_argument("--python-package-recovery-file-sha256", help="required raw snapshot hash")
    parser.add_argument("--verify-python-packages", type=Path, metavar="LOG", help="physical read-only package verification")
    parser.add_argument("--inspect-python-package-recovery", type=Path, metavar="LOG", help="read-only bound recovery CAS")
    parser.add_argument("--reconcile-python-packages", type=Path, metavar="LOG", help="finalize a fully verified afterstate without pip replay")
    parser.add_argument("--python-package-recovery-json", help="explicit hashed recovery CAS, never a target path")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--report", type=Path)
    args = parser.parse_args(argv)
    try:
        expected_components = expected_component_scope(args.expected_components_json)
    except ResolveError as exc:
        emitter(f"ERROR: {exc}", file=sys.stderr)
        return 3

    package_plan = None
    package_recovery = None
    try:
        for file_path, raw_sha, inline, kind in (
            (args.python_package_plan_file, args.python_package_plan_file_sha256,
             args.python_package_plan_json, "plan"),
            (args.python_package_recovery_file, args.python_package_recovery_file_sha256,
             args.python_package_recovery_json, "recovery"),
        ):
            if file_path is None:
                if raw_sha is not None:
                    raise PackageError("snapshot hash requires its file")
                continue
            if inline is not None or raw_sha is None:
                raise PackageError("one immutable hashed package input required")
            original, parsed = package_json_bytes(file_path)
            if hashlib.sha256(original).hexdigest() != raw_sha:
                raise PackageError("package input snapshot raw hash differs")
            if kind == "plan":
                package_plan = parsed
            else:
                package_recovery = parsed
        if args.python_package_plan_json:
            package_plan = json.loads(args.python_package_plan_json)
        if args.python_package_recovery_json:
            package_recovery = json.loads(args.python_package_recovery_json)
        recovery_log = args.inspect_python_package_recovery or args.reconcile_python_packages
        if recovery_log:
            if (package_plan is None or args.apply or args.rollback or args.python_package_request
                    or args.verify_python_packages
                    or (args.inspect_python_package_recovery and args.reconcile_python_packages)):
                raise PackageError("one exact isolated recovery operation required")
            entries = _read_activation_log_entries(recovery_log)
            if expected_components is None or any(entry["ref"] not in expected_components for entry in entries):
                raise PackageError("recovery journal exceeds approved full component scope")
            if args.reconcile_python_packages:
                if package_recovery is None:
                    raise PackageError("explicit complete recovery evidence required")
                result = reconcile_package_receipt(package_plan, recovery_log, expected_components, package_recovery)
            else:
                if package_recovery is not None:
                    raise PackageError("inspection accepts no caller-provided recovery claim")
                result = inspect_package_recovery(package_plan, recovery_log, expected_components)
            emitter(bounded_json(result, limit=16 * 1024 * 1024).decode())
            return 0
        if package_recovery is not None and not args.rollback:
            raise PackageError("recovery evidence is only valid for explicit reconciliation/rollback")
        if args.python_package_request and (package_plan is not None or args.apply or args.rollback):
            raise PackageError("package requests are exclusively read-only preparation")
        if (package_plan is not None or args.python_package_request) and expected_components is None:
            raise PackageError("package operation requires exact full component scope")
        if args.verify_python_packages:
            if package_plan is None or args.apply or args.rollback or args.python_package_request:
                raise PackageError("verification requires one exact package plan without mutation flags")
            emitter(bounded_json(_verify_package_activation(package_plan, args.verify_python_packages,
                                                       expected_components), limit=16 * 1024 * 1024).decode())
            return 0
    except (PackageError, OSError, ValueError, KeyError, TypeError) as exc:
        emitter(f"ERROR: package contract failed: {type(exc).__name__}", file=sys.stderr)
        return 3

    adapters = known_adapters()
    adapter_cls = adapters.get(args.skill_host)
    if adapter_cls is None:
        emitter(f"ERROR: unknown --skill-host {args.skill_host!r} (known: {sorted(adapters)})", file=sys.stderr)
        return 3
    skills_dir = args.skills_dir or (args.workspace / "skills")
    adapter = adapter_cls(skills_dir=skills_dir)

    if args.rollback:
        return do_rollback(args.rollback, adapter, args.workspace, expected_components=expected_components,
                           package_plan=package_plan, package_recovery=package_recovery, emitter=emitter)

    if args.bundles_root is None:
        emitter("ERROR: --bundles-root is required (unless --rollback)", file=sys.stderr)
        return 3

    gui_release = None
    gui_args = (args.gui_archive, args.gui_source_commit, args.gui_archive_sha256)
    if any(gui_args):
        if not all(gui_args):
            emitter("ERROR: GUI archive, source commit and archive SHA-256 must be supplied together", file=sys.stderr)
            return 3
        try:
            gui_release = verify_gui_archive(*gui_args)
            place_gui_release(gui_release, args.workspace, apply=False)
        except (GuiReleaseError, OSError, FetchError) as exc:
            emitter(f"ERROR: {exc}", file=sys.stderr)
            return 3

    source_pin_verification = None
    source_pin_receipt = None
    verified_skills_registry = None
    catalog = None
    try:
        # Direct CLI calls without source pins must also resolve, stage and
        # place against the same snapshot, even if the file changes.
        missing_catalog = None
        try:
            catalog_bytes = sys.stdin.buffer.read() if args.catalog_stdin else read_catalog_bytes(args.modules_catalog)
        except CatalogHandoffError as exc:
            if args.source_pins is not None or not isinstance(exc.__cause__, FileNotFoundError):
                raise
            # An unpinned skills-only bundle does not consume a module catalog.
            # Keep the missing snapshot fixed, even if a file appears later.
            missing_catalog = exc
            catalog_bytes = None
        if args.source_pins is not None:
            source_pin_verification = verify_source_pins(
                args.source_pins,
                args.bundles_root,
                args.skills_registry,
                catalog_bytes=catalog_bytes,
                catalog_path=args.modules_catalog,
            )
            source_pin_receipt = source_pin_verification.receipt
            verified_skills_registry = source_pin_verification.skills_registry
            if args.apply and "modules_catalog" not in source_pin_receipt["recipe"]:
                emitter(UNPINNED_CATALOG_WARNING, file=sys.stderr)
        catalog = {"modules": []} if missing_catalog else parse_catalog(catalog_bytes, args.modules_catalog)
        (
            verifications,
            components,
            selection,
            composition_metadata,
            component_bindings,
        ) = resolve_and_verify(
            args,
            source_pin_verification=source_pin_verification,
            verified_skills_registry=verified_skills_registry,
            catalog=catalog,
        )
        if missing_catalog is not None and any(c.kind == "module" for c in components):
            raise missing_catalog
    except (OSError, CatalogHandoffError, ResolveError, SourcePinError) as exc:
        emitter(f"ERROR: {exc}", file=sys.stderr)
        return 3

    fetch_catalog = catalog
    if not all(v.ok for v in verifications):
        for v in verifications:
            if not v.ok:
                emitter(f"FAIL: {v.bundle_ref}: self_consistent={v.self_consistent} matches_pin={v.matches_pin}", file=sys.stderr)
        emitter("\nVerify FAILED -- stopping before Fetch/Place/Activate (INSTALLER-TARGET.md: "
              "a failed hash check stops the run).", file=sys.stderr)
        return 2

    try:
        observed_components = assert_component_scope(components, expected_components, gui_release=gui_release is not None)
    except ResolveError as exc:
        emitter(f"ERROR: {exc}", file=sys.stderr)
        return 3
    prepared_role = None
    if (composition_metadata or {}).get("skill_profile") == role_skill.PROFILE:
        selected_role = next(c for c in components if c.kind == "skill")
        try:
            if not source_pin_receipt:
                raise ValueError("Keine bestätigte Registry für skill:pingpong.")
            if args.apply and (args.workspace / "ocean.install.json").exists():
                raise ValueError("Bestehende Installation mit ocean update ändern.")
            if skills_dir != args.workspace / "skills":
                raise ValueError("skill:pingpong benötigt das Standardziel im Workspace.")
            role_skill.verify_pingpong_tree(skills_dir / "pingpong", None)
            prepared_role = role_skill.prepare_pingpong(
                selected_role, _skills_source_root(args.skills_registry), source_pin_receipt,
            )
        except (OSError, ValueError) as exc:
            emitter(f"ERROR: skill:pingpong nicht installierbar. Prüfe Ziel und Quelle. {exc}", file=sys.stderr)
            return 3
    activation_summary = apply_activation_check(components, adapter)
    required_components = list(components)
    package_components = []
    package_evidence = None
    try:
        if args.python_package_request:
            package_plan = prepare_package_plan(package_json_bytes(args.python_package_request)[1], observed_components)
            if (args.python_package_plan_output is None
                    or args.python_package_plan_output.resolve(strict=False).is_relative_to(
                        Path(package_plan["environment"]["venv"]))):
                raise PackageError("prepared plan requires an explicit artifact outside the target")
        elif package_plan is not None:
            validate_package_plan(package_plan, observed_components)
        if package_plan is not None:
            if args.report is not None:
                report_path = args.report.resolve(strict=False)
                package_venv = Path(package_plan["environment"]["venv"]).resolve(strict=False)
                if report_path.is_relative_to(package_venv):
                    raise PackageError("package report must be outside the target environment")
            _package_component_bindings(package_plan, components)
            package_before = package_target_state(package_plan)
            package_evidence = {"plan_hash": package_plan["content_hash"],
                                "component_refs": package_plan["component_refs"],
                                "checks": package_plan["checks"],
                                "target_before_hash": package_hash(package_before)}
            package_components = [component for component in components if component.ref in package_plan["component_refs"]]
            # Wheel placement replaces source placement for these exact refs.
            components = [component for component in components if component.ref not in package_plan["component_refs"]]
    except (PackageError, OSError, ValueError, KeyError, TypeError) as exc:
        emitter(f"ERROR: package preflight failed: {type(exc).__name__}", file=sys.stderr)
        return 3
    gui_component = None
    if gui_release:
        declared = [comp for comp in components if comp.ref == "module:ellmos-system-gui"]
        if declared:
            gui_component = declared[0]
            binding = gui_component.detail.get("binding") or {}
            if binding and binding.get("commit") != gui_release.source_commit:
                emitter("ERROR: GUI release conflicts with the declared source binding", file=sys.stderr)
                return 3
            # One distribution placement, never also a source checkout at this ID.
            components = [comp for comp in components if comp.ref != gui_component.ref]
    skills_source_root = _skills_source_root(args.skills_registry)
    log_path = args.activation_log or (args.workspace / "ocean-dev.activation-log.json")
    prepared = None
    unavailable: dict[str, FetchOutcome] = {}
    if args.apply:
        # Fetch/Place resolves verified existing checkouts even during preflight.
        # Apply must verify them again from the original Resolve state.
        prospective_fetch = plan_and_fetch(
            deepcopy(components), fetch_catalog, args.workspace, apply=False
        )
        if gui_release:
            prospective_fetch.append(place_gui_release(gui_release, args.workspace, apply=False))
        prospective_activate = activate_skills(
            components, adapter, skills_source_root, apply=False
        )
        blockers = required_component_preflight(
            required_components, prospective_fetch, prospective_activate,
            package_refs=set(package_plan["component_refs"]) if package_plan is not None else set(),
        )
        if not blockers:
            try:
                preflight_activation_log(log_path, prospective_fetch, prospective_activate)
                if package_plan is not None:
                    existing = _read_activation_log_entries(log_path)
                    if any(entry["type"] == "python-packages" for entry in existing):
                        raise ActivationLogError("existing package transaction requires verify/rollback, never repeat apply")
                    if any(entry["ref"] not in observed_components for entry in existing):
                        raise ActivationLogError("prior journal exceeds exact approved component scope")
            except ActivationLogError as exc:
                emitter(f"ERROR: {exc}", file=sys.stderr)
                return 4
            prepared = _stage_sources(stack, components, fetch_catalog, prospective_fetch)
            unavailable = {o.ref: o for o in prospective_fetch if o.action == "optional-unavailable"}
            blockers = [{"ref": o.ref, "kind": "module", "reason": "fetch-failed"}
                        for o in prospective_fetch if o.action == "failed"]
        if blockers:
            preflight_report = {
                "schema": "ellmos.open-ocean-up-report.v1",
                "ring": selection,
                "apply": True,
                "host": adapter.name,
                "skills_dir": str(skills_dir),
                "verify": {
                    "bundles_checked": len(verifications), "all_ok": all(v.ok for v in verifications),
                    "results": [v.as_dict() for v in verifications],
                },
                "activation_check": activation_summary,
                "components": [component.as_dict() for component in required_components],
                "fetch": [outcome.as_dict() for outcome in prospective_fetch],
                "activate": prospective_activate,
                "preflight": {"state": "blocked", "blocking_required_components": blockers},
            }
            if package_evidence is not None:
                preflight_report["python_packages"] = package_evidence
            if source_pin_receipt is not None:
                preflight_report["source_pins"] = source_pin_receipt
            bindings_summary = component_bindings_summary(component_bindings, required_components)
            if bindings_summary is not None:
                preflight_report["component_bindings"] = bindings_summary
            if args.report:
                report_path = args.report.resolve(strict=False)
                protected_roots = [args.workspace.resolve(strict=False), skills_dir.resolve(strict=False)]
                if package_plan is not None:
                    protected_roots.append(Path(package_plan["environment"]["venv"]).resolve(strict=False))
                if any(report_path.is_relative_to(root) for root in protected_roots):
                    preflight_report["diagnostic_report"] = {
                        "state": "skipped", "reason": "report path is inside an install target",
                    }
                elif not report_path.parent.is_dir():
                    preflight_report["diagnostic_report"] = {
                        "state": "skipped", "reason": "report parent directory does not exist",
                    }
                else:
                    preflight_report["diagnostic_report"] = {"state": "written"}
                    try:
                        report_path.write_text(json.dumps(preflight_report, indent=2, ensure_ascii=False) + "\n",
                                               encoding="utf-8")
                    except OSError:
                        preflight_report["diagnostic_report"] = {"state": "skipped", "reason": "report write failed"}
            emitter(bounded_json(preflight_report, limit=16 * 1024 * 1024).decode()
                    if args.json else render_text(preflight_report))
            return 4

    if args.python_package_request and package_plan is not None:
        package_write_artifact(args.python_package_plan_output, package_plan)

    fetch_outcomes = plan_and_fetch(
        [c for c in components if c.ref not in unavailable], fetch_catalog, args.workspace,
        apply=args.apply, prepared=prepared,
    )
    fetch_outcomes.extend(unavailable.values())
    if args.apply:
        # GUI archives and wheels are placed separately. For every other
        # required module demand a successful, resolved placement before any
        # activation, including when a result disappeared after staging.
        required = {c.ref: c for c in components if c.kind == "module" and c.requirement == "required"}
        accepted = {"present", "present-in-workspace", "present-pinned-provider", "placed", "fetched"}
        for outcome in fetch_outcomes:
            component = required.get(outcome.ref)
            if component is None or outcome.action == "failed":
                continue
            if outcome.action not in accepted:
                outcome.detail["error"] = outcome.detail.get("reason") or f"required module: {outcome.action}"
                outcome.action = "failed"
        observed = {outcome.ref for outcome in fetch_outcomes}
        for ref, component in required.items():
            if ref not in observed or (component.status != "resolved"
                                       and not any(o.ref == ref and o.action == "failed" for o in fetch_outcomes)):
                fetch_outcomes.append(FetchOutcome(ref, "failed", {"error": "missing or unresolved required module"}))
    placement_failed = any(o.action == "failed" for o in fetch_outcomes)
    if gui_release and not placement_failed:
        try:
            outcome = place_gui_release(gui_release, args.workspace, apply=args.apply)
            fetch_outcomes.append(outcome)
            gui_component = gui_component or ResolvedComponent(
                ref="module:ellmos-system-gui", kind="module", requirement="optional")
            gui_component.status = "resolved"
            gui_component.detail = {"catalog_id": "ellmos-system-gui", "local_path": outcome.detail["dest"],
                                    "provides": ["shared-gui.host"], "source_commit": gui_release.source_commit,
                                    "archive_sha256": gui_release.archive_sha256}
            components.append(gui_component)
        except (GuiReleaseError, OSError, FetchError) as exc:
            # Journal already completed core placements even if GUI Place fails.
            if args.apply:
                write_activation_log(log_path, fetch_outcomes, [])
            emitter(f"ERROR: {exc}", file=sys.stderr)
            return 4
    if prepared_role and args.apply and not placement_failed:
        try:
            activate_outcomes = role_skill.publish_pingpong(selected_role, prepared_role, args.workspace)
        except (OSError, ValueError) as exc:
            emitter(f"ERROR: skill:pingpong nicht aktiviert. {exc}", file=sys.stderr)
            return 4
    else:
        activate_outcomes = [] if placement_failed else activate_skills(
            components, adapter, skills_source_root, apply=args.apply,
        )
        if args.apply and activate_outcomes:
            bind_skill_roles(components, activate_outcomes, skills_source_root, skills_dir, args.workspace, source_pin_receipt)

    if args.apply:
        try:
            write_activation_log(log_path, fetch_outcomes, activate_outcomes)
        except ActivationLogError as exc:
            emitter(f"ERROR: {exc}", file=sys.stderr)
            return 4

    package_failed = False
    if package_plan is not None:
        if args.apply and (any(outcome.action == "failed" for outcome in fetch_outcomes)
                           or any(outcome["action"] == "failed" for outcome in activate_outcomes)):
            package_failed = True
        elif args.apply:
            receipt_path = _package_receipt_path(log_path)
            try:
                package_evidence["apply"] = apply_package_plan(package_plan, receipt_path, observed_components,
                                                               activation_log=True)
            except (PackageError, OSError, ValueError, KeyError, TypeError) as exc:
                package_failed = True
                package_evidence["apply"] = {"state": "failed", "reason_code": type(exc).__name__}
        package_evidence["target_after_hash"] = package_hash(package_target_state(package_plan))
        if not args.apply and package_evidence["target_after_hash"] != package_evidence["target_before_hash"]:
            emitter("ERROR: package no-apply target changed", file=sys.stderr)
            return 4
        for component in package_components:
            component.detail["python_package"] = {"plan_hash": package_plan["content_hash"],
                                                   "profile_id": package_plan["request"]["profile_id"],
                                                   "runtime_verified": False}
        components.extend(package_components)


    report = {
        "schema": "ellmos.open-ocean-up-report.v1",
        "ring": selection,
        "apply": args.apply,
        "host": adapter.name,
        "skills_dir": str(skills_dir),
        "verify": {
            "bundles_checked": len(verifications),
            "all_ok": all(v.ok for v in verifications),
            "results": [v.as_dict() for v in verifications],
        },
        "activation_check": activation_summary,
        "components": [component.as_dict() for component in components],
        "fetch": [o.as_dict() for o in fetch_outcomes],
        "activate": activate_outcomes,
    }
    if not args.apply:
        missing = required_component_preflight(
            required_components, fetch_outcomes, activate_outcomes,
            package_refs=set(package_plan["component_refs"]) if package_plan is not None else set(),
        )
        report["preflight"] = {"state": "blocked" if missing else "planned",
                               "blocking_required_components": missing, "remote_availability": "unchecked"}
    optional = {c.ref for c in components if c.requirement == "optional"}
    missing_optional = sorted(o.ref for o in fetch_outcomes if o.ref in optional and o.action in {
        "optional-unavailable", "no-catalog-entry", "unfetchable-source-type", "unpinnable",
    })
    if missing_optional:
        report["optional_unavailable"] = missing_optional
    if composition_metadata is not None:
        report["composition"] = composition_metadata
    if expected_components is not None:
        report["component_scope"] = {"expected": sorted(expected_components), "observed": sorted(observed_components),
                                     "match": True, "verification_scope": "fresh-resolve"}
    if source_pin_receipt is not None:
        report["source_pins"] = source_pin_receipt
    if package_evidence is not None:
        report["python_packages"] = package_evidence
    bindings_summary = component_bindings_summary(component_bindings, components)
    if bindings_summary is not None:
        report["component_bindings"] = bindings_summary
    if args.report:
        if package_plan is not None:
            package_write_artifact(args.report, report)
        else:
            args.report.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    emitter(bounded_json(report, limit=16 * 1024 * 1024).decode() if args.json else render_text(report))

    any_failed = any(o.action == "failed" for o in fetch_outcomes) or any(o["action"] == "failed" for o in activate_outcomes)
    return 4 if any_failed or package_failed else 0


def main(argv: list[str] | None = None, *, emitter=print) -> int:
    # Same original CLI and engine, one outer target lock. Capture a file once
    # and reuse those immutable JSON bytes when the original parser is called.
    arguments = list(sys.argv[1:] if argv is None else argv)
    if "--help" in arguments or "-h" in arguments:
        return _main(arguments, emitter=emitter)
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--python-package-plan-json")
    parser.add_argument("--python-package-plan-file", type=Path)
    parser.add_argument("--python-package-plan-file-sha256")
    known, remaining = parser.parse_known_args(arguments)
    try:
        plan = None
        if known.python_package_plan_file is not None:
            if known.python_package_plan_json is not None:
                raise PackageError("one package-plan input required")
            raw, plan = package_json_bytes(known.python_package_plan_file)
            if hashlib.sha256(raw).hexdigest() != known.python_package_plan_file_sha256:
                raise PackageError("package plan source raw hash differs")
            for flag in ("--python-package-plan-file", "--python-package-plan-file-sha256"):
                count = sum(token == flag or token.startswith(flag + "=") for token in arguments)
                if count != 1:
                    raise PackageError("one immutable hashed package-plan file input required")
            # argparse consumes both --option value and --option=value. Reuse
            # its remaining tokens and the single hash-verified byte capture.
            arguments = remaining + ["--python-package-plan-json", raw.decode("utf-8")]
        elif known.python_package_plan_json is not None:
            plan = json.loads(known.python_package_plan_json)
        if plan is None:
            return _main(arguments, emitter=emitter)
        with package_transaction(plan):
            return _main(arguments, emitter=emitter)
    except (PackageError, OSError, ValueError, KeyError, TypeError) as exc:
        emitter(f"ERROR: package transaction failed: {type(exc).__name__}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    raise SystemExit(main())
