"""The staged MSIX inputs: pinned, with the right identity, and checked by a job that cannot publish anything."""
import json
import re
import subprocess
import sys
import zipfile
from pathlib import Path
from xml.etree import ElementTree

import pytest
import yaml

from tools import desktop_artifacts as artifacts
from tools import desktop_msix as msix
from tools import desktop_msix_inputs as inputs
from tools.desktop_backend import DesktopRuntimeError, _sha256

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = {"name": "OPEN201.UpdateFixture", "publisher": "CN=OPEN201 Update Fixture"}


def _identity(text: str) -> dict:
    return ElementTree.fromstring(text).find(msix.MANIFEST_NS + "Identity").attrib


@pytest.mark.parametrize("version", ["0.2.45.0", "1.0.0.1", "1.0.0", "1.0.70000.0", "01.0.0.0", "1.0.0.0-beta"])
def test_versions_the_store_rejects_are_refused(version):
    with pytest.raises(DesktopRuntimeError, match="Microsoft Store"):
        msix.store_version(version)


def test_only_the_version_changes_for_the_store_package():
    original = (inputs.STORE / msix.MANIFEST).read_text(encoding="utf-8")
    text = inputs.manifest("1.2.3.0")
    assert _identity(text) == {**_identity(original), "Version": "1.2.3.0"}
    assert text.replace('Version="1.2.3.0"', "", 1) == original.replace(f'Version="{_identity(original)["Version"]}"', "", 1)


def test_test_identity_needs_a_fixture_name_and_its_own_publisher():
    identity = _identity(inputs.manifest("1.0.0.0", **FIXTURE))
    assert (identity["Name"], identity["Publisher"]) == (FIXTURE["name"], FIXTURE["publisher"])
    for name, publisher in (("EllmosAI.OpenOcean", "CN=x"), ("OPEN201.Desktop", "CN=x"),
                            (FIXTURE["name"], 'CN="x"'), (FIXTURE["name"], None)):
        with pytest.raises(DesktopRuntimeError):
            inputs.manifest("1.0.0.0", name=name, publisher=publisher)


def _fake_tools(commands: list):
    """Stand in for git, pip and the role export. They leave the files the real ones would leave."""
    bindings = {f"module:{name}": {"catalog_id": name, "repository": f"https://github.com/open201miles/{name}",
                                   "commit": commit * 40} for name, commit in (("mile201", "a"), ("llm-note", "d"))}

    def run(command, **_):
        commands.append(command)
        if "checkout" in command:
            root = Path(command[command.index("-C") + 1])
            (root / "marker").mkdir()
            (root / "marker" / "component-bindings.json").write_text(json.dumps({"bindings": bindings}))
            (root / "marker" / "python-lock.txt").write_bytes(b"fixture")
            (root / artifacts.HOST_MANIFEST).write_text(json.dumps({"roles": [{"id": "x"}] if root.name == "llm-note" else []}))
            (root / "pyproject.toml").write_text('[project]\ndependencies = ["fastapi>=0.115,<1"]\n')
        elif "export-roles" in command:
            Path(command[command.index("--output") + 1]).write_bytes(b"roles")
        elif "archive" in command:
            Path(command[command.index("-o") + 1]).write_bytes(b"host")
        elif "wheel" in command:
            built = Path(command[command.index("--wheel-dir") + 1])
            built.mkdir()
            (built / "llm_note-1.0.5-py3-none-any.whl").touch()
        elif "install" in command:
            target = Path(command[command.index("--target") + 1])
            (target / "bin").mkdir(parents=True)
            (target / "bin" / "uvicorn.exe").write_bytes(b"launcher with a build path")
            (target / "fastapi.py").write_text("")

    return run


