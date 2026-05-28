#!/usr/bin/env python3
"""Merge generated New Mansoura daily weather with an HVAC v3/v3.1 operational schedule or driver file."""
from __future__ import annotations

import argparse
from pathlib import Path
import pandas as pd
import numpy as np


def normalize_date(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    cols_lower = {c.lower(): c for c in df.columns}
    if "date" in cols_lower:
        c = cols_lower["date"]
        df["date"] = pd.to_datetime(df[c])
    elif {"year", "month", "day"}.issubset(set(cols_lower)):
        df["date"] = pd.to_datetime({
            "year": df[cols_lower["year"]],
            "month": df[cols_lower["month"]],
            "day": df[cols_lower["day"]],
        })
    elif "day_of_year" in cols_lower and "year" in cols_lower:
        df["date"] = pd.to_datetime(df[cols_lower["year"]].astype(int).astype(str), format="%Y") + pd.to_timedelta(df[cols_lower["day_of_year"]].astype(int) - 1, unit="D")
    else:
        raise ValueError("Cannot reconstruct date. Provide a date column or year/month/day columns.")
    df["year"] = df["date"].dt.year
    df["month"] = df["date"].dt.month
    df["day"] = df["date"].dt.day
    df["day_of_year"] = df["date"].dt.dayofyear
    return df


def add_weather_to_driver(driver_csv: str, weather_daily_csv: str, output_csv: str) -> pd.DataFrame:
    driver = normalize_date(pd.read_csv(driver_csv))
    weather = normalize_date(pd.read_csv(weather_daily_csv))
    keep_weather = [c for c in weather.columns if c not in driver.columns or c == "date"]
    merged = driver.merge(weather[keep_weather], on="date", how="left")

    # Provide common aliases used by HVAC v3/v3.1 code.
    alias_map = {
        "dry_bulb_mean_c": "T_outdoor_C",
        "relative_humidity_mean_pct": "RH_pct",
        "ghi_sum_wh_m2": "GHI_Wh_m2",
        "wind_speed_mean_mps": "wind_speed_mps",
        "cdd24": "CDD24",
        "hdd18": "HDD18",
    }
    for src, dst in alias_map.items():
        if src in merged.columns and dst not in merged.columns:
            merged[dst] = merged[src]

    merged.to_csv(output_csv, index=False)
    return merged


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--driver_csv", required=True, help="Existing HVAC v3/v3.1 daily driver or operational schedule CSV.")
    ap.add_argument("--weather_daily_csv", required=True, help="Generated daily weather CSV.")
    ap.add_argument("--output_csv", default="hvac_v31_driver_with_new_mansoura_weather.csv")
    args = ap.parse_args()
    out = add_weather_to_driver(args.driver_csv, args.weather_daily_csv, args.output_csv)
    print(f"Wrote {args.output_csv} with {len(out)} rows and {len(out.columns)} columns.")


if __name__ == "__main__":
    main()
