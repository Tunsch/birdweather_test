#!/usr/bin/env python3
"""
CONUS-Vorselektion für BirdWeather-PUC-Stationen (2024 bis heute):
- Prüft im US-Morgenfenster (Standard: 12:00Z–16:00Z = 05:00–09:00 PDT / 08:00–12:00 EDT)
- Erfasst aqi, eco2, tvoc (über first: 10 Messpunkte) sowie tägliche detections
- Nutzt automatische Schema-Erkennung und Betriebsspannen-Vorfilter
"""
import argparse
import csv
import json
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
GRAPHQL_URL = "https://app.birdweather.com/graphql"

CONUS_SW = {"lat": 24.396308, "lon": -125.0}
CONUS_NE = {"lat": 49.384358, "lon": -66.93457}
US_NAMES = {"united states", "united states of america", "us", "usa"}
NON_CONUS_STATES = {"ak", "alaska", "hi", "hawaii", "pr", "puerto rico", "gu", "vi"}

DEFAULT_ENV_VARS = ["aqi", "eco2", "tvoc"]
VAR_ALIASES = {
    "aqi": ["aqi", "iaq", "airQualityIndex"],
    "eco2": ["eco2", "eCO2", "co2", "co2Equivalent"],
    "tvoc": ["tvoc", "tVOC", "voc", "bvoc", "volatileOrganicCompounds"],
}

STATIONS_Q_ALL = """
query StationsAll($after: String) {
  stations(first: 100, after: $after) {
    pageInfo {
      hasNextPage
      endCursor
    }
    nodes {
      id
      type
      name
      country
      state
      coords {
        lat
        lon
      }
      earliestDetectionAt
      latestDetectionAt
    }
  }
}
"""


def gql(query: str, variables: dict | None = None, retries: int = 3, allow_partial: bool = False) -> dict:
    payload = json.dumps({"query": query, "variables": variables or {}}).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "birdweather-conus-check/2.0",
    }

    last_err: Exception | None = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(GRAPHQL_URL, data=payload, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=45) as resp:
                body = json.loads(resp.read().decode("utf-8"))

            if body.get("errors"):
                if allow_partial and isinstance(body.get("data"), dict):
                    return body["data"]
                raise RuntimeError(f"GraphQL-Fehler: {body['errors'][:2]}")

            data = body.get("data")
            if data is None:
                raise RuntimeError("Leere GraphQL-Antwort ohne 'data'")
            return data
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(1.5 * (2 ** attempt))
                continue
            raise
        except Exception as e:
            last_err = e
            if attempt < retries:
                time.sleep(1.0 * (2 ** attempt))
                continue
            raise
    raise RuntimeError(f"GraphQL-Anfrage fehlgeschlagen: {last_err}")


def paginate(query: str, variables: dict, extract_conn, allow_partial: bool = False):
    cursor = None
    while True:
        vars_page = dict(variables)
        if cursor is not None:
            vars_page["after"] = cursor
        data = gql(query, vars_page, retries=3, allow_partial=allow_partial)
        conn = extract_conn(data) or {}
        nodes = conn.get("nodes")
        if nodes is None and conn.get("edges"):
            nodes = [e.get("node") for e in conn["edges"] if e and e.get("node")]
        for node in nodes or []:
            yield node

        page_info = conn.get("pageInfo") or {}
        if not page_info.get("hasNextPage") or not page_info.get("endCursor"):
            break
        cursor = page_info["endCursor"]


def in_conus_bbox(coords: dict | None) -> bool:
    if not coords:
        return False
    lat = coords.get("lat")
    lon = coords.get("lon") if coords.get("lon") is not None else coords.get("lng")
    if lat is None or lon is None:
        return False
    return (CONUS_SW["lat"] <= float(lat) <= CONUS_NE["lat"]) and (CONUS_SW["lon"] <= float(lon) <= CONUS_NE["lon"])


def fetch_conus_stations() -> list[dict]:
    raw = list(paginate(STATIONS_Q_ALL, {}, lambda d: d["stations"], allow_partial=True))
    stations = []
    for s in raw:
        if not s or s.get("type") != "puc":
            continue
        if not in_conus_bbox(s.get("coords")):
            continue
        country = (s.get("country") or "").strip().lower()
        state = (s.get("state") or "").strip().lower()
        if country and country not in US_NAMES:
            continue
        if state in NON_CONUS_STATES:
            continue
        stations.append(s)
    return stations


