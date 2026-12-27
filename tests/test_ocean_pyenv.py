"""`ocean env`: hash-locked workspace Python environment, tested offline with tiny local wheels."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import shlex
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

import ocean
from tools import ocean_lifecycle as lifecycle
from tools import ocean_pyenv as pyenv
from tools.fetch_place import place_gui_release, verify_fetched_workspace_module
from tools.gui_consumer import MANIFEST as GUI_MANIFEST, verify_gui_archive
from tools.install_binding import INSTALL_SCHEMA, new_install_binding

VERSION = f"{sys.version_info[0]}.{sys.version_info[1]}"
# Stand-ins for the host's web stack: they only need to be importable.
PACKAGES = ("fastapi", "pydantic", "uvicorn")


def _wheel(directory: Path, name: str, *, requires: tuple[str, ...] = ()) -> str:
    """Build `<name>-1.0-py3-none-any.whl`; return its SHA-256."""
    dist = f"{name}-1.0"
    dependencies = "".join(f"Requires-Dist: {req}\n" for req in requires)
    files = {
        f"{name}/__init__.py": b"VALUE = 1\n",
        f"{dist}.dist-info/METADATA": f"Metadata-Version: 2.1\nName: {name}\nVersion: 1.0\n{dependencies}".encode(),
        f"{dist}.dist-info/WHEEL": b"Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    }
    record = [
        f"{path},sha256={base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b'=').decode()},{len(data)}"
        for path, data in files.items()
    ] + [f"{dist}.dist-info/RECORD,,"]
    target = directory / f"{dist}-py3-none-any.whl"
    with zipfile.ZipFile(target, "w") as archive:
        for path, data in files.items():
            archive.writestr(path, data)
        archive.writestr(f"{dist}.dist-info/RECORD", "\n".join(record) + "\n")
    return hashlib.sha256(target.read_bytes()).hexdigest()


def _lock(directory: Path, hashes: dict[str, str], header: str | None = f"# ocean-python: {VERSION}") -> tuple[Path, str]:
    lines = ([header] if header else []) + [f"{name}==1.0 --hash=sha256:{digest}" for name, digest in hashes.items()]
    path = directory / "lock.txt"
    path.write_bytes(("\n".join(lines) + "\n").encode())  # LF on every platform: CRLF is refused
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


_TINY_BUILD_BACKEND = r'''
from __future__ import annotations

import base64
import hashlib
import re
import zipfile
from pathlib import Path


def build_wheel(wheel_directory, config_settings=None, metadata_directory=None):
    text = Path("pyproject.toml").read_text(encoding="utf-8")
    def field(name):
        match = re.search(r"^" + name + r"\s*=\s*\"([^\"]+)\"", text, re.MULTILINE)
        if match is None:
            raise RuntimeError("missing project metadata: " + name)
        return match.group(1)
    name = field("name")
    version = field("version")
    stem = name.replace("-", "_")
    dist = stem + "-" + version + ".dist-info"
    files = {path.relative_to("src").as_posix(): path.read_bytes() for path in Path("src").rglob("*.py")}
    files[dist + "/METADATA"] = ("Metadata-Version: 2.1\nName: " + name + "\nVersion: " + version + "\n").encode()
    files[dist + "/WHEEL"] = b"Wheel-Version: 1.0\nGenerator: fixture\nRoot-Is-Purelib: true\nTag: py3-none-any\n"
    record = []
    for path, data in files.items():
        digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b"=").decode()
        record.append(path + ",sha256=" + digest + "," + str(len(data)))
    record.append(dist + "/RECORD,,")
    files[dist + "/RECORD"] = ("\n".join(record) + "\n").encode()
    filename = stem + "-" + version + "-py3-none-any.whl"
    target = Path(wheel_directory) / filename
    with zipfile.ZipFile(target, "w") as archive:
        for path, data in files.items():
            archive.writestr(path, data)
    return filename
'''


def _raw_wheel(directory: Path, filename: str, files: dict[str, bytes]) -> str:
    record = [
        f"{path},sha256={base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(b'=').decode()},{len(data)}"
        for path, data in files.items()
    ] + ["tiny_build_backend-1.0.dist-info/RECORD,,"]
    with zipfile.ZipFile(directory / filename, "w") as archive:
        for path, data in files.items():
            archive.writestr(path, data)
        archive.writestr("tiny_build_backend-1.0.dist-info/RECORD", "\n".join(record) + "\n")
    return hashlib.sha256((directory / filename).read_bytes()).hexdigest()


def _tiny_build_backend_wheel(directory: Path) -> str:
    dist = "tiny_build_backend-1.0.dist-info"
    return _raw_wheel(directory, "tiny_build_backend-1.0-py3-none-any.whl", {
        "tiny_build_backend.py": _TINY_BUILD_BACKEND.encode(),
        f"{dist}/METADATA": b"Metadata-Version: 2.1\nName: tiny-build-backend\nVersion: 1.0\n",
        f"{dist}/WHEEL": b"Wheel-Version: 1.0\nGenerator: test\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
    })


@pytest.fixture(scope="module")
def module_wheelhouse(tmp_path_factory):
    directory = tmp_path_factory.mktemp("module-wheelhouse")
    hashes = {name: _wheel(directory, name) for name in PACKAGES}
    hashes["tiny-build-backend"] = _tiny_build_backend_wheel(directory)
    lock, lock_sha = _lock(directory, hashes)
    return directory, lock, lock_sha


def _make_module_checkout(workspace: Path, *, local_backend: bool = False):
    workspace = workspace.resolve()
    source = workspace / "modules" / "fixture-module"
    package = source / "src" / "fixture_module"
    package.mkdir(parents=True)
    backend_path = 'backend-path = ["vendor"]\n' if local_backend else ""
    (source / "pyproject.toml").write_text(
        '[build-system]\nrequires = ["tiny-build-backend==1.0"]\n'
        + backend_path + 'build-backend = "tiny_build_backend"\n\n'
        '[project]\nname = "fixture-module"\nversion = "1.0"\n',
        encoding="utf-8",
    )
    (package / "__init__.py").write_text("VALUE = 'from checkout'\n", encoding="utf-8")
    commands = [
        ["git", "-c", "init.defaultBranch=main", "init", str(source)],
        ["git", "-C", str(source), "config", "user.name", "Test Fixture"],
        ["git", "-C", str(source), "config", "user.email", "test@example.invalid"],
        ["git", "-C", str(source), "remote", "add", "origin", "https://example.invalid/test/fixture-module.git"],
        ["git", "-C", str(source), "add", "pyproject.toml", "src"],
        ["git", "-C", str(source), "commit", "-m", "test fixture"],
    ]
    for command in commands:
        subprocess.run(command, check=True, capture_output=True, text=True)
    commit = subprocess.run(
        ["git", "-C", str(source), "rev-parse", "HEAD"], check=True, capture_output=True, text=True,
    ).stdout.strip()
    repository = "https://example.invalid/test/fixture-module.git"
    proof = verify_fetched_workspace_module(source, workspace, "fixture-module", repository, commit)
    component = {
        "kind": "module",
        "ref": "module:fixture-module",
        "status": "resolved",
        "requirement": "required",
        "from_bundles": ["bundle:marker"],
        "detail": {
            "catalog_id": "fixture-module",
            "local_path": str(source),
            "repository": repository,
            "source_commit": commit,
            "verification": proof,
        },
    }
    install = {
        "schema": INSTALL_SCHEMA,
        "workspace": str(workspace),
        "binding": new_install_binding(),
        "plan": {"transaction": {"components": [component], "fetch": []}},
    }
    (workspace / "ocean.install.json").write_text(json.dumps(install), encoding="utf-8")
    return workspace, source, component, commit


def _make_unbound_module_checkout(workspace: Path):
    workspace, source, component, commit = _make_module_checkout(workspace)
    install_path = workspace / "ocean.install.json"
    install = json.loads(install_path.read_text(encoding="utf-8"))
    transaction = install["plan"]["transaction"]
    installed_component = transaction["components"][0]
    detail = installed_component["detail"]
    repository = detail["repository"]
    detail.pop("source_commit")
    detail.pop("verification")
    proof = verify_fetched_workspace_module(source, workspace, "fixture-module", repository, commit)
    transaction["fetch"] = [{
        "ref": installed_component["ref"],
        "action": "fetched",
        "detail": {
            "dest": str(source),
            "catalog_id": "fixture-module",
            "pin_source": "module-catalog",
            "sha": commit,
            "repository": repository,
            "verification": proof,
        },
    }]
    install_path.write_text(json.dumps(install), encoding="utf-8")
    return workspace, source, installed_component, commit


def _make_unbound_marker_component_without_pyproject(workspace: Path, catalog_id: str = "USMC"):
    """Use Resolve's marker shape and Fetch's unbound transaction proof for a stale checkout."""
    workspace = workspace.resolve()
    source = workspace / "modules" / catalog_id
    source.mkdir(parents=True)
    (source / "README.md").write_text("old non-installable checkout\n", encoding="utf-8")
    repository = f"https://example.invalid/test/{catalog_id}.git"
    commands = [
        ["git", "-c", "init.defaultBranch=main", "init", str(source)],
        ["git", "-C", str(source), "config", "user.name", "Test Fixture"],
        ["git", "-C", str(source), "config", "user.email", "test@example.invalid"],
        ["git", "-C", str(source), "remote", "add", "origin", repository],
        ["git", "-C", str(source), "add", "README.md"],
        ["git", "-C", str(source), "commit", "-m", "test marker module"],
    ]
    for command in commands:
        subprocess.run(command, check=True, capture_output=True, text=True)
    commit = subprocess.run(
        ["git", "-C", str(source), "rev-parse", "HEAD"], check=True, capture_output=True, text=True,
    ).stdout.strip()
    proof = verify_fetched_workspace_module(source, workspace, catalog_id, repository, commit)
    ref = f"module:{catalog_id}"
    component = {
        "kind": "module",
        "ref": ref,
        "status": "resolved",
        "requirement": "required",
        "from_bundles": ["bundle:marker"],
        "detail": {
            "catalog_id": catalog_id,
            "repository": repository,
            "source_type": "git-repository",
            "resolved_source": f"modules/{catalog_id}",
            "local_path": str(source),
            "present_locally": True,
            "visibility": "public",
            "kind": "module",
            "provides": [],
            "requires": [],
            "entrypoints": {},
            "boundaries": {},
        },
    }
    install = {
        "schema": INSTALL_SCHEMA,
        "workspace": str(workspace),
        "binding": new_install_binding(),
        "plan": {"transaction": {"components": [component], "fetch": [{
            "ref": ref,
            "action": "fetched",
            "detail": {
                "dest": str(source),
                "catalog_id": catalog_id,
                "pin_source": "module-catalog",
                "sha": commit,
                "repository": repository,
                "verification": proof,
            },
        }]}},
    }
    workspace.mkdir(parents=True, exist_ok=True)
    (workspace / "ocean.install.json").write_text(json.dumps(install), encoding="utf-8")
    return workspace, source, component, commit


def _make_gui_archive_component(workspace: Path):
    workspace = workspace.resolve()
    workspace.mkdir(parents=True, exist_ok=True)
    commit = "a" * 40
    content = b"<html>verified GUI archive</html>"
    manifest = json.dumps({
        "schema": "ellmos-system-gui.dist.v1",
        "source_commit": commit,
        "files": {"index.html": hashlib.sha256(content).hexdigest()},
    }).encode("utf-8")
    archive = workspace.parent / "gui-release.zip"
    with zipfile.ZipFile(archive, "w") as file:
        file.writestr("LICENSE", b"MIT")
        file.writestr(GUI_MANIFEST, manifest)
        file.writestr("dist/index.html", content)
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    release = verify_gui_archive(archive, commit, digest)
    outcome = place_gui_release(release, workspace, apply=True)
    component = {
        "kind": "module",
        "ref": "module:ellmos-system-gui",
        "status": "resolved",
        "requirement": "optional",
        "from_bundles": ["bundle:marker"],
        "detail": {
            "catalog_id": "ellmos-system-gui",
            "local_path": outcome.detail["dest"],
            "provides": ["shared-gui.host"],
            "source_commit": commit,
            "archive_sha256": digest,
        },
    }
    install = {
        "schema": INSTALL_SCHEMA,
        "workspace": str(workspace),
        "binding": new_install_binding(),
        "plan": {"transaction": {"components": [component], "fetch": [outcome.as_dict()]}},
    }
    (workspace / "ocean.install.json").write_text(json.dumps(install), encoding="utf-8")
    return component


@pytest.fixture(scope="module")
def module_checkout(tmp_path_factory):
    return _make_module_checkout(tmp_path_factory.mktemp("module-source") / "ws")


@pytest.fixture(scope="module")
def module_built(module_wheelhouse, module_checkout):
    directory, lock, lock_sha = module_wheelhouse
    workspace, source, _component, commit = module_checkout
    before = _tracked_tree(source)
    report = pyenv.ensure_env(workspace, lock, lock_sha, wheelhouse=directory, apply=True)
    return workspace, source, commit, before, report, lock, lock_sha, directory


def _tracked_tree(source: Path) -> dict[str, str]:
    return {
        path.relative_to(source).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in source.rglob("*") if path.is_file() and ".git" not in path.relative_to(source).parts
    }


@pytest.fixture(scope="module")
def wheelhouse(tmp_path_factory):
    directory = tmp_path_factory.mktemp("wheelhouse")
    hashes = {name: _wheel(directory, name) for name in PACKAGES}
    lock, lock_sha = _lock(directory, hashes)
    return directory, hashes, lock, lock_sha


@pytest.fixture(scope="module")
def built(wheelhouse, tmp_path_factory):
    """One real environment, created once from the local wheelhouse (no network)."""
    directory, _hashes, lock, lock_sha = wheelhouse
    workspace = tmp_path_factory.mktemp("built") / "ws"
    report = pyenv.ensure_env(workspace, lock, lock_sha, wheelhouse=directory, apply=True)
    return workspace, report, lock, lock_sha, directory


@pytest.fixture(scope="module")
def module_base_built(module_wheelhouse, tmp_path_factory):
    """Base environment created before `up` records the marker module placements."""
    directory, lock, lock_sha = module_wheelhouse
    workspace = tmp_path_factory.mktemp("module-base-built") / "ws"
    report = pyenv.ensure_env(workspace, lock, lock_sha, wheelhouse=directory, apply=True)
    return workspace, report, lock, lock_sha, directory


@pytest.mark.parametrize("desktop", [False, True], ids=["server", "desktop"])
def test_profile_dependencies_are_checked_before_receipt(tmp_path, desktop, monkeypatch):
    """The host and its optional desktop client share one versioned runtime."""
    directory = tmp_path / "offline"
    directory.mkdir()
    packages = {"host": ("router",), "router": ("common>=1",), "common": ()}
    if desktop:
        packages.update({"tray": ("common<2", "desktop_api"), "desktop_api": ()})
    hashes = {name: _wheel(directory, name, requires=deps) for name, deps in packages.items()}
    lock, digest = _lock(directory, hashes)
    workspace = tmp_path / "workspace"
    calls = []
    original = pyenv._run

    def observe(command, timeout, what, env=None):
        if "check" in command:
            calls.append(command[0])
            assert command[1:5] == ["-I", "-B", "-m", "pip"]
            assert {"--isolated", "--disable-pip-version-check", "--no-input"} <= set(command)
            assert env["PIP_CONFIG_FILE"] == os.devnull and "PIP_INDEX_URL" not in env
        return original(command, timeout, what, env)

    monkeypatch.setattr(pyenv, "_run", observe)
    monkeypatch.setenv("PIP_INDEX_URL", "https://example.invalid/ignored")
    assert pyenv.ensure_env(workspace, lock, digest, wheelhouse=directory)["status"] == "dry-run"
    assert not calls
    assert pyenv.ensure_env(workspace, lock, digest, wheelhouse=directory, apply=True)["status"] == "created"
    python = pyenv.workspace_python(workspace)
    assert python is not None and calls == [str(python)]
    for options in ({"verify": True}, {"apply": True}):
        assert pyenv.ensure_env(workspace, lock, digest, **options)["status"] == "verified"
    assert calls == [str(python)] * 3

    # An existing receipt and the same distribution versions do not prove dependency compatibility.
    env_dir = workspace / pyenv.ENV_DIR
    receipt = env_dir / pyenv.RECEIPT
    before = receipt.read_bytes()
    metadata, = env_dir.rglob("router-1.0.dist-info/METADATA")
    metadata.write_bytes(metadata.read_bytes().replace(b"common>=1", b"common>=2"))
    for options in ({"verify": True}, {"apply": True}):
        with pytest.raises(pyenv.PyenvError, match="pip check") as error:
            pyenv.ensure_env(workspace, lock, digest, **options)
        assert error.value.exit_code == 4 and receipt.read_bytes() == before
    assert calls == [str(python)] * 5


def test_incomplete_dependency_group_cannot_create_an_environment(tmp_path):
    directory = tmp_path / "wheels"
    directory.mkdir()
    hashes = {
        "controller": _wheel(directory, "controller"),
        "router": _wheel(directory, "router", requires=("sdk>=1",)),
    }
    # Even though the missing package is nearby, neither installation nor the check may fetch it.
    _wheel(directory, "sdk")
    lock, digest = _lock(directory, hashes)
    workspace = tmp_path / "workspace"
    with pytest.raises(pyenv.PyenvError, match="pip check") as error:
        pyenv.ensure_env(workspace, lock, digest, wheelhouse=directory, apply=True)
    assert error.value.exit_code == 4
    assert not (workspace / pyenv.ENV_DIR).exists()


def test_missing_module_dependency_restores_existing_environment(tmp_path, monkeypatch):
    # Simulate a verified module wheel with a runtime dependency absent from the base lock.
    directory = tmp_path / "offline"
    directory.mkdir()
    backend = _TINY_BUILD_BACKEND.replace(
        'files[dist + "/WHEEL"] =',
        'files[dist + "/METADATA"] += b"Requires-Dist: unavailable-runtime>=1\\n"\n    files[dist + "/WHEEL"] =',
    )
    monkeypatch.setattr(sys.modules[__name__], "_TINY_BUILD_BACKEND", backend)
    hashes = {name: _wheel(directory, name) for name in PACKAGES}
    hashes["tiny-build-backend"] = _tiny_build_backend_wheel(directory)
    lock, digest = _lock(directory, hashes)
    workspace = tmp_path / "workspace"
    pyenv.ensure_env(workspace, lock, digest, wheelhouse=directory, apply=True)
    env_dir = workspace / pyenv.ENV_DIR
    receipt = env_dir / pyenv.RECEIPT
    before = receipt.read_bytes()
    _make_module_checkout(workspace)
    with pytest.raises(pyenv.PyenvError, match="pip check") as error:
        pyenv.ensure_env(workspace, lock, digest, wheelhouse=directory, apply=True)
    assert error.value.exit_code == 4 and receipt.read_bytes() == before
    assert pyenv.workspace_python(workspace) == pyenv._env_python(env_dir)
    assert not list(workspace.glob(".pyenv-rebuild-*"))


def test_dependency_check_does_not_publish_raw_pip_output(monkeypatch):
    def fail(*args, **kwargs):
        return subprocess.CompletedProcess(args, 1, "private-metadata", "private-path")

    monkeypatch.setattr(pyenv.subprocess, "run", fail)
    with pytest.raises(pyenv.PyenvError, match="pip check") as error:
        pyenv._check_dependencies(Path("python"))
    assert error.value.exit_code == 4 and "private-" not in str(error.value)


def test_server_lock_cannot_provision_the_desktop_tray(wheelhouse, tmp_path, monkeypatch):
    directory, _hashes, lock, lock_sha = wheelhouse
    source = pyenv.ModuleSource("ellmos-tray", tmp_path, "e" * 40, "fixture", "bound-provider-v2", ())
    monkeypatch.setattr(pyenv, "module_sources", lambda workspace: [source])
    for options in ({}, {"apply": True}, {"verify": True}):
        with pytest.raises(pyenv.PyenvError, match="Desktop.*keyring.*pillow.*pystray") as raised:
            pyenv.ensure_env(tmp_path / "ws", lock, lock_sha, wheelhouse=directory, **options)
        assert raised.value.exit_code == 3
        assert not (tmp_path / "ws").exists()


@pytest.mark.parametrize(("platform", "dependencies"), [
    ("win32", ["pywin32-ctypes"]),
    ("darwin", ["pyobjc-core", "pyobjc-framework-quartz", "pyobjc-framework-cocoa"]),
    ("linux", ["jeepney", "secretstorage", "python-xlib"]),
])
def test_desktop_requires_its_platform_lock_only_for_an_installed_tray(platform, dependencies):
    def lock(**changes):
        versions = {"keyring": "25.7", "pillow": "13", "pystray": "0.19.5", **dict.fromkeys(dependencies, "1")}
        return pyenv.Lock("0" * 64, b"", {**versions, **changes}, "3.12")

    module = pyenv.ModuleSource("ellmos-tray", Path(), "e" * 40, "fixture", "bound-provider-v2", ())
    pyenv._validate_tray_lock(lock(), [module], platform)
    for dependency in dependencies:
        wrong = lock()
        del wrong.requirements[dependency]
        pyenv._validate_tray_lock(wrong, [], platform)
        with pytest.raises(pyenv.PyenvError, match=dependency):
            pyenv._validate_tray_lock(wrong, [module], platform)
    for name, version in (("keyring", "26"), ("keyring", "24"), ("pystray", "0.18"), ("pillow", "9")):
        with pytest.raises(pyenv.PyenvError, match=name):
            pyenv._validate_tray_lock(lock(**{name: version}), [module], platform)
    with pytest.raises(pyenv.PyenvError, match="Desktop"):
        pyenv._validate_tray_lock(lock(), [module], "other")


def test_lock_hash_mismatch_is_refused_before_anything_is_written(wheelhouse, tmp_path):
    directory, _hashes, lock, _sha = wheelhouse
    with pytest.raises(pyenv.PyenvError, match="SHA-256 der Lock-Datei") as raised:
        pyenv.ensure_env(tmp_path / "ws", lock, "0" * 64, wheelhouse=directory, apply=True)
    assert raised.value.exit_code == 3
    assert not (tmp_path / "ws").exists()


@pytest.mark.parametrize(
    "line",
    [
        "fastapi",
        "fastapi==1.0",
        "fastapi==1.0 --hash=sha256:" + "a" * 63,
        "fastapi @ https://example.invalid/fastapi.whl --hash=sha256:" + "a" * 64,
        "--index-url https://example.invalid/simple",
        'fastapi==1.0 ; sys_platform == "win32" --hash=sha256:' + "a" * 64,
        "fastapi==1.0 --hash=sha256:" + "a" * 64 + " # inline comment",
        "-r other.txt",
        "-c https://example.invalid/constraints.txt",
        # A comment line ending in a backslash: pip does not continue it, so the next line is an option.
        "# lock \\\n--extra-index-url https://example.invalid/simple\n# more \\\n--no-binary :all:\n"
        "fastapi==1.0 --hash=sha256:" + "a" * 64,
        "# continued comment \\\nfastapi==1.0 --hash=sha256:" + "a" * 64,
        "fastapi==1.0 \\\n# comment instead of a hash",
        "fastapi==1.0 \\",
    ],
)
def test_lock_lines_must_be_pinned_hashed_flat_data(tmp_path, line):
    lock = tmp_path / "lock.txt"
    lock.write_bytes((line + "\n").encode())
    with pytest.raises(pyenv.PyenvError, match=r"Zeile \d+") as raised:
        pyenv.ensure_env(tmp_path / "ws", lock, hashlib.sha256(lock.read_bytes()).hexdigest())
    assert raised.value.exit_code == 2
    assert not (tmp_path / "ws").exists()


HASH = "a" * 64


@pytest.mark.parametrize(
    "text, number",
    [
        # pip splits lines on more than LF: these hide a requirement in a comment from this parser.
        *[(f"# note{char}fastapi==1.0 --hash=sha256:{HASH}\n", 1) for char in "\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"],
        (f"# fine\nfastapi==1.0 --hash=sha256:{HASH}\n\x0c\n", 3),
        # A backslash that is not the last character does not continue the line (pip refuses it).
        (f"fastapi==1.0 \\ \n    --hash=sha256:{HASH}\n", 1),
        (f"fastapi==1.0 \\\t\n    --hash=sha256:{HASH}\n", 1),
        ("# comment \\ \nfastapi==1.0 --hash=sha256:" + HASH + "\n", 1),
    ],
)
def test_lock_with_foreign_line_breaks_or_a_stray_backslash_is_refused(tmp_path, text, number):
    lock = tmp_path / "lock.txt"
    lock.write_bytes(text.encode())
    with pytest.raises(pyenv.PyenvError, match=rf"Zeile {number}:") as raised:
        pyenv.read_lock(lock, hashlib.sha256(lock.read_bytes()).hexdigest())
    assert raised.value.exit_code == 2


def test_lock_with_a_lone_carriage_return_is_refused_as_such_with_its_line(tmp_path):
    lock = tmp_path / "lock.txt"
    lock.write_bytes(f"# a\n# b\n# note\rfastapi==1.0 --hash=sha256:{HASH}\n".encode())
    with pytest.raises(pyenv.PyenvError, match=r"einzelnen Wagenrücklauf \(CR\) ohne LF.*Zeile 3\)") as raised:
        pyenv.read_lock(lock, hashlib.sha256(lock.read_bytes()).hexdigest())
    assert "CRLF" not in str(raised.value) and raised.value.exit_code == 2


def test_a_package_listed_twice_is_refused_with_its_line(tmp_path):
    lock = tmp_path / "lock.txt"
    lock.write_bytes(
        f"fastapi==1.0 --hash=sha256:{HASH}\nuvicorn==1.0 --hash=sha256:{HASH}\nFastAPI==1.0 --hash=sha256:{HASH}\n".encode()
    )
    with pytest.raises(pyenv.PyenvError, match="Zeile 3: Paket doppelt") as raised:
        pyenv.read_lock(lock, hashlib.sha256(lock.read_bytes()).hexdigest())
    assert raised.value.exit_code == 2


def test_pip_reads_only_a_canonical_lock_without_options(tmp_path):
    digest, other = "a" * 64, "b" * 64
    lock = tmp_path / "lock.txt"
    lock.write_bytes(
        (
            f"# ocean-python: {VERSION}\n\n"
            f"Fast_API==1.0 \\\n    --hash=sha256:{digest} \\\n    --hash=sha256:{other}\n    # via a comment\n"
            f"uvicorn==2.0 --hash=sha256:{digest}\n"
        ).encode()
    )
    parsed = pyenv.read_lock(lock, hashlib.sha256(lock.read_bytes()).hexdigest())
    assert parsed.canonical == (
        f"Fast_API==1.0 --hash=sha256:{digest} --hash=sha256:{other}\nuvicorn==2.0 --hash=sha256:{digest}\n"
    ).encode()
    assert parsed.requirements == {"fast-api": "1.0", "uvicorn": "2.0"} and parsed.python == VERSION
    for entry in (("-r", "1.0", (digest,)), ("x", "1.0 --index-url=https://example.invalid", (digest,)),
                  ("x", "1.0", (digest + "\n-r https://example.invalid",)), ("x", "1.0", ())):
        with pytest.raises(pyenv.PyenvError):
            pyenv._canonical_lock([entry])


def test_lock_with_crlf_line_endings_is_refused_and_says_so(wheelhouse, tmp_path):
    _directory, _hashes, lock, lock_sha = wheelhouse
    crlf = tmp_path / "lock-crlf.txt"
    crlf.write_bytes(lock.read_bytes().replace(b"\n", b"\r\n"))
    with pytest.raises(pyenv.PyenvError, match="CRLF") as raised:
        pyenv.read_lock(crlf, lock_sha)  # the published LF hash: what a converting checkout breaks
    assert raised.value.exit_code == 3
    with pytest.raises(pyenv.PyenvError, match=r"CRLF-Zeilenenden; erlaubt sind nur LF.*Zeile 1\)") as raised:
        pyenv.read_lock(crlf, hashlib.sha256(crlf.read_bytes()).hexdigest())
    assert raised.value.exit_code == 2


def test_the_build_runs_every_interpreter_isolated_from_the_callers_folder(wheelhouse, tmp_path, monkeypatch):
    """`python -m venv` starts in the caller's folder: a `venv.py` there must not replace the stdlib module."""
    directory, _hashes, lock, lock_sha = wheelhouse
    caller = tmp_path / "caller"
    caller.mkdir()
    marker = tmp_path / "shadow-ran.txt"
    (caller / "venv.py").write_text(f"import sys\nopen({str(marker)!r}, 'w').close()\nsys.exit(1)\n", encoding="utf-8")
    real_run, commands = subprocess.run, []

    def spy(command, *args, **kwargs):
        commands.append(list(command))
        return real_run(command, *args, **kwargs)

    monkeypatch.setattr(pyenv.subprocess, "run", spy)
    monkeypatch.chdir(caller)
    report = pyenv.ensure_env(tmp_path / "ws", lock, lock_sha, wheelhouse=directory, apply=True)
    assert report["status"] == "created" and not marker.exists()
    interpreter_calls = [command for command in commands if "-m" in command or "-c" in command]
    assert len(interpreter_calls) == 5  # probe, venv, pip install, package listing, pip check
    assert interpreter_calls[-1][-1] == "check"
    assert all(command[1] == "-I" for command in interpreter_calls), interpreter_calls


