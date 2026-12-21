"""Origin/main ancestry gate and private-pin allowlist tests for desktop packaging."""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

from tools import desktop_backend, package_desktop_runtime
from tools.desktop_backend import DesktopRuntimeError


def _run_git(git: Path, cwd: Path, *args: str) -> str:
    result = subprocess.run(
        [str(git), "-C", str(cwd), *args],
        stdin=subprocess.DEVNULL,
        capture_output=True,
        check=False,
        encoding="utf-8",
        errors="replace",
    )
    assert result.returncode == 0, f"git {' '.join(args)} failed: {result.stderr}"
    return result.stdout.strip()


def _commit_file(git: Path, repo: Path, relative_path: str, content: str, message: str) -> str:
    target = repo / relative_path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    _run_git(git, repo, "add", relative_path)
    _run_git(
        git,
        repo,
        "-c",
        "user.name=Ocean Test",
        "-c",
        "user.email=test@example.invalid",
        "-c",
        "commit.gpgSign=false",
        "commit",
        "--quiet",
        "-m",
        message,
    )
    return _run_git(git, repo, "rev-parse", "HEAD")


def _create_branched_repo(
    git: Path,
    base_dir: Path,
    name: str,
    seed_files: dict[str, str],
) -> dict[str, Any]:
    """Create a bare origin repo and commit main + unmerged branch snapshots."""
    remote = base_dir / "remotes" / f"{name}.git"
    work = base_dir / "work" / name
    remote.parent.mkdir(parents=True, exist_ok=True)
    work.parent.mkdir(parents=True, exist_ok=True)
    _run_git(git, base_dir, "init", "--bare", "--quiet", "-b", "main", str(remote))
    _run_git(git, base_dir, "clone", "--quiet", str(remote), str(work))
    _run_git(git, work, "checkout", "-B", "main")

    c0 = ""
    for idx, (rel_path, text) in enumerate(seed_files.items()):
        c0 = _commit_file(git, work, rel_path, text, f"seed-{idx}")
    c1 = _commit_file(git, work, ".main-tip", f"{name}-main-tip\n", "advance-main")
    _run_git(git, work, "push", "--quiet", "origin", "main")

    _run_git(git, work, "checkout", "-b", "feature/unmerged", c0)
    unmerged = _commit_file(git, work, ".unmerged-feature", f"{name}-unmerged\n", "unmerged-branch-commit")
    _run_git(git, work, "push", "--quiet", "origin", "feature/unmerged")
    _run_git(git, work, "checkout", "--quiet", "main")

    return {
        "remote": remote,
        "main_ancestor": c0,
        "main_head": c1,
        "unmerged": unmerged,
    }


_CANONICAL_REMOTE_URLS = {
    "ocean": "https://github.com/open201miles/201miles-adaptive-installer.git",
    "bach": "https://github.com/ellmos-ai/bach.git",
    "gui": "https://github.com/open201miles/201miles-universal-gui.git",
}


def _clone_snapshot(
    git: Path,
    remote: Path,
    target: Path,
    commit: str,
    *,
    strip_origin: bool = False,
    origin_url: str | None = None,
) -> Path:
    target.parent.mkdir(parents=True, exist_ok=True)
    _run_git(git, remote.parent, "clone", "--quiet", str(remote), str(target))
    _run_git(git, target, "checkout", "--detach", commit)
    if strip_origin:
        _run_git(git, target, "remote", "remove", "origin")
        for ref in _run_git(git, target, "for-each-ref", "--format=%(refname)", "refs/heads", "refs/remotes").splitlines():
            if ref.strip():
                _run_git(git, target, "update-ref", "-d", ref.strip())
    elif origin_url is not None:
        _run_git(git, target, "remote", "set-url", "origin", origin_url)
    return target


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


