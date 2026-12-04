# Dokumentation: CONUS Datenverfügbarkeit & Räumliches Matching

Diese Dokumentation erklärt die Funktionsweise der drei Analyse-Skripte sowie die Bedeutung der Status- und Fehlermeldungen während der Abfragen.

---

## 1. Bedeutung der Meldungen bei `birdweather_check_conus.py`

### A. Was bedeuten die „Fehler“ im Fortschritts-Log?
Wenn während des Laufs z. B. `[10/450] Batches fertig, 3 Fehler` angezeigt wird, bedeutet das **nicht**, dass das Skript abstürzt, sondern dass einzelne Stationen vom Server nicht beantwortet werden konnten:

1. **GraphQL-Komplexitäts- oder Timeout-Limits:** Das Skript bündelt mehrere Stationen und Hunderte Tage in einem Request. Wird die Anfrage dem BirdWeather-Server zu groß, lehnt er den Batch ab. Das Skript halbiert den Stapel daraufhin automatisch (`run_batch`), bis nur noch einzelne Stationen abgefragt werden.
2. **Defekte/unvollständige Stations-Datensätze in der API:** Bei manchen Stationen sind in der BirdWeather-Datenbank Pflichtfelder (wie `timezone` oder Sensor-Metadaten) `null` oder inkonsistent. Fragt man diese Station ab, wirft der GraphQL-Server einen internen Fehler für genau diese Station.
3. **Rate-Limiting / Netzwerk-Hänger:** Kurzzeitige HTTP-`429`- oder `502/504`-Antworten, die nach den Wiederholungsversuchen (`retries=2`) noch fehlschlagen.

> **Wichtig:** Betroffene Stationen werden **nicht** in den Zwischenspeicher (`check_cache.jsonl`) geschrieben. Wenn du denselben Befehl später noch einmal startest, werden ausschließlich diese fehlgeschlagenen Stationen erneut versucht.

### B. Was bedeutet `2,574,531 außerhalb Betriebsspanne übersprungen`?
Die BirdWeather-API liefert in den Stations-Metadaten für jede Station bereits den Zeitstempel der allerersten (`earliestDetectionAt`) und der allerletzten Aufzeichnung (`latestDetectionAt`).

* **Ohne Optimierung:** Das Skript müsste für eine Station, die erst im Juli 2025 aufgebaut wurde, trotzdem jeden Tag ab dem 01.01.2024 einzeln beim Server abfragen – und würde 550-mal die Antwort `0` erhalten.
* **Mit Optimierung (`--span-buffer-days 30`):** Alle Stichprobentage, die mehr als **30 Tage vor** `earliestDetectionAt` oder mehr als **30 Tage nach** `latestDetectionAt` liegen, werden lokal sofort als `0` (nicht aktiv) verbucht, ohne einen API-Request zu senden.
* **Der Effekt:** Über 2,57 Millionen unnötige Einzelabfragen wurden eingespart. Der 30-Tage-Puffer stellt dabei sicher, dass Umweltsensordaten (`aqi`, `eco2`, `tvoc`) auch dann erfasst werden, wenn ein Gerät bereits einige Wochen vor seiner ersten Vogel-Detection in Betrieb war.

---

## 2. Überblick über die drei Skripte

Die Pipeline ist in drei aufeinander aufbauende Schritte gegliedert:

```text
[1. birdweather_check_conus.py] ──► birdweather_conus_stations_summary.csv ──┐
                                                                             ├──► [3. geomatch.py] ──► Beste Stationspaare
[2. airnow_check_conus.py]      ──► airnow_conus_stations_summary.csv      ──┘
```