def test_pip_runs_without_the_callers_pip_configuration(monkeypatch):
    calls = []
    monkeypatch.setenv("PIP_INDEX_URL", "https://example.invalid/simple")
    monkeypatch.setenv("PIP_REQUIRE_HASHES", "0")
    monkeypatch.setenv("PIP_CONFIG_FILE", "elsewhere.conf")
    monkeypatch.setattr(
        pyenv.subprocess, "run", lambda command, **kwargs: calls.append((command, kwargs))
        or subprocess.CompletedProcess(command, 0, "", ""),
    )
    pyenv._install(Path("python"), Path("lock.txt"), None)
    pyenv._install(Path("python"), Path("lock.txt"), Path("wheels"))
    for command, kwargs in calls:
        assert {"--isolated", "--require-hashes", "--only-binary=:all:", "--no-deps"} <= set(command)
        env = kwargs["env"]
        assert [key for key in env if key.upper().startswith("PIP_")] == ["PIP_CONFIG_FILE"]
        assert env["PIP_CONFIG_FILE"] == os.devnull
    assert "--no-index" in calls[1][0] and "--no-index" not in calls[0][0]


def test_interrupted_own_build_is_rebuilt_and_a_foreign_directory_is_not(wheelhouse, tmp_path, monkeypatch):
    directory, _hashes, lock, lock_sha = wheelhouse
    env_dir = tmp_path / "ws" / "pyenv"
    env_dir.mkdir(parents=True)
    (env_dir / "half-built.txt").write_text("x", encoding="utf-8")
    seen = []

    def fake_run(command, timeout, what, env=None):
        seen.append(((env_dir / pyenv.BUILDING).is_file(), (env_dir / "half-built.txt").exists()))
        python = pyenv._env_python(env_dir)
        python.parent.mkdir(parents=True, exist_ok=True)
        python.write_text("", encoding="utf-8")
        return subprocess.CompletedProcess(command, 0, "", "")

    monkeypatch.setattr(pyenv, "_run", fake_run)
    monkeypatch.setattr(pyenv, "_installed", lambda _python: {name: ["1.0"] for name in PACKAGES})
    with pytest.raises(pyenv.PyenvError, match="keine Kennzeichnung"):  # no marker: foreign
        pyenv.ensure_env(tmp_path / "ws", lock, lock_sha, wheelhouse=directory, apply=True)
    assert seen == [] and (env_dir / "half-built.txt").exists()

    (env_dir / pyenv.BUILDING).write_text(json.dumps({"schema": pyenv.BUILDING_SCHEMA}), encoding="utf-8")
    with pytest.raises(pyenv.PyenvError, match="abgebrochene Aufbau"):
        pyenv.ensure_env(tmp_path / "ws", lock, lock_sha, wheelhouse=directory, verify=True)
    report = pyenv.ensure_env(tmp_path / "ws", lock, lock_sha, wheelhouse=directory)
    assert report["status"] == "dry-run" and report["replaces_incomplete"] is True
    assert (env_dir / "half-built.txt").exists()
    report = pyenv.ensure_env(tmp_path / "ws", lock, lock_sha, wheelhouse=directory, apply=True)
    assert report["status"] == "created" and seen and seen[0] == (True, False)
    assert not (env_dir / pyenv.BUILDING).exists() and not (env_dir / "half-built.txt").exists()
    assert pyenv.workspace_python(tmp_path / "ws") == pyenv._env_python(env_dir.resolve())


