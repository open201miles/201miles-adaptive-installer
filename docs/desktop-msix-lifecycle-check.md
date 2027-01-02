# Signiertes MSIX prüfen: installieren, starten, aktualisieren, entfernen

`tools/msix_lifecycle_check.py` prüft zwei signierte MSIX-Pakete derselben
Testanwendung. Paket B hat eine höhere Paketversion als A. Name, Publisher,
Architektur und App-ID stimmen überein. Die SHA-256-Werte der fertig
signierten Dateien kommen aus einer separaten Quelle.

## Nur prüfen

```powershell
python -m tools.msix_lifecycle_check `
  --package-a $signedA --sha256-a $hashA `
  --package-b $signedB --sha256-b $hashB `
  --fixture-name OPEN201.UpdateFixture --publisher $expectedPublisher `
  --signtool $signToolExe
```

Dieser Aufruf liest beide Pakete und prüft ihre Signatur mit SignTool. Er
ändert nichts. Ist ein Paket unsigniert oder vertraut Windows der Signatur
nicht, endet er mit Exit 2.

## Store-Angaben separat prüfen

Der Paketzyklus akzeptiert ausschließlich die Testidentität. Für den Store
prüft `tools/store_readiness.py` den Paketnamen, den Herausgeber und seinen
Anzeigenamen. Platzhalter und Fixture-Angaben sperren die Freigabe. Zusätzlich
muss die Zuweisung im Partner Center ausdrücklich bestätigt sein.
Datenschutz und Support benötigen jeweils eine vollständige HTTPS-Adresse
ohne eingebettete Anmeldedaten. Die Prüfung ruft keine Website auf und kann
die Zuweisung im Partner Center nicht selbst nachweisen. Maßgeblich ist
`package_ready_for_review`. Die Anzahl der 15 Einzelprüfungen allein genügt
nicht. `review_blockers` benennt fehlgeschlagene Prüfungen und die zusätzlichen
Voraussetzungen für den Anzeigenamen des Herausgebers, den Supportlink, die
Identitätsbestätigung und den WACK-Gesamtbefund. Die Einreichung benötigt
weiterhin eine eigene Freigabe.

Für den Desktop müssen `target_device_family` und `run_full_trust` aus dem
Manifest sowie `windows_subsystem` und `embeds_legacy_astro_copy` aus den
Paketangaben ausdrücklich vorliegen. Die Versionsprüfung verwendet dieselbe
Funktion wie der Paketbau. Der Programmpfad muss relativ sein und mit einem
Dateinamen auf `.exe` enden. Erst der Paketbau bestätigt, dass die Datei im
Paket existiert und zur Zielarchitektur passt.

