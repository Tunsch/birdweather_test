#!/usr/bin/env python3
"""
Mehrjahres- und Saison-Überlappungsanalyse für BirdWeather-PUC <-> AirNow-PM2.5 Paare.
"""
import argparse
import json
from collections import defaultdict
from pathlib import Path

import pandas as pd

SCRIPT_DIR = Path(__file__).resolve().parent


def resolve_path(p: Path) -> Path:
    if p.exists():
        return p
    cand = SCRIPT_DIR / p
    return cand if cand.exists() else p


def load_config_file(config_path: Path | None) -> dict:
    if not config_path:
        return {}
    path = resolve_path(config_path)
    if not path.exists():
        raise SystemExit(f"Konfigurationsdatei nicht gefunden: {path}")
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def load_puc_cache_days(
    cache_path: Path,
    required_vars: list[str],
    require_detections: bool,
    win_filter: str | None = None,
) -> tuple[dict[str, set[str]], dict[str, set[str]], int, int]:
    """
    Liest check_cache.jsonl ein. Bei gemischten Caches wird detections > 0 nur
    für Einträge erzwungen, die ein detections-Feld besitzen.
    """
    checked_days: dict[str, set[str]] = defaultdict(set)
    valid_days: dict[str, set[str]] = defaultdict(set)
    rows_with_det = 0
    rows_without_det = 0

    with open(cache_path, encoding="utf-8") as f:
        for line in f:
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if win_filter and rec.get("win") != win_filter:
                continue
            sid = str(rec.get("sid") or "")
            d_str = rec.get("date")
            counts = rec.get("counts") or {}
            if not sid or not d_str:
                continue

            checked_days[sid].add(d_str)

            det_val = counts.get("detections", counts.get("det"))
            if det_val is not None:
                rows_with_det += 1
            else:
                rows_without_det += 1

            vars_ok = all((counts.get(v) or 0) > 0 for v in required_vars)
            if require_detections and det_val is not None:
                det_ok = (det_val or 0) > 0
            else:
                det_ok = True

            if vars_ok and det_ok:
                valid_days[sid].add(d_str)

    return checked_days, valid_days, rows_with_det, rows_without_det


def load_airnow_pm25_days(cache_path: Path) -> tuple[set[str], dict[str, set[str]]]:
    checked_dates: set[str] = set()
    pm25_days: dict[str, set[str]] = defaultdict(set)

    with open(cache_path, encoding="utf-8") as f:
        for line in f:
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            slot = obj.get("slot") or ""
            if len(slot) < 10:
                continue
            d_str = slot[:10]
            checked_dates.add(d_str)

            for r in obj.get("records") or []:
                param = (r.get("Parameter") or "").strip().upper()
                if param in {"PM2.5", "PM25"}:
                    sid = str(r.get("StationID") or "")
                    if sid:
                        pm25_days[sid].add(d_str)

    return checked_dates, pm25_days


def evaluate_block(
    common_checked: set[str],
    puc_valid: set[str],
    airnow_valid: set[str],
    years: list[int],
    months: set[int],
    min_year_avail_pct: float,
    min_checked_days_per_year: int,
) -> dict:
    per_year_pct: dict[int, float] = {}
    per_year_puc_pct: dict[int, float] = {}
    per_year_airnow_pct: dict[int, float] = {}
    qualifying_years: list[int] = []

    total_both = 0
    total_ref = 0

    for y in years:
        ref_days = {
            d for d in common_checked
            if int(d[:4]) == y and int(d[5:7]) in months
        }
        n_ref = len(ref_days)
        if n_ref < min_checked_days_per_year:
            per_year_pct[y] = 0.0
            per_year_puc_pct[y] = 0.0
            per_year_airnow_pct[y] = 0.0
            continue

        both_days = ref_days & puc_valid & airnow_valid
        n_both = len(both_days)
        pct = round(100.0 * n_both / n_ref, 1)

        per_year_pct[y] = pct
        per_year_puc_pct[y] = round(100.0 * len(ref_days & puc_valid) / n_ref, 1)
        per_year_airnow_pct[y] = round(100.0 * len(ref_days & airnow_valid) / n_ref, 1)

        total_both += n_both
        total_ref += n_ref

        if pct >= min_year_avail_pct:
            qualifying_years.append(y)

    overall_pct = round(100.0 * total_both / total_ref, 1) if total_ref > 0 else 0.0
    return {
        "per_year_pct": per_year_pct,
        "per_year_puc_pct": per_year_puc_pct,
        "per_year_airnow_pct": per_year_airnow_pct,
        "qualifying_years": qualifying_years,
        "qualifying_count": len(qualifying_years),
        "overall_pct": overall_pct,
        "total_both_days": total_both,
        "total_ref_days": total_ref,
    }


