# mile201 als Verbraucher der System GUI

Der Pin in `architecture/gui-consumer.v1.json` bindet den gemeinsamen Stand 0.2.46 an einen Quellcommit und den SHA-256 des ZIP-Archivs. `python ocean.py gui --archive <release.zip> --json` prüft das ZIP, dessen `dist-manifest.json`, alle Dist-Dateien und die Lizenz rein lesend. Der Befehl installiert nichts. Ein falscher Hash oder ein unsicherer ZIP-Pfad wird abgewiesen.

`python ocean.py gui --archive <release.zip> --serve` stellt das geprüfte Kit ausschließlich auf 127.0.0.1 bereit (Standardport 8811). Für diesen ausdrücklichen lokalen Start ist das optionale Paket `uvicorn` erforderlich; es wird nicht automatisch installiert. Statische Antworten kommen nur aus Dateien, die das geprüfte Dist-Manifest nennt. Jede Datei wird beim Abruf erneut gegen ihren Hash geprüft. Das Backend liefert `/api/gui/brand`, `/api/gui/backend-origin` und `/api/gui/capabilities`. Die Marke ist mile201; ein Backend ohne gebundenen mile201-Adapter bleibt `mode=unknown`. Ungebundene Fach-APIs antworten mit 503 und `ocean_api_adapter_unbound`; es gibt weder eine mile200-Datenbank noch erfundene mile201-Daten.

Ein Archiv belegt keine Installation. `--dist-root` zusammen mit `--receipt` ermöglicht einen rein lesenden Abgleich eines vorhandenen Installationsbelegs (`ellmos.open-ocean.gui-install-receipt.v1`) und aller lokalen Dist-Dateien mit dem geprüften Archiv. Ohne beide Angaben ist `kit.installed=false`; mit abweichenden Hashes ebenso. Dieser Patch erzeugt keinen Installationsbeleg und führt keinen Installationsschritt aus. Ein späterer Installer muss den Beleg nach einer autorisierten, atomaren Installation schreiben. Der Beleg enthält `schema`, `kit_id`, `version`, `source_commit`, `archive_sha256`, `manifest_sha256` und `file_count`.

Die Fähigkeitenantwort hat `schema_version=1`, `kit`, `brand`, `modules` und `observed_at`. Für das statische Kit ist nur `ellmos-system-gui` als geprüfte Oberfläche eingetragen. Eine mile201-Fachfunktion erscheint erst nach einer registrierten Route und einer tatsächlichen Providerprobe. Fehlende Adapter bleiben `unavailable`; eine aufgelöste Bundle-Referenz oder ein Dateiname gelten nicht als laufende Funktion.

Offene Integration: Geräteauthentisierung und Berechtigung der Fach-APIs, genaue mile201-Modulrouten, Laufzeitproben pro Modul, Installationsschritt mit CapabilityGrant und ApprovalReceipt. Bis dahin dient der Serve-Befehl der lokalen Ansicht und einem nachprüfbaren Integrationspunkt, nicht einer vollständigen mile201-Oberfläche.

## Gemeinsame Installer- und Laufzeitintegration

Der Pin ist auf das tatsächliche veröffentlichte GUI-Artefakt 0.2.46 (`587e29666bfaa34b3315e01b5ede7a831cb4bff3`) aktualisiert. Ein Archivnachweis
bleibt von einer Installation und einer Geräte-/Browserabnahme getrennt.
tools/gui_consumer.py ist der gemeinsame Prüfpfad für Inspektion, Platzierung und
Readback. tools/gui_server.py bedient ein geprüftes Speicherabbild; Änderungen
an der Archivdatei nach der Prüfung ersetzen dieses nicht.

Der additive Vertrag ellmos.gui.capabilities.v1 erhält kit, brand und das
modules-Objekt. Öffentliche GUI-Metadaten bedeuten keinen konfigurierten nativen
Backendanbieter. Details zur Session-Brücke, externen Installer-Approval-Kette,
exakten Komponentenmenge und dem begrenzten Registry-Leseadapter stehen in
[architecture/GUI-CONSUMER.md](../architecture/GUI-CONSUMER.md).

