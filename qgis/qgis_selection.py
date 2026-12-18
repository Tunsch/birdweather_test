from pathlib import Path
import pandas as pd

basis_ordner = Path(__file__).resolve().parent.parent
daten_ordner = basis_ordner / "data_availability/matched_stations"

csv_dateien = sorted(daten_ordner.glob("*.csv"))
print(f"Gefundene CSV-Dateien: {[datei.name for datei in csv_dateien]}")

dfs = {datei.stem: pd.read_csv(datei, low_memory=False) for datei in csv_dateien}
df_puc_1y = dfs["pair_season_1plus_yrs"]
df_puc_2y = dfs["pair_season_multiyear_2plus_yrs"]
df_aqm = dfs["airnow_conus_stations_summary"]

#Filtern
#2026
gefiltert_26 = df_puc_1y[df_puc_1y["fire_2026_puc_pct"] >= 90]
#2025-2026
gefiltert_2y = df_puc_2y[df_puc_2y["fire_2025_puc_pct"] >= 90]
gefiltert_25_26 = gefiltert_2y[gefiltert_2y["fire_2026_puc_pct"] >= 90]

#Extrahieren von Nachbar-AQM-IDs
relevante_aqm_ids = gefiltert_26["airnow_id"].dropna().unique()
print(f"Anzahl relevante AQM-IDs: {len(relevante_aqm_ids)}")

#Sektieren der relevanten AQMs
df_aqm_auswahl = df_aqm[df_aqm["StationID"].isin(relevante_aqm_ids)]

#Export
gefiltert_26.to_csv(basis_ordner / "filtered_puc__fire_26.csv", index=False)
gefiltert_25_26.to_csv(basis_ordner / "filtered_puc__fire_25_26.csv", index=False)

df_aqm_auswahl.to_csv(basis_ordner / "filtered_aqm__fire_26.csv", index=False)