def main():
    ap = argparse.ArgumentParser(
        description="Mehrjahres- und Saison-Überlappung für PUC <-> AirNow PM2.5 Paare"
    )
    ap.add_argument("--config", type=Path, help="Optional: Pfad zu einer JSON-Konfigurationsdatei")
    ap.add_argument("--matches", type=Path, default=Path("matched_stations/puc_airnow_matches.csv"))
    ap.add_argument("--puc-cache", type=Path, default=Path("birdweather_conus_check/check_cache.jsonl"))
    ap.add_argument("--airnow-cache", type=Path, default=Path("airnow_conus_check/airnow_conus_cache.jsonl"))
    ap.add_argument("--win-filter", default=None, help="Optional: Nur Cache-Einträge mit diesem 'win' (z. B. utc_12_16)")
    ap.add_argument("--years", nargs="+", type=int, default=[2024, 2025, 2026])
    ap.add_argument("--breed-months", nargs="+", type=int, default=[3, 4, 5, 6],
                    help="Fokus-Block 1: Brutzeit-Monate (Standard: 3 4 5 6)")
    ap.add_argument("--fire-months", nargs="+", type=int, default=[7, 8, 9, 10],
                    help="Fokus-Block 2: Feuersaison-Monate (Standard: 7 8 9 10)")
    ap.add_argument("--required-vars", nargs="+", default=["aqi", "eco2", "tvoc"])
    ap.add_argument("--no-require-detections", action="store_true")
    ap.add_argument("--min-year-avail", type=float, default=90.0,
                    help="Mindestverfügbarkeit (%%) pro Jahr für Jahreszählung (Standard: 90.0)")
    ap.add_argument("--min-years", type=int, default=2,
                    help="Mindestanzahl qualifizierender Jahre für Mehrjahres-CSV (Standard: 2)")
    ap.add_argument("--max-dist-km", type=float, default=50.0)
    ap.add_argument("--min-checked-days", type=int, default=15)
    ap.add_argument("--out", type=Path, default=SCRIPT_DIR / "matched_stations")
    args = ap.parse_args()

    cfg = load_config_file(args.config)
    for k, v in cfg.items():
        if hasattr(args, k):
            setattr(args, k, Path(v) if k in {"matches", "puc_cache", "airnow_cache", "out"} else v)

    matches_path = resolve_path(args.matches)
    puc_cache_path = resolve_path(args.puc_cache)
    airnow_cache_path = resolve_path(args.airnow_cache)

    for label, p in [("Matches CSV", matches_path), ("PUC Cache", puc_cache_path), ("AirNow Cache", airnow_cache_path)]:
        if not p.exists():
            raise SystemExit(f"{label} nicht gefunden: {p}")

    require_det = not args.no_require_detections
    print("Lade Caches und Stationspaare ...")
    puc_checked, puc_valid, n_with_det, n_without_det = load_puc_cache_days(
        puc_cache_path, args.required_vars, require_det, args.win_filter
    )
    print(f"  PUC-Cache: {n_with_det:,} Zeilen mit 'detections', {n_without_det:,} Zeilen ohne 'detections'")

    airnow_checked, airnow_pm25 = load_airnow_pm25_days(airnow_cache_path)

    df_matches = pd.read_csv(matches_path)
    df_matches["puc_id"] = df_matches["puc_id"].astype(str)
    df_matches["airnow_id"] = df_matches["airnow_id"].astype(str)

    df_matches = df_matches[df_matches["distance_km"] <= args.max_dist_km].copy()
    if "airnow_pm25_avail_pct" in df_matches.columns:
        df_matches = df_matches[df_matches["airnow_pm25_avail_pct"] > 0].copy()

    breed_set = set(args.breed_months)
    fire_set = set(args.fire_months)
    combined_set = breed_set | fire_set
    years = sorted(args.years)

    print(
        f"Analysiere {len(df_matches)} PUC<->AirNow(PM2.5)-Kandidatenpaare "
        f"(Schwelle >= {args.min_year_avail}% | Brut={sorted(breed_set)} | Feuer={sorted(fire_set)}) ..."
    )

    all_pair_rows = []
    for _, row in df_matches.iterrows():
        pid = row["puc_id"]
        aid = row["airnow_id"]

        common_checked = puc_checked.get(pid, set()) & airnow_checked
        if not common_checked:
            continue

        p_val = puc_valid.get(pid, set())
        a_val = airnow_pm25.get(aid, set())

        res_breed = evaluate_block(
            common_checked, p_val, a_val, years, breed_set, args.min_year_avail, args.min_checked_days
        )
        res_fire = evaluate_block(
            common_checked, p_val, a_val, years, fire_set, args.min_year_avail, args.min_checked_days
        )
        res_comb = evaluate_block(
            common_checked, p_val, a_val, years, combined_set, args.min_year_avail, args.min_checked_days
        )

        both_all_days = sorted(common_checked & p_val & a_val)
        first_joint = both_all_days[0] if both_all_days else ""
        last_joint = both_all_days[-1] if both_all_days else ""

        rec = {
            "puc_id": pid,
            "puc_name": row.get("puc_name"),
            "puc_state": row.get("puc_state"),
            "puc_lat": row.get("puc_lat"),
            "puc_lon": row.get("puc_lon"),
            "airnow_id": aid,
            "airnow_name": row.get("airnow_name"),
            "distance_km": row.get("distance_km"),
            "neighbor_rank": row.get("neighbor_rank"),
            "first_joint_day": first_joint,
            "last_joint_day": last_joint,
            "total_joint_days": len(both_all_days),
            "breed_qual_years_count": res_breed["qualifying_count"],
            "breed_qual_years": ",".join(map(str, res_breed["qualifying_years"])),
            "breed_overall_pct": res_breed["overall_pct"],
            "fire_qual_years_count": res_fire["qualifying_count"],
            "fire_qual_years": ",".join(map(str, res_fire["qualifying_years"])),
            "fire_overall_pct": res_fire["overall_pct"],
            "combined_qual_years_count": res_comb["qualifying_count"],
            "combined_qual_years": ",".join(map(str, res_comb["qualifying_years"])),
            "combined_overall_pct": res_comb["overall_pct"],
        }

        for y in years:
            rec[f"breed_{y}_pct"] = res_breed["per_year_pct"][y]
            rec[f"breed_{y}_puc_pct"] = res_breed["per_year_puc_pct"][y]
            rec[f"breed_{y}_airnow_pct"] = res_breed["per_year_airnow_pct"][y]
            rec[f"fire_{y}_pct"] = res_fire["per_year_pct"][y]
            rec[f"fire_{y}_puc_pct"] = res_fire["per_year_puc_pct"][y]
            rec[f"fire_{y}_airnow_pct"] = res_fire["per_year_airnow_pct"][y]
            rec[f"comb_{y}_pct"] = res_comb["per_year_pct"][y]
            rec[f"comb_{y}_puc_pct"] = res_comb["per_year_puc_pct"][y]
            rec[f"comb_{y}_airnow_pct"] = res_comb["per_year_airnow_pct"][y]

        all_pair_rows.append(rec)

    if not all_pair_rows:
        raise SystemExit("Keine Paare mit gemeinsamen Prüftagen gefunden.")

    df_all = pd.DataFrame(all_pair_rows)

    df_all = df_all.sort_values(
        by=[
            "combined_qual_years_count",
            "fire_qual_years_count",
            "breed_qual_years_count",
            "combined_overall_pct",
            "distance_km",
        ],
        ascending=[False, False, False, False, True],
    ).reset_index(drop=True)

    df_best_per_puc = df_all.drop_duplicates(subset=["puc_id"], keep="first").copy()
    df_best_per_puc["used_fallback_neighbor"] = df_best_per_puc["neighbor_rank"] > 1

    one_plus_mask = (
        (df_best_per_puc["breed_qual_years_count"] >= 1)
        | (df_best_per_puc["fire_qual_years_count"] >= 1)
        | (df_best_per_puc["combined_qual_years_count"] >= 1)
    )
    df_one_plus = df_best_per_puc[one_plus_mask].copy()

    multi_mask = (
        (df_best_per_puc["breed_qual_years_count"] >= args.min_years)
        | (df_best_per_puc["fire_qual_years_count"] >= args.min_years)
        | (df_best_per_puc["combined_qual_years_count"] >= args.min_years)
    )
    df_multiyear = df_best_per_puc[multi_mask].copy()

    args.out.mkdir(parents=True, exist_ok=True)
    all_out = args.out / "pair_season_all_candidates.csv"
    best_out = args.out / "pair_season_best_per_puc.csv"
    one_plus_out = args.out / "pair_season_1plus_yrs.csv"
    multi_out = args.out / f"pair_season_multiyear_{args.min_years}plus_yrs.csv"

    df_all.to_csv(all_out, index=False)
    df_best_per_puc.to_csv(best_out, index=False)
    df_one_plus.to_csv(one_plus_out, index=False)
    df_multiyear.to_csv(multi_out, index=False)

    print(f"\n=== Ergebnis Saison- & Mehrjahres-Analyse (Schwelle >= {args.min_year_avail}%) ===")
    print(f"  Bewertete PUC-Stationen mit PM2.5-Partner: {len(df_best_per_puc)}")
    print(f"  Davon Ausweich-Nachbar (Rang > 1) optimal: {int(df_best_per_puc['used_fallback_neighbor'].sum())}")
    for label, col in [
        ("Brutzeit", "breed_qual_years_count"),
        ("Feuersaison", "fire_qual_years_count"),
        ("Kombiniert (Brut+Feuer)", "combined_qual_years_count"),
    ]:
        c1 = int((df_best_per_puc[col] >= 1).sum())
        c2 = int((df_best_per_puc[col] >= 2).sum())
        c3 = int((df_best_per_puc[col] >= 3).sum())
        print(
            f"  {label:24s}: >=1 Jahr: {c1:4d} Stationen | "
            f">=2 Jahre: {c2:4d} Stationen | alle 3 Jahre: {c3:4d} Stationen"
        )

    print(f"\nGespeichert:\n  - {one_plus_out}\n  - {multi_out}\n  - {best_out}\n  - {all_out}")


if __name__ == "__main__":
    main()