## GUI-Herkunft beim Windows-Paketbau

Die Paketressourcen enthalten das veröffentlichte Kit als `composition/gui.zip`.
Der Paketbau prüft seinen SHA-256 gegen `composition/bach/system/gui/kit_manifest.json`
und den dort gebundenen GUI-Quellcommit gegen `origin/main` des GUI-Repositorys.
Für ein Staging-Verzeichnis mit ZIP und ohne GUI-Git-Repository funktioniert der
Standardaufruf mit einem separaten Referenzklon. Ein vollständiger Klon enthält
die Historie, die für ältere Release-Pins benötigt wird.

```powershell
git clone https://github.com/open201miles/201miles-universal-gui.git gui-reference
git -C gui-reference fetch origin main
python -m tools.package_desktop_runtime --resources "path/to/resources" --gui-reference-repo gui-reference
```

Der Referenzklon bleibt außerhalb der Paketressourcen. Falls die mile200- oder
Installer-Staging-Klone ihre Remote-Referenzen entfernt haben, ergänze
`--bach-reference-repo` bzw. `--ocean-reference-repo` mit einem aktuellen Klon der
jeweiligen Quelle. `--main-ref` akzeptiert ausschließlich Remote-Tracking-Referenzen
(z. B. `origin/main` oder `refs/remotes/origin/main`); lokale Branches und Tags
werden abgewiesen. Zudem prüft das Gate die konfigurierte Remote-URL gegen die
erwarteten kanonischen Repositories (`open201miles/201miles-adaptive-installer`,
`ellmos-ai/bach`, `open201miles/201miles-universal-gui` sowie die
Weiterleitungs-Altnamen für Installer und GUI) und protokolliert `remote_name` und
`remote_url` neben dem Commit im Feld `source_provenance` des Paketindex
`composition/desktop-runtime.json`. Rezepte (`recipe`) und `module-mirrors` werden
weiterhin über ihren Commit- und Katalogabgleich geprüft; ein separates
Abstammungs-Gate dafür erfordert eigene Referenzklon-Optionen.
Ein ausdrücklich freigegebener privater GUI-Pin benötigt einen Eintrag für
`gui` und den exakten Commit in der mit `--private-pin-allowlist` übergebenen
Liste (bei gesetztem Feld `repository` wird auch die Remote-URL dagegen geprüft).
Die SHA-256-Prüfung des ZIP gilt auch für diesen Pfad.

Das Gate löst Kurzformen ausschließlich unter `refs/remotes/` auf. Ein zweites
Remote mit überlappendem Namen sperrt die Prüfung für mehrdeutige Pfade.
Alle lokalen und von Git effektiv verwendeten Abrufadressen müssen auf dasselbe
Repository zeigen. Dazu prüft das Gate auch Umschreibungen durch `insteadOf`
ohne Netzabruf. Bei abweichenden Quellen oder eingebetteten Zugangsdaten
bricht es ab, ohne die Adresse in den Paketindex oder die Fehlermeldung zu übernehmen.

Für GitHub kann `repository` auch als `owner/repo` angegeben werden. Für private
Server sind HTTPS, SSH mit dem Transportbenutzer `git` und die SCP-Schreibweise
`git@host:gruppe/repo` zulässig. Verwende dabei dasselbe Protokoll und denselben
Pfad wie im lokalen Klon. Bei privaten Servern gehört auch die Endung `.git`
zum Pfad. Der Paketindex weist freigegebene Pins als `private_pin_allowlist`
mit Herkunft und gegebenenfalls Ticket aus, auch wenn der Commit lokal ein
Vorfahre der Referenz ist. Bei gesetztem `repository` erfordert ein reines GUI-ZIP
zusätzlich `--gui-reference-repo`. Die Freigabeliste ersetzt diese Prüfung nicht.
