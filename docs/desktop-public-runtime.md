# Öffentliche Laufzeit für mile201 Desktop

Das Desktop-Backend unterstützt eine feste Paketkomposition aus dem öffentlichen
mile201-Host und dem gemeinsamen GUI-Release. Es startet `mile201 serve` über
die Prozessaufsicht des Installers. Die App erhält das Loopback-Readiness-Signal über stdout
und beendet ihre eigene Instanz beim Schließen der Desktop-Pipe.

## Paket vorbereiten

Der Ordner `ocean-runtime` enthält den mitgelieferten Windows-Interpreter
unter `python/python.exe`. In diesem Interpreter müssen die Python-Module des Installers
und die mile201-Laufzeitabhängigkeiten verfügbar sein. Paketlieferanten stellen
folgende Artefakte vor der Vorbereitung bereit.

| Fester Pfad | Inhalt |
|---|---|
| `composition/mile201.zip` | `git archive --format=zip <vollständiger Commit>` aus dem öffentlichen mile201-Repository mit erhaltenem ZIP-Kommentar |
| `composition/gui.zip` | Originales offizielles Release-Archiv der gemeinsamen GUI |
| `composition/roles.json` | Rollen der Module, geschrieben von `mile201 export-roles`. Das Paket enthält keine Modulquellen und kein Git |
| `composition/desktop-public-runtime.json` | Bindung der Archive an ihre Quellcommits und aller drei Dateien an ihre SHA-256-Werte |

Der öffentliche Index hat das Schema
`mile201.desktop-public-artifacts.v1` und die fünf Felder `host_commit`,
`host_archive_sha256`, `gui_commit`, `gui_archive_sha256` und
`role_library_sha256` zusätzlich zum Feld `schema`. Die Paketvorbereitung erwartet den SHA-256 des Index aus einem
separaten vertrauenswürdigen Build-Eingang.

```powershell
python -m tools.package_desktop_runtime --resources C:\build\ocean-runtime --public-runtime-sha256 $indexHash
```

In einer Windows-App mit Paketidentität bindet das Betriebssystem den festen
Ordner `ocean-runtime` an die installierte MSIX-Paketwurzel. Ein portabler
Start benötigt stattdessen den separaten Index-Pin.

```powershell
C:\build\ocean-runtime\python\python.exe -I -B C:\build\ocean-runtime\desktop_backend.py --resources C:\build\ocean-runtime --workspace C:\scratch\ocean-desktop --public-runtime-sha256 $indexHash
```

Das Backend prüft die Archive vollständig, bevor es den Workspace anlegt.
Bei jedem Start entstehen Host- und GUI-Dateien aus den geprüften Bytes in
einem neuen Laufzeitordner. Die Datenbank liegt dauerhaft im Workspace. Der
Workspace ist an den Paketindex gebunden. Ein portables Paket mit einem anderen
Index benötigt einen eigenen Workspace.

### Update der installierten App

Nach einem Update der Windows-App öffnet die neue Version den vorhandenen
Workspace. Die Version liest das Backend bei Windows aus, sie steht mit dem
Index in `mile201.desktop-artifacts.json`.

1. Die Laufzeit kopiert `state` in den Workspace-Ordner `state.old-…`. Reicht der
   Platz nicht, startet sie nicht und lässt die Daten, wie sie sind.
2. Der neue Host startet und stellt die Datenbank bei Bedarf um.
3. Sobald er antwortet, schreibt die Laufzeit die neue Version in die Kennung und
   löscht die Kopie. Erst danach wird die Oberfläche benutzbar.

Endet die App vor Schritt 3, gehören die Daten weiter zur alten Version. Der
nächste Start holt die Kopie zurück und beginnt von vorn. Eine ältere Version der
App öffnet die Daten einer neueren nicht.

## Unsigniertes MSIX bauen

`tools/desktop_msix_inputs.py` stellt alle Eingaben für den Paketbau zusammen:

```powershell
python -m tools.desktop_msix_inputs --output C:\build\in `
  --shell-exe C:\build\ellmos-system-gui-desktop.exe --python-archive C:\build\python.zip `
  --gui-archive C:\build\gui.zip --version 1.0.0.0
```

Der Aufruf benötigt Python 3.12 für Windows x64, Git und Zugriff auf GitHub und
PyPI. Er schreibt einen neuen Ordner und gibt die Pfade und Prüfsummen für den
nächsten Schritt als JSON aus. Die erlaubten Stände stehen im Repository:

| Datei | Inhalt |
|---|---|
| `packaging/windows-store/desktop-msix-pins.v1.json` | Eingebettetes Python, Commit des marker-Rezepts und Commit der Shell |
| `architecture/gui-consumer.v1.json` | Release-Archiv der Oberfläche |

