# 201miles-adaptive-installer — CLI-Referenz (`ocean.py`, automatisch generiert, #2556)

- **Hauptbefehle:** `20`
- **Unterbefehle:** `19`
- **Manifest-SHA256:** `ec66048a33f5a8a6658f1a1da422b8ba22d89586fbcb6eb559b13dedc8225b33`

| Befehl | Aufruf | Beschreibung | Optionen |
|---|---|---|---|
| `agents` | `ocean agents` | Agenten und Hintergrundworker steuern | — |
| `authority` | `ocean authority` | Autoritätsprüfung (Folgeschritt-Regel / 3-Stufen-Tunneling) und Feedback auswerten | — |
| `chat` | `ocean chat` | Interaktive Terminal-Konsole oder Single-Shot-Chat mit einem Agenten | `--agent`, `--session`, `--once`, `--tools`, `--stream`, `--json`, `--url`, `--token`, `--workspace` |
| `console` | `ocean console` | Alias für 'ocean chat' | `--agent`, `--session`, `--once`, `--tools`, `--stream`, `--json`, `--url`, `--token`, `--workspace` |
| `down` | `ocean down` | Nur die zugehörige mile201-Laufzeit kontrolliert beenden | `--workspace`, `--json` |
| `env` | `ocean env` | Python-Umgebung des Workspace aus einem gehashten Lock anlegen (Standard: nur anzeigen) oder prüfen | `--workspace`, `--lock`, `--lock-sha256`, `--python`, `--wheelhouse`, `--apply`, `--verify`, `--json` |
| `gui` | `ocean gui` | gepinntes System-GUI-Kit prüfen oder lokal bereitstellen | `--archive`, `--dist-root`, `--receipt`, `--brand-config`, `--workspace`, `--universal-fallback`, `--host`, `--port`, `--serve`, `--json` |
| `inspect` | `ocean inspect` | installierte Komponenten mit nativer System-Explorer-Evidenz rein lesend prüfen | `--workspace`, `--resolution`, `--receipt`, `--trust-store`, `--trust-store-sha256`, `--expected-instance-id`, `--expected-host-id`, `--root-only-resolution`, `--evaluated-at`, `--expected-provider-version`, `--component-bindings`, `--json` |
| `module` | `ocean module` | Katalogmodule auflisten, installieren oder entfernen | — |
| `pair` | `ocean pair` | Einmalcode anzeigen, um einen Browser bei mile201 anzumelden | `--workspace` |
| `plan` | `ocean plan` | Komposition und Laufzeit rein lesend prüfen | `--bundles-root`, `--system-manifest`, `--modules-catalog`, `--skills-registry`, `--component-bindings`, `--source-pins`, `--workspace`, `--gui-archive`, `--gui-source-commit`, `--gui-archive-sha256`, `--json` |
| `sessions` | `ocean sessions` | Session-Snapshots und Transkripte einsehen und übergeben | — |
| `stack-status` | `ocean stack-status` | Status aller 11 kanonischen mile201-Module im Plattformkern anzeigen | `--json` |
| `start` | `ocean start` | installierten mile201-Stand oder eine deklarierte Modulrolle starten | `--workspace`, `--host`, `--port`, `--health-timeout`, `--json`, `--chat-model`, `--chat-base-url`, `--manifest`, `--provider`, `--model`, `--effort`, `--request`, `--cwd`, `--name`, `--dry-run` |
| `status` | `ocean status` | Installations- und Laufzeitstatus live prüfen | `--workspace`, `--json` |
| `task` | `ocean task` | Einheitliches Task-Lifecycle-Werkzeug über den Taskkern taskplan (list\|take\|renew\|submit\|return\|block\|reclaim) | — |
| `tasks` | `ocean tasks` | Tasks über die Runtime-API verwalten und zuweisen | — |
| `up` | `ocean up` | mile201 in einer lokalen Sandbox installieren und starten | `--bundles-root`, `--system-manifest`, `--modules-catalog`, `--skills-registry`, `--component-bindings`, `--source-pins`, `--workspace`, `--gui-archive`, `--gui-source-commit`, `--gui-archive-sha256`, `--json`, `--host`, `--port`, `--apply`, `--place-only`, `--policy-registry`, `--lock-cache`, `--health-timeout` |
| `update` | `ocean update` | vorhandene mile201-Installation auf ein anderes Rezept aktualisieren (Standard: nur anzeigen) | `--bundles-root`, `--system-manifest`, `--modules-catalog`, `--skills-registry`, `--component-bindings`, `--source-pins`, `--workspace`, `--gui-archive`, `--gui-source-commit`, `--gui-archive-sha256`, `--json`, `--skill-selection`, `--lock`, `--lock-sha256`, `--python`, `--wheelhouse`, `--health-timeout`, `--apply` |
| `user` | `ocean user` | Benutzer der aktiven mile201-Laufzeit verwalten | — |

