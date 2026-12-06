#!/usr/bin/env python3
"""Offline-Diagnose der lokalen Caches ohne neue API-Calls."""
import json
from collections import Counter, defaultdict
from pathlib import Path
import pandas as pd

BASE = Path(__file__).resolve().parent
puc_cache = BASE / "birdweather_conus_check/check_cache.jsonl"
airnow_cache = BASE / "airnow_conus_check/airnow_conus_cache.jsonl"
matches_csv = BASE / "matched_stations/puc_airnow_matches.csv"

print("=== 1. BirdWeather PUC Cache (März–Juni) ===")
var_hits = defaultdict(Counter)
days_per_year = defaultdict(set)
with open(puc_cache, encoding="utf-8") as f:
    for line in f:
        r = json.loads(line)
        y, m = r["date"][:4], int(r["date"][5:7])
        if m in {3, 4, 5, 6}:
            days_per_year[y].add(r["date"])
            c = r.get("counts") or {}
            for k, v in c.items():
                if (v or 0) > 0:
                    var_hits[y][k] += 1
            if all((c.get(k) or 0) > 0 for k in ["aqi", "eco2", "tvoc"]):
                var_hits[y]["ALL_THREE(aqi+eco2+tvoc)"] += 1

for y in sorted(days_per_year):
    print(f"  {y} ({len(days_per_year[y])} eindeutige Tage): {dict(var_hits[y])}")

print("\n=== 2. AirNow Cache (März–Juni) ===")
an_days = defaultdict(set)
an_stations_pm25 = defaultdict(set)
with open(airnow_cache, encoding="utf-8") as f:
    for line in f:
        obj = json.loads(line)
        d = obj["slot"][:10]
        y, m = d[:4], int(d[5:7])
        if m in {3, 4, 5, 6}:
            an_days[y].add(d)
            for rec in obj.get("records") or []:
                if (rec.get("Parameter") or "").upper() in {"PM2.5", "PM25"}:
                    an_stations_pm25[y].add(rec["StationID"])

for y in sorted(an_days):
    print(f"  {y}: {len(an_days[y])} geprüfte Tage, {len(an_stations_pm25[y])} aktive PM2.5-Stationen")

if matches_csv.exists():
    df_m = pd.read_csv(matches_csv)
    print(f"\n=== 3. Aktuelle Matches: {len(df_m)} Paare ({df_m['puc_id'].nunique()} PUCs, {df_m['airnow_id'].nunique()} AirNow-Stationen) ===")