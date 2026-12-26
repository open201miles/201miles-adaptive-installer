# Lokale Einstellungen für den Dienst

[English](host-options.md) · [Installation](../README_de.md)

Der Installer startet mile201 aus dem Quellcode mit einer eigenen Umgebung. Wähle den genauen Arbeitsbereich und die benötigten Funktionen aus, damit der Installer die passenden Einstellungen übergibt. Hinterlege die Auswahl auch für Updates und Neustarts. Ein bereits laufender Dienst übernimmt Änderungen erst nach dem Beenden und erneuten Starten.

## Sicherungsstatus anzeigen

Das Beispiel setzt einen laufenden Sicherungsdienst voraus. Passe die Pfade zum Arbeitsbereich und zum Verzeichnis mit den Belegen an. Führe die Befehle im Verzeichnis des Installers aus.

```sh
export MILE201_OPERATOR_WORKSPACE="$(cd ../mile201-workspace && pwd -P)"
export MILE201_OPERATOR_FEATURES=backups
export MILE201_BACKUP_DIR="$(cd ../backups/daily && pwd -P)"
export MILE201_BACKUP_DATABASES=mile201.db,mile201.scheduler.db
python ocean.py start --workspace "$MILE201_OPERATOR_WORKSPACE" --json
```

Öffne auf einem gekoppelten Gerät die Wartung. Der Host prüft vorhandene Statusdateien und Angaben zu den Sicherungskopien. Der Sicherungsdienst erstellt und prüft die Kopien weiterhin selbst. Ohne die Liste prüft der Host nur `mile201.db`. Die Liste darf bis zu 16 verschiedene, durch Kommas getrennte Datenbanknamen aus demselben Verzeichnis enthalten. Sie muss `mile201.db` einschließen. Prüfe bei fehlenden oder veralteten Belegen den Sicherungsdienst.

## Funktionen einzeln auswählen

Trage in `MILE201_OPERATOR_FEATURES` die gewünschten Gruppen ein, zum Beispiel `backups,roles`. Der Arbeitsbereich muss genau dem aufgelösten absoluten Pfad entsprechen. Bei anderem Pfad oder fehlender Auswahl bleiben die Einstellungen aus. Ungültige Gruppen oder unvollständige Angaben im gewählten Arbeitsbereich können den nächsten Start verhindern. Die Werte werden über die Prozessumgebung übergeben. Die Startdatei hält lediglich die ausgewählten Gruppennamen fest.

| Gruppe | Einstellungen | Geltungsbereich |
|---|---|---|
| `backups` | `MILE201_BACKUP_DIR` und optional `MILE201_BACKUP_DATABASES` | Lokales Belegverzeichnis und Datenbanknamen |
| `roles` | `MILE201_ROLE_DISPATCH` | `host` nutzt die eingebaute Steuerung. Wähle `installed` erst nach der geprüften Installation von agents-heart und clutch. Wenn die Module die Rolle nicht bedienen können, sperrt der Host die Ausführung. |
| `counts` | `MILE201_COUNTS_DEVICE_ID` | Gerät für die Zählwerte |
| `personal` | `MILE201_PERSONAL_DEVICE_ID` | Gerät für Kontakte und Abonnements |
| `tax` | `MILE201_TAX_DEVICE_ID` und `MILE201_TAX_PROFILE` | Gerät und gewähltes Steuerprofil |
| `finance` | `MILE201_FINANCE_DEVICE_ID` und `MILE201_FINANCE_SNAPSHOT_SHA256` | Gerät und genau geprüfter Datenstand |

Erteile jede Freigabe einzeln. Verwende die Gerätekennung eines gekoppelten Geräts mit 32 Hexadezimalzeichen in Kleinschreibung. Kopplungscodes, Zugangsdaten und Schlüssel gehören in keines der Felder. Die Prüfsumme für Finanzdaten umfasst 64 Hexadezimalzeichen in Kleinschreibung und bezieht sich auf das geprüfte Datenbankabbild. Nach Änderungen ist eine neue Prüfung nötig. Der Host prüft weiterhin Rechte, Datenbestand und Fähigkeiten der Laufzeit.

Um eine Freigabe zu entziehen, entferne den Gruppennamen und die zugehörigen Werte aus der Dienstumgebung und starte den Dienst neu. Für Modulaktionen gilt die [eigene Konfiguration](../README_de.md). Mit `MILE201_DOC_REFRESH=1` beim regulären Start pflegst du das lokale Modulverzeichnis.
