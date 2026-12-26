# Python-Umgebung eines Arbeitsbereichs prüfen

[English](python-dependency-check.md) · [Host-Optionen](host-options_de.md)

Verwende die Lockdatei für die gewählte Python-Version, Plattform und das Profil. Erfasse jede erforderliche Laufzeitabhängigkeit mit exakter Version und SHA-256, auch indirekte Abhängigkeiten lokal gebauter Module. Ein Desktop-Profil kann zusätzliche Pakete benötigen. Für eine Offline-Installation gib die passenden Wheels mit `--wheelhouse` an.

Nach der Prüfung der festgelegten Versionen und Modulbelege führen `ocean env --apply` und `ocean env --verify` im Python-Interpreter des Arbeitsbereichs `pip check` aus. Die Prüfung liest lokale Paketmetadaten und lädt oder installiert keine Pakete. Bei Vorschau und regulärer Zustandsabfrage entfällt sie. Ein alter Beleg allein bestätigt diese Prüfung noch nicht. Verwende daher bei einer bestehenden Umgebung zunächst ausdrücklich `--verify`.

Schlägt die Prüfung fehl, endet der Befehl mit Exitcode 4. Bei einer fehlgeschlagenen Verifikation bleibt der bisherige Beleg unverändert. Der Installer verwirft eine fehlgeschlagene neue Umgebung und versucht beim Neuaufbau für geänderte Module, die vorherige Umgebung wiederherzustellen. Zur lokalen Diagnose einer erhaltenen Umgebung verwende deren Interpreter mit `-I -B -m pip --isolated --disable-pip-version-check --no-input check`. Behalte diese Ausgabe für dich. Korrigiere Lockdatei und Wheel-Verzeichnis gemeinsam und bereite das Update mit dem passenden Rezept vor. Installiere in einer verwalteten Umgebung keine einzelnen Pakete nach.

Die Offline-Tests in `tests/test_ocean_pyenv.py` prüfen vollständige synthetische Server- und Desktop-Profile, eine inkompatible indirekte Abhängigkeit, ein ausgelassenes Paket trotz vorhandenem Wheel und die Wiederherstellung bei einer fehlenden Modulabhängigkeit. Die Prüfung erfasst deklarierte Abhängigkeiten. Teste die gewählte Rollen- oder Desktop-Funktion zusätzlich.
