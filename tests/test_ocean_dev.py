"""Tests for tools/ocean_dev.py -- the single-command entry point chaining
Resolve -> Verify -> Fetch/Place -> Activate, plus --rollback.

Synthetic-fixture end-to-end tests against a fully constructed fixture tree
(same technique as test_resolve_bundles.py's MainIntegrationTests), proving
the *wiring* between resolve_bundles/fetch_place/host_adapters -- the pieces
each already have their own focused unit tests (test_resolve_bundles.py,
test_fetch_place.py, test_host_adapters.py) that this file does not repeat.
"""
from __future__ import annotations

import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from tools.ocean_dev import ActivationLogError, main, write_activation_log
import fetch_place  # Same module as the direct transaction CLI.
from tools.resolve_bundles import canonical_hash


def _bundle(ref: str, components: list[dict]) -> dict:
    manifest = {"schema": "ellmos.bundle.v1", "id": ref, "version": "1.0.0", "components": components, "choice_groups": []}
    manifest["content_hash"] = canonical_hash(manifest)
    return manifest


def _component(kind: str, name: str, requirement: str = "recommended") -> dict:
    return {
        "type": kind, "ref": {"ref": f"{kind}:{name}", "version": "v4-shadow"},
        "role": "declared-component", "requirement": requirement, "provides": [], "consumes": [],
    }


class StageCleanupTests(unittest.TestCase):
    def run_stage(self, identities, *, retained=False, fd_safe=True, entry=None, denied=False):
        from tools import ocean_dev as dev

        comp = SimpleNamespace(ref="module:fixture", requirement="required")
        plan = fetch_place.FetchOutcome(comp.ref, "planned", {"sha": "a" * 40})
        stage = Path("synthetic-stage")
        checkout = stage / "modules" / "fixture"
        result = fetch_place.FetchOutcome(comp.ref, "fetched", {"dest": str(checkout)}, created_identity=(1, 2))
        if retained:
            result = fetch_place.FetchOutcome(comp.ref, "failed", {"cleanup": "preserved-checkout"})
        with dev.ExitStack() as mocks:
            def patch(obj, name, **kw):
                return mocks.enter_context(mock.patch.object(obj, name, **kw))

            patch(dev.tempfile, "mkdtemp", return_value=str(stage))
            patch(Path, "resolve", return_value=stage.parent)
            patch(dev, "_unredirected_directory_identity", side_effect=identities)
            patch(dev, "plan_and_fetch", return_value=[result])
            scan = patch(dev.os, "scandir")
            scan.return_value.__enter__.return_value = [entry] if entry else []
            cleanup = patch(dev.shutil, "rmtree", side_effect=PermissionError if denied else None)
            cleanup.avoids_symlink_attacks = fd_safe
            forced = patch(dev, "force_rmtree")
            chmod = patch(dev.os, "chmod")
            path_chmod = patch(Path, "chmod")
            with dev.ExitStack() as stack:
                dev._stage_sources(stack, [comp], {}, [plan])
            forced.assert_not_called()
            chmod.assert_not_called()
            path_chmod.assert_not_called()
            if retained:
                self.assertEqual(plan.action, "failed")
            return cleanup

    def test_missing_stage_does_not_report_workspace_as_failure_location(self):
        from tools import ocean_dev as dev

        plan = fetch_place.FetchOutcome("module:demo", "planned", {"sha": "a" * 40, "dest": "workspace-target"})
        with mock.patch.object(dev.tempfile, "mkdtemp", side_effect=PermissionError()), \
                mock.patch.object(dev.shutil, "rmtree") as cleanup, dev.ExitStack() as stack:
            dev._stage_sources(stack, [], {}, [plan])
        cleanup.assert_not_called()
        self.assertEqual(plan.action, "failed")
        self.assertNotIn("dest", plan.detail)

    def test_failed_git_never_loses_staging_evidence(self):
        from tools import ocean_dev as dev

        pin = "a" * 40
        repository = "https://example.invalid/sample"
        catalog = {"modules": [{"id": "sample", "commit_sha": pin, "source_of_truth": {
            "type": "git-repository", "repository": repository,
        }}]}
        for bound in (False, True):
            phases = ("init", "remote", "fetch", "checkout", "rev-parse", "head", "identity", "git-launch", "swap")
            for phase in phases:
                detail = {"catalog_id": "sample", "source_type": "git-repository", "repository": repository}
                if bound:
                    detail["binding"] = {"commit": pin, "placement_id": "sample", "repository": repository}
                comp = SimpleNamespace(ref="module:sample", kind="module", status="unresolved",
                                       requirement="optional", detail=detail)
                plan = fetch_place.FetchOutcome(comp.ref, "planned", {"sha": pin, "dest": "workspace-target"})

                swapped = False

                def git(args, cwd):
                    nonlocal swapped
                    if phase == "swap" and args[0] == "fetch":
                        swapped = True
                        return subprocess.CompletedProcess(args, 1)
                    if phase == "git-launch":
                        raise OSError("no git")
                    return subprocess.CompletedProcess(args, int(args[0] == phase), "b" * 40, "private stderr")

                def identity(path):
                    if phase == "identity":
                        raise PermissionError()
                    return (1, 3) if swapped else (1, 2)

                with self.subTest(bound=bound, phase=phase), dev.ExitStack() as mocks:
                    def patch(obj, name, **kw):
                        return mocks.enter_context(mock.patch.object(obj, name, **kw))

                    patch(dev.tempfile, "mkdtemp", return_value="stage")
                    patch(dev, "_unredirected_directory_identity", return_value=(1, 1))
                    patch(Path, "resolve", autospec=True, side_effect=lambda path, **kw: path)
                    patch(Path, "mkdir")
                    patch(Path, "is_symlink", return_value=False)
                    patch(Path, "exists", return_value=False)
                    patch(fetch_place, "_run_git", side_effect=git)
                    patch(fetch_place, "_unredirected_directory_identity", side_effect=identity)
                    early = patch(fetch_place, "force_rmtree")
                    late = patch(dev.shutil, "rmtree")
                    with dev.ExitStack() as stack:
                        dev._stage_sources(stack, [comp], catalog, [plan])
                    early.assert_not_called()
                    late.assert_not_called()
                    self.assertEqual(plan.action, "optional-unavailable" if phase == "fetch" else "failed")
                    self.assertEqual(plan.detail["phase"], "identity" if phase == "swap" else phase)
                    self.assertEqual(plan.detail["cleanup"], "preserved-checkout")
                    self.assertEqual(plan.detail["dest"], str(Path("stage/modules/sample")))
                    self.assertNotIn("private stderr", str(plan.detail))

    def test_shared_stage_cleanup_needs_known_unchanged_identities(self):
        root, module, other = (1, 1), (1, 2), (1, 3)
        for observed in ([(1, 0)], [root, other], [root, root, other],
                         [root, root, module, other], [root, PermissionError()]):
            self.run_stage(observed).assert_not_called()
        self.run_stage([root, root, module, root]).assert_called_once_with(Path("synthetic-stage"))

    def test_retained_provider_protects_shared_stage(self):
        self.run_stage([(1, 1)], retained=True).assert_not_called()

    def test_path_based_cleanup_rejects_links_and_reparse_points(self):
        import stat

        for mode, attributes in ((stat.S_IFLNK, 0), (stat.S_IFDIR, 0x400), (stat.S_IFREG, 0x400)):
            entry = mock.Mock()
            entry.stat.return_value = SimpleNamespace(st_mode=mode, st_file_attributes=attributes)
            self.run_stage([(1, 1), (1, 1)], fd_safe=False, entry=entry).assert_not_called()
            entry.stat.assert_called_once_with(follow_symlinks=False)

    def test_readonly_hard_link_does_not_trigger_permission_retry(self):
        import stat

        entry = mock.Mock()
        entry.stat.return_value = SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=2)
        cleanup = self.run_stage([(1, 1), (1, 1), (1, 2), (1, 1)], fd_safe=False, entry=entry, denied=True)
        cleanup.assert_called_once_with(Path("synthetic-stage"))

    def test_real_git_checkout_is_removed_but_a_second_hard_link_stays_read_only(self):
        import contextlib
        import os
        import stat

        from tools import ocean_dev as dev

        def git(*args, cwd):
            subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args],
                           cwd=cwd, check=True, capture_output=True)

        for linked in (False, True):
            with self.subTest(linked=linked), tempfile.TemporaryDirectory() as tmp:
                parent = Path(tmp).resolve()
                stage, outside = parent / "stage", parent / "outside"
                stage.mkdir()

                def fetch(*_args, **_kwargs):
                    checkout = stage / "modules" / "fixture"
                    checkout.mkdir(parents=True)
                    git("init", "-q", cwd=checkout)
                    (checkout / "a.txt").write_text("a", encoding="utf-8")
                    git("add", "a.txt", cwd=checkout)
                    blob = next(p for p in (checkout / ".git" / "objects").rglob("*") if p.is_file())
                    self.assertFalse(blob.stat().st_mode & stat.S_IWRITE)  # Git's own read-only files
                    if linked:
                        os.link(blob, outside)
                    return [fetch_place.FetchOutcome("module:fixture", "fetched", {"dest": str(checkout)},
                                                     created_identity=dev._unredirected_directory_identity(checkout))]

                comp = SimpleNamespace(ref="module:fixture", requirement="required")
                plan = fetch_place.FetchOutcome(comp.ref, "planned", {"sha": "a" * 40})
                errors = io.StringIO()
                with mock.patch.object(dev.tempfile, "mkdtemp", return_value=str(stage)), \
                        mock.patch.object(dev, "plan_and_fetch", side_effect=fetch), \
                        contextlib.redirect_stderr(errors), dev.ExitStack() as stack:
                    dev._stage_sources(stack, [comp], {}, [plan])
                kept = linked and os.name == "nt"  # POSIX needs write access to the folder only
                self.assertEqual(stage.exists(), kept)
                self.assertEqual(errors.getvalue(), f"{dev.STAGE_LEFT_WARNING}{stage}\n" if kept else "")
                if linked:
                    self.assertFalse(outside.stat().st_mode & stat.S_IWRITE)
                    outside.chmod(0o600)  # also frees the object, so that TemporaryDirectory can remove it


