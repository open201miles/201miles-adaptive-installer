# PingPong als zusätzliche Rollenvorlage für mile201

Für diese Auswahl muss das geprüfte Rezept das optionale Element `skill:pingpong` enthalten. Die Systemdatei wählt ausdrücklich das Profil `roles-pingpong`. Das Standardprofil und alle Profile ohne diese Auswahl schließen den Skill aus. Eine vorhandene Task-Master-Rolle bleibt unabhängig.

## Erstinstallation

1. Verwende den zum Rezept passenden Installer, die gebundenen Quellen und ein eigenes Git-Checkout von `https://github.com/open201miles/skills` am Commit aus `skills_registry.uri`. Übergib dessen `registry/components.json` mit `--skills-registry`. Eine kopierte Registry allein reicht nicht. Das Python des Installers braucht PyYAML aus dem GUI-Extra.
2. Führe `ocean plan` mit den üblichen Rezeptargumenten und `--system-manifest` für das ausgewählte Profil aus. Prüfe Quelle, Revision und Ziel. Nutze danach dieselben Argumente für `ocean up --apply`, für eine zunächst gestoppte Installation zusätzlich `--place-only`.
3. Prüfe den Beleg in `ocean.install.json` unter `plan.transaction`. Die Rolle benötigt genau eine Aktivierung, eine verifizierte Registry und den Eintrag `detail.role_binding`. Unter `skills/pingpong` liegen ausschließlich `SKILL.md` und `SKILL.en.md`. Die Vorlage `skill:pingpong:pingpong` erteilt keine Werkzeugrechte und startet keinen Dienst.

## Wechsel und Wiederanlauf

Verwende für bestehende Installationen `ocean update` mit dem gewünschten Zielprofil und den dazugehörigen Quellen. Prüfe zuerst die Vorschau ohne `--apply`. Bei Änderungen zeigt `--json` im Feld `skill_change` den bisherigen und den künftigen Commit sowie die erforderliche Auswahl. Wiederhole denselben Aufruf mit `--apply` und der passenden Bestätigung.

| Gewünschter Zustand | Auswahl |
| --- | --- |
| Hinzufügen oder andere Revision | Profil `roles-pingpong` und `--skill-selection pingpong` |
| Unverändert behalten | Profil `roles-pingpong` am gleichen Commit |
| Entfernen | Profil ohne den Skill und `--skill-selection none` |

Prüfe auf `updated`. Bei `rolled-back` läuft wieder der alte Stand. Nach einer Unterbrechung verarbeitet `ocean start --workspace …` das Journal. Änderungen, zusätzliche Dateien oder Verweise im verwalteten Verzeichnis blockieren die Übernahme. Sichere dann die Dateien und kläre ihre Herkunft. Entferne das Journal nicht manuell. Benachbarte Skills bleiben erhalten. Die Auswahl der Agentenrolle und die Freigabe einer Aktion erfolgen getrennt.
