#!/usr/bin/env python3
"""
Statistische Auswertung von pair_season_1plus_yrs.csv und
pair_season_multiyear_2plus_yrs.csv mit 1:1 vereinheitlichter CLI- und CSV-Ausgabe.
"""
import argparse
import itertools
import re
from pathlib import Path

import pandas as pd

SCRIPT_DIR = Path(__file__).resolve().parent

BLOCKS = [
    ("Brutzeit", "breed", "breed_qual_years", "breed_qual_years_count"),
    ("Feuersaison", "fire", "fire_qual_years", "fire_qual_years_count"),
    ("Kombiniert (Brut+Feuer)", "comb", "combined_qual_years", "combined_qual_years_count"),
]


def resolve_path(p: Path) -> Path:
    if p.exists():
        return p
    cand = SCRIPT_DIR / p
    return cand if cand.exists() else p


def parse_year_set(val) -> set[int]:
    if pd.isna(val):
        return set()
    s = str(val).strip()
    if not s or s.lower() in {"nan", "none"}:
        return set()
    return {int(part.strip()) for part in s.split(",") if part.strip().isdigit()}


def detect_years(df: pd.DataFrame) -> list[int]:
    years = set()
    for col in df.columns:
        m = re.match(r"^breed_(\d{4})_pct$", col)
        if m:
            years.add(int(m.group(1)))
    return sorted(years) if years else [2024, 2025, 2026]


def get_source_Series(df: pd.DataFrame, prefix: str, year: int, suffix: str) -> pd.Series | None:
    """Liest Einzelverfügbarkeit (puc_pct / airnow_pct) aus oder mittelt breed+fire als Fallback."""
    direct_col = f"{prefix}_{year}_{suffix}"
    if direct_col in df.columns:
        return df[direct_col]
    if prefix == "comb":
        b_col = f"breed_{year}_{suffix}"
        f_col = f"fire_{year}_{suffix}"
        if b_col in df.columns and f_col in df.columns:
            return ((df[b_col] + df[f_col]) / 2.0).round(1)
    return None


def summarize_single_years(
    df_1plus: pd.DataFrame,
    years: list[int],
    max_dist_km: float | None,
) -> pd.DataFrame:
    base_n = len(df_1plus)
    dist_label = max_dist_km if max_dist_km is not None else "alle"
    rows = []

    for label, prefix, qual_col, _ in BLOCKS:
        year_sets = df_1plus[qual_col].apply(parse_year_set)
        for y in years:
            sub = df_1plus[year_sets.apply(lambda s: y in s)]
            n = len(sub)
            pct_col = f"{prefix}_{y}_pct"
            puc_s = get_source_Series(sub, prefix, y, "puc_pct") if n else None
            an_s = get_source_Series(sub, prefix, y, "airnow_pct") if n else None

            rows.append({
                "Block": label,
                "Jahr": str(y),
                "Stationen": n,
                "Basis_Stationen": base_n,
                "Anteil_Basis_pct": round(100.0 * n / max(1, base_n), 1),
                "Median_Joint_pct": round(float(sub[pct_col].median()), 1) if (n and pct_col in sub) else 0.0,
                "Median_PUC_pct": round(float(puc_s.median()), 1) if puc_s is not None else None,
                "Median_AirNow_pct": round(float(an_s.median()), 1) if an_s is not None else None,
                "Median_Dist_km": round(float(sub["distance_km"].median()), 1) if n else 0.0,
                "Bundesstaaten": int(sub["puc_state"].nunique()) if (n and "puc_state" in sub) else 0,
                "Anteil_Rang1_pct": round(100.0 * float((sub["neighbor_rank"] == 1).mean()), 1) if n else 0.0,
                "Max_Dist_Filter_km": dist_label,
            })
    return pd.DataFrame(rows)


def summarize_combinations(
    df_multi: pd.DataFrame,
    years: list[int],
    max_dist_km: float | None,
) -> pd.DataFrame:
    base_n = len(df_multi)
    dist_label = max_dist_km if max_dist_km is not None else "alle"
    rows = []
    combos = list(itertools.combinations(years, 2))
    if len(years) >= 3:
        combos.append(tuple(years))

    for label, prefix, qual_col, _ in BLOCKS:
        year_sets = df_multi[qual_col].apply(parse_year_set) if not df_multi.empty else pd.Series(dtype=object)
        for combo in combos:
            target = set(combo)
            combo_name = "+".join(map(str, combo))

            if df_multi.empty:
                sub_incl = df_multi
                n_exact = 0
            else:
                sub_incl = df_multi[year_sets.apply(lambda s: target.issubset(s))]
                n_exact = int(year_sets.apply(lambda s: s == target).sum())

            n_incl = len(sub_incl)
            pct_cols = [f"{prefix}_{y}_pct" for y in combo if f"{prefix}_{y}_pct" in sub_incl.columns]
            med_joint = round(float(sub_incl[pct_cols].mean(axis=1).median()), 1) if (n_incl and pct_cols) else 0.0

            puc_series_list = [s for y in combo if (s := get_source_Series(sub_incl, prefix, y, "puc_pct")) is not None]
            an_series_list = [s for y in combo if (s := get_source_Series(sub_incl, prefix, y, "airnow_pct")) is not None]

            med_puc = round(float(pd.concat(puc_series_list, axis=1).mean(axis=1).median()), 1) if (n_incl and puc_series_list) else None
            med_an = round(float(pd.concat(an_series_list, axis=1).mean(axis=1).median()), 1) if (n_incl and an_series_list) else None

            rows.append({
                "Block": label,
                "Kombination": combo_name,
                "Nutzbar_Stationen": n_incl,
                "Davon_Exakt_Kombi": n_exact,
                "Basis_Stationen": base_n,
                "Anteil_Basis_pct": round(100.0 * n_incl / max(1, base_n), 1),
                "Median_Joint_pct": med_joint,
                "Median_PUC_pct": med_puc,
                "Median_AirNow_pct": med_an,
                "Median_Dist_km": round(float(sub_incl["distance_km"].median()), 1) if n_incl else 0.0,
                "Bundesstaaten": int(sub_incl["puc_state"].nunique()) if (n_incl and "puc_state" in sub_incl) else 0,
                "Anteil_Rang1_pct": round(100.0 * float((sub_incl["neighbor_rank"] == 1).mean()), 1) if n_incl else 0.0,
                "Max_Dist_Filter_km": dist_label,
            })
    return pd.DataFrame(rows)