def test_environment_command_quotes_the_workspace():
    workspace = Path("dir with space") / "ws"
    quoted = f'"{workspace}"' if os.name == "nt" else f"'{workspace}'"
    assert pyenv.env_command(workspace) == (
        f"ocean env --workspace {quoted} --lock <lock-datei> --lock-sha256 <sha256> --apply"
    )


def test_windows_quoting_covers_every_path_not_only_those_with_spaces():
    # cmd would run the part after an unquoted `&`; a Windows path cannot contain a double quote.
    for text in ("C:/a&b/ws", "C:/a b/ws", "C:/plain/ws", "C:/a^b|c/ws"):
        assert pyenv._quote(text, windows=True) == f'"{text}"'
    assert pyenv._quote("/a&b/it's", windows=False) == shlex.quote("/a&b/it's")


def _windows_argv(line: str) -> list[str]:
    """Split a command line the way Windows programs do (the shell32 routine, not our own idea of the rules)."""
    import ctypes
    from ctypes import wintypes

    shell32 = ctypes.windll.shell32
    shell32.CommandLineToArgvW.restype = ctypes.POINTER(wintypes.LPWSTR)
    shell32.CommandLineToArgvW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
    count = ctypes.c_int()
    pointer = shell32.CommandLineToArgvW(line, ctypes.byref(count))
    try:
        return [pointer[index] for index in range(count.value)]
    finally:
        ctypes.windll.kernel32.LocalFree(pointer)