Die Metadatenprüfung zählt ein bis zehn PNG-Dateinamen. Die
[Desktop-Vorgaben für Screenshots](https://learn.microsoft.com/en-us/windows/apps/publish/publish-your-app/msix/screenshots-and-images)
sind vor der Einreichung an den echten Bildern zu prüfen. Die Prüfung der
Namen liest keine Dateien. Aufnahmen der gesamten Testmaschine gehören zum
Prüfprotokoll und sind keine fertigen Produktbilder.

### Ergebnis des Windows App Certification Kit einordnen

Gesamtergebnis und Einzelbefunde des vollständigen Durchlaufs zusammen
aufbewahren. Ein Gesamt-PASS kann einen optionalen Einzelbefund enthalten.
Beim Test „Blocked executables“ die genannten Komponenten und die betroffenen
Windows-Varianten anhand der
[Desktop-Bridge-Prüfungen von Microsoft](https://learn.microsoft.com/en-us/windows/uwp/debug-test-perf/windows-desktop-bridge-app-tests)
prüfen. Ein PASS belegt keine Unterstützung von Windows 10 S. Ein ausgelassener
WACK-Durchlauf zählt auch bei einem erfolgreichen Start des Pakets als ungeprüft.

## Den ganzen Ablauf prüfen

Mit `--apply --target-host <Rechnername>` installiert der Aufruf die Pakete
wirklich. Er tut das nur unter diesen Bedingungen:

- Der Rechnername stimmt, und der Paketname beginnt mit `OPEN201.` und enthält
  `Fixture`. Die echte Store-Identität lehnt er ab.
- Das Windows-Konto hat noch keine Daten der App und keine Registrierung der
  Testanwendung.
- Die Sitzung ist interaktiv und darf `Get-AppxPackage -AllUsers` lesen. Dafür
  sind Administratorrechte nötig.

Ablauf: A installieren, über Windows starten, Bereitschaft prüfen, Fenster
schließen, auf B aktualisieren, wieder starten und schließen, entfernen. Vor
jedem Schritt prüft er, dass die Registrierung noch seine eigene ist. Nach dem
Schließen müssen beide lokalen Ports zu sein. Eine fremde oder veränderte
Registrierung lässt er unberührt.

Nach dem Schließen von A legt der Prüfer über `Mile201DB.set_kv` einen
zufälligen Prüfwert an und liest ihn zurück. Er verwendet nur die Datenbank
im eigenen `LocalState` der frischen Fixture. Der Paketpfad stammt aus dem
geprüften Windows-Prozess. Der Prüfer gleicht die Registrierung, die
Paketdateien und den Host mit dem signierten Paket ab. Nach dem Schließen
von B muss `Mile201DB.get_kv` denselben Wert in derselben Datei finden.
Bei einem Wechsel von Speicherort oder Datei, einem fehlenden Wert oder
einer nicht prüfbaren Laufzeit endet der Versuch mit `held` und Exit 2.
Es gibt keine Geräteanmeldung. Prüfschlüssel und Wert erscheinen weder
im Bericht noch in der Befehlszeile.

Die Anwendung startet in beiden Versionen über die registrierte Windows-App
und verwendet ihren eingebetteten Interpreter. Die Datenprüfung danach läuft
in einem getrennten Prozess mit dem Python des Prüfprogramms im isolierten
Modus. Der Prozess verifiziert erneut die Prüfsumme des installierten
Hostarchivs und lädt daraus die Datenbankschnittstelle samt ihren
Abhängigkeiten. Er startet weder ein zweites Anwendungsfenster noch einen
Webdienst. Die Herkunft der geladenen Hostmodule muss mit dem Archiv
übereinstimmen. Eine unklare Rückmeldung bricht die Prüfung ab.

Der Prüfeinstieg installiert kein Zertifikat und ändert keine Rechte. Beides
muss vorher geschehen sein.

## Was im Ergebnis steht

| Feld | Bedeutung |
|---|---|
| `status` | `passed`, `verified` (nur geprüft) oder `held` |
| `windows` | Version und Edition. `Server…` ist kein Beleg für Windows 11. |
| `runtime_generation_changes` | Ob B eine andere mile201-Version enthält als A |
| `steps` | Je Paket: Start bestätigt, Sekunden bis zur Bereitschaft, Schemaversion der Datenbank, sauber beendet |
| `data.location` | Erwartet ist `package`: Die Daten liegen im `LocalState` des Pakets. `redirected`: Windows hat Schreibzugriffe auf `AppData` in den Paketordner umgeleitet. `profile`: Sie liegen im normalen `AppData`. |
| `steps[].record_probe` | `isolated-client-installed-host-api` kennzeichnet die separate Prüfung mit der installierten Hostversion. |
| `data.kept_after_update` | Ob B dieselbe Datenbank und den Prüfwert von A erhalten hat |
| `data.kept_after_uninstall` | Ob die Datenbank nach dem Entfernen noch da ist |

Pfade, Ports und Zugangsdaten stehen nicht im Ergebnis.

B muss die höhere Paketversion haben. Enthält es auch eine andere mile201-Version,
prüft der Ablauf zugleich den Update-Weg aus
[`desktop-public-runtime.md`](desktop-public-runtime.md#update-der-installierten-app).

## Prüflauf auf GitHub

Der Workflow `Desktop MSIX check` (`.github/workflows/desktop-msix.yml`) startet
nur von Hand. Er baut zwei Testpakete aus den festgelegten öffentlichen Ständen,
signiert sie mit einem Zertifikat, das nur in diesem Lauf existiert, prüft den
ganzen Ablauf und führt das Windows App Certification Kit aus. Die Store-Identität
benutzt er nur, wenn du `store` einschaltest (siehe unten).

Im Artefakt `desktop-msix-protocol` liegen nur Protokolle mit Prüfsummen und
Bildschirmfotos, keine Pakete. Die Fotos entstehen während des Ablaufs alle fünf
Sekunden. Sieh nach, ob mile201 mit dem Hinweis zur Anmeldung zu sehen ist: Das
prüft der Ablauf nicht selbst. Auf `windows-11-arm` verdeckt ein
Einrichtungsfenster von Windows die App, dort helfen die Fotos nicht.

Beim Start wählst du den Rechner:

- `windows-latest` ist Windows Server und kein Beleg für Windows 11.
- `windows-11-arm` ist Windows 11 auf Arm64. Das x64-Paket läuft dort in
  Emulation. Das belegt den Ablauf unter Windows 11, nicht das Verhalten auf
  einem x64-Prozessor. Das Windows App Certification Kit fehlt dort und läuft
  deshalb nur auf `windows-latest`.

Ohne weitere Angabe enthalten beide Pakete dieselbe mile201-Version. Mit
`previous` nennst du einen älteren Commit dieses Repositorys. Das erste Paket
entsteht dann aus dessen Quellbindung, das zweite aus der aktuellen. So prüfst du
ein echtes Update samt Umstellung der Datenbank. Die Windows-Hülle ist in beiden
Paketen dieselbe.

### Store-Paket

Mit `store` baut der Ablauf statt der beiden Testpakete ein Paket 1.0.0.0 mit der
Identität aus `packaging/windows-store/AppxManifest.xml`. Auf dem Rechner von
GitHub signiert er eine Kopie und benutzt sie wie jemand, der die App zum ersten
Mal öffnet (`tools/store_package_check.py`):

1. App installieren und starten. Die Startseite muss ohne Anmeldung erscheinen.
2. Eine Notiz anlegen, solange noch kein Modell gewählt ist.
3. Im Chat ein Modell wählen, eine Frage stellen und die Antwort abwarten. Das
   Modell `llama3.2:1b` läuft dafür in Ollama auf demselben Rechner.
4. App schließen und wieder starten. Notiz, Gespräch und Modellwahl müssen noch da sein.
   Drei Agenten und fünf Aufgaben eines erfundenen Büchertauschs füllen die Seiten für die Fotos.
5. App entfernen. Danach folgt das Windows App Certification Kit.

`store.json` im Protokoll enthält die Antwort des Modells, dazu kommen
Bildschirmfotos der wichtigsten Seiten. Besteht das Paket auf `windows-latest` alle Schritte, liegt die
unsignierte Datei 14 Tage im Artefakt `mile201-store-package`. Der Store nimmt sie
unsigniert an und signiert sie selbst. Der Ablauf reicht nichts ein.
