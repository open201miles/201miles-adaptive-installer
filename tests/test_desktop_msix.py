"""Local public MSIX assembly contract without signing or shell execution."""
from __future__ import annotations

import ast
import json
import subprocess
import sys
import zipfile
from pathlib import Path
from urllib.parse import quote

import pytest

from test_desktop_artifacts import _resources, _sha
from tools import desktop_artifacts, desktop_msix as msix
from tools.desktop_backend import DesktopRuntimeError


def _pe(path, machine=0x8664):
    header = bytearray(64)
    header[:2] = b"MZ"
    header[60:64] = (64).to_bytes(4, "little")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(bytes(header) + b"PE\0\0" + machine.to_bytes(2, "little"))


@pytest.fixture
def inputs(tmp_path):
    runtime = tmp_path / "resources"
    index, _, _, _, _ = _resources(runtime)
    shell = tmp_path / "shell"
    shell.mkdir()
    _pe(shell / "desktop.exe")
    _pe(runtime / "python" / "python.exe")
    (runtime / "python" / "GMT+0").write_bytes(b"synthetic time zone")
    (shell / "Assets").mkdir()
    (shell / "Assets" / "Logo.png").write_bytes(b"synthetic logo")
    (shell / "AppxManifest.xml").write_text(r"""
        <Package xmlns="http://schemas.microsoft.com/appx/manifest/foundation/windows10"
                 xmlns:uap="http://schemas.microsoft.com/appx/manifest/uap/windows10">
          <Identity Name="Mile201.AssemblyFixture" Publisher="CN=AssemblyFixture" Version="1.0.0.0"
                    ProcessorArchitecture="x64" />
          <Properties><Logo>Assets\Logo.png</Logo></Properties>
          <Applications><Application Executable="desktop.exe" EntryPoint="Windows.FullTrustApplication">
            <uap:VisualElements Square150x150Logo="Assets\Logo.png" Square44x44Logo="Assets\Logo.png" />
          </Application></Applications>
        </Package>
    """, encoding="utf-8")
    (shell / "ocean-runtime").mkdir()
    (shell / "ocean-runtime" / "legacy.txt").write_bytes(b"do not use this tree")
    tooling = Path(msix.__file__).parent
    for leaf in msix.TRUSTED_BACKEND:
        destination = runtime / (msix.TOOLS + leaf).removeprefix(msix.RUNTIME)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes((tooling / leaf).read_bytes())
    paths = {name: _sha(shell / name) for name in ("AppxManifest.xml", "desktop.exe", "Assets/Logo.png")}
    for path in runtime.rglob("*"):
        package_name = msix.RUNTIME + path.relative_to(runtime).as_posix()
        if path.is_file() and (package_name in msix.RUNTIME_ARTIFACTS or package_name.startswith(msix.PYTHON_ROOT)):
            paths[package_name] = _sha(path)
    inventory = tmp_path / "inventory.json"
    document = {"schema": msix.SCHEMA, "architecture": "x64", "files": paths}
    inventory.write_text(json.dumps(document), encoding="utf-8")
    makeappx = tmp_path / "makeappx.exe"
    makeappx.touch()
    return {
        "resources": runtime, "public_index_sha256": _sha(index), "shell_root": shell,
        "inventory": inventory, "inventory_sha256": _sha(inventory), "makeappx": makeappx,
        "output": tmp_path / "fixture.msix",
    }, document


def test_trusted_backend_names_every_module_the_packaged_backend_loads():
    root = Path(msix.__file__).parents[1]
    # `_serve` starts the installed edition, not the package. The lifecycle loads the last two when it needs them.
    used = {"desktop_backend", "runtime_supervisor", "install_binding"}
    for part in ast.parse((root / "tools" / "desktop_backend.py").read_text(encoding="utf-8")).body:
        for node in () if getattr(part, "name", "") == "_serve" else ast.walk(part):
            if isinstance(node, ast.ImportFrom) and node.module == "tools":
                used |= {name.name for name in node.names}
            elif isinstance(node, ast.ImportFrom) and (node.module or "").startswith("tools."):
                used.add(node.module.removeprefix("tools."))
    code = (f"import sys; sys.path.insert(0, sys.argv[1]); from tools import {', '.join(sorted(used))}; "
            "print(*(name for name in sys.modules if name.startswith('tools.')))")
    loaded = subprocess.run([sys.executable, "-I", "-c", code, str(root)],
                            capture_output=True, text=True, check=True).stdout.split()
    assert {name.removeprefix("tools.") + ".py" for name in loaded} | {"__init__.py"} == set(msix.TRUSTED_BACKEND)


