[![Illustriertes Video-Banner mit rotem Play-Zeichen; anklicken, um das YouTube-Video anzusehen](assets/ocean-film-player.svg)](https://youtu.be/S-oiYUg4GLA)

# 201miles-adaptive-installer

**Jenseits von Meile 200 ist das Meer frei.**

Ein lokaler, prüfbarer Installer, der KI-Agentensysteme aus deklarativen Rezepten zusammensetzt —
der adaptive Installer von mile201, dem kostenlosen Community-System des open201miles-Ökosystems.

*[English](README.md)*

Kandidatenintegration: Der [gemeinsame GUI-Verbrauchervertrag](architecture/GUI-CONSUMER.md)
beschreibt gepinnte Astro-Releases, native Leseadapter und offene Laufzeitabnahmen.

[![Version](https://img.shields.io/badge/version-0.1.2-blue.svg)](pyproject.toml)
[![Python 3.10+](https://img.shields.io/badge/python-3.10%20%7C%203.11%20%7C%203.12%20%7C%203.13-blue.svg)](https://www.python.org/)
[![CI](https://github.com/open201miles/201miles-adaptive-installer/actions/workflows/ci.yml/badge.svg)](https://github.com/open201miles/201miles-adaptive-installer/actions/workflows/ci.yml)
[![Platform](https://img.shields.io/badge/platform-Linux%20%7C%20Windows%20%7C%20macOS-informational.svg)](https://github.com/open201miles/201miles-adaptive-installer)
[![Code Style: Ruff](https://img.shields.io/badge/code%20style-ruff-000000.svg)](https://github.com/astral-sh/ruff)
[![License MIT](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)
[![LLM Ready](https://img.shields.io/badge/LLM--Ready-llms.txt-orange.svg)](llms.txt)
[![Changelog](https://img.shields.io/badge/changelog-v0.1.2-orange.svg)](CHANGELOG.md)
[![open201miles](https://img.shields.io/badge/open201miles-community%20full%20system-4b5563.svg)](https://github.com/open201miles)
[![open-bricks](https://img.shields.io/badge/open--bricks-ecosystem-0284c7.svg)](https://github.com/open-bricks)

> **Schnellnavigation:**
> 1. [Was es ist](#was-es-ist)
> 2. [Woher es kommt](#woher-es-kommt)
> 3. [Systemarchitektur](#systemarchitektur)
> 4. [Installations- und Rollback-Lebenszyklus](#installations--und-rollback-lebenszyklus)
> 5. [Garantien](#garantien)
> 6. [Schnellstart und CLI-Nutzung](#schnellstart-und-cli-nutzung)
> 7. [Was im Repository liegt](#was-im-repository-liegt)
> 8. [Status](#status)
> 9. [Mitmachen](#mitmachen)
> 10. [Verwandte Projekte](#verwandte-projekte)
> 11. [Sicherheitsrichtlinie](#sicherheitsrichtlinie)
> 12. [Lizenz](#lizenz)
> 13. [LLM-Kontext und Discovery](#llm-kontext-und-discovery)

> [!NOTE]
> Maschinenlesbarer Kontext für KI-Agenten: [`llms.txt`](llms.txt). Sicherheitsrichtlinie: [`SECURITY.md`](SECURITY.md). Drittanbieter-Lizenzen: [`THIRD_PARTY_LICENSES.md`](THIRD_PARTY_LICENSES.md). Änderungen: [`CHANGELOG.md`](CHANGELOG.md).

> **Quellcode-Checkout.** Im [Schnellstart](#schnellstart-und-cli-nutzung) findest du lesende
> Befehle und die derzeitige Sperre für den öffentlichen Ring 1.

---

## Was es ist

Der adaptive Installer liest **Rezepte** — Bundle-Manifeste aus dem öffentlichen Repository
[`open201miles/201miles-bundles`](https://github.com/open201miles/201miles-bundles) — und macht daraus eine lauffähige
lokale Installation. Jede Komponente wird vor dem ersten Schreibzugriff gegen einen
SHA-256-Pin geprüft, in einen isolierten Arbeitsordner gelegt, dort aktiviert und so
protokolliert, dass sich die ganze Installation exakt zurückrollen lässt.

- **Lokal ausgerichtet** — keine Telemetrie. Installationen rufen gepinnte Quellen ab. Die Vorschau verwendet lokale Git-Prüfungen der Quell-Pins.
- **Erst Probelauf** — `plan` prüft die Komposition. Die Platzierung erfordert `up --apply`.
- **Fail-Closed** — eine Hash-Abweichung stoppt den Lauf vor dem ersten Schreibzugriff.
- **Umkehrbar** — jede Änderung wird protokolliert und in umgekehrter Reihenfolge zurückgenommen.

Der adaptive Installer ist der offene Teil des größeren mile201-Systems. Einige Teile dieses Systems
sind privat oder kommerziell und nicht in diesem Repository enthalten.

---

## Woher es kommt

Das Ökosystem benennt seine Schichten nach Wasser, weil das Bild erklärt, wie die Teile
zusammenhängen:

| Begriff | Was es ist |
|---|---|
| **Strom / Wasser** | die Arbeit selbst — Daten, Aufgaben und Ergebnisse, die durch alles fließen |
| **Bach / Rinnsal** | die gewachsenen Ströme: [mile200](https://github.com/ellmos-ai/bach) (früher BACH), das ursprüngliche persönliche Gesamtsystem, und [Rinnsal](https://github.com/ellmos-ai/rinnsal), sein schlanker Nachfolger |
| **Wasserleitungen** | dasselbe Wasser, gezähmt und modularisiert — wiederverwendbare Module und Bundles |
| **Wasserfall** | die deklarative Quelle: die Rezepte und Kataloge, aus denen alles gebaut wird |
| **Hohe See** | wo die Ströme ankommen, jenseits von Meile 200: mile201; die Linie verläuft mile200 → Rinnsal → mile201 |
| **open201miles** | der Teil der hohen See, der allen gehört; dieses Repository ist sein adaptiver Installer |

Aus dem Bild folgt eine Regel: Umbauen ändert das Bett, nie das Wasser. Wer eine Fähigkeit
aus mile200 in Module verlegt, muss erhalten, was sie tut.

---

## Systemarchitektur

Das folgende Diagramm zeigt, wie deklarative Rezepte aus dem vorgeschalteten Wasserfall in verifizierbare, isolierte und transaktional rückrollbare lokale Installationen überführt werden:

```mermaid
flowchart TD
    subgraph Declarative["1. Deklarative Quelle (Wasserfall)"]
        SKEL["open-ocean.skeleton.v1.json\n(13 Bundles, fixierte Hashes)"]
        RECIPES["Rezept-Repository (bundles)\n(Manifeste, Kataloge, SHAs)"]
    end

    subgraph Resolver["2. Auflösungs- & Verifikations-Kern"]
        RESOLVE["tools/resolve_bundles.py\n(Bundle-Referenzen auflösen)"]
        VERIFY{"Kryptografische Prüfung\n(SHA-256 vs. Katalog)"}
        FAIL_CLOSED["Fail-Closed Abbruch\n(Exit 2, keine Schreiboperationen)"]
    end

    subgraph Staging["3. Staging & Platzierung"]
        FETCH["tools/fetch_place.py\n(Fail-Closed Modulplatzierung)"]
        SANDBOX["Isolierter Ziel-Workspace\n(<workspace>/skills, modules)"]
    end

    subgraph Activation["4. Sandkasten-Host-Aktivierung"]
        ADAPTER["tools/host_adapters.py\n(Claude Code / Host-Adapter)"]
        TX_LOG["ocean-dev.activation-log.json\n(Atomare Transaktionsquittung)"]
    end

    subgraph Rollback["5. Transaktionaler Rollback"]
        RB_ENGINE["ocean_dev.py --rollback\n(Strikte Rückabwicklung in Umkehrfolge)"]
        CLEAN["Sauberer Zustand\n(Bit-exakte Wiederherstellung)"]
    end

    SKEL --> RESOLVE
    RECIPES --> RESOLVE
    RESOLVE --> VERIFY
    VERIFY -- "Hash-Fehlschlag" --> FAIL_CLOSED
    VERIFY -- "Valide Hashes" --> FETCH
    FETCH --> SANDBOX
    SANDBOX --> ADAPTER
    ADAPTER --> TX_LOG
    TX_LOG --> RB_ENGINE
    RB_ENGINE --> CLEAN

    classDef source fill:#e0f2fe,stroke:#0284c7,stroke-width:2px,color:#0369a1;
    classDef core fill:#fef3c7,stroke:#d97706,stroke-width:2px,color:#92400e;
    classDef stage fill:#ecfdf5,stroke:#059669,stroke-width:2px,color:#065f46;
    classDef safe fill:#f3e8ff,stroke:#9333ea,stroke-width:2px,color:#6b21a8;
    classDef halt fill:#fee2e2,stroke:#dc2626,stroke-width:2px,color:#991b1b;
    class SKEL,RECIPES source;
    class RESOLVE,VERIFY core;
    class FETCH,SANDBOX stage;
    class ADAPTER,TX_LOG,RB_ENGINE,CLEAN safe;
    class FAIL_CLOSED halt;
```

---

## Installations- und Rollback-Lebenszyklus

Das Diagramm zeigt den Entwicklerablauf für eine Komposition mit geprüften Quellen und Pins.
Der [öffentliche `marker`-Schnellstart](#schnellstart-und-cli-nutzung) ist verfügbar; die fünf Ring-1-Mitglieder bleiben blockiert.

```mermaid
sequenceDiagram
    autonumber
    actor Operator as Operator / Agent
    participant Dev as tools/ocean_dev.py
    participant Res as tools/resolve_bundles.py
    participant Fetch as tools/fetch_place.py
    participant Host as tools/host_adapters.py
    participant Log as ocean-dev.activation-log.json
    participant Target as Ziel-Workspace

    Note over Operator,Dev: Phase 1: Lesende Auflösung und Prüfung
    Operator->>Dev: Angegebene Komposition prüfen
    Dev->>Res: Gewählte Rezepte auflösen
    Res-->>Dev: Flacher Komponentenplan + SHA-Pins
    Dev->>Dev: Verifiziere Bundle- & Manifest-SHAs
    Dev-->>Operator: Zeige Dry-Run-Plan (Null Dateisystem-Änderungen)

    Note over Operator,Dev: Phase 2: Transaktionales Anwenden
    Operator->>Dev: Geprüfte Komposition mit --apply anwenden
    Dev->>Res: Gewählte Rezepte erneut prüfen
    Dev->>Fetch: fetch_place(Komponenten, Ziel)
    Fetch->>Target: Schreibe SHA-gepinnte Module
    Dev->>Host: activate_skill(isolierte Skills)
    Host->>Target: Verlinke Skills in isoliertes Verzeichnis
    Dev->>Log: Schreibe atomare JSON-Quittung (Aktionen in Reihenfolge)
    Dev-->>Operator: Aktivierung erfolgreich (Quittung persistiert)

    Note over Operator,Dev: Phase 3: Transaktionaler Rollback
    Operator->>Dev: python ocean_dev.py --rollback <log>
    Dev->>Log: Lade Aktivierungsprotokoll
    Dev->>Host: rollback_activate_skill(umgekehrte Reihenfolge)
    Host->>Target: Entferne Skill-Links
    Dev->>Fetch: Lösche platzierte Module
    Dev-->>Operator: Ergebnis des Rollbacks melden
```

Gib für `module list`, `module install` und `module remove` alle sieben Pfade ausdrücklich an (`--bundles-root`, `--system-manifest`, `--modules-catalog`, `--component-bindings`, `--source-pins`, `--skills-registry`, `--workspace`).

**Optionale Modulaktionen in der mile201-Oberfläche.** Der isolierte Host startet standardmäßig ohne Installer. Zur Freischaltung legst du eine lokale UTF-8-JSON-Datei an, die nur der Betreiber ändern darf. Ersetze die drei Beispielpfade durch absolute Pfade auf dem Host.

```json
{
  "installer": "/absoluter/pfad/zu/diesem/installer/ocean.py",
  "bundles_root": "/absoluter/pfad/zu/201miles-bundles",
  "skills_registry": "/absoluter/pfad/zu/skills/registry/components.json"
}
```

Verwende einen sauberen Checkout des in `architecture/marker.source-pins.v1.json` genannten Rezept-Repositorys am angegebenen Commit und die dort festgelegte Skills-Registry. Setze `MILE201_MODULE_INSTALLER_CONFIG` im aufrufenden Prozess auf den absoluten Pfad deiner JSON-Datei. Das gilt bei jedem Start und jedem Update, das den Host neu startet. Ein Dienst braucht die Einstellung in seiner eigenen Startumgebung. Die vorige Laufzeitdatei kann den Zugang nicht freischalten. Bei ungültiger Konfiguration startet der Host mit deaktivierten Modulaktionen. Zum Abschalten entfernst du die Einstellung und startest den Host neu.

**Weitere Diensteinstellungen.** Mit dem zusätzlichen JSON-Feld `"workspace": "/absoluter/aufgelöster/arbeitsbereich"` begrenzt du die Modulaktionen auf einen Arbeitsbereich. In jedem anderen Arbeitsbereich bleiben sie dann aus. Bestehende Dateien ohne das Feld gelten wie bisher. Die [Betriebsanleitung](docs/host-options_de.md) erklärt, wie du Sicherungsbelege oder einzelne Gerätefreigaben weitergibst.

Öffne auf einem gekoppelten Gerät „Module“, prüfe den Katalog und die Vorschau und bestätige die Änderung separat. Nach einem Neustart brauchst du eine neue Vorschau. Pflichtmodule der installierten Zusammenstellung bleiben auch mit einem einzelnen Installationsbeleg geschützt. Ändere sie über das Systemupdate.

Einzelne Katalogmodule installierst oder entfernst du mit `ocean module install <katalog-id>` bzw. `ocean module remove <katalog-id>` und denselben geprüften Quellparametern wie bei `plan` und `up`. Beide Befehle zeigen standardmäßig nur eine Vorschau; erst `--apply` schreibt. Entfernen funktioniert nur mit dem passenden Workspace-Receipt und lässt fremde oder veränderte Inhalte stehen. Fehlen Python-Pakete, meldet die CLI-Ausgabe `env_required: true`; `ocean env --apply` startest du separat.

`ocean module list --json` verwendet dieselben Workspace- und Quelloptionen ohne Katalog-ID. Der Befehl gibt `{schema, workspace, modules}` mit dem Schema `ellmos.open-ocean.module-list.v1` zurück und verwendet dieselben lokalen Quell-Pin-Prüfungen wie die Installationsvorschau. Er setzt keine Schreibsperre und führt selbst weder einen Fetch noch einen Klon aus; seine Git-Aufrufe laufen ohne optionale Sperren und ohne Lazy Fetch. Ist eine Workspace-Sperre aktiv, enthält der Bericht `blocked` mit dem Grund `workspace-locked`, weil install und remove dann mit Exit 6 abbrechen würden. Nicht auflösbare Katalogeinträge überspringt er einzeln. Installationen mit gültigem Beleg zeigt er auch dann an, wenn die Installationsplanung sie überspringen würde.

Jeder Eintrag enthält die exakte `id`, den Anzeigenamen `name`, falls vorhanden, das zum Workspace relative Ziel `target` und den Commit-Pin `pin` mit `kind` und `value`. Der Status beschreibt Ziel und Beleg zum Prüfzeitpunkt. Vor einer Änderung prüfen die Aktionsbefehle die Workspace-Sperren und wiederholen die Prüfung.

| Status | Bedingung | `reason` |
|---|---|---|
| `absent` | Das Ziel fehlt, der Beleg lässt die Installation zu und die Installationsplanung ist erfolgreich. Ein Beleg mit Status `removed` erlaubt die Neuinstallation. | |
| `installed` | Das vorhandene Ziel besteht dieselben Beleg-, Inhalts- und Git-Prüfungen wie beim Entfernen. Der Pin aus dem Beleg ist für `remove --expect-commit` geeignet. | |
| `pending` | Ein gültiger Beleg mit Status `removing` liegt vor, auch bei fehlendem Ziel. | `removal-pending` |
| `blocked` | Das Ziel fehlt und ein vorhandener Beleg ist ungültig oder fremd. | `invalid-receipt` |
| `modified` | Ziel und Installationsbeleg sind vorhanden, aber die Prüfung für das Entfernen schlägt fehl. Dazu zählen Altbelege ohne Git-Metadaten-Hash. | `placement-verification-failed` |
| `unmanaged` | Das Ziel ist vorhanden und hat keinen gültigen Installationsbeleg. | `no-installation-receipt` |

Mit `--expect-commit <commit>` bindest du beide Befehle an einen bestätigten Commit aus genau 40 kleingeschriebenen Hexadezimalzeichen. Die Vorschau prüft beim Installieren den aufgelösten Quell-Pin und beim Entfernen den Pin aus dem Workspace-Receipt. Mit `--apply` wiederholt der Installer die Prüfung unter der Schreibsperre, bevor er das Modul oder sein Receipt ändert.

Die JSON-Ausgabe verwendet `ellmos.open-ocean.module-command.v1`. Das gespeicherte Ownership-Receipt hat die eigene Kennung `ellmos.open-ocean.module-install-receipt.v1`.

| JSON-Feld | Bedeutung |
|---|---|
| `schema`, `module`, `pin`, `source` | CLI-Schema, Katalog-ID, Pin der Aktion und Repository. |
| `expected_commit` | Geprüfter Commit bei Erfolg oder `null`, wenn die Option fehlt. Bei Exit-Code 10 enthält das Feld den angeforderten Commit und `actual_commit` den ermittelten Commit (`null`, wenn kein gültiges Receipt zum Entfernen vorliegt). |
| `target`, `action`, `result`, `receipt_path` | Kanonische Workspace-Pfade und Ergebnis der Aktion. |
| `env_required`, `env_hint`, `changes`, `foreign_content`, `message`, `quarantine_path` | Umgebungshinweis, geplante/ausgeführte Änderungen, Erhaltungsgrund und Diagnose. |

| Exit | `result` | Bedeutung |
|---:|---|---|
| 0 | `planned`, `noop`, `installed`, `removed` | Vorschau, No-op oder abgeschlossene Aktion. |
| 2 | `failed` | Ungültige Argumente oder unbekannte Katalog-ID. |
| 3 | `failed` | Quellen, Bindings oder Pin ungültig; lokale `resolved_source`-Einträge werden derzeit abgelehnt. |
| 4 | `failed` | Ein Vorgang ist fehlgeschlagen, ohne dass der Installer einen Erhalt meldet. |
| 5 | `preserved` | Nach einem fehlgeschlagenen Abruf oder einer fehlgeschlagenen Prüfung bleibt der Checkout zur Kontrolle erhalten. Auch fremde Inhalte oder lokale Git-Daten können betroffen sein. Den Fundort nennt `message`. |
| 6 | `blocked` | Workspace-Lock oder aktiver Lifecycle-Start-Lock gefunden. |
| 7 | `failed` | Sicherheitsprüfung des Workspace- oder Modulpfads fehlgeschlagen. |
| 8 | `preserved` | Entfernen/Rollback konnte nicht sicher abgeschlossen werden; `quarantine_path` oder `message` prüfen. |
| 9 | `pending` | Ein Entfernen hat ein Zwischen-Receipt; vor einem erneuten Versuch `quarantine_path` prüfen. |
| 10 | `failed` | Der erwartete Commit konnte nicht bestätigt werden. Der Vorgang ändert keine Moduldaten. |

Mit `--json` liefern Parserfehler in `module install` und `module remove` ebenfalls das CLI-JSON-Schema und Exit-Code 2.

---

## Garantien

| ID | Invariante | Beschreibung | Durchsetzungs-Mechanismus |
|---|---|---|---|
| `INV-LOCAL-01` | **100% Local-First & Zero-Egress** | Alle Manifest-Auflösungen, Hash-Prüfungen, Modulplatzierungen und Aktivierungen laufen offline ohne Telemetrie. | Statische Codeanalyse (`test_zero_egress_and_offline_invariants`), reine Python-Standardbibliothek |
| `INV-TRANS-02` | **Transaktionaler Rollback** | Jede Schreiboperation unter `--apply` wird in `ocean-dev.activation-log.json` protokolliert und mit `--rollback` strikt in Umkehrfolge zurückgenommen. | `ocean_dev.py --rollback`, plattformübergreifend verifiziert auf macOS und Windows (`test_ocean_dev.py`) |
| `INV-DRY-03` | **Lesende Planung** | `plan` prüft die angegebene Komposition. Die Platzierung erfordert `up --apply`. `start`, `down` und Rollback sind eigene Aktionen. | CLI-Unterbefehle und `--apply` |
| `INV-PIN-04` | **Kryptografisches SHA-256-Pinning** | Bundle-Manifeste und Komponenten müssen exakt mit den Katalog-Hashes übereinstimmen; Fail-Closed bei jeder Abweichung. | `resolve_bundles.py` SHA-Prüfung, sofortiger Exit-Code 2 |
| `INV-SAND-05` | **Sandkasten-Isolation bei Aktivierung** | Aktivierungen zielen auf `<workspace>/skills`, niemals auf produktive Agenten-Verzeichnisse (`~/.claude/skills`). | `host_adapters.py` Standardziel-Sicherheitsprüfung |
| `INV-PRIV-06` | **Keine Rechteausweitung (User-Mode)** | Alle Werkzeuge laufen ohne administrative Rechte im Standard-Benutzerkontext. | Normale Benutzerrechte, keine OS-Elevation-APIs |
| `INV-PLAT-09` | **Plattformübergreifende Quellcodetests** | Die CI prüft den Quellcode auf Linux, Windows und macOS. | CI-Matrix auf GitHub Actions (`windows-latest`, `ubuntu-latest`, `macos-latest`) |
| `INV-SLA-10` | **48h Reaktions- & 5-Tage-Triage-SLA** | Schwachstellenmeldungen werden innerhalb von 48 Stunden bestätigt; Triage erfolgt möglichst innerhalb von 5 Werktagen. | `SECURITY.md` Sicherheitsrichtlinie |

Die IDs sind feste Kennungen; die Nummern 07 und 08 waren interne Freigabe- und Paritäts-Gates
und gehören nicht mehr zu den öffentlichen Garantien.

---

## 📦 Download, Geführte Installation & Skalierung (`Rinnsal ↔ mile200 ↔ Meer`)

Der **201miles Adaptive Installer** ist als Quellcode verfügbar. Auf seiner
[GitHub-Releases-Seite](https://github.com/open201miles/201miles-adaptive-installer/releases)
ist noch kein Installer veröffentlicht. Der [Schnellstart](#schnellstart-und-cli-nutzung) zeigt,
wie du die verfügbaren Befehle prüfst. Die separaten
[GUI-Releases](https://github.com/open201miles/201miles-universal-gui/releases) liefern die
Oberfläche für einen kompatiblen Host.

<details>
<summary>Konzept für geführte Installation und Skalierung</summary>

Die folgenden Paketformate, Vertriebswege und Einrichtungsschritte beschreiben das Zielbild.

| Betriebssystem | Primärer nativer OS-Installer | Optionaler App-Store-Kanal (Zusatzservice) |
|---|---|---|
| **Windows** | **`.exe` / `.msi` Geführtes Setup** | Microsoft Store (MSIX) |
| **macOS** | **`.dmg` / `.pkg` Universal-Installer** (Apple Silicon & Intel) | Mac App Store / Homebrew Cask |
| **Linux** | **`.AppImage` / `.deb` / `.rpm` Installer** | Flathub / Snap |

1. **Geführte Einrichtung (vier Stufen nach dem Vorbild von Hermes):**
   - **Stufe 1 — Modelle, Subscriptions & API-Zugänge:** Lokale Modelle (**Ollama**) erkennen sowie Subscriptions und API-Keys (**Claude**, **Codex/OpenAI**, **Gemini**, **OpenRouter**, **Ollama Cloud**, **Kimi**) sicher im lokalen Keyring hinterlegen.
   - **Stufe 2 — Wichtige System-MCPs, Berechtigungs- & Autoritätseinstellungen:** Zentrale System-MCPs (**`ellmos-filecommander`**, **`ellmos-controlcenter-mcp`**, `codecommander`, `homebase`) sowie Arbeitsbaum-Zugriffsbereich (`sandbox | ocean | free`), Review-Modus und 5-stufige Eskalationsleiter einstellen.
   - **Stufe 3 — Connectoren:** **Telegram**, **WhatsApp**, **Discord** und **E-Mail-Bridge** direkt verbinden.
   - **Stufe 4 — Ausdehnung (`Rinnsal ↔ mile200 ↔ Meer`), Plugins, weitere MCPs & Skills:** Individuelle Modul-Ausdehnung sowie optionale Plugins, MCPs und Skills auswählen.
2. **Komponentenverwaltung:** Das Konzept sieht vor, Module, Bundles und Skills über den Installer oder die System-GUI hinzuzufügen oder zu entfernen.
3. **Historisches Branding nach Einstiegspunkt (`open-ocean` und `bach`):** Die Einstiege behalten ihre alten Namen (Wire-Werte `open-ocean` und `bach`, ebenso die Felder `edition` und `theme`); der Branding-Auflöser liefert die sichtbaren Bezeichnungen `mile201` und `mile201 · mile200`.
   - **Einstieg über `open-ocean`:** Du erhältst das reine **mile201-Branding** in der System-GUI (`resolve_entry_point_brand("open-ocean")`) — das mile200-Branding entfällt vollständig.
   - **Einstieg über `bach`:** Du erhältst das **mile200-Branding**, bei dem **mile201 ebenfalls im Vordergrund der GUI steht**, mile200 jedoch als kuratierte Edition von mile201 dargestellt wird (Untertitel `mile200 — a curated edition of mile201`, `resolve_entry_point_brand("bach")`).

### Zwei-Achsen-Modell: Individuelle Ausdehnung vs. Berechtigungs- & Systemstufen

- **Achse 1 — Individuelle Ausdehnung (`Rinnsal ↔ mile200 ↔ Meer`):** Das öffentliche mile201 besitzt eine ausgewogene Standard-Ausdehnung an Modulen. Indem Module und Bundles abgewählt oder hinzugenommen werden, erhält jeder Nutzer sein individuelles mile201:
  - **Rinnsal:** Schlanker Minimal-Ausbau (z. B. nur Gedächtnis- und Taskkern).
  - **mile200:** Kuratierter Alltags- und Desktop-Ausbau mit gemeinsamer GUI (`ellmos-system-gui`) für lokale und nicht-lokale Modelle.
  - **Meer:** Breit ausgebautes Mehrdomänen- und Multi-Agenten-System mit zahlreichen Fachbundles.
- **Achse 2 — Berechtigungs- & Systemstufen (`ocean-installer` · `ocean-dev` · `ocean-admin`):**
  - **`ocean-installer` (Installer-Zugangsstufe):** An den `ellmos-installer` gebundenes Berechtigungskonzept — der Installer erfüllt das Versprechen auf Zugang zum vollen mile201, sofern berechtigt (für normale Nutzer alle öffentlichen Module; für berechtigte Personen zusätzlich nicht veröffentlichte Module über signierte `capability-grant.v1`-Grants).
  - **`ocean-dev` (Entwickler- & Diagnose-Ausbau):** Durchaus öffentliche Entwickler-, Prüf- und Bau-Module (`system-explorer`, `system-auditor`, `system-gap-master`, `ellmos-tests`, `module-gate`), die ein normaler Nutzer im Standard-Ausbau nicht zwingend mitinstalliert.
  - **`ocean-admin` (Betreiber- & Cluster-Ausbau):** Lukas' Gesamtsystem mit dem Mac Studio als 24/7-Leader, Workstations, unveröffentlichten privaten Forschungs-/Fachmodulen und `.SYNC`.

</details>

---

## 🧭 Kern-Governance: Identität & Autoritätsfluss, 3-Ursachen-Dokumentationsmodell & Transparente Entscheidungsverarbeitungsregeln

Das Verhalten von **mile200** und **mile201** wird durch **transparente, einsehbare und vom Nutzer einstellbare Entscheidungsverarbeitungsregeln (`decision_processing_rules`)** bestimmt. Nichts geschieht als Blackbox: Jede Autoritätsprüfung, jede Klassifikation einer Doku-Abweichung und jeder ausgelöste Aktionszweig erzeugt eine nachvollziehbare Regelspur (`decision_rule_trace`).

### 1. Identität, 3-Stufen-Autoritäts-Tunneling & Schutz vor der „Autoritätswüste“

- **Identität vs. Autorität:** **Identität** entsteht durch Kontobesitz auf dem Gerät und die einmalige Registrierung von Gerät/Kanal (Geheimnisse liegen unsichtbar im lokalen Keyring). **Autorität** fließt vom Nutzer über **Operator-Kanäle** (Konsole, Telegram, System-GUI-Chat) zweckgebunden an beauftragte Subagenten und Hintergrund-Worker.
- **Natur (Automatische Erosion & Drift) vs. Terraforming (Gewollte Formung):** Erosion und Drift entstehen von selbst durch die reale Systemnutzung (Kontext-Kompaktierung, Sitzungswechsel, Zeitverlauf) — es gibt keinen künstlichen Verfalls-Cronjob, der gültige Entscheidungen entwertet. Wenn wir `DECISIONS.md`, `AKTUELLER-PLAN.md`, `USER.md` oder Code bewusst ändern, ist das **Terraforming**: überholte Einträge werden direkt an der Quelle als `superseded` markiert.
- **3-Stufen-Tunneling & Inward-First-Kaskade (`tools/escalation_ladder.py`):**
  1. **Stufe 1 — Semantisches Authority-Tunneling (~80 % reversibler Alltag):** Schnelle Ausführung innerhalb eines aktiven Goals/Plans (`authority_ref`, `active_goal_or_plan_id`), verhindert unnötige Rückfragen trotz kontextgesichertem Userwillen (**Fehlerklasse `error_authority_desert` / Autoritätswüste**).
  2. **Stufe 2 — Deterministischer Zitate-Tunnel (~15 % Schwellen-Übergänge, `ellmos-authority-evidence`):** Extrahiert aus NemoFold (`evidence.py`); prüft in `< 1 ms` (`validate_quote_tunnel_evidence`), ob das mitgelieferte `literal_quote` **wortwörtlich** und nicht-`superseded` in der Originalquelle (`DECISIONS.md`, `transcript.jsonl`, `AKTUELLER-PLAN.md`) steht.
  3. **Stufe 3 — Harte Kryptografie- & Lock-Gates (~5 % irreversibel / Hochrisiko):** Durchgesetzt über `lock_status.py` (`LOCK.user.*`), gehashte Sicherheitsfrage (`ellmos-installer`) und Ed25519-`capability-grant.v1`-Zertifikate.

```mermaid
flowchart TD
    classDef userLayer fill:#e0f2fe,stroke:#0284c7,stroke-width:2px,color:#0369a1
    classDef cogLayer fill:#ecfdf5,stroke:#059669,stroke-width:2px,color:#065f46
    classDef tunnelLayer fill:#fef3c7,stroke:#d97706,stroke-width:2px,color:#92400e
    classDef errorLayer fill:#fee2e2,stroke:#dc2626,stroke-width:2px,color:#991b1b

    subgraph L0["1. Ursprung: Natur (Erosion/Drift) vs. Terraforming (Gewollt)"]
        U["Nutzer im Operator-Kanal\n(Konsole, Telegram, GUI-Chat)"]:::userLayer
        TF["Terraforming (Gewollte Formung)\nDECISIONS.md, Plan, USER.md, policy-registry"]:::userLayer
        NAT["Natur & Tektonik (Automatische Erosion)\nKontext-Kompaktierung, Sitzungswechsel, Zeit"]
        U -->|"Formt aktiv"| TF
    end

    subgraph L1["2. Kognitives System & 3-Stufen-Autoritäts-Tunneling"]
        COG["Kognitives System + WorkflowHookers\n(Metakognition, Goals, Pläne, Skills -> Want to Act)"]:::cogLayer
        T1["Stufe 1 (~80% Reversibel)\nSemantic Authority Tunneling"]:::tunnelLayer
        T2["Stufe 2 (~15% Schwellen)\nDeterministischer Zitate-Tunnel (<1ms Wörtlich-Check)"]:::tunnelLayer
        T3["Stufe 3 (~5% Irreversibel)\nHartes Gate (LOCK.user / Sicherheits-Hash / Ed25519)"]:::tunnelLayer
        U --> COG
        TF --> COG
        COG --> T1
        COG --> T2
        COG --> T3
        TF -.->|"Wörtlicher Abgleich"| T2
        NAT -.->|"Erodiertes Zitat fällt durch"| T2
    end

    subgraph L2["3. Authority Checker, Inward-First-Kaskade & Reflexion"]
        CHK{"Authority Checker:\nAre you allowed to act?"}:::tunnelLayer
        ACT["JA: Sofort ausführen (Do It)"]:::cogLayer
        ASK["NEIN: Inward-First-Kaskade (Ask There To Get)\n1. Goal/Kontext -> 2. DECISIONS/USER.md\n-> 3. Parent-Orchestrator -> 4. User-Gate"]:::tunnelLayer
        REF["After-Action Reflection & Learning\nVerhindert Autoritätswüste (error_authority_desert)"]:::errorLayer

        T1 --> CHK
        T2 --> CHK
        T3 --> CHK
        CHK -->|"Ja"| ACT
        CHK -->|"Nein"| ASK
        ASK -->|"Aufgelöst"| ACT
        ACT --> REF
    end
```

### 2. Das 3-Ursachen-Dokumentationsmodell & Einstellbare Entscheidungsverarbeitungsregeln (`config/doc_machine.config.json`)

Stellt die automatisierte Dokumentationsprüfung (`ellmos-doc-keeper` + NemoFold-Claim-Nachbelegung) eine Abweichung zwischen Doku (`docs/help/*.txt`, `README.md`, `SKILL.md`, GUI `/help`) und gemessener Realität fest, überschreibt sie **niemals blind gewollte SOLL-Architektur**. Stattdessen klassifiziert `classify_doc_reality_diff()` den Diff deterministisch in **3 Ursachen**, und `resolve_doc_machine_dispatch()` wählt anhand transparenter, frei kombinierbarer **Entscheidungsverarbeitungsregeln** die Aktionszweige (`selected_branches`):

| Ursache (`classify_doc_reality_diff`) | Bedeutung | Transparente Aktionszweige (`selected_branches` — einzeln oder kombiniert einstellbar) |
|---|---|---|
| **1. `unintended_erosion`** *(Ungewollte Erosion / Drift)* | Doku beschreibt das richtige Verhalten, aber Code/Dienst ist ungewollt kaputtgegangen oder abgedriftet. | **SOLL in Doku bewahren** + IST-Warnhinweis setzen + Standard-Kombination **`["local_taskplan", "user_notification"]`** (stellt P1-Reparatur-Task für Hintergrund-Worker ein und benachrichtigt Nutzer; optional kombinierbar mit `local_genie_marblerun` oder `gitlab_wishes_come_true`). |
| **2. `planned_terraforming_pending`** *(Fehlendes / geplantes Terraforming)* | Vorauseilende Doku: beschreibt gewolltes SOLL aus Plan/`DECISIONS.md`, das im Code noch nicht fertig ist. | Taskstatus in `taskplan` prüfen/anpassen bzw. P2-Umsetzungs-Task über **`["local_taskplan"]`** anlegen + in der Doku sauber als **SOLL (mit Task-ID)** vs. **IST** trennen. |
| **3. `completed_terraforming_doc_lag`** *(Erfolgtes Terraforming mit lückenhafter Doku)* | Vorauseilender Code: wurde gewollt weiterentwickelt (Commit/PR/`task_status=done`), Doku hinkt hinterher. | Zweig **`["local_doc_update"]`**: zieht `.txt`-CLI-Help, `.md`-Doku, CLI/API-Referenzen und Übersetzungen (`de/en/es/fr/pt/ru/zh/ja/ar/hi/bn`) automatisch lokal nach. |

```mermaid
flowchart TD
    classDef probe fill:#fef3c7,stroke:#d97706,stroke-width:2px,color:#92400e
    classDef c1 fill:#fee2e2,stroke:#dc2626,stroke-width:2px,color:#991b1b
    classDef c2 fill:#e0f2fe,stroke:#0284c7,stroke-width:2px,color:#0369a1
    classDef c3 fill:#ecfdf5,stroke:#059669,stroke-width:2px,color:#065f46

    subgraph S1["1. Stück-für-Stück-Claim-Prüfung & 3-Ursachen-Klassifikation"]
        CLAIM["Doku-Claims extrahieren (docs/help/*.txt, README, SKILL.md, GUI /help)\n& gegen Code/CLI/Tests prüfen"]:::probe
        CLS{"3-Ursachen-Klassifikator\n(classify_doc_reality_diff)"}:::probe
        U1["Ursache 1: Ungewollte Erosion\n(Code/Dienst ungewollt kaputt/abgedriftet)"]:::c1
        U2["Ursache 2: Geplantes Terraforming fehlt noch\n(Vorauseilende Doku = SOLL, Code noch offen)"]:::c2
        U3["Ursache 3: Erfolgtes Terraforming\n(Code gewollt fertig, Doku hinkt hinterher)"]:::c3
        CLAIM --> CLS
        CLS --> U1
        CLS --> U2
        CLS --> U3
    end

    subgraph S2["2. Transparente & Kombinierbare Entscheidungsverarbeitungsregeln (config.json)"]
        RULE{"Entscheidungs-Regelwerk\n(resolve_doc_machine_dispatch)\nJe nach Ursache, Trigger oder Override"}:::probe
        B1["Zweig A: local_taskplan (Standard)\nEinfache P1/P2-Reparatur-/Bau-Task im lokalen taskplan\nfür Hintergrund-Worker (Buddha / Cloud) einstellen"]:::c3
        B2["Zweig B: local_genie_marblerun\nLokale MarbleRun-Staffette starten\n(chains/wishes-come-true-local.json)"]:::c2
        B3["Zweig C: gitlab_wishes_come_true\nEntwickler-Feature (wishes_redirect in config.json)\nzu local-genie / wishes-come-true"]:::probe
        B4["Zweig D: user_notification\nNutzerbenachrichtigung (GUI-Inbox / Telegram)"]:::c1
        B5["Zweig E: local_doc_update\n.txt/.md-Doku, CLI/API-Referenz & i18n nachziehen"]:::c3

        U1 --> RULE
        U2 --> RULE
        U3 --> B5
        RULE -->|"Einzeln / Kombination"| B1
        RULE -->|"Einzeln / Kombination"| B2
        RULE -->|"Einzeln / Kombination (ocean-dev)"| B3
        RULE -->|"Einzeln / Kombination"| B4
    end
```


### 3. Boss- & Experten-Rollen in mile201: Dual-Routing, Flexible Anbieter-Sockel & die 3-Tab-Agenten-Bibliothek (`ellmos.role-socket-catalog.v1`)

In mile201 bleiben die bewährten mile200-**Boss-Agenten (Koordinatoren)** und **Domänen-Experten** als **anbieterunabhängige Rollen (`roles[]`)** mit **dualem Routing** und **flexiblem Anbieter-Sockel (`model_sockets` über `clutch` + `agents-heart`)** erhalten:

- **Duales Routing (`semantic_umbrella_and_persona` + `deterministic_controlcenter_mcp`):**
  - **Semantisches Routing:** Umbrella-Skills (`projekt-pipeline-umbrella`, `therapie-umbrella`, `selbstmanagement` usw.) und `semantic-persona-routing` (`persona_router.py`) wählen kontextsensitiv die passende Koordinatoren-/Experten-Rolle samt Skill-Set.
  - **Deterministisches Routing:** `ellmos-controlcenter-mcp` (`controlcenter_resolve_semantic_route`, `controlcenter_switch_profile`) übernimmt das regelgebundene, deterministische Routing und Profil-Umschalten.
- **Flexibler Anbieter-Sockel (`reasoning_coordinator`, `domain_specialist`, `fast_worker`):** Rollen sind von festen Modell-Anbietern entkoppelt und lassen sich zur Laufzeit flexibel mit **Claude (`claude`)**, **OpenAI/Codex (`codex`)**, **Gemini/Antigravity (`agy`)**, **Kimi (`kimi`)**, **lokalem Ollama (`ollama`)** oder **OpenRouter (`openrouter`)** bestücken.
- **3-Tab-Agenten-Bibliothek (`/agenten/bibliothek`, `build_full_agent_library_catalog`):** Vereint die 6 Koordinatoren-Rollen (`ati`, `bueroassistent`, `finanz-assistent`, `gesundheitsassistent`, `persoenlicher-assistent`, `produktivitaet`), 22+ Domänen-Experten und **17 explizite Modul-Rollen (`roles[]`)** aus 9 mile201-Modul-Repositories (`task-master`, `ticket-master`, `MarbleRun`, `system-auditor`, `compare-race`, `ellmos-installer`, `foerderplaner`, `ai-media-editor`, `clip-storyboard-director`) in Tab 1 (`templates`), Tab 2 (`prompt_agents`) und Tab 3 (`chains`).

```mermaid
flowchart TD
    classDef routeLayer fill:#e0f2fe,stroke:#0284c7,stroke-width:2px,color:#0369a1
    classDef roleLayer fill:#ecfdf5,stroke:#059669,stroke-width:2px,color:#065f46
    classDef socketLayer fill:#fef3c7,stroke:#d97706,stroke-width:2px,color:#92400e

    subgraph R1["1. Duales Routing (Semantisch vs. Deterministisch)"]
        SEM["Semantisches Routing
Umbrella-Skills (*-umbrella) + semantic-persona-routing"]:::routeLayer
        DET["Deterministisches Routing
ellmos-controlcenter-mcp (resolve_semantic_route / switch_profile)"]:::routeLayer
    end

    subgraph R2["2. mile201-Rollen & 3-Tab-Agenten-Bibliothek (ellmos.agent-library.v1)"]
        COORD["6 Koordinatoren-Rollen (ehem. BACH-Bosse)
ati, bueroassistent, finanz-assistent, gesundheitsassistent, persoenlicher-assistent, produktivitaet"]:::roleLayer
        EXP["22+ Domänen-Experten & 17 Modul-Rollen (roles[])
tasksolver, ticket-master, ticket-writer, marble-controller, doc-keeper, race-starter, foerderplaner-expert, media-creator, storyboard-director"]:::roleLayer
        SEM --> COORD
        DET --> COORD
        COORD --> EXP
    end

    subgraph R3["3. Flexibler Anbieter-Sockel (model_sockets + clutch + agents-heart)"]
        SOCK["Standardisierte Modell-Sockel
reasoning_coordinator | domain_specialist | fast_worker"]:::socketLayer
        PROV["Austauschbare LLM-Anbieter
Claude | Codex/GPT | Gemini/AGY | Kimi | Lokales Ollama | OpenRouter"]:::socketLayer
        COORD --> SOCK
        EXP --> SOCK
        SOCK --> PROV
    end
```

---

## Hilfe der installierten Module

Im Installer-Verzeichnis prüft `python -m tools.workspace_docs --workspace PFAD` den Stand des lokalen Modulverzeichnisses. Mit `--write` erstellt oder erneuert der Befehl `mile201-modules.generated.md` im Arbeitsbereich. Der Rückgabewert 0 bedeutet, dass die erzeugte Datei mit der Messung übereinstimmt. Bei 2 fehlt sie, weicht ab oder konnte nicht geprüft werden.

Wer beim regulären Aufruf von `ocean start` die Variable `MILE201_DOC_REFRESH=1` setzt, erhält dieselbe Prüfung und Pflege unter der bestehenden Startsperre, auch wenn der Dienst bereits läuft. `--json` meldet das Ergebnis unter `documentation`. Ohne diese Einstellung bleibt das Verhalten unverändert. Eine manuell geänderte Datei bleibt bei `conflict` erhalten. Sichere eigene Notizen getrennt.

Die Tabelle bezieht sich auf den letzten Installationsbeleg. Sie führt System, Bundles, Modulstände und die tatsächlich lesbaren deutschen und englischen README-Dateien auf. Die letzte Spalte prüft die Felder `languages`, `docs.readme` und `docs.doc_de` unabhängig vom Dateibestand. Eine ausgelieferte Oberfläche erscheint als Archiv. Die Prüfung umfasst weder die inhaltliche Richtigkeit einer Übersetzung noch den Betriebszustand der Module. Sie ändert keine Modulquellen und versendet keine Daten.

## Schnellstart und CLI-Nutzung

Mit Python 3.10 oder neuer kannst du die Befehle aus dem Quellcode prüfen. Die Belegprüfung
von `ocean inspect` braucht zusätzlich `cryptography>=41`.

Das öffentliche `marker`-Bundle aus [`open201miles/201miles-bundles`](https://github.com/open201miles/201miles-bundles) ist der verfügbare öffentliche Weg. Die fünf in [`architecture/open-ocean.skeleton.v1.json`](architecture/open-ocean.skeleton.v1.json) als Ring-1-Mitglieder aufgeführten Bundles bleiben blockiert: Ihre Manifeste sind hier als privat und im Entwurfsstatus beschrieben, und ihre Prüfsummen weichen von den Pins ab. `marker` ist in diesem Skeleton nicht als Ring-1-Mitglied aufgeführt.

Für diesen Weg brauchst du Python 3.12 und Git. Führe alle Befehle im Ordner dieses Repositorys aus. Hole zuerst das Rezept und das Skill-Register daneben, und zwar genau mit den Commits aus [`architecture/marker.source-pins.v1.json`](architecture/marker.source-pins.v1.json):

```bash
git clone https://github.com/open201miles/201miles-bundles.git ../bundles
git -C ../bundles checkout 2de670d3e79f63b298ee70b1dfadef2e287f25d0
git clone https://github.com/open201miles/skills.git ../skills
git -C ../skills checkout dccfdd8a8f82979ee730ac968438f4f2b1bd1209
```

Lade das [GUI-Archiv v0.2.49](https://github.com/open201miles/201miles-universal-gui/releases/download/v0.2.49/ellmos-system-gui-0.2.49-201e5b2d9a32.zip) in denselben übergeordneten Ordner. Prüfe dann den Plan, er schreibt nichts. Ersetze in PowerShell jedes `\` am Zeilenende durch einen Backtick:

```bash
python ocean.py plan --bundles-root ../bundles \
  --system-manifest ../bundles/marker/system.v1.json \
  --modules-catalog ../bundles/marker/modules.catalog.json \
  --component-bindings ../bundles/marker/component-bindings.json \
  --skills-registry ../skills/registry/components.json \
  --source-pins architecture/marker.source-pins.v1.json \
  --gui-archive ../ellmos-system-gui-0.2.49-201e5b2d9a32.zip \
  --gui-source-commit 201e5b2d9a32abeee1ad7cee2b5bdc59ffe6bd05 \
  --gui-archive-sha256 0693a4ee052e176907e9de9ceafeb118fc8195eb74ea209384674eef8fea22d5 \
  --workspace ../mile201-workspace
```

Der Plan nennt auch, wie viele Pflichtkomponenten `up` noch herunterlädt.
`plan --json` nennt bekannte Lücken unter `transaction.preflight.blocking_required_components`.
Der Plan kontaktiert keine Git-Server. `planned` bezeichnet einen hinterlegten Pin mit ungeprüfter Erreichbarkeit.
Beim Anwenden ruft der Installer neue Git-Quellen zunächst in einem temporären Ordner ab. Scheitert ein Pflichtabruf, stoppt er vor Platzierung und Aktivierung. Fehlende optionale Quellen meldet er getrennt (`optional_unavailable` im Transaktionsbericht).

Nutze beim Kaltstart die Reihenfolge `plan` → `up --apply --place-only` → `env --apply` → `start`.
Verwende durchgehend denselben `--workspace`. Ersetze im Planbefehl `plan` durch `up` und füge `--apply --place-only` hinzu.
Mit `--port` änderst du den Standardport 8810. Der Installer prüft die Platzierung und speichert den Installationsbeleg.
Der Dienst bleibt aus. Im JSON steht dann `not-started`. Ohne `--place-only` versucht `up --apply` zusätzlich, den Dienst zu starten.
Fehlende Python-Pakete können zum Exit-Code 4 führen. Prüfe die genaue Meldung, bevor du fortfährst.
Das Herunterladen kann jeweils mehrere Minuten dauern.

Die folgenden Befehle verwenden das Serverprofil. Für das optionale Tray lies vor der Wahl von Systemdatei und Paketliste
die [Anleitung zum Desktop-Profil](docs/desktop-tray.md).

**Rollen.** Wähle `marker/system.roles.v1.json` und `marker/python-roles.txt` für
die lokale Auftragszuordnung und Modellauswahl. Aktiviere sie über die
[Betriebseinstellungen](docs/host-options_de.md) für genau einen Arbeitsordner.
Für das zusätzliche Tray verwende `marker/system.full.v1.json` und die vollständige
Paketliste deines Systems. Nur das [PingPong-Profil](docs/pingpong-role_de.md)
ergänzt die Rollenvorlage. Dafür gelten `marker/system.roles-pingpong.v1.json`
und dieselbe Paketliste wie für Rollen. Die lokale Dokumentation prüft die beiden
Markdown-Dateien gesondert. Sie übernimmt keine Anweisungen aus den Vorlagen.
Lies den SHA-256-Wert der gewählten Paketliste aus `marker/source-provenance.json`
im geprüften Rezept. Das folgende Beispiel verwendet die Paketliste für Server.

```bash
python ocean.py env --workspace ../mile201-workspace --lock ../bundles/marker/python-lock.txt \
  --lock-sha256 5c5dfaf0799678f1c58bf44229c1219fdf5ee0daa38f358e7e3343ff9ffaf167 --apply
python ocean.py env --workspace ../mile201-workspace --lock ../bundles/marker/python-lock.txt \
  --lock-sha256 5c5dfaf0799678f1c58bf44229c1219fdf5ee0daa38f358e7e3343ff9ffaf167 --verify
python ocean.py start --workspace ../mile201-workspace
```

`start` gibt die Adresse der Oberfläche aus. Einen neuen Browser meldest du einmal an: Führe den folgenden Befehl in einem Terminal aus, öffne die genannte Seite und gib dort den Code ein. Er gilt 10 Minuten:

```bash
python ocean.py pair --workspace ../mile201-workspace
```

Der Chat der Oberfläche braucht ein lokales Modell. Gib es beim Start einmal an; die Wahl bleibt im Workspace gespeichert
und gilt für jeden späteren Start. Ohne `--chat-base-url` wird Ollama auf `http://127.0.0.1:11434/v1` verwendet, erlaubt sind
nur lokale Adressen. Läuft mile201 schon, beende es vor einer neuen Wahl mit `ocean down`:

```bash
python ocean.py start --workspace <workspace> --chat-model <modellname>
```

Einen bestehenden Arbeitsordner bringst du mit `ocean update` auf ein anderes Rezept. Checke das neue Rezept aus und rufe
den Befehl mit den Optionen von `plan` und demselben `--workspace` auf, dazu mit dem neuen Lock, wenn du die Umgebung mit
`ocean env` angelegt hast:

```bash
python ocean.py update <Optionen von plan, mit dem neuen Rezept> \
  --lock ../bundles/marker/python-lock.txt --lock-sha256 <sha256 des neuen Locks>
```

Ohne `--apply` nennt der Befehl nur die Module, die sich ändern würden. Mit `--apply` lädt und prüft er die neue Version,
während die alte weiterläuft, stoppt dann den Host, tauscht aus, baut die Python-Umgebung neu und startet die neue Version
auf demselben Port. Datenbank, gekoppelte Geräte, Aufgaben und `mile201.chat.json` bleiben erhalten. Scheitert ein Schritt,
läuft die alte Version mit ihren Daten wieder und der Befehl endet mit Code 4. Nach einem unterbrochenen Update schließt der
nächste Aufruf von `ocean start`, `ocean up` oder `ocean update --apply` es ab, wenn die neue Version schon gestartet war und
weiterhin startet; sonst stellt er die alte Version wieder her. Veränderter oder fremder Inhalt in `modules/` stoppt das
Update, bevor sich etwas ändert.

Alles, was das Update ersetzt, bleibt in `<workspace>/.mile201-updates`, und du kannst es löschen: die alte Version samt einer
Kopie der Datenbank in `.previous-generations`, Daten einer wieder zurückgenommenen neuen Version in `discarded-state-…`.

`plan`, `up` und `update` benötigen `--bundles-root`, `--system-manifest`, `--modules-catalog`, `--skills-registry`, `--source-pins` und `--workspace`. `plan` akzeptiert außerdem `--component-bindings`, `--gui-archive`, `--gui-source-commit`, `--gui-archive-sha256` und `--json`; `up` akzeptiert zusätzlich `--host`, `--port`, `--apply`, `--policy-registry`, `--lock-cache` und `--health-timeout`. Details zeigt die Hilfe des jeweiligen Unterbefehls.

Der öffentliche Quellenvertrag für `marker` enthält den LF-normalisierten SHA-256-Wert von `marker/modules.catalog.json` am gepinnten Rezept-Commit. Bei einem Rezeptwechsel führst du `python -m tools.source_pins --contract architecture/marker.source-pins.v1.json --repin ../bundles ../skills/registry/components.json --write` mit einem sauberen Bundles-Checkout am neuen Commit aus. Der Befehl liest den Katalog aus dem Git-Commit. Verträge für veränderliche Kataloge können den Prüfwert weglassen. In diesem Fall geben `up` und `module install|remove` eine Warnung aus.

Der Kommandozeilen-Einstieg von mile201 heißt weiterhin `ocean` (`ocean.py`, `tools/ocean_*.py`);
Befehle, Dateinamen und Modul-IDs behalten ihre alten Namen bis zur geplanten Umbenennung der Befehle.

`ocean up` hält die Komponenten-Platzierungen fest, installiert aber keine Python-Pakete. Auf einem frischen Rechner führst du
zuerst `ocean up --apply --place-only` aus, legst dann `<workspace>/pyenv` mit `ocean env --apply` an und startest zuletzt mit `ocean start`.
Der mile201-Host braucht FastAPI, Pydantic und Uvicorn in dem Interpreter, mit dem er startet. `ocean env` baut die Umgebung aus einer
gehashten Requirements-Datei (`name==version --hash=sha256:<hex>` je Paket, flach für deine Plattform) und weist jeden Lock ab,
dessen SHA-256 nicht dem übergebenen entspricht. `--apply` baut außerdem Wheels aus aufgelösten Python-Modul-Checkouts mit
`pyproject.toml` und installiert sie offline in dieselbe Umgebung; ein Pflichtmodul ohne installierbares `pyproject.toml` ist ein
Fehler (ausgenommen sind nur Archiv-Komponenten wie die GUI-Distribution). Besteht schon eine Umgebung mit leerem oder veraltetem
Modulbeleg, baut ein späteres `env --apply` diese eigene Umgebung aus Lock und Platzierungen neu auf. Wiederholst du den Befehl mit demselben Lock und derselben
Zusammenstellung, prüft er die bestehende Umgebung, ohne sie neu zu schreiben. Ohne `--apply` zeigt der Befehl
nur den Plan; `--apply` ist der einzige Schritt,
der Pakete herunterlädt (nur Wheels, jede Datei gegen den Lock geprüft; `--wheelhouse <ordner>` installiert ohne Netzwerk aus
einem lokalen Ordner). `--verify` prüft eine vorhandene Umgebung erneut gegen den Lock nach Namen und Versionen, Platzierungs-Commits der Module,
Hashes der gebauten Wheels, Distributions-Metadaten und den installierten Bytes der Dateien jedes aufgezeichneten Wheels.
Eine fehlende, abweichende oder nicht gesperrte Distribution ist eine Abweichung, ebenso ein doppelt installierter Name (pip,
setuptools und wheel dürfen ohne Sperre vorhanden sein; sie werden nur verglichen, wenn der Lock sie nennt). `.pth`-Dateien, Zusatzdateien außerhalb der aufgezeichneten Wheel-Nutzlast und die `RECORD`-Datei selbst prüft es nicht
(eine reine Änderung an `RECORD` bleibt unbemerkt). Sobald die Umgebung einen gültigen Beleg hat, nutzen `ocean up` und
`ocean start` ihren Interpreter. Sie prüfen nur diesen Beleg; die installierten Pakete und den zugehörigen Lock vergleicht allein
`--verify`. Der Lock braucht LF-Zeilenenden, ohne ein anderes Zeilentrennzeichen, an dem pip Zeilen trennt, und pip liest nur eine
kanonische Fassung, die aus seinen geprüften Einträgen entsteht.

```bash
git clone https://github.com/open201miles/201miles-adaptive-installer.git
cd 201miles-adaptive-installer
python ocean.py --help
python ocean.py plan --help
python ocean.py up --help
python ocean.py env --help
python ocean.py status --help
python ocean.py down --help
python tools/ocean_dev.py --help
```

Mit `plan` prüft die öffentliche CLI eine angegebene Komposition. `up --apply` richtet eine
verifizierte Komposition im ausdrücklich angegebenen Arbeitsverzeichnis ein und startet sie.
`env --apply` installiert danach die Python-Module der festgehaltenen Platzierungen.
`start`, `status` und `down` steuern oder prüfen diese Laufzeit. `down` beendet die Laufzeit
und erhält Dateien und Daten. Der separate Befehl `tools/ocean_dev.py --rollback LOG` macht
protokollierte Änderungen anhand des Aktivierungsbelegs rückgängig. Einen allgemeinen
Deinstallationsbefehl oder eine geführte Einrichtung bietet die öffentliche CLI derzeit nicht.

`update` bringt einen bestehenden mile201-Arbeitsordner auf ein anderes Rezept und behält seine Daten. Die [CLI-Referenz](docs/api/cli-reference.md)
führt die Befehle des öffentlichen Quellcodes auf.

Alle Argumente zeigt `python ocean.py --help` samt Unterbefehls-Hilfe. Passwörter werden ohne
Echo abgefragt und nie als Prozessargument übergeben (`--password-stdin` für Automatisierung).

---

## Was im Repository liegt

```
ocean.py                        Lebenszyklus-CLI (20 Befehle: plan/env/up/update/module/start/status/stack-status/inspect/gui/authority/task/tasks/agents/sessions/chat/console/pair/user/down)
tools/
  ocean_dev.py                  ein Einstiegspunkt: Resolve -> Verify -> Fetch/Place -> Activate,
                                standardmäßig Probelauf, --apply für echte Schreibzugriffe, --rollback
  resolve_bundles.py            Bundle-Verweise -> flacher, hash-geprüfter Komponentenplan
  check_doc_loop_contract.py    Doku-Regelkreis-Vertrag und Belegketten-Prüfer
  check_plugin_activation_contract.py  Plugin-Aktivierungsvertrag und Aktivierungsbeleg-Prüfer
  fetch_place.py                SHA-gepinnte Modulplatzierung, Fail-Closed
  host_adapters.py              anbieterneutrale Skill-Aktivierung und -Rückbau (Claude Code als Referenz)
  source_pins.py                Prüfung der Quellherkunft vor Resolve/Fetch
  ocean_lifecycle.py            Lebenszyklus plan/up/status/down/user
  runtime_supervisor.py         authentifizierter Loopback-Supervisor
architecture/
  open-ocean.skeleton.v1.json   die Rezepte, die dieses System konsumiert, per Hash gepinnt
  INSTALLER-TARGET.md           Installer-Vertrag und Invarianten
  OCEAN-INSPEKTION.md           nur lesender Inspektionsadapter
  OCEAN-DOKU-REGELKREIS.md      Doku-Regelkreis-Vertrag (Zustände, Belege, Regeln)
  PLUGIN-AKTIVIERUNG.md         Plugin-Aktivierungsvertrag (Zustände, Belege, Regeln)
  BACH-EXTRAKTIONSROADMAP.md, bach-*.json
                                Verträge für das Verlegen von BACH-Fähigkeiten in Module
tests/                          Offline-Testsuite
```

Das Skelett **verweist** auf Rezepte; hier wird kein Manifest kopiert, darum kann dieses
Repository nie von der Rezeptquelle abdriften.

---

## Status

Die erste Hybrid-Ressourcenstrecke steht als mitgelieferte `ocean_resources`-API und
JSON-Manifest über `python -m ocean_resources` bereit. Der ausdrückliche Befehl
`fixture-demo` prüft Compute → Checkpoint/Exit → Chat → fortgesetzten Compute in eigenem
temporärem Zustand. Reale Adapter bleiben HOLD; produktive Queues, Modelle und mile200-Zustand
werden nicht verändert. Der [Steckplatzverteiler-Vertrag](architecture/STECKPLATZVERTEILER.md)
beschreibt Schreiber-, Mess-, Kompatibilitäts- und Rolloutgates.

Die [allgemeine Pipeline-Beobachtung](architecture/PIPELINE-HOST.de.md) umfasst Research,
Services, Medien und Builds mit ursprünglichen Executorverweisen. `python -m ocean_resources host`
misst RAM, Speicherdruck und Plattenplatz lesend; `catalog` und `shadow` prüfen ausdrückliche
Pipeline-Projektionen. Zentralpräferenz für schwere oder wiederkehrende Arbeit berücksichtigt
Hostfähigkeiten und Reserven. Messungen und Routingvorschläge erteilen keine Starterlaubnis.

Der optionale [native Kapazitätsport](architecture/PIPELINE-CAPACITY.de.md) misst
CPU-Zählerdifferenzen und zieht ausdrückliche RAM-, CPU- und Diskreserven ab. `capacity`
liefert lesend einen Kandidaten oder HOLD, ohne Lastprofile oder Starts freizugeben.
Der [Executor für eigene Prozesse](architecture/PIPELINE-EXECUTOR.de.md) stellt den
gesonderten geprüften Checkpoint-/Exit-/Resumepfad für ausdrücklich konfigurierte Kinder bereit.

Die [Host-Fokussteuerung](architecture/PIPELINE-CONTROLLER.de.md) ergänzt ausdrückliches
Polling, sichere Chatübergabe, Rückgabe bei Inaktivität, Hintergrundlaufzeit und begrenzte
Operatorbefehle über dieselben Ports. Native Executoren behalten ihre Jobs; produktive
Zulassung und Dienstaktivierung bleiben gesonderte Abnahmen.

Ausdrücklich konfigurierte [geprüfte Lastprofile](architecture/PIPELINE-PROFILES.de.md)
binden die CPU-Prozesszuteilung an gepinnte Mess-/Policydateien, den konkreten
Befehl sowie Host und Architektur. `profiles` prüft diese Eingaben lesend.
Abgelaufene Profile sperren neue Starts; Checkpoint und sichere Rückgabe bleiben möglich.

Der optionale [gemeinsame Hosttransport](architecture/PIPELINE-TRANSPORT.de.md)
verbindet getrennte native HostClient-Prozesse mit einem ausdrücklich gestarteten
HostService. Clientrechte und Writerbindung erhalten Ressourcen- und
Lifecyclegates. Die Installation startet oder konfiguriert keinen Hostdienst.

- Die CI-Matrix prüft CLI und Transaktionscode auf Windows, Linux und macOS.
- Eine verifizierte Installation aus öffentlichen Rezepten, native Installationspakete
  und Store-Vertrieb stehen aus. Der [Schnellstart](#schnellstart-und-cli-nutzung) beschreibt die derzeitige Sperre.
- Das Repository enthält Git-Tags. Auf der [Releases-Seite](https://github.com/open201miles/201miles-adaptive-installer/releases)
  ist kein Installer veröffentlicht. Änderungen am Quellcode stehen in [`CHANGELOG.md`](CHANGELOG.md).

---

## Mitmachen

Issues und Pull Requests sind willkommen. Vor einem PR bitte die Offline-Prüfungen laufen lassen:

```bash
pytest -ra -v
ruff check .
python -m compileall -q .
```

GitHub Actions prüft alle Tests, die nicht mit slow markiert sind, unter Linux, Windows und macOS mit Python 3.10 bis 3.13. Pull Requests laufen dort nur unter Linux und Windows, weil wenige macOS-Rechner verfügbar sind; die Maintainer prüfen sie auf dem eigenen Mac (Commit-Status `schleuse/mac`), `main` läuft auf allen dreien. In jeder OS/Python-Zelle sammelt ein Plan-Job das vollständige Modul tests/test_python_packages.py und teilt seine exakten Test-IDs deterministisch in sechs nicht leere Shards auf. Jeder Shard sammelt das Modul erneut und prüft die vollständige ID-Gleichheit sowie Run, Attempt, Commit, Modul- und pyproject-Hashes, Betriebssystem, Python- und pytest-Version, bevor er seine zugewiesenen IDs ausführt. Fehlende oder abweichende Pläne schlagen geschlossen fehl. Die Shard-Jobs behalten das Zeitlimit von 30 Minuten; höchstens zwölf Hosted Runner laufen gleichzeitig. Der schnelle Job lässt genau dieses Modul aus. Der bestehende `tests`-Check wartet auf alle Plan- und Shard-Jobs und schlägt fehl, wenn einer davon fehlschlägt oder abgebrochen wird; damit bleibt der bisherige Branch-Protection-Pflichtcheck wirksam. Die vorhandene Integrationstestsuite mit slow bleibt unverändert ein eigener Job unter Ubuntu und macOS (Python 3.12); unter Windows läuft von den langsamen Tests nur der Kaltstarttest der Python-Umgebung des Workspace (`tests/test_ocean_pyenv.py`), einmal im schnellen Matrix-Job (Python 3.12, Shard 0). Ruff und die Bytecode-Kompilierung laufen weiterhin im schnellen Matrix-Job.

Die Suite (360 Tests bestanden, 297 übersprungen; Überspringungen hängen an optionalen gepinnten Checkouts und dem Betriebssystem — gemessen unter Windows, 2026-10-04) läuft ohne Netzzugriff. Die Dokumentation wird auf Englisch und
Deutsch nebeneinander gepflegt (`README.md` / `README_de.md`, `CHANGELOG.md` / `CHANGELOG_de.md`);
bitte beide aktualisieren. Sicherheitsprobleme bitte über den Kanal unten melden, nicht als
öffentliches Issue.

---

## Verwandte Projekte

| Repository | Rolle |
|---|---|
| [`open201miles/201miles-bundles`](https://github.com/open201miles/201miles-bundles) | Rezeptschicht: Bundle-Manifeste und Kataloge, die hier konsumiert werden |
| [`ellmos-ai/bach`](https://github.com/ellmos-ai/bach) | mile200 (früher BACH), das ursprüngliche Gesamtsystem, aus dem der adaptive Installer hervorgeht |
| [`ellmos-ai/rinnsal`](https://github.com/ellmos-ai/rinnsal) | Schlanke lokale Agenten-Infrastruktur |
| [`open201miles/coma`](https://github.com/open201miles/coma) | Optionaler COMA-Sitzungsfallback für den Rollenstart, wenn die unified-gui-Konsole und task-master nicht verfügbar sind. |
| [`open201miles/policy-registry`](https://github.com/open201miles/policy-registry) | Maschinenlesbare Policies, Governance-Regeln und System-Gates |
| [`open201miles/system-explorer`](https://github.com/open201miles/system-explorer) | Systemweite Inspektion; Anbieter hinter `ocean inspect` |
| [`open201miles/sqlite-transit-sync`](https://github.com/open201miles/sqlite-transit-sync) | Konfliktfreie SQLite-Zustandsreplikation |
| [`open201miles/decision-clicker`](https://github.com/open201miles/decision-clicker) | Entscheidungsrouting mit Mensch in der Schleife |
| [`open201miles/memoryhooker`](https://github.com/open201miles/memoryhooker) | Sitzungskontext und Gedächtnis-Hooks für Agenten |
| [`open201miles/workflowhooker`](https://github.com/open201miles/workflowhooker) | Lebenszyklus-Hooks für Agenten-Workflows |
| [`open201miles/filecommander-mcp`](https://github.com/open201miles/filecommander-mcp) | Lokaler Dateisystem-MCP-Server |
| [`open201miles/codecommander-mcp`](https://github.com/open201miles/codecommander-mcp) | MCP-Server für Codeanalyse und Refactoring |
| [`open201miles/controlcenter-mcp`](https://github.com/open201miles/controlcenter-mcp) | MCP-Server für Werkzeugrouting und Profile |
| [`dev-bricks/DevCenter`](https://github.com/dev-bricks/DevCenter) | Modulare Entwicklerwerkzeuge und Workspace-Launcher |
| [`dev-bricks/CodeBox`](https://github.com/dev-bricks/CodeBox) | Sandbox und Snippet-Verwaltung |
| [`file-bricks/ExplorerPro`](https://github.com/file-bricks/ExplorerPro) | Dateiverwaltung und Verzeichnissynchronisation |
| [`doc-bricks/CleanMarkdown`](https://github.com/doc-bricks/CleanMarkdown) | Markdown-Bereinigung und Linkprüfung |

---

## Sicherheitsrichtlinie

Sicherheit und Datenintegrität unterliegen der verbindlichen Richtlinie in [`SECURITY.md`](SECURITY.md):
- **48-Stunden Reaktions-SLA**: Alle Sicherheitsmeldungen werden innerhalb von 48 Stunden bestätigt.
- **5-Werktage Triage-Zielfrist**: Detaillierte Auswirkungsanalyse und Behebungszeitplan innerhalb von 5 Werktagen.
- **Offizielle Sicherheitskontakte**:
  - `kontakt@lukas-geiger-ai.de`
- **Sicherheits-Advisories**: [GitHub Security Advisories](https://github.com/open201miles/201miles-adaptive-installer/security/advisories)

---

## Lizenz

Lizenziert unter der freien **MIT-Lizenz** ([`LICENSE`](LICENSE)).
Drittanbieter-Entwicklungswerkzeuge und deren Lizenzen sind in [`THIRD_PARTY_LICENSES.md`](THIRD_PARTY_LICENSES.md) dokumentiert.

---

## Pakettransaktionen für eine bestehende Python-Umgebung

`tools/python_packages.py` gehört zur vorhandenen mile201-Transaktionsengine. Die Operation
verwendet eine bestehende physische PEP405-Umgebung; sie legt keine Venv an und adoptiert
keinen Provider. Der Operator wählt die vertrauenswürdige Profilquelle über
`OCEAN_PYTHON_PROFILES_ROOT`. Anfragen binden nur `profile_id`, den rohen SHA-256 des Profils,
gepinntes Wheelmaterial und deklarierte Entry Points. Ziel und Artefaktwurzel stammen aus
diesem Profil. Das abgeleitete Venv-Installationsschema wird getrennt von den isolierten
Interpretermessungen ausgewiesen; Site-Hooks werden nicht importiert.

Die Planung prüft die Offline-Abhängigkeiten, vorhandene Dateieigentümer, Rückwärtsabhängigkeiten
und den Vorzustand. Apply verwendet eingefrorene, hashgeprüfte Wheelbytes. Verify misst physische
Distributionsmetadaten, RECORD, Provenienz und Entry Points, ohne Paketcode zu importieren.
Datei-, Archiv-, JSON- und Prozessausgaben werden begrenzt aufgenommen; Spezialdateien und
Identitätsdrift werden abgewiesen. Bestehende Editable-/Legacy-Distributionen sowie unvollständige
oder geteilte Eigentümerschaften stoppen die Operation. Eine native Editable-Umstellung braucht
einen eigenen Plan.

Standalone-CLI und konsumierender Installer verwenden denselben Venv-Mutex über die gesamte
Mutation und Journalfinalisierung. Der Installer konsumiert die verifizierten Original-Core-
Exports im selben Prozess. POSIX-Pip erbt dieselbe gesperrte Dateibeschreibung und hält die
Sperre auch nach dem Tod des Controllers. Unter Windows 10+ ist der Writer bereits bei der
Prozesserzeugung einem Kill-on-close-Job zugeordnet, bevor sein primärer Thread fortgesetzt
wird. Fehlende Kernelunterstützung stoppt den Paketwriter; es gibt keinen ungeschützten Fallback.

`--inspect-python-package-recovery` erfasst die aktuellen Plan-/Journal-/Profil-/Executor-/
Zielbindungen. `--reconcile-python-packages` kann einen vollständig gemessenen Nachzustand
finalisieren, ohne Pip erneut auszuführen. Ein partielles Apply oder unterbrochenes Rollback
braucht eine frische Recovery-CAS und den vorhandenen extern signierten Rollback-Grant des
aufrufenden Installers. Unbekannte Pfade bleiben ein Reparaturgate. Planungsbelege, Source-Review
und synthetische QA sind getrennt von Native-Apply, Freigabe, Grants und Laufzeitabnahme.
Installer-Bootstrap und Dienstumschaltung bleiben eigene Scopes.

## LLM-Kontext und Discovery

Für KI-Programmieragenten und automatisierte Discovery gibt es eine maschinenlesbare
Zusammenfassung mit Befehlsindex in [`llms.txt`](llms.txt).

## Portable Agentenstarter

`starters/windows/` enthält START, SYSTEM-AUDITOR, TICKET-MASTER, PINGPONG und MULTI-BOT als `.bat`-Dateien; `starters/posix/` enthält die Shell-Dateien. Das Wheel liefert sie unter `share/open-ocean/starters/` mit. Sie verwenden das vorhandene TASKPLAN-Startcenter und die Rollenverträge der Module. Zuerst die geprüfte TASKPLAN-Version mit Startcenter und die optionalen Rollenmodule installieren. Die Dateien setzen keine persönlichen Pfade, Konten, Modelle oder erweiterten Berechtigungen. Die Installation registriert oder startet keine Hintergrundjobs. START öffnet die Rollenauswahl. PingPong benötigt einen ausdrücklichen Sync-Root und eigenen Slot und unterstützt seine geprüften Codex-/Claude-Adapter. MULTI-BOT verwendet das öffentliche githubbot-core-Paket. Für Vorschauen `--dry-run --provider codex` übergeben; fehlende Module liefern einen Installationshinweis.


## Pakettests & Deterministisches Sharding

Damit jede CI-Matrix-Zelle deutlich unter dem Job-Timeout von 20 Minuten bleibt (`#2195`, `#3494`, `#3495`), nutzt die Testsuite ein zustandsfreies deterministisches Shard-Verfahren (`K = 4`):

```text
shard(nodeid) = int(sha256(nodeid)[:8], 16) % K
```

Einen einzelnen Shard lokal reproduzieren:

```bash
python -m pytest -q -m "not slow" --shard-index=0 --shard-count=4
```
