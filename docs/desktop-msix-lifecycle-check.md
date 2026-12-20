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

Der Prüfeinstieg installiert kein Zertifikat und ändert keine Rechte. Beides
muss vorher geschehen sein.

## Was im Ergebnis steht

| Feld | Bedeutung |
|---|---|
| `status` | `passed`, `verified` (nur geprüft) oder `held` |
| `windows` | Version und Edition. `Server…` ist kein Beleg für Windows 11. |
| `runtime_generation_changes` | Ob B eine andere mile201-Version enthält als A |
| `steps` | Je Paket: Start bestätigt, Sekunden bis zur Bereitschaft, sauber beendet |
| `data.location` | Erwartet ist `package`: Die Daten liegen im `LocalState` des Pakets. `redirected`: Windows hat Schreibzugriffe auf `AppData` in den Paketordner umgeleitet. `profile`: Sie liegen im normalen `AppData`. |
| `data.kept_after_update` | Ob B mit derselben Datenbank startet wie A |
| `data.kept_after_uninstall` | Ob die Datenbank nach dem Entfernen noch da ist |

Pfade, Ports und Zugangsdaten stehen nicht im Ergebnis.

Enthält B eine andere mile201-Version, lehnt die Laufzeit den vorhandenen
Arbeitsordner bisher ab, und der Ablauf endet mit `held`. Dafür fehlt noch der
Update-Weg für den Arbeitsordner. Ein Paar mit gleicher mile201-Version und
höherer Paketversion lässt sich vollständig prüfen.

## Prüflauf auf GitHub

Der Workflow `Desktop MSIX check` (`.github/workflows/desktop-msix.yml`) startet
nur von Hand. Er baut zwei Testpakete aus den festgelegten öffentlichen Ständen,
signiert sie mit einem Zertifikat, das nur in diesem Lauf existiert, prüft den
ganzen Ablauf und führt das Windows App Certification Kit aus. Er benutzt nie die
Store-Identität.

Im Artefakt `desktop-msix-protocol` liegen nur Protokolle mit Prüfsummen, keine
Pakete. Der Lauf nutzt Windows Server und ist kein Beleg für Windows 11.
