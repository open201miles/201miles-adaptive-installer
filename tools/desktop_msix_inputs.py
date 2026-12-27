"""Stage the pinned inputs of the Desktop MSIX. The same steps run in CI and on a developer machine."""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import sysconfig
import zipfile
from pathlib import Path

from tools import desktop_artifacts as artifacts
from tools import desktop_msix as msix
from tools.desktop_backend import DesktopRuntimeError, _sha256
from tools.desktop_msix_recipe import BUNDLES, HOST, digest, recipe as server_recipe

ROOT = Path(__file__).resolve().parents[1]
STORE = ROOT / "packaging" / "windows-store"
PINS = STORE / "desktop-msix-pins.v1.json"
GUI_PIN = ROOT / "architecture" / "gui-consumer.v1.json"
PYTHON = (3, 12)
SITE_PACKAGES = "Lib/site-packages"
RECIPE = "marker"
EXPORT_ROLES = ("import sys; sys.path[:0] = sys.argv[1:3]; del sys.argv[1:3]; "
                "from mile201.cli import main; raise SystemExit(main())")
FIXTURE = re.compile(r"OPEN201\.[A-Za-z0-9.-]*Fixture[A-Za-z0-9.-]*")


def _require(ok: bool, message: str) -> None:
    if not ok:
        raise DesktopRuntimeError(message)


def _pinned(path: Path, sha256: str, label: str) -> Path:
    _require(path.is_file() and _sha256(path) == sha256, f"{label} stimmt nicht mit dem festgelegten SHA-256 überein.")
    return path


def manifest(version: str, *, name: str | None = None, publisher: str | None = None) -> str:
    """The checked-in manifest with another version and, for a test package only, another identity."""
    text = (STORE / msix.MANIFEST).read_text(encoding="utf-8")
    msix.store_version(version)
    _require((name is None) == (publisher is None), "Name und Publisher der Testanwendung gehören zusammen.")
    values = {"Version": version}
    if name is not None:
        _require(FIXTURE.fullmatch(name) is not None, "Eine andere Identität ist nur für eine OPEN201-Testanwendung erlaubt.")
        _require(re.fullmatch(r"CN=[A-Za-z0-9 .-]+", publisher) is not None, "Ungültiger Publisher der Testanwendung.")
        values.update(Name=name, Publisher=publisher)
    start = text.index("<Identity")
    end = text.index("/>", start)
    identity = text[start:end]
    for key, value in values.items():
        identity, count = re.subn(rf'(\b{key}=")[^"]*(")', lambda match, value=value: match[1] + value + match[2], identity)
        _require(count == 1, f"Das AppxManifest benötigt genau ein Feld {key} in der Identität.")
    return text[:start] + identity + text[end:]


def _git(repository: Path, *arguments: str) -> None:
    # Without autocrlf=false the files, and with them every hash, would depend on the Git setup of the machine.
    subprocess.run(["git", "-C", str(repository), "-c", "core.autocrlf=false", *arguments], check=True,
                   stdin=subprocess.DEVNULL)


def _checkout(target: Path, url: str, commit: str) -> Path:
    target.mkdir(parents=True)
    _git(target, "init", "--quiet")
    _git(target, "remote", "add", "origin", url)  # mile201 reads roles only from a checkout that names its origin
    _git(target, "fetch", "--quiet", "--depth", "1", url, commit)
    _git(target, "checkout", "--quiet", "--detach", commit)
    return target


def _pip(command: str, *arguments: object) -> None:
    # Standard output belongs to the JSON result of this tool.
    subprocess.run([sys.executable, "-m", "pip", "--isolated", "--disable-pip-version-check", command, "--quiet",
                    *map(str, arguments)], check=True, stdin=subprocess.DEVNULL, stdout=sys.stderr)


