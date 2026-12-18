# Dokumentation: CONUS Datenverfügbarkeit & Räumliches Matching

Diese Dokumentation erklärt die Funktionsweise der vier Analyse-Skripte, den schrittweisen Selektions-Funnel sowie die Bedeutung der Status- und Fehlermeldungen während der Abfragen.

## 1. Bedeutung der Meldungen bei `birdweather_check_conus.py`

### A. Was bedeuten die „Fehler“ im Fortschritts-Log?

Wenn während des Laufs z. B. `[10/450] Batches fertig, 3 Fehler` angezeigt wird, bedeutet das **nicht**, dass das Skript abstürzt, sondern dass einzelne Stationen vom Server nicht beantwortet werden konnten:

1. **GraphQL-Komplexitäts- oder Timeout-Limits:** Das Skript bündelt mehrere Stationen und Tage in einem Request. Wird die Anfrage dem BirdWeather-Server zu groß, lehnt er den Batch ab. Das Skript halbiert den Stapel daraufhin automatisch (`run_batch`), bis nur noch einzelne Stationen abgefragt werden.
2. **Defekte/unvollständige Stations-Datensätze in der API:** Bei manchen Stationen sind in der BirdWeather-Datenbank Pflichtfelder (wie `timezone` oder Sensor-Metadaten) `null` oder inkonsistent. Fragt man diese Station ab, wirft der GraphQL-Server einen internen Fehler für genau diese Station.
3. **Rate-Limiting / Netzwerk-Hänger:** Kurzzeitige HTTP-`429`- oder `502/504`-Antworten, die nach den Wiederholungsversuchen (`retries=2`) noch fehlschlagen.

> **Wichtig:** Betroffene Stationen werden **nicht** in den Zwischenspeicher (`check_cache.jsonl`) geschrieben. Wenn du denselben Befehl später noch einmal startest, werden ausschließlich diese fehlgeschlagenen Stationen erneut versucht.

### B. Was bedeutet `2,574,531 außerhalb Betriebsspanne übersprungen`?

Die BirdWeather-API liefert in den Stations-Metadaten für jede Station bereits den Zeitstempel der allerersten (`earliestDetectionAt`) und der allerletzten Aufzeichnung (`latestDetectionAt`).

* **Ohne Optimierung:** Das Skript müsste für eine Station, die erst im Juli 2025 aufgebaut wurde, trotzdem jeden Tag ab dem 01.01.2024 einzeln beim Server abfragen – und würde 550-mal die Antwort `0` erhalten.
* **Mit Optimierung (`--span-buffer-days 30`):** Alle Stichprobentage, die mehr als **30 Tage vor** `earliestDetectionAt` oder mehr als **30 Tage nach** `latestDetectionAt` liegen, werden lokal sofort als `0` (nicht aktiv) verbucht, ohne einen API-Request zu senden.
* **Der Effekt:** Über 2,57 Millionen unnötige Einzelabfragen wurden eingespart. Der 30-Tage-Puffer stellt dabei sicher, dass Umweltsensordaten (`aqi`, `eco2`, `tvoc`) auch dann erfasst werden, wenn ein Gerät bereits einige Wochen vor seiner ersten Vogel-Detection in Betrieb war.

---

## 2. Überblick über die Pipeline (vier Skripte)

Die Pipeline ist in vier aufeinander aufbauende Schritte gegliedert:

```
[1. birdweather_check_conus.py] ──► summary + check_cache.jsonl ────────┐
                                                                       ├──► [3. geomatch.py] ──► puc_airnow_matches.csv ──┐
[2. airnow_check_conus.py]      ──► summary + airnow_conus_cache.jsonl ┘                                                  ├──► [4. pair_season_overlap.py] ──► Mehrjahres-Bestenliste
                                                                                (inkl. beider Caches) ────────────────────┘
```

### Skript 1: `birdweather_check_conus.py` (BirdWeather PUC)

* **Zweck:** Ermittelt die zeitliche Verfügbarkeit der Luftqualitätsvariablen (`aqi`, `eco2`, `tvoc`) und der Vogel-Detections aller BirdWeather-PUC-Stationen im US-Festland (CONUS) ab 2024 im definierten US-Morgenfenster.
* **Ausgaben:**
  * `birdweather_conus_stations_summary.csv`: Erster/letzter Datenpunkt, Gesamtverfügbarkeit, Verfügbarkeit innerhalb der aktiven Betriebsspanne (`availability_active_span_pct`) sowie Verfügbarkeit in der Hauptsaison je Variable.
  * `birdweather_conus_gaps.csv`: Chronologisches Protokoll aller Datenlücken (`leading`, `trailing`, `internal`).

