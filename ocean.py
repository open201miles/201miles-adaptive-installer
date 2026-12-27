#!/usr/bin/env python3
"""OCEAN Full Dev lifecycle entry point."""

from __future__ import annotations

import argparse
import contextlib
import getpass
import importlib.util
import json
import os
import re
import subprocess
import sys
import traceback
from datetime import datetime, timezone
from pathlib import Path

from tools.module_cli import CLI_SCHEMA, execute_module_command, execute_module_list
from tools.ocean_lifecycle import (
    DEFAULT_HEALTH_TIMEOUT,
    LifecycleError,
    _workspace_owned_path,
    UnsafeUpdateCheckout,
    down_for_workspace,
    pair_device_for_workspace,
    plan_from_paths,
    start_installed_runtime,
    status_for_workspace,
    up_from_paths,
    user_add_for_workspace,
    workspace_checkout_diagnostics,
)
from tools.ocean_inspect import (
    DEFAULT_PROVIDER_VERSION,
    InspectError,
    inspect_workspace,
    rejection_report,
)
from tools.ocean_pyenv import PyenvError, ensure_env
from tools.resolve_bundles import DEFAULT_COMPONENT_BINDINGS


DEFAULT_OCEAN_PORT = 8810
ROLE_MANIFEST_ENV = "UNIFIED_GUI_ROLE_MANIFESTS"


class _ModuleCommandArgumentParser(argparse.ArgumentParser):
    """Keep JSON-mode parser failures inside the module command contract."""

    def parse_known_args(self, args=None, namespace=None):
        self._module_args = list(args) if args is not None else list(sys.argv[1:])
        self._module_json_requested = "--json" in self._module_args
        return super().parse_known_args(args, namespace)

    def error(self, message: str) -> None:
        if not getattr(self, "_module_json_requested", False):
            super().error(message)
        args = getattr(self, "_module_args", [])
        module_id = args[0] if args and not args[0].startswith("-") else None
        action = self.prog.rsplit(" ", 1)[-1]
        report = {
            "schema": CLI_SCHEMA,
            "module": {"id": module_id},
            "pin": None,
            "source": None,
            "target": None,
            "action": action,
            "result": "failed",
            "receipt_path": None,
            "env_required": None,
            "env_hint": None,
            "changes": [],
            "foreign_content": False,
            "message": f"Argumente ungültig: {message}",
            "quarantine_path": None,
        }
        print(json.dumps(report, indent=2, ensure_ascii=False))
        self.exit(2)


def _module_path(value: str) -> Path:
    # Path("") would silently select the current working directory.
    if not value.strip():
        raise argparse.ArgumentTypeError("Pfad darf nicht leer sein.")
    return Path(value)


