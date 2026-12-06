# bApp Berichtsheft – lokale Version

Lokale Variante der bApp: läuft ohne Server, Docker oder Benutzerverwaltung unter **Windows und Linux**.
Die Oberfläche läuft im Browser, das Backend als kleiner lokaler Server (nur `127.0.0.1`).

Alle Daten (Nachweise, Abteilungen, Profil inkl. Signatur) liegen in **einer JSON-Datei**. Liegt diese
Datei in einem gemeinsamen bzw. synchronisierten Ordner, können mehrere Rechner damit arbeiten.

## Starten

Voraussetzung: [Python](https://www.python.org/downloads/) 3.10 oder neuer.

| System  | Start                                    |
| ------- | ---------------------------------------- |
| Windows | Doppelklick auf `start.bat`              |
| Linux   | `./start.sh` (ggf. vorher `sudo apt install python3-venv`) |

Beim ersten Start wird automatisch eine virtuelle Umgebung eingerichtet (`.venv`). Danach öffnet sich der
Browser. Beim allerersten Start fragt die App nach der Datei: **vorhandene Datei öffnen** oder **neue Datei
anlegen**. Die gewählte Datei wird pro Rechner gemerkt.

Optionen: `start.bat --port 9000`, `--no-browser`, `--file PFAD`. Beenden über das Menü
(Zahnrad → *Anwendung beenden*) oder durch Schließen des Konsolenfensters.

## Funktionen

* Dashboard: aktueller Nachweis, fehlende Nachweise (nach Intervall täglich/wöchentlich/monatlich), letzte Nachweise, Statistik
* Nachweise: anlegen, bearbeiten, Textsuche, Status- und erweiterte Filter, Abschließen (eingereicht bei / unterschrieben), Mehrfachauswahl
* Abteilungen, Papierkorb (wiederherstellen, endgültig löschen, leeren)
* Profil: Name, Ausbildungsbeginn, Intervall, Signatur + Ort, Standard-PDF-Modus
* **PDF-Export in zwei Modi** – einzeln, für die Auswahl oder alle gefilterten Nachweise:
  * **A4-Seiten**: jeder Nachweis beginnt auf einer neuen Seite; lange Texte werden zeilengenau umbrochen,
    Folgeseiten bekommen eine Kopfzeile „(Fortsetzung)“ und „Seite x von y“, der Unterschriftenblock wird nie geteilt.
  * **Endlos**: eine durchgehende Seite pro Nachweis, genau so lang wie der Inhalt.
  * Beim Schreiben zeigt ein Hinweis, wie viele A4-Seiten der Nachweis belegt.
* **Import aus der alten bApp** (Einstellungen → Import): SQLite-Datenbank (`db/db.sqlite3`) oder JSON-Backup
  (`manage.py dumpdata`). Benutzer auswählen, Profil und Papierkorb optional; ein erneuter Import erzeugt keine Duplikate.
  Wird die Datenbank im Originalordner gewählt, wird auch die Signatur aus `media/` übernommen.

## Synchronisation mehrerer Rechner

Auf jedem Rechner dieselbe Datei öffnen (Netzlaufwerk, Nextcloud, OneDrive, Dropbox, Syncthing …).

* Jede Änderung wird sofort als kurze Transaktion geschrieben: Sperrdatei (`<datei>.lock`) anlegen, Datei
  neu einlesen, Änderung anwenden, atomar ersetzen. Änderungen anderer Rechner werden dadurch nie überschrieben.
* Andere Rechner übernehmen Änderungen automatisch (Abfrage alle 3 Sekunden).
* Wird derselbe Nachweis gleichzeitig bearbeitet, erkennt die App den Konflikt beim Speichern und fragt, welche Version gilt.
* Legt ein Sync-Dienst eine Konfliktkopie an (`… (conflicted copy) ….json`, `….sync-conflict-….json`), zeigt die App
  einen Hinweis; die Kopie lässt sich unter *Datei & Synchronisation* zusammenführen (neueste Version je Eintrag gewinnt,
  endgültig gelöschte Einträge bleiben gelöscht).
* Vor der ersten Änderung eines Tages wird lokal eine Sicherung angelegt (14 Tage):
  Windows `%APPDATA%\bApp-Berichtsheft\backups`, Linux `~/.config/bapp-berichtsheft/backups`.

Hinweis: Bei Cloud-Diensten, die nur verzögert synchronisieren, können zwei Rechner, die *offline* gleichzeitig
arbeiten, Konfliktkopien erzeugen – diese werden wie oben beschrieben zusammengeführt.

## Entwicklung

```sh
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt   # Windows: .venv\Scripts\pip
.venv/bin/python -m pytest
.venv/bin/python -m berichtsheft --no-browser
```

Aufbau:

| Datei                      | Inhalt                                                         |
| -------------------------- | -------------------------------------------------------------- |
| `berichtsheft/store.py`    | Datei-Speicher: Sperre, atomares Schreiben, Revisionen, Merge  |
| `berichtsheft/logic.py`    | Validierung, Intervalle, aktuelle/fehlende Nachweise           |
| `berichtsheft/pdf.py`      | PDF-Erzeugung (ReportLab), A4- und Endlos-Modus                |
| `berichtsheft/importer.py` | Import aus der alten Django-App                                |
| `berichtsheft/app.py`      | JSON-API (Flask)                                               |
| `berichtsheft/static/`     | Oberfläche (Bootstrap, Vanilla JS)                             |