### Skript 2: `airnow_check_conus.py` (EPA AirNow Referenzstationen)

* **Zweck:** Prüft die Datenverfügbarkeit behördlicher US-Referenzstationen in CONUS für `PM2.5`, `PM10` und `OZONE` ($O_3$).
* **Ausgaben:**
  * `airnow_conus_stations_summary.csv`: Aktive Parameter je Station, erster/letzter Zeitstempel, Verfügbarkeitsquoten und Anzahl/Dauer interner Ausfälle.
  * `airnow_conus_gaps.csv`: Detaillierte Liste aller Ausfallzeiträume je Station und Schadstoff.

### Skript 3: `geomatch.py` (Räumliches & zeitliches Matching)

* **Zweck:** Verknüpft die vorselektierten BirdWeather-PUC-Stationen mit den nächstgelegenen zuverlässigen AirNow-Referenzstationen.
* **Ausgaben:**
  * `puc_airnow_best_pairs.csv`: Kompakte Zeile pro PUC-Station mit der nächsten AirNow-Station insgesamt sowie getrennt nach `PM2.5`, `PM10` und `OZONE`.
  * `puc_airnow_matches.csv`: Alle gültigen Stationspaare (bis `--top-k` Nachbarn je PUC) – dient als Kandidatenpool für Schritt 4.
  * `airnow_target_clusters.csv`: Regionale Cluster-Bounding-Boxen für spätere Stundendaten-Downloads.

### Skript 4: `pair_season_overlap.py` (Fokusmonate & Mehrjahres-Analyse)

* **Zweck:** Bewertet die exakte **tagesgleiche Überlappung** jedes Stationspaares (PUC + AirNow `PM2.5`) getrennt nach Fokus-Blöcken (**Brutzeit** und **Feuersaison**) über mehrere Jahre hinweg (`2024`, `2025`, `2026`).
* **Ausgaben:**
  * `pair_season_1plus_yrs.csv`: Bestenliste aller PUC-Stationen, die in mindestens 1 Jahr den Schwellenwert erreichen.
  * `pair_season_multiyear_2plus_yrs.csv`: Gefilterte Bestenliste aller PUC-Stationen, die in mindestens 2 Jahren (`2024–2026`) den Verfügbarkeits-Schwellenwert erreichen.
  * `pair_season_best_per_puc.csv`: Das jeweils beste PM2.5-Stationspaar für jede untersuchte PUC-Station (inkl. Kennzeichnung `used_fallback_neighbor`, falls nicht Rang 1 gewählt wurde).
  * `pair_season_all_candidates.csv`: Vollständige Auswertungstabelle aller geprüften PUC–AirNow-Kombinationen.

---

## 3. Der Selektions-Funnel: Wie die Pipeline Stationen schrittweise ausdünnt

Um aus über **10.700 PUC-Stationen** und mehr als **1.200 AirNow-Stationen** genau die Paare zu isolieren, die für eine belastbare (Mehrjahres-)Analyse geeignet sind, arbeitet die Pipeline wie ein mehrstufiger Trichter (**Funnel**). Jede Stufe wendet strengere fachliche und räumlich-zeitliche Filter an:

```
Stufe 0: Alle globalen BirdWeather-Stationen
   │  Filter: type == "puc", CONUS-Koordinaten, Land == US (ohne AK, HI, PR)
   ▼
Stufe 1: ~10.700 CONUS-PUC-Stationen
   │  Filter: Aktivität im Zeitraum (>= 2024-01-01) & optional <= max_dist_km zu AirNow
   ▼
Stufe 2: ~4.000 – 8.000 abgefragte PUCs  <───>  ~1.200 US-AirNow-Stationen (PM2.5)
   │  Filter (geomatch.py): Mindestverfügbarkeit in aktiver Spanne, Suchradius & grobe Zeitüberlappung
   ▼
Stufe 3: Räumlich-zeitliche Kandidatenpaare (puc_airnow_matches.csv, bis zu top_k Nachbarn pro PUC)
   │  Filter (pair_season_overlap.py): Tagesgleiche Koinzidenz (aqi + eco2 + tvoc + detections + PM2.5)
   │                                   innerhalb der Fokusmonate (Brutzeit / Feuersaison)
   ▼
Stufe 4: Qualifizierte Einzel- & Mehrjahrespaare (pair_season_1plus_yrs.csv / pair_season_multiyear_2plus_yrs.csv)
```