Das marker-Rezept aus `201miles-bundles` legt die Commits von mile201 und allen
Modulen fest, dazu die Python-Pakete mit Prüfsummen. Der Aufruf baut die Module
aus diesen Commits und verwendet dafür nur Pakete, deren Prüfsumme stimmt. Reine
Bauwerkzeuge wie setuptools gelangen nicht ins Paket. Zum Schluss schreibt
mile201 die Rollen aus denselben Modulständen in `composition/roles.json`. Fehlt
einer Rolle ihr Text, bricht der Aufruf ab.

Der Microsoft Store verlangt eine Paketversion mit vier Zahlen. Die erste darf
nicht 0 sein, die letzte bleibt 0. Andere Versionen lehnt der Aufruf ab. Für
Testpakete setzen `--fixture-name` und `--fixture-publisher` eine eigene
Identität, die mit `OPEN201.` beginnt und `Fixture` enthält.

Der Paketbau selbst benötigt vier Eingaben:

- die gebaute Windows-Shell mit `AppxManifest.xml` und den dort genannten
  PNG-Dateien unter `Assets/`,
- den vorbereiteten Ordner `ocean-runtime` mit Interpreter, Abhängigkeiten und
  den Artefakten aus der Tabelle oben,
- ein Dateiinventar, dessen SHA-256 aus einem separaten vertrauenswürdigen
  Build-Eingang kommt,
- `MakeAppx.exe` aus dem Windows SDK.

Das Inventar hat das Schema `mile201.desktop-msix-inputs.v1` und die Felder
`architecture` (`x86`, `x64` oder `arm64`) und `files`. `files` ordnet jedem
Paketpfad seinen SHA-256 zu. Nur die dort genannten Dateien gelangen ins Paket.

```powershell
python -m tools.package_desktop_runtime `
  --resources C:\build\ocean-runtime --public-runtime-sha256 $indexHash `
  --msix-shell-root C:\build\shell --msix-inventory C:\build\msix-inputs.json `
  --msix-inventory-sha256 $inventoryHash --makeappx $makeAppxExe `
  --msix-output C:\build\mile201.msix
```

Der Build bricht ab, wenn eine Datei nicht zum Inventar passt, ein Modul unter
`site-packages/tools` aus einer anderen Version dieses Repositorys stammt, eine
EXE oder DLL eine andere Architektur hat oder der eingebettete Python-Suchpfad
aus dem Paket herausführt. Danach vergleicht er jede Datei im fertigen Paket
mit dem Inventar.

Ob die Shell mit dem Feature `windows-integrated-runtime` gebaut wurde, prüft
dieser Schritt nicht. Das Paket ist unsigniert und lässt sich so nicht
installieren. Signierung, Installation und Store-Einreichung sind eigene
Schritte.

## Anmeldung des App-Fensters

Setzt die Shell `MILE201_DESKTOP_SIGN_IN=1`, meldet die Laufzeit das App-Fenster
selbst als Gerät an. Beim ersten Start trägt sie es direkt in die eigene Datenbank
ein. Der Gerätezugang steht danach als `device_token` nur in der
Bereitschaftsmeldung, also auf der privaten Pipe zur App. Auf der Festplatte
merkt sich `state/desktop-device.json` nur die Kennung des Geräts. Jeder weitere
Start gibt demselben Gerät einen neuen Zugang, bevor der Host läuft. Ein früherer
Zugang ist damit wertlos, und private Chats bleiben erreichbar. Erst wenn das
Gerät abgemeldet oder widerrufen wurde, meldet der nächste Start ein neues an.
Scheitert die Anmeldung, startet die App trotzdem, und der Einmalcode unten
bleibt der Weg hinein. Ohne die Variable bleibt die Bereitschaftsmeldung
unverändert.

Die Laufzeit nimmt möglichst wieder den Port des letzten Starts. Sprache und
Darstellung merkt sich das Fenster je Adresse. Vor der Bereitschaftsmeldung prüft
die Laufzeit, dass an diesem Port der selbst gestartete Host lauscht. Antwortet
dort ein anderes Programm, bricht der Start ab, und das Fenster öffnet die Adresse
nicht. Der nächste Start nimmt dann einen freien Port.

## Einmalcode für ein Gerät

Solange die App läuft, kann sie über ihren privaten Steuerkanal das Zeichen `P`
senden. Die Laufzeit öffnet dann ein eigenes Konsolenfenster, höchstens eines
gleichzeitig. Nach der Antwort `ja` ruft es `mile201 devices pair` für die
Datenbank des laufenden Workspace auf und zeigt den Einmalcode. Der Code steht
nur in diesem Fenster, nicht im Steuerkanal und nicht in den Protokollen. Endet
die App, schließt sich auch das Fenster.