def _unwrap_type_name(type_obj: dict | None) -> str | None:
    while type_obj:
        if type_obj.get("name"):
            return type_obj["name"]
        type_obj = type_obj.get("ofType")
    return None


def _get_type_fields(type_name: str) -> dict[str, str]:
    q = f"""
    query {{
      __type(name: {json.dumps(type_name)}) {{
        fields {{
          name
          type {{
            name
            ofType {{
              name
              ofType {{
                name
                ofType {{ name }}
              }}
            }}
          }}
        }}
      }}
    }}
    """
    res = gql(q, {}, retries=1)
    fields = ((res.get("__type") or {}).get("fields")) or []
    return {f["name"]: (_unwrap_type_name(f.get("type")) or "") for f in fields}


def discover_env_schema(stations: list[dict], requested_vars: list[str]) -> dict:
    if not stations:
        return {"mode": "count_only", "field_map": {}}

    sid = json.dumps(str(stations[0]["id"]))
    try:
        probe = gql(
            f"query {{ station(id: {sid}) {{ sensors {{ environmentHistory(first: 1) {{ __typename totalCount }} }} }} }}",
            {},
            retries=1,
        )
        conn_type = probe["station"]["sensors"]["environmentHistory"]["__typename"]
        conn_fields = _get_type_fields(conn_type)

        if "nodes" in conn_fields:
            container = "nodes"
            item_type = conn_fields["nodes"]
        elif "edges" in conn_fields:
            container = "edges"
            edge_fields = _get_type_fields(conn_fields["edges"])
            item_type = edge_fields.get("node", "")
        else:
            return {"mode": "count_only", "field_map": {}}

        item_fields = _get_type_fields(item_type)
        lower_lookup = {k.lower(): k for k in item_fields}
        print(f"  Schema '{item_type}' ({container}) erkannt – Felder: {', '.join(sorted(item_fields))}")

        field_map = {}
        for req in requested_vars:
            candidates = VAR_ALIASES.get(req.lower(), [req])
            matched = next((lower_lookup[c.lower()] for c in candidates if c.lower() in lower_lookup), None)
            if matched:
                field_map[req] = matched

        if field_map:
            return {"mode": container, "field_map": field_map}
    except Exception as e:
        print(f"  Introspection-Hinweis ({e}) – verwende environmentHistory.totalCount.")

    return {"mode": "count_only", "field_map": {}}


def build_sample_dates(
    start_day: date,
    end_day: date,
    fire_months: set[int],
    fire_step: int,
    off_step: int,
    density_factor: int = 1,
) -> list[date]:
    eff_fire_step = max(1, round(fire_step / density_factor))
    eff_off_step = max(1, round(off_step / density_factor))

    dates = []
    cur = start_day
    fire_counter = 0
    off_counter = 0

    while cur <= end_day:
        if cur.month in fire_months:
            if fire_counter % eff_fire_step == 0:
                dates.append(cur)
            fire_counter += 1
            off_counter = 0
        else:
            if off_counter % eff_off_step == 0:
                dates.append(cur)
            off_counter += 1
            fire_counter = 0
        cur += timedelta(days=1)

    return dates


def parse_iso_date(ts: str | None) -> date | None:
    if not ts:
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).date()
    except ValueError:
        return None


def make_period(day: date, morning_hours: tuple[int, int] | None, inclusive: bool) -> tuple[str, str]:
    if morning_hours is not None:
        h_start, h_end = morning_hours
        return (
            f"{day.isoformat()}T{h_start:02d}:00:00Z",
            f"{day.isoformat()}T{h_end:02d}:00:00Z",
        )
    to = day if inclusive else day + timedelta(days=1)
    return day.isoformat(), to.isoformat()


def detect_to_inclusive(stations: list[dict], probes: int = 5) -> bool | None:
    cands = []
    for s in stations:
        ts = s.get("latestDetectionAt")
        if not ts:
            continue
        try:
            dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        except ValueError:
            continue
        if 9 <= dt.hour <= 15:
            cands.append((dt, s))
    cands.sort(key=lambda x: x[0], reverse=True)
    tested = 0
    for dt, s in cands[:probes]:
        d = dt.date().isoformat()
        q = (
            f'query {{ station(id: {json.dumps(str(s["id"]))}) '
            f'{{ counts(period: {{from: "{d}", to: "{d}"}}) {{ detections }} }} }}'
        )
        try:
            n = gql(q, {}, retries=2)["station"]["counts"]["detections"]
        except Exception:
            continue
        tested += 1
        if n > 0:
            return True
    return False if tested else None


