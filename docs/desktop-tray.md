# Optional mile201 tray

The tray runs in your local desktop session. The service never starts it automatically.
Choose the profile during source installation. The Windows Store package has its own lifecycle.

## Select the desktop profile

Use the [quickstart](../README.md) with the exact bundles commit specified by the installer.
Check for `marker/system.desktop.v1.json` in that checkout. Older recipes without this file
provide the server only. Use this file as the system manifest for both `plan` and
`up --apply --place-only`. The usual `marker/system.v1.json` omits the tray.

For `env --apply` and `env --verify`, use Python 3.12 and the matching file from `marker/`.
Read its expected digest from `inputs_sha256` in the pinned `marker/source-provenance.json`.
Supply the selected lock and digest to `update` together with the desktop system manifest
when updating the workspace. A change back to the server profile removes the tray from the composition.

| Platform | Desktop lock |
|---|---|
| Windows x64 | `python-desktop-windows-x64.txt` |
| macOS arm64 | `python-desktop-macos-arm64.txt` |
| Linux x64 | `python-desktop-linux-x64.txt` |

An optional source may be unavailable during placement. If the tray check reports a missing source,
inspect the receipt and repeat the update when the provider is available. The tray uses its own
OS keyring and shares one menu with Talk. On Linux, check the desktop's tray and secret-service support.

## Operator steps

Start the local mile201 workspace with the installer. In a separate desktop terminal, from the
installer checkout, check the workspace first. Substitute its absolute path.

```sh
python -m tools.desktop_tray --workspace /path/to/workspace
python -m tools.desktop_tray --workspace /path/to/workspace --start
```

The first command verifies the installation, provider checkout, desktop session, Python imports,
supervisor and service. It prints the local address without opening the tray. Enter that exact
address in the desktop connection window. The second command runs in the foreground. The tray
uses its own device pairing. On Windows follow the device prompt. On other platforms pair the
tray first using its documented `--mile201-origin` and `--pair-device` options. Never pass a code
or token on the command line.

Use **Beenden** in the tray to leave the service running. When the installer stops the service or
changes its instance, the launcher closes only its own tray process. Run the check and start again
after an update. A previous tray running independently stays under its original owner's control.

## Recipe contract

- Include the optional `module:ellmos-tray` with both catalog and placement ID `ellmos-tray`.
  Pin the reviewed commit from `https://github.com/open201miles/201miles-tray` with its
  `ellmos-module.v2.json` manifest and required capability `system-tray`. Record the provider
  verification in the normal installation transaction.
- Supply a receipted workspace Python environment with Python 3.11 or newer, pystray, Pillow
  and the tray's device extra (keyring and its platform dependencies). Include Tk on Windows
  for the device window. Only enable this on desktop systems.
- Run the local mile201 service on IPv4 loopback. The tray receives its verified main URL,
  with the legacy worker disabled. No additional backend is started.

# Optionales mile201-Tray

Das Tray läuft in der lokalen Desktop-Sitzung. Der Server startet es nicht automatisch. Die Anleitung
beschreibt die Quellinstallation. Das Store-Paket hat einen eigenen Installationsweg.

Verwende den in der [Kurzanleitung](../README_de.md) festgelegten Bundle-Stand. Wähle bei `plan` und
`up --apply --place-only` als Systemdatei `marker/system.desktop.v1.json`. In älteren Rezepten ohne
diese Datei steht nur das Serverprofil zur Verfügung. Beim Serverprofil `marker/system.v1.json` bleibt das Tray außen vor.

Für `env --apply` und `env --verify` brauchst du Python 3.12 und die Datei aus der Tabelle oben.
Die erwartete SHA-256-Prüfsumme steht im Feld `inputs_sha256` der festgelegten Datei
`marker/source-provenance.json`. Verwende bei `update` ebenfalls das Desktop-Profil und die passende Paketliste
mit Prüfwert. Ein Wechsel zum Serverprofil entfernt das Tray aus der Komposition.
Prüfe bei einer fehlenden optionalen Quelle den Installationsbeleg und wiederhole das Update,
sobald die Quelle wieder verfügbar ist. Das Tray und Talk teilen sich ein Menü.
Unter Linux müssen der Desktop und der lokale Schlüsselbund den Betrieb unterstützen.

Starte zuerst den lokalen Dienst über den Installer. Führe die beiden Befehle oben in einem
zweiten Terminal im Installer-Ordner aus. Ersetze den Beispielpfad durch den absoluten Pfad
des Arbeitsbereichs. Der erste Aufruf prüft die Voraussetzungen und zeigt die Adresse an.
Gib genau diese Adresse im Verbindungsfenster der Desktop-App ein. Der zweite Aufruf startet
das Tray im Vordergrund. Unter Windows führt die Geräteanmeldung durch die Kopplung.
Auf anderen Plattformen koppelst du das Tray vorher mit `--mile201-origin` und `--pair-device`.
Gib keine Zugangsdaten als Befehlsargumente ein.

Mit **Beenden** schließt du das Tray. Der Dienst läuft weiter. Bei Dienstende oder Wechsel
der Instanz schließt der Starter nur seinen eigenen Tray-Prozess. Wiederhole die Prüfung und
den Start nach einem Update.