# (path, quoted): a backslash right before the closing quote would escape it, so each one is doubled.
WINDOWS_QUOTING = [
    ("D:\\", '"D:\\\\"'),  # a drive root keeps its backslash after resolve()
    ("\\\\server\\share\\", '"\\\\server\\share\\\\"'),  # so does a share root
    ("C:\\my ws\\", '"C:\\my ws\\\\"'),
    ("C:\\a\\\\", '"C:\\a\\\\\\\\"'),  # every trailing backslash, not only one
    ("C:\\my ws\\sub", '"C:\\my ws\\sub"'),  # no trailing backslash: unchanged
    ("C:\\plain", '"C:\\plain"'),
]


@pytest.mark.parametrize("path, quoted", WINDOWS_QUOTING)
def test_windows_quoting_does_not_let_a_trailing_backslash_eat_the_closing_quote(path, quoted):
    assert pyenv._quote(path, windows=True) == quoted


@pytest.mark.skipif(os.name != "nt", reason="needs the Windows command-line splitter")
@pytest.mark.parametrize("path, _quoted", WINDOWS_QUOTING)
def test_windows_quoted_path_is_split_back_into_one_argument(path, _quoted):
    line = f"ocean env --workspace {pyenv._quote(path, windows=True)} --lock L.txt --lock-sha256 S --apply"
    assert _windows_argv(line) == ["ocean", "env", "--workspace", path, "--lock", "L.txt", "--lock-sha256", "S", "--apply"]


def test_lock_for_another_python_version_is_refused(wheelhouse, tmp_path):
    directory, hashes, _lock_path, _sha = wheelhouse
    lock, lock_sha = _lock(tmp_path, hashes, header="# ocean-python: 2.7")
    with pytest.raises(pyenv.PyenvError, match="Python 2.7"):
        pyenv.ensure_env(tmp_path / "ws", lock, lock_sha, wheelhouse=directory, apply=True)
    assert not (tmp_path / "ws").exists()


def test_default_is_a_dry_run_that_writes_nothing(wheelhouse, tmp_path):
    directory, _hashes, lock, lock_sha = wheelhouse
    report = pyenv.ensure_env(tmp_path / "ws", lock, lock_sha, wheelhouse=directory)
    assert report["status"] == "dry-run" and report["packages"] == len(PACKAGES)
    assert not (tmp_path / "ws").exists()