@pytest.fixture(scope="module")
def source_repo_templates(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    """Create cached Git repository templates once so each test clones by fast tree copy."""
    git_executable = shutil.which("git")
    if git_executable is None:
        pytest.skip("Git is required for desktop packaging gate tests")
    git = Path(git_executable)

    root = tmp_path_factory.mktemp("msix-gate-git-templates")
    gui_zip_template = root / "gui.zip"
    with zipfile.ZipFile(gui_zip_template, "w") as archive:
        archive.writestr("index.html", "<html><body>test</body></html>")
    gui_zip_bytes = gui_zip_template.read_bytes()
    gui_zip_sha256 = hashlib.sha256(gui_zip_bytes).hexdigest()

    gui_info = _create_branched_repo(git, root, "gui", {"index.html": "<html></html>\n"})
    ocean_info = _create_branched_repo(
        git,
        root,
        "ocean",
        {"tools/desktop_backend.py": "def main():\n    return 0\n"},
    )
    bach_info = _create_branched_repo(
        git,
        root,
        "bach",
        {
            "system/gui/kit_manifest.json": json.dumps(
                {
                    "pinned_source_commit": gui_info["main_head"],
                    "release_archive_sha256": gui_zip_sha256,
                }
            )
            + "\n"
        },
    )
    recipe_info = _create_branched_repo(git, root, "recipe", {"bundles.json": "{}\n"})
    wiki_info = _create_branched_repo(git, root, "wiki", {"module.py": "NAME = 'wiki'\n"})

    snap_root = root / "snapshots"
    snapshots: dict[str, dict[str, Path]] = {
        "ocean": {
            "main_head": _clone_snapshot(
                git,
                ocean_info["remote"],
                snap_root / "ocean-main_head",
                ocean_info["main_head"],
                origin_url=_CANONICAL_REMOTE_URLS["ocean"],
            ),
            "unmerged": _clone_snapshot(
                git,
                ocean_info["remote"],
                snap_root / "ocean-unmerged",
                ocean_info["unmerged"],
                origin_url=_CANONICAL_REMOTE_URLS["ocean"],
            ),
            "stripped_main_head": _clone_snapshot(
                git, ocean_info["remote"], snap_root / "ocean-stripped_main", ocean_info["main_head"], strip_origin=True
            ),
        },
        "bach": {
            "main_head": _clone_snapshot(
                git,
                bach_info["remote"],
                snap_root / "bach-main_head",
                bach_info["main_head"],
                origin_url=_CANONICAL_REMOTE_URLS["bach"],
            ),
            "main_ancestor": _clone_snapshot(
                git,
                bach_info["remote"],
                snap_root / "bach-main_ancestor",
                bach_info["main_ancestor"],
                origin_url=_CANONICAL_REMOTE_URLS["bach"],
            ),
            "unmerged": _clone_snapshot(
                git,
                bach_info["remote"],
                snap_root / "bach-unmerged",
                bach_info["unmerged"],
                origin_url=_CANONICAL_REMOTE_URLS["bach"],
            ),
            "stripped_main_head": _clone_snapshot(
                git, bach_info["remote"], snap_root / "bach-stripped_main", bach_info["main_head"], strip_origin=True
            ),
            "stripped_unmerged": _clone_snapshot(
                git, bach_info["remote"], snap_root / "bach-stripped_unmerged", bach_info["unmerged"], strip_origin=True
            ),
        },
        "gui": {
            "main_head": _clone_snapshot(
                git,
                gui_info["remote"],
                snap_root / "gui-main_head",
                gui_info["main_head"],
                origin_url=_CANONICAL_REMOTE_URLS["gui"],
            ),
            "main_ancestor": _clone_snapshot(
                git,
                gui_info["remote"],
                snap_root / "gui-main_ancestor",
                gui_info["main_ancestor"],
                origin_url=_CANONICAL_REMOTE_URLS["gui"],
            ),
            "unmerged": _clone_snapshot(
                git,
                gui_info["remote"],
                snap_root / "gui-unmerged",
                gui_info["unmerged"],
                origin_url=_CANONICAL_REMOTE_URLS["gui"],
            ),
        },
        "recipe": {
            "main_head": _clone_snapshot(git, recipe_info["remote"], snap_root / "recipe-main_head", recipe_info["main_head"]),
        },
        "wiki": {
            "main_head": _clone_snapshot(git, wiki_info["remote"], snap_root / "wiki-main_head", wiki_info["main_head"]),
        },
    }
    return {
        "git": git,
        "gui_zip_bytes": gui_zip_bytes,
        "gui_zip_sha256": gui_zip_sha256,
        "commits": {
            "ocean": ocean_info,
            "bach": bach_info,
            "gui": gui_info,
            "recipe": recipe_info,
            "wiki": wiki_info,
        },
        "snapshots": snapshots,
    }


def _build_package_fixture(
    templates: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    ocean_ref: str = "main_head",
    bach_ref: str = "main_head",
    gui_ref: str = "main_head",
    strip_ocean_origin: bool = False,
    strip_bach_origin: bool = False,
    bundle_gui_repo: bool = False,
) -> dict[str, Any]:
    git: Path = templates["git"]
    snapshots: dict[str, dict[str, Path]] = templates["snapshots"]
    commits: dict[str, dict[str, Any]] = templates["commits"]

    resources = tmp_path / "resources"
    resources.mkdir(parents=True)
    resolved_resources = resources.resolve()

    # Keep genuine _package_path enforcement for every package path except git.exe,
    # because Windows portable git/cmd/git.exe requires sibling mingw64 DLLs when copied alone.
    fake_git_placeholder = resources / "git" / "cmd" / "git.exe"
    fake_git_placeholder.parent.mkdir(parents=True, exist_ok=True)
    fake_git_placeholder.write_bytes(b"placeholder")
    fake_python = resources / "python" / "python.exe"
    fake_python.parent.mkdir(parents=True, exist_ok=True)
    fake_python.write_bytes(b"placeholder")
    real_package_path = package_desktop_runtime._package_path

    def _resolve_package_path(root: Path, relative_path: str) -> Path:
        if root == resolved_resources and relative_path == "git/cmd/git.exe":
            return git
        return real_package_path(root, relative_path)

    monkeypatch.setattr(package_desktop_runtime, "_package_path", _resolve_package_path)

    composition = resources / "composition"
    composition.mkdir(parents=True, exist_ok=True)
    (composition / "gui.zip").write_bytes(templates["gui_zip_bytes"])

    ocean_key = f"stripped_{ocean_ref}" if strip_ocean_origin else ocean_ref
    bach_key = f"stripped_{bach_ref}" if strip_bach_origin else bach_ref
    ocean_pkg = resources / "ocean"
    bach_pkg = composition / "bach"
    shutil.copytree(snapshots["ocean"][ocean_key], ocean_pkg)
    shutil.copytree(snapshots["bach"][bach_key], bach_pkg)
    shutil.copytree(snapshots["recipe"]["main_head"], composition / "recipe")
    shutil.copytree(snapshots["wiki"]["main_head"], composition / "module-mirrors" / "wiki")
    if bundle_gui_repo:
        shutil.copytree(snapshots["gui"][gui_ref], composition / "gui")

    gui_commit = commits["gui"][gui_ref]
    _write_json(
        bach_pkg / "system/gui/kit_manifest.json",
        {
            "pinned_source_commit": gui_commit,
            "release_archive_sha256": templates["gui_zip_sha256"],
        },
    )

    bach_commit = commits["bach"][bach_ref]
    mirror_commit = commits["wiki"]["main_head"]

    _write_json(
        composition / "modules.template.json",
        {
            "modules": [
                {
                    "id": "bach",
                    "commit_sha": bach_commit,
                    "source_of_truth": {"repository": "bundled-source:bach"},
                },
                {
                    "id": "wiki",
                    "commit_sha": mirror_commit,
                    "source_of_truth": {"repository": "https://github.com/open201miles/wiki"},
                },
            ]
        },
    )
    _write_json(
        composition / "bindings.template.json",
        {
            "bindings": {
                "module:bach": {
                    "repository": "bundled-source:bach",
                    "commit": bach_commit,
                }
            }
        },
    )
    _write_json(composition / "skills/registry/components.json", {"components": []})
    _write_json(composition / "source-pins.json", {"pins": {}})
    _write_json(composition / "system.json", {"schema": "test"})

    return {
        "git": git,
        "resources": resources,
        "composition": composition,
        "snapshots": snapshots,
        "ocean": commits["ocean"],
        "bach": commits["bach"],
        "gui": commits["gui"],
        "ocean_pkg": ocean_pkg,
        "bach_pkg": bach_pkg,
        "ocean_commit": commits["ocean"][ocean_ref],
        "bach_commit": bach_commit,
        "gui_commit": gui_commit,
    }


def test_prepare_resources_accepts_origin_main_head_and_ancestor(
    source_repo_templates: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _build_package_fixture(
        source_repo_templates,
        tmp_path,
        monkeypatch,
        ocean_ref="main_head",
        bach_ref="main_ancestor",
        gui_ref="main_ancestor",
    )
    gui_reference = tmp_path / "ref-gui"
    shutil.copytree(fixture["snapshots"]["gui"]["main_head"], gui_reference)

    index = package_desktop_runtime.prepare_resources(
        fixture["resources"],
        gui_reference_repo=gui_reference,
    )

    assert index["ocean_commit"] == fixture["ocean"]["main_head"]
    assert index["bach_commit"] == fixture["bach"]["main_ancestor"]
    assert index["gui_source_commit"] == fixture["gui"]["main_ancestor"]
    provenance = index["source_provenance"]
    assert provenance["ocean"] == {
        "commit": fixture["ocean"]["main_head"],
        "status": "origin_main_ancestor",
        "main_ref": "origin/main",
        "main_commit": fixture["ocean"]["main_head"],
        "reference_repo": "packaged",
        "remote_name": "origin",
        "remote_url": _CANONICAL_REMOTE_URLS["ocean"],
    }
    assert provenance["bach"] == {
        "commit": fixture["bach"]["main_ancestor"],
        "status": "origin_main_ancestor",
        "main_ref": "origin/main",
        "main_commit": fixture["bach"]["main_head"],
        "reference_repo": "packaged",
        "remote_name": "origin",
        "remote_url": _CANONICAL_REMOTE_URLS["bach"],
    }
    assert provenance["gui"] == {
        "commit": fixture["gui"]["main_ancestor"],
        "status": "origin_main_ancestor",
        "main_ref": "origin/main",
        "main_commit": fixture["gui"]["main_head"],
        "reference_repo": "external_reference",
        "remote_name": "origin",
        "remote_url": _CANONICAL_REMOTE_URLS["gui"],
    }
    assert (fixture["resources"] / "desktop_backend.py").is_file()
    written_index = json.loads((fixture["composition"] / "desktop-runtime.json").read_text(encoding="utf-8"))
    assert written_index == index
    identity = desktop_backend._desktop_package_identity(written_index, None)
    assert len(identity["fingerprint"]) == 64


def test_prepare_resources_rejects_gui_archive_without_reference_repo(
    source_repo_templates: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _build_package_fixture(source_repo_templates, tmp_path, monkeypatch)
    with pytest.raises(DesktopRuntimeError, match=r"Paketbau-Gate \(gui\).*--gui-reference-repo"):
        package_desktop_runtime.prepare_resources(fixture["resources"])

    assert not (fixture["resources"] / "desktop_backend.py").exists()
    assert not (fixture["composition"] / "desktop-runtime.json").exists()


@pytest.mark.parametrize("target_component", ["bach", "ocean", "gui_bundled", "gui_reference"])
def test_prepare_resources_rejects_unmerged_commits_fail_closed(
    source_repo_templates: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    target_component: str,
) -> None:
    kwargs: dict[str, Any] = {}
    if target_component == "bach":
        kwargs["bach_ref"] = "unmerged"
    elif target_component == "ocean":
        kwargs["ocean_ref"] = "unmerged"
    elif target_component == "gui_bundled":
        kwargs["gui_ref"] = "unmerged"
        kwargs["bundle_gui_repo"] = True
    elif target_component == "gui_reference":
        kwargs["gui_ref"] = "unmerged"

    fixture = _build_package_fixture(source_repo_templates, tmp_path, monkeypatch, **kwargs)
    gui_reference = None
    if target_component == "gui_reference":
        gui_reference = tmp_path / "ref-gui"
        shutil.copytree(fixture["snapshots"]["gui"]["unmerged"], gui_reference)

    expected_component = "gui" if target_component.startswith("gui_") else target_component
    with pytest.raises(DesktopRuntimeError, match=rf"Paketbau-Gate \({expected_component}\).*kein Vorfahre"):
        package_desktop_runtime.prepare_resources(
            fixture["resources"],
            gui_reference_repo=gui_reference,
        )

    assert not (fixture["resources"] / "desktop_backend.py").exists()
    assert not (fixture["composition"] / "desktop-runtime.json").exists()


def test_prepare_resources_rejects_missing_origin_main_without_allowlist(
    source_repo_templates: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _build_package_fixture(
        source_repo_templates,
        tmp_path,
        monkeypatch,
        strip_bach_origin=True,
    )
    with pytest.raises(DesktopRuntimeError, match=r"Paketbau-Gate \(bach\): Referenz 'origin/main' fehlt"):
        package_desktop_runtime.prepare_resources(fixture["resources"])

    assert not (fixture["resources"] / "desktop_backend.py").exists()
    assert not (fixture["composition"] / "desktop-runtime.json").exists()


def test_prepare_resources_accepts_stripped_origin_with_reference_repos_or_custom_ref(
    source_repo_templates: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _build_package_fixture(
        source_repo_templates,
        tmp_path,
        monkeypatch,
        strip_ocean_origin=True,
        strip_bach_origin=True,
        bundle_gui_repo=True,
    )
    ref_ocean = tmp_path / "ref-ocean"
    ref_bach = tmp_path / "ref-bach"
    shutil.copytree(fixture["snapshots"]["ocean"]["main_head"], ref_ocean)
    shutil.copytree(fixture["snapshots"]["bach"]["main_head"], ref_bach)

    index = package_desktop_runtime.prepare_resources(
        fixture["resources"],
        ocean_reference_repo=ref_ocean,
        bach_reference_repo=ref_bach,
    )
    assert index["source_provenance"]["ocean"]["reference_repo"] == "external_reference"
    assert index["source_provenance"]["bach"]["reference_repo"] == "external_reference"

    # Full remote-tracking ref syntax is accepted.
    remote_ref_index = package_desktop_runtime.prepare_resources(
        fixture["resources"],
        ocean_reference_repo=ref_ocean,
        bach_reference_repo=ref_bach,
        main_ref="refs/remotes/origin/main",
    )
    assert remote_ref_index["source_provenance"]["bach"]["main_ref"] == "refs/remotes/origin/main"
    assert remote_ref_index["source_provenance"]["bach"]["remote_name"] == "origin"
    assert remote_ref_index["source_provenance"]["bach"]["reference_repo"] == "external_reference"

    # Local branch refs are rejected even if present inside the staged clone.
    _run_git(fixture["git"], fixture["ocean_pkg"], "update-ref", "refs/heads/release-main", fixture["ocean"]["main_head"])
    _run_git(fixture["git"], fixture["bach_pkg"], "update-ref", "refs/heads/release-main", fixture["bach"]["main_head"])
    _run_git(fixture["git"], fixture["composition"] / "gui", "update-ref", "refs/heads/release-main", fixture["gui"]["main_head"])
    with pytest.raises(DesktopRuntimeError, match="Remote-Tracking-Referenz"):
        package_desktop_runtime.prepare_resources(
            fixture["resources"],
            main_ref="refs/heads/release-main",
        )


@pytest.mark.parametrize(
    "bad_ref",
    [
        "",
        "main",
        "HEAD",
        "origin/HEAD",
        "refs/heads/main",
        "refs/tags/v1.0.0",
        "refs/origin/main",
        "origin/../main",
        "origin/main.lock",
        "origin/main@{0}",
        "origin//main",
        "origin/main/",
        "--upload-pack=evil",
        "origin/main ",
        "origin/my branch",
        r"origin\main",
    ],
)
def test_validate_main_ref_rejects_non_remote_tracking_or_unsafe_refs(bad_ref: str) -> None:
    with pytest.raises(DesktopRuntimeError, match="Main-Referenz"):
        package_desktop_runtime._validate_main_ref(bad_ref)


def test_prepare_resources_accepts_legacy_redirect_and_ssh_remote_urls(
    source_repo_templates: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _build_package_fixture(source_repo_templates, tmp_path, monkeypatch, bundle_gui_repo=True)
    _run_git(fixture["git"], fixture["ocean_pkg"], "remote", "set-url", "origin", "https://github.com/ellmos-ai/open-ocean")
    _run_git(fixture["git"], fixture["bach_pkg"], "remote", "set-url", "origin", "git@github.com:ellmos-ai/bach.git")
    _run_git(
        fixture["git"],
        fixture["composition"] / "gui",
        "remote",
        "set-url",
        "origin",
        "ssh://git@github.com/ellmos-ai/ellmos-system-gui.git",
    )

    index = package_desktop_runtime.prepare_resources(fixture["resources"])
    assert index["source_provenance"]["ocean"]["remote_url"] == "https://github.com/ellmos-ai/open-ocean"
    assert index["source_provenance"]["bach"]["remote_url"] == "git@github.com:ellmos-ai/bach.git"
    assert index["source_provenance"]["gui"]["remote_url"] == "ssh://git@github.com/ellmos-ai/ellmos-system-gui.git"


@pytest.mark.parametrize(
    "bad_url",
    [
        "https://github.com/attacker-fork/bach.git",
        "http://github.com/ellmos-ai/bach.git",
        "https://user:token@github.com/ellmos-ai/bach.git",
        "https://github.com.evil.example/ellmos-ai/bach.git",
        "https://github.com/ellmos-ai/bach.git?ref=main",
        "file:///tmp/bach.git",
        r"C:\local\bach.git",
    ],
)
def test_prepare_resources_rejects_unexpected_or_unsafe_remote_url(
    source_repo_templates: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bad_url: str,
) -> None:
    fixture = _build_package_fixture(source_repo_templates, tmp_path, monkeypatch, bundle_gui_repo=True)
    _run_git(fixture["git"], fixture["bach_pkg"], "remote", "set-url", "origin", bad_url)
    with pytest.raises(DesktopRuntimeError, match=r"Paketbau-Gate \(bach\): Remote-URL"):
        package_desktop_runtime.prepare_resources(fixture["resources"])


def test_prepare_resources_rejects_missing_remote_url(
    source_repo_templates: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _build_package_fixture(source_repo_templates, tmp_path, monkeypatch, bundle_gui_repo=True)
    _run_git(fixture["git"], fixture["bach_pkg"], "config", "--unset", "remote.origin.url")
    with pytest.raises(DesktopRuntimeError, match=r"Paketbau-Gate \(bach\): Remote-URL für 'origin' fehlt"):
        package_desktop_runtime.prepare_resources(fixture["resources"])


def test_private_pin_allowlist_validates_optional_repository_field(
    source_repo_templates: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _build_package_fixture(
        source_repo_templates,
        tmp_path,
        monkeypatch,
        bach_ref="unmerged",
        bundle_gui_repo=True,
    )
    _run_git(fixture["git"], fixture["bach_pkg"], "remote", "set-url", "origin", "https://github.com/org/private-bach.git")
    allowlist_path = tmp_path / "allowlist.json"
    _write_json(
        allowlist_path,
        {
            "schema": package_desktop_runtime.PRIVATE_PIN_ALLOWLIST_SCHEMA,
            "pins": [
                {
                    "component": "bach",
                    "commit": fixture["bach"]["unmerged"],
                    "provenance": "Privater Integrations-Pin",
                    "repository": "https://github.com/org/private-bach.git",
                }
            ],
        },
    )
    index = package_desktop_runtime.prepare_resources(fixture["resources"], private_pin_allowlist=allowlist_path)
    assert index["source_provenance"]["bach"]["remote_url"] == "https://github.com/org/private-bach.git"

    _write_json(
        allowlist_path,
        {
            "schema": package_desktop_runtime.PRIVATE_PIN_ALLOWLIST_SCHEMA,
            "pins": [
                {
                    "component": "bach",
                    "commit": fixture["bach"]["unmerged"],
                    "provenance": "Falsch deklariertes Allowlist-Repo",
                    "repository": "https://github.com/org/other-repo.git",
                }
            ],
        },
    )
    with pytest.raises(DesktopRuntimeError, match="Allowlist-Repository"):
        package_desktop_runtime.prepare_resources(fixture["resources"], private_pin_allowlist=allowlist_path)


def test_prepare_resources_rejects_broken_explicit_reference_repo_or_missing_allowlist(
    source_repo_templates: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _build_package_fixture(source_repo_templates, tmp_path, monkeypatch)
    not_a_repo = tmp_path / "plain-dir"
    not_a_repo.mkdir()
    with pytest.raises(DesktopRuntimeError, match="kein gültiges Git-Repository"):
        package_desktop_runtime.prepare_resources(
            fixture["resources"],
            bach_reference_repo=not_a_repo,
        )
    with pytest.raises(DesktopRuntimeError, match="nicht gefunden"):
        package_desktop_runtime.prepare_resources(
            fixture["resources"],
            private_pin_allowlist=tmp_path / "missing-allowlist.json",
        )


def test_prepare_resources_rejects_stripped_unmerged_commit_against_reference_repo(
    source_repo_templates: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _build_package_fixture(
        source_repo_templates,
        tmp_path,
        monkeypatch,
        bach_ref="unmerged",
        strip_bach_origin=True,
    )
    ref_bach = tmp_path / "ref-bach"
    shutil.copytree(fixture["snapshots"]["bach"]["unmerged"], ref_bach)
    with pytest.raises(DesktopRuntimeError, match=r"Paketbau-Gate \(bach\).*kein Vorfahre"):
        package_desktop_runtime.prepare_resources(
            fixture["resources"],
            bach_reference_repo=ref_bach,
        )


@pytest.mark.parametrize("bundle_gui_repo", [False, True])
def test_prepare_resources_allows_explicit_private_pin_allowlist_with_provenance(
    source_repo_templates: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bundle_gui_repo: bool,
) -> None:
    fixture = _build_package_fixture(
        source_repo_templates,
        tmp_path,
        monkeypatch,
        bach_ref="unmerged",
        gui_ref="unmerged",
        bundle_gui_repo=bundle_gui_repo,
    )
    allowlist_path = tmp_path / "private-pins.json"
    _write_json(
        allowlist_path,
        {
            "schema": package_desktop_runtime.PRIVATE_PIN_ALLOWLIST_SCHEMA,
            "pins": [
                {
                    "component": "bach",
                    "commit": fixture["bach"]["unmerged"],
                    "provenance": "Freigegebener privater Integrations-Pin für Vorabpaket",
                    "ticket": "T-EXAMPLE-001",
                    "approved_by": "release-gate",
                },
                {
                    "component": "gui",
                    "commit": fixture["gui"]["unmerged"],
                    "provenance": "Privater GUI-Kit-Vorabpin laut Prüflauf",
                },
            ],
        },
    )

    index = package_desktop_runtime.prepare_resources(
        fixture["resources"],
        private_pin_allowlist=allowlist_path,
    )
    bach_prov = index["source_provenance"]["bach"]
    assert bach_prov["status"] == "private_pin_allowlist"
    assert bach_prov["commit"] == fixture["bach"]["unmerged"]
    assert bach_prov["provenance"] == "Freigegebener privater Integrations-Pin für Vorabpaket"
    assert bach_prov["ticket"] == "T-EXAMPLE-001"
    assert bach_prov["approved_by"] == "release-gate"
    assert str(allowlist_path) not in json.dumps(index)

    gui_prov = index["source_provenance"]["gui"]
    assert gui_prov["status"] == "private_pin_allowlist"
    assert gui_prov["commit"] == fixture["gui"]["unmerged"]
    assert gui_prov.get("reference_repo") == ("packaged" if bundle_gui_repo else None)
    assert gui_prov["provenance"] == "Privater GUI-Kit-Vorabpin laut Prüflauf"
    assert index["source_provenance"]["ocean"]["status"] == "origin_main_ancestor"


def test_private_pin_allowlist_does_not_bypass_unlisted_unmerged_component(
    source_repo_templates: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixture = _build_package_fixture(
        source_repo_templates,
        tmp_path,
        monkeypatch,
        bach_ref="unmerged",
        ocean_ref="unmerged",
    )
    allowlist_path = tmp_path / "private-pins.json"
    _write_json(
        allowlist_path,
        {
            "schema": package_desktop_runtime.PRIVATE_PIN_ALLOWLIST_SCHEMA,
            "pins": [
                {
                    "component": "bach",
                    "commit": fixture["bach"]["unmerged"],
                    "provenance": "Freigegebener privater Integrations-Pin",
                }
            ],
        },
    )
    with pytest.raises(DesktopRuntimeError, match=r"Paketbau-Gate \(ocean\).*kein Vorfahre"):
        package_desktop_runtime.prepare_resources(
            fixture["resources"],
            private_pin_allowlist=allowlist_path,
        )


@pytest.mark.parametrize(
    "bad_payload",
    [
        {"schema": "wrong.schema.v1", "pins": []},
        {"schema": package_desktop_runtime.PRIVATE_PIN_ALLOWLIST_SCHEMA},
        {"schema": package_desktop_runtime.PRIVATE_PIN_ALLOWLIST_SCHEMA, "pins": [], "extra": 1},
        {
            "schema": package_desktop_runtime.PRIVATE_PIN_ALLOWLIST_SCHEMA,
            "pins": [{"component": "bach", "commit": "a" * 40}],
        },
        {
            "schema": package_desktop_runtime.PRIVATE_PIN_ALLOWLIST_SCHEMA,
            "pins": [{"component": "bach", "commit": "a" * 40, "provenance": "   "}],
        },
        {
            "schema": package_desktop_runtime.PRIVATE_PIN_ALLOWLIST_SCHEMA,
            "pins": [{"component": "recipe", "commit": "a" * 40, "provenance": "invalid component"}],
        },
        {
            "schema": package_desktop_runtime.PRIVATE_PIN_ALLOWLIST_SCHEMA,
            "pins": [{"component": "bach", "commit": "A" * 40, "provenance": "uppercase sha rejected"}],
        },
        {
            "schema": package_desktop_runtime.PRIVATE_PIN_ALLOWLIST_SCHEMA,
            "pins": [
                {"component": "bach", "commit": "a" * 40, "provenance": "first"},
                {"component": "bach", "commit": "a" * 40, "provenance": "duplicate"},
            ],
        },
        {
            "schema": package_desktop_runtime.PRIVATE_PIN_ALLOWLIST_SCHEMA,
            "pins": [{"component": "bach", "commit": "a" * 40, "provenance": "ok", "unexpected": "x"}],
        },
    ],
)
def test_private_pin_allowlist_rejects_malformed_or_unprovenanced_entries(
    source_repo_templates: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bad_payload: dict[str, Any],
) -> None:
    fixture = _build_package_fixture(source_repo_templates, tmp_path, monkeypatch)
    allowlist_path = tmp_path / "bad-allowlist.json"
    _write_json(allowlist_path, bad_payload)
    with pytest.raises(DesktopRuntimeError, match="Allowlist"):
        package_desktop_runtime.prepare_resources(
            fixture["resources"],
            private_pin_allowlist=allowlist_path,
        )


def test_package_desktop_runtime_cli_gate_and_provenance_output(
    source_repo_templates: dict[str, Any],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fixture = _build_package_fixture(source_repo_templates, tmp_path, monkeypatch, bach_ref="unmerged")

    monkeypatch.setattr(
        sys,
        "argv",
        ["package_desktop_runtime", "--resources", str(fixture["resources"])],
    )
    assert package_desktop_runtime.main() == 1
    captured_fail = capsys.readouterr()
    assert "mile201-Desktop-Paket:" in captured_fail.err
    assert "kein Vorfahre" in captured_fail.err
    assert not (fixture["composition"] / "desktop-runtime.json").exists()

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "package_desktop_runtime",
            "--resources",
            str(fixture["resources"]),
            "--main-ref=--upload-pack=evil",
        ],
    )
    assert package_desktop_runtime.main() == 1
    assert "Main-Referenz" in capsys.readouterr().err

    allowlist_path = tmp_path / "allowlist.json"
    _write_json(
        allowlist_path,
        {
            "schema": package_desktop_runtime.PRIVATE_PIN_ALLOWLIST_SCHEMA,
            "pins": [
                {
                    "component": "bach",
                    "commit": fixture["bach"]["unmerged"],
                    "provenance": "CLI-Test für explizite Privat-Pin-Allowlist",
                }
            ],
        },
    )
    gui_reference = tmp_path / "ref-gui"
    shutil.copytree(fixture["snapshots"]["gui"]["main_head"], gui_reference)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "package_desktop_runtime",
            "--resources",
            str(fixture["resources"]),
            "--private-pin-allowlist",
            str(allowlist_path),
            "--gui-reference-repo",
            str(gui_reference),
        ],
    )
    assert package_desktop_runtime.main() == 0
    captured_ok = capsys.readouterr()
    output = json.loads(captured_ok.out)
    assert output["schema"] == package_desktop_runtime.RESOURCE_SCHEMA
    assert output["ocean"] == fixture["ocean"]["main_head"]
    assert output["modules"] == 1
    assert output["source_provenance"]["bach"]["status"] == "private_pin_allowlist"
    assert output["source_provenance"]["gui"]["status"] == "origin_main_ancestor"
    assert output["source_provenance"]["gui"]["reference_repo"] == "external_reference"


@pytest.mark.parametrize("url", [
    "https://github.com/ellmos-ai/bach.git",
    "git@github.com:ellmos-ai/bach.git",
    "ssh://git@ssh.github.com:443/ellmos-ai/bach.git",
])
def test_review_public_url_and_slug(url):
    for expected in [None, "ellmos-ai/bach"]:
        package_desktop_runtime._verify_remote_url(
            component="bach", remote_name="origin", remote_url=url, expected_repository=expected,
        )


@pytest.mark.parametrize("url", [
    "git@github.com/ellmos-ai/bach.git", "ssh://git@github.com:ellmos-ai/bach.git",
    "https://github.com/ellmos-ai/.git", "http://example.invalid/a/b",
    "https://placeholder@example.invalid/a/b", "file:" + "///example.invalid/a/b",
])
def test_review_invalid_url_not_echoed(url):
    with pytest.raises(DesktopRuntimeError) as error:
        package_desktop_runtime._verify_remote_url(
            component="bach", remote_name="origin", remote_url=url, expected_repository=url,
        )
    assert url not in str(error.value)


def test_review_gui_repository_needs_reference():
    with pytest.raises(DesktopRuntimeError, match="--gui-reference-repo"):
        package_desktop_runtime._verify_source_ancestry(
            git=Path("git"), component="gui", commit="a" * 40, check_repo=None,
            uses_external_reference=False, main_ref="origin/main", remote_name="origin",
            allowlist={("gui", "a" * 40): {"repository": "org/gui", "provenance": "fixture"}},
        )


@pytest.mark.parametrize("with_repository", [True, False])
def test_review_private_ancestor_keeps_approval(monkeypatch, with_repository):
    private = "https://example.invalid/team/fixture.git"
    commit = "a" * 40
    entry = {"provenance": "synthetic", "ticket": "fixture"}
    if with_repository:
        entry["repository"] = private
    monkeypatch.setattr(package_desktop_runtime, "_read_remote_url", lambda *a, **kw: private)
    def probe(*args):
        output = f"refs/remotes/origin/main\t{commit}\t\n" if args[2] == "for-each-ref" else commit
        return subprocess.CompletedProcess(args, 0, stdout=output, stderr="")

    monkeypatch.setattr(package_desktop_runtime, "_run_git_probe", probe)
    kwargs = dict(git=Path("git"), component="bach", commit=commit, check_repo=Path("fixture"),
                  uses_external_reference=False, main_ref="origin/main", remote_name="origin",
                  allowlist={("bach", commit): entry})
    record = package_desktop_runtime._verify_source_ancestry(**kwargs)
    assert record["status"] == "private_pin_allowlist"
    assert record["main_commit"] == commit
    assert record["remote_url"] == private
    assert entry.items() <= record.items()
    if with_repository:
        entry["repository"] = private.removesuffix(".git")
        with pytest.raises(DesktopRuntimeError):
            package_desktop_runtime._verify_source_ancestry(**kwargs)


def test_review_exact_ref_and_remote(tmp_path, monkeypatch):
    git = Path(shutil.which("git"))
    global_config = tmp_path / "empty.gitconfig"
    global_config.touch()
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(global_config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    _run_git(git, tmp_path, "init", "-q", "-b", "fixture")
    main = _commit_file(git, tmp_path, "fixture.txt", "a", "initial")
    other = _commit_file(git, tmp_path, "fixture.txt", "b", "second")
    public = _CANONICAL_REMOTE_URLS["bach"]
    private = "https://example.invalid/fixture/repo"
    _run_git(git, tmp_path, "remote", "add", "origin", public)
    for prefix in ("heads", "tags"):
        _run_git(git, tmp_path, "update-ref", f"refs/{prefix}/origin/main", other)

    def verify(commit, ref="origin/main", entry=None):
        return package_desktop_runtime._verify_source_ancestry(
            git=git, component="bach", commit=commit, check_repo=tmp_path,
            uses_external_reference=False, main_ref=ref, remote_name="origin",
            allowlist={} if entry is None else {("bach", commit): entry},
        )

    with pytest.raises(DesktopRuntimeError, match="Referenz"):
        verify(other)
    _run_git(git, tmp_path, "update-ref", "refs/remotes/origin/main", main)
    assert verify(main)["main_commit"] == main
    for name in ("HEAD", "head", "HeAd"):
        with pytest.raises(DesktopRuntimeError):
            package_desktop_runtime._validate_main_ref("origin/" + name)
    for name in ("HEAD", "alias"):
        _run_git(git, tmp_path, "symbolic-ref", f"refs/remotes/origin/{name}", "refs/remotes/origin/main")
    for name in ("head", "Main", "alias"):
        with pytest.raises(DesktopRuntimeError, match="Referenz"):
            verify(main, "origin/" + name, entry={"provenance": "fixture"})
    assert verify(main)["main_commit"] == main
    with pytest.raises(DesktopRuntimeError, match="kein Vorfahre"):
        verify(other)
    _run_git(git, tmp_path, "config", "remote.origin/sub.url", private)
    _run_git(git, tmp_path, "update-ref", "refs/remotes/origin/sub/main", main)
    with pytest.raises(DesktopRuntimeError, match="eindeutig"):
        verify(main, "origin/sub/main")
    _run_git(git, tmp_path, "config", f"url.{private}.insteadOf", public)
    with pytest.raises(DesktopRuntimeError, match="Remote-URL"):
        verify(main)
    _run_git(git, tmp_path, "remote", "set-url", "origin", private)
    assert verify(other, entry={"repository": private, "provenance": "fixture"})["remote_url"] == private
    _run_git(git, tmp_path, "remote", "set-url", "origin", "https://placeholder@example.invalid/a/b")
    with pytest.raises(DesktopRuntimeError) as error:
        verify(other, entry={"provenance": "fixture"})
    assert "placeholder" not in str(error.value)
    _run_git(git, tmp_path, "remote", "set-url", "origin", private)
    _run_git(git, tmp_path, "config", "--add", "remote.origin.url", public)
    with pytest.raises(DesktopRuntimeError, match="Remote-URL"):
        verify(main)
