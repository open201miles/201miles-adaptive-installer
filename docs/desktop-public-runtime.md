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
| `composition/desktop-public-runtime.json` | Bindung beider Archive an ihre Quellcommits und SHA-256-Werte |

Der öffentliche Index hat das Schema
`mile201.desktop-public-artifacts.v1` und die vier Felder `host_commit`,
`host_archive_sha256`, `gui_commit` und `gui_archive_sha256` zusätzlich zum
Feld `schema`. Die Paketvorbereitung erwartet den SHA-256 des Index aus einem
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
Workspace ist an den Paketindex gebunden. Ein anderer Index benötigt einen
eigenen Workspace, bis ein geprüfter öffentlicher Updatepfad vorliegt.

## Unsigniertes MSIX bauen

Der Build benötigt vier Eingaben:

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