@pytest.mark.skipif(sys.version_info < (3, 11), reason="the build reads pyproject.toml with tomllib")
def test_the_staged_files_match_their_inventory(tmp_path, monkeypatch):
    embedded, gui = tmp_path / "python.zip", tmp_path / "gui.zip"
    with zipfile.ZipFile(embedded, "w") as archive:
        archive.writestr("python.exe", "python")
        archive.writestr("python312._pth", "python312.zip\n.\n")
    gui.write_bytes(b"gui")
    shell = tmp_path / "shell.exe"
    shell.write_bytes(b"shell")
    gui_pin = tmp_path / "gui.json"
    gui_pin.write_text(json.dumps({"source": {"commit": "b" * 40, "archive_sha256": _sha256(gui)}}))
    pins = tmp_path / "pins.json"
    pins.write_text(json.dumps({"python": {"sha256": _sha256(embedded)},
                                "recipe": {"repository": "open201miles/201miles-bundles", "commit": "c" * 40}}))
    commands = []
    monkeypatch.setattr(inputs, "GUI_PIN", gui_pin)
    monkeypatch.setattr(inputs, "PINS", pins)
    monkeypatch.setattr(inputs, "PYTHON", inputs.sys.version_info[:2])
    monkeypatch.setattr(inputs.sysconfig, "get_platform", lambda: "win-amd64")
    def reviewed(source, commit):
        assert commit == "c" * 40
        entries = json.loads((source / "marker/component-bindings.json").read_bytes())["bindings"]
        return {"modules": {item["catalog_id"]: item for item in entries.values()},
                "python_lock_sha256": _sha256(source / "marker/python-lock.txt")}

    monkeypatch.setattr(inputs, "server_recipe", reviewed)
    monkeypatch.setattr(inputs.subprocess, "run", _fake_tools(commands))
    arguments = {"shell_exe": shell, "python_archive": embedded, "gui_archive": gui,
                 "versions": ["1.0.0.0", "1.0.1.0"], **FIXTURE}
    result = inputs.stage(tmp_path / "out", **arguments)

    fetched = [tuple(command[-2:]) for command in commands if "fetch" in command]
    assert fetched == [("https://github.com/open201miles/201miles-bundles", "c" * 40),
                       ("https://github.com/open201miles/mile201", "a" * 40),
                       ("https://github.com/open201miles/llm-note", "d" * 40)]
    download, wheel, install = (command for command in commands if "pip" in command)
    assert {"--require-hashes", "--no-deps"} <= set(download) and Path(download[-1]).name == "python-lock.txt"
    assert all("--no-index" in command for command in (wheel, install))  # only files the download verified
    assert [Path(source).name for source in wheel[wheel.index("--wheel-dir") + 2:]] == ["llm-note"]
    # A path instead of the name would put the path of the build machine into the package.
    assert install[-2:] == ["llm_note==1.0.5", "fastapi>=0.115,<1"]
    export = next(command for command in commands if "export-roles" in command)
    assert "-B" in export and export[-1] == "--role-module=llm-note=" + "d" * 40  # only modules that have roles
    origins = [command[-1] for command in commands if "remote" in command]
    assert origins == [url for url, _ in fetched]
    assert commands[-1][-1] == "a" * 40
    runtime = Path(result["resources"])
    assert json.loads((runtime / artifacts.INDEX).read_text())["host_commit"] == "a" * 40
    assert not (runtime / "python" / inputs.SITE_PACKAGES / "bin").exists()
    index = runtime / artifacts.INDEX
    assert _sha256(index) == result["public_runtime_sha256"]
    assert json.loads(index.read_text())["host_archive_sha256"] == _sha256(runtime / artifacts.HOST_ARCHIVE)
    assert json.loads(index.read_text())["role_library_sha256"] == _sha256(runtime / artifacts.ROLE_LIBRARY)
    assert {path.name for path in (runtime / "python" / inputs.SITE_PACKAGES / "tools").iterdir()} == set(msix.TRUSTED_BACKEND)
    for package, version in zip(result["packages"], arguments["versions"], strict=True):
        root, inventory = Path(package["shell_root"]), Path(package["inventory"])
        assert _sha256(inventory) == package["inventory_sha256"]
        files = json.loads(inventory.read_text())["files"]
        assert _identity((root / msix.MANIFEST).read_text(encoding="utf-8"))["Version"] == version
        assert files["open-ocean-desktop.exe"] == _sha256(shell)
        staged = {path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_file()}
        staged |= {msix.RUNTIME + path.relative_to(runtime).as_posix() for path in runtime.rglob("*") if path.is_file()}
        assert set(files) == staged

    with pytest.raises(FileExistsError):
        inputs.stage(tmp_path / "out", **arguments)
    gui.write_bytes(b"another gui")
    with pytest.raises(DesktopRuntimeError, match="GUI-Archiv"):
        inputs.stage(tmp_path / "second", **arguments)


