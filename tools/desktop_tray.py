"""Attach the optional desktop tray to an already running local mile201 workspace."""

from __future__ import annotations

import argparse
import http.client
import json
import os
import re
import subprocess
import sys
from pathlib import Path

from tools.fetch_place import FetchError, verify_bound_provider
from tools.install_binding import runtime_binding_matches
from tools.module_binding import bound_module_dir
from tools.ocean_lifecycle import INSTALL_STATE, RUNTIME_SPEC, RUNTIME_STATE
from tools.ocean_pyenv import workspace_python
from tools.runtime_supervisor import CHILD_ENV_PASSTHROUGH

TRAY = "ellmos-tray"
REPOSITORY = "https://github.com/open201miles/201miles-tray"
PROFILE = ("HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "DISPLAY", "WAYLAND_DISPLAY",
           "XDG_RUNTIME_DIR", "XDG_CONFIG_HOME", "XDG_DATA_HOME", "DBUS_SESSION_BUS_ADDRESS", "XAUTHORITY")
ENTRY = (
    "import runpy,sys; sys.path.insert(0,sys.argv.pop(1)); "
    "runpy.run_module('ellmos_tray',run_name='__main__',alter_sys=True)"
)


class TrayUnavailable(RuntimeError):
    pass


def _desktop() -> bool:
    if os.environ.get("SSH_CONNECTION"):
        return False
    if sys.platform == "win32":
        return os.environ.get("SESSIONNAME", "").lower() not in ("", "services")
    if sys.platform == "darwin":
        return os.stat("/dev/console").st_uid == os.getuid()
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def _source(workspace: Path, install: dict) -> Path:
    components = install["plan"]["transaction"]["components"]
    matches = [item for item in components if item["ref"] == f"module:{TRAY}"]
    if len(matches) != 1 or matches[0]["status"] != "resolved":
        raise TrayUnavailable("Optionales Tray fehlt oder ist nicht eindeutig aufgelöst.")
    component = matches[0]
    root = bound_module_dir(component, TRAY, workspace / "modules")
    binding = component["detail"]["binding"]
    if (component.get("requirement") != "optional"
            or binding.get("catalog_id") != TRAY or binding.get("placement_id") != TRAY
            or binding.get("provider_manifest") != "ellmos-module.v2.json"
            or binding.get("repository") not in (REPOSITORY, REPOSITORY + ".git")
            or "system-tray" not in binding.get("required_provides", [])
            or binding.get("provider_verified") is not True
            or verify_bound_provider(root, binding) != binding.get("verification")):
        raise TrayUnavailable("Das Tray ist nicht an die verifizierte Quelle gebunden.")
    entry = root / "src" / "ellmos_tray" / "__main__.py"
    if entry.resolve(strict=True) != entry or not entry.is_file():
        raise TrayUnavailable("Ungültiger Tray-Einstieg.")
    return root / "src"


def _local_json(port: int, path: str, headers: dict) -> dict:
    # Never send the supervisor token through a proxy or follow a redirect.
    if type(port) is not int or not 1 <= port <= 65535:
        raise TrayUnavailable("Ungültiger Port.")
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        connection.request("GET", path, headers=headers)
        response = connection.getresponse()
        if response.status != 200:
            raise TrayUnavailable("Lokaler Dienst nicht erreichbar.")
        return json.loads(response.read(65536))
    finally:
        connection.close()


def _running(workspace: Path, state: dict) -> bool:
    if json.loads((workspace / RUNTIME_STATE).read_bytes()) != state:
        return False
    control = state["control"]
    if control["host"] != "127.0.0.1" or not control["token"]:
        return False
    report = _local_json(control["port"], "/status", {"Authorization": f"Bearer {control['token']}"})
    return (report["status"] == "running" and report["child_pid"] == state["child_pid"]
            and report["returncode"] is None)


def attach(workspace: Path, *, start: bool) -> int:
    workspace = workspace.resolve(strict=True)
    raw = (workspace / INSTALL_STATE).read_bytes()
    install = json.loads(raw)
    state = json.loads((workspace / RUNTIME_STATE).read_bytes())
    spec = json.loads((workspace / RUNTIME_SPEC).read_bytes())
    origin = state["runtime_url"]
    match = re.fullmatch(r"http://127\.0\.0\.1:([1-9][0-9]{0,4})", origin)
    if (not match or int(match[1]) > 65535 or spec.get("bind") != {"host": "127.0.0.1", "port": int(match[1])}
            or spec.get("schema") != "ellmos.open-ocean-runtime-spec.v1"
            or state["health_url"] != origin + "/health" or state["status"] != "running"
            or state["runtime_id"] != "mile201" or install["plan"]["runtime"]["id"] != "mile201"
            or not runtime_binding_matches(install, raw, state, workspace)
            or any(spec.get(key) != state[key] for key in
                   ("runtime_id", "runtime_url", "instance_id", "health_url", "install_binding"))):
        raise TrayUnavailable("Keine gebundene lokale mile201-Instanz.")
    source = _source(workspace, install)
    python = workspace_python(workspace)
    if python is None:
        raise TrayUnavailable("Geprüfte Python-Umgebung fehlt.")
    if not _desktop():
        raise TrayUnavailable("Lokale Desktop-Sitzung erforderlich.")
    env = {key: os.environ[key] for key in (*CHILD_ENV_PASSTHROUGH, *PROFILE) if key in os.environ}
    options = dict(cwd=workspace, env=env, stdin=subprocess.DEVNULL)
    subprocess.run([str(python), "-I", "-B", "-X", "utf8", "-c", "import pystray,PIL.Image,keyring"],
                   check=True, timeout=15, **options)
    health = _local_json(int(match[1]), "/health", {})
    if health.get("service") != "mile201" or health.get("status") != "ok" or not _running(workspace, state):
        raise TrayUnavailable("Der laufende Dienst wurde nicht bestätigt.")
    print(f"mile201 · {origin}", flush=True)
    if not start:
        return 0
    command = [str(python), "-I", "-B", "-X", "utf8", "-c", ENTRY, str(source), "--brand", "mile201",
               "--mile201-origin", origin, "--idle-worker", "off"]
    child = subprocess.Popen(command, **options)
    try:
        while child.poll() is None:
            try:
                return child.wait(timeout=1)
            except subprocess.TimeoutExpired:
                if not _running(workspace, state):
                    return 0
        return child.returncode
    finally:
        if child.poll() is None:
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--start", action="store_true", help="Tray nach erfolgreicher Prüfung starten")
    args = parser.parse_args()
    try:
        return attach(args.workspace, start=args.start)
    except KeyboardInterrupt:
        return 130
    except TrayUnavailable as exc:
        print(str(exc), file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError,
            FetchError, http.client.HTTPException, subprocess.SubprocessError):
        print("Tray nicht verfügbar. Prüfe Desktop, Installation, Python-Umgebung und laufenden Dienst.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
