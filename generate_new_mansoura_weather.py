#!/usr/bin/env python3
"""
Generate New Mansoura historical weather files for HVAC v3.1 / EnergyPlus-style workflows.

Data source: NASA POWER Hourly API.
Outputs:
  - hourly CSV for all requested years, including leap days
  - daily CSV for HVAC solver drivers
  - one EPW per year, by default with Feb 29 removed for EnergyPlus/DesignBuilder compatibility
  - request URL log and extraction report

Important: NASA POWER is gridded reanalysis/satellite data. It is suitable for calibrated
simulation and reduced-order model drivers, but it is not a substitute for measured on-site
weather station data.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple
from urllib.parse import urlencode

import numpy as np
import pandas as pd
import requests

NASA_POWER_URL = "https://power.larc.nasa.gov/api/temporal/hourly/point"

DEFAULT_PARAMS = [
    "T2M",                  # dry bulb temperature at 2 m, °C
    "T2MDEW",               # dew/frost point temperature at 2 m, °C
    "RH2M",                 # relative humidity at 2 m, %
    "PS",                   # surface pressure, kPa
    "WS10M",                # wind speed at 10 m, m/s
    "WD10M",                # wind direction at 10 m, degrees
    "PRECTOTCORR",          # precipitation corrected, mm/hour
    "ALLSKY_SFC_SW_DWN",    # all-sky shortwave downwelling, Wh/m² per hour or W/m² mean over hour
    "ALLSKY_SFC_SW_DNI",    # all-sky direct normal radiation
    "ALLSKY_SFC_SW_DIFF",   # all-sky diffuse horizontal radiation
    "CLOUD_AMT",            # cloud amount, %
]

@dataclass
class SiteConfig:
    site_name: str = "New Mansoura"
    country: str = "Egypt"
    latitude: float = 31.4797
    longitude: float = 31.4327
    timezone: float = 2.0
    elevation_m: float = 5.0
    start_year: int = 2020
    end_year: int = 2024
    time_standard: str = "LST"
    community: str = "SB"
    drop_leap_day_for_epw: bool = True
    parameters: Tuple[str, ...] = tuple(DEFAULT_PARAMS)


def load_config(path: Optional[str]) -> SiteConfig:
    if not path:
        return SiteConfig()
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    return SiteConfig(
        site_name=data.get("site_name", "New Mansoura"),
        country=data.get("country", "Egypt"),
        latitude=float(data.get("latitude", 31.4797)),
        longitude=float(data.get("longitude", 31.4327)),
        timezone=float(data.get("timezone", 2.0)),
        elevation_m=float(data.get("elevation_m", 5.0)),
        start_year=int(data.get("start_year", 2020)),
        end_year=int(data.get("end_year", 2024)),
        time_standard=data.get("time_standard", "LST"),
        community=data.get("community", "SB"),
        drop_leap_day_for_epw=bool(data.get("drop_leap_day_for_epw", True)),
        parameters=tuple(data.get("parameters", DEFAULT_PARAMS)),
    )


def make_power_url(cfg: SiteConfig, year: int, fmt: str = "JSON", parameters: Optional[Iterable[str]] = None) -> str:
    params = list(parameters or cfg.parameters)
    query = {
        "parameters": ",".join(params),
        "community": cfg.community,
        "longitude": cfg.longitude,
        "latitude": cfg.latitude,
        "start": f"{year}0101",
        "end": f"{year}1231",
        "format": fmt,
        "time-standard": cfg.time_standard,
    }
    return NASA_POWER_URL + "?" + urlencode(query)


def fetch_power_year(cfg: SiteConfig, year: int, timeout: int = 120, retries: int = 3) -> Tuple[pd.DataFrame, str, Dict]:
    """Fetch one year from NASA POWER JSON and return an hourly dataframe."""
    url = make_power_url(cfg, year, fmt="JSON")
    last_err = None
    for attempt in range(1, retries + 1):
        try:
            r = requests.get(url, timeout=timeout)
            r.raise_for_status()
            js = r.json()
            params = js.get("properties", {}).get("parameter", {})
            if not params:
                raise RuntimeError(f"NASA POWER response did not contain parameter data. Response keys: {list(js.keys())}")

            # Build timestamp index from the first parameter dictionary.
            first_key = next(iter(params))
            records = []
            for stamp in sorted(params[first_key].keys()):
                # stamp format YYYYMMDDHH
                ts = pd.to_datetime(stamp, format="%Y%m%d%H")
                row = {"datetime": ts, "year": ts.year, "month": ts.month, "day": ts.day, "hour": ts.hour}
                for p, values in params.items():
                    v = values.get(stamp, np.nan)
                    if v in (-999, -999.0, -9999, -9999.0):
                        v = np.nan
                    row[p] = v
                records.append(row)
            df = pd.DataFrame.from_records(records)

            # Metadata elevation if supplied by NASA can replace default.
            meta = js.get("geometry", {}) | js.get("properties", {}).get("parameter_information", {})
            return df, url, js
        except Exception as e:
            last_err = e
            wait = 3 * attempt
            print(f"Attempt {attempt}/{retries} failed for {year}: {e}. Retrying in {wait}s...", file=sys.stderr)
            time.sleep(wait)
    raise RuntimeError(f"Failed to fetch NASA POWER data for {year}: {last_err}")


def ensure_expected_columns(df: pd.DataFrame) -> pd.DataFrame:
    df = df.copy()
    # Create fallbacks for radiation components if NASA response omits them.
    ghi = df.get("ALLSKY_SFC_SW_DWN", pd.Series(np.zeros(len(df)), index=df.index)).fillna(0).clip(lower=0)
    if "ALLSKY_SFC_SW_DNI" not in df.columns or df["ALLSKY_SFC_SW_DNI"].isna().all():
        # Conservative split if DNI not available.
        df["ALLSKY_SFC_SW_DNI"] = (0.55 * ghi).clip(lower=0)
    if "ALLSKY_SFC_SW_DIFF" not in df.columns or df["ALLSKY_SFC_SW_DIFF"].isna().all():
        df["ALLSKY_SFC_SW_DIFF"] = (0.45 * ghi).clip(lower=0)
    if "T2MDEW" not in df.columns:
        # Approximate dew point from dry bulb and RH using Magnus formula.
        temp = df.get("T2M", pd.Series(np.nan, index=df.index)).astype(float)
        rh = df.get("RH2M", pd.Series(50.0, index=df.index)).astype(float).clip(1, 100)
        a, b = 17.625, 243.04
        gamma = np.log(rh / 100.0) + (a * temp) / (b + temp)
        df["T2MDEW"] = (b * gamma) / (a - gamma)
    for c, default in {
        "RH2M": 50.0,
        "PS": 101.325,
        "WS10M": 2.0,
        "WD10M": 0.0,
        "PRECTOTCORR": 0.0,
        "CLOUD_AMT": 0.0,
        "T2M": 20.0,
    }.items():
        if c not in df.columns:
            df[c] = default
        df[c] = df[c].fillna(default)
    return df


def add_hvac_features(hourly: pd.DataFrame) -> pd.DataFrame:
    df = hourly.copy()
    df["date"] = pd.to_datetime(df["datetime"]).dt.date.astype(str)
    df["dry_bulb_c"] = df["T2M"].astype(float)
    df["dew_point_c"] = df["T2MDEW"].astype(float)
    df["relative_humidity_pct"] = df["RH2M"].astype(float).clip(0, 100)
    df["surface_pressure_pa"] = (df["PS"].astype(float) * 1000.0).clip(lower=50000, upper=110000)
    df["wind_speed_mps"] = df["WS10M"].astype(float).clip(lower=0)
    df["wind_direction_deg"] = df["WD10M"].astype(float).fillna(0) % 360
    df["ghi_wh_m2"] = df["ALLSKY_SFC_SW_DWN"].astype(float).fillna(0).clip(lower=0)
    df["dni_wh_m2"] = df["ALLSKY_SFC_SW_DNI"].astype(float).fillna(0).clip(lower=0)
    df["dhi_wh_m2"] = df["ALLSKY_SFC_SW_DIFF"].astype(float).fillna(0).clip(lower=0)
    df["precip_mm"] = df["PRECTOTCORR"].astype(float).fillna(0).clip(lower=0)
    df["cloud_amount_pct"] = df["CLOUD_AMT"].astype(float).fillna(0).clip(0, 100)
    df["cdd24_hourly"] = (df["dry_bulb_c"] - 24.0).clip(lower=0)
    df["hdd18_hourly"] = (18.0 - df["dry_bulb_c"]).clip(lower=0)
    return df


def make_daily(hourly: pd.DataFrame) -> pd.DataFrame:
    df = hourly.copy()
    df["date"] = pd.to_datetime(df["datetime"]).dt.floor("D")
    daily = df.groupby("date").agg(
        year=("year", "first"),
        month=("month", "first"),
        day=("day", "first"),
        dry_bulb_mean_c=("dry_bulb_c", "mean"),
        dry_bulb_min_c=("dry_bulb_c", "min"),
        dry_bulb_max_c=("dry_bulb_c", "max"),
        dew_point_mean_c=("dew_point_c", "mean"),
        relative_humidity_mean_pct=("relative_humidity_pct", "mean"),
        surface_pressure_mean_pa=("surface_pressure_pa", "mean"),
        wind_speed_mean_mps=("wind_speed_mps", "mean"),
        ghi_sum_wh_m2=("ghi_wh_m2", "sum"),
        dni_sum_wh_m2=("dni_wh_m2", "sum"),
        dhi_sum_wh_m2=("dhi_wh_m2", "sum"),
        precip_sum_mm=("precip_mm", "sum"),
        cloud_amount_mean_pct=("cloud_amount_pct", "mean"),
        cdd24=("cdd24_hourly", lambda x: x.sum() / 24.0),
        hdd18=("hdd18_hourly", lambda x: x.sum() / 24.0),
    ).reset_index()
    daily["date"] = daily["date"].dt.strftime("%Y-%m-%d")
    # Useful for solver mode selection.
    daily["heating_mode_weight"] = (daily["hdd18"] / (daily["hdd18"] + daily["cdd24"] + 1e-9)).clip(0, 1)
    daily["cooling_mode_weight"] = (daily["cdd24"] / (daily["hdd18"] + daily["cdd24"] + 1e-9)).clip(0, 1)
    daily["shoulder_mode_weight"] = ((daily["cdd24"] < 0.5) & (daily["hdd18"] < 0.5)).astype(float)
    return daily


def epw_header(cfg: SiteConfig, year: int) -> List[str]:
    return [
        f"LOCATION,{cfg.site_name},{cfg.country},EGY,NASA POWER,623000,{cfg.latitude:.4f},{cfg.longitude:.4f},{cfg.timezone:.1f},{cfg.elevation_m:.1f}",
        "DESIGN CONDITIONS,0",
        "TYPICAL/EXTREME PERIODS,0",
        "GROUND TEMPERATURES,0",
        "HOLIDAYS/DAYLIGHT SAVINGS,No,0,0,0",
        f"COMMENTS 1,Generated from NASA POWER hourly data for {cfg.site_name} ({year}).",
        "COMMENTS 2,For DesignBuilder/EnergyPlus workflows. NASA POWER is gridded historical/reanalysis data, not on-site measurement.",
        f"DATA PERIODS,1,1,Data,Sunday,1/1,{12}/31",
    ]


def to_epw_value(v, default):
    if pd.isna(v):
        return default
    return v


def write_epw_for_year(hourly: pd.DataFrame, cfg: SiteConfig, year: int, out_path: Path, drop_leap_day: bool = True) -> int:
    df = hourly[pd.to_datetime(hourly["datetime"]).dt.year == year].copy()
    df["dt"] = pd.to_datetime(df["datetime"])
    if drop_leap_day:
        df = df[~((df["dt"].dt.month == 2) & (df["dt"].dt.day == 29))]
    df = df.sort_values("dt")

    lines = epw_header(cfg, year)
    for _, r in df.iterrows():
        dt = r["dt"]
        # EPW hour field is 1-24, usually marking the end of the hour.
        epw_hour = int(dt.hour) + 1
        dry = float(to_epw_value(r.get("dry_bulb_c"), 99.9))
        dew = float(to_epw_value(r.get("dew_point_c"), 99.9))
        rh = int(round(float(to_epw_value(r.get("relative_humidity_pct"), 999)) ))
        ps = int(round(float(to_epw_value(r.get("surface_pressure_pa"), 999999))))
        ghi = int(round(float(to_epw_value(r.get("ghi_wh_m2"), 9999))))
        dni = int(round(float(to_epw_value(r.get("dni_wh_m2"), 9999))))
        dhi = int(round(float(to_epw_value(r.get("dhi_wh_m2"), 9999))))
        wind_dir = int(round(float(to_epw_value(r.get("wind_direction_deg"), 999))))
        wind_spd = float(to_epw_value(r.get("wind_speed_mps"), 999))
        cloud = int(round(float(to_epw_value(r.get("cloud_amount_pct"), 0)) / 10.0))
        precip = float(to_epw_value(r.get("precip_mm"), 0.0))
        # Minimal valid EPW line. Missing radiative/illumination fields use EnergyPlus missing codes.
        values = [
            year,
            int(dt.month),
            int(dt.day),
            epw_hour,
            60,
            "?9?9?9?9",
            f"{dry:.1f}",
            f"{dew:.1f}",
            rh,
            ps,
            9999,       # extraterrestrial horizontal radiation
            9999,       # extraterrestrial direct normal radiation
            9999,       # horizontal infrared radiation intensity
            ghi,
            dni,
            dhi,
            999999,     # global horizontal illuminance
            999999,     # direct normal illuminance
            999999,     # diffuse horizontal illuminance
            9999,       # zenith luminance
            wind_dir,
            f"{wind_spd:.1f}",
            cloud,
            cloud,
            9999,       # visibility
            99999,      # ceiling height
            9,          # present weather observation
            999999999,  # present weather codes
            999,        # precipitable water
            0.999,      # aerosol optical depth
            0,          # snow depth
            99,         # days since last snowfall
            0.20,       # albedo
            f"{precip:.2f}",
            1 if precip > 0 else 0,
        ]
        lines.append(",".join(map(str, values)))
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return len(df)


def write_report(cfg: SiteConfig, hourly: pd.DataFrame, daily: pd.DataFrame, urls: List[str], out_dir: Path, epw_counts: Dict[int, int]):
    n_hours = len(hourly)
    n_days = len(daily)
    by_year = hourly.groupby("year").size().to_dict()
    report = f"""# New Mansoura weather-file generation report

