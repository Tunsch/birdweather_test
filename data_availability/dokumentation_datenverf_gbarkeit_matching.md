# Dokumentation: CONUS Datenverfügbarkeit & Räumliches Matching

Diese Dokumentation erklärt die Funktionsweise der vier Analyse-Skripte sowie die Bedeutung der Status- und Fehlermeldungen während der Abfragen.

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

## 2. Überblick über die Pipeline (vier Skripte)

Die Pipeline ist in vier aufeinander aufbauende Schritte gegliedert:

```
[1. birdweather_check_conus.py] ──► summary + check_cache.jsonl ────────┐
                                                                       ├──► [3. geomatch.py] ──► puc_airnow_matches.csv ──┐
[2. airnow_check_conus.py]      ──► summary + airnow_conus_cache.jsonl ┘                                                  ├──► [4. pair_season_overlap.py] ──► Mehrjahres-Bestenliste
                                                                                (inkl. beider Caches) ────────────────────┘
```

### Skript 1: `birdweather_check_conus.py` (BirdWeather PUC)

* **Zweck:** Ermittelt die zeitliche Verfügbarkeit der Luftqualitätsvariablen (`aqi`, `eco2`, `tvoc`) und optional der Vogel-Detections aller BirdWeather-PUC-Stationen im US-Festland (CONUS) ab 2024.
* **Funktionsweise:**
  * Lädt alle PUC-Stationen und filtert geografisch auf CONUS (ohne Alaska, Hawaii, Kanada, Mexiko).
  * Nutzt ein **saisonales Stichprobenraster**: Dichte Abfragen in den relevanten Monaten (`--fire-months`, z. B. März–Oktober) und gröbere Abstände in der Nebensaison (`--off-step`).
  * Bündelt viele Tage und Stationen in kompakten GraphQL-Queries und speichert jeden Fortschritt sofort in `check_cache.jsonl` (Resume-fähig).
* **Ausgaben:**
  * `birdweather_conus_stations_summary.csv`: Erster/letzter Datenpunkt, Gesamtverfügbarkeit, Verfügbarkeit innerhalb der aktiven Betriebsspanne (`availability_active_span_pct`) sowie Verfügbarkeit in der Hauptsaison je Variable.
  * `birdweather_conus_gaps.csv`: Chronologisches Protokoll aller Datenlücken (`leading`, `trailing`, `internal`).

### Skript 2: `airnow_check_conus.py` (EPA AirNow Referenzstationen)

* **Zweck:** Prüft die Datenverfügbarkeit behördlicher Referenzstationen in CONUS für `PM2.5`, `PM10` und `OZONE` ($O_3$).
* **Funktionsweise:**
  * Nutzt die Eigenschaft der AirNow-API, pro stündlichem Snapshot (`startDate == endDate`, z. B. `14:00 UTC` ≈ 07:00 Uhr Ortszeit Westküste) **alle aktiven CONUS-Stationen gleichzeitig** in einem einzigen API-Call zu liefern.
  * Hält automatisch das API-Limit von 500 Calls/Stunde über ein gleitendes Zeitfenster ein und speichert jeden Snapshot in `airnow_conus_cache.jsonl`.
  * Unterstützt über `--dense` und `--from-summary` eine nachträgliche Verdichtung für vorselektierte Stationen.
* **Ausgaben:**
  * `airnow_conus_stations_summary.csv`: Aktive Parameter je Station, erster/letzter Zeitstempel, Verfügbarkeitsquoten und Anzahl/Dauer interner Ausfälle.
  * `airnow_conus_gaps.csv`: Detaillierte Liste aller Ausfallzeiträume je Station und Schadstoff.

### Skript 3: `geomatch.py` (Räumliches & zeitliches Matching)

* **Zweck:** Verknüpft die vorselektierten BirdWeather-PUC-Stationen mit den nächstgelegenen zuverlässigen AirNow-Referenzstationen.
* **Funktionsweise:**
  * Filtert beide Summary-Tabellen auf Stationen oberhalb einer Mindestverfügbarkeit (`--min-puc-avail`, `--min-airnow-avail`).
  * Berechnet die exakte Luftlinien-Distanz (Haversine-Formel) innerhalb eines Suchradius (`--max-dist-km`, z. B. 50 km) und prüft die grobe Überlappung der Betriebszeiträume (`--min-overlap-days`).
* **Ausgaben:**
  * `puc_airnow_best_pairs.csv`: Kompakte Zeile pro PUC-Station mit der nächsten AirNow-Station insgesamt sowie getrennt nach `PM2.5`, `PM10` und `OZONE`.
  * `puc_airnow_matches.csv`: Alle gültigen Stationspaare (bis `--top-k` Nachbarn je PUC) – dient als Kandidatenpool für Schritt 4.

### Skript 4: `pair_season_overlap.py` (Fokusmonate & Mehrjahres-Analyse)

* **Zweck:** Bewertet die exakte **tagesgleiche Überlappung** jedes Stationspaares (PUC + AirNow `PM2.5`) getrennt nach Fokus-Blöcken (**Brutzeit** und **Feuersaison**) über mehrere Jahre hinweg (`2024`, `2025`, `2026`).
* **Funktionsweise:**
  * Arbeitet **komplett offline** auf den bereits gespeicherten `.jsonl`-Caches von BirdWeather und AirNow.
  * Ein Stichprobentag zählt nur dann als gültig, wenn **gleichzeitig**:
    1. auf der PUC-Station **alle drei** Umweltwerte (`aqi`, `eco2`, `tvoc`) **und** mindestens eine Vogel-Detection (`detections > 0`) vorliegen, und
    2. auf der gepaarten AirNow-Station am selben Tag ein `PM2.5`-Wert gemessen wurde.
  * Wertet getrennt für **Brutzeit** (`--breed-months`, Standard: `3 4 5 6`), **Feuersaison** (`--fire-months`, Standard: `7 8 9 10`) und kombiniert aus, welche Jahre (`2024–2026`) den Schwellenwert (`--min-year-avail`, Standard: `90 %`) erreichen.
  * **Ausweich-Nachbarn:** Prüft alle AirNow-PM2.5-Stationen aus `puc_airnow_matches.csv` im Suchradius. Fällt die allernächste Station (Rang 1) in einem Jahr aus, wählt das Skript automatisch eine etwas weiter entfernte Station (Rang 2+), sofern diese über 2–3 Jahre stabil durchläuft.
* **Konfiguration:** Alle Parameter (Monatsblöcke, Jahre, Schwellenwert, Suchradius) lassen sich bequem über eine JSON-Datei (`--config overlap_config.json`) oder direkt per CLI-Flags steuern.
--min-checked-days (Standard: 15) legt fest, wie viele gemeinsam abgefragte Stichprobentage (puc_checked & airnow_checked) in einem Monatsblock und Jahr mindestens vorhanden sein müssen, damit dieses Jahr überhaupt bewertet wird.
* **Ausgaben:**
  * `pair_season_multiyear_2plus_yrs.csv`: Gefilterte Bestenliste aller PUC-Stationen, die in mindestens 2 Jahren (`2024–2026`) den Verfügbarkeits-Schwellenwert erreichen.
  * `pair_season_best_per_puc.csv`: Das jeweils beste PM2.5-Stationspaar für jede untersuchte PUC-Station (inkl. Kennzeichnung `used_fallback_neighbor`, falls nicht Rang 1 gewählt wurde).
  * `pair_season_all_candidates.csv`: Vollständige Auswertungstabelle aller geprüften PUC–AirNow-Kombinationen mit Jahreswerten (`breed_2024_pct`, `fire_2024_pct`, usw.).