class MarkerTransactionTests(unittest.TestCase):
    def test_overlay_checked_before_resolution_only_for_public_marker(self):
        from tools import ocean_dev

        args = SimpleNamespace(skeleton=None, system_manifest=None, ring=None,
                               bundles_root=Path("recipe"), component_bindings=Path("overlay"))
        pins = SimpleNamespace(separate_marker_overlay=True, module_binding_hash=mock.Mock(return_value="pin"))
        bindings = {"content_hash": "different", "bindings": {}}
        with mock.patch.object(ocean_dev, "load_bundle_selection", return_value=([], "fixture", None)), \
                mock.patch.object(ocean_dev, "load_component_bindings", return_value=bindings):
            with self.assertRaisesRegex(ocean_dev.ResolveError, "pinned marker"):
                ocean_dev.resolve_and_verify(args, source_pin_verification=pins)
            pins.module_binding_hash.assert_called_once_with(args.bundles_root, args.component_bindings)
            bindings["content_hash"] = "pin"
            self.assertIs(ocean_dev.resolve_and_verify(args, source_pin_verification=pins)[-1], bindings)
            pins.separate_marker_overlay = False
            pins.module_binding_hash.reset_mock()
            bindings["content_hash"] = "desktop"
            ocean_dev.resolve_and_verify(args, source_pin_verification=pins)
            pins.module_binding_hash.assert_not_called()


def test_reused_local_module_is_not_owned_by_rollback(tmp_path):
    source = tmp_path / "source"
    dest = tmp_path / "modules" / "demo"
    for folder in (source, dest):
        folder.mkdir(parents=True)
        (folder / "demo.py").write_text("x = 1", encoding="utf-8")
    comp = SimpleNamespace(ref="module:demo", detail={"catalog_id": "demo", "local_path": str(source)})
    with mock.patch.object(fetch_place, "_copy_exclusive") as copy:
        outcome = fetch_place._place_resolved_module(comp, dest.parent, apply=True)
        copy.assert_not_called()
    assert outcome.action == "present-in-workspace"
    assert Path(comp.detail["local_path"]) == dest.resolve()
    log = tmp_path / "activation.json"
    write_activation_log(log, [outcome], [])
    assert not log.exists()


class ProviderFailureReportTests(unittest.TestCase):
    def test_existing_checkout_diagnostic_limits_reason_and_location(self):
        from tools.ocean_dev import render_text

        for action in ("failed", "skipped-present-in-workspace"):
            for dest in ("workspace/modules/demo", "https://sensitive.invalid/x", "path\nsensitive"):
                detail = {"phase": "provider-verification", "reason": "sensitive reason", "error": "sensitive error",
                          "never_overwritten": True, "dest": dest}
                report = render_text({
                    "ring": 1, "apply": True, "host": "synthetic", "skills_dir": "test", "activate": [],
                    "verify": {"bundles_checked": 0, "all_ok": True, "results": []},
                    "fetch": [{"ref": "module:demo", "action": action, "detail": detail}],
                })
                self.assertIn("No cleanup attempted", report)
                self.assertNotIn("sensitive", report)
                self.assertEqual(dest in report, dest == "workspace/modules/demo")

    def test_retained_provider_diagnostic_does_not_echo_raw_errors(self):
        from tools.ocean_dev import render_text

        report = render_text({
            "ring": 1, "apply": True, "host": "synthetic", "skills_dir": "test", "activate": [],
            "verify": {"bundles_checked": 0, "all_ok": True, "results": []},
            "fetch": [{"ref": "module:sample", "action": "failed",
                       "detail": {"phase": "provider-verification", "error": "raw error"}}],
        })
        self.assertIn("No cleanup attempted", report)
        self.assertIn("before retrying", report)
        self.assertNotIn("raw error", report)