def build_query(batch, schema_info: dict, morning_hours: tuple[int, int] | None, inclusive: bool) -> str:
    mode = schema_info["mode"]
    gql_fields = sorted(set(schema_info["field_map"].values()))
    if mode == "nodes" and gql_fields:
        sub_selection = f"totalCount nodes {{ {' '.join(gql_fields)} }}"
    elif mode == "edges" and gql_fields:
        sub_selection = f"totalCount edges {{ node {{ {' '.join(gql_fields)} }} }}"
    else:
        sub_selection = "totalCount"

    parts = []
    for i, (s, dates) in enumerate(batch):
        sens, dets = [], []
        for j, d in enumerate(dates):
            f, t = make_period(d, morning_hours, inclusive)
            per = f'{{from: "{f}", to: "{t}"}}'
            sens.append(f"env_{j}: environmentHistory(period: {per}, first: 10) {{ {sub_selection} }}")
            dets.append(f"det_{j}: counts(period: {per}) {{ detections }}")
        parts.append(
            f"s{i}: station(id: {json.dumps(str(s['id']))}) "
            f"{{ sensors {{ {' '.join(sens)} }} {' '.join(dets)} }}"
        )
    return "query { " + " ".join(parts) + " }"


def run_batch(batch, schema_info: dict, morning_hours: tuple[int, int] | None, inclusive: bool):
    mode = schema_info["mode"]
    field_map = schema_info["field_map"]
    try:
        data = gql(build_query(batch, schema_info, morning_hours, inclusive), {}, retries=2)
        results = []
        for i, (s, dates) in enumerate(batch):
            st = data.get(f"s{i}")
            if st is None:
                raise RuntimeError(f"Station {s['id']}: leere Antwort")
            sens = st.get("sensors") or {}
            for j, d in enumerate(dates):
                hist = sens.get(f"env_{j}") or {}
                total = hist.get("totalCount") or 0
                det_count = (st.get(f"det_{j}") or {}).get("detections") or 0
                rec = {
                    "environment": total,
                    "env_total_count": total,
                    "detections": det_count,
                }

                if mode == "nodes":
                    nodes = hist.get("nodes") or []
                    for req_var, schema_field in field_map.items():
                        rec[req_var] = 1 if any(n and n.get(schema_field) is not None for n in nodes) else 0
                elif mode == "edges":
                    edges = hist.get("edges") or []
                    nodes = [e.get("node") for e in edges if e]
                    for req_var, schema_field in field_map.items():
                        rec[req_var] = 1 if any(n and n.get(schema_field) is not None for n in nodes) else 0

                results.append((str(s["id"]), d, rec))
        return results, []
    except Exception as e:
        if len(batch) == 1:
            return [], [(str(batch[0][0]["id"]), str(e)[:200])]
        mid = len(batch) // 2
        r1, f1 = run_batch(batch[:mid], schema_info, morning_hours, inclusive)
        r2, f2 = run_batch(batch[mid:], schema_info, morning_hours, inclusive)
        return r1 + r2, f1 + f2


def load_cache(path: Path, win: str) -> dict:
    cache = {}
    if path.exists():
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    r = json.loads(line)
                except ValueError:
                    continue
                if r.get("win") == win:
                    cache[(str(r["sid"]), r["date"])] = r["counts"]
    return cache


def load_preselected_ids(summary_csv: Path, min_avail_pct: float) -> set[str]:
    selected = set()
    with open(summary_csv, encoding="utf-8") as f:
        for row in csv.DictReader(f):
            try:
                avail = float(row.get("availability_active_span_pct") or 0.0)
            except ValueError:
                avail = 0.0
            if avail >= min_avail_pct:
                selected.add(str(row["id"]))
    return selected