@pytest.mark.parametrize("leftover", ["file", "directory-with-pyvenv"])
def test_foreign_environment_is_left_untouched(wheelhouse, tmp_path, leftover):
    directory, _hashes, lock, lock_sha = wheelhouse
    foreign = tmp_path / "ws" / "pyenv"
    foreign.mkdir(parents=True)
    (foreign / ("keep.txt" if leftover == "file" else "pyvenv.cfg")).write_text("mine", encoding="utf-8")
    before = sorted(p.name for p in foreign.iterdir())
    for apply in (False, True):
        with pytest.raises(pyenv.PyenvError, match="stammt nicht von 'ocean env'") as raised:
            pyenv.ensure_env(tmp_path / "ws", lock, lock_sha, wheelhouse=directory, apply=apply)
        assert raised.value.exit_code == 3
    with pytest.raises(pyenv.PyenvError):
        pyenv.ensure_env(tmp_path / "ws", lock, lock_sha, wheelhouse=directory, verify=True)
    assert sorted(p.name for p in foreign.iterdir()) == before


def test_wrong_wheel_hash_aborts_and_removes_only_its_own_environment(wheelhouse, tmp_path):
    directory, hashes, _lock_path, _sha = wheelhouse
    lock, lock_sha = _lock(tmp_path, {**hashes, "uvicorn": "0" * 64})
    workspace = tmp_path / "ws"
    workspace.mkdir()
    (workspace / "other.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(pyenv.PyenvError, match="pip") as raised:
        pyenv.ensure_env(workspace, lock, lock_sha, wheelhouse=directory, apply=True)
    assert raised.value.exit_code == 4
    assert [p.name for p in workspace.iterdir()] == ["other.txt"]


def test_packages_fetched_beforehand_install_without_an_index(wheelhouse, tmp_path, monkeypatch):
    directory, hashes, lock, lock_sha = wheelhouse
    pip = pyenv._pip

    def local_index(python, lock_copy, command, *options):
        options += ("--no-index", "--find-links", str(directory)) if command == "download" else ()
        pip(python, lock_copy, command, *options)

    monkeypatch.setattr(pyenv, "_pip", local_index)
    fetched = pyenv.download_wheels(tmp_path / "wheels", lock, lock_sha)
    assert fetched == tmp_path / "wheels" and all(item.suffix == ".whl" for item in fetched.iterdir())
    report = pyenv.ensure_env(tmp_path / "ws", lock, lock_sha, wheelhouse=fetched, apply=True)
    assert report["status"] == "created" and report["packages"] == len(list(fetched.iterdir()))

    wrong, wrong_sha = _lock(tmp_path, {**hashes, "uvicorn": "0" * 64})
    with pytest.raises(pyenv.PyenvError, match="pip ist fehlgeschlagen"):
        pyenv.download_wheels(tmp_path / "other", wrong, wrong_sha)


def test_apply_creates_environment_with_receipt(built):
    workspace, report, _lock_path, lock_sha, _directory = built
    assert report["status"] == "created"
    receipt = json.loads((workspace / "pyenv" / pyenv.RECEIPT).read_text(encoding="utf-8"))
    assert receipt["schema"] == pyenv.RECEIPT_SCHEMA
    assert receipt["lock_sha256"] == lock_sha
    assert receipt["python_version"] == VERSION and receipt["packages"] == len(PACKAGES)
    python = pyenv.workspace_python(workspace)
    assert python is not None and Path(receipt["interpreter"]) == python
    done = subprocess.run([str(python), "-I", "-c", "import fastapi, pydantic, uvicorn"], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr


def test_existing_environment_repeated_apply_is_idempotent(built):
    workspace, _report, lock, lock_sha, directory = built
    before = (workspace / "pyenv" / pyenv.RECEIPT).read_bytes()
    repeated = pyenv.ensure_env(workspace, lock, lock_sha, wheelhouse=directory, apply=True)
    assert repeated["status"] == "verified"
    assert (workspace / "pyenv" / pyenv.RECEIPT).read_bytes() == before


def test_workspace_python_needs_a_valid_receipt(tmp_path):
    env = tmp_path / "pyenv"
    python = pyenv._env_python(env)
    python.parent.mkdir(parents=True)
    python.write_text("", encoding="utf-8")
    assert pyenv.workspace_python(tmp_path) is None  # no receipt
    receipt = {"schema": pyenv.RECEIPT_SCHEMA, "lock_sha256": "a" * 64, "interpreter": str(python)}
    (env / pyenv.RECEIPT).write_text(json.dumps(receipt), encoding="utf-8")
    assert pyenv.workspace_python(tmp_path) == python
    for broken in ({"schema": "other"}, {"lock_sha256": "nope"}, {"interpreter": str(tmp_path / "elsewhere")}):
        (env / pyenv.RECEIPT).write_text(json.dumps({**receipt, **broken}), encoding="utf-8")
        assert pyenv.workspace_python(tmp_path) is None
    (env / pyenv.RECEIPT).write_text("{", encoding="utf-8")
    assert pyenv.workspace_python(tmp_path) is None


def test_cli_env_reports_and_maps_errors_to_exit_codes(wheelhouse, tmp_path, capsys):
    directory, _hashes, lock, lock_sha = wheelhouse
    base = ["env", "--workspace", str(tmp_path / "ws"), "--lock", str(lock), "--wheelhouse", str(directory)]
    assert ocean.main([*base, "--lock-sha256", lock_sha]) == 0
    assert "dry-run" in capsys.readouterr().out and not (tmp_path / "ws").exists()
    assert ocean.main([*base, "--lock-sha256", "0" * 64]) == 3
    assert "SHA-256 der Lock-Datei" in capsys.readouterr().err


@pytest.mark.slow
def test_bare_interpreter_fails_the_host_probe_and_the_workspace_environment_passes_it(built, tmp_path):
    """Cold start: a bare venv (no web stack) is what an installed `ocean up` would otherwise use."""
    workspace, _report, _lock, _sha, _directory = built
    bare = tmp_path / "bare"
    subprocess.run([sys.executable, "-m", "venv", str(bare)], check=True, capture_output=True)
    source = tmp_path / "src" / "mile201"
    source.mkdir(parents=True)
    (source / "__init__.py").write_text("", encoding="utf-8")
    (source / "cli.py").write_text("def main():\n    pass\n", encoding="utf-8")
    target = tmp_path / "target workspace"
    target.mkdir()

    def probe(python: Path) -> None:
        lifecycle._validate_mile201_dependencies([str(python), "-I"], source.parent, target, {})

    with pytest.raises(lifecycle.LifecycleError) as raised:
        probe(pyenv._env_python(bare))
    quoted = f'"{target}"' if os.name == "nt" else f"'{target}'"
    message = str(raised.value)
    assert message.endswith(
        f"Python-Umgebung des Arbeitsordners anlegen: ocean env --workspace {quoted} "
        "--lock <lock-datei> --lock-sha256 <sha256> --apply"
    )
    assert "No module named 'fastapi'" in message and "Traceback" not in message and "\n" not in message
    probe(pyenv.workspace_python(workspace))


def test_environment_made_through_a_link_is_used_by_the_start(built, tmp_path):
    """The start resolves the workspace; `ocean env` given a linked path must record the same interpreter."""
    workspace, _report, lock, lock_sha, directory = built
    link = tmp_path / "linked-ws"
    if os.name == "nt":
        made = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(workspace)], capture_output=True)
        if made.returncode != 0:
            pytest.skip("directory junction not available")
    else:
        link.symlink_to(workspace, target_is_directory=True)
    try:
        assert pyenv.ensure_env(link, lock, lock_sha, wheelhouse=directory, verify=True)["status"] == "verified"
        expected = pyenv._env_python(workspace.resolve() / "pyenv")
        assert pyenv.workspace_python(link.resolve(strict=True)) == expected
        assert pyenv.workspace_python(link) == expected
    finally:
        if os.name == "nt":
            os.rmdir(link)  # removes the junction only
        else:
            link.unlink()


def test_verify_against_another_lock_is_refused(built, tmp_path):
    workspace, _report, _lock_path, _sha, directory = built
    other, other_sha = _lock(tmp_path, {"fastapi": "c" * 64})
    with pytest.raises(pyenv.PyenvError, match="anderen Lock"):
        pyenv.ensure_env(workspace, other, other_sha, wheelhouse=directory, verify=True)


def test_verify_measures_the_version_at_the_environments_own_interpreter(built, monkeypatch):
    """The lock's Python version is checked against the environment, not against the interpreter that runs the tool."""
    workspace, _report, lock, lock_sha, directory = built
    env_python = pyenv._env_python(workspace.resolve() / "pyenv")
    real_probe, probed = pyenv._probe_version, []

    def probe(python):
        probed.append(Path(python))
        return "9.9" if Path(python) == env_python else real_probe(python)

    monkeypatch.setattr(pyenv, "_probe_version", probe)
    with pytest.raises(pyenv.PyenvError, match="Python 9.9") as raised:
        pyenv.ensure_env(workspace, lock, lock_sha, wheelhouse=directory, verify=True)
    assert raised.value.exit_code == 3 and probed == [env_python]
    monkeypatch.undo()
    report = pyenv.ensure_env(workspace, lock, lock_sha, wheelhouse=directory, verify=True)
    assert Path(report["interpreter"]) == env_python and report["python_version"] == VERSION