class OceanDevIntegrationTests(unittest.TestCase):
    """A ring with one already-present module (nothing to fetch) and one
    not-yet-active skill (something for Activate to genuinely do) -- proves
    the dry-run/--apply distinction and the never-live-directory default
    without needing a real git remote."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.bundles_root = self.root / "bundles"
        (self.bundles_root / "manifests" / "bundles").mkdir(parents=True)
        self.catalog_path = self.root / "modules.catalog.json"
        self.registry_path = self.root / "components.json"
        self.workspace = self.root / "workspace"

        (self.root / "present-module").mkdir()
        self.catalog_path.write_text(json.dumps({"modules": [{
            "id": "present-module", "source_of_truth": {"type": "local-directory", "repository": "r"},
            "resolved_source": "present-module", "visibility": "public",
            "kind": "module", "package": "present-module",
            "provides": ["module.present"], "requires": ["routing.default"],
            "entrypoints": {"cli": "present-module inspect"},
            "boundaries": {"network": "local", "data": "user-local"},
        }]}), encoding="utf-8")

        # skills_source_root/skills/dev/decide/SKILL.md -- registry "path" is
        # relative to skills_source_root, verified empirically against the
        # real registry+skills layout before ocean_dev.py was written
        # (see _skills_source_root's docstring).
        skill_dir = self.root / "skills-source" / "skills" / "dev" / "decide"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\nname: decide\n---\nbody")
        self.registry_path.write_text(json.dumps({"components": [
            {"id": "skill:dev:decide", "name": "decide", "path": "skills/dev/decide/SKILL.md", "status": "active"},
        ]}), encoding="utf-8")

        manifest = _bundle("b1", [
            _component("module", "present-module", requirement="required"),
            _component("skill", "decide", requirement="recommended"),
        ])
        bundle_dir = self.bundles_root / "manifests" / "bundles" / "b1"
        bundle_dir.mkdir(parents=True)
        (bundle_dir / "bundle.v1.json").write_text(json.dumps(manifest), encoding="utf-8")
        self.skeleton = self.root / "skeleton.json"
        self.skeleton.write_text(json.dumps({
            "authority": {"runtime_authority": False},
            "bundle_refs": [{"ref": "b1", "content_hash": manifest["content_hash"]}],
            "rings": {"1": {"name": "core", "members": ["b1"]}},
        }), encoding="utf-8")

        # ocean_dev.py's own --skills-registry defaults assume a
        # registry/components.json under a .../.SKILLS/ tree; here the
        # registry file itself is NOT under skills-source/, so pass
        # --skills-registry explicitly and rely on _skills_source_root's
        # parent.parent rule only implicitly through direct source_dir
        # construction -- to keep that rule exercised as written, place the
        # registry one level under skills-source/registry/.
        registry_under_source = self.root / "skills-source" / "registry" / "components.json"
        registry_under_source.parent.mkdir(parents=True, exist_ok=True)
        registry_under_source.write_text(self.registry_path.read_text(encoding="utf-8"), encoding="utf-8")
        self.registry_path = registry_under_source

    def tearDown(self):
        self.temp.cleanup()

    def _common_args(self, apply: bool = False, skills_dir: Path | None = None) -> list[str]:
        args = [
            "--bundles-root", str(self.bundles_root), "--ring", "1",
            "--skeleton", str(self.skeleton), "--modules-catalog", str(self.catalog_path),
            "--skills-registry", str(self.registry_path), "--workspace", str(self.workspace),
            "--json",
        ]
        if skills_dir is not None:
            args += ["--skills-dir", str(skills_dir)]
        if apply:
            args.append("--apply")
        return args

    def test_dry_run_uses_requested_profile_without_enabling_desktop_by_default(self):
        path = self.bundles_root / "manifests" / "bundles" / "b1" / "bundle.v1.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["components"][0]["requirement"] = "optional"
        manifest.update(default_profile="server", profiles={
            "server": {"exclude": ["module:present-module"]}, "desktop": {"exclude": []},
        })
        manifest["content_hash"] = canonical_hash(manifest)
        path.write_text(json.dumps(manifest), encoding="utf-8")
        system_path = self.root / "system.v1.json"
        for profile, expected in ((None, []), ("desktop", ["module:present-module"]), ("typo", None)):
            with self.subTest(profile=profile):
                ref = {"ref": "b1", "content_hash": manifest["content_hash"]}
                if profile is not None:
                    ref["profile"] = profile
                system_path.write_text(json.dumps({
                    "schema": "ellmos.system.v1", "id": "test-profile",
                    "authority": {"runtime_authority": False}, "bundle_refs": [ref],
                }), encoding="utf-8")
                report_path = self.root / f"{profile}-out.json"
                code = main([
                    "--bundles-root", str(self.bundles_root), "--system-manifest", str(system_path),
                    "--modules-catalog", str(self.catalog_path), "--skills-registry", str(self.registry_path),
                    "--workspace", str(self.workspace), "--json", "--report", str(report_path),
                ])
                if expected is None:
                    self.assertNotEqual(code, 0)
                    self.assertFalse(report_path.exists())
                else:
                    self.assertEqual(code, 0)
                    report = json.loads(report_path.read_text(encoding="utf-8"))
                    self.assertEqual([o["ref"] for o in report["fetch"]], expected)
                    self.assertEqual([o["ref"] for o in report["activate"]], ["skill:decide"])
                self.assertFalse(self.workspace.exists())

    def test_system_manifest_drives_the_complete_dry_run(self):
        system_path = self.root / "system.v1.json"
        skeleton = json.loads(self.skeleton.read_text(encoding="utf-8"))
        system_path.write_text(json.dumps({
            "schema": "ellmos.system.v1",
            "id": "ellmos-development-fullsystem",
            "authority": {"runtime_authority": False},
            "bundle_refs": skeleton["bundle_refs"],
        }), encoding="utf-8")
        report_path = self.root / "system-report.json"

        code = main([
            "--bundles-root", str(self.bundles_root),
            "--system-manifest", str(system_path),
            "--modules-catalog", str(self.catalog_path),
            "--skills-registry", str(self.registry_path),
            "--workspace", str(self.workspace),
            "--json", "--report", str(report_path),
        ])

        self.assertEqual(code, 0)
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(report["ring"], "all")
        self.assertEqual(report["composition"], {
            "mode": "system-manifest",
            "schema": "ellmos.system.v1",
            "id": "ellmos-development-fullsystem",
        })
        self.assertEqual(report["verify"]["bundles_checked"], 1)
        self.assertFalse(self.workspace.exists())

    def test_dry_run_writes_nothing(self):
        code = main(self._common_args(apply=False))
        self.assertEqual(code, 0)
        self.assertFalse(self.workspace.exists())

    def test_dry_run_reports_planned_activate(self):
        report_path = self.root / "report.json"
        code = main(self._common_args(apply=False) + ["--report", str(report_path)])
        self.assertEqual(code, 0)
        report = json.loads(report_path.read_text(encoding="utf-8"))
        activate = {o["ref"]: o for o in report["activate"]}
        self.assertEqual(activate["skill:decide"]["action"], "planned")
        fetch = {o["ref"]: o for o in report["fetch"]}
        self.assertEqual(fetch["module:present-module"]["action"], "planned")

    def test_apply_stops_before_writes_when_required_module_has_no_catalog_plan(self):
        self.catalog_path.write_text(json.dumps({"modules": []}), encoding="utf-8")
        dry_run_output = []
        with mock.patch("sys.stdout", new=io.StringIO()):
            dry_code = main(self._common_args(apply=False), emitter=dry_run_output.append)
        self.assertEqual(dry_code, 0)
        dry_report = json.loads(dry_run_output[-1])
        self.assertEqual(dry_report["fetch"][0]["action"], "no-catalog-entry")
        self.assertEqual(dry_report["preflight"]["blocking_required_components"][0]["ref"], "module:present-module")
        self.assertFalse(self.workspace.exists())

        apply_output = []
        with mock.patch("sys.stdout", new=io.StringIO()):
            apply_code = main(self._common_args(apply=True) + ["--report", str(self.workspace / "blocked.json")],
                              emitter=apply_output.append)
        self.assertEqual(apply_code, 4)
        report = json.loads(apply_output[-1])
        self.assertEqual(report["preflight"]["state"], "blocked")
        self.assertEqual(report["preflight"]["blocking_required_components"], [{
            "ref": "module:present-module", "kind": "module", "reason": "no-catalog-entry",
        }])
        self.assertEqual(report["diagnostic_report"]["state"], "skipped")
        self.assertEqual(report["diagnostic_report"]["reason"], "report path is inside an install target")
        self.assertFalse(self.workspace.exists())

        safe_report_path = self.root / "blocked-report.json"
        with mock.patch("sys.stdout", new=io.StringIO()):
            safe_code = main(self._common_args(apply=True) + ["--report", str(safe_report_path)],
                             emitter=lambda _: None)
        self.assertEqual(safe_code, 4)
        self.assertEqual(json.loads(safe_report_path.read_text(encoding="utf-8"))["diagnostic_report"]["state"],
                         "written")
        self.assertFalse(self.workspace.exists())

    def _add_remote(self, requirement):
        catalog = json.loads(self.catalog_path.read_text(encoding="utf-8"))
        catalog["modules"].append({
            "id": "remote", "commit_sha": "a" * 40, "visibility": "public",
            "source_of_truth": {"type": "git-repository", "repository": "https://example.invalid/remote"},
        })
        self.catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
        manifest = _bundle("b1", [_component("module", "present-module", "required"),
                                  _component("module", "remote", requirement), _component("skill", "decide")])
        path = self.bundles_root / "manifests/bundles/b1/bundle.v1.json"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        skeleton = json.loads(self.skeleton.read_text(encoding="utf-8"))
        skeleton["bundle_refs"][0]["content_hash"] = manifest["content_hash"]
        self.skeleton.write_text(json.dumps(skeleton), encoding="utf-8")

    def _run_report(self, apply=True):
        output = []
        code = main(self._common_args(apply=apply), emitter=output.append)
        return code, json.loads(output[-1])

    def test_only_unpinned_skills_can_apply_without_catalog(self):
        self.catalog_path = self.root / "missing.json"
        errors = []

        def capture(message, **kwargs):
            errors.append(message)

        self.assertEqual(main(self._common_args(apply=True), emitter=capture), 3)
        self.assertIn(str(self.catalog_path), errors[-1])
        self.assertFalse(self.workspace.exists())
        manifest = _bundle("b1", [_component("skill", "decide", "required")])
        path = self.bundles_root / "manifests/bundles/b1/bundle.v1.json"
        path.write_text(json.dumps(manifest), encoding="utf-8")
        skeleton = json.loads(self.skeleton.read_text(encoding="utf-8"))
        skeleton["bundle_refs"][0]["content_hash"] = manifest["content_hash"]
        self.skeleton.write_text(json.dumps(skeleton), encoding="utf-8")
        self.assertEqual(main(self._common_args(apply=True) + ["--source-pins", "pins.json"], emitter=capture), 3)
        self.assertFalse(self.workspace.exists())
        self.assertEqual(self._run_report(apply=False)[0], 0)
        self.assertEqual(self._run_report()[0], 0)
        self.assertTrue(list(self.workspace.rglob("SKILL.md")))

    def test_direct_apply_uses_one_catalog_and_blocks_incomplete_placement(self):
        from tools import ocean_dev

        self._add_remote("required")
        original = self.catalog_path.read_bytes()
        for action in ("unpinnable", "missing", "present"):
            self.catalog_path.write_bytes(original)

            def stage(stack, components, catalog, prospective):
                self.catalog_path.write_text('{"modules":[]}', encoding="utf-8")
                return {}

            def place(components, catalog, workspace, *, apply, **kwargs):
                self.assertEqual(catalog, json.loads(original))
                if not apply:
                    return fetch_place.plan_and_fetch(components, catalog, workspace, apply=False)
                outcomes = [fetch_place.FetchOutcome("module:present-module", "present")]
                if action != "missing":
                    outcomes.append(fetch_place.FetchOutcome("module:remote", action))
                return outcomes

            with mock.patch.object(ocean_dev, "_stage_sources", side_effect=stage), \
                    mock.patch.object(ocean_dev, "plan_and_fetch", side_effect=place), \
                    mock.patch.object(ocean_dev, "activate_skills", wraps=ocean_dev.activate_skills) as skills:
                code, report = self._run_report()
            self.assertEqual(code, 4)
            self.assertEqual(skills.call_count, 1)
            self.assertFalse(skills.call_args.kwargs["apply"])

    def test_missing_pin_is_offline_in_plan_and_blocks_before_any_placement(self):
        self._add_remote("required")
        with mock.patch.object(fetch_place, "_run_git", side_effect=fetch_place.SourceUnavailable("offline")) as git:
            code, plan = self._run_report(apply=False)
            self.assertEqual(code, 0)
            self.assertEqual(plan["preflight"]["remote_availability"], "unchecked")
            git.assert_not_called()
            code, result = self._run_report()
        self.assertEqual(code, 4)
        self.assertEqual(result["preflight"]["blocking_required_components"], [
            {"ref": "module:remote", "kind": "module", "reason": "fetch-failed"}])
        self.assertFalse(self.workspace.exists())
        self.assertNotIn("activated", [item["action"] for item in result["activate"]])

    def test_unavailable_optional_source_has_no_receipt_and_does_not_block_install(self):
        self._add_remote("optional")
        with mock.patch.object(fetch_place, "_run_git", side_effect=fetch_place.SourceUnavailable("offline")):
            code, result = self._run_report()
        self.assertEqual(code, 0)
        self.assertEqual(result["optional_unavailable"], ["module:remote"])
        self.assertIn("optional-unavailable", [item["action"] for item in result["fetch"]])
        self.assertFalse((self.workspace / "modules/remote").exists())
        self.assertTrue((self.workspace / "skills/decide/SKILL.md").is_file())
        entries = json.loads((self.workspace / "ocean-dev.activation-log.json").read_text())["entries"]
        self.assertEqual({e["ref"] for e in entries}, {"module:present-module", "skill:decide"})

    def test_optional_checkout_head_and_identity_failures_are_fatal(self):
        self._add_remote("optional")
        for failure in ("init", "checkout", "head", "identity"):
            def git(args, cwd):
                invalid = args[0] == failure
                head = "b" * 40 if failure == "head" else "a" * 40
                return subprocess.CompletedProcess(args, int(invalid), head, "synthetic")

            with self.subTest(failure=failure), mock.patch.object(fetch_place, "_run_git", side_effect=git):
                code, report = self._run_report()
                self.assertEqual(code, 4)
                self.assertEqual(report["preflight"]["state"], "blocked")
                self.assertFalse(self.workspace.exists())

    def test_no_lazy_fetch_during_checkout_and_recipe_inspection(self):
        from tools import source_pins

        with mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 0, "ok", "")) as run:
            fetch_place._run_git_workspace_proof(["status"], self.root)
            fetch_place._run_git(["rev-parse", "HEAD"], self.root)
            source_pins._git(self.root, "status")
        for call in run.call_args_list:
            self.assertEqual(call.kwargs["env"]["GIT_NO_LAZY_FETCH"], "1")
            self.assertEqual(call.kwargs["env"]["GIT_ALLOW_PROTOCOL"], "")

    def test_apply_stops_before_writes_for_unresolved_required_skill(self):
        manifest_path = self.bundles_root / "manifests" / "bundles" / "b1" / "bundle.v1.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["components"][1]["requirement"] = "required"
        manifest.pop("content_hash", None)
        manifest["content_hash"] = canonical_hash(manifest)
        manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
        self.skeleton.write_text(json.dumps({
            "authority": {"runtime_authority": False},
            "bundle_refs": [{"ref": "b1", "content_hash": manifest["content_hash"]}],
            "rings": {"1": {"name": "core", "members": ["b1"]}},
        }), encoding="utf-8")
        self.registry_path.write_text(json.dumps({"components": []}), encoding="utf-8")

        output = []
        with mock.patch("sys.stdout", new=io.StringIO()):
            code = main(self._common_args(apply=True), emitter=output.append)
        self.assertEqual(code, 4)
        report = json.loads(output[-1])
        self.assertEqual(report["preflight"]["blocking_required_components"], [{
            "ref": "skill:decide", "kind": "skill", "reason": "unresolved",
        }])
        self.assertFalse(self.workspace.exists())

    def test_report_projects_metadata_for_an_ordinary_present_module(self):
        report_path = self.root / "report.json"

        code = main(self._common_args(apply=False) + ["--report", str(report_path)])

        self.assertEqual(code, 0)
        report = json.loads(report_path.read_text(encoding="utf-8"))
        modules = {item["ref"]: item for item in report["components"] if item["kind"] == "module"}
        module = modules["module:present-module"]
        self.assertEqual(module["status"], "resolved")
        self.assertEqual(module["detail"]["catalog_id"], "present-module")
        self.assertEqual(module["detail"]["provides"], ["module.present"])
        self.assertEqual(module["detail"]["requires"], ["routing.default"])
        self.assertEqual(module["detail"]["entrypoints"], {"cli": "present-module inspect"})
        self.assertEqual(module["detail"]["package"], "present-module")
        self.assertEqual(module["detail"]["kind"], "module")
        self.assertEqual(
            module["detail"]["local_path"],
            str((self.catalog_path.parent / "present-module").resolve(strict=False)),
        )

    def test_unbound_runtime_host_is_rejected_without_activation(self):
        catalog = json.loads(self.catalog_path.read_text(encoding="utf-8"))
        catalog["modules"][0].update({
            "kind": "runtime", "provides": ["runtime.host"],
            "entrypoints": {"service": "present-module serve"},
        })
        self.catalog_path.write_text(json.dumps(catalog), encoding="utf-8")
        output = []

        code = main(self._common_args(apply=True), emitter=output.append)

        self.assertEqual(code, 4)
        report = json.loads(output[-1])
        fetch = {outcome["ref"]: outcome for outcome in report["fetch"]}
        self.assertEqual(fetch["module:present-module"]["action"], "runtime-provider-requires-binding")
        self.assertEqual(report["preflight"]["state"], "blocked")
        self.assertEqual(report["preflight"]["blocking_required_components"], [{
            "ref": "module:present-module", "kind": "module", "reason": "runtime-provider-requires-binding",
        }])
        self.assertFalse(self.workspace.exists())

    def test_default_skills_dir_is_under_workspace_not_live_claude_skills(self):
        report_path = self.root / "report.json"
        main(self._common_args(apply=False) + ["--report", str(report_path)])
        report = json.loads(report_path.read_text(encoding="utf-8"))
        self.assertEqual(Path(report["skills_dir"]), self.workspace / "skills")
        self.assertNotEqual(Path(report["skills_dir"]), Path.home() / ".claude" / "skills")

    def test_apply_activates_the_skill_and_writes_an_activation_log(self):
        code = main(self._common_args(apply=True))
        self.assertEqual(code, 0)
        skills_dir = self.workspace / "skills"
        self.assertTrue((skills_dir / "decide" / "SKILL.md").is_file())
        log_path = self.workspace / "ocean-dev.activation-log.json"
        self.assertTrue(log_path.is_file())
        log = json.loads(log_path.read_text(encoding="utf-8"))
        refs = [e["ref"] for e in log["entries"]]
        self.assertIn("skill:decide", refs)

    def test_new_module_receipt_merges_with_existing_skill_rollback_entries(self):
        log_path = self.workspace / "ocean-dev.activation-log.json"
        prior_skill = self.workspace / "skills" / "decide"
        prior_skill.mkdir(parents=True)
        log_path.write_text(json.dumps({
            "schema": "ellmos.open-ocean-activation-log.v1",
            "entries": [{
                "type": "skill",
                "ref": "skill:decide",
                "id": "decide",
                "dest": str(prior_skill.resolve(strict=False)),
            }],
        }), encoding="utf-8")
        module_dest = self.workspace / "modules" / "software-endpoint-registry"
        outcome = SimpleNamespace(
            action="fetched",
            ref="module:software-endpoint-registry",
            detail={"dest": str(module_dest)},
        )

        write_activation_log(log_path, [outcome], [])
        write_activation_log(log_path, [outcome], [])

        merged = json.loads(log_path.read_text(encoding="utf-8"))
        self.assertEqual(
            [(entry["type"], entry["ref"]) for entry in merged["entries"]],
            [
                ("skill", "skill:decide"),
                ("module", "module:software-endpoint-registry"),
            ],
        )

    def test_malformed_existing_activation_log_is_not_overwritten(self):
        log_path = self.workspace / "ocean-dev.activation-log.json"
        log_path.parent.mkdir(parents=True)
        log_path.write_text('{"schema":"wrong","entries":[]}', encoding="utf-8")
        before = log_path.read_bytes()

        with self.assertRaises(ActivationLogError):
            write_activation_log(log_path, [], [{
                "action": "activated",
                "ref": "skill:decide",
                "skill_name": "decide",
                "detail": {"dest": str(self.workspace / "skills" / "decide")},
            }])

        self.assertEqual(log_path.read_bytes(), before)

    def test_conflicting_prior_receipt_stops_apply_before_activation(self):
        log_path = self.workspace / "ocean-dev.activation-log.json"
        log_path.parent.mkdir(parents=True)
        log_path.write_text(json.dumps({
            "schema": "ellmos.open-ocean-activation-log.v1",
            "entries": [{
                "type": "skill",
                "ref": "skill:decide",
                "id": "decide",
                "dest": str((self.root / "wrong-target" / "decide").resolve(strict=False)),
            }],
        }), encoding="utf-8")

        code = main(self._common_args(apply=True))

        self.assertEqual(code, 4)
        self.assertFalse((self.workspace / "skills" / "decide").exists())

    def test_apply_never_overwrites_a_preexisting_skill(self):
        skills_dir = self.workspace / "skills" / "decide"
        skills_dir.mkdir(parents=True)
        (skills_dir / "PRE-EXISTING.txt").write_text("do not touch")
        code = main(self._common_args(apply=True))
        self.assertEqual(code, 0)
        self.assertTrue((skills_dir / "PRE-EXISTING.txt").is_file())
        self.assertFalse((skills_dir / "SKILL.md").exists())

    def test_second_apply_run_is_a_clean_noop_not_a_failure(self):
        main(self._common_args(apply=True))
        code = main(self._common_args(apply=True))
        self.assertEqual(code, 0)

    def test_rollback_removes_what_apply_created(self):
        main(self._common_args(apply=True))
        skills_dir = self.workspace / "skills"
        self.assertTrue((skills_dir / "decide").is_dir())
        log_path = self.workspace / "ocean-dev.activation-log.json"
        code = main([
            "--rollback", str(log_path), "--workspace", str(self.workspace),
            "--skills-dir", str(skills_dir),
        ])
        self.assertEqual(code, 0)
        self.assertFalse((skills_dir / "decide").exists())

    def test_rollback_also_removes_a_placed_unbound_module(self):
        """T-20260903-113508213 Blocker 2: a "placed" module (an unbound
        component copied into the workspace by fetch_place._place_resolved_
        module, distinct from a "fetched" exact-bound one) used to be left
        out of the activation log entirely -- rollback could not undo it,
        contradicting the "undo every write this ran" promise."""
        code = main(self._common_args(apply=True))
        self.assertEqual(code, 0)
        module_dir = self.workspace / "modules" / "present-module"
        self.assertTrue(module_dir.is_dir())
        log = json.loads(
            (self.workspace / "ocean-dev.activation-log.json").read_text(encoding="utf-8")
        )
        self.assertIn(
            ("module", "module:present-module"),
            {(e["type"], e["ref"]) for e in log["entries"]},
        )

        code = main([
            "--rollback", str(self.workspace / "ocean-dev.activation-log.json"),
            "--workspace", str(self.workspace),
            "--skills-dir", str(self.workspace / "skills"),
        ])

        self.assertEqual(code, 0)
        self.assertFalse(module_dir.exists())

    def test_rollback_with_different_skill_target_fails_closed(self):
        main(self._common_args(apply=True))
        original = self.workspace / "skills" / "decide"
        other_workspace = self.root / "other-workspace"
        foreign = other_workspace / "skills" / "decide"
        foreign.mkdir(parents=True)
        (foreign / "FOREIGN.txt").write_text("keep")

        code = main([
            "--rollback", str(self.workspace / "ocean-dev.activation-log.json"),
            "--workspace", str(other_workspace),
            "--skills-dir", str(other_workspace / "skills"),
        ])

        self.assertEqual(code, 4)
        self.assertTrue((original / "SKILL.md").is_file())
        self.assertTrue((foreign / "FOREIGN.txt").is_file())

    def test_unknown_log_entry_fails_before_any_delete(self):
        target = self.workspace / "skills" / "decide"
        target.mkdir(parents=True)
        (target / "KEEP.txt").write_text("keep")
        log_path = self.root / "invalid-log.json"
        log_path.write_text(json.dumps({
            "schema": "ellmos.open-ocean-activation-log.v1",
            "entries": [{"type": "unknown", "ref": "skill:decide", "id": "decide", "dest": str(target)}],
        }), encoding="utf-8")

        code = main([
            "--rollback", str(log_path), "--workspace", str(self.workspace),
            "--skills-dir", str(self.workspace / "skills"),
        ])

        self.assertEqual(code, 4)
        self.assertTrue((target / "KEEP.txt").is_file())

    def test_module_delete_noop_is_not_reported_as_success(self):
        module_dest = self.workspace / "modules" / "module-a"
        module_dest.mkdir(parents=True)
        (module_dest / "KEEP.txt").write_text("keep")
        log_path = self.root / "module-log.json"
        log_path.write_text(json.dumps({
            "schema": "ellmos.open-ocean-activation-log.v1",
            "entries": [{"type": "module", "ref": "module:module-a", "dest": str(module_dest)}],
        }), encoding="utf-8")

        with mock.patch("tools.ocean_dev.force_rmtree", return_value=None):
            code = main([
                "--rollback", str(log_path), "--workspace", str(self.workspace),
                "--skills-dir", str(self.workspace / "skills"),
            ])

        self.assertEqual(code, 4)
        self.assertTrue((module_dest / "KEEP.txt").is_file())

    def test_legacy_module_log_uses_catalog_destination_case_on_posix(self):
        module_dest = self.workspace / "modules" / "catalog-name"
        module_dest.mkdir(parents=True)
        (module_dest / "created-by-apply.txt").write_text("remove")
        log_path = self.root / "legacy-case-log.json"
        log_path.write_text(json.dumps({
            "schema": "ellmos.open-ocean-activation-log.v1",
            "entries": [{
                "type": "module", "ref": "module:CATALOG-NAME", "dest": str(module_dest),
            }],
        }), encoding="utf-8")

        code = main([
            "--rollback", str(log_path), "--workspace", str(self.workspace),
            "--skills-dir", str(self.workspace / "skills"),
        ])

        self.assertEqual(code, 0)
        self.assertFalse(module_dest.exists())

    def test_explicit_skills_dir_can_target_a_real_looking_directory(self):
        """Proves the escape hatch works -- an operator who deliberately
        wants the live directory can still get it -- without this test suite
        itself ever touching a real ~/.claude/skills."""
        explicit_dir = self.root / "pretend-live-skills"
        code = main(self._common_args(apply=True, skills_dir=explicit_dir))
        self.assertEqual(code, 0)
        self.assertTrue((explicit_dir / "decide" / "SKILL.md").is_file())


class OceanDevRealGitFetchIntegrationTests(unittest.TestCase):
    """One end-to-end test with a real disposable git origin and a real skill
    source, proving one CLI invocation performs Fetch and Activate together,
    and that its one activation log lets --rollback undo both writes."""

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.origin = self.root / "origin"
        self.origin.mkdir()
        self._git(["init", "-q"], cwd=self.origin)
        (self.origin / "marker.txt").write_text("x")
        self._git(["add", "marker.txt"], cwd=self.origin)
        self._git(["-c", "user.email=t@example.invalid", "-c", "user.name=T", "commit", "-q", "-m", "i"], cwd=self.origin)
        self.sha = self._git(["rev-parse", "HEAD"], cwd=self.origin).stdout.strip()

        self.bundles_root = self.root / "bundles"
        (self.bundles_root / "manifests" / "bundles").mkdir(parents=True)
        self.catalog_path = self.root / "modules.catalog.json"
        self.registry_path = self.root / "skills-source" / "registry" / "components.json"
        self.workspace = self.root / "workspace"
        self.catalog_path.write_text(json.dumps({"modules": [{
            "id": "fetchable-module",
            "source_of_truth": {"type": "git-repository", "repository": str(self.origin)},
            "resolved_source": "not-actually-here", "version": self.sha, "visibility": "public",
        }]}), encoding="utf-8")
        skill_dir = self.root / "skills-source" / "skills" / "dev" / "decide"
        skill_dir.mkdir(parents=True)
        (skill_dir / "SKILL.md").write_text("---\nname: decide\n---\nbody", encoding="utf-8")
        self.registry_path.parent.mkdir(parents=True)
        self.registry_path.write_text(json.dumps({"components": [{
            "id": "skill:dev:decide", "name": "decide",
            "path": "skills/dev/decide/SKILL.md", "status": "active",
        }]}), encoding="utf-8")
        manifest = _bundle("b1", [
            _component("module", "fetchable-module", requirement="required"),
            _component("skill", "decide", requirement="recommended"),
        ])
        bundle_dir = self.bundles_root / "manifests" / "bundles" / "b1"
        bundle_dir.mkdir(parents=True)
        (bundle_dir / "bundle.v1.json").write_text(json.dumps(manifest), encoding="utf-8")
        self.skeleton = self.root / "skeleton.json"
        self.skeleton.write_text(json.dumps({
            "authority": {"runtime_authority": False},
            "bundle_refs": [{"ref": "b1", "content_hash": manifest["content_hash"]}],
            "rings": {"1": {"name": "core", "members": ["b1"]}},
        }), encoding="utf-8")

    @staticmethod
    def _git(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
        return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)

    def tearDown(self):
        self.temp.cleanup()

    def _apply_args(self):
        return [
            "--bundles-root", str(self.bundles_root), "--ring", "1", "--skeleton", str(self.skeleton),
            "--modules-catalog", str(self.catalog_path), "--skills-registry", str(self.registry_path),
            "--workspace", str(self.workspace), "--json", "--apply",
        ]

    def test_partial_clone_inspection_never_fetches_the_missing_blob(self):
        self._git(["config", "uploadpack.allowFilter", "true"], cwd=self.origin)
        partial = self.root / "partial"
        self._git(["clone", "--no-checkout", "--filter=blob:none", self.origin.as_uri(), str(partial)], cwd=self.root)
        def missing():
            return self._git(["rev-list", "--objects", "--missing=print", "HEAD"], cwd=partial).stdout.splitlines()
        before = missing()
        self.assertTrue(any(line.startswith("?") for line in before))
        for inspect in (fetch_place._run_git_workspace_proof, fetch_place._run_git):
            self.assertNotEqual(inspect(["show", "HEAD:marker.txt"], cwd=partial).returncode, 0)
        self.assertEqual(missing(), before)

    def test_required_checkout_displaced_between_preflight_and_place_blocks_activation(self):
        target = self.workspace / "modules/fetchable-module"
        stage = fetch_place.fetch_module_at_sha

        def displace(*args, **kwargs):
            result = stage(*args, **kwargs)
            if not kwargs["dry_run"]:
                target.mkdir(parents=True)
                (target / "foreign").write_bytes(b"keep")
            return result

        output = []
        with mock.patch.object(fetch_place, "fetch_module_at_sha", side_effect=displace):
            self.assertEqual(main(self._apply_args(), emitter=output.append), 4)
        self.assertEqual((target / "foreign").read_bytes(), b"keep")
        self.assertFalse((self.workspace / "skills").exists())
        self.assertFalse((self.workspace / "ocean-dev.activation-log.json").exists())

    def test_interrupted_copy_leaves_no_checkout_and_retry_succeeds(self):
        target = self.workspace / "modules/fetchable-module"

        def interrupt(source, candidate, **kwargs):
            candidate.mkdir()
            (candidate / "partial").write_bytes(b"not the complete checkout")
            raise OSError("copy interrupted")

        output = []
        with mock.patch.object(fetch_place.shutil, "copytree", side_effect=interrupt):
            self.assertEqual(main(self._apply_args(), emitter=output.append), 4)
        self.assertFalse(target.exists())
        self.assertFalse((self.workspace / "skills").exists())
        self.assertFalse((self.workspace / "ocean-dev.activation-log.json").exists())
        self.assertEqual(main(self._apply_args(), emitter=output.append), 0)
        self.assertTrue((target / "marker.txt").exists())

    def test_racing_empty_directory_is_never_replaced_or_claimed(self):
        target = self.workspace / "modules/fetchable-module"
        publish = fetch_place._publish_exclusive

        def race(candidate, dest):
            self.assertEqual(dest, target.resolve())
            target.mkdir()
            publish(candidate, dest)

        output = []
        with mock.patch.object(fetch_place, "_publish_exclusive", side_effect=race):
            self.assertEqual(main(self._apply_args(), emitter=output.append), 4)
        self.assertEqual(list(target.iterdir()), [])
        self.assertEqual(main(self._apply_args(), emitter=output.append), 4)
        self.assertEqual(json.loads(output[-1])["preflight"]["state"], "blocked")
        self.assertFalse((self.workspace / "skills").exists())
        self.assertFalse((self.workspace / "ocean-dev.activation-log.json").exists())

    def test_previous_target_survives_failure_then_retry_uses_the_staged_pin_once(self):
        args = self._apply_args()
        self.workspace.mkdir()
        original = self.workspace / "keep"
        original.write_bytes(b"old")
        catalog = self.catalog_path.read_bytes()
        self.catalog_path.write_bytes(catalog.replace(self.sha.encode(), b"a" * 40))
        output = []
        self.assertEqual(main(args, emitter=output.append), 4)
        self.assertEqual(list(self.workspace.iterdir()), [original])
        self.catalog_path.write_bytes(catalog)
        with mock.patch.object(fetch_place, "_run_git", wraps=fetch_place._run_git) as git:
            self.assertEqual(main(args, emitter=output.append), 0)
            self.assertEqual(main(args, emitter=output.append), 0)
        fetches = [call for call in git.call_args_list if call.args[0][0] == "fetch"]
        self.assertEqual(len(fetches), 1)
        self.assertFalse(fetches[0].kwargs["cwd"].is_relative_to(self.workspace))
        placed = json.loads(output[-2])["fetch"][0]
        dest = self.workspace / "modules/fetchable-module"
        self.assertEqual(Path(placed["detail"]["verification"]["workspace_path"]), dest.resolve())
        self.assertEqual(json.loads(output[-1])["fetch"][0]["action"], "present-in-workspace")
        self.assertEqual((dest / "marker.txt").read_text(), "x")
        self.assertEqual(original.read_bytes(), b"old")

    def test_one_apply_fetches_and_activates_then_one_rollback_removes_both(self):
        code = main([
            "--bundles-root", str(self.bundles_root), "--ring", "1", "--skeleton", str(self.skeleton),
            "--modules-catalog", str(self.catalog_path), "--skills-registry", str(self.registry_path),
            "--workspace", str(self.workspace), "--apply",
        ])
        self.assertEqual(code, 0)
        dest = self.workspace / "modules" / "fetchable-module"
        skill_dest = self.workspace / "skills" / "decide"
        self.assertTrue((dest / "marker.txt").is_file())
        self.assertTrue((skill_dest / "SKILL.md").is_file())

        log_path = self.workspace / "ocean-dev.activation-log.json"
        log = json.loads(log_path.read_text(encoding="utf-8"))
        self.assertEqual(
            [(entry["type"], entry["ref"]) for entry in log["entries"]],
            [("module", "module:fetchable-module"), ("skill", "skill:decide")],
        )
        self.assertEqual(log["entries"][0]["id"], "fetchable-module")
        code = main([
            "--rollback", str(log_path), "--workspace", str(self.workspace),
            "--skills-dir", str(self.workspace / "skills"),
        ])
        self.assertEqual(code, 0)
        self.assertFalse(dest.exists())
        self.assertFalse(skill_dest.exists())

    def test_rollback_with_different_workspace_preserves_original_and_foreign_targets(self):
        code = main([
            "--bundles-root", str(self.bundles_root), "--ring", "1", "--skeleton", str(self.skeleton),
            "--modules-catalog", str(self.catalog_path), "--skills-registry", str(self.registry_path),
            "--workspace", str(self.workspace), "--apply",
        ])
        self.assertEqual(code, 0)
        original_module = self.workspace / "modules" / "fetchable-module"
        original_skill = self.workspace / "skills" / "decide"

        other_workspace = self.root / "other-workspace"
        foreign_module = other_workspace / "modules" / "fetchable-module"
        foreign_skill = other_workspace / "skills" / "decide"
        foreign_module.mkdir(parents=True)
        foreign_skill.mkdir(parents=True)
        (foreign_module / "FOREIGN.txt").write_text("keep")
        (foreign_skill / "FOREIGN.txt").write_text("keep")

        code = main([
            "--rollback", str(self.workspace / "ocean-dev.activation-log.json"),
            "--workspace", str(other_workspace),
            "--skills-dir", str(other_workspace / "skills"),
        ])

        self.assertEqual(code, 4)
        self.assertTrue((original_module / "marker.txt").is_file())
        self.assertTrue((original_skill / "SKILL.md").is_file())
        self.assertTrue((foreign_module / "FOREIGN.txt").is_file())
        self.assertTrue((foreign_skill / "FOREIGN.txt").is_file())


class SkillHostFlagTests(unittest.TestCase):
    """`--skill-host` names the Activate adapter; `--host` stays a legacy alias.
    Guards the rename that removed the name clash with `ocean.py up --host`
    (a loopback network bind, unrelated)."""

    def test_unknown_adapter_fails_closed_under_both_spellings(self):
        for flag in ("--skill-host", "--host"):
            with self.subTest(flag=flag), mock.patch("sys.stderr", new=io.StringIO()) as err:
                code = main(["--bundles-root", "irrelevant", flag, "no-such-adapter"])
            self.assertEqual(code, 3)
            self.assertIn("unknown --skill-host 'no-such-adapter'", err.getvalue())


if __name__ == "__main__":
    unittest.main()
