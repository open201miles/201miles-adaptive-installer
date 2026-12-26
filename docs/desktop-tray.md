# Optional mile201 tray

The tray runs in a user's local desktop session. Server startup does not start it. The launcher
is for source installations whose recipe explicitly supplies this optional component.
The current marker recipe does not include it. Adding this launcher alone does not install a tray.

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

Das Tray läuft in der lokalen Desktop-Sitzung. Der Server startet es nicht automatisch. Das
aktuelle Marker-Rezept enthält das optionale Modul noch nicht. Der Aufruf setzt das oben
beschriebene Modul im Installationsbeleg und die zugehörige Python-Umgebung voraus.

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