def _export_roles(output: Path, workspace: Path, host: Path, packages: Path, commits: dict[str, str]) -> None:
    """Write the roles of all modules into one file. The package itself has no module checkouts and no Git."""
    modules = workspace / "modules"
    pins = [f"--role-module={name}={commit}" for name, commit in commits.items()
            if json.loads((modules / name / artifacts.HOST_MANIFEST).read_text(encoding="utf-8")).get("roles")]
    # -B: this imports from the folder that becomes the package.
    subprocess.run([sys.executable, "-I", "-B", "-c", EXPORT_ROLES, str(host / "src"), str(packages), "export-roles",
                    "--workspace", str(workspace), "--output", str(output), *pins],
                   check=True, stdin=subprocess.DEVNULL, stdout=sys.stderr)


def _recipe(work: Path, packages: Path, recipe: dict, roles: Path) -> tuple[Path, str]:
    """Install the modules of the pinned recipe with its locked packages. Return the mile201 checkout and commit."""
    import tomllib  # Python 3.11 or newer, stage() requires 3.12

    _require(recipe["repository"] == BUNDLES, "Unbekanntes MSIX-Rezept.")
    commit = digest(recipe["commit"], 40)
    source = _checkout(work / "recipe", f"https://github.com/{BUNDLES}", commit)
    reviewed = server_recipe(source, commit)
    lock = source / RECIPE / "python-lock.txt"
    _require(not lock.is_symlink() and lock.resolve(strict=True) == lock.absolute(), "Umgeleiteter Python-Lock.")
    _pinned(lock, reviewed["python_lock_sha256"], "Python-Lock")
    commits = {name: item["commit"] for name, item in reviewed["modules"].items()}
    checkouts = {name: _checkout(work / "workspace" / "modules" / name, item["repository"], item["commit"])
                 for name, item in reviewed["modules"].items()}
    host = checkouts.pop(HOST)
    locked, built = work / "locked", work / "wheels"
    _pip("download", "--no-deps", "--only-binary", ":all:", "--require-hashes", "--dest", locked,
         "-r", lock)
    # From here on pip sees only the verified files. It leaves out what only the build needed.
    _pip("wheel", "--no-deps", "--no-index", "--find-links", locked, "--wheel-dir", built, *checkouts.values())
    # By name, not by path: pip would write the path of this machine into the package.
    modules = ["==".join(wheel.name.split("-")[:2]) for wheel in sorted(built.glob("*.whl"))]
    needed = tomllib.loads((host / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
    _pip("install", "--no-index", "--find-links", locked, "--find-links", built, "--only-binary", ":all:",
         "--no-compile", "--target", packages, *modules, *needed)
    _export_roles(roles, work / "workspace", host, packages, commits)
    return host, commits[HOST]


def _runtime(target: Path, work: Path, pins: dict, *, python_archive: Path, gui_archive: Path) -> str:
    gui = json.loads(GUI_PIN.read_text(encoding="utf-8"))["source"]
    _pinned(python_archive, pins["python"]["sha256"], "Das eingebettete Python")
    _pinned(gui_archive, gui["archive_sha256"], "Das GUI-Archiv")
    python = target / "python"
    with zipfile.ZipFile(python_archive) as archive:
        archive.extractall(python)
    path_file = next(python.glob("python3*._pth"))
    path_file.write_text(f"{path_file.stem}.zip\n.\n{SITE_PACKAGES}\n", encoding="ascii", newline="\n")
    packages = python / SITE_PACKAGES
    host, roles = target / artifacts.HOST_ARCHIVE, target / artifacts.ROLE_LIBRARY
    host.parent.mkdir()
    host_source, host_commit = _recipe(work, packages, pins["recipe"], roles)
    shutil.rmtree(packages / "bin", ignore_errors=True)  # console launchers, unused and bound to the build path
    (packages / "tools").mkdir()
    for name in msix.TRUSTED_BACKEND:
        shutil.copyfile(Path(__file__).with_name(name), packages / "tools" / name)
    _git(host_source, "archive", "--format=zip", "-o", str(host), host_commit)
    shutil.copyfile(gui_archive, target / artifacts.GUI_ARCHIVE)
    index = target / artifacts.INDEX
    index.write_text(json.dumps({
        "schema": artifacts.INDEX_SCHEMA, "host_commit": host_commit, "host_archive_sha256": _sha256(host),
        "gui_commit": gui["commit"], "gui_archive_sha256": gui["archive_sha256"],
        "role_library_sha256": _sha256(roles),
    }, indent=2) + "\n", encoding="utf-8", newline="\n")
    return _sha256(index)


def stage(output: Path, *, shell_exe: Path, python_archive: Path, gui_archive: Path, versions: list[str],
          name: str | None = None, publisher: str | None = None) -> dict:
    _require(sys.version_info[:2] == PYTHON and sysconfig.get_platform() == "win-amd64",
             "Der Zusammenbau benötigt Python 3.12 für Windows x64, passend zum eingebetteten Interpreter.")
    output.mkdir(parents=True)  # a new folder only, never on top of older inputs
    output = output.resolve()
    pins = json.loads(PINS.read_text(encoding="utf-8"))
    runtime = output / "ocean-runtime"
    index_sha256 = _runtime(runtime, output / "build", pins, python_archive=python_archive, gui_archive=gui_archive)
    shared = {msix.RUNTIME + path.relative_to(runtime).as_posix(): _sha256(path)
              for path in sorted(runtime.rglob("*")) if path.is_file()}
    packages = []
    for version in versions:
        text = manifest(version, name=name, publisher=publisher)
        shell = output / f"shell-{version}"
        shutil.copytree(STORE / "Assets", shell / "Assets")
        (shell / msix.MANIFEST).write_text(text, encoding="utf-8", newline="\n")
        shutil.copyfile(shell_exe, shell / re.search(r'Executable="([^"]+)"', text)[1])
        files = {path.relative_to(shell).as_posix(): _sha256(path) for path in sorted(shell.rglob("*")) if path.is_file()}
        inventory = output / f"msix-inputs-{version}.json"
        inventory.write_text(json.dumps({"schema": msix.SCHEMA, "architecture": "x64", "files": {**files, **shared}},
                                        indent=1) + "\n", encoding="utf-8", newline="\n")
        packages.append({"version": version, "shell_root": str(shell), "inventory": str(inventory),
                         "inventory_sha256": _sha256(inventory)})
    return {"resources": str(runtime), "public_runtime_sha256": index_sha256, "packages": packages}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Stellt die festgelegten Eingaben für das Desktop-MSIX zusammen.")
    parser.add_argument("--output", type=Path, required=True, help="Neuer Ordner für die Eingaben")
    parser.add_argument("--shell-exe", type=Path, required=True, help="Windows-Shell, gebaut mit windows-integrated-runtime")
    parser.add_argument("--python-archive", type=Path, required=True, help="Eingebettetes Python aus desktop-msix-pins.v1.json")
    parser.add_argument("--gui-archive", type=Path, required=True, help="Release-Archiv aus architecture/gui-consumer.v1.json")
    parser.add_argument("--version", action="append", required=True, dest="versions", help="Paketversion, mehrfach möglich")
    parser.add_argument("--fixture-name", help="Nur für Testpakete: Paketname, der mit OPEN201. beginnt")
    parser.add_argument("--fixture-publisher", help="Nur für Testpakete: Herausgeber des Testzertifikats")
    args = parser.parse_args(argv)
    try:
        result = stage(args.output, shell_exe=args.shell_exe, python_archive=args.python_archive,
                       gui_archive=args.gui_archive, versions=args.versions, name=args.fixture_name,
                       publisher=args.fixture_publisher)
    except (DesktopRuntimeError, OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.SubprocessError, zipfile.BadZipFile) as error:
        print(f"Desktop-MSIX-Eingaben: {error}", file=sys.stderr)
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