def _parse_expected_commit(value: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{40}", value):
        raise argparse.ArgumentTypeError("Commit muss aus 40 kleingeschriebenen Hexadezimalzeichen bestehen.")
    return value


def _configure_utf8_output() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if callable(reconfigure):
            reconfigure(encoding="utf-8", errors="replace")


class _TeeWriter:
    """Writes to both an original stream and a log file, tolerating either
    one being unusable. Exists for one reason: under the headless launcher
    that starts OCEAN at logon (pythonw.exe, no console -- see
    EllmosOceanFullUserStart), sys.stderr is a silent sink. Startup failures
    would otherwise vanish (T-20260902-313385481)."""

    def __init__(self, original, log_handle) -> None:
        self._original = original
        self._log = log_handle

    def write(self, data: str) -> int:
        for stream in (self._original, self._log):
            if stream is None:
                continue
            try:
                stream.write(data)
                stream.flush()
            except OSError:
                pass
        return len(data)

    def flush(self) -> None:
        for stream in (self._original, self._log):
            if stream is None:
                continue
            try:
                stream.flush()
            except OSError:
                pass


@contextlib.contextmanager
def _attach_stderr_log(workspace: Path):
    """Capture a headless CLI launch only while the lifecycle holds its lock."""
    log_handle = None
    try:
        try:
            path = _workspace_owned_path(workspace, workspace / "logs" / "runtime.log", "Startprotokoll")
            if path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
                raise OSError("unsafe log target")
            path.parent.mkdir(exist_ok=True)
            log_handle = path.open("a", encoding="utf-8", errors="replace")
            log_handle.write(f"\n=== ocean.py start stderr @ {datetime.now(timezone.utc).isoformat()} ===\n")
            log_handle.flush()
        except (OSError, RuntimeError):
            raise LifecycleError(
                "Das Startprotokoll logs/runtime.log ist nicht beschreibbar. Prüfe Pfad und Schreibrechte.",
                exit_code=4,
            ) from None

        with contextlib.redirect_stderr(_TeeWriter(sys.stderr, log_handle)):
            print("Module werden geprüft, dann startet mile201. Das kann eine Minute dauern.", file=sys.stderr)
            # main() and the default exception hook run after stderr is restored.
            try:
                yield
            except LifecycleError as exc:
                print(str(exc), file=_TeeWriter(None, log_handle))
                raise
            except Exception:
                traceback.print_exc(file=_TeeWriter(None, log_handle))
                raise
    finally:
        if log_handle is not None:
            with contextlib.suppress(OSError):
                log_handle.close()


def _add_composition_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--bundles-root", type=Path, required=True)
    parser.add_argument("--system-manifest", type=Path, required=True)
    parser.add_argument("--modules-catalog", type=Path, required=True)
    parser.add_argument("--skills-registry", type=Path, required=True)
    parser.add_argument(
        "--component-bindings",
        type=Path,
        help="exaktes mile201-Integrations-Overlay für deklarierte Komponenten; ohne Angabe wird keines benutzt",
    )
    parser.add_argument(
        "--source-pins",
        type=Path,
        required=True,
        help="selbst gehashter Quellenvertrag, für das öffentliche Rezept architecture/marker.source-pins.v1.json",
    )
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--gui-archive", type=Path, help="versioniertes gemeinsames GUI-Release")
    parser.add_argument("--gui-source-commit", help="vollständiger GUI-Quellencommit")
    parser.add_argument("--gui-archive-sha256", help="erwarteter SHA-256 des Release-Archivs")
    parser.add_argument("--json", action="store_true")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ocean",
        description="mile201 Full Dev planen, starten, prüfen und kontrolliert beenden.",
    )
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")
    plan = commands.add_parser("plan", help="Komposition und Laufzeit rein lesend prüfen")
    _add_composition_arguments(plan)
    up = commands.add_parser("up", help="mile201 in einer lokalen Sandbox installieren und starten")
    _add_composition_arguments(up)
    # choices bewusst identisch zu `start` (siehe unten): die Laufzeit bindet
    # ausschliesslich an Loopback (_assert_runtime_start_available). Ohne choices
    # nahm der Parser jeden Wert an und der Lauf starb erst tief im Lifecycle --
    # z.B. bei `--host claude-code`, das aus der Verwechslung mit dem
    # gleichnamigen, aber voellig anderen `--host` in tools/ocean_dev.py stammt
    # (dort: Skill-Host-Adapter, nicht Netzwerk-Bind). T-20260830-639732633.
    up.add_argument("--host", default="127.0.0.1", choices=["127.0.0.1", "localhost"])
    up.add_argument(
        "--port",
        type=int,
        default=DEFAULT_OCEAN_PORT,
        help=f"dedizierter mile201-Port (Standard: {DEFAULT_OCEAN_PORT}; getrennt von ellmos-core/TerminPilot)",
    )
    up.add_argument("--apply", action="store_true", help="Installation wirklich ausführen")
    up.add_argument(
        "--place-only", action="store_true",
        help="mit --apply die Module platzieren und prüfen, ohne die Laufzeit zu starten",
    )
    up.add_argument("--policy-registry", type=Path, help="explizite lokale Registry für den lesenden Moduladapter")
    up.add_argument(
        "--lock-cache", type=Path,
        help="absoluter Pfad zum kanonischen Host-Lock-Cache (nur mit gemeinsamem GUI-Release)",
    )
    up.add_argument(
        "--health-timeout",
        type=float,
        default=DEFAULT_HEALTH_TIMEOUT,
        help=(
            "Sekunden bis zum gruenen Health-Status, bevor die Laufzeit wieder "
            f"abgebaut wird (Standard: {DEFAULT_HEALTH_TIMEOUT:g}s; T-20260903-224229063: "
            "ein belasteter Host kann laenger brauchen, ohne dass der Start wirklich haengt)"
        ),
    )
    update = commands.add_parser(
        "update", help="vorhandene mile201-Installation auf ein anderes Rezept aktualisieren (Standard: nur anzeigen)",
    )
    _add_composition_arguments(update)
    update.add_argument("--skill-selection", choices=("pingpong", "none"),
                        help="Bestätige die angezeigte Änderung der PingPong-Rollenvorlage.")
    update.add_argument("--lock", type=Path, help="Lock-Datei des neuen Rezepts; Pflicht, wenn 'ocean env' benutzt wurde")
    update.add_argument("--lock-sha256", help="erwarteter SHA-256 der Lock-Datei")
    update.add_argument("--python", type=Path, help="Interpreter für die neue Umgebung (Standard: der bisherige)")
    update.add_argument("--wheelhouse", type=Path, help="Wheels nur aus diesem Ordner installieren, ohne Netzwerk")
    update.add_argument("--health-timeout", type=float, default=DEFAULT_HEALTH_TIMEOUT, help="siehe 'ocean up --health-timeout'")
    update.add_argument("--apply", action="store_true", help="laden, prüfen, Host kurz stoppen, austauschen und starten")
    module = commands.add_parser("module", help="Katalogmodule auflisten, installieren oder entfernen")
    module_actions = module.add_subparsers(
        dest="module_action", metavar="ACTION", required=True, parser_class=_ModuleCommandArgumentParser,
    )
    for action_name, action_help in (
        ("install", "gepinnte Katalog-ID vorschauen oder installieren"),
        ("remove", "Receipt-eigenes Modul vorschauen oder entfernen"),
        ("list", "Installationsstatus der Katalogmodule anzeigen"),
    ):
        module_action = module_actions.add_parser(action_name, help=action_help)
        if action_name != "list":
            module_action.add_argument("catalog_id", help="exakte ID aus dem Modulkatalog")
        module_action.add_argument("--bundles-root", type=_module_path, required=True)
        module_action.add_argument("--system-manifest", type=_module_path, required=True)
        module_action.add_argument("--modules-catalog", type=_module_path, required=True)
        module_action.add_argument(
            "--component-bindings", type=_module_path, required=True,
            help="geprüftes mile201-Integrations-Overlay",
        )
        module_action.add_argument(
            "--source-pins", type=_module_path, required=True,
            help="gehashter Vertrag der Rezept- und Registry-Quellen",
        )
        module_action.add_argument(
            "--skills-registry", type=_module_path, required=True,
            help="Skills Registry zur vollständigen Source-Pin-Prüfung",
        )
        module_action.add_argument("--workspace", type=_module_path, required=True)
        if action_name != "list":
            module_action.add_argument(
                "--expect-commit", type=_parse_expected_commit, metavar="COMMIT",
                help="Vorgang nur mit diesem Commit ausführen (40 kleingeschriebene Hexadezimalzeichen)",
            )
            module_action.add_argument("--apply", action="store_true", help="Änderung wirklich anwenden")
        json_help = "stabile JSON-Liste ausgeben" if action_name == "list" else "stabile JSON-Quittung ausgeben"
        module_action.add_argument("--json", action="store_true", help=json_help)
    start = commands.add_parser(
        "start",
        help="installierten mile201-Stand oder eine deklarierte Modulrolle starten",
        epilog="Beim Start einer installierten Laufzeit gilt Exit-Code 4, wenn die Workspace-Sperre "
        "belegt ist oder das Startprotokoll logs/runtime.log nicht geschrieben werden kann.",
    )
    start.add_argument("role", nargs="?", help="optionale Rollen-ID für das Konsolenstartfenster")
    start.add_argument("--workspace", type=Path)
    start.add_argument("--host", choices=["127.0.0.1", "localhost"])
    start.add_argument("--port", type=int, help="optional neuer Port; sonst wird der installierte Port verwendet")
    start.add_argument(
        "--health-timeout",
        type=float,
        default=DEFAULT_HEALTH_TIMEOUT,
        help="siehe 'ocean up --health-timeout'",
    )
    start.add_argument("--json", action="store_true")
    start.add_argument("--chat-model", help="lokales Modell für den Chat der Oberfläche; bleibt im Workspace gespeichert")
    start.add_argument("--chat-base-url",
                       help="lokaler Modelldienst mit OpenAI-kompatibler /v1-Schnittstelle (Standard: Ollama)")
    start.add_argument("--manifest", action="append", default=[], help="roles[]-Modulmanifest; wiederholbar")
    start.add_argument("--provider", help="Anbieter für den Rollenstart")
    start.add_argument("--model", default="", help="optionales Modell nur für diesen Rollenstart")
    start.add_argument("--effort", default="", help="optionaler Effort nur für diesen Rollenstart")
    start.add_argument("--request", default="", help="optionaler Nutzerauftrag statt Manifest-Default")
    start.add_argument("--cwd", type=Path, help="Arbeitsverzeichnis der Rolle")
    start.add_argument("--name", default="", help="Name des Rollenprozesses")
    start.add_argument("--dry-run", action="store_true", help="Rollenstart nur anzeigen")
    status = commands.add_parser("status", help="Installations- und Laufzeitstatus live prüfen")
    status.add_argument("--workspace", type=Path, required=True)
    status.add_argument("--json", action="store_true")
    inspect = commands.add_parser(
        "inspect",
        help="installierte Komponenten mit nativer System-Explorer-Evidenz rein lesend prüfen",
    )
    inspect.add_argument("--workspace", type=Path, required=True)
    inspect.add_argument("--resolution", type=Path, required=True)
    inspect.add_argument(
        "--receipt",
        action="append",
        default=[],
        type=Path,
        help="signierter Actual-Self-Beleg; wiederholbar",
    )
    inspect.add_argument("--trust-store", type=Path, required=True)
    inspect.add_argument("--trust-store-sha256", required=True)
    inspect.add_argument("--expected-instance-id", required=True)
    inspect.add_argument("--expected-host-id", required=True)
    inspect.add_argument(
        "--root-only-resolution",
        action="store_true",
        help=(
            "Subsysteme ausdrücklich aus dem nativen Resolution-Import auslassen; "
            "ohne diese Option werden Resolutionen mit Subsystemen abgewiesen"
        ),
    )
    inspect.add_argument(
        "--evaluated-at",
        help="ISO-8601-Zeitpunkt mit Zeitzone; Standard ist die aktuelle UTC-Zeit",
    )
    inspect.add_argument(
        "--expected-provider-version",
        default=DEFAULT_PROVIDER_VERSION,
        help=f"erwartete System-Explorer-Version (Standard: {DEFAULT_PROVIDER_VERSION})",
    )
    inspect.add_argument(
        "--component-bindings",
        type=Path,
        default=DEFAULT_COMPONENT_BINDINGS,
        help="exaktes mile201-Integrations-Overlay für den installierten Provider",
    )
    inspect.add_argument("--json", action="store_true")
    gui = commands.add_parser("gui", help="gepinntes System-GUI-Kit prüfen oder lokal bereitstellen")
    gui.add_argument("--archive", type=Path, help="lokales, gepinntes System-GUI-Release-ZIP")
    gui.add_argument("--dist-root", type=Path, help="vorhandener lokaler dist-Baum für Installationsprüfung")
    gui.add_argument("--receipt", type=Path, help="zugehöriger Installationsbeleg")
    gui.add_argument("--brand-config", type=Path, help="validierte Verbraucherbeschriftung")
    gui.add_argument("--workspace", type=Path, help="optionales mile201-Workspace für dünne Leseadapter (PB-11)")
    gui.add_argument("--universal-fallback", action="store_true", help="Fallback auf ellmos-universal-gui aktivieren (GUX-002)")
    gui.add_argument("--host", choices=["127.0.0.1", "localhost"], default="127.0.0.1")
    gui.add_argument("--port", type=int, default=8811)
    gui.add_argument("--serve", action="store_true", help="nur nach explizitem Aufruf lokal binden")
    gui.add_argument("--json", action="store_true")
    env = commands.add_parser(
        "env",
        help="Python-Umgebung des Workspace aus einem gehashten Lock anlegen (Standard: nur anzeigen) oder prüfen",
    )
    env.add_argument("--workspace", type=Path, required=True)
    env.add_argument("--lock", type=Path, required=True, help="Lock-Datei: 'name==version --hash=sha256:<hex>' je Paket")
    env.add_argument("--lock-sha256", required=True, help="erwarteter SHA-256 der Lock-Datei")
    env.add_argument("--python", type=Path, help="Interpreter für die neue Umgebung (Standard: dieser Interpreter)")
    env.add_argument("--wheelhouse", type=Path, help="Wheels nur aus diesem Ordner installieren, ohne Netzwerk")
    env_mode = env.add_mutually_exclusive_group()
    env_mode.add_argument("--apply", action="store_true", help="Umgebung wirklich anlegen (lädt Pakete nach)")
    env_mode.add_argument("--verify", action="store_true", help="vorhandene Umgebung gegen den Lock prüfen")
    env.add_argument("--json", action="store_true")
    down = commands.add_parser("down", help="Nur die zugehörige mile201-Laufzeit kontrolliert beenden")
    down.add_argument("--workspace", type=Path, required=True)
    down.add_argument("--json", action="store_true")
    pair = commands.add_parser("pair", help="Einmalcode anzeigen, um einen Browser bei mile201 anzumelden")
    pair.add_argument("--workspace", type=Path, required=True)
    user = commands.add_parser("user", help="Benutzer der aktiven mile201-Laufzeit verwalten")
    user_add = user.add_subparsers(dest="user_command", metavar="COMMAND").add_parser(
        "add", help="Benutzer mit verdeckter Passworteingabe anlegen"
    )
    user_add.add_argument("--workspace", type=Path, required=True)
    user_add.add_argument("--username", required=True)
    user_add.add_argument("--email", required=True)
    user_add.add_argument("--role", choices=["admin", "user"], default="admin")
    user_add.add_argument(
        "--password-stdin",
        action="store_true",
        help="Passwort aus der Standardeingabe lesen (für lokale Automatisierung)",
    )
    user_add.add_argument("--json", action="store_true")
    task_cmd = commands.add_parser(
        "task",
        help="Einheitliches Task-Lifecycle-Werkzeug über den Taskkern taskplan (list|take|renew|submit|return|block|reclaim)",
    )
    task_cmd.add_argument("task_args", nargs=argparse.REMAINDER, help="Argumente für taskplan task")
    stack_cmd = commands.add_parser(
        "stack-status",
        help="Status aller 11 kanonischen mile201-Module im Plattformkern anzeigen",
    )
    stack_cmd.add_argument("--json", action="store_true")

    # =========================================================================
    # OCEAN CLI Console Subcommands (Dual API + CLI Contract)
    # =========================================================================

    def _add_common_api_args(p: argparse.ArgumentParser) -> None:
        p.add_argument("--url", help="Basis-URL der Laufzeit-API (Standard: automatische Erkennung)")
        p.add_argument("--token", help="Auth-Token / Geräteschlüssel für die Laufzeit-API")
        p.add_argument("--workspace", type=Path, help="Arbeitsverzeichnis für automatische Runtime-Auflösung")

    # 1. ocean chat / ocean console
    for chat_alias, chat_help in (
        ("chat", "Interaktive Terminal-Konsole oder Single-Shot-Chat mit einem Agenten"),
        ("console", "Alias für 'ocean chat'"),
    ):
        chat_parser = commands.add_parser(chat_alias, help=chat_help)
        chat_parser.add_argument("--agent", default="buddha_chat", help="Agenten- oder Hintergrundworker-ID (Standard: buddha_chat)")
        chat_parser.add_argument("--session", help="Session-Snapshot-ID zum Laden oder Forken")
        chat_parser.add_argument("--once", help="Single-Shot-Prompt ohne interaktive Konsole")
        chat_parser.add_argument("--tools", action="store_true", help="Werkzeugaufrufe anzeigen")
        chat_parser.add_argument("--stream", action="store_true", help="Token-/Event-Streaming aktivieren")
        chat_parser.add_argument("--json", action="store_true", help="JSON-Ausgabe")
        _add_common_api_args(chat_parser)

    # 2. ocean agents
    agents_parser = commands.add_parser("agents", help="Agenten und Hintergrundworker steuern")
    agents_sub = agents_parser.add_subparsers(dest="agents_subcommand", metavar="ACTION")

    ag_list = agents_sub.add_parser("list", help="Agenten und Hintergrundworker auflisten")
    ag_list.add_argument("--status", choices=["ready", "running", "paused", "error"], help="Filter nach Statusgruppe")
    ag_list.add_argument("--json", action="store_true")
    _add_common_api_args(ag_list)

    ag_show = agents_sub.add_parser("show", help="Detailstatus eines Agenten oder Workers")
    ag_show.add_argument("agent_id", help="Agenten- oder Worker-ID")
    ag_show.add_argument("--json", action="store_true")
    _add_common_api_args(ag_show)

    for action_name, action_help in (
        ("start", "Agenten oder Worker starten"),
        ("resume", "Agenten oder Worker fortsetzen"),
        ("pause", "Agenten oder Worker pausieren"),
        ("stop", "Agenten oder Worker stoppen"),
    ):
        ag_act = agents_sub.add_parser(action_name, help=action_help)
        ag_act.add_argument("agent_id", help="Agenten- oder Worker-ID")
        ag_act.add_argument("--json", action="store_true")
        _add_common_api_args(ag_act)

    # 3. ocean sessions
    sessions_parser = commands.add_parser("sessions", help="Session-Snapshots und Transkripte einsehen und übergeben")
    sessions_sub = sessions_parser.add_subparsers(dest="sessions_subcommand", metavar="ACTION")

    sess_list = sessions_sub.add_parser("list", help="Session-Snapshots auflisten")
    sess_list.add_argument("--agent", help="Filter nach Agenten- oder Worker-ID")
    sess_list.add_argument("--source", choices=["user", "buddha", "worker", "system"], help="Filter nach Quelle")
    sess_list.add_argument("--problems", action="store_true", help="Nur problematische Sessions anzeigen")
    sess_list.add_argument("--limit", type=int, default=25, help="Maximale Anzahl (Standard: 25)")
    sess_list.add_argument("--json", action="store_true")
    _add_common_api_args(sess_list)

    sess_show = sessions_sub.add_parser("show", help="Session-Transkript ausgeben")
    sess_show.add_argument("snapshot_id", help="Snapshot-ID")
    sess_show.add_argument("--tools", action="store_true", help="Werkzeugaufrufe mit ausgeben")
    sess_show.add_argument("--json", action="store_true")
    _add_common_api_args(sess_show)

    sess_res = sessions_sub.add_parser("resume", help="Session an Hintergrundworker übergeben")
    sess_res.add_argument("snapshot_id", help="Snapshot-ID")
    sess_res.add_argument("--worker", required=True, help="Worker-ID für die Fortsetzung")
    sess_res.add_argument("--prompt", help="Zusätzlicher Hinweis für den Worker")
    sess_res.add_argument("--json", action="store_true")
    _add_common_api_args(sess_res)

    # 4. ocean tasks (Dual Runtime API Tasks)
    tasks_parser = commands.add_parser("tasks", help="Tasks über die Runtime-API verwalten und zuweisen")
    tasks_sub = tasks_parser.add_subparsers(dest="tasks_subcommand", metavar="ACTION")

    t_list = tasks_sub.add_parser("list", help="Tasks auflisten")
    t_list.add_argument("--status", help="Status-Filter")
    t_list.add_argument("--assigned", help="Filter nach zugewiesenem Agenten")
    t_list.add_argument("--limit", type=int, default=50, help="Maximale Anzahl")
    t_list.add_argument("--json", action="store_true")
    _add_common_api_args(t_list)

    t_show = tasks_sub.add_parser("show", help="Task-Details anzeigen")
    t_show.add_argument("task_id", help="Task-ID")
    t_show.add_argument("--history", action="store_true", help="Historie mit anzeigen")
    t_show.add_argument("--json", action="store_true")
    _add_common_api_args(t_show)

    t_assign = tasks_sub.add_parser("assign", help="Task einem Agenten zuweisen")
    t_assign.add_argument("task_id", help="Task-ID")
    t_assign.add_argument("--agent", required=True, help="Agenten- oder Worker-ID")
    t_assign.add_argument("--json", action="store_true")
    _add_common_api_args(t_assign)

    t_returns = tasks_sub.add_parser("returns", help="Task-Rückgaben anzeigen")
    t_returns.add_argument("--hours", type=int, default=24, help="Zeitfenster in Stunden (Standard: 24)")
    t_returns.add_argument("--worker", help="Filter nach Worker-ID")
    t_returns.add_argument("--json", action="store_true")
    _add_common_api_args(t_returns)

    # 5. ocean authority (Cognitive Authority & Folgeschritt-Regel Checker)
    auth_parser = commands.add_parser(
        "authority",
        help="Autoritätsprüfung (Folgeschritt-Regel / 3-Stufen-Tunneling) und Feedback auswerten",
    )
    auth_sub = auth_parser.add_subparsers(dest="authority_subcommand", metavar="ACTION")

    auth_check = auth_sub.add_parser(
        "check",
        help="Prüft ob eine Aktion durch Auftrag, Zitat oder Hard-Gate gedeckt ist",
    )
    auth_check.add_argument(
        "--action-class",
        required=True,
        help=(
            "Aktionsklasse (z. B. internal_delivery, branch_commit, public_branch_push, "
            "public_tag_push, wip_remote_push, data_file_stage, destructive_delete)"
        ),
    )
    auth_check.add_argument("--irreversible", action="store_true", help="Aktion als nicht umkehrbar markieren")
    auth_check.add_argument("--target-locked", action="store_true", help="Ziel trägt aktiven Lock")
    auth_check.add_argument("--authority-ref", help="Autoritäts-/Ticket-/Entscheidungsreferenz")
    auth_check.add_argument("--goal-id", help="Aktive Goal- oder Plan-ID")
    auth_check.add_argument("--goal-quote", help="Wörtliches Ziel-Zitat mit Datum")
    auth_check.add_argument(
        "--follows-from-goal",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Ob der Schritt zwingend aus dem Ziel folgt",
    )
    auth_check.add_argument(
        "--new-tradeoff",
        action=argparse.BooleanOptionalAction,
        default=None,
        help="Ob der Schritt eine neue Abwägung mitbringt",
    )
    auth_check.add_argument("--strict-followup", action="store_true", help="Explizite Folgeschritt-Prüfung erzwingen")
    auth_check.add_argument("--source-id", help="Quell-ID für Tier-2-Zitatprüfung")
    auth_check.add_argument("--quote", help="Wörtliches Zitat für Tier-2-Prüfung")
    auth_check.add_argument("--source-text-file", type=Path, help="Pfad zur Quelldatei für Tier-2-Zitatprüfung")
    auth_check.add_argument("--decision-id", help="Entscheidungs-ID für Tier-2-Prüfung")
    auth_check.add_argument("--has-hard-gate", action="store_true", help="Bestätigtes Tier-3-Hard-Gate liegt vor")
    auth_check.add_argument("--json", action="store_true", help="JSON-Ausgabe")

    auth_fb = auth_sub.add_parser(
        "feedback",
        help="Nachbetrachtung einer Rückfrage oder Aktion klassifizieren (error_authority_desert / error_overreach)",
    )
    auth_fb.add_argument("--action-class", required=True, help="Aktionsklasse")
    auth_fb.add_argument("--prompted-user", action="store_true", help="Nutzer wurde gefragt")
    auth_fb.add_argument("--intent-in-context", action="store_true", help="Absicht stand bereits im Kontext")
    auth_fb.add_argument("--exceeded-intent", action="store_true", help="Aktion ging über Absicht hinaus")
    auth_fb.add_argument("--json", action="store_true", help="JSON-Ausgabe")

    return parser