### Detailablauf der 5 Filterstufen

1. **Stufe 1 – Geografischer & technischer Zuschnitt (`birdweather_check_conus.py` & `airnow_check_conus.py`):**
   * Aus allen weltweiten BirdWeather-Stationen werden ausschließlich Geräte vom Typ `puc` innerhalb der CONUS-Bounding-Box (`24.4°N–49.4°N`, `125.0°W–66.9°W`) behalten; Alaska, Hawaii, US-Außengebiete sowie kanadische und mexikanische Grenzstationen werden entfernt.
   * Auf AirNow-Seite werden nicht-amerikanische Grenzstationen (`124...` Kanada, `484...` Mexiko) herausgefiltert, während reguläre 9-stellige US-EPA-Stationen (`01...` bis `56...`) sowie mobile US-Feuermonitore (`840...`) erhalten bleiben.
2. **Stufe 2 – Betriebszeitraum- & Distanz-Vorfilter (`birdweather_check_conus.py`):**
   * PUCs, deren letzte Aufzeichnung (`latestDetectionAt`) vor dem `01.01.2024` liegt oder die nie aktiv waren, werden vorab ausgeschlossen (`--include-inactive` deaktiviert).
   * Wird `--airnow-summary` übergeben, werden zusätzlich alle PUCs übersprungen, in deren Umkreis (`--max-dist-km`, z. B. 50 km) keine aktive AirNow-Station existiert. Das halbiert die API-Abfragen ohne Informationsverlust für das spätere Matching.
3. **Stufe 3 – Einzelstations-Qualität & räumliche Paarbildung (`geomatch.py`):**
   * Beide Seiten werden unabhängig voneinander auf eine Mindestverfügbarkeit innerhalb ihrer jeweiligen aktiven Betriebsspanne gefiltert (`--min-puc-avail` und `--min-airnow-avail`, Standard je `50 %`). Wichtig: Hier wird noch **nicht** verlangt, dass eine Station schon Anfang 2024 lief – ein PUC, der im Sommer 2025 aufgebaut wurde und seitdem stabil läuft, kommt hier noch weiter.
   * Für jede qualifizierte PUC-Station sucht das Skript per Haversine-Formel alle AirNow-Stationen im Radius `--max-dist-km` und prüft, ob sich deren aktive Zeiträume (`first_seen` bis `last_seen`) mindestens `--min-overlap-days` Tage überschneiden. Pro PUC bleiben bis zu `--top-k` (Standard: 5) AirNow-Nachbarn im Kandidatenpool.
4. **Stufe 4 – Strenge tagesgleiche Koinzidenz in Fokusmonaten (`pair_season_overlap.py`):**
   * Jetzt werden die Einzel-Summaries verlassen und die Roh-Caches (`check_cache.jsonl` & `airnow_conus_cache.jsonl`) **Tag für Tag** gegeneinander gelegt.
   * Ein Stichprobentag zählt nur dann als gültig, wenn im selben Zeitfenster **alle fünf Bedingungen gleichzeitig** erfüllt sind:
     $$\text{PUC}_{\text{aqi}} > 0 \;\land\; \text{PUC}_{\text{eco2}} > 0 \;\land\; \text{PUC}_{\text{tvoc}} > 0 \;\land\; \text{PUC}_{\text{detections}} > 0 \;\land\; \text{AirNow}_{\text{PM2.5}} > 0$$
   * Dies wird getrennt für **Brutzeit** (`--breed-months`, Standard: März–Juni) und **Feuersaison** (`--fire-months`, Standard: Juli–Oktober) sowie kombiniert für jedes Jahr (`2024`, `2025`, `2026`) ausgewertet.