def test_the_logos_exist_in_the_size_their_name_promises():
    root = ElementTree.parse(inputs.STORE / msix.MANIFEST).getroot()
    named = {value for element in root.iter() for value in (*element.attrib.values(), element.text or "")
             if value.endswith(".png")}
    sizes = {}
    for value in named:
        data = (inputs.STORE / value.replace("\\", "/")).read_bytes()
        assert data.startswith(b"\x89PNG\r\n\x1a\n")
        sizes[value] = (int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big"))
    assert sizes == {r"Assets\StoreLogo.png": (50, 50), r"Assets\Square150x150Logo.png": (150, 150),
                     r"Assets\Square44x44Logo.png": (44, 44)}


def test_the_job_is_manual_and_publishes_only_its_protocol_and_an_ordered_store_package():
    source = (ROOT / ".github" / "workflows" / "desktop-msix.yml").read_text(encoding="utf-8")
    workflow = yaml.safe_load(source)
    assert list(workflow[True]) == ["workflow_dispatch"]  # YAML 1.1 reads the key "on" as true
    runner = workflow[True]["workflow_dispatch"]["inputs"]["runner"]
    # Hosted machines that GitHub discards, never an own runner.
    assert (runner["type"], runner["options"]) == ("choice", ["windows-latest", "windows-11-arm"])
    assert workflow["permissions"] == {"contents": "read"}
    assert "secrets." not in source and "github.token" not in source and "Export-" not in source
    job, = workflow["jobs"].values()
    assert job["runs-on"] == "${{ inputs.runner }}"
    assert inputs.FIXTURE.fullmatch(job["env"]["FIXTURE_NAME"])
    assert _identity((inputs.STORE / msix.MANIFEST).read_text(encoding="utf-8"))["Name"] not in source
    uploads = {step["with"]["path"]: step["if"] for step in job["steps"] if "upload-artifact" in step.get("uses", "")}
    # Without !cancelled() the package stays behind when a check has failed.
    assert uploads == {".msix/protocol": "${{ !cancelled() }}", ".msix/store": "${{ inputs.store && inputs.runner == 'windows-latest' }}"}
    assert workflow[True]["workflow_dispatch"]["inputs"]["store"]["default"] is False
    assert source.index("WORK\\store\\mile201_") < source.index("signtool sign")  # the Store expects the unsigned file
    assert "NonExportable" in source
    # Never a package or a key.
    written = re.findall(r"PROTOCOL\\([\w${}:().-]+)", source)
    assert written and all(name.endswith((".json", ".xml", ".txt", ".png")) for name in written)


def test_the_pins_name_full_public_commits():
    pins = json.loads(inputs.PINS.read_text(encoding="utf-8"))
    for source in (pins["recipe"], pins["shell"]):
        assert re.fullmatch(r"open201miles/[\w.-]+", source["repository"]) and re.fullmatch(r"[0-9a-f]{40}", source["commit"])
    assert pins["python"]["url"].startswith("https://www.python.org/")


def test_a_failed_tool_becomes_a_short_message(tmp_path, monkeypatch, capsys):
    def fail(*_, **__):
        raise subprocess.CalledProcessError(1, ["pip"])

    monkeypatch.setattr(inputs, "stage", fail)
    arguments = [value for name in ("output", "shell-exe", "python-archive", "gui-archive")
                 for value in (f"--{name}", str(tmp_path))]
    assert inputs.main([*arguments, "--version", "1.0.0.0"]) == 1
    assert "Desktop-MSIX-Eingaben" in capsys.readouterr().err