## Site

- Site: {cfg.site_name}, {cfg.country}
- Latitude: {cfg.latitude}
- Longitude: {cfg.longitude}
- Time standard: {cfg.time_standard}
- Time zone used in EPW header: UTC+{cfg.timezone:g}
- Elevation used in EPW header: {cfg.elevation_m:g} m

## Period

- Requested years: {cfg.start_year}-{cfg.end_year}
- Hourly rows in CSV: {n_hours:,}
- Daily rows in CSV: {n_days:,}

Hourly rows by year:

{pd.Series(by_year).to_markdown()}

EPW data rows by year:

{pd.Series(epw_counts).to_markdown()}

## Outputs

- `New_Mansoura_NASA_POWER_{cfg.start_year}_{cfg.end_year}_hourly_weather.csv`
- `New_Mansoura_NASA_POWER_{cfg.start_year}_{cfg.end_year}_daily_weather_for_HVAC_v31.csv`
- One EPW file per year in `epw_by_year/`
- `NASA_POWER_request_urls.txt`

## Important scientific notes

1. NASA POWER is a gridded satellite/reanalysis dataset. It is suitable for reduced-order HVAC modelling and calibrated simulation drivers, but it is not on-site measured weather.
2. The multi-year CSV keeps leap days for 2020 and 2024. For EnergyPlus/DesignBuilder compatibility, the EPW files are written as one file per year, with Feb 29 removed by default when `drop_leap_day_for_epw=true`.
3. The EPW files are intended for simulation workflows. Some fields not supplied by NASA POWER are filled with standard EPW missing values or simple defaults.
4. For strongest Q1 journal validation, document the weather source, coordinates, time standard, and whether DesignBuilder used the same EPW/CSV weather basis.

