# Windows-Paketquellen vor dem Bau prüfen

[English](desktop-msix-sources.md) · [Paketeingaben](desktop-public-runtime.md)

Führe diese Offline-Prüfung im geprüften Installer-Klon vor Cargo und `tools.desktop_msix_inputs` aus. Verwende Python 3.12, Git und vertrauenswürdige lokale Klone mit HTTPS-Ursprung auf GitHub. Der Bundles-Klon muss beide Rezeptstände enthalten. Der GUI-Klon muss beide GUI-Stände enthalten und auf dem festgelegten Shell-Commit stehen. Verwende einen frischen Arbeitsbaum ohne Änderungen, ignorierte Build-Ausgaben oder weitere Dateien und das tatsächliche GUI-Release-ZIP.

```powershell
$inputs = @("--gui", "C:\review\shell", "--bundles", "C:\review\bundles",
            "--gui-archive", "C:\review\gui.zip")
python -m tools.desktop_msix_sources @inputs --inspect
if ($LASTEXITCODE -ne 3) { throw "Quellprüfung fehlgeschlagen" }
```

Die Sichtprüfung liefert JSON mit `matches_review=false` und endet mit Code 3. Halte an und prüfe diese Angaben unabhängig.

- `packaging/windows-store/desktop-msix-pins.v1.json` bestimmt die Windows-Shell, das eingebettete Python und das MSIX-Rezept. Vergleiche Commit, Tauri-Quellbaum, Cargo-Feature und Version mit dem vorgesehenen Windows-Bau. Prüfe bei `shell_matches_gui_tree=false` die nativen Änderungen gegenüber der Webversion.
- Prüfe `selection` für `msix_recipe` und `marker`. `system_sha256` bindet die Git-Datei `marker/system.v1.json`, `bundle_hash` den kanonischen Inhalt von `manifests/bundles/marker/bundle.v1.json`. Aktuelle Rezepte wählen ausdrücklich `server` als Profil und Standard. `legacy` bezeichnet frühere Rezepte ohne Profilwahl mit unverändertem `full`-Profil. Lass den Prüfwert nach Einführung der Profilauswahl neu bestätigen.
- Vergleiche `excluded` und `modules`. Tray, Agents Heart, Clutch und der eigenständige PingPong-Skill dürfen nicht in die Serverauswahl gelangen. Unabhängig davon kann Task-Master seine eigene PingPong-Vorlage liefern. Die Prüfung kontrolliert auch die Bindungen ausgeschlossener Module. Nur die ausgewählten Module gelangen in Download, Wheel-Bau und Rollenexport. Die GUI wird separat geprüft.
- Das MSIX-Rezept liefert Host, Modulbindungen und Python-Abhängigkeiten. Seine interne GUI-Angabe dient bei diesem Bau zur Information. Vergleiche `different_modules` mit dem regulären Rezept aus `architecture/marker.source-pins.v1.json`. Prüfe für jedes abweichende Modul das tatsächliche Repository und den Commit, besonders bei mile201.
- `architecture/gui-consumer.v1.json` bestimmt die verpackte GUI. Vergleiche Version, Commit und Prüfsummen von ZIP und Distributionsmanifest mit der vorgesehenen Veröffentlichung und beiden Rezeptangaben. Das Werkzeug prüft die ZIP-Inhalte im Speicher. Verschiedene Quellstände benötigen eine ausdrückliche Prüfung. Widersprüche zum selben GUI-Commit oder ZIP führen zum Abbruch.

Halte den geprüften Wert `sha256` getrennt mit Installer-Stand, Begründung der Unterschiede und Prüferentscheidung fest. Die Prüfsumme umfasst das sortierte, kompakte JSON von `sources`. Übernimm den Wert niemals automatisch aus dem Prüfbericht. Übergib den unabhängig bestätigten Wert über `REVIEWED_MSIX_SHA256` und prüfe die unveränderten Eingaben direkt vor dem Bau erneut.

```powershell
if ($env:REVIEWED_MSIX_SHA256 -notmatch '^[a-f0-9]{64}$') { throw "Freigabe fehlt" }
python -m tools.desktop_msix_sources @inputs --expected-sha256 $env:REVIEWED_MSIX_SHA256
if ($LASTEXITCODE -ne 0) { throw "Quellen weichen von der Freigabe ab" }
```

Nur Code 0 bestätigt die geprüfte Kombination. Bei Abweichungen oder fehlenden Eingaben ist der Bau abzubrechen. Die manuelle Prüfung lässt CI und Pins unverändert. Sie erfasst Git-Objekte und GUI-Archiv. Das externe Skills-Verzeichnis, Modul-Checkouts, Python-Archiv, kompilierte EXE, Paketidentität, Signatur, Installation, Updates und WACK benötigen eigene Prüfungen. Prüfe den Hash der gebauten Shell im Inventar. Halte die geprüften Eingaben bis zur Zusammenstellung isoliert.
