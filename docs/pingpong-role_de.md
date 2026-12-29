# PingPong als zusätzliche Rollenvorlage für mile201

Für diese Auswahl muss das geprüfte Rezept das optionale Element `skill:pingpong` enthalten. Die Systemdatei wählt ausdrücklich das Profil `roles-pingpong`. Das Standardprofil und alle Profile ohne diese Auswahl schließen den Skill aus. Eine vorhandene Task-Master-Rolle bleibt unabhängig.

## Erstinstallation

1. Verwende den zum Rezept passenden Installer, die gebundenen Quellen und ein eigenes Git-Checkout von `https://github.com/open201miles/skills` am Commit aus `skills_registry.uri`. Übergib dessen `registry/components.json` mit `--skills-registry`. Eine kopierte Registry allein reicht nicht. Das Python des Installers braucht PyYAML aus dem GUI-Extra.
2. Führe `ocean plan` mit den üblichen Rezeptargumenten und `--system-manifest` für das ausgewählte Profil aus. Prüfe Quelle, Revision und Ziel. Nutze danach dieselben Argumente für `ocean up --apply`, für eine zunächst gestoppte Installation zusätzlich `--place-only`.
3. Prüfe den Beleg in `ocean.install.json` unter `plan.transaction`. Die Rolle benötigt genau eine Aktivierung, eine verifizierte Registry und den Eintrag `detail.role_binding`. Unter `skills/pingpong` liegen ausschließlich `SKILL.md` und `SKILL.en.md`. Die Vorlage `skill:pingpong:pingpong` erteilt keine Werkzeugrechte und startet keinen Dienst.

## Rolle verwenden und den Status prüfen

Öffne **Deine Agenten** und dann **Rollen**. Wähle als Quelle **Installierte Skillrollen**. Übernimm die Vorlage mit der Kennung `skill:pingpong:pingpong` in einen Entwurf. Die Rolle aus Task-Master kann denselben Namen haben. Prüfe deshalb die Quelle, bevor du den Entwurf speicherst. Ein Eintrag im öffentlichen Katalog allein reicht dafür nicht.

**Die Statusprüfung bleibt standardmäßig aus**, auch im Profil `roles-pingpong`. Sie benötigt über `MILE201_PINGPONG_READER_CONFIG` eine separate [Freigabe im Host](https://github.com/open201miles/mile201/blob/fb1d81279067db5e8abf924a555ec8320a6eb854/README_de.md#pingpong-status-einmal-lesen) für das gekoppelte Gerät und die aktuelle Profil- und Rollenversion. Ohne Freigabe kannst du die Rolle weiterhin verwenden.

Öffne für eine freigegebene Prüfung das Agentenprofil. **PingPong-Prüfung vorbereiten** zeigt das Angebot. Erst **Einmal lesen** prüft den Status. Das Ergebnis gibt an, ob ein Aufruf vorliegt. Es zeigt keine Nachrichteninhalte. Ist das Angebot abgelaufen oder hat sich die Zuordnung geändert, prüfe die Quelle und bereite ein neues Angebot vor. Der Installer richtet keinen automatischen Abruf ein.

## Wechsel und Wiederanlauf

Verwende für bestehende Installationen `ocean update` mit dem gewünschten Zielprofil und den dazugehörigen Quellen. Prüfe zuerst die Vorschau ohne `--apply`. Bei Änderungen zeigt `--json` im Feld `skill_change` den bisherigen und den künftigen Commit sowie die erforderliche Auswahl. Wiederhole denselben Aufruf mit `--apply` und der passenden Bestätigung.

| Gewünschter Zustand | Auswahl |
| --- | --- |
| Hinzufügen oder andere Revision | Profil `roles-pingpong` und `--skill-selection pingpong` |
| Unverändert behalten | Profil `roles-pingpong` am gleichen Commit |
| Entfernen | Profil ohne den Skill und `--skill-selection none` |

Prüfe auf `updated`. Bei `rolled-back` läuft wieder der alte Stand. Nach einer Unterbrechung verarbeitet `ocean start --workspace …` das Journal. Änderungen, zusätzliche Dateien oder Verweise im verwalteten Verzeichnis blockieren die Übernahme. Sichere dann die Dateien und kläre ihre Herkunft. Entferne das Journal nicht manuell. Benachbarte Skills bleiben erhalten. Die Auswahl der Agentenrolle und die Freigabe einer Aktion erfolgen getrennt.