def analyze_and_report(
    stations: list[dict],
    dates: list[date],
    cache: dict,
    report_vars: list[str],
    fire_months: set[int],
    fire_step: int,
    off_step: int,
    out: Path,
):
    keys = [d.isoformat() for d in dates]
    all_vars = list(dict.fromkeys(list(report_vars) + ["detections"]))
    summary_rows = []
    gap_rows = []

    for s in stations:
        sid = str(s["id"])
        coords = s.get("coords") or {}
        for kind in all_vars:
            flags = [((cache.get((sid, d)) or {}).get(kind) or 0) > 0 for d in keys]
            total_slots = len(dates)
            active_slots = sum(flags)
            fire_indices = [i for i, dt in enumerate(dates) if dt.month in fire_months]
            fire_hits = sum(1 for i in fire_indices if flags[i])
            fire_avail_pct = round(100.0 * fire_hits / len(fire_indices), 1) if fire_indices else 0.0

            if active_slots == 0:
                first_seen = ""
                last_seen = ""
                avail_total_pct = 0.0
                avail_span_pct = 0.0
                internal_gaps_count = 0
                max_internal_gap_days = 0.0
                first_idx = None
                last_idx = None
            else:
                active_indices = [i for i, ok in enumerate(flags) if ok]
                first_idx = active_indices[0]
                last_idx = active_indices[-1]
                first_seen = keys[first_idx]
                last_seen = keys[last_idx]

                span_len = last_idx - first_idx + 1
                span_hits = sum(flags[first_idx : last_idx + 1])
                avail_total_pct = round(100.0 * active_slots / total_slots, 1)
                avail_span_pct = round(100.0 * span_hits / span_len, 1)
                internal_gaps_count = 0
                max_internal_gap_days = 0.0

            i = 0
            while i < total_slots:
                if flags[i]:
                    i += 1
                    continue
                j = i
                while j + 1 < total_slots and not flags[j + 1]:
                    j += 1

                if first_idx is None:
                    gap_type = "never_active"
                elif j < first_idx:
                    gap_type = "leading"
                elif i > last_idx:
                    gap_type = "trailing"
                else:
                    gap_type = "internal"

                step_d = float(fire_step if dates[i].month in fire_months else off_step)
                approx_days = round((dates[j] - dates[i]).days + step_d, 1)
                overlaps_fire = any(dates[k].month in fire_months for k in range(i, j + 1))

                if gap_type == "internal":
                    internal_gaps_count += 1
                    max_internal_gap_days = max(max_internal_gap_days, approx_days)

                gap_rows.append({
                    "id": sid,
                    "name": s.get("name"),
                    "state": s.get("state"),
                    "sensor": kind,
                    "gap_type": gap_type,
                    "gap_start": keys[i],
                    "gap_end": keys[j],
                    "missing_samples": j - i + 1,
                    "approx_gap_days": approx_days,
                    "overlaps_fire_season": overlaps_fire,
                })
                i = j + 1

            summary_rows.append({
                "id": sid,
                "name": s.get("name"),
                "country": s.get("country"),
                "state": s.get("state"),
                "lat": coords.get("lat"),
                "lon": coords.get("lon") if coords.get("lon") is not None else coords.get("lng"),
                "sensor": kind,
                "first_seen": first_seen,
                "last_seen": last_seen,
                "total_samples": total_slots,
                "active_samples": active_slots,
                "availability_total_pct": avail_total_pct,
                "availability_active_span_pct": avail_span_pct,
                "fire_season_avail_pct": fire_avail_pct,
                "internal_gaps_count": internal_gaps_count,
                "max_internal_gap_days": max_internal_gap_days,
                "earliestDetectionAt": s.get("earliestDetectionAt"),
                "latestDetectionAt": s.get("latestDetectionAt"),
            })

    summary_rows.sort(key=lambda r: (r["sensor"], -r["active_samples"], str(r["id"])))

    sum_path = out / "birdweather_conus_stations_summary.csv"
    with open(sum_path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(summary_rows[0].keys()))
        w.writeheader()
        w.writerows(summary_rows)

    gap_path = out / "birdweather_conus_gaps.csv"
    if gap_rows:
        with open(gap_path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(gap_rows[0].keys()))
            w.writeheader()
            w.writerows(gap_rows)

    print(f"\n=== BirdWeather CONUS-Zusammenfassung ({len(stations)} PUC-Stationen, {len(dates)} Tage) ===")
    for kind in all_vars:
        sub = [r for r in summary_rows if r["sensor"] == kind]
        active_any = sum(1 for r in sub if r["active_samples"] > 0)
        high_qual = sum(1 for r in sub if r["active_samples"] > 0 and r["availability_active_span_pct"] >= 80.0)
        print(f"  Variable '{kind:11s}': {active_any:4d} Stationen aktiv, davon {high_qual:4d} mit >=80% Verfügbarkeit (aktive Spanne)")
    print(f"\nGespeichert:\n  - {sum_path}\n  - {gap_path}")