def test_verify_reports_two_distributions_of_the_same_name(built):
    """A second dist-info of a locked name (0.9 next to 1.0) used to hide behind the one that was listed last."""
    workspace, _report, lock, lock_sha, directory = built
    site = next((workspace / "pyenv").glob("**/site-packages"))
    extra = site / "fastapi-0.9.dist-info"
    extra.mkdir()
    (extra / "METADATA").write_text("Metadata-Version: 2.1\nName: fastapi\nVersion: 0.9\n", encoding="utf-8")
    try:
        with pytest.raises(pyenv.PyenvError, match="mehrfach installiert: fastapi 0.9, 1.0") as raised:
            pyenv.ensure_env(workspace, lock, lock_sha, wheelhouse=directory, verify=True)
        assert raised.value.exit_code == 4
    finally:
        shutil.rmtree(extra)
    assert pyenv.ensure_env(workspace, lock, lock_sha, wheelhouse=directory, verify=True)["status"] == "verified"


def test_verify_treats_differently_spelled_names_as_one_distribution(built):
    """Foo_Bar, foo-bar and foo.bar are one name (PEP 503); three dist-info of it are a duplicate, not three packages."""
    workspace, _report, lock, lock_sha, directory = built
    site = next((workspace / "pyenv").glob("**/site-packages"))
    made = []
    for dirname, name, version in (("Foo_Bar-1.0.dist-info", "Foo_Bar", "1.0"), ("foo.bar-2.0.dist-info", "foo.bar", "2.0")):
        made.append(site / dirname)
        made[-1].mkdir()
        (made[-1] / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n", encoding="utf-8")
    try:
        with pytest.raises(pyenv.PyenvError, match="mehrfach installiert: foo-bar 1.0, 2.0") as raised:
            pyenv.ensure_env(workspace, lock, lock_sha, wheelhouse=directory, verify=True)
        assert raised.value.exit_code == 4
    finally:
        for folder in made:
            shutil.rmtree(folder)
    assert pyenv.ensure_env(workspace, lock, lock_sha, wheelhouse=directory, verify=True)["status"] == "verified"


@pytest.mark.skipif(os.name == "nt", reason="needs a symbolic link")
def test_verify_counts_a_folder_once_when_a_link_puts_it_on_sys_path_twice(built):
    """Linux with platlibdir=lib64 lists the same site-packages twice (lib64 is a link to lib); that is no duplicate."""
    workspace, _report, lock, lock_sha, directory = built
    site = next((workspace / "pyenv").glob("**/site-packages"))
    alias, pth = site.parent / "site-packages-alias", site / "zz_alias.pth"
    alias.symlink_to(site, target_is_directory=True)
    pth.write_text(f"{alias}\n", encoding="utf-8")  # a .pth is read under -I; PYTHONPATH is not
    try:
        python = pyenv._env_python(workspace.resolve() / "pyenv")
        on_path = subprocess.run([str(python), "-I", "-c", "import sys; print(*sys.path, sep='\\n')"], capture_output=True, text=True)
        assert str(alias) in on_path.stdout.splitlines()  # the setup really puts the folder on sys.path twice
        assert pyenv.ensure_env(workspace, lock, lock_sha, wheelhouse=directory, verify=True)["status"] == "verified"
    finally:
        pth.unlink()
        alias.unlink()


@pytest.mark.parametrize("output", ['[["fastapi"]]', '[["fastapi", "1.0", "x"]]', '[[1, "1.0"]]', '["fastapi"]', '{"fastapi": "1.0"}', '{"ab": 1}', "not json"])
def test_unreadable_package_listing_ends_in_the_message_not_in_a_traceback(monkeypatch, output):
    """A broken answer of the interpreter is refused with the intended message and exit code, whatever shape it has."""
    done = subprocess.CompletedProcess([], 0, stdout=output, stderr="")
    monkeypatch.setattr(pyenv.subprocess, "run", lambda *args, **kwargs: done)
    with pytest.raises(pyenv.PyenvError, match="Die installierten Pakete der Umgebung sind nicht lesbar") as raised:
        pyenv._installed(Path("python"))
    assert raised.value.exit_code == 4


def test_deviations_name_a_duplicate_once_and_keep_the_other_findings():
    lock = pyenv.Lock("0" * 64, b"", {"fastapi": "1.0", "pydantic": "1.0"}, None)
    installed = {"fastapi": ["0.9", "1.0"], "pydantic": ["2.0"], "pip": ["24.0", "25.0"], "extra": ["1.0"]}
    assert pyenv._deviations(lock, installed) == [
        "Version abweichend: pydantic 2.0 statt 1.0",
        "nicht im Lock: extra==1.0",
        "mehrfach installiert: fastapi 0.9, 1.0",
        "mehrfach installiert: pip 24.0, 25.0",
    ]


def test_verify_confirms_then_detects_a_deviation(built):
    """Last on purpose: it damages the shared environment."""
    workspace, _report, lock, lock_sha, directory = built
    assert pyenv.ensure_env(workspace, lock, lock_sha, wheelhouse=directory, verify=True)["status"] == "verified"
    site = next((workspace / "pyenv").glob("**/site-packages/uvicorn"))
    shutil.rmtree(site)
    shutil.rmtree(next(site.parent.glob("uvicorn-1.0.dist-info")))
    with pytest.raises(pyenv.PyenvError, match="fehlt: uvicorn==1.0") as raised:
        pyenv.ensure_env(workspace, lock, lock_sha, wheelhouse=directory, verify=True)
    assert raised.value.exit_code == 4


def test_env_apply_installs_a_verified_checkout_and_records_commit_and_wheel_hash(module_built):
    workspace, source, commit, before, report, lock, lock_sha, directory = module_built
    module = report["modules"][0]
    installed = pyenv._installed(pyenv._env_python(workspace / "pyenv"))
    component = json.loads((workspace / "ocean.install.json").read_text(encoding="utf-8"))[
        "plan"]["transaction"]["components"][0]
    assert report["status"] == "created"
    assert module["catalog_id"] == "fixture-module"
    assert module["source_commit"] == commit
    assert len(module["wheel_sha256"]) == 64
    assert module["placement_verification"] == "workspace-module-fetch"
    assert installed["fixture-module"] == ["1.0"]
    assert pyenv.required_module_install_problems(workspace, pyenv._env_python(workspace / "pyenv"), [component]) == []
    receipt_bytes = (workspace / "pyenv" / pyenv.RECEIPT).read_bytes()
    repeated = pyenv.ensure_env(workspace, lock, lock_sha, wheelhouse=directory, apply=True)
    assert repeated["status"] == "verified"
    assert (workspace / "pyenv" / pyenv.RECEIPT).read_bytes() == receipt_bytes
    verified = pyenv.ensure_env(workspace, lock, lock_sha, wheelhouse=directory, verify=True)
    assert verified["status"] == "verified"
    assert verified["modules"][0]["status"] == "verified"
    assert verified["modules"][0]["wheel_sha256"] == module["wheel_sha256"]
    assert _tracked_tree(source) == before


def test_required_module_check_reads_unbound_origin_from_transaction_fetch(tmp_path):
    workspace, _source, component, commit = _make_unbound_module_checkout(tmp_path / "ws")
    problems = pyenv.required_module_install_problems(workspace, Path("python"), [component])
    assert not any("no pinned repository and source commit" in problem for problem in problems)
    assert "Workspace-Python-Umgebung oder Modulbeleg fehlt" in problems
    assert pyenv.module_sources(workspace, [component])[0].source_commit == commit


def test_required_module_check_excludes_non_python_archive_component(tmp_path):
    workspace = (tmp_path / "ws").resolve()
    component = _make_gui_archive_component(workspace)
    assert pyenv.module_sources(workspace, [component]) == []
    gui_root = Path(component["detail"]["local_path"])
    assert (gui_root / ".ocean-gui-release.zip").is_file()
    (gui_root / ".ocean-gui-release.zip").write_bytes(b"not the pinned GUI archive")
    with pytest.raises(pyenv.PyenvError, match="GUI-Archiv|GUI-Installation|Nicht-Python-Archiv"):
        pyenv.module_sources(workspace, [component])


def test_required_marker_module_without_package_or_pyproject_is_an_error(tmp_path, monkeypatch):
    workspace, _source, component, _commit = _make_unbound_marker_component_without_pyproject(tmp_path / "ws")
    checked = []
    verify = pyenv.verify_fetched_workspace_module

    def observe_pin(*args):
        checked.append(args[2:])
        return verify(*args)

    monkeypatch.setattr(pyenv, "verify_fetched_workspace_module", observe_pin)
    problems = pyenv.required_module_install_problems(workspace, Path("python"), [component])
    assert checked, "the pinned Fetch origin must be checked before rejecting the missing pyproject"
    assert any("USMC" in problem and "pyproject.toml" in problem for problem in problems)


def test_required_marker_module_without_package_or_checkout_is_an_error(tmp_path):
    workspace, _source, component, _commit = _make_unbound_marker_component_without_pyproject(tmp_path / "ws")
    component["detail"]["local_path"] = ""
    problems = pyenv.required_module_install_problems(workspace, Path("python"), [component])
    assert any("USMC" in problem and "Placement-Verzeichnis" in problem for problem in problems)


def test_python_marker_module_without_package_declaration_is_installed(module_built):
    workspace, _source, _commit, _before, report, _lock, _lock_sha, _directory = module_built
    install = json.loads((workspace / "ocean.install.json").read_text(encoding="utf-8"))
    component = install["plan"]["transaction"]["components"][0]
    assert component["from_bundles"] == ["bundle:marker"]
    assert "package" not in component["detail"]
    assert [item["catalog_id"] for item in report["modules"]] == ["fixture-module"]
    assert pyenv.required_module_install_problems(workspace, pyenv._env_python(workspace / "pyenv"), [component]) == []


def test_module_build_environment_isolates_xdg_directories(tmp_path):
    env_dir = tmp_path / "pyenv"
    env_dir.mkdir()
    isolation, environment = pyenv._module_build_environment(env_dir)
    try:
        for key in ("XDG_CACHE_HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME"):
            assert Path(environment[key]).is_relative_to(env_dir)
    finally:
        shutil.rmtree(isolation)


def test_apply_rebuilds_an_empty_module_environment_after_up(module_base_built):
    workspace, _base_report, lock, lock_sha, directory = module_base_built
    original_receipt = (workspace / "pyenv" / pyenv.RECEIPT).read_bytes()
    _workspace, _source, _component, _commit = _make_module_checkout(workspace)
    assert pyenv._base_python(workspace / "pyenv").resolve() == Path(sys.executable).resolve()

    preview = pyenv.ensure_env(workspace, lock, lock_sha, wheelhouse=directory)
    assert preview["status"] == "dry-run"
    assert preview["rebuilds_previous_module_state"] is True
    assert (workspace / "pyenv" / pyenv.RECEIPT).read_bytes() == original_receipt

    rebuilt = pyenv.ensure_env(workspace, lock, lock_sha, wheelhouse=directory, apply=True)
    assert rebuilt["status"] == "created"
    assert rebuilt["rebuilds_previous_module_state"] is True
    assert [item["catalog_id"] for item in rebuilt["modules"]] == ["fixture-module"]
    assert list(workspace.glob(".pyenv-rebuild-*")) == []

    receipt_path = workspace / "pyenv" / pyenv.RECEIPT
    stale_receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    stale_receipt["modules"][0]["source_commit"] = "f" * 40
    receipt_path.write_text(json.dumps(stale_receipt), encoding="utf-8")
    refreshed = pyenv.ensure_env(workspace, lock, lock_sha, wheelhouse=directory, apply=True)
    assert refreshed["status"] == "created"
    assert refreshed["modules"][0]["source_commit"] == _commit
    assert list(workspace.glob(".pyenv-rebuild-*")) == []

    receipt_bytes = receipt_path.read_bytes()
    repeated = pyenv.ensure_env(workspace, lock, lock_sha, wheelhouse=directory, apply=True)
    assert repeated["status"] == "verified"
    assert receipt_path.read_bytes() == receipt_bytes


def test_python_package_manifest_without_pyproject_is_an_error(tmp_path):
    workspace, _source, component, _commit = _make_unbound_marker_component_without_pyproject(
        tmp_path / "ws", "declared-python",
    )
    component["detail"]["package"] = "declared-python"
    with pytest.raises(pyenv.PyenvError, match="declared-python.*pyproject"):
        pyenv.module_sources(workspace, [component])


def test_module_build_leaves_the_verified_checkout_unchanged(module_built):
    workspace, source, _commit, before, _report, _lock, _lock_sha, _directory = module_built
    after = _tracked_tree(source)
    status = subprocess.run(
        ["git", "-C", str(source), "status", "--porcelain=v1", "--untracked-files=all"],
        check=True, capture_output=True, text=True,
    ).stdout
    assert after == before and not status
    assert not list(source.glob("build"))
    assert not list(source.glob("*.egg-info"))


def test_env_apply_refuses_a_build_backend_missing_from_the_hashed_lock(wheelhouse, tmp_path):
    directory, _hashes, lock, lock_sha = wheelhouse
    workspace, _source, _component, _commit = _make_module_checkout(tmp_path / "ws")
    with pytest.raises(pyenv.PyenvError, match="tiny-build-backend"):
        pyenv.ensure_env(workspace, lock, lock_sha, wheelhouse=directory, apply=True)
    assert not (workspace / "pyenv").exists()


def test_env_apply_rejects_a_project_local_build_backend(module_wheelhouse, tmp_path):
    directory, lock, lock_sha = module_wheelhouse
    workspace, _source, _component, _commit = _make_module_checkout(tmp_path / "ws", local_backend=True)
    with pytest.raises(pyenv.PyenvError, match="backend-path"):
        pyenv.ensure_env(workspace, lock, lock_sha, wheelhouse=directory, apply=True)
    assert not (workspace / "pyenv").exists()


def test_module_build_isolates_home_and_temp_under_the_workspace(monkeypatch, module_wheelhouse, tmp_path):
    directory, lock, lock_sha = module_wheelhouse
    workspace, _source, _component, _commit = _make_module_checkout(tmp_path / "ws")
    monkeypatch.setenv("HOME", "caller-home")
    monkeypatch.setenv("TEMP", "caller-temp")
    monkeypatch.setenv("TMP", "caller-temp")
    observed = []
    original = pyenv._run

    def capture(command, timeout, what, env=None):
        if "wheel" in command:
            observed.append(dict(env or {}))
        return original(command, timeout, what, env)

    monkeypatch.setattr(pyenv, "_run", capture)
    pyenv.ensure_env(workspace, lock, lock_sha, wheelhouse=directory, apply=True)
    assert len(observed) == 1
    isolation = workspace / "pyenv"
    assert Path(observed[0]["HOME"]).is_relative_to(isolation)
    assert Path(observed[0]["TEMP"]).is_relative_to(isolation)
    assert Path(observed[0]["TMP"]).is_relative_to(isolation)
    assert observed[0]["HOME"] != "caller-home" and observed[0]["TEMP"] != "caller-temp"
    assert not list(isolation.glob("ocean-module-isolation-*"))


def test_build_requirement_markers_use_the_selected_base_python(monkeypatch):
    from pip._vendor.packaging.markers import default_environment

    target_environment = default_environment()
    target_environment.update({"python_version": "0.0", "python_full_version": "0.0.1"})
    selected = []
    monkeypatch.setattr(
        pyenv, "_python_marker_environment",
        lambda python: selected.append(python) or target_environment,
    )
    module = pyenv.ModuleSource(
        "marker-module", Path("module"), "a" * 40, "https://example.invalid/module.git",
        "workspace-module-fetch", ('tiny-build-backend==1.0; python_version == "0.0"',),
    )
    lock = pyenv.Lock("a" * 64, b"", {"tiny-build-backend": "1.0"}, None)
    assert pyenv._missing_build_requirements(lock, [module], Path("selected-base-python")) == []
    assert selected == [Path("selected-base-python")]


def test_env_verify_rejects_a_module_receipt_for_another_source_commit(module_built):
    workspace, _source, _commit, _before, _report, lock, lock_sha, directory = module_built
    path = workspace / "ocean.install.json"
    original = path.read_bytes()
    try:
        install = json.loads(original)
        install["plan"]["transaction"]["components"][0]["detail"]["source_commit"] = "f" * 40
        path.write_text(json.dumps(install), encoding="utf-8")
        with pytest.raises(pyenv.PyenvError, match="commit"):
            pyenv.ensure_env(workspace, lock, lock_sha, wheelhouse=directory, verify=True)
    finally:
        path.write_bytes(original)


def test_env_verify_detects_an_installed_module_file_changed_from_its_wheel(module_built):
    workspace, _source, _commit, _before, _report, lock, lock_sha, directory = module_built
    installed = next((workspace / "pyenv").glob("**/site-packages/fixture_module/__init__.py"), None)
    if installed is None:
        installed = next((workspace / "pyenv").glob("**/Lib/site-packages/fixture_module/__init__.py"))
    original = installed.read_bytes()
    try:
        installed.write_bytes(original + b"# changed after installation\n")
        with pytest.raises(pyenv.PyenvError, match="Installierte Dateien stimmen nicht"):
            pyenv.ensure_env(workspace, lock, lock_sha, wheelhouse=directory, verify=True)
    finally:
        installed.write_bytes(original)


def test_env_dry_run_plans_modules_without_writing(module_wheelhouse, tmp_path):
    directory, lock, lock_sha = module_wheelhouse
    workspace, source, _component, commit = _make_module_checkout(tmp_path / "ws")
    before = _tracked_tree(source)
    report = pyenv.ensure_env(workspace, lock, lock_sha, wheelhouse=directory)
    assert report["status"] == "dry-run"
    assert [(item["catalog_id"], item["source_commit"]) for item in report["modules"]] == [
        ("fixture-module", commit),
    ]
    assert not (workspace / "pyenv").exists()
    assert _tracked_tree(source) == before


# --- Parser points that must match pip (measured against pip 25.0.1 parse_requirements) -------------------------------

PIP_REFUSES = [
    # a tab is no separator before the first --hash (pip splits the requirement at spaces only)
    (f"fastapi==1.0\t--hash=sha256:{HASH}\n", 1),
    (f"fastapi==1.0 \t--hash=sha256:{HASH}\n", 1),
    # a backslash right behind the version joins "1.0" and "--hash" into one word for pip
    (f"fastapi==1.0\\\n--hash=sha256:{HASH}\n", 1),
    # a continuation line that starts with a tab, before the first hash
    (f"# a\nfastapi==1.0 \\\n\t--hash=sha256:{HASH}\n", 2),
    # a name or version that does not end like PEP 508 says
    (f"fast-api-==1.0 --hash=sha256:{HASH}\n", 1),
    (f"fastapi.==1.0 --hash=sha256:{HASH}\n", 1),
    (f"fastapi==1.0- --hash=sha256:{HASH}\n", 1),
]
PIP_ACCEPTS = [
    f"fastapi==1.0 \\\n    --hash=sha256:{HASH}\n",  # an indented continuation keeps its separator
    f"fastapi==1.0 --hash=sha256:{HASH}\t--hash=sha256:{'b' * 64}\n",  # a tab between hashes goes through shlex
    f"fastapi==1.0 --hash=sha256:{HASH} \\\n\t--hash=sha256:{'b' * 64}\n",
    f"fast_api_==1.0 --hash=sha256:{HASH}\n",  # pip accepts a trailing underscore
]


@pytest.mark.parametrize("text, number", PIP_REFUSES)
def test_lock_lines_that_pip_refuses_are_refused_with_their_line(tmp_path, text, number):
    lock = tmp_path / "lock.txt"
    lock.write_bytes(text.encode())
    with pytest.raises(pyenv.PyenvError, match=rf"Zeile {number}:") as raised:
        pyenv.read_lock(lock, hashlib.sha256(lock.read_bytes()).hexdigest())
    assert raised.value.exit_code == 2


@pytest.mark.parametrize("text", PIP_ACCEPTS)
def test_lock_lines_that_pip_accepts_stay_accepted(tmp_path, text):
    lock = tmp_path / "lock.txt"
    lock.write_bytes(text.encode())
    parsed = pyenv.read_lock(lock, hashlib.sha256(lock.read_bytes()).hexdigest())
    assert parsed.requirements and parsed.canonical.startswith(b"fast")


@pytest.mark.parametrize(
    "head, number",
    [
        ("# -*- coding: utf-16 -*-\n", 1),
        ("# coding=latin-1\n", 1),
        ("# encoding: cp1252\n", 1),
        ("# a\n# coding: utf-16\n", 2),
        ("# coding: no-such-codec\n", 1),
        ("# decoding: x\n", 1),  # pip's pattern is a bare `coding[:=]`; it then fails on the name
    ],
)
def test_lock_with_a_pep263_coding_other_than_utf8_is_refused(tmp_path, head, number):
    lock = tmp_path / "lock.txt"
    lock.write_bytes((head + f"fastapi==1.0 --hash=sha256:{HASH}\n").encode())
    with pytest.raises(pyenv.PyenvError, match=rf"Zeile {number}: die Kodierungszeile") as raised:
        pyenv.read_lock(lock, hashlib.sha256(lock.read_bytes()).hexdigest())
    assert raised.value.exit_code == 2


@pytest.mark.parametrize(
    "head",
    [
        "# -*- coding: utf-8 -*-\n",
        "# coding: UTF8\n",
        "# a\n# b\n# coding: utf-16\n",  # pip reads lines 1 and 2 only
        "# ocean-python: 3.12 (no coding declaration)\n",
    ],
)
def test_lock_with_utf8_or_no_coding_declaration_is_read(tmp_path, head):
    lock = tmp_path / "lock.txt"
    lock.write_bytes((head + f"fastapi==1.0 --hash=sha256:{HASH}\n").encode())
    assert pyenv.read_lock(lock, hashlib.sha256(lock.read_bytes()).hexdigest()).requirements == {"fastapi": "1.0"}


@pytest.mark.parametrize(
    "call, output",
    [
        (pyenv._installed, '[["fastapi", "1.0"]]'),
        (pyenv._installed_details, '[["fastapi", "1.0"]]'),
        (pyenv._interpreter_install_paths, '{"purelib": "/site"}'),
        (pyenv._python_marker_environment, '{"os_name": "posix"}'),
        (pyenv._probe_version, "3.12\n"),
    ],
)
def test_an_interpreter_that_exits_non_zero_is_refused_even_when_its_output_is_valid(monkeypatch, call, output):
    """A child that prints valid JSON and then fails must not be believed (the `returncode != 0` checks)."""
    for code, refused in ((0, False), (1, True)):
        done = subprocess.CompletedProcess([], code, stdout=output, stderr="boom")
        monkeypatch.setattr(pyenv.subprocess, "run", lambda *args, _done=done, **kwargs: _done)
        if refused:
            with pytest.raises(pyenv.PyenvError):
                call(Path("python"))
        else:
            assert call(Path("python"))  # the same answer with exit 0 is read: the test fails for the right reason


# --- A hard kill during a module rebuild leaves `.pyenv-rebuild-*` behind ----------------------------------------------


def _fake_environment(workspace: Path, directory: Path, *, receipt: bool = True, marker: bool = False) -> None:
    """A directory that looks like an environment of this tool; `workspace` must be resolved."""
    python = pyenv._env_python(directory)
    python.parent.mkdir(parents=True, exist_ok=True)
    python.write_text("", encoding="utf-8")
    (directory / "marker.txt").write_text(directory.name, encoding="utf-8")
    if receipt:
        (directory / pyenv.RECEIPT).write_text(
            json.dumps({
                "schema": pyenv.RECEIPT_SCHEMA, "lock_sha256": "a" * 64,
                "interpreter": str(pyenv._env_python(workspace / "pyenv")), "modules": [],
            }),
            encoding="utf-8",
        )
    if marker:
        (directory / pyenv.BUILDING).write_text(json.dumps({"schema": pyenv.BUILDING_SCHEMA}), encoding="utf-8")


def _tree(path: Path) -> list[str]:
    return sorted(str(item.relative_to(path)) for item in path.rglob("*"))


@pytest.mark.parametrize("unfinished_build", [False, True])
def test_a_killed_rebuild_with_a_complete_backup_is_restored_on_apply(wheelhouse, tmp_path, monkeypatch, unfinished_build):
    directory, _hashes, lock, _sha = wheelhouse
    workspace = tmp_path / "ws"
    workspace.mkdir()
    workspace = workspace.resolve()
    env_dir = workspace / "pyenv"
    root = workspace / ".pyenv-rebuild-killed"
    _fake_environment(workspace, root / "previous")
    if unfinished_build:  # killed after the new build had started: its own marker, no receipt
        _fake_environment(workspace, env_dir, receipt=False, marker=True)
    lock_sha = hashlib.sha256(lock.read_bytes()).hexdigest()
    receipt_path = root / "previous" / pyenv.RECEIPT
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["lock_sha256"] = lock_sha
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
    monkeypatch.setattr(pyenv, "_probe_version", lambda _python: VERSION)
    monkeypatch.setattr(pyenv, "_installed", lambda _python: {name: ["1.0"] for name in PACKAGES})
    checked = []
    monkeypatch.setattr(pyenv, "_check_dependencies", checked.append)  # restored interpreter is a fixture file
    before = _tree(root)

    for kwargs in ({}, {"verify": True}):  # a dry run and a verify only report; nothing moves
        with pytest.raises(pyenv.PyenvError, match=r"unterbrochener Neuaufbau.*Alter .*--apply") as raised:
            pyenv.ensure_env(workspace, lock, lock_sha, wheelhouse=directory, **kwargs)
        assert str(root / "previous") in str(raised.value) and _tree(root) == before

    report = pyenv.ensure_env(workspace, lock, lock_sha, wheelhouse=directory, apply=True)
    assert checked == [pyenv._env_python(env_dir)]
    assert report["status"] == "verified" and report["restored_interrupted_rebuild"] == str(root)
    assert (env_dir / "marker.txt").read_text(encoding="utf-8") == "previous"  # the saved environment, not the unfinished one
    assert not root.exists()


@pytest.mark.parametrize("case", ["environment-complete", "backup-incomplete", "two-backups", "foreign-environment"])
def test_a_leftover_rebuild_that_cannot_be_restored_safely_is_reported_and_nothing_is_deleted(wheelhouse, tmp_path, case):
    directory, _hashes, lock, lock_sha = wheelhouse
    workspace = tmp_path / "ws"
    workspace.mkdir()
    workspace = workspace.resolve()
    root = workspace / ".pyenv-rebuild-killed"
    _fake_environment(workspace, root / "previous", receipt=case != "backup-incomplete")
    if case == "environment-complete":
        _fake_environment(workspace, workspace / "pyenv")
    elif case == "two-backups":
        _fake_environment(workspace, workspace / ".pyenv-rebuild-other" / "previous")
    elif case == "foreign-environment":
        (workspace / "pyenv").mkdir()
        (workspace / "pyenv" / "pyvenv.cfg").write_text("mine", encoding="utf-8")
    before = _tree(workspace)
    for apply in (False, True):
        with pytest.raises(pyenv.PyenvError, match=r"liegengeblieben.*\.pyenv-rebuild-killed.*Alter .*nichts automatisch") as raised:
            pyenv.ensure_env(workspace, lock, lock_sha, wheelhouse=directory, apply=apply)
        assert raised.value.exit_code == 3 and _tree(workspace) == before