def test_assembly_copies_only_pinned_inputs_and_generates_launcher(inputs, monkeypatch):
    options, document = inputs

    def pack(args, **_):
        assert args[1] == "pack" and "/no" in args and "/nv" not in args
        staged = Path(args[args.index("/d") + 1])
        target = Path(args[args.index("/p") + 1])
        expected = set(document["files"]) | {"ocean-runtime/desktop_backend.py"}
        assert {file.relative_to(staged).as_posix() for file in staged.rglob("*") if file.is_file()} == expected
        with zipfile.ZipFile(target, "w") as archive:
            for name in expected:
                archive.write(staged / name, quote(name))  # as MakeAppx does
            for name in msix.PACKAGE_METADATA:
                archive.writestr(name, b"simulated SDK metadata")
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(msix.subprocess, "run", pack)
    report = msix.assemble_public_msix(**options)
    assert report["unsigned"] is True
    assert report["archive_sha256"] == _sha(options["output"])
    assert report["identity"]["architecture"] == "x64"
    assert report["verified_payload_files"] == len(document["files"]) + 1


@pytest.mark.parametrize(("failure", "message"), [
    ("missing-shell", "fehlt"), ("changed-shell", "SHA-256"), ("wrong-index", "Desktop-Index"),
    ("wrong-inventory", "MSIX-Dateiinventars"), ("wrong-machine", "Paketarchitektur"),
    ("wrong-native-dll", "Paketarchitektur"), ("wrong-manifest", "Paketarchitektur"),
    ("store-version", "nimmt die Paketversion 0.2.30.0 nicht an"),
    ("git", "unzulässige Datei"), ("external-python-path", "Python-Suchpfad"),
    ("changed-module", "anderen Version"), ("foreign-module", "anderen Version"),
])
def test_invalid_inputs_never_call_pack_or_publish_output(inputs, monkeypatch, failure, message):
    options, document = inputs
    shell = options["shell_root"]
    if failure == "missing-shell":
        (shell / "desktop.exe").unlink()
    elif failure == "changed-shell":
        (shell / "desktop.exe").write_bytes(b"changed")
    elif failure == "wrong-index":
        options["public_index_sha256"] = "0" * 64
    elif failure == "wrong-machine":
        _pe(shell / "desktop.exe", machine=0xAA64)
        document["files"]["desktop.exe"] = _sha(shell / "desktop.exe")
    elif failure == "wrong-native-dll":
        path = options["resources"] / "python" / "library.dll"
        _pe(path, machine=0x014C)
        document["files"]["ocean-runtime/python/library.dll"] = _sha(path)
    elif failure == "wrong-manifest":
        manifest = shell / "AppxManifest.xml"
        manifest.write_bytes(manifest.read_bytes().replace(b'Architecture="x64"', b'Architecture="arm64"'))
        document["files"]["AppxManifest.xml"] = _sha(manifest)
    elif failure == "store-version":
        manifest = shell / "AppxManifest.xml"
        manifest.write_bytes(manifest.read_bytes().replace(b'Version="1.0.0.0"', b'Version="0.2.30.0"'))
        document["files"]["AppxManifest.xml"] = _sha(manifest)
    elif failure == "git":
        document["files"]["ocean-runtime/python/.git/config"] = "0" * 64
    elif failure == "external-python-path":
        pth = options["resources"] / "python" / "python312._pth"
        pth.write_bytes(b"../outside\nimport site\n")
        document["files"]["ocean-runtime/python/python312._pth"] = _sha(pth)
    elif failure in {"changed-module", "foreign-module"}:
        leaf = "install_binding.py" if failure == "changed-module" else "extra.py"
        path = options["resources"] / (msix.TOOLS + leaf).removeprefix(msix.RUNTIME)
        path.write_bytes(b"# not from this tool version\n")
        document["files"][msix.TOOLS + leaf] = _sha(path)
    options["inventory"].write_text(json.dumps(document), encoding="utf-8")
    options["inventory_sha256"] = ("0" * 64 if failure == "wrong-inventory" else _sha(options["inventory"]))
    monkeypatch.setattr(msix.subprocess, "run", lambda *args, **kwargs: pytest.fail("unvalidated input reached SDK"))
    error = desktop_artifacts.DesktopArtifactError if failure == "wrong-index" else DesktopRuntimeError
    with pytest.raises(error, match=message):
        msix.assemble_public_msix(**options)
    assert not options["output"].exists()
    assert not list(options["output"].parent.glob(".mile201-msix-*"))