def _role_console_command(args: argparse.Namespace) -> list[str]:
    command = [sys.executable, "-m", "unified_gui.console", "start", args.role]
    for manifest in args.manifest:
        command.extend(["--manifest", str(Path(manifest).expanduser().resolve())])
    for flag, value in (
        ("--provider", args.provider),
        ("--model", args.model),
        ("--effort", args.effort),
        ("--request", args.request),
        ("--cwd", args.cwd),
        ("--name", args.name),
    ):
        if value:
            command.extend([flag, str(value)])
    if args.dry_run:
        command.append("--dry-run")
    return command


def _module_available(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except (ImportError, ModuleNotFoundError, ValueError):
        return False


def _fallback_role_command(args: argparse.Namespace) -> tuple[list[str], list[str]]:
    """Enger Notweg ohne unified-gui; liest nur denselben roles[]-Datensatz."""
    raw_manifests = list(args.manifest)
    if not raw_manifests:
        raw_manifests = [
            value for value in os.environ.get(ROLE_MANIFEST_ENV, "").split(os.pathsep)
            if value
        ]
    matches: list[tuple[str, dict, Path]] = []
    wanted = str(args.role).strip().lower()
    for raw_path in raw_manifests:
        path = Path(raw_path).expanduser().resolve()
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError(f"Rollenmanifest nicht lesbar: {path}: {exc}") from exc
        module_id = str(payload.get("id") or "").strip()
        for role in payload.get("roles", []):
            if not isinstance(role, dict):
                continue
            role_id = str(role.get("id") or "").strip().lower()
            label = str(role.get("label") or "").strip().lower()
            key = f"{module_id}:{role_id}".lower()
            if wanted in {role_id, label, key}:
                matches.append((module_id, role, path))
    if len(matches) != 1:
        detail = "nicht gefunden" if not matches else "mehrdeutig; modul:rolle verwenden"
        raise ValueError(f"Rolle {args.role!r} {detail}")
    module_id, role, manifest = matches[0]
    prompt = (manifest.parent / str(role.get("prompt") or "")).resolve()
    if not prompt.is_file():
        raise ValueError(f"Prompt-Datei nicht gefunden: {prompt}")
    request = str(args.request or role.get("request") or "").strip()
    providers = [str(value).strip().lower() for value in role.get("providers", [])]
    provider = str(args.provider or (providers[0] if providers else "")).strip().lower()
    if not provider or provider not in providers:
        raise ValueError(f"Provider {provider!r} ist für {module_id}:{role.get('id')} nicht erlaubt")
    cwd = Path(args.cwd).expanduser().resolve() if args.cwd else Path.cwd().resolve()
    notices = ["[FALLBACK] unified-gui-Konsole fehlt; verwende den nächsten Startweg."]

    if _module_available("taskplan"):
        command = [
            sys.executable, "-m", "taskplan", "launch",
            "--label", f"{module_id}:{role.get('id')}",
            "--prompt-file", str(prompt),
            "--request", request,
            "--provider", provider,
        ]
    elif _module_available("coma.session"):
        notices.append("[FALLBACK] task-master fehlt; verwende COMA direkt.")
        command = [
            sys.executable, "-m", "coma", "session",
            "--provider", provider,
            "--prompt-file", str(prompt),
            "--request", request,
            "--cwd", str(cwd),
        ]
    else:
        notices.extend((
            "[FALLBACK] task-master fehlt; COMA wird geprüft.",
            "[FALLBACK] COMA fehlt; verwende den modul-eigenen Starter.",
        ))
        starter = (manifest.parent / str(role.get("starter") or "")).resolve()
        if not starter.is_file():
            raise ValueError("Kein Startweg und kein vorhandener modul-eigener Starter")
        command = [str(starter)]
    if command[0] == sys.executable:
        if args.model and "--model" not in command:
            command.extend(["--model", args.model])
        if args.effort and "--effort" not in command:
            command.extend(["--effort", args.effort])
        if args.dry_run and "coma" in command:
            command.append("--dry-run")
    return command, notices


def _start_role(args: argparse.Namespace, *, run=None) -> int:
    runner = subprocess.run if run is None else run
    if _module_available("unified_gui.console"):
        command = _role_console_command(args)
        notices: list[str] = []
    else:
        command, notices = _fallback_role_command(args)
    for notice in notices:
        print(notice)
    if args.dry_run and command[0] != sys.executable:
        print(subprocess.list2cmdline(command))
        return 0
    env = None
    if args.dry_run and command[1:4] == ["-m", "taskplan", "launch"]:
        env = dict(os.environ, TASKPLAN_STARTER_DRY_RUN="1")
    completed = runner(
        command,
        cwd=str(args.cwd.resolve()) if args.cwd else None,
        env=env,
        check=False,
    )
    return int(completed.returncode)


def _print_started(report: dict, args: argparse.Namespace) -> None:
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
        return
    print(report["runtime"]["url"])
    if report["runtime"]["id"] == "mile201" and sys.stderr is not None:
        # print(file=None) would append the pairing hint to the URL on stdout.
        print(f'Neuen Browser anmelden: ocean pair --workspace "{args.workspace}"', file=sys.stderr)


def main(argv: list[str] | None = None) -> int:
    _configure_utf8_output()
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "workspace", None) is not None and args.command != "module":
        # The supervisor runs in another folder. Links stay unresolved, the checks below look for them.
        # Not for module: abspath folds ".." before links are resolved, and module_cli resolves the
        # original path strictly itself.
        args.workspace = Path(os.path.abspath(args.workspace))
    if args.command is None:
        parser.print_help()
        return 0
    if args.command == "plan":
        try:
            report = plan_from_paths(
                bundles_root=args.bundles_root,
                system_manifest=args.system_manifest,
                modules_catalog=args.modules_catalog,
                skills_registry=args.skills_registry,
                workspace=args.workspace,
                component_bindings=args.component_bindings,
                source_pins=args.source_pins,
                gui_archive=args.gui_archive, gui_source_commit=args.gui_source_commit,
                gui_archive_sha256=args.gui_archive_sha256,
            )
        except LifecycleError as exc:
            print(str(exc), file=sys.stderr)
            return exc.exit_code
        if args.json:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        else:
            missing = set(report["readiness"]["required_components_missing"])
            planned = {
                item["ref"] for item in report["transaction"].get("fetch") or [] if item.get("action") == "planned"
            }
            print(f"mile201-Plan: Runtime {report['runtime']['id']} ist verfügbar.")
            print(f"Pflichtkomponenten, die 'ocean up --apply' herunterlädt: {len(missing & planned)}")
            if missing - planned:
                print(f"Fehlende Pflichtkomponenten: {', '.join(sorted(missing - planned))}")
            for diagnostic in workspace_checkout_diagnostics(report["transaction"]):
                print(diagnostic)
        return 0
    if args.command == "up":
        if not args.apply:
            print("'ocean up' benötigt --apply; für den rein lesenden Vorlauf nutze 'ocean plan'.", file=sys.stderr)
            return 3
        print("Module werden geladen und geprüft. Das dauert beim ersten Mal mehrere Minuten.", file=sys.stderr)
        try:
            report = up_from_paths(
                bundles_root=args.bundles_root,
                system_manifest=args.system_manifest,
                modules_catalog=args.modules_catalog,
                skills_registry=args.skills_registry,
                workspace=args.workspace,
                component_bindings=args.component_bindings,
                source_pins=args.source_pins,
                host=args.host,
                port=args.port,
                health_timeout=args.health_timeout,
                gui_archive=args.gui_archive, gui_source_commit=args.gui_source_commit,
                gui_archive_sha256=args.gui_archive_sha256, policy_registry=args.policy_registry,
                lock_cache=args.lock_cache, place_only=args.place_only,
            )
        except LifecycleError as exc:
            print(str(exc), file=sys.stderr)
            return exc.exit_code
        if args.place_only and not args.json:
            print("Module platziert und geprüft. Laufzeit noch nicht gestartet.")
            if report["runtime"]["id"] == "mile201":
                print("Richte bei Bedarf die Python-Umgebung mit 'ocean env' ein.")
            print(f'Start mit ocean start --workspace "{args.workspace}"')
        else:
            _print_started(report, args)
        return 0
    if args.command == "update":
        from tools.mile201_update import OptionalModuleLoss, update_from_paths

        try:
            report = update_from_paths(**{
                name: value for name, value in vars(args).items() if name not in {"command", "json"}
            })
        except LifecycleError as exc:
            if args.json and isinstance(exc, (OptionalModuleLoss, UnsafeUpdateCheckout)):
                print(json.dumps(exc.report, indent=2, ensure_ascii=False))
            print(str(exc), file=sys.stderr)
            return exc.exit_code
        if args.json:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        elif report["status"] == "planned":
            if change := report.get("skill_change"):
                print(f"skill:pingpong {change['previous']} → {change['next']} "
                      f"(bestätigen mit --skill-selection {change['confirm']})")
            print(f"Update geplant, geänderte Module: {', '.join(report['changed']) or 'keine'}. Zum Ausführen: --apply.")
        elif report["status"] == "updated":
            print(f"mile201 ist aktualisiert und läuft: {report['runtime']['url']}")
        if report["status"] == "rolled-back":
            print(f"Update fehlgeschlagen: {report['update_error']}", file=sys.stderr)
            print(f"Der bisherige Stand läuft wieder: {report['runtime']['url']}", file=sys.stderr)
            return 4
        return 0
    if args.command == "module":
        if args.module_action == "list":
            report, exit_code = execute_module_list(args)
            if args.json:
                print(json.dumps(report, indent=2, ensure_ascii=False))
            elif exit_code:
                print(report["message"], file=sys.stderr)
            else:
                print(f"Katalogmodule im Workspace {report['workspace']}")
                if "blocked" in report:
                    print(f"Modulaktionen gesperrt: {report['blocked']['message']}")
                labels = {
                    "absent": "fehlt", "installed": "installiert", "unmanaged": "nicht verwaltet",
                    "modified": "Prüfung fehlgeschlagen", "pending": "Entfernung offen",
                    "blocked": "gesperrt",
                }
                for module in report["modules"]:
                    name = f" ({module['name']})" if "name" in module else ""
                    print(f"{module['id']}{name} — {labels[module['state']]} — {module['target']}")
            return exit_code
        report, exit_code = execute_module_command(args)
        if args.json:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        else:
            print(f"ocean module {args.module_action}: {report['module']['id']} — {report['result']}")
            if report.get("message"):
                print(report["message"])
            if report.get("env_required"):
                print("Python-Pakete fehlen oder sind nicht belegt; nächster Schritt: ocean env --apply")
        return exit_code
    if args.command == "env":
        if args.apply:
            print("Python-Pakete werden geladen und geprüft. Das kann einige Minuten dauern.", file=sys.stderr)
        try:
            report = ensure_env(
                args.workspace, args.lock, args.lock_sha256, python=args.python,
                wheelhouse=args.wheelhouse, apply=args.apply, verify=args.verify,
            )
        except PyenvError as exc:
            print(str(exc), file=sys.stderr)
            return exc.exit_code
        if args.json:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        else:
            print(f"mile201-Python-Umgebung {report['status']}: {report['environment']} "
                  f"({report['packages']} Pakete, Python {report['python_version']})")
            if report["status"] == "dry-run":
                print(f"Quelle: {report['source']}. Zum Anlegen: --apply.")
        return 0
    if args.command == "status":
        try:
            report = status_for_workspace(args.workspace)
        except LifecycleError as exc:
            print(str(exc), file=sys.stderr)
            return exc.exit_code
        print(json.dumps(report, indent=2, ensure_ascii=False) if args.json else f"mile201: {report['runtime']['control']} ({report['runtime']['health']})")
        return 0 if report["runtime"]["control"] == "running" and report["runtime"]["health"] == "ok" else 1
    if args.command == "inspect":
        try:
            report = inspect_workspace(
                workspace=args.workspace,
                resolution=args.resolution,
                receipts=args.receipt,
                trust_store=args.trust_store,
                trust_store_sha256=args.trust_store_sha256,
                expected_instance_id=args.expected_instance_id,
                expected_host_id=args.expected_host_id,
                root_only_resolution=args.root_only_resolution,
                evaluated_at=args.evaluated_at,
                expected_provider_version=args.expected_provider_version,
                component_bindings=args.component_bindings,
            )
        except InspectError as exc:
            if args.json:
                print(
                    json.dumps(
                        rejection_report(exc, args.evaluated_at),
                        indent=2,
                        ensure_ascii=False,
                    ),
                    file=sys.stderr,
                )
            else:
                print(f"[ABGEWIESEN] {exc}", file=sys.stderr)
            return exc.exit_code
        if args.json:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        else:
            summary = report["coverage"]["desired_summary"]
            projection = report["resolution_projection"]
            print(
                "mile201-Inspektion gültig: "
                f"{summary['functions']} Soll-Funktionen, "
                f"{summary['hard_gaps']} Pflichtlücken; "
                f"Prüfbereich {projection['projection_scope']}, "
                f"{projection['subsystems_omitted']} ausgelassene Subsysteme."
            )
        return 1 if report["status"] == "valid-with-required-gaps" else 0
    if args.command == "start":
        if args.role:
            try:
                return _start_role(args)
            except ValueError as exc:
                print(f"[FEHLER] {exc}", file=sys.stderr)
                return 2
        if args.workspace is None:
            print("[FEHLER] 'ocean start' ohne Rolle benötigt --workspace.", file=sys.stderr)
            return 2
        try:
            report = start_installed_runtime(
                args.workspace,
                startup_log=_attach_stderr_log(args.workspace),
                host=args.host,
                port=args.port,
                health_timeout=args.health_timeout,
                chat_model=args.chat_model,
                chat_base_url=args.chat_base_url,
            )
        except LifecycleError as exc:
            if sys.stderr is not None:  # pythonw.exe must not send diagnostics to JSON stdout.
                print(str(exc), file=sys.stderr)
            return exc.exit_code
        _print_started(report, args)
        return 0
    if args.command == "gui":
        from tools.gui_consumer import DEFAULT_PIN, InspectionError
        from tools.gui_server import OceanGuiApp, resolve_ocean_gui_app

        pin_path = DEFAULT_PIN
        try:
            if args.archive is None or getattr(args, "universal_fallback", False):
                app = resolve_ocean_gui_app(
                    args.archive, pin_path=pin_path, brand_path=args.brand_config,
                    dist_root=args.dist_root, receipt_path=args.receipt,
                    fallback_to_universal=True, workspace=getattr(args, "workspace", None),
                )
            else:
                app = OceanGuiApp(
                    args.archive, pin_path=pin_path, brand_path=args.brand_config,
                    dist_root=args.dist_root, receipt_path=args.receipt,
                    workspace=getattr(args, "workspace", None),
                )
        except (InspectionError, OSError, ValueError, json.JSONDecodeError) as exc:
            reason = exc.reason if isinstance(exc, InspectionError) else "gui_config_unavailable"
            print(json.dumps({"status": "unavailable", "reason_code": reason}, ensure_ascii=False), file=sys.stderr)
            return exc.exit_code if isinstance(exc, InspectionError) else 3
        report = app._capabilities()
        if not args.serve:
            print(json.dumps(report, ensure_ascii=False, indent=2) if args.json else
                  f"GUI-Kit geprüft; Installation: {report['kit']['reason_code']}; API-Adapter fehlen.")
            return 0
        if args.port < 1 or args.port > 65535:
            print("Ungültiger GUI-Port.", file=sys.stderr)
            return 2
        try:
            import uvicorn
        except ImportError:
            print("GUI-Serve benötigt das optionale Paket uvicorn; kein Paket wird automatisch installiert.", file=sys.stderr)
            return 3
        uvicorn.run(app, host=args.host, port=args.port, reload=False, workers=1, lifespan="off")
        return 0
    if args.command == "down":
        try:
            report = down_for_workspace(args.workspace)
        except LifecycleError as exc:
            print(str(exc), file=sys.stderr)
            return exc.exit_code
        print(json.dumps(report, indent=2, ensure_ascii=False) if args.json else "mile201 wurde beendet.")
        return 0
    if args.command == "pair":
        try:
            page = pair_device_for_workspace(args.workspace)
        except LifecycleError as exc:
            print(str(exc), file=sys.stderr)
            return exc.exit_code
        print(f"Diese Seite im Browser öffnen und dort den Code eingeben: {page}")
        return 0
    if args.command == "user" and args.user_command == "add":
        if args.password_stdin:
            password = sys.stdin.readline().rstrip("\r\n")
        else:
            password = getpass.getpass("Passwort: ")
            if password != getpass.getpass("Passwort wiederholen: "):
                print("Die Passwörter stimmen nicht überein.", file=sys.stderr)
                return 2
        try:
            report = user_add_for_workspace(
                args.workspace,
                username=args.username,
                email=args.email,
                role=args.role,
                password=password,
            )
        except LifecycleError as exc:
            print(str(exc), file=sys.stderr)
            return exc.exit_code
        print(
            json.dumps(report, indent=2, ensure_ascii=False)
            if args.json
            else f"Benutzer '{report['username']}' wurde angelegt."
        )
        return 0
    if args.command == "task":
        task_args = list(args.task_args or [])
        if task_args and task_args[0] == "--":
            task_args = task_args[1:]
        if _module_available("taskplan"):
            completed = subprocess.run(
                [sys.executable, "-m", "taskplan", "task", *task_args],
                check=False,
            )
            return int(completed.returncode)
        task_master_repo = Path(__file__).resolve().parent.parent / "task-master"
        if (task_master_repo / "taskplan" / "__main__.py").is_file():
            env = dict(os.environ)
            existing_pp = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = f"{task_master_repo}{os.pathsep}{existing_pp}" if existing_pp else str(task_master_repo)
            completed = subprocess.run(
                [sys.executable, "-m", "taskplan", "task", *task_args],
                env=env,
                check=False,
            )
            return int(completed.returncode)
        print("[FEHLER] Taskkern 'taskplan' (task-master) ist nicht verfügbar.", file=sys.stderr)
        return 3
    if args.command == "stack-status":
        from tools.ocean_stack_bridge import ocean_stack_status

        report = ocean_stack_status()
        if args.json:
            print(json.dumps(report, indent=2, ensure_ascii=False))
        else:
            print(f"mile201 Stack-Bindungen: {report['bound_count']}/{report['total_modules']} Module aktiv.")
        return 0 if report["bound_count"] == report["total_modules"] else 1
    if args.command in ("chat", "console"):
        from tools.ocean_api_client import OceanApiClient
        from tools.ocean_console import handle_chat

        client = OceanApiClient(
            base_url=getattr(args, "url", None),
            token=getattr(args, "token", None),
            workspace=getattr(args, "workspace", None),
        )
        return handle_chat(client, args)
    if args.command == "agents":
        from tools.ocean_api_client import OceanApiClient
        from tools.ocean_console import handle_agents

        client = OceanApiClient(
            base_url=getattr(args, "url", None),
            token=getattr(args, "token", None),
            workspace=getattr(args, "workspace", None),
        )
        return handle_agents(client, args)
    if args.command == "sessions":
        from tools.ocean_api_client import OceanApiClient
        from tools.ocean_console import handle_sessions

        client = OceanApiClient(
            base_url=getattr(args, "url", None),
            token=getattr(args, "token", None),
            workspace=getattr(args, "workspace", None),
        )
        return handle_sessions(client, args)
    if args.command == "tasks":
        from tools.ocean_api_client import OceanApiClient
        from tools.ocean_console import handle_tasks

        client = OceanApiClient(
            base_url=getattr(args, "url", None),
            token=getattr(args, "token", None),
            workspace=getattr(args, "workspace", None),
        )
        return handle_tasks(client, args)
    if args.command == "authority":
        from tools.escalation_ladder import (
            evaluate_cognitive_action_authority,
            record_post_action_authority_feedback,
        )

        if args.authority_subcommand == "check":
            quote_evidence = None
            source_texts = None
            if args.source_id and args.quote:
                quote_evidence = {
                    "source_id": args.source_id,
                    "quote": args.quote,
                    "decision_id": args.decision_id,
                }
                if args.source_text_file is not None:
                    try:
                        text = args.source_text_file.read_text(encoding="utf-8")
                    except (OSError, UnicodeDecodeError) as exc:
                        print(f"[FEHLER] Quelldatei nicht lesbar: {args.source_text_file}: {exc}", file=sys.stderr)
                        return 2
                    source_texts = {args.source_id: text}
            report = evaluate_cognitive_action_authority(
                action_class=args.action_class,
                reversible=not args.irreversible,
                target_locked=args.target_locked,
                authority_ref=args.authority_ref,
                active_goal_or_plan_id=args.goal_id,
                quote_evidence=quote_evidence,
                source_texts=source_texts,
                has_hard_gate=args.has_hard_gate,
                follows_from_goal=args.follows_from_goal,
                introduces_new_tradeoff=args.new_tradeoff,
                goal_quote=args.goal_quote,
                strict_followup=args.strict_followup,
            )
            if args.json:
                print(json.dumps(report, indent=2, ensure_ascii=False))
            else:
                print(f"mile201-Authority: {report['decision']} ({report['tier']}: {report['reason_code']})")
            return 0 if report["allowed"] else 2
        if args.authority_subcommand == "feedback":
            report = record_post_action_authority_feedback(
                action_class=args.action_class,
                prompted_user=args.prompted_user,
                user_intent_was_already_in_context=args.intent_in_context,
                action_exceeded_intent=args.exceeded_intent,
            )
            if args.json:
                print(json.dumps(report, indent=2, ensure_ascii=False))
            else:
                print(f"mile201-Authority-Feedback: {report['classification']} ({report['lesson']})")
            return 0
        print("Verwendung: ocean authority {check|feedback} ...", file=sys.stderr)
        return 2
    print(f"Der Befehl '{args.command}' wird in diesem Build noch nicht ausgeführt.", file=sys.stderr)
    return 3


if __name__ == "__main__":
    raise SystemExit(main())