5. **Stufe 5 – Ausweich-Nachbarn & Mehrjahres-Selektion (`pair_season_overlap.py`):**
   * Da die allernächste AirNow-Station (Rang 1) in einem der Jahre ausgefallen oder erst später aufgebaut worden sein kann, prüft das Skript alle `--top-k` Nachbarn im Radius und wählt für jede PUC-Station das Paar mit der höchsten Mehrjahres-Abdeckung aus (`used_fallback_neighbor = True`).
   * Nur Paare, die in mindestens 1 Jahr (`pair_season_1plus_yrs.csv`) bzw. mindestens 2 Jahren (`pair_season_multiyear_2plus_yrs.csv`) den Schwellenwert `--min-year-avail` (Standard: `90 %`) erreichen, landen in den finalen Auswahllisten.

---

## 4. Übersicht der steuernden Variablen & Stellschrauben

Wenn nach einem Durchlauf zu wenige oder zu viele Stationen übrig bleiben, lässt sich der Funnel gezielt über folgende Parameter regulieren:

| Parameter | Skript | Standardwert | Wirkung auf den Funnel |
| :--- | :--- | :--- | :--- |
| `--morning-hours` | `birdweather_check_conus.py` | `14 15` (1h) | Bestimmt das UTC-Abfragefenster (z. B. `14:00–15:00 UTC` = US-Morgen). Ein breiteres Fenster (z. B. `13 16`) erhöht die Trefferchance bei Stationen mit großem Messintervall oder Morgen-Kalibrierung. |
| `--fire-step` / `--off-step` | `birdweather` & `airnow` | `1` / `4` Tage | Legt die zeitliche Stichprobendichte fest. Gröbere Werte (`3` / `7`) beschleunigen Vorläufe; `1` liefert tagesgenaue Lücken. |
| `--max-dist-km` | `birdweather` & `geomatch` | `50.0` km | Maximaler räumlicher Abstand zwischen PUC und AirNow-Station. Verkleinern (z. B. `20 km`) erhöht die räumliche Repräsentativität, verkleinert aber den Kandidatenpool deutlich. |
| `--min-puc-avail` / `--min-airnow-avail` | `geomatch.py` | `50.0` % | Vorfilter für die Einzelverfügbarkeit in der aktiven Betriebsspanne. Sollte deutlich unter `--min-year-avail` liegen, damit Stationen mit nur einem vollständigen Jahr nicht vorzeitig verworfen werden. |
| `--top-k` | `geomatch.py` | `5` | Anzahl berücksichtigter AirNow-Nachbarn je PUC. Ermöglicht es `pair_season_overlap.py`, auf eine etwas weiter entfernte Station auszuweichen, wenn Rang 1 Lücken hat. |
| `--breed-months` / `--fire-months` | `pair_season_overlap.py` | `3 4 5 6` / `7 8 9 10` | Definiert die beiden fachlichen Saison-Blöcke. Kürzere Blöcke (z. B. nur Kernmonate `4 5 6` und `8 9 10`) erhöhen oft die Zahl qualifizierender Stationen, da Randmonate mit Geräteauf-/-abbau wegfallen. |
| `--no-require-detections` | `pair_season_overlap.py` | *aus* (Detections Pflicht) | Wenn gesetzt, werden Tage mit vollständigen Umweltdaten (`aqi`, `eco2`, `tvoc`) auch dann gezählt, wenn im 1h-Morgenfenster kein Vogel erkannt wurde (z. B. in vogelarmen Wüsten-/Hochlagenregionen). |
| `--min-year-avail` | `pair_season_overlap.py` | `90.0` % | **Strengster Filter im Funnel:** Prozentsatz der Stichprobentage eines Saison-Blocks, an denen *beide* Stationen gleichzeitig gültig sein müssen, damit ein Jahr als nutzbar zählt. Ein Absenken auf `80 %` oder `85 %` vergrößert die Ausbeute meist spürbar. |
| `--min-checked-days` | `pair_season_overlap.py` | `15` Tage | Mindestanzahl gemeinsam abgefragter Tage pro Block und Jahr, damit das Jahr überhaupt gewertet wird (verhindert Scheintreffer bei unvollständigen Jahren). |
| `--min-years` | `pair_season_overlap.py` | `2` Jahre | Mindestanzahl qualifizierender Jahre (`2024–2026`) für die Mehrjahres-Bestenliste (`pair_season_multiyear_2plus_yrs.csv`). |