## NASA POWER request URLs

"""
    report += "\n".join([f"- {u}" for u in urls])
    (out_dir / "New_Mansoura_weather_generation_report.md").write_text(report, encoding="utf-8")


def main():
    ap = argparse.ArgumentParser(description="Generate New Mansoura weather files from NASA POWER hourly data.")
    ap.add_argument("--config", default="config_new_mansoura_weather.json", help="JSON config file.")
    ap.add_argument("--output_dir", default="New_Mansoura_weather_2020_2024", help="Output directory.")
    ap.add_argument("--start_year", type=int, default=None, help="Override start year.")
    ap.add_argument("--end_year", type=int, default=None, help="Override end year.")
    ap.add_argument("--lat", type=float, default=None, help="Override latitude.")
    ap.add_argument("--lon", type=float, default=None, help="Override longitude.")
    ap.add_argument("--keep_leap_day_in_epw", action="store_true", help="Keep Feb 29 in EPW files. Not recommended for DesignBuilder unless supported.")
    args = ap.parse_args()

    cfg = load_config(args.config)
    if args.start_year is not None:
        cfg.start_year = args.start_year
    if args.end_year is not None:
        cfg.end_year = args.end_year
    if args.lat is not None:
        cfg.latitude = args.lat
    if args.lon is not None:
        cfg.longitude = args.lon
    if args.keep_leap_day_in_epw:
        cfg.drop_leap_day_for_epw = False

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    epw_dir = out_dir / "epw_by_year"
    epw_dir.mkdir(parents=True, exist_ok=True)

    frames = []
    urls = []
    for year in range(cfg.start_year, cfg.end_year + 1):
        print(f"Downloading NASA POWER hourly data for {year}...")
        df, url, _js = fetch_power_year(cfg, year)
        frames.append(df)
        urls.append(url)
    raw = pd.concat(frames, ignore_index=True)
    hourly = add_hvac_features(ensure_expected_columns(raw))
    hourly = hourly.sort_values("datetime").reset_index(drop=True)

    daily = make_daily(hourly)

    hourly_path = out_dir / f"New_Mansoura_NASA_POWER_{cfg.start_year}_{cfg.end_year}_hourly_weather.csv"
    daily_path = out_dir / f"New_Mansoura_NASA_POWER_{cfg.start_year}_{cfg.end_year}_daily_weather_for_HVAC_v31.csv"
    hourly.to_csv(hourly_path, index=False)
    daily.to_csv(daily_path, index=False)

    epw_counts = {}
    for year in range(cfg.start_year, cfg.end_year + 1):
        suffix = "no_leap" if cfg.drop_leap_day_for_epw else "with_leap"
        epw_path = epw_dir / f"New_Mansoura_NASA_POWER_{year}_{suffix}.epw"
        count = write_epw_for_year(hourly, cfg, year, epw_path, drop_leap_day=cfg.drop_leap_day_for_epw)
        epw_counts[year] = count

    (out_dir / "NASA_POWER_request_urls.txt").write_text("\n".join(urls) + "\n", encoding="utf-8")
    write_report(cfg, hourly, daily, urls, out_dir, epw_counts)

    # Package manifest
    manifest = {
        "site": cfg.site_name,
        "latitude": cfg.latitude,
        "longitude": cfg.longitude,
        "years": [cfg.start_year, cfg.end_year],
        "hourly_rows": int(len(hourly)),
        "daily_rows": int(len(daily)),
        "drop_leap_day_for_epw": cfg.drop_leap_day_for_epw,
        "outputs": {
            "hourly_csv": str(hourly_path.name),
            "daily_csv": str(daily_path.name),
            "epw_dir": "epw_by_year/",
            "report": "New_Mansoura_weather_generation_report.md",
        },
    }
    (out_dir / "manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")

    print("Done.")
    print(f"Hourly CSV: {hourly_path}")
    print(f"Daily CSV: {daily_path}")
    print(f"EPW files: {epw_dir}")


if __name__ == "__main__":
    main()