## Unterbefehle

| Aufruf | Beschreibung | Positionsargumente | Pflichtoptionen | Weitere Optionen |
|---|---|---|---|---|
| `ocean agents list` | Agenten und Hintergrundworker auflisten | — | — | `--status`, `--json`, `--url`, `--token`, `--workspace` |
| `ocean agents pause` | Agenten oder Worker pausieren | `agent_id` | — | `--json`, `--url`, `--token`, `--workspace` |
| `ocean agents resume` | Agenten oder Worker fortsetzen | `agent_id` | — | `--json`, `--url`, `--token`, `--workspace` |
| `ocean agents show` | Detailstatus eines Agenten oder Workers | `agent_id` | — | `--json`, `--url`, `--token`, `--workspace` |
| `ocean agents start` | Agenten oder Worker starten | `agent_id` | — | `--json`, `--url`, `--token`, `--workspace` |
| `ocean agents stop` | Agenten oder Worker stoppen | `agent_id` | — | `--json`, `--url`, `--token`, `--workspace` |
| `ocean authority check` | Prüft ob eine Aktion durch Auftrag, Zitat oder Hard-Gate gedeckt ist | — | `--action-class` | `--irreversible`, `--target-locked`, `--authority-ref`, `--goal-id`, `--goal-quote`, `--follows-from-goal/--no-follows-from-goal`, `--new-tradeoff/--no-new-tradeoff`, `--strict-followup`, `--source-id`, `--quote`, `--source-text-file`, `--decision-id`, `--has-hard-gate`, `--json` |
| `ocean authority feedback` | Nachbetrachtung einer Rückfrage oder Aktion klassifizieren (error_authority_desert / error_overreach) | — | `--action-class` | `--prompted-user`, `--intent-in-context`, `--exceeded-intent`, `--json` |
| `ocean module install` | gepinnte Katalog-ID vorschauen oder installieren | `catalog_id` | `--bundles-root`, `--system-manifest`, `--modules-catalog`, `--component-bindings`, `--source-pins`, `--skills-registry`, `--workspace` | `--expect-commit`, `--apply`, `--json` |
| `ocean module list` | Installationsstatus der Katalogmodule anzeigen | — | `--bundles-root`, `--system-manifest`, `--modules-catalog`, `--component-bindings`, `--source-pins`, `--skills-registry`, `--workspace` | `--json` |
| `ocean module remove` | Receipt-eigenes Modul vorschauen oder entfernen | `catalog_id` | `--bundles-root`, `--system-manifest`, `--modules-catalog`, `--component-bindings`, `--source-pins`, `--skills-registry`, `--workspace` | `--expect-commit`, `--apply`, `--json` |
| `ocean sessions list` | Session-Snapshots auflisten | — | — | `--agent`, `--source`, `--problems`, `--limit`, `--json`, `--url`, `--token`, `--workspace` |
| `ocean sessions resume` | Session an Hintergrundworker übergeben | `snapshot_id` | `--worker` | `--prompt`, `--json`, `--url`, `--token`, `--workspace` |
| `ocean sessions show` | Session-Transkript ausgeben | `snapshot_id` | — | `--tools`, `--json`, `--url`, `--token`, `--workspace` |
| `ocean tasks assign` | Task einem Agenten zuweisen | `task_id` | `--agent` | `--json`, `--url`, `--token`, `--workspace` |
| `ocean tasks list` | Tasks auflisten | — | — | `--status`, `--assigned`, `--limit`, `--json`, `--url`, `--token`, `--workspace` |
| `ocean tasks returns` | Task-Rückgaben anzeigen | — | — | `--hours`, `--worker`, `--json`, `--url`, `--token`, `--workspace` |
| `ocean tasks show` | Task-Details anzeigen | `task_id` | — | `--history`, `--json`, `--url`, `--token`, `--workspace` |
| `ocean user add` | Benutzer mit verdeckter Passworteingabe anlegen | — | `--workspace`, `--username`, `--email` | `--role`, `--password-stdin`, `--json` |