def main():
    ap = argparse.ArgumentParser(description="CONUS Vorselektion für BirdWeather PUC (US-Morgenfenster)")
    ap.add_argument("--start", default="2024-01-01", help="Startdatum (YYYY-MM-DD, Standard: 2024-01-01)")
    ap.add_argument("--end", default=date.today().isoformat(), help="Enddatum (YYYY-MM-DD, Standard: heute)")
    ap.add_argument("--fire-months", nargs="+", type=int, default=[3, 4, 5, 6, 7, 8, 9, 10],
                    help="Dichte Monate 1..12 (Standard: 3 4 5 6 7 8 9 10)")
    ap.add_argument("--fire-step", type=int, default=3, help="Schrittweite in Tagen (dichte Monate, Standard: 3)")
    ap.add_argument("--off-step", type=int, default=7, help="Schrittweite in Tagen (Nebensaison, Standard: 7)")
    ap.add_argument("--dense", action="store_true", help="Verdichteter Lauf (--density-factor 2)")
    ap.add_argument("--density-factor", type=int, default=1)
    ap.add_argument("--morning-hours", nargs=2, type=int, default=[12, 16], metavar=("START_UTC", "END_UTC"),
                    help="UTC-Stundenfenster für US-Morgen (Standard: 12 16)")
    ap.add_argument("--full-day", action="store_true", help="Gesamten UTC-Tag statt Morgenfenster abfragen")
    ap.add_argument("--env-vars", nargs="+", default=DEFAULT_ENV_VARS,
                    help="Gewünschte Environment-Felder (Standard: aqi eco2 tvoc)")
    ap.add_argument("--include-inactive", action="store_true")
    ap.add_argument("--span-buffer-days", type=int, default=30,
                    help="Puffer in Tagen um [earliestDetectionAt, latestDetectionAt] (Standard: 30, -1 = aus)")
    ap.add_argument("--station-ids", nargs="+", help="Nur diese Stations-IDs prüfen")
    ap.add_argument("--from-summary", type=Path, help="Vorselektion aus Summary-CSV laden")
    ap.add_argument("--min-avail", type=float, default=50.0)
    ap.add_argument("--batch", type=int, default=8, help="Stationen pro GraphQL-Request (Standard: 8)")
    ap.add_argument("--workers", type=int, default=3, help="Parallele Requests (Standard: 3)")
    ap.add_argument("--to-inclusive", choices=["auto", "yes", "no"], default="auto")
    ap.add_argument("--out", type=Path, default=SCRIPT_DIR / "birdweather_conus_check")
    ap.add_argument("--fresh", action="store_true", help="Cache löschen und neu starten")
    args = ap.parse_args()

    factor = max(args.density_factor, 2 if args.dense else 1)
    start_day = date.fromisoformat(args.start)
    end_day = min(date.fromisoformat(args.end), date.today())
    fire_months = set(args.fire_months)

    if args.full_day:
        morning_hours = None
    else:
        h_start, h_end = int(args.morning_hours[0]), int(args.morning_hours[1])
        if h_end <= h_start:
            raise SystemExit(
                f"Ungültiges Zeitfenster --morning-hours {h_start} {h_end}: "
                f"END_UTC muss größer als START_UTC sein (z. B. --morning-hours 13 15)."
            )
        morning_hours = (h_start, h_end)

    dates = build_sample_dates(start_day, end_day, fire_months, args.fire_step, args.off_step, factor)
    eff_fire_step = max(1, round(args.fire_step / factor))
    eff_off_step = max(1, round(args.off_step / factor))
    win_desc = "Ganztag" if morning_hours is None else f"{morning_hours[0]:02d}:00–{morning_hours[1]:02d} UTC"
    print(f"Stichprobenplan: {len(dates)} Tage ({start_day} bis {end_day}, Fenster={win_desc}, "
          f"Dichte Monate={eff_fire_step}d, Nebensaison={eff_off_step}d, Faktor={factor}x)")

    out = args.out
    out.mkdir(parents=True, exist_ok=True)
    cache_path = out / "check_cache.jsonl"
    if args.fresh and cache_path.exists():
        cache_path.unlink()

    print("Lade CONUS PUC-Stationen ...")
    all_conus = fetch_conus_stations()

    allowed_ids = set(args.station_ids or [])
    if args.from_summary:
        allowed_ids |= load_preselected_ids(args.from_summary, args.min_avail)

    stations = []
    for s in all_conus:
        if allowed_ids and str(s["id"]) not in allowed_ids:
            continue
        if not args.include_inactive and not allowed_ids:
            latest_d = parse_iso_date(s.get("latestDetectionAt"))
            earliest_d = parse_iso_date(s.get("earliestDetectionAt"))
            if latest_d is None or latest_d < start_day:
                continue
            if earliest_d is not None and earliest_d > end_day:
                continue
        stations.append(s)

    stations.sort(key=lambda s: str(s["id"]))
    print(f"  {len(all_conus)} CONUS PUC-Stationen gesamt -> {len(stations)} aktiv im Prüfzeitraum")
    if not stations:
        sys.exit("Keine passenden Stationen gefunden.")

    if morning_hours is not None:
        inc = False
        win = f"utc_{morning_hours[0]:02d}_{morning_hours[1]:02d}"
    else:
        if args.to_inclusive == "auto":
            inc = detect_to_inclusive(stations)
            inc = False if inc is None else inc
        else:
            inc = args.to_inclusive == "yes"
        win = "inc" if inc else "exc"

    schema_info = discover_env_schema(stations, args.env_vars)
    if schema_info["mode"] == "count_only":
        report_vars = ["environment"]
        print("  Hinweis: Schema liefert nur environmentHistory.totalCount -> werte 'environment' aus.")
    else:
        report_vars = list(schema_info["field_map"].keys())

    needed_cache_keys = list(dict.fromkeys(report_vars + ["detections"]))
    cache = load_cache(cache_path, win)
    pending = []
    skipped_outside_span = 0

    for s in stations:
        sid = str(s["id"])
        earliest_d = parse_iso_date(s.get("earliestDetectionAt"))
        latest_d = parse_iso_date(s.get("latestDetectionAt"))

        missing = []
        for d in dates:
            if all(k in cache.get((sid, d.isoformat()), {}) for k in needed_cache_keys):
                continue
            if args.span_buffer_days >= 0 and earliest_d and latest_d:
                if d < (earliest_d - timedelta(days=args.span_buffer_days)) or d > (latest_d + timedelta(days=args.span_buffer_days)):
                    cache.setdefault((sid, d.isoformat()), {}).update({k: 0 for k in needed_cache_keys})
                    skipped_outside_span += 1
                    continue
            missing.append(d)

        if missing:
            pending.append((s, missing))

    total_queries = sum(len(m) for _, m in pending)
    print(f"  {len(stations) - len(pending)} Stationen bereits im Cache, {len(pending)} offen "
          f"({total_queries:,} Tagesabfragen, {skipped_outside_span:,} außerhalb Betriebsspanne übersprungen)")

    avg_days = max(1, total_queries // max(1, len(pending)))
    effective_batch = min(args.batch, max(1, 1400 // avg_days))
    batches = [pending[i : i + effective_batch] for i in range(0, len(pending), effective_batch)]
    failures, t0 = [], time.time()

    if batches:
        cache_f = open(cache_path, "a", encoding="utf-8")
        ex = ThreadPoolExecutor(max_workers=args.workers)
        futures = [ex.submit(run_batch, b, schema_info, morning_hours, inc) for b in batches]
        try:
            for n, f in enumerate(as_completed(futures), 1):
                results, fails = f.result()
                for sid, d, rec in results:
                    key = (sid, d.isoformat())
                    cache.setdefault(key, {}).update(rec)
                    cache_f.write(json.dumps({"sid": sid, "date": d.isoformat(), "win": win, "counts": cache[key]}) + "\n")
                cache_f.flush()
                failures += fails
                if n % 10 == 0 or n == len(futures):
                    print(f"  [{n}/{len(futures)}] Batches fertig, {len(failures)} Fehler, {(time.time() - t0)/60:.1f} min")
            ex.shutdown()
        except KeyboardInterrupt:
            print("\nAbbruch erkannt – speichere bisherigen Fortschritt und erstelle Auswertung ...")
            ex.shutdown(wait=True, cancel_futures=True)
        finally:
            cache_f.close()

    analyze_and_report(
        stations, dates, cache, report_vars,
        fire_months, eff_fire_step, eff_off_step, out
    )


if __name__ == "__main__":
    main()