### Skript 1: `birdweather_check_conus.py` (BirdWeather PUC)
* **Zweck:** Ermittelt die zeitliche Verfügbarkeit der Luftqualitätsvariablen (`aqi`, `eco2`, `tvoc`) aller BirdWeather-PUC-Stationen im US-Festland (CONUS) ab 2024.
* **Funktionsweise:**
  * Lädt alle PUC-Stationen und filtert geografisch auf CONUS (ohne Alaska, Hawaii, Kanada, Mexiko).
  * Nutzt ein **saisonales Stichprobenraster**: Dichte Abfragen in den relevanten Monaten (`--fire-months`, z. B. März–Oktober) und gröbere Abstände in der Nebensaison (`--off-step`).
  * Bündelt viele Tage und Stationen in kompakten GraphQL-Queries und speichert jeden Fortschritt sofort in `check_cache.jsonl` (Resume-fähig).
* **Ausgaben:**
  * `birdweather_conus_stations_summary.csv`: Erster/letzter Datenpunkt, Gesamtverfügbarkeit, Verfügbarkeit innerhalb der aktiven Betriebsspanne (`availability_active_span_pct`) sowie Verfügbarkeit in der Hauptsaison je Variable.
  * `birdweather_conus_gaps.csv`: Chronologisches Protokoll aller Datenlücken, getrennt nach *vor Inbetriebnahme* (`leading`), *nach Abschaltung* (`trailing`) und *echten Ausfällen während des Betriebs* (`internal`).

### Skript 2: `airnow_check_conus.py` (EPA AirNow Referenzstationen)
* **Zweck:** Prüft die Datenverfügbarkeit behördlicher Referenzstationen in CONUS für `PM2.5`, `PM10` und `OZONE` ($O_3$).
* **Funktionsweise:**
  * Nutzt die Eigenschaft der AirNow-API, pro stündlichem Snapshot (`startDate == endDate`, z. B. `14:00 UTC` ≈ 07:00 Uhr Ortszeit Westküste) **alle aktiven CONUS-Stationen gleichzeitig** in einem einzigen API-Call zu liefern.
  * Hält automatisch das API-Limit von 500 Calls/Stunde über ein gleitendes Zeitfenster ein und speichert jeden Snapshot in `airnow_conus_cache.jsonl`.
  * Unterstützt über `--dense` und `--from-summary` eine nachträgliche Verdichtung (z. B. 2–3 Tageszeiten statt einer) für vorselektierte Stationen.
* **Ausgaben:**
  * `airnow_conus_stations_summary.csv`: Aktive Parameter je Station, erster/letzter Zeitstempel, Verfügbarkeitsquoten und Anzahl/Dauer interner Ausfälle.
  * `airnow_conus_gaps.csv`: Detaillierte Liste aller Ausfallzeiträume je Station und Schadstoff.

### Skript 3: `geomatch.py` (Räumliches & zeitliches Matching)
* **Zweck:** Verknüpft die vorselektierten BirdWeather-PUC-Stationen mit den nächstgelegenen zuverlässigen AirNow-Referenzstationen.
* **Funktionsweise:**
  * Filtert beide Summary-Tabellen auf Stationen oberhalb einer Mindestverfügbarkeit (`--min-puc-avail`, `--min-airnow-avail`).
  * Berechnet die exakte Luftlinien-Distanz (Haversine-Formel) innerhalb eines Suchradius (`--max-dist-km`, z. B. 30–50 km).
  * Prüft zwingend die **zeitliche Überlappung** (`--min-overlap-days`): Zwei benachbarte Stationen werden nur gematcht, wenn sie auch tatsächlich im selben Zeitraum aktiv Daten geliefert haben.
* **Ausgaben:**
  * `puc_airnow_best_pairs.csv`: Eine kompakte Zeile pro gematchter PUC-Station mit der jeweils nächsten AirNow-Station insgesamt sowie getrennt nach dem nächsten Nachbarn für `PM2.5`, `PM10` und `OZONE`.
  * `puc_airnow_matches.csv`: Alle gültigen Stationspaare (bis `--top-k` Nachbarn je PUC) inklusive Distanz, Überlappungszeitraum und Einzelverfügbarkeiten für die Detailauswahl.