def summarize_threshold_sensitivity(
    df_1plus: pd.DataFrame,
    years: list[int],
    max_dist_km: float | None,
    thresholds: list[float] = [90.0, 85.0, 80.0],
) -> pd.DataFrame:
    base_n = len(df_1plus)
    dist_label = max_dist_km if max_dist_km is not None else "alle"
    rows = []
    combos = list(itertools.combinations(years, 2)) + ([tuple(years)] if len(years) >= 3 else [])

    for label, prefix, _, _ in BLOCKS:
        for thr in thresholds:
            row = {
                "Block": label,
                "Schwelle_pct": thr,
                "Basis_Stationen": base_n,
            }
            for combo in combos:
                cols = [f"{prefix}_{y}_pct" for y in combo if f"{prefix}_{y}_pct" in df_1plus.columns]
                cnt = int((df_1plus[cols].min(axis=1) >= thr).sum()) if len(cols) == len(combo) else 0
                row["+".join(map(str, combo))] = cnt
            row["Max_Dist_Filter_km"] = dist_label
            rows.append(row)
    return pd.DataFrame(rows)


def main():
    ap = argparse.ArgumentParser(description="Vereinheitlichte CLI- und CSV-Auswertung der Saison-Outputs")
    ap.add_argument("--one-plus", type=Path, default=Path("matched_stations/pair_season_1plus_yrs.csv"))
    ap.add_argument("--multi-year", type=Path, default=Path("matched_stations/pair_season_multiyear_2plus_yrs.csv"))
    ap.add_argument("--max-dist-km", type=float, default=None,
                    help="Optional: Zusätzlicher Distanzfilter (z. B. 25)")
    ap.add_argument("--thresholds", nargs="+", type=float, default=[90.0, 85.0, 80.0],
                    help="Schwellenwerte für Sensitivitätstabelle (Standard: 90 85 80)")
    ap.add_argument("--out", type=Path, default=SCRIPT_DIR / "matched_stations")
    args = ap.parse_args()

    p_1plus = resolve_path(args.one_plus)
    p_multi = resolve_path(args.multi_year)

    for lbl, p in [("1+ Jahre CSV", p_1plus), ("2+ Jahre CSV", p_multi)]:
        if not p.exists():
            raise SystemExit(f"{lbl} nicht gefunden unter: {p}")

    df_1plus = pd.read_csv(p_1plus)
    df_multi = pd.read_csv(p_multi)

    if args.max_dist_km is not None:
        df_1plus = df_1plus[df_1plus["distance_km"] <= args.max_dist_km].copy()
        df_multi = df_multi[df_multi["distance_km"] <= args.max_dist_km].copy()

    years = detect_years(df_1plus)
    df_single = summarize_single_years(df_1plus, years, args.max_dist_km)
    df_combos = summarize_combinations(df_multi, years, args.max_dist_km)
    df_sens = summarize_threshold_sensitivity(df_1plus, years, args.max_dist_km, args.thresholds)

    args.out.mkdir(parents=True, exist_ok=True)
    out_single = args.out / "stats_single_years.csv"
    out_combos = args.out / "stats_year_combinations.csv"
    out_sens = args.out / "stats_threshold_sensitivity.csv"

    df_single.to_csv(out_single, index=False)
    df_combos.to_csv(out_combos, index=False)
    df_sens.to_csv(out_sens, index=False)

    sections = [
        (f"1. EINZELJAHR-VERGLEICH ({out_single.name})", df_single),
        (f"2. JAHRESKOMBINATIONEN ({out_combos.name})", df_combos),
        (f"3. SCHWELLENWERT-SENSITIVITÄT ({out_sens.name})", df_sens),
    ]
    for title, df in sections:
        print("\n" + "=" * 115)
        print(title)
        print("=" * 115)
        print(df.to_string(index=False))

    print(f"\nAlle 3 Tabellen identisch zum CLI-Output gespeichert in: {args.out}")


if __name__ == "__main